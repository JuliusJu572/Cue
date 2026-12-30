"""Local channel and issue titles. Creator data never goes to a film search provider."""

import re
import unicodedata
import uuid

from .quark_scan import VIDEO_SUFFIX, family

DATE = re.compile(r"^[【\[(]?(20\d{2})[-.年](\d{1,2})[-.月](\d{1,2})日?[】\])]?\s*")
ISSUE = re.compile(r"[【\[]([^】\]\d]{0,36}?)[ .·#第_-]*(\d{1,4})期?[】\]]", re.I)
BADGE = re.compile(
    r"^[「【\[(]?(?:B站|哔哩哔哩|bilibili|充电|付费|专属|限定|会员|独享)+(?:视频)?[」】\])]?\s*", re.I
)
TECH = re.compile(
    r"(?i)(?:[\s_.·-]*[\[【(]?\s*(?:[248]K|(?:2160|1080|720)[pi]|超清|高清|原画|高码率|AV0?1|"
    r"H\.?26[45]|HEVC|备用版本|备份|副本|收藏版|合集)[\]】)]?)+[\s._-]*$"
)
PUNCT = " ·.-_:：|【】[]()「」"


def tidy(title):
    title = unicodedata.normalize("NFKC", title).strip()
    title = re.sub(r"(?i)(?:tg\s*@|https?://|www\.|公众号[ :：]).*$", "", title)
    title = re.sub(r"\s*\(\d{1,2}\)$", "", title)
    return TECH.sub("", title).strip(" ._-")


def channel(raw):
    text = tidy(raw).strip(PUNCT)
    text = re.sub(r"(?i)^(?:up主|up|b站)\s*[:：·_-]\s*", "", text)
    text = re.sub(r"(?:的)?(?:付费|充电|专属|会员|限定|视频|合集)+$", "", text)
    return re.split(r"带你(?:读懂|看懂|走进|认识)", text, 1)[0].strip(PUNCT)[:64]


def identify(f):
    stem = unicodedata.normalize("NFKC", VIDEO_SUFFIX.sub("", f["name"])).strip()
    root = f.get("root_name", "")
    path = f["path"]
    text = BADGE.sub("", stem)
    date = DATE.match(text)
    stamp = ""
    if date:
        stamp = f"{date[1]}-{int(date[2]):02d}-{int(date[3]):02d}"
        text = text[date.end() :]
    marker = next((m for m in ISSUE.finditer(text) if m[2] not in ("1080", "2160", "720")), None)
    tag = marker[1].strip(PUNCT) if marker else ""
    if root and family(root) != "creator":
        creator = channel(root)
    elif path:
        creator = channel(path[0])
    else:
        creator = channel(tag)
    creator = creator or "B站精选"
    number = int(marker[2]) if marker else 0
    if marker:
        # Most uploads end in 【频道名 12】 followed by release / contact tags.
        left = text[: marker.start()].strip(PUNCT)
        text = left or text[marker.end() :]
    else:
        explicit = re.search(r"第\s*(\d{1,4})\s*期", text)
        if explicit:
            number = int(explicit[1])
            text = text[: explicit.start()] + text[explicit.end() :]
    text = tidy(text)
    text = re.sub(r"(?i)[-_]\d+_x_\d+_?$", "", text)
    text = text.replace(f"【{creator}】", "").replace(f"[{creator}]", "")
    text = re.sub(rf"^{re.escape(creator)}[\s._-]+|[\s._-]*{re.escape(creator)}$", "", text)
    text = re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", text)
    text = re.sub(r"【([^】]+)】$", r"（\1）", text.strip(" ·.-_:：|"))
    text = text.strip(" ·.-_:：|")[:160]
    if not text or text == creator:
        text = stamp or ("" if number else "未命名视频")
    series = ""
    for name in path:
        cleaned = tidy(name).strip(PUNCT)
        if cleaned.startswith(creator + "带你"):
            series = cleaned
            break
    return creator, number, text, stamp, series


def add_channel(entries, f, media):
    title, number, text, stamp, album = identify(f)
    uid = uuid.uuid5(uuid.NAMESPACE_URL, "cue-quark/creator/" + title.casefold()).hex
    group = entries.setdefault(
        uid,
        {
            "id": uid,
            "kind": "series",
            "section": "creator",
            "title": title,
            "year": 0,
            "files": [],
            "updated": 0,
            "aliases": [],
        },
    )
    if album and album not in group["aliases"]:
        group["aliases"].append(album)
    group["updated"] = max(group["updated"], f["updated"])
    # Never use a sequence number alone: two different topics can share a number.
    name = re.sub(r"[\W_]+", "", text.casefold()) or stamp or f["fid"]
    token = uuid.uuid5(uuid.UUID(uid), f"{album}/{number}/{name}").hex
    media.update(season=1, episode=number, topic=text, date=stamp, album=album, slot=token)
    group["files"].append(media)


def join_dated_editions(files):
    """Fill a missing title only when every independent piece of evidence agrees."""
    by_issue = {}
    for f in files:
        if f["episode"] and f["date"] and f["duration"] and f["size"]:
            group = f["album"], f["episode"], f["date"], f["duration"], f["size"]
            by_issue.setdefault(group, []).append(f)
    for variants in by_issue.values():
        titled = {v["slot"]: v for v in variants if v["topic"] != v["date"]}
        if len(titled) == 1:
            other = next(iter(titled.values()))
            for f in variants:
                if f["topic"] == f["date"]:
                    f.update(slot=other["slot"], topic=other["topic"])
