"""Local episode gaps, public post relevance and conservative season destinations."""

import re
from collections import Counter, defaultdict
from itertools import takewhile

from pydantic import BaseModel, ConfigDict, Field

from .quark_titles import EP, NUM, PACK, SE, SEASON, chinese_number, episode_of, norm


class Gap(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    uid: str = Field(pattern=r"^[0-9a-f]{32}$")
    season: int = Field(ge=1, le=99)
    episode: int = Field(ge=1, le=500)


class Repair(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    uid: str = Field(pattern=r"^[0-9a-f]{32}$")
    season: int = Field(default=0, ge=0, le=99)


def requested_gaps(cinema, repair):
    item = cinema.item(repair.uid)
    selected = [
        Gap(uid=repair.uid, season=int(sn), episode=ep)
        for sn, numbers in sorted(item["gaps"].items(), key=lambda pair: int(pair[0]))
        if not repair.season or int(sn) == repair.season
        for ep in numbers
    ]
    if not selected:
        raise ValueError("当前范围没有缺集，请刷新影视库")
    return item, selected


def covered(name, season, episode):
    """Accept either end as the parsed episode. Lists are distinct from inclusive ranges."""
    numbers = {episode}
    clean = norm(name)
    for m in EPISODES.finditer(clean):
        start, end = _number(m[1]), _number(m[4])
        if episode not in (start, end) or (m[3] and int(m[3]) != season):
            continue
        if not 1 <= start < end <= 500:
            continue
        if m[2].casefold() in ("+", "&", "、", "e"):
            numbers.update((start, end))
        elif end - start <= 30:
            numbers.update(range(start, end + 1))
    marker = SE.search(clean)
    if marker and int(marker[1]) == season and int(marker[2]) == episode:
        suffix = clean[marker.end() :]
        while pair := re.match(r"(?i)^[+&. _]*e(?:p)?[ ._-]*(\d{1,3})(?!\d)", suffix):
            numbers.add(int(pair[1]))
            suffix = suffix[pair.end() :]
    return numbers


def gaps(files, season_info=None):
    """Use local holes, plus verified aired endpoints for compatible numbered seasons."""
    seasons = defaultdict(set)
    uncertain = set()
    for entry in files:
        sn, ep = entry.get("season"), entry.get("episode")
        if sn and ep:
            seasons[sn].update({ep} if entry.get("adjusted") else covered(entry.get("name", ""), sn, ep))
        if sn and (not ep or entry.get("checkSeasons")):
            uncertain.add(sn)
    result = {}
    entries = (season_info or {}).get("entries", {})
    # International and local edits can split the same run differently.
    # A mismatch anywhere invalidates extrapolating any season's endpoints.
    compatible = all(eps <= set(entries.get(str(sn), {}).get("aired", [])) for sn, eps in seasons.items())
    for season, numbers in seasons.items():
        start, end = min(numbers), max(numbers)
        if 1 <= season <= 99 and end <= 500:
            if compatible and season not in uncertain:
                likely = set(entries[str(season)]["aired"])
            else:
                likely = set(range(1 if start <= 3 else start, end))
            missing = sorted(likely - numbers)
            if missing:
                result[str(season)] = missing
    return result


def requested_item(cinema, gap):
    detail = cinema.item(gap.uid)
    if gap.episode not in detail.get("gaps", {}).get(str(gap.season), []):
        raise ValueError("这一集已在片库或编号已变化，请返回选集刷新")
    return detail


def _number(token):
    try:
        return chinese_number(token)
    except (TypeError, ValueError):
        return -1


RANGE = re.compile(
    rf"(?i)(?<!\d)(?:第|s(?:eason)?)?\s*([{NUM}]{{1,2}})\s*(?:季)?\s*[-~—–到至]+\s*"
    rf"(?:第|s)?\s*([{NUM}]{{1,2}})(?:\s*季|(?<!\d\d\d)(?=[^a-z0-9]|$))"
)
PAIR = re.compile(
    rf"(?i)(?<!\d)(?:第\s*)?([{NUM}]{{1,2}})\s*季\s*[-._ ]*(?:第\s*)?([{NUM}]{{1,3}})\s*[集话話](?!全|完)"
)
CROSS = re.compile(r"(?i)(?<!\d)(\d{1,2})x(\d{1,3})(?!\d)")


FULL_SET = re.compile(
    rf"(?i)(?:全|共)\s*([{NUM}]{{1,2}})\s*季|(?<![{NUM}])([{NUM}]{{1,2}})\s*季\s*(?:合集|全(?!\s*[{NUM}]+\s*集))"
)
EP_RANGE = re.compile(
    rf"(?i)(?:第|e(?:p)?|(?<=季))\s*([{NUM}]{{1,3}})\s*[-~—–到至]+\s*(?:s(\d{{1,2}}))?"
    rf"(?:第|e(?:p)?)?\s*([{NUM}]{{1,3}})(?!\d)(?:\s*集)?"
)


# Permit leading numeric filenames inside a season, but never infer a second
# episode from a year, season pack, resolution, audio channel count or bit depth.
EPISODES = re.compile(
    rf"(?i)(?:^[\[【(]?\s*|第|e(?:p)?|(?<=季))\s*([{NUM}]{{1,3}})\s*(?:集)?\s*"
    rf"([-~—–到至+&、]|e)\s*(?:s(\d{{1,2}}))?[ ._-]*(?:第|e(?:p)?)?\s*"
    rf"([{NUM}]{{1,3}})(?![{NUM}]|[pik]|bit|\.\d|[季部])"
)


def _spans(text):
    text = norm(text)
    matches = [
        (1, _number(m[1] or m[2]))
        for m in FULL_SET.finditer(text)
        if m[1] or not re.search(r"(?i)(?:第|s|[-~—–到至])\s*$", text[: m.start()])
    ]
    for m in RANGE.finditer(text):
        if not (re.search(r"[季Ss第]", m[0]) and not text[m.end() :].lstrip().startswith("集")):
            continue
        lo, hi = _number(m[1]), _number(m[2])
        if 1 <= lo <= hi <= 99:
            matches.append((lo, hi))
    return matches


def episode_rank(text, gap):
    """Score only explicit markers. Synopsis numbers and release years aren't episodes."""
    text = norm(text)[:400]
    pairs = [(_number(m[1]), _number(m[2])) for rx in (SE, CROSS, PAIR) for m in rx.finditer(text)]
    if (gap.season, gap.episode) in pairs:
        return 5, "季集号匹配"
    spans = _spans(text)
    if any(lo <= gap.season <= hi for lo, hi in spans):
        return 4, "合集含本季"
    seasons = {_number(m[1] or m[2]) for m in SEASON.finditer(text)}
    seasons.update(s for s, _ in pairs)
    if gap.season in seasons and not spans:
        for m in EP_RANGE.finditer(text):
            if (not m[2] or int(m[2]) == gap.season) and _number(m[1]) <= gap.episode <= _number(m[3]):
                return 4, "本季合集"
        if not pairs:
            single = [
                _number(m[1] or m[2])
                for m in EP.finditer(text)
                if not re.search(r"(?:全|共|更新至|更新到|至)\s*$", text[: m.start()])
                and not re.match(r"全|完", text[m.end() :])
            ]
            if gap.episode in single:
                return 5, "季集号匹配"
            if not single:
                return 4, "本季资源"
    if pairs or seasons or spans:
        return -1, "其他季集"
    if re.search("全季|全系列|合集|全集|全[一二三四五六七八九十0-9]+季", text):
        return 2, "合集待核对"
    return 1, "片名匹配"


def repair_rank(text, targets):
    """Give complete sets precedence for multi-season repair, while retaining individual hits."""
    if len(targets) == 1:
        return episode_rank(text, targets[0])
    spans = _spans(text)
    seasons = {gap.season for gap in targets}
    if spans and all(any(lo <= sn <= hi for lo, hi in spans) for sn in seasons):
        return 6, "标题涵盖所缺季"
    return max(episode_rank(text, gap) for gap in targets)


def _season_dir(parts, season):
    # Prefer a common explicit season over edition folders like 1080p/4K.
    hits = []
    for idx, part in enumerate(parts):
        if PACK.search(part) or SE.search(part) or _spans(part):
            continue
        match = SEASON.search(part)
        if match and _number(match[1] or match[2]) == season:
            hits.append(idx)
        elif idx and part.isdecimal() and len(part) <= 2 and int(part) == season:
            hits.append(idx)
    if not hits:
        return ()
    # A title that itself contains the season can have a more specific S01 child.
    return parts[: hits[-1] + 1]


def destination_candidates(item, season, sources):
    """Only infer paths represented by sibling episodes. Never guess the root."""
    paths = Counter()
    for f in item["files"]:
        if f["season"] != season or not f["episode"] or not f.get("folder"):
            continue
        parts = tuple(norm(p) for p in f["folder"].split(" / "))
        if parts and parts[0] and parts[0] != "网盘根目录":
            paths[parts] += 1
    if not paths:
        return []
    common = tuple(col[0] for col in takewhile(lambda col: len(set(col)) == 1, zip(*paths, strict=False)))
    specific = _season_dir(common, season)
    if specific:
        choices = [specific]
    else:
        choices = list(dict.fromkeys(_season_dir(p, season) for p in paths))
        if not any(choices) and len(paths) == 1:
            # Some shows really do store every episode at the show's root.
            # Never suggest a category shared by many shows.
            if len(common) > 1 and not re.fullmatch(r"(?i)e(?:p)?[ ._-]*\d+|第\d+集", common[-1]):
                choices = [common]
        choices = [p for p in choices if p]
    out = []
    for parts in choices:
        roots = [r for r in sources if norm(r["name"]) == parts[0] and r["folder"] != "0"]
        if len(roots) == 1:
            out.append((roots[0], parts))
    return out


def destinations(library, gap):
    item = requested_item(library.cinema, gap)
    roots = library.cinema.wall(library.cinema.revision)["sources"]
    choices = destination_candidates(item, gap.season, roots)
    paths = []
    # Resolve the old path-only index against live, read-only directory listings.
    from .quark_routes import Files

    with library.lock:
        epoch = library.epoch
    for root, parts in choices[:6]:
        trail = [{"name": root["name"], "folder": root["folder"]}]
        for name in parts[1:]:
            matches = []
            for page in range(1, 51):
                listing = library.files(Files(folder=trail[-1]["folder"], page=page, reuse=True))
                matches.extend(
                    r for r in listing["items"] if r["kind"] == "folder" and norm(r["name"]) == name
                )
                if not listing["has_more"]:
                    break
            else:
                matches = []
            if len(matches) != 1:
                break
            trail.append({"name": matches[0]["name"], "folder": matches[0]["fid"]})
        if library.epoch != epoch:
            raise ValueError("账号已变化，请重新选择")
        if len(trail) == len(parts):
            paths.append(trail)
    return {"paths": paths, "automatic": len(paths) == 1 and len(choices) == 1}


def share_match(row, folders, gap):
    """A folder can be browsed, but is never a valid single-episode selection."""
    if row["kind"] == "folder":
        rank, _ = episode_rank(row["name"], gap)
        return "season" if rank >= 4 else "other-season" if rank < 0 else "browse"
    if row["kind"] not in ("video", "subtitle"):
        return "blocked"
    name = norm(row["name"])
    name = re.sub(
        r"(?i)(?:\.(?:chs|cht|eng|chi|zh|zh-hans|zh-hant|zh-cn|sc|简中|繁中))*\.(srt|vtt|ass|ssa|sub)$",
        "",
        name,
    )
    if EPISODES.search(name) or len(covered(name, gap.season, gap.episode)) > 1:
        return "different"
    # A set marked "全六季" is not "第六季". Contradictory parent
    # directories are never silently overridden by a marker on a child.
    markers = set()
    for part in (name, *folders):
        if spans := _spans(part):
            if not any(lo <= gap.season <= hi for lo, hi in spans):
                return "different"
            continue
        for rx in (SE, CROSS, PAIR):
            for match in rx.finditer(part):
                if _number(match[2]) != gap.episode:
                    return "different"
                markers.add(_number(match[1]))
        if not PACK.search(part):
            markers.update(_number(m[1] or m[2]) for m in SEASON.finditer(part))
    if markers - {gap.season}:
        return "different"
    _, episode, _ = episode_of(name, folders)
    if episode and episode != gap.episode:
        return "different"
    explicit = gap.season in markers
    if episode == gap.episode:
        return "exact" if explicit else "number"
    return "unknown"


def check_selection(private, selected, reviewed):
    rows = [private["choices"][fid] for fid in selected]
    videos = [row for row in rows if row["kind"] == "video"]
    if len(videos) != 1 or any(f["kind"] not in ("video", "subtitle") for f in rows):
        raise ValueError("补集只可选择一个视频和配套字幕，请先打开分享文件夹")
    if any(row["match"] in ("different", "blocked") for row in rows):
        raise ValueError("所选文件与缺少的季集号不一致，请重新选择")
    if any(row["match"] != "exact" for row in rows) and not reviewed:
        raise ValueError("部分文件没有完整季集号，请先核对文件名再确认")
    return videos[0]
