"""Resolve the selected video's own text tracks and nearby sidecars, without public lookups."""

import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from urllib.parse import urlsplit

import httpx

from . import quark, quark_stream, quark_timed_text
from .quark_titles import EP, SE, SEASON, TECH, episode_of, key, norm, year_of

MAX_BYTES = 3 * 1024 * 1024
EXT = re.compile(r"\.(srt|vtt|ass|ssa)$", re.I)
SUBDIR = re.compile(
    r"(?:字幕(?:文件|组)?|外挂字幕|中[英文]字幕|简繁字幕|备用字幕|subs?|subtitles?|captions?)", re.I
)
HARD = re.compile(r"硬[简繁簡]?[中英字]|硬字幕|内嵌(?:中|双|字)|(?:^|[. _-])hardsub(?:bed)?\b", re.I)
COPY = re.compile(r"\s*[\(（]\d{1,3}[\)）]\s*$")
TAG = re.compile(
    r"(?i)(?:[. _\-\[\]【】()]+(?:zh(?:[._-]?(?:hans|hant|cn|tw|hk))?|cn|chs|cht|chi|zho|"
    r"en|eng|english|chinese|sc|tc|de|deu|ger|jp|ja|jpn|fr|fra|fre|es|spa|kr|ko|kor|"
    r"chs[&+_-]?eng|eng[&+_-]?ch[st]|cht[&+_-]?eng|bilingual|forced|sdh|cc|default|full|utf-?8|gbk|gb2312)|[. _\-\[\]【】()]*(?:简体中文?|繁体中文?|简体|繁体|"
    r"中英双[字语]|中英|英中|英[文语]|中文|中字|简中|繁中|双语|双字|字幕|官方中字|简英|繁英))[\]】)]*$"
)
LANGUAGES = (
    (
        r"中英|英中|简英|繁英|簡英|雙語|双语|双字|bilingual|(?:ch[st]|zh(?:-cn)?|简中|繁中)[^a-z]{0,4}eng?(?![a-z])|(?<![a-z])eng?[^a-z]{0,4}(?:ch[st]|zh|简中|繁中)",
        "zh",
        "中英双语",
    ),
    (r"简中|简体|簡體|简字|(?<![a-z])(?:zh[._-]?(?:hans|cn)|chs|cn|sc)(?![a-z])", "zh-Hans", "简体中文"),
    (r"繁中|繁体|繁體|繁字|(?<![a-z])(?:zh[._-]?(?:hant|tw|hk)|cht|tc)(?![a-z])", "zh-Hant", "繁体中文"),
    (r"中文|中字|(?<![a-z])(?:chi|zho|zh|chinese)(?![a-z])", "zh", "中文"),
    (r"英文|英语|(?<![a-z])(?:en|eng|english)(?![a-z])", "en", "英语"),
    (r"德语|德文|(?<![a-z])(?:de|ger|deu)(?![a-z])", "de", "德语"),
    (r"日语|日文|(?<![a-z])(?:ja|jp|jpn)(?![a-z])", "ja", "日语"),
    (r"韩语|韩文|(?<![a-z])(?:ko|kr|kor)(?![a-z])", "ko", "韩语"),
    (r"法语|法文|(?<![a-z])(?:fr|fra|fre)(?![a-z])", "fr", "法语"),
    (r"西班牙语|(?<![a-z])(?:es|spa)(?![a-z])", "es", "西班牙语"),
)


def language(s):
    for pattern, lang, label in LANGUAGES:
        if re.search(pattern, s, re.I):
            return lang, label
    return "und", "原字幕"


def stem(name):
    value = norm(name).rpartition(".")[0]
    value = COPY.sub("", value)
    for _ in range(6):
        short = TAG.sub("", value)
        if short == value:
            break
        value = short
    return value.strip(" ._-")


def signature(value):
    # Compare release-independent names, but never discard a sequel number.
    clean = TECH.split(value, 1)[0]
    if year := year_of(clean):
        clean = clean.split(str(year))[0]
    return key(clean)


def series_name(value):
    for pattern in (SE, SEASON, EP):
        marker = pattern.search(value)
        if marker:
            return signature(value[: marker.start()])
    return signature(re.sub(r"(?<!\d)\d{1,3}$", "", TECH.split(value, 1)[0].rstrip(" ._-")))


def match(video, sub, only_video=False):
    """Strict name first, then the same episode or film in another encoding."""
    a, b = stem(video), stem(sub)
    if a and key(a) and key(a) == key(b):
        return 4
    if not key(b):
        return 1 if only_video else 0
    if year_of(a) and year_of(b) and year_of(a) != year_of(b):
        return 0
    sa, ea, strict_a = episode_of(a)
    sb, eb, strict_b = episode_of(b)
    if strict_a or strict_b:
        if not ea or ea != eb:
            return 0
        if sa != sb and (SE.search(a) or SEASON.search(a)) and (SE.search(b) or SEASON.search(b)):
            return 0
        ta, tb = series_name(a), series_name(b)
        if ta and tb and ta != tb and not (ta.isdigit() or tb.isdigit()):
            return 0
        return 3 if (sa, ea) == (sb, eb) else 2
    if ea and eb and ea != eb:
        return 0
    x, y = signature(a), signature(b)
    if len(x) >= 2 and x == y:
        return 3 if year_of(a) == year_of(b) else 2
    if only_video and re.fullmatch(
        r"(?i)简体|繁体|中字|中文|字幕|简中|繁中|中英|双语|english|chs|cht|eng|zh[-_.]?cn|subs?", b
    ):
        return 1
    return 0


@dataclass
class Track:
    name: str
    lang: str
    label: str
    rank: int
    fid: str = field(default="", repr=False)
    url: str = field(default="", repr=False)

    def public(self, index):
        return {
            "index": index,
            "name": self.name,
            "language": self.lang,
            "label": self.label,
            "source": "stream" if self.url else "folder",
        }


def embedded(data):
    """Only text tracks explicitly supplied with an accessible playback variant."""
    lists = [data.get("subtitle_list")]
    for variant in data.get("video_list") or []:
        if not isinstance(variant, dict) or variant.get("accessable") is not True:
            continue
        info = variant.get("video_info")
        if not isinstance(info, dict) or info.get("success") is False:
            continue
        streams = info.get("streams")
        if isinstance(streams, dict):
            lists.append(streams.get("subtitle_stream_list"))
        lists.append(info.get("subtitle_list"))
    tracks, seen = [], set()
    for rows in lists:
        if not isinstance(rows, list):
            continue
        for row in rows[:32]:
            if not isinstance(row, dict) or row.get("accessable") is False or row.get("success") is False:
                continue
            url = row.get("subtitle_url") or row.get("url")
            if not isinstance(url, str) or len(url) > 8192 or not quark._valid_url(url) or url in seen:
                continue
            fmt = str(row.get("format") or row.get("codec_name") or "").lower()
            fmt = {"webvtt": "vtt", "subrip": "srt"}.get(fmt, fmt)
            if not EXT.fullmatch("." + fmt):
                fmt = PurePosixPath(urlsplit(url).path).suffix[1:].lower()
            if not EXT.fullmatch("." + fmt):
                continue
            seen.add(url)
            lang, label = language(" ".join(str(row.get(k) or "") for k in ("language", "lang", "title")))
            tracks.append(Track(label + "." + fmt, lang, label, 5, url=url))
    return tracks[:16]


def nearby(rows, video, single=False):
    found = {}
    for row in rows:
        name = row["name"]
        if not EXT.search(name) or row["kind"] != "subtitle" or row["size"] > MAX_BYTES:
            continue
        score = match(video, name, single)
        if not score:
            continue
        base, _, suffix = name.rpartition(".")
        # Quark gives a second save of a same-named file an (n) suffix.
        ident = (COPY.sub("", norm(base)).casefold(), suffix.lower(), row["size"])
        if ident in found and COPY.search(norm(base)):
            continue
        lang, label = language(base[len(stem(name)) :]) if stem(name) else language(base)
        if lang == "und":
            lang, label = language(base)
        found[ident] = Track(name, lang, label, score, fid=row["fid"])
    return list(found.values())


def _siblings(client, fid, name, hint):
    """Locate even videos already indexed by releases that stored no parent ID."""

    def folder(parent, limit):
        items = []
        for n in range(1, limit + 1):
            page = client.files(parent, "", n)
            items.extend(page["items"])
            if not page["has_more"]:
                return items, True
        return items, False

    parent = hint
    if not parent:
        if not name:
            return []
        hits = client.files("0", name[:80], 1)["items"]
        parent = next((item.get("parent") for item in hits if item["fid"] == fid), None)
    if not parent:
        return []
    rows, complete = folder(parent, 6)
    vid = next((row for row in rows if row["fid"] == fid and row["kind"] == "video"), None)
    if not vid:
        if hint:
            return _siblings(client, fid, name, "")
        return []
    single = complete and sum(r["kind"] == "video" for r in rows) == 1
    dirs = [r["fid"] for r in rows if r["kind"] == "folder" and SUBDIR.fullmatch(norm(r["name"]))]
    for subdir in dirs[:2]:
        rows.extend(folder(subdir, 3)[0])
    return nearby(rows, vid["name"], single)


def _preview_languages(client, variant, duration, deadline):
    """Read only bounded, validated ranges of the authorized preview's index."""
    block, base, identity, remaining = b"", 0, None, 5

    def read(start, length):
        nonlocal block, base, identity, remaining
        if base <= start and start + length <= base + len(block):
            return block[start - base : start - base + length]
        if remaining <= 0 or length > 1280 * 1024 or time.monotonic() >= deadline:
            raise ValueError
        remaining -= 1
        end = start + max(2048, length) - 1
        response = quark.open_stream(variant["url"], client.cookies, f"bytes={start}-{end}", pool=client.pool)
        try:
            span = quark_stream.byte_window(response)
            tag = response.headers.get("etag", "")
            if not span or response.status_code != 206 or not tag or tag.startswith("W/"):
                raise ValueError
            if span[:2] != (start, min(end, span[2] - 1)) or span[1] < start + length - 1:
                raise ValueError
            if identity is not None and identity != (span[2], tag):
                raise ValueError
            identity = (span[2], tag)
            data = bytearray()
            for piece in response.iter_bytes(65536):
                if time.monotonic() >= deadline or len(data) + len(piece) > span[1] - start + 1:
                    raise ValueError
                data.extend(piece)
            if len(data) != span[1] - start + 1:
                raise ValueError
            base, block = start, bytes(data)
            return block[:length]
        except (httpx.HTTPError, OSError):
            raise ValueError from None
        finally:
            response.close()

    return quark_timed_text.languages(read, duration)


def edition_label(client, file, deadline):
    """Return a hint only for this exact file, never infer a track from a neighbour's name."""
    variants = client.play(file["fid"])
    name = client.play_name or file["name"]
    tracks = list(client.play_tracks)
    if HARD.search(name):
        return "画面自带"
    if any(t.label == "中英双语" for t in tracks):
        return "中英双语"
    text = next((v for v in reversed(variants) if v["mime"] == "video/mp4" and v.get("has_subtitles")), None)
    codes = _preview_languages(client, text, file["duration"], deadline) if text else set()
    if codes == {"zh", "en"}:
        return "中英双语"
    if time.monotonic() >= deadline:
        raise ValueError
    tracks.extend(_siblings(client, file["fid"], name, file.get("parent", "")))
    codes.update(t.lang.split("-")[0] for t in tracks)
    if any(t.label == "中英双语" for t in tracks) or {"zh", "en"} <= codes:
        return "中英双语"
    if "zh" in codes:
        return next((t.label for t in tracks if t.lang.startswith("zh")), "中文")
    return ""


class Captions:
    """A short-lived capability. No signed URL, file key or cookie leaves the server."""

    def __init__(self, fid, parent, name, tracks):
        self.fid, self.parent, self.name = fid, parent, name
        self.lock = threading.Lock()
        self.tracks = tracks
        self.ready = False

    def discover(self, client):
        with self.lock:
            if not self.ready:
                try:
                    rows = _siblings(client, self.fid, self.name, self.parent)
                except ValueError:
                    if not self.tracks:
                        raise
                    rows = []
                self.tracks.extend(rows)
                self.tracks.sort(
                    key=lambda t: (
                        t.label != "中英双语",
                        not t.lang.startswith("zh"),
                        -t.rank,
                        t.lang == "zh-Hant",
                        t.lang != "zh-Hans",
                        t.name,
                    )
                )
                self.tracks = self.tracks[:24]
                self.ready = True
            return {
                "tracks": [t.public(i) for i, t in enumerate(self.tracks)],
                "hard": bool(HARD.search(self.name)),
            }

    def read(self, client, index):
        with self.lock:
            if not self.ready or not 0 <= index < len(self.tracks):
                raise ValueError("字幕列表已更新，请重新打开视频")
            track = self.tracks[index]
        url = track.url
        if not url:
            url, name = client.open_file(track.fid)
            if not EXT.search(name):
                raise ValueError("字幕文件已变化，请重新选择")
        response = quark.open_stream(url, client.cookies, "", pool=client.pool)
        try:
            if (
                response.status_code != 200
                or quark.number(response.headers.get("content-length")) > MAX_BYTES
            ):
                raise ValueError("无法读取字幕或文件过大")
            content = bytearray()
            for piece in response.iter_bytes(65536):
                if len(content) + len(piece) > MAX_BYTES:
                    raise ValueError("字幕文件超过 3 MB")
                content.extend(piece)
        except (httpx.HTTPError, OSError):
            raise ValueError("无法读取字幕，请重新尝试") from None
        finally:
            response.close()
        for codec in ("utf-8-sig", "utf-16", "gb18030", "big5"):
            if codec == "utf-16" and not content.startswith((b"\xff\xfe", b"\xfe\xff")):
                continue
            try:
                text = content.decode(codec)
                if "\x00" not in text:
                    return {"text": text}
            except UnicodeError:
                pass
        raise ValueError("无法识别字幕编码，请选择文本字幕")
