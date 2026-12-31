"""Quark web client. Only fixed Quark endpoints receive the user's session."""

import html
import json
import re
import uuid
from contextlib import nullcontext
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

import httpx
import segno

BASE = "https://drive-pc.quark.cn/1/clouddrive"
CAS = "https://uop.quark.cn/cas/ajax/"
PAN = "https://pan.quark.cn"
HLS = "application/vnd.apple.mpegurl"
PAGE_SIZE = 50
FID = r"^[A-Za-z0-9_-]{1,128}$"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Referer": PAN + "/",
    "Origin": PAN,
    "Accept-Encoding": "identity",
}
NETWORK_ERROR = "暂时无法连接夸克网盘，请检查网络后重试"
INVALID = "夸克返回的数据不完整，请稍后刷新"
UNCERTAIN = "未能确认转存结果，请先在夸克网盘查看目标目录，避免重复转存"


class ProviderRejected(ValueError):
    """Explicit rejection, as opposed to a lost response to a cloud write."""


class SessionExpired(Exception):
    pass


def transport():
    # Use the public transport interface directly. Never log URLs containing a
    # QR query, share ticket, service ticket or a signed download link.
    return httpx.HTTPTransport(
        trust_env=False,
        retries=0,
        limits=httpx.Limits(max_connections=16, max_keepalive_connections=8, keepalive_expiry=45),
    )


def _request(url, params, cookies, body=None, headers=None):
    return httpx.Request(
        "POST" if body is not None else "GET",
        url,
        params=params,
        json=body,
        cookies=cookies,
        headers={**HEADERS, **(headers or {})},
        extensions={"timeout": httpx.Timeout(20, connect=7).as_dict()},
    )


def number(value):
    try:
        return max(0, int(value or 0))
    except (ValueError, TypeError, OverflowError):
        return 0


def _object(value):
    if not isinstance(value, dict):
        raise ValueError(INVALID)
    return value


def _value(value):
    if not isinstance(value, str) or not value or len(value) > 8192:
        raise ValueError(INVALID)
    return value


def share_code(link, passcode=""):
    # Accept Quark's copied share message, but never follow a user-supplied URL.
    match = re.search(r"https://pan\.quark\.cn/s/([A-Za-z0-9_-]{4,64})(?=$|[?#/\s，。；、）])", link, re.I)
    if not match:
        raise ValueError("请输入 https://pan.quark.cn/s/ 开头的夸克分享链接")
    suffix = link[match.end() :]
    if not passcode and suffix.startswith("?"):
        query = re.split(r"[\s#，。；、）]", suffix[1:])[0]
        passcode = parse_qs(query).get("pwd", [""])[0]
    if not passcode:
        code = re.search(r"(?:提取码|访问码|密码)\s*[：:]?\s*([A-Za-z0-9]{4,12})", link)
        passcode = code[1] if code else ""
    if passcode and not re.fullmatch(r"[A-Za-z0-9]{1,16}", passcode):
        raise ValueError("请检查分享提取码")
    return match[1], passcode


def file_info(row):
    row = _object(row)
    fid = str(row.get("fid") or "")
    if not re.fullmatch(FID, fid):
        raise ValueError(INVALID)
    name = html.unescape(_value(row.get("file_name")))[:1024]
    suffix = name.rpartition(".")[2].lower()
    kind = {1: "video", 2: "audio", 3: "image", 4: "document"}.get(number(row.get("category")), "file")
    if row.get("dir") is True or str(row.get("file_type")) == "0":
        kind = "folder"
    elif suffix in ("srt", "ass", "ssa", "vtt", "sub"):
        kind = "subtitle"
    elif suffix in ("mkv", "mp4", "webm", "avi", "m4v", "mov", "ts", "flv"):
        kind = "video"
    elif suffix in ("mp3", "m4a", "ogg", "flac", "wav", "aac"):
        kind = "audio"
    elif suffix in ("jpg", "jpeg", "png", "gif", "webp", "avif"):
        kind = "image"
    # Deliberately exclude raw URLs, private share tokens, file hashes and provider metadata.
    return {
        "fid": fid,
        "name": name,
        "kind": kind,
        "size": number(row.get("size")),
        "updated": number(row.get("updated_at")),
        "duration": number(row.get("duration")),
        "width": number(row.get("video_width")),
        "height": number(row.get("video_height")),
    }


def _page(result, page):
    data = _object(result.get("data"))
    rows = data.get("list")
    if not isinstance(rows, list):
        raise ValueError(INVALID)
    metadata = result.get("metadata") or {}
    total = _object(metadata).get("_total", data.get("total"))
    total = number(total) if total is not None else None
    more = page * PAGE_SIZE < total if total is not None else len(rows) >= PAGE_SIZE
    return {
        "items": [file_info(row) for row in rows],
        "total": total,
        "page": page,
        "has_more": bool(rows) and more,
    }


def _valid_url(url):
    try:
        u = urlsplit(url)
        return (
            u.scheme == "https"
            and u.hostname
            and u.hostname.endswith(".quark.cn")
            and u.username is None
            and u.password is None
            and u.port in (None, 443)
            and "\\" not in url
            and not any(ord(c) < 32 for c in url)
        )
    except ValueError:
        return False


class Quark:
    def __init__(self, cookies=None, *, pool=None):
        self.cookies = dict(cookies or {})
        self.pool = pool

    def _json(self, url, params, body=None):
        try:
            request = _request(url, params, self.cookies, body, {"Accept-Encoding": "gzip, deflate"})
            with nullcontext(self.pool) if self.pool is not None else transport() as http:
                response = http.handle_request(request)
                response.request = request
                try:
                    if response.status_code == 401:
                        raise SessionExpired()
                    if response.status_code == 429:
                        raise ValueError("夸克请求过于频繁，请稍后再试")
                    if response.status_code >= 500:
                        raise ValueError(NETWORK_ERROR)
                    raw = bytearray()
                    for chunk in response.iter_bytes():
                        raw.extend(chunk)
                        if len(raw) > 8 * 1024 * 1024:
                            raise ValueError(INVALID)
                    try:
                        result = json.loads(raw)
                    except (ValueError, UnicodeError):
                        raise ValueError("夸克未返回有效结果，请在夸克客户端检查登录状态") from None
                    for cookie in response.cookies.jar:
                        if cookie.value:
                            self.cookies[cookie.name] = cookie.value
                finally:
                    response.close()
            return _object(result)
        except (httpx.HTTPError, OSError, UnicodeError):
            raise ValueError(NETWORK_ERROR) from None

    def _drive(self, path, params=None, body=None, error="夸克网盘请求失败，请刷新后重试"):
        result = self._json(
            BASE + path, {"pr": "ucpro", "fr": "pc", "uc_param_str": "", **(params or {})}, body
        )
        if result.get("code") == 23018:
            raise ProviderRejected("此文件超过夸克网页下载大小限制，请在夸克客户端打开")
        if number(result.get("code")) == 31001 or str(result.get("status")) == "401":
            raise SessionExpired()
        if str(result.get("code")) != "0" or str(result.get("status", 200)) != "200":
            raise ProviderRejected(error)
        return result

    def qr_start(self):
        data = self._json(
            CAS + "getTokenForQrcodeLogin", {"client_id": "532", "v": "1.2", "request_id": str(uuid.uuid4())}
        )
        if data.get("status") != 2000000:
            raise ValueError("暂时无法获取夸克二维码，请稍后重试")
        token = _value(_object(_object(data.get("data")).get("members")).get("token"))
        url = "https://su.quark.cn/4_eMHBJ?" + urlencode(
            {
                "token": token,
                "client_id": "532",
                "ssb": "weblogin",
                "uc_param_str": "",
                "uc_biz_str": "S:custom|OPT:SAREA@0|OPT:IMMERSIVE@1|OPT:BACK_BTN_STYLE@0",
            }
        )
        if len(url) > 1500:
            raise ValueError(INVALID)
        return token, segno.make_qr(url, error="M").png_data_uri(scale=6, border=4)

    def qr_poll(self, token):
        result = self._json(
            CAS + "getServiceTicketByQrcodeToken",
            {"client_id": "532", "v": "1.2", "request_id": str(uuid.uuid4()), "token": token},
        )
        status = result.get("status")
        if status == 50004001:
            return None
        if status != 2000000:
            raise ValueError("扫码已取消或二维码失效，请重新获取")
        ticket = _value(_object(_object(result.get("data")).get("members")).get("service_ticket"))
        info = self._json(PAN + "/account/info", {"st": ticket, "lw": "scan"})
        if not self.cookies:
            raise ValueError("未能建立夸克会话，请重新扫码")
        # Only commit the session after a real, authenticated directory request succeeds.
        self.files("0", "", 1)
        account = (info.get("data") or {}).get("nickname") if isinstance(info.get("data"), dict) else None
        return {"account": str(account or "夸克网盘")[:64], "cookies": self.cookies}

    def files(self, folder, query, page):
        params = {"_page": page, "_size": PAGE_SIZE, "_fetch_total": 1}
        if query:
            params.update(q=query, _sort="file_name:asc", _is_hl=0)
            result = self._drive("/file/search", params, error="夸克搜索失败，请缩短关键词或稍后再试")
        else:
            params.update(
                pdir_fid=folder,
                _sort="file_type:asc,updated_at:desc",
                fetch_all_file=1,
                _fetch_sub_dirs=0,
                _fetch_full_path=0,
            )
            result = self._drive("/file/sort", params, error="无法读取该目录，请检查目录是否存在")
        # A library scan can keep short-lived thumbnail URLs in worker memory.
        # Neither the listings returned to the browser nor the index contain them.
        if getattr(self, "thumbnails", None) is not None:
            for row in result["data"]["list"]:
                thumb = row.get("big_thumbnail") or row.get("thumbnail")
                if row.get("category") == 1 and isinstance(thumb, str) and len(thumb) <= 8192:
                    self.thumbnails[str(row.get("fid"))] = thumb
        listing = _page(result, page)
        for item, row in zip(listing["items"], result["data"]["list"], strict=True):
            parent = row.get("pdir_fid")
            if item["kind"] == "video" and isinstance(parent, str) and re.fullmatch(FID, parent):
                item["parent"] = parent
        return listing

    def channel_thumbnail(self, url):
        """Fetch a provider preview image and follow only its dedicated image CDN."""
        if not _valid_url(url) or urlsplit(url).hostname != "drive-pc.quark.cn":
            raise ValueError(INVALID)
        try:
            with transport() as http:
                for hop in (0, 1):
                    req = _request(url, None, {} if hop else self.cookies)
                    response = http.handle_request(req)
                    response.request = req
                    try:
                        if response.status_code in (301, 302, 307, 308) and not hop:
                            url = response.headers.get("location", "")
                            if not _valid_url(url) or not re.fullmatch(
                                r"thumb[\w-]*\.drive\.quark\.cn", urlsplit(url).hostname
                            ):
                                raise ValueError(INVALID)
                            continue
                        if response.status_code != 200 or not response.headers.get(
                            "content-type", ""
                        ).startswith("image/"):
                            raise ValueError(INVALID)
                        img = bytearray()
                        for data in response.iter_bytes():
                            if len(img) + len(data) > 2 * 1024 * 1024:
                                raise ValueError(INVALID)
                            img.extend(data)
                        return bytes(img)
                    finally:
                        response.close()
        except (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError, UnicodeError):
            raise ValueError(NETWORK_ERROR) from None
        raise ValueError(INVALID)

    def create_folder(self, parent, name):
        if not name or name in (".", "..") or re.search(r'[/\\:*?"<>|\x00-\x1f]', name):
            raise ValueError("请填写有效的文件夹名称，不要包含路径分隔符")
        self._drive(
            "/file",
            body={"pdir_fid": parent, "file_name": name, "dir_init_lock": False, "dir_path": ""},
            error="新建失败，请检查文件夹名称是否重复",
        )

    def preview(self, link, passcode, page):
        pwd_id, code = share_code(link, passcode)
        token_data = self._drive(
            "/share/sharepage/token",
            body={"pwd_id": pwd_id, "passcode": code},
            error="分享已失效或提取码不正确，请检查后重试",
        )
        stoken = _value(_object(token_data.get("data")).get("stoken"))
        return self.share_page({"pwd_id": pwd_id, "stoken": stoken}, "0", page)

    def share_page(self, share, parent, page):
        """Browse an already verified share. The caller restricts parents to listed folders."""
        pwd_id, stoken = share["pwd_id"], share["stoken"]
        result = self._drive(
            "/share/sharepage/detail",
            {
                "pwd_id": pwd_id,
                "stoken": stoken,
                "pdir_fid": parent,
                "force": 0,
                "_page": page,
                "_size": PAGE_SIZE,
                "_fetch_total": 1,
                "_sort": "file_type:asc,updated_at:desc",
                "ver": 2,
            },
            error="无法读取这个分享，请检查链接和访问权限",
        )
        listing = _page(result, page)
        private = {
            "pwd_id": pwd_id,
            "stoken": stoken,
            "parent": parent,
            "tokens": {str(r["fid"]): r.get("share_fid_token") for r in result["data"]["list"]},
        }
        return listing, private

    def save(self, private, fids, folder):
        items = private["tokens"]
        if len(set(fids)) != len(fids) or any(not items.get(fid) for fid in fids):
            raise ValueError("选择的文件不属于当前分享，请重新预览")
        try:
            result = self._drive(
                "/share/sharepage/save",
                params={"app": "clouddrive"},
                body={
                    "pwd_id": private["pwd_id"],
                    "stoken": private["stoken"],
                    "pdir_fid": private.get("parent", "0"),
                    "fid_list": fids,
                    "fid_token_list": [items[f] for f in fids],
                    "to_pdir_fid": folder,
                    "scene": "link",
                },
                error="夸克拒绝了转存请求，请检查分享权限、文件数量及剩余空间",
            )
        except ProviderRejected:
            raise
        except ValueError:
            raise ValueError(UNCERTAIN) from None
        data = result.get("data")
        if not isinstance(data, dict):
            raise ValueError(UNCERTAIN)
        if str(data.get("status")) == "3":
            raise ProviderRejected("夸克转存失败，请检查分享和剩余空间")
        if data.get("finish") is True or str(data.get("status")) == "2":
            return None
        if not data.get("task_id"):
            raise ValueError(UNCERTAIN)
        return str(data["task_id"])

    def task(self, task_id, retry_index):
        result = self._drive(
            "/task",
            {"task_id": task_id, "retry_index": retry_index},
            error="暂时无法确认转存进度，请稍后刷新",
        )
        status = str(_object(result.get("data")).get("status"))
        if status not in {"0", "1", "2", "3"}:
            raise ValueError(UNCERTAIN)
        return {"2": "completed", "3": "failed"}.get(status, "pending")

    def play(self, fid):
        """Discover authorized renditions in one request, with no original downloads."""
        result = self._drive(
            "/file/v2/play",
            body={
                "fid": fid,
                "resolutions": "low,normal,high,super,2k,4k",
                # fmp4_av can return a video-only MP4 plus a separate audio
                # URL even when format says m3u8. Request muxed renditions.
                "supports": "m3u8,dolby_vision",
            },
            error="当前账号无法预览此视频，请在夸克客户端查看",
        )
        data = _object(result.get("data"))
        from .quark_subtitles import embedded

        self.play_name = html.unescape(str(data.get("file_name") or ""))[:1024]
        self.play_tracks = embedded(data)
        candidates = {}
        for variant in data.get("video_list") or []:
            if not isinstance(variant, dict) or variant.get("accessable") is not True:
                continue
            info = variant.get("video_info")
            if not isinstance(info, dict) or info.get("success") is False:
                continue
            url = info.get("url")
            if not isinstance(url, str) or len(url) > 8192 or not _valid_url(url):
                continue
            if str(info.get("hls_type", "")).lower() == "fmp4_av":
                continue
            formats = {s.strip() for s in str(info.get("format", "")).lower().split(",")}
            codec = str(info.get("codec", "")).lower()
            if "mp4" in formats:
                mime = "video/mp4"
            elif "webm" in formats:
                mime = "video/webm"
            elif "m3u8" in formats and codec in ("h264", "avc", "avc1"):
                mime = HLS
            else:
                continue
            height = number(info.get("height"))
            width = number(info.get("width"))
            if max(height, width) > 16384:
                continue
            # Prefer a widely decodable rendition and a progressive source when
            # the provider lists multiple encodings for the same picture height.
            rank = (codec in ("h264", "avc", "avc1", "vp9"), mime != HLS, width)
            if height not in candidates or rank > candidates[height][0]:
                candidates[height] = (
                    rank,
                    {
                        "url": url,
                        "mime": mime,
                        "height": height,
                        "width": width,
                        "bitrate": min(number(info.get("bitrate")), 1_000_000),
                        "duration": min(number(info.get("duration")), 604800),
                        "size": number(info.get("size")),
                        "has_subtitles": isinstance(info.get("streams"), dict)
                        and bool(info["streams"].get("subtitle_stream_list")),
                        "codec": codec
                        if codec in {"h264", "avc", "avc1", "vp9", "hevc", "h265", "av1"}
                        else "",
                    },
                )
        if not candidates:
            raise ValueError("夸克没有提供可直接在浏览器预览的版本，请在夸克客户端打开")
        return [candidates[h][1] for h in sorted(candidates, reverse=True)[:8]]

    def open_file(self, fid):
        data = self._drive(
            "/file/download", body={"fids": [fid]}, error="夸克暂不允许读取此文件，请在夸克客户端查看"
        ).get("data")
        if not isinstance(data, list) or not data:
            raise ValueError(INVALID)
        row = _object(data[0])
        url = _value(row.get("download_url"))
        if not _valid_url(url) or str(row.get("fid", fid)) != fid:
            raise ValueError("无法安全打开此文件，请使用夸克客户端查看")
        return url, _value(row.get("file_name"))


def open_stream(url, cookies, byte_range, *, pool, playlist=False):
    """Retry one transient GET before headers. Never replay a cloud write or a denial."""
    if not _valid_url(url):
        raise ValueError(INVALID)
    headers = {"Range": byte_range} if byte_range else {}
    if playlist:
        headers["Accept-Encoding"] = "gzip, deflate"
    for attempt in range(2):
        try:
            request = _request(url, None, cookies, headers=headers)
            response = pool.handle_request(request)
            response.request = request
            if response.status_code in (200, 206, 416):
                return response
            response.close()
            if not attempt and response.status_code in (502, 503, 504):
                continue
            raise ValueError("文件链接已失效或网盘限制访问，请重新打开")
        except (httpx.HTTPError, httpx.InvalidURL, OSError, UnicodeError) as exc:
            if not attempt and isinstance(
                exc, (httpx.ReadError, httpx.RemoteProtocolError, httpx.ConnectError)
            ):
                continue
            raise ValueError(NETWORK_ERROR) from None


UNSUPPORTED_HLS = "暂不支持该分段格式，请切换版本或在夸克客户端中播放"


def parse_playlist(url, body):
    """Accept simple, clear MPEG-TS VOD playlists only. Rebuild all output.

    Never forward provider URLs, comments, metadata, nested playlists, encryption
    directives, or arbitrary attributes to the player.
    """
    try:
        lines = [s.strip() for s in body.decode("utf-8-sig").splitlines() if s.strip()]
    except UnicodeError:
        raise ValueError(UNSUPPORTED_HLS) from None
    if not _valid_url(url) or not lines or lines[0] != "#EXTM3U" or lines[-1] != "#EXT-X-ENDLIST":
        raise ValueError(UNSUPPORTED_HLS)
    durations, segments = [], []
    for line in lines[1:-1]:
        if line.startswith("#EXTINF:"):
            marker = re.fullmatch(r"#EXTINF:(\d{1,3}(?:\.\d{1,9})?)(?:,.*)?", line)
            if not marker or len(durations) != len(segments) or not 0 < float(marker[1]) <= 180:
                raise ValueError(UNSUPPORTED_HLS)
            durations.append(marker[1])
        elif line.startswith("#"):
            if line.startswith("#EXT") and not re.fullmatch(
                r"#EXT-X-(?:(?:VERSION|MEDIA-SEQUENCE|TARGETDURATION):\d{1,12}|PLAYLIST-TYPE:VOD|"
                r"ALLOW-CACHE:(?:YES|NO)|INDEPENDENT-SEGMENTS)",
                line,
            ):
                raise ValueError(UNSUPPORTED_HLS)
        else:
            try:
                target = urljoin(url, line)
            except ValueError:
                raise ValueError(UNSUPPORTED_HLS) from None
            if (
                not _valid_url(target)
                or len(target) > 8192
                or len(segments) >= 20000
                or len(durations) != len(segments) + 1
                or "#" in target
            ):
                raise ValueError(UNSUPPORTED_HLS)
            segments.append(target)
    if not segments or len(durations) != len(segments):
        raise ValueError(UNSUPPORTED_HLS)
    return durations, segments


def read_playlist(url, cookies, *, pool):
    res = open_stream(url, cookies, "", pool=pool, playlist=True)
    try:
        data = bytearray()
        if res.status_code != 200:
            raise ValueError(UNSUPPORTED_HLS)
        for b in res.iter_bytes():
            if len(data) + len(b) > 4 * 1024 * 1024:
                raise ValueError(UNSUPPORTED_HLS)
            data.extend(b)
        return parse_playlist(url, data)
    except (httpx.HTTPError, OSError):
        raise ValueError(NETWORK_ERROR) from None
    finally:
        res.close()


def local_playlist(key, durations):
    from math import ceil

    window = ceil(max(map(float, durations)))
    output = [
        "#EXTM3U",
        "#EXT-X-VERSION:3",
        "#EXT-X-PLAYLIST-TYPE:VOD",
        f"#EXT-X-TARGETDURATION:{window}",
        "#EXT-X-MEDIA-SEQUENCE:0",
    ]
    for n, duration in enumerate(durations):
        output.extend((f"#EXTINF:{duration},", f"/api/quark/media/{key}?part={n}"))
    return "\n".join([*output, "#EXT-X-ENDLIST", ""])
