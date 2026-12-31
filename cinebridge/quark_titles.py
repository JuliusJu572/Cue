"""Convert Quark filename metadata into films, seasons and episode choices, entirely locally."""

import re
import unicodedata
import uuid
from collections import defaultdict

from .quark_creators import add_channel, join_dated_editions
from .quark_scan import EXTRA, VIDEO_SUFFIX, family, inbox

CJK = r"\u3400-\u9fff"
NUM = "0-9〇零一二三四五六七八九十百两"
SE = re.compile(r"(?i)(?<![a-z])s(?:eason)?[ ._-]*(\d{1,2})[ ._-]*e(?:p(?:isode)?)?[ ._-]*(\d{1,4})(?!\d)")
SEASON = re.compile(
    rf"(?i)(?:第\s*)?([{NUM}]{{1,3}})\s*[季部]|(?<![a-z])s(?:eason)?[ ._-]*(\d{{1,2}})(?![0-9a-z])"
)
PACK = re.compile(
    rf"(?i)(?<!\d)(?:(?:第|[Ss]|season)\s*)?[{NUM}]{{1,2}}\s*(?:[-~—–到至+、&]+)\s*(?:[Ss]|第)?\s*"
    rf"[{NUM}]{{1,2}}(?:\s*[季部])?(?!\d)"
)
EP = re.compile(
    rf"(?i)(?:第\s*)?([{NUM}]{{1,4}})\s*[集話话回]|(?<![a-z])e(?:p(?:isode)?)?[ ._-]*(\d{{1,4}})(?![a-z0-9])"
)
YEAR = re.compile(r"(?<!\d)(18[89]\d|19\d\d|20[0-3]\d)(?!\d|[pPiI]|[xX×*]\d)")
TECH = re.compile(
    r"(?i)(?<![a-z])(?:[248]K(?:UHD)?|(?:BD|HD|WEB)?(?:2160|1080|720|576|480|4320)[pi]?|UHD|BDMV|"
    r"blu[ .-]?ray|[bh]d(?:rip|tv|remux)|remux|web[ .-]?(?:dl|rip)|dvdrip|DVD|IMAX|HDR10?\+?|HDR|"
    r"HEVC|AV1|DTS|[hx][. ]?26[45]|10bit|DDP?5|AAC|Atmos|TrueHD|Dolby|\d+(?:\.\d+)?\s*GB)(?![a-z0-9])"
    r"|双语字幕|中英双[字语]|国粤双语|国语配音|国语中字|粤语中字|简繁双语|简繁中字|中文字幕|内封|"
    r"官方中字|特效字幕|高码率|无删减|导演剪辑版|加长版|收藏版|蓝光|超清|高清修复|杜比视界|高帧率"
)
TYPE_TAG = re.compile(
    r"^(?:美剧|港剧|日剧|韩剧|英剧|国产剧?|电视剧|悬疑|喜剧|动作|犯罪|奇幻|国漫|动漫|动画|纪录片|"
    r"经典|全集|电影|剧集|完结|中字|字幕|国语|粤语|中字版|双语|未删减|新片|欧美|日韩|大陆|"
    r"已完结|更新中|高清|完整版|珍藏版|原盘|收藏|全\d+[季集]|\d+集全|原声|含字幕|IMDB|BD|HD)$",
    re.I,
)
SKIP = re.compile(
    r"(?i)(?:^|[\W_])(?:sample|trailer|proof|preview|teaser|behind.the.scenes|credits?|extras?|"
    r"op\d?|ed\d?|ncop|nced|making.of|promo|interview|featurette|bonus|mv)(?:$|[\W_])"
    r"|预告片|花絮|宣传片|样片|片头曲|片尾曲|特辑|预告$|删减片段|拍摄现场|导演访谈|制作特辑|"
    r"片段合集|片头片尾|精彩片段|扫码关注|安装说明|广告视频|使用说明|网盘教程|下载说明"
)
SPECIAL = re.compile(r"(?i)特别篇|圣诞节|番外篇|(?:^|[._ -])special(?:[._ -]|$)")
PERSONAL = re.compile(
    r"(?i)课程|网课|讲座|调研室|带你读懂|教程|教学|入门到|学习资料|培训|师傅|从月入|涨粉|自媒体|训练营|讲解|"
    r"公开课|教你|课时|必修|面试|录屏|屏幕录制|作业|手机备份|婚礼录像|监控|录像机|"
    r"^20\d\d[-.]\d\d[-.]\d\d|^.*(?:个人视频|视频[248]K)$|^(?:IMG|DSC|VID|DJI|GOPR|PXL|MVIMG|WX|Screen[ _]?Recording|recording|mmexport)[-_\d ]"
)
GENERIC = re.compile(
    r"(?i)^(?:正片|国语|英语|原声|中英|中文|英文|双语|中字|繁体|简体|内封|高码|高清|完整版|全季|全集|"
    r"完结|全\d+[季集]|\d+集全|剧集|(?:第)?[0-9〇零一二三四五六七八九十两]+[部季集]|"
    r"SE?\d{1,2}|Season ?\d+|EP?\d+|video|stream|disc[ _]?\d*|cd[ _]?\d*|part ?\d*|"
    r"MP4|MKV|BDMV|BD|TV|DVD|DVD\d|WEB|HD|UHD|\d+[pP]|[248]K|\d{1,3}|[a-z0-9]{17,})$"
)


def norm(s):
    s = unicodedata.normalize("NFKC", str(s))
    return re.sub(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]", "", s).strip()


def key(s):
    return re.sub(r"[\W_]", "", norm(s).casefold())


def chinese_number(token):
    if token.isdecimal():
        return int(token)
    s = token.translate(str.maketrans("零〇一二三四五六七八九两", "001234567892"))
    if "百" in s:
        a, _, b = s.partition("百")
        return 100 * int(a or 1) + chinese_number(b.lstrip("0"))
    if "十" in s:
        a, _, b = s.partition("十")
        return int(a or 1) * 10 + int(b or 0)
    return int(s or 0)


def _num(match):
    try:
        return chinese_number(match[1] or match[2])
    except (ValueError, TypeError):
        return 0


def year_of(s):
    marked = re.search(r"[（(\[【](1[89]\d{2}|20[0-3]\d)(?:[)）\]】]|\s*[-–])", s)
    if marked:
        return int(marked[1])
    years = list(YEAR.finditer(s))
    if len(years) > 1 and not re.fullmatch(r"\s*[-~–至]\s*", s[years[0].end() : years[1].start()]):
        # A year may itself be a title, or part of one, before a release year.
        return int(years[-1][1])
    for m in years:
        if m.start() > 0 and s[: m.start()].endswith(("请回答", "Reply ")):
            continue
        if m.start() == 0 and (not s[m.end() :].strip(". -_") or TECH.match(s[m.end() :].lstrip(". -_"))):
            continue
        return int(m[1])
    return 0


def episode_of(name, path=(), serial=True):
    """Return (season, episode, explicit marker). Numeric release years are never episode numbers."""
    name = norm(VIDEO_SUFFIX.sub("", name))
    m = SE.search(name)
    if m:
        return int(m[1]), int(m[2]), True
    m = re.search(r"(?i)(?<!\d)(\d{1,2})x(\d{1,3})(?!\d)", name)
    if m and int(m[1]) < 40:
        return int(m[1]), int(m[2]), True
    season = None
    for raw in (name, *reversed(path)):
        value = norm(raw)
        marker = SEASON.search(value)
        if marker and not PACK.search(value) and not re.search(r"(?:全|共)\s*$", value[: marker.start()]):
            season = _num(marker)
            break
        if raw != name and len(path) > 1 and re.fullmatch(r"0?\d{1,2}", value):
            season = int(value)
            break
    explicit = EP.search(name)
    if (
        explicit
        and not re.search(r"(?:全|共)\s*$", name[: explicit.start()])
        and not re.match(r"全|完", name[explicit.end() :])
    ):
        return season if season is not None else 1, _num(explicit), True
    sn = season if season is not None else 1
    if serial:
        cut = TECH.split(name, maxsplit=1)[0].lstrip("- ._")
        cut = re.sub(
            r"(?i)(?:[. _-]*(?:v[1-9]|国语|粤语|中字|双语|简中|完结|大结局|END|中英字幕|上集|下集))+$",
            "",
            cut,
        )
        for expr in (
            r"^\s*[\[【(]?(\d{1,3})(?!\d|[kKpP])",
            r"[\[【(](\d{1,3})[\]】)]",
            r"(?<!\d)(\d{1,3})[\s._\-\])】]*$",
        ):
            n = re.search(expr, cut)
            if n and not (season and SEASON.search(cut) and n.start(1) < SEASON.search(cut).end()):
                return sn, int(n[1]), False
    return sn, 0, False


def generic(s):
    return not key(s) or family(s) or GENERIC.fullmatch(s) or TYPE_TAG.fullmatch(s)


def clean(s, serial=False):
    s = norm(VIDEO_SUFFIX.sub("", s)).replace("丨", "").replace("。", "")
    s = re.sub(r"(?i)^(?:恶搞)?恶[ ._-]*g[ ._-]*之家", "恶搞之家", s)
    s = re.sub(r"\((?:多版本|另存版本|备用版本)\)$", "", s)
    release_year = year_of(s)
    s = re.sub(r"\s*[（(](1[89]\d{2}|20[0-3]\d)[)）].*$", "", s)
    s = re.sub(r"^\d{1,3}(?=《)", "", s)
    s = re.sub(r"(?i)^(?:[A-Z]\s+)?[\u3400-\u9fff]\s+[\u3400-\u9fff]\s{2,}(?=[A-Za-z])", "", s)
    s = re.sub(
        r"(?i)(?:[ ._-]+|^)(?:中韩|中英|双语|[韩德法日国粤英俄]语)?(?:官中|硬简中|内嵌中字|简中|中字|双字|豆瓣\d).*",
        "",
        s,
    )
    s = re.sub(r"^\[(?:高码版|硬简中|中字|国语配音)\]|^【(?:高码版|硬简中|中字|国语配音)】", "", s)
    s = re.sub(r"(?i)(?:\s+|_)(?:韩剧|日剧|美剧|英剧|港剧|国产剧)$", "", s)
    s = re.sub(
        r"(?i)^(?:\[.*?\])(?=[a-z])", lambda m: "" if not re.search(r"[\u3400-\u9fff]", m[0]) else m[0], s
    )
    s = re.sub(r"(?i)\b(?:https?://|www\.)\S+", " ", s)
    s = re.sub(r"^(?:[A-Z](?=[ ._-]+[\u3400-\u9fff])|\d{1,3}[、. _-]+(?=[^\d]))[.\s_-]*", "", s)
    s = re.sub(r"^\s*[^\w\[【《]+", "", s)
    if serial:
        marker = SE.search(s) or EP.search(s)
        if marker and not generic(s[: marker.start()].strip(" -._")):
            # Ignore the episode's own subtitle when episodes sit directly in a media root.
            s = s[: marker.start()]
        s = PACK.sub(" ", s)
        s = re.sub(r"(?:全|共)?\d+季全", " ", s)
        s = re.sub(r"(?:中德|中法|日中|中日|中韩|中英)双字|季全集|季全", " ", s)
        s = SE.sub(" ", s)
        s = SEASON.sub(" ", s)
        s = re.sub(
            r"(?i)(?:第|全|共|更新至)?\d{1,4}[集話话回](?:全|完)?|全季|全集|大结局|更新中|已完结|完结|季全|全[一二三四五六七八九十]+季",
            " ",
            s,
        )
        s = EP.sub(" ", s)
        s = re.sub(r"(?i)\b\d{1,2}x\d{1,3}\b", " ", s)

    # Prefer the actual Chinese title in brackets, discarding uploader/release tags.
    def bracket(m):
        piece = m[1].strip()
        if (
            TYPE_TAG.fullmatch(piece)
            or TECH.search(piece)
            or YEAR.fullmatch(piece)
            or re.search(r"字幕|简繁|\d+分|网盘|分享|制作组|字幕组|www\.|\.net|\.com|\d+[Gg]", piece)
        ):
            return " "
        if m.start() == 0 and re.search(rf"[{CJK}]", piece):
            return piece + " "
        return " "

    s = re.sub(
        r"\[([^\]]{1,110})\]",
        bracket,
        s.replace("【", "[").replace("】", "]"),
    )
    s = re.sub(r"《([^》]+)》", r"\1 ", s)
    s = re.sub(r"(?i)^\s*(?:国语|粤语|美剧|日剧|韩剧|英剧|港剧|动漫|动画)\s+[. -]*", "", s)
    s = s.strip(" ._()[]-")
    leading = YEAR.match(s)
    if leading and release_year == int(leading[1]) and re.match(r"[ ._-]+[\u3400-\u9fffA-Za-z]", s[4:]):
        s = s[4:].lstrip(" -_.")
    m = next(
        (
            m
            for m in YEAR.finditer(s)
            if m.start() > 0
            and int(m[1]) == release_year
            and not (serial and s[: m.start()].endswith(("请回答", "Reply ")))
        ),
        None,
    )
    if m:
        s = s[: m.start()]
    s = TECH.split(s, 1)[0]
    s = re.split(
        r"(?i)(?:\s+|\.+)(?:官方|字幕|原声|台配|国配|国语|粤语|双语|中英|简中|中字|国英|原盘|DVD|HD|国粤|蓝光|导演|豆瓣|珍藏|超清)(?:\b|[\u3400-\u9fff])",
        s,
    )[0]
    s = re.sub(
        r"(?i)[ ._\-]*(?:\(\d\)|电影版资源|\b(?:HD|DVD|WEB|BD)|国语版|粤语版|国语|粤语|中英|简中|中字|双语|国粤|英语|原声|字幕版|\d+集全)$",
        "",
        s.strip(),
    )
    s = re.sub(r"[._]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip(" _-:：,、;()[]「」『』《》。.~丨|")
    # Bilingual scene releases normally put the local title first, followed by the original.
    if re.match(rf"^[{CJK}]", s):
        s = re.split(rf"(?<=[{CJK}0-9])\s+(?=[A-Za-z](?:[A-Za-z]|\s))", s, 1)[0]
        s = re.sub(rf"(?<=[{CJK}])\s+(?=[{CJK}])", "", s)
    if serial:
        s = re.sub(r"(?i)(?:[ ._-]+|(?<=[\u3400-\u9fff]))\d{2,3}$", "", s)
        s = re.sub(r"(?:\s+|^)(?:全|季|美剧|日剧|英剧|韩剧|港剧|剧集|剧终)$", "", s)
    return s.strip(" ._-:：|、,()[]+")[:100]


def quality(f):
    width, height = f.get("width", 0), f.get("height", 0)
    name = f["name"]
    if height or width:
        if height >= 2050 or width >= 3720:
            return "4K"
        if height >= 1024 or width >= 1860:
            return "1080p"
        if height >= 700 or width >= 1260:
            return "720p"
        return str(height) + "p" if height else ""
    m = re.search(r"(?i)(?:2160p|4k|uhd)|(1080|720|480)[pi]", name)
    return ((m[1] + "p") if m[1] else "4K") if m else ""


def safe_query(title):
    s = norm(title)
    if (
        not 1 <= len(s) <= 60
        or generic(s)
        or PERSONAL.search(s)
        or SKIP.search(s)
        or s.endswith("视频")
        or re.fullmatch(r"20[1-3]\d", s)
    ):
        return False
    if re.search(
        r"[<>@#%\\/?=\[\]{}]|\d{6,}|\w+://|\b(?:https?|www|mkv|mp4)\b|[\x00-\x1f]|网盘|二维码|vx|微信|分享|密码|手机号|提取码",
        s,
        re.I,
    ):
        return False
    return bool(re.search(rf"[{CJK}A-Za-zぁ-ヿ가-힣]", s) or re.fullmatch(r"\d{4}", s))


def natural(s):
    return tuple((1, int(x[:7])) if x.isdecimal() else (0, x.casefold()) for x in re.split(r"(\d+)", s))


def _collection(s):
    return bool(
        re.search(
            r"合集|全系列|系列电影|系列$|合辑|部曲|电影集|\d+部|movie collection|collection|系列全|电影系列|套装|作品集",
            s,
            re.I,
        )
    )


def recognize(files):
    """Return a playable catalog; media identifiers and names stay in the private detail view."""
    entries = {}
    counts = defaultdict(int)
    seen = set()
    for f in files:
        counts[(f["source"], tuple(f["path"]))] += 1
    for f in files:
        if f["fid"] in seen:
            continue
        seen.add(f["fid"])
        name, path = norm(f["name"]), list(map(norm, f["path"]))
        stem = VIDEO_SUFFIX.sub("", name)
        if any(x.casefold() in ("dmdata", "node_modules", "appdata", "gamedata") for x in path):
            continue
        if name.startswith("."):
            continue
        media = {k: f[k] for k in ("fid", "name", "duration", "size", "width", "height")}
        if f.get("parent"):
            media["parent"] = f["parent"]
        media["quality"] = quality(f)
        media["folder"] = " / ".join(filter(None, [f.get("root_name"), *path]))
        if f["family"] == "creator":
            if not SKIP.search(stem):
                add_channel(entries, f, media)
            continue
        if any(PERSONAL.search(part) or SKIP.search(part) or EXTRA.fullmatch(part) for part in [*path, stem]):
            continue
        if f["duration"] and f["duration"] < 135:
            continue
        if not f["duration"] and 0 < f["size"] < 12 * 1024 * 1024:
            continue
        category = f["family"]
        neighbors = counts[(f["source"], tuple(f["path"]))]
        root_title = norm(f.get("root_name", ""))
        if (
            root_title
            and f["source"] != "0"
            and not family(root_title)
            and not inbox(root_title)
            and not generic(root_title)
            and not _collection(root_title)
        ):
            if not path or (all(generic(clean(part, True)) for part in path) and category != "movie"):
                path.insert(0, root_title)
        if f.get("loose"):
            path = [p for p in path if not inbox(p)]
        sn, ep, explicit = episode_of(name, path)
        if (
            category == "series"
            and not explicit
            and not path
            and re.search(r"[@【】]", name)
            and len(name) > 24
        ):
            continue
        series = category == "series" or explicit or any(SEASON.search(p) for p in path)
        if (
            category in ("auto", "documentary")
            and not series
            and neighbors >= 2
            and ep
            and f["duration"] < 4200
        ):
            series = True
        if not series and f["duration"] and f["duration"] < 600:
            continue
        if (
            series
            and not explicit
            and not ep
            and neighbors == 1
            and not SEASON.search(stem)
            and not SPECIAL.search(stem)
            and not any(SEASON.search(p) for p in path)
            and f["duration"] < 3600
        ):
            continue
        if category == "movie" and not explicit:
            series = False
        if not series:
            sn, ep = 0, 0
        file_title = clean(stem, series)
        folders = [(clean(p, series), p) for p in path]
        usable = [(t, p) for t, p in folders if not generic(t) and not _collection(p)]
        year = year_of(stem)
        candidate = ""
        if series and usable:
            candidate, source = usable[-1] if f.get("loose") else usable[0]
            for alt, raw in usable[1:]:
                if re.search(r"第.+季", raw) and len(alt) >= 3 and (key(alt)[-2:] == key(candidate)[-2:]):
                    candidate = alt
                    break
            if re.search(r"\+\s*\d{4}", source) and len(path) > 1 and re.fullmatch(r"[12]\d{3}", path[1]):
                candidate = path[1]
                year = 0
            elif re.search(r"\+\s*\d{4}", source):
                candidate = clean(source.split("+", 1)[0], True)
                year = 0
            else:
                year = year_of(source) or 0
            if sn >= 2 and candidate.endswith(str(sn)) and not re.search(r"\d{2}$", candidate):
                candidate = candidate[: -len(str(sn))].rstrip()
            if not year and sn == 1 and not re.search(r"1920[x×]|\b(?:19|20)\d\d[.]\d", stem):
                year = year_of(stem)
        elif usable and (
            generic(file_title)
            or (
                neighbors <= 2
                and re.match(rf"^[{CJK}]", usable[-1][0])
                and (
                    not re.search(rf"[{CJK}]", file_title)
                    or re.search(r"[ぁ-ヿ]", file_title)
                    or file_title.isdigit()
                )
            )
        ):
            candidate, source = usable[-1]
            year = year or year_of(source)
        elif not generic(file_title):
            candidate = file_title
            if usable and not year:
                year = year_of(usable[-1][1])
        elif usable:
            candidate, source = usable[-1]
            year = year or year_of(source)
        if not series and usable and key(usable[-1][0]) == key(file_title):
            candidate = usable[-1][0]
        if (
            not series
            and usable
            and year_of(usable[-1][1]) == year
            and year
            and not _collection(usable[-1][1])
        ):
            if re.search(r"[a-zA-Z]", file_title) or file_title.isnumeric():
                candidate = usable[-1][0]
        # A release folder with a year can expand an abbreviated or numeric filename.
        if (
            not series
            and usable
            and year_of(usable[-1][1])
            and (
                file_title.isdigit()
                or re.search(r"[A-Za-z]", file_title)
                and re.search(rf"[{CJK}]", usable[-1][0])
            )
            and (not year or abs(year - year_of(usable[-1][1])) <= 1)
        ):
            candidate, original = usable[-1]
            year = year_of(original)
        if f.get("loose"):
            if series and SE.search(stem):
                lead = clean(stem[: SE.search(stem).start()].strip(" ._-"), True)
                if lead and not generic(lead) and not inbox(lead):
                    candidate = lead
            if not series and not generic(file_title) and not file_title.isdigit():
                candidate = file_title
        if not candidate or generic(candidate):
            continue
        kind = "series" if series else "movie"
        if series:
            anchor = (
                str(year_of(path[0]))
                if path
                and year_of(path[0])
                and not SEASON.search(path[0])
                and not PACK.search(path[0])
                and not re.search(r"\+\s*\d{4}", path[0])
                else ""
            )
        else:
            anchor = str(year)
        gid = uuid.uuid5(uuid.NAMESPACE_URL, "cue-quark/" + kind + "/" + key(candidate) + "/" + anchor).hex
        entry = entries.setdefault(
            gid,
            {
                "id": gid,
                "kind": kind,
                "title": candidate,
                "year": year,
                "files": [],
                "updated": 0,
                "aliases": [],
            },
        )
        if f.get("loose") and not (SE.search(stem) or (year and TECH.search(stem))):
            entry["local_only"] = True
        if not entry["year"] or (year and year < entry["year"]):
            entry["year"] = year
        if series and SE.search(stem):
            prefix = stem[: SE.search(stem).start()].strip(" ._-")
            file_title = clean(re.sub(r"(?i)[._ ]season$", "", prefix), True)
        if (
            (
                not series
                or (SE.search(stem) and len(file_title) > 2 and not re.search(r"[\u3400-\u9fff]", file_title))
            )
            and key(file_title) != key(candidate)
            and safe_query(file_title)
            and not file_title.isdigit()
            and file_title not in entry["aliases"]
            and len(entry["aliases"]) < 2
        ):
            entry["aliases"].append(file_title)
        entry["updated"] = max(entry["updated"], f["updated"])
        if category == "documentary":
            entry["section"] = "documentary"
        elif f.get("animation"):
            entry.setdefault("section", "animation")
        media.update(season=sn, episode=ep)
        if series and ep and path:
            hint = episode_of("", path)[0]
            if hint > 1:
                media["_season_hint"] = hint
        if series and not ep:
            if SPECIAL.search(stem):
                media["season"] = 0
                media["label"] = clean(stem) or "特别篇"
            # A special without an episode number may also have two encodes.
            tag = key(clean(stem))
            if tag and not generic(tag):
                media["slot"] = uuid.uuid5(uuid.UUID(gid), f"{sn}/{tag}/{f['duration']}").hex
        entry["files"].append(media)
    for entry in entries.values():
        if entry.get("section") == "creator":
            join_dated_editions(entry["files"])
            entry["extra"] = {"info": " · ".join(entry["aliases"][:3]) or "B站 UP 主"}
        if entry["kind"] == "series" and entry.get("section") != "creator":
            align_editions(entry["files"])
        sort_files(entry)
    return sorted(entries.values(), key=lambda x: -x["updated"])


def align_editions(files):
    """Some split seasons have both continuous and part-based release numbers.

    Keep explicit markers unless at least two episodes have another release at
    the exact same length and agree with an independent folder season.
    """
    evidence = defaultdict(set)
    candidates = []
    originals = {(f["season"], f["episode"], f["duration"]) for f in files if f["episode"] and f["duration"]}
    for f in files:
        hint = f.pop("_season_hint", None)
        if hint and f["season"] == 1 and (hint, f["episode"], f["duration"]) in originals:
            candidates.append((hint, f))
            evidence[hint].add(f["episode"])
    for hint, f in candidates:
        if len(evidence[hint]) >= 2:
            f["season"] = hint

    flag_conflicts(files)


def flag_conflicts(files):
    # Same-size files under conflicting season labels are not proof of identity.
    # Keep each separately accessible and flag them in the episode picker.
    signatures = defaultdict(list)
    for f in files:
        f.pop("checkSeasons", None)
        if f["duration"] and f["size"] and f["episode"]:
            signatures[f["size"], f["duration"], f["episode"]].append(f)
    for variants in signatures.values():
        seasons = sorted({f["season"] for f in variants})
        if len(seasons) > 1:
            for f in variants:
                f["checkSeasons"] = [s for s in seasons if s != f["season"]]


def sort_files(entry):
    entry["files"].sort(
        key=lambda f: (
            f["season"] or 99999,
            f["episode"] or 99999,
            natural(f.get("topic", "")),
            -f["height"],
            -f["size"] if f["episode"] or entry["kind"] == "movie" else 0,
            natural(f["name"]),
        )
    )
