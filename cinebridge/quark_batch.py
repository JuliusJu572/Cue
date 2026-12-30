"""Read-only share comparison and an explicit, server-bound missing-episode selection."""

import re
import secrets
import time
from collections import defaultdict, deque

from pydantic import BaseModel, ConfigDict, Field

from .quark import FID, PAGE_SIZE
from .quark_episode import (
    Gap,
    Repair,
    destinations,
    episode_rank,
    requested_gaps,
    share_match,
)
from .quark_scan import EXTRA
from .quark_titles import EP, SE, YEAR, episode_of, key, norm, quality

MAX_GAPS = 200
MAX_PAGES = 64
MAX_FILES = 12
MAX_DEPTH = 8
TTL = 600
REJECT = re.compile(
    r"(?i)(?:^|[. _\-\[])(?:sample|trailer|extras?|featurette|teaser|bonus|behind.the.scenes)(?:[. _\-\]]|$)"
    r"|预告|花絮|解说|片段|混剪|盘点|吐槽|速看|删减片段|幕后|彩蛋|特辑|抢先看|番外|特别篇|合集版|合并版"
)
EDITION = re.compile(r"(?i)(?<![a-z0-9])(?:US|UK)(?![a-z0-9])|[美英]版")
NUMERIC_SEASON = re.compile(r"0?\d{1,2}")
LANG = re.compile(r"(?i)(?:\.(?:chs|cht|eng|chi|zh|zh-hans|zh-hant|zh-cn|sc|简中|繁中|简英|双语|en|cn))+$")


class Compare(Repair):
    id: str = Field(pattern=FID)


class Pick(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    key: str = Field(pattern=r"^[0-9a-f]{32}$")
    reviewed: bool = False
    subtitles: bool = False


class Confirm(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(pattern=FID)
    picks: list[Pick] = Field(min_length=1, max_length=PAGE_SIZE)


def _titles(item):
    return (item["title"], item["original"], item["localTitle"], *item.get("aliases", []))


def _name_matches(item, name):
    text = key(name)
    return any(len(term := key(title)) >= 2 and term in text for title in _titles(item) if title)


def _edition_matches(item, label):
    # A country abbreviation may be part of a title ("The Last of Us").
    # Remove the verified titles before comparing explicit US/UK tags.
    region = item.get("seasonRegion")
    if region not in ("US", "GB") or not EDITION.search(label):
        return True
    for title in _titles(item):
        if title and EDITION.search(title):
            words = re.findall(r"[^\W_]+", title)
            if words:
                label = re.sub(r"[\W_]+".join(words), " ", label, flags=re.I)
    return all((tag.upper() in ("US", "美版")) == (region == "US") for tag in EDITION.findall(label))


def _numeric_parent(names, season):
    return len(names) > 1 and any(NUMERIC_SEASON.fullmatch(p) and int(p) == season for p in names[1:])


def _confidence(item, names, row, season):
    """Unknown names are opt-in. A clearly contradictory edition cannot be auto-selected."""
    label = norm(" / ".join([*names, row["name"]]))
    if REJECT.search(label) or not _edition_matches(item, label):
        return None
    if EDITION.search(label) and item.get("seasonRegion") not in ("US", "GB"):
        return "review"
    if not _name_matches(item, label):
        return "review"
    if _numeric_parent(names, season) and not SE.search(row["name"]):
        return "review"
    valid = {item["year"], item["seasonInfo"].get(str(season), {}).get("year")}
    valid.update(int(year) for title in _titles(item) if title for year in YEAR.findall(title))
    if item["year"] and any(int(year) not in valid for year in YEAR.findall(label)):
        return "review"
    name = row["name"]
    if not _name_matches(item, name):
        # A bundle may contain several different shows. Only simple episode
        # filenames inherit a verified series identity from an ancestor.
        marker = SE.search(name) or EP.search(name)
        prefix = name[: marker.start()] if marker else name
        if re.search(r"[a-zA-Z\u3400-\u9fff]{2,}", prefix) and not re.match(r"^\s*\[?\d{1,3}(?!\d)", name):
            return "review"
    return "exact"


def single_match(item, row, names, gap):
    """Apply the same edition checks to manual episode repair and batch repair."""
    match = share_match(row, names, gap)
    if row["kind"] == "folder":
        return match if _edition_matches(item, norm(row["name"])) else "other-season"
    if match in ("blocked", "different"):
        return match
    confidence = _confidence(item, names, row, gap.season)
    if not confidence:
        return "blocked"
    return "unknown" if match == "exact" and confidence == "review" else match


def _target(row, names, targets):
    if row["kind"] not in ("video", "subtitle") or REJECT.search(row["name"]):
        return None
    name = row["name"]
    if row["kind"] == "subtitle":
        name = LANG.sub("", name.rsplit(".", 1)[0])
    sn, ep, _ = episode_of(name, names)
    gap = targets.get((sn, ep))
    if not gap:
        return None
    match = share_match({"name": name, "kind": row["kind"]}, names, gap)
    if match != "exact" and not (match == "number" and _numeric_parent(names, sn)):
        return None
    return sn, ep


def _candidates(client, private, item, targets, active):
    """Use only folders learned from the provider. Stop at bounded depth, time and page counts."""
    first = private["parent"]
    queue = deque([(first, tuple(d["name"] for d in private["trail"]), 1)])
    visited = {first}
    files = set()
    pages = 0
    limited = False
    rows = defaultdict(list)
    deadline = time.monotonic() + 75
    while queue:
        if pages >= MAX_PAGES or time.monotonic() > deadline:
            limited = True
            break
        if not active():
            raise ValueError("账号已变化，请重新预览")
        parent, names, page = queue.popleft()
        if parent == first and page == private["page"]:
            entries, more, tokens = private["choices"].values(), private["more"], private["tokens"]
        else:
            listing, page_data = client.share_page(private, parent, page)
            entries, more, tokens = listing["items"], listing["has_more"], page_data["tokens"]
        pages += 1
        if more:
            queue.appendleft((parent, names, page + 1))
        for row in entries:
            fid, name = row["fid"], row["name"]
            if row["kind"] == "folder":
                if fid in visited or EXTRA.fullmatch(norm(name)) or REJECT.search(name):
                    continue
                if len(names) >= MAX_DEPTH:
                    limited = True
                    continue
                if not any(episode_rank(name, gap)[0] >= 0 for gap in targets.values()):
                    continue
                visited.add(fid)
                queue.append((fid, (*names, name), 1))
                continue
            if fid in files or not tokens.get(fid):
                continue
            files.add(fid)
            pair = _target(row, names, targets)
            if not pair:
                continue
            level = _confidence(item, names, row, pair[0])
            if level:
                rows[pair].append((row, tokens[fid], parent, " / ".join(names), level))
    return rows, limited, pages


def _stem(name):
    return LANG.sub("", norm(name).casefold().rsplit(".", 1)[0])


def _options(gap, candidates, trail, existing, blocked, choices):
    options = []
    ranked = sorted(candidates, key=lambda x: (x[4] != "exact", -x[0]["size"], x[0]["name"]))
    for video, token, parent, source, confidence in ranked:
        if len(options) == MAX_FILES:
            break
        if video["kind"] != "video" or norm(video["name"]).casefold() in existing:
            continue
        if gap.episode in blocked:
            continue
        subtitles = []
        tokens = {video["fid"]: token}
        used = set(existing)
        for row, subtoken, folder, _, _ in candidates:
            if (
                row["kind"] == "subtitle"
                and folder == parent
                and _stem(row["name"]) == _stem(video["name"])
                and norm(row["name"]).casefold() not in used
                and len(subtitles) < 8
            ):
                subtitles.append(row)
                tokens[row["fid"]] = subtoken
                used.add(norm(row["name"]).casefold())
        pick = secrets.token_hex(16)
        review = confidence != "exact"
        choices[pick] = {
            "gap": gap.model_dump(),
            "trail": trail,
            "review": review,
            "video": video,
            "subtitles": subtitles,
            "tokens": tokens,
            "parent": parent,
        }
        options.append(
            {
                "key": pick,
                "name": video["name"],
                "source": source,
                "size": video["size"],
                "quality": quality(video),
                "review": review,
                "subtitles": [r["name"] for r in subtitles],
            }
        )
    return options


def compare(library, body):
    from .quark_fill import inventory

    spec = Repair(uid=body.uid, season=body.season)
    with library.lock:
        private = library.resolve(body.id, "share")
        if private.get("gap") or (private.get("repair") and private["repair"] != spec.model_dump()):
            raise ValueError("当前分享与选择的补集范围不一致，请重新预览")
        epoch = library.epoch
        item, gaps = requested_gaps(library.cinema, spec)
        if len(gaps) > MAX_GAPS:
            raise ValueError("缺集较多，请进入具体季后再比对")
    targets = {(g.season, g.episode): g for g in gaps}
    choices, entries, folders = {}, [], {}
    with library.reader() as (client, current):
        if current != epoch:
            raise ValueError("账号已变化，请重新预览")
        found, limited, pages = _candidates(client, private, item, targets, lambda: library.epoch == epoch)
        for pair, gap in targets.items():
            candidates = found.get(pair, [])
            row = {"season": gap.season, "episode": gap.episode, "options": [], "path": "", "reason": ""}
            entries.append(row)
            if not any(r[0]["kind"] == "video" for r in candidates):
                row["reason"] = "未匹配到独立视频"
                continue
            if gap.season not in folders:
                result = destinations(library, gap)
                if not result["automatic"]:
                    folders[gap.season] = None
                else:
                    trail = result["paths"][0]
                    parts = [p["name"] for p in trail]
                    names, blocked = inventory(client, trail[-1]["folder"], parts, item, gap.season)
                    folders[gap.season] = trail, names, blocked
            if not folders[gap.season]:
                row["reason"] = "季目录不唯一，请单集补齐并选目录"
                continue
            trail, names, blocked = folders[gap.season]
            row["path"] = " / ".join(d["name"] for d in trail)
            row["options"] = _options(gap, candidates, trail, names, blocked, choices)
            if not row["options"]:
                row["reason"] = "网盘中已有同集或同名文件"
    plan = {
        "preview": body.id,
        "uid": body.uid,
        "subject": item["subject"],
        "title": item["title"],
        "share": {k: private[k] for k in ("pwd_id", "stoken", "channel_ref") if k in private},
        "choices": choices,
    }
    with library.lock:
        if epoch != library.epoch or library.resolve(body.id, "share") is not private:
            raise ValueError("预览已失效，请重新比对")
        token = library.issue("repair", plan, TTL)
    return {
        "id": token,
        "uid": body.uid,
        "title": item["title"],
        "season": body.season,
        "existing": item["episodes"],
        "entries": entries,
        "limited": limited,
        "pages": pages,
    }


def start(library, body):
    from .quark_fill import ACTIVE, public

    with library.lock:
        session = library.read()
        if not session or session.get("task") or session.get("fill", {}).get("state") in ACTIVE:
            raise ValueError("有转存任务未确认，请先查看进度")
        plan = library.resolve(body.id, "repair")
        library.resolve(plan["preview"], "share")
        item = library.cinema.item(plan["uid"])
        if item["subject"] != plan["subject"] or item["title"] != plan["title"]:
            raise ValueError("影片匹配已变化，请重新比对")
        queue, seen = [], set()
        for pick in body.picks:
            option = plan["choices"].get(pick.key)
            if not option or (option["review"] and not pick.reviewed):
                raise ValueError("请选择已核对的候选文件")
            gap = Gap(**option["gap"])
            pair = gap.season, gap.episode
            if pair in seen or gap.episode not in item["gaps"].get(str(gap.season), []):
                raise ValueError("同一集只能选择一个版本，或这一集已在影视库，请重新比对")
            seen.add(pair)
            video = option["video"]
            files = [video, *(option["subtitles"] if pick.subtitles else [])]
            trail = option["trail"]
            queue.append(
                {
                    "gap": option["gap"],
                    "trail": trail,
                    "folder": trail[-1]["folder"],
                    "path": " / ".join(d["name"] for d in trail),
                    "name": video["name"],
                    "size": video["size"],
                    "names": [r["name"] for r in files],
                    "parent": option["parent"],
                    "tokens": {r["fid"]: option["tokens"][r["fid"]] for r in files},
                }
            )
        job = {
            "id": secrets.token_hex(16),
            "gap": queue[0]["gap"],
            "state": "queued",
            "batch": {
                "total": len(queue),
                "queue": queue,
                "results": [],
                "share": plan["share"],
                "expires": int(time.time()) + 1800,
                "subject": plan["subject"],
                "title": plan["title"],
            },
        }
        session["fill"] = job
        library.write(session)
        del library.keys[body.id]
        del library.keys[plan["preview"]]
        library.transfers.resume()
        return {"status": "pending", "fill": public(job)}
