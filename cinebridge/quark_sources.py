"""Public film data using independent fixed hosts, with no session, drive URL or file identifier."""

import json
import re
import threading
import time
from urllib.parse import quote, urlsplit

import httpx

from .quark_titles import key, norm, safe_query

CINEMA = "https://v3-cinemeta.strem.io"
ART = "https://images.metahub.space/poster"
IMDB_SEARCH = "https://v3.sg.media-imdb.com/suggestion/x/"
IMDB = re.compile(r"tt\d{7,10}")
MAZE = "https://api.tvmaze.com"
MAZE_LOOKUP = re.compile(r"https://api\.tvmaze\.com/lookup/shows\?imdb=tt[0-9]{7,10}")
MAZE_SHOW = re.compile(r"https://api\.tvmaze\.com/shows/([0-9]{1,9})")
MAZE_IMAGE = re.compile(
    r"https://static\.tvmaze\.com/uploads/images/(?:medium_portrait|original_untouched|original|medium_landscape)/[0-9]+/[0-9]+\.(?:jpg|png|webp)"
)
UNAVAILABLE = "影片资料暂时不可用，请稍后重试"
THROTTLE = threading.Lock()
AGAIN = {}
MIRRORS = {
    "v3-cinemeta.strem.io": "cinemeta-live.strem.io",
    "images.metahub.space": "live.metahub.space",
}
LABELS = {
    "Action": "动作",
    "Adventure": "冒险",
    "Animation": "动画",
    "Biography": "传记",
    "Comedy": "喜剧",
    "Crime": "犯罪",
    "Documentary": "纪录片",
    "Drama": "剧情",
    "Family": "家庭",
    "Fantasy": "奇幻",
    "History": "历史",
    "Horror": "恐怖",
    "Musical": "歌舞",
    "Music": "音乐",
    "Mystery": "悬疑",
    "Romance": "爱情",
    "Sci-Fi": "科幻",
    "Sport": "运动",
    "Thriller": "惊悚",
    "War": "战争",
    "Western": "西部",
    "Short": "短片",
    "Reality-TV": "真人秀",
    "Film-Noir": "黑色电影",
}


def _get(url, *, picture=False):
    parsed = urlsplit(url)
    host = parsed.netloc
    maze = (
        MAZE_IMAGE.fullmatch(url)
        if picture
        else MAZE_LOOKUP.fullmatch(url)
        or (parsed.query == "embed[]=seasons&embed[]=episodes" and MAZE_SHOW.fullmatch(url.split("?")[0]))
    )
    if parsed.scheme != "https" or (
        not maze and host not in (*MIRRORS, *MIRRORS.values(), "v3.sg.media-imdb.com")
    ):
        raise ValueError(UNAVAILABLE)
    with THROTTLE:
        delay = max(0, AGAIN.get(host, 0) - time.monotonic())
        if delay > 4:
            raise ValueError(UNAVAILABLE)
        AGAIN[host] = time.monotonic() + delay + (0.09 if picture else 0.53)
    if delay:
        time.sleep(delay)
    req = httpx.Request(
        "GET",
        url,
        headers={
            "User-Agent": "Cue/2.1.0 local media library",
            "Accept": "image/*" if picture else "application/json",
            "Accept-Encoding": "identity",
        },
        extensions={"timeout": httpx.Timeout(10, connect=4).as_dict()},
    )
    try:
        with httpx.HTTPTransport(trust_env=False, retries=0) as transport:
            res = transport.handle_request(req)
            res.request = req
            try:
                # TVmaze resolves an IMDb id with a redirect. Consume only
                # the numeric id. The caller constructs its own bounded request.
                if res.status_code in (301, 302) and MAZE_LOOKUP.fullmatch(url):
                    resolved = MAZE_SHOW.fullmatch(res.headers.get("Location", ""))
                    if not resolved:
                        raise ValueError(UNAVAILABLE)
                    return {"id": int(resolved[1])}
                # These two CDNs delegate cold objects to a fixed origin. Never follow
                # arbitrary provider redirects, changed paths or query parameters.
                if res.status_code in (302, 307, 308) and host in MIRRORS:
                    origin = parsed._replace(netloc=MIRRORS[host]).geturl()
                    if res.headers.get("Location") == origin:
                        res.close()
                        return _get(origin, picture=picture)
                if res.status_code in (403, 429):
                    with THROTTLE:
                        AGAIN[host] = time.monotonic() + 300
                if res.status_code != 200:
                    raise ValueError(UNAVAILABLE)
                if picture and not res.headers.get("content-type", "").lower().startswith("image/"):
                    raise ValueError(UNAVAILABLE)
                buf = bytearray()
                for chunk in res.iter_bytes():
                    buf.extend(chunk)
                    if len(buf) > (5 if picture else 3) * 1024 * 1024:
                        raise ValueError(UNAVAILABLE)
            finally:
                res.close()
        if picture:
            return bytes(buf)
        data = json.loads(buf)
        if isinstance(data, dict):
            return data
    except (ValueError, OSError, httpx.HTTPError, UnicodeError):
        raise ValueError(UNAVAILABLE) from None
    raise ValueError(UNAVAILABLE)


def artwork(sid):
    if not IMDB.fullmatch(sid):
        raise ValueError(UNAVAILABLE)
    return _get(f"{ART}/medium/{sid}/img", picture=True)


def _candidate(sid, name, year, kind):
    if not isinstance(sid, str) or not IMDB.fullmatch(sid) or not name or not isinstance(name, str):
        return None
    m = re.match(r"[12]\d{3}", str(year))
    return {
        "subject": sid,
        "title": norm(name)[:120],
        "year": int(m[0]) if m else 0,
        "original": norm(name)[:120],
        "kind": kind,
        "cover": f"{ART}/medium/{sid}/img",
        "episodes": 0,
    }


def parse_results(rows, kind):
    items = []
    if isinstance(rows, list):
        for row in rows[:12]:
            if not isinstance(row, dict) or row.get("type") != kind:
                continue
            c = _candidate(row.get("id"), row.get("name"), row.get("releaseInfo"), kind)
            if c:
                items.append(c)
    return items


def catalog(query, kind):
    if not safe_query(query) or kind not in ("movie", "series"):
        return []
    return parse_results(
        _get(f"{CINEMA}/catalog/{kind}/top/search={quote(query, safe='')}.json").get("metas"), kind
    )


def verify(query, kind):
    if not safe_query(query) or kind not in ("movie", "series"):
        return []
    rows = _get(IMDB_SEARCH + quote(query, safe="") + ".json").get("d")
    out = []
    if not isinstance(rows, list):
        return out
    for row in rows[:12]:
        if not isinstance(row, dict):
            continue
        if row.get("qid") not in (("tvSeries", "tvMiniSeries") if kind == "series" else ("movie", "tvMovie")):
            continue
        c = _candidate(row.get("id"), row.get("l"), row.get("y"), kind)
        if c:
            out.append(c)
    return out


def _normalized(s):
    return key(re.sub(r"(?i)\b(and|the|a|an|part)\b", "", s.replace("&", " and ")))


def pick(entry, primary, secondary=()):
    # Localized titles may differ completely from the international title.
    # Require an original-title hit, an unambiguous year, or independent corroboration.
    names = {_normalized(n) for n in [entry["title"], *entry["aliases"]] if n}
    names.discard("")
    matches = []
    ids1 = [row["subject"] for row in primary]
    ids2 = [row["subject"] for row in secondary]
    choices = [*primary, *[row for row in secondary if row["subject"] not in ids1]]
    year = entry.get("year")
    for row in choices:
        sid = row["subject"]
        if row["kind"] != entry["kind"]:
            continue
        same = _normalized(row["original"]) in names
        delta = abs(row["year"] - year) if row["year"] and year else None
        if delta is not None and delta > 1 and not (same and entry["kind"] == "series"):
            continue
        confirmed = bool(ids1 and ids2 and sid == ids1[0] == ids2[0])
        # Search services often rank part 1 above all of its sequels.
        # Do not silently collapse a numbered sequel onto a different film.
        suffix = re.search(r"(?<!\d)([2-9])$", entry["title"].strip())
        if suffix and not same and not year and entry["kind"] == "movie" and suffix[1] not in row["original"]:
            continue
        if same:
            score = 14 if delta == 0 else 10 if delta == 1 else 9
        elif confirmed and delta in (None, 0):
            score = 8
        elif (
            delta == 0
            and (sid in ids1[:2] or sid in ids2[:2])
            and ((len(ids1) == 1 and not ids2) or (sid in ids1 and sid in ids2))
        ):
            score = 7
        else:
            continue
        matches.append((score, row))
    if not matches:
        return None
    matches.sort(key=lambda pair: -pair[0])
    if len(matches) > 1 and matches[0][0] == matches[1][0]:
        return None
    hit = matches[0][1]
    if re.search(r"[\u3400-\u9fff]", entry["title"]) or entry["title"].isdigit():
        hit = {**hit, "title": entry["title"]}
    return hit


def facts(sid, kind):
    if not IMDB.fullmatch(sid) or kind not in ("movie", "series"):
        return {}
    m = _get(f"{CINEMA}/meta/{kind}/{sid}.json").get("meta")
    if not isinstance(m, dict) or m.get("id") != sid or m.get("type") != kind:
        return {}

    def labels(field, n):
        value = m.get(field)
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, list):
            return []
        return [s.strip()[:80] for s in value[:n] if isinstance(s, str)]

    tags = [LABELS.get(t, t) for t in labels("genres", 4)]
    rating = str(m.get("imdbRating") or "")
    runtime = re.fullmatch(r"(\d{1,3})\s*min", str(m.get("runtime") or "").strip(), re.I)
    return {
        "rating": rating if re.fullmatch(r"\d(?:\.\d)?|10(?:\.0)?", rating) and float(rating) > 0 else "",
        "info": " · ".join(tags),
        "minutes": int(runtime[1]) if runtime else 0,
        "cast": "、".join(labels("cast", 4)),
        "director": "、".join(labels("director", 2)),
        "overview": str(m.get("description") or "")[:400],
    }
