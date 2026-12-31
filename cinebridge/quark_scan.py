"""Read directory listings only, without opening any video or making changes in Quark."""

import re
import unicodedata
from collections import deque

VIDEO_SUFFIX = re.compile(r"\.(?:mp4|mkv|avi|m4v|mov|ts|m2ts|wmv|webm|flv|rmvb|mpg|mpeg)$", re.I)
MEDIA_ROOT = re.compile(
    r"(?:我的|高清|超清|4k|蓝光|私人|收藏|经典|家庭|云端|华语|外语|欧美|国产|日韩|港台)*"
    r"(电影|影片|影库|影片库|影视|影音|影视库|片库|电影库|电视剧|电视|剧|剧集|美剧|日剧|英剧|港剧|韩剧|"
    r"动画剧集|动画连续剧|国剧|台剧|短剧|连续剧|动画电影|动画|动漫|国漫|日漫|番剧|纪[录錄]片|记录片|documentar(?:y|ies)|movies?|films?|cinema|tvshows?|tv|series|anime|media)"
    r"(?:资源|合集|收藏|备份|下载|库|4k|1080p|高清|专区|网盘|片)?",
    re.I,
)
CREATOR_ROOT = re.compile(
    r"(?:(?:b站|哔哩哔哩|bilibili)(?:up主?)?|up主)(?:的)?(?:专属|付费|充电|会员|收藏|限定|视频|合集|频道|课程|专栏)*"
    r"|(?:充电|付费)(?:视频|专栏)(?:合集|收藏)?",
    re.I,
)
ANIMATION = re.compile(r"^(?:动画剧集|动画连续剧|动画电影|动画|动漫|国漫|日漫|番剧|anime)$", re.I)
EXTRA = re.compile(
    r"^(?:extras?|trailers?|sample[s]?|featurettes?|behind the scenes|ncop|nced|interviews?|concerts?|"
    r"预告片?|宣传片|花絮|片头片尾|拍摄花絮|特典|海报|删减片段|写真|扫描图|原声带|原声音乐|ost|"
    r"dmdata|appdata|gamedata|node_modules|clipinf|auxdata|bdjo|字幕(?:文件)?|附件|剧照|素材|__macosx|回收站|备用字幕|菜单|预览|彩蛋|广告|课件|网课|教程|游戏|安装包)$",
    re.I,
)
INBOX = re.compile(
    r"(?i)^(?:(?:我的|夸克|来自|通过|网盘|好友|他人|别人|收到的|转存的|手机|迅雷|BT|磁力链?|离线|批量|云|网络|分享|下载|保存在|已|共享|高清|综合)*"
    r"(?:分享|转存|云收藏|收藏|下载|视频|资源|影音|影视|电影|剧集|BT)(?:的?文件夹|的?文件|目录|合集|专区|包|备份|收藏|转存)?"
    r"|cloud|videos?|downloads?|incoming|watch|shared|inbox|torrents?|files?|medialibrary)$"
)
PRIVATE = re.compile(
    r"(?i)工作资料|个人资料|隐私|家人|家庭录像|毕业照|家庭相册|相册|备份|录屏|屏幕录像|工作文件|合同|账单|证件|"
    r"简历|通讯录|微信|网课|教程|培训|安装包|学习资料|手机照片|婚礼|监控|相机|^工作$|^资料$|^课程$|"
    r"^(?:dcim|camera|private|photos?|screenshots?|backups?|documents?|work|office|system|personal|games?|android|pictures?)$"
)
CAMERA = re.compile(
    r"(?i)^(?:IMG|DSC|VID|DJI|GOPR|PXL|MVIMG|WX|Screen[ _]?Recording|recording|mmexport)[-_\d ]"
)


def inbox(name):
    key = re.sub(r"[\W_]+", "", name)
    return len(key) <= 60 and bool(INBOX.fullmatch(key))


MAX_REQUESTS = 3000
MAX_VIDEOS = 50000
MAX_DEPTH = 15


def family(name):
    name = unicodedata.normalize("NFKC", name).casefold()
    name = re.sub(r"[\W_]+", "", name)
    if CREATOR_ROOT.fullmatch(name):
        return "creator"
    m = MEDIA_ROOT.fullmatch(name)
    if not m:
        return ""
    marker = m[1]
    if re.fullmatch(r"纪[录錄]片|记录片|documentar(?:y|ies)", marker):
        return "documentary"
    if re.fullmatch(r"动画电影|电影库?|影片库?|影库|movies?|films?|cinema", marker):
        return "movie"
    if re.search(r"剧|电视|tv|series|番剧", marker):
        return "series"
    return "auto"


class ScanLimit(Exception):
    """Deliberately stop an oversized scan, rather than calling it complete."""


def scan(fetch, roots=None, *, pinned=(), tick=lambda stats: None, retry=lambda: None):
    """Prefer media roots and download folders. Fall back to safe, unclassified roots.

    fetch returns a validated Quark listing. It owns request pacing and cancellation.
    Retain paths only in the local encrypted catalog builder, never in metadata requests.
    """
    stats = {"folders": 0, "requests": 0, "videos": 0, "skipped": 0, "errors": 0, "limited": False}
    videos, sources, seen = [], [], set()

    def pages(fid):
        page = 1
        previous = None
        while True:
            if stats["requests"] >= MAX_REQUESTS:
                raise ScanLimit()
            stats["requests"] += 1
            tick(stats.copy())
            try:
                result = fetch(fid, page)
            except (ValueError, OSError):
                retry()
                try:
                    result = fetch(fid, page)
                except (ValueError, OSError):
                    stats["errors"] += 1
                    return
            entries = result["items"]
            marker = tuple(entry["fid"] for entry in entries)
            if previous == marker:
                stats["errors"] += 1
                return
            yield from entries
            if not result["has_more"] or not entries:
                break
            previous = marker
            page += 1

    pending, fallback = deque(), []
    preferred = {r["folder"]: r for r in pinned}
    known = set()
    loose = set()

    def add_root(root, discover=False):
        if root["folder"] in known:
            return
        known.add(root["folder"])
        sources.append(root)
        if discover:
            loose.add(root["folder"])
        pending.append((root["folder"], root, ()))

    def collect(row, root, path, parent):
        name = row["name"]
        if row["kind"] != "video" and not VIDEO_SUFFIX.search(name):
            return
        if name.startswith(".") or CAMERA.search(name):
            return
        if len(videos) >= MAX_VIDEOS:
            raise ScanLimit()
        group, root_name = root["kind"], root["name"]
        if group == "auto":
            group = family(root_name) or group
        relative = path
        if group != "creator":
            for i, part in enumerate(path):
                tag = family(part)
                if tag == "creator":
                    group, relative, root_name = tag, path[i + 1 :], part
                    break
                if tag == "documentary" or (group == "auto" and tag):
                    group = tag
        videos.append(
            {
                **row,
                "parent": parent,
                "path": list(relative),
                "source": root["folder"],
                "family": group,
                "root_name": root_name,
                "loose": root["folder"] in loose and group == "auto",
                "animation": any(ANIMATION.fullmatch(p.strip()) for p in (root["name"], *path)),
            }
        )
        stats["videos"] = len(videos)

    try:
        named = False
        if roots is None:
            for pin in pinned:
                add_root(pin)
            loose.add("0")
            for row in pages("0"):
                name = row["name"].strip()
                if row["kind"] != "folder":
                    if not PRIVATE.search(name):
                        collect(row, {"name": "网盘根目录", "kind": "auto", "folder": "0"}, (), "0")
                    continue
                if name.startswith(".") or EXTRA.fullmatch(name) or row["fid"] in preferred:
                    continue
                kind = family(name)
                folder = {"folder": row["fid"], "name": row["name"], "kind": kind or "auto"}
                if kind:
                    named = True
                    add_root(folder)
                elif not PRIVATE.search(name):
                    if inbox(name):
                        add_root(folder, True)
                    else:
                        fallback.append(folder)
        else:
            for root in roots:
                add_root(root)
        if not named:
            for folder in fallback:
                add_root(folder, True)
            fallback = []
        while pending or fallback:
            if not pending:
                if any(r["source"] != "0" for r in videos):
                    break
                for folder in fallback:
                    add_root(folder, True)
                fallback = []
                if not pending:
                    break
            directory, root, path = pending.popleft()
            if directory in seen:
                continue
            seen.add(directory)
            stats["folders"] += 1
            for row in pages(directory):
                name = row["name"]
                if row["kind"] == "folder":
                    if (
                        name.startswith(".")
                        or EXTRA.fullmatch(name.strip())
                        or (root["folder"] in loose and PRIVATE.search(name) and not family(name))
                    ):
                        stats["skipped"] += 1
                    elif len(path) >= MAX_DEPTH:
                        stats["limited"] = True
                    else:
                        pending.append((row["fid"], root, (*path, name)))
                else:
                    collect(row, root, path, directory)
    except ScanLimit:
        stats["limited"] = True
    tick(stats.copy())
    return {"sources": sources, "files": videos, "stats": stats}
