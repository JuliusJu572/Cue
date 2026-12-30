"""Match sanitized film titles against public film catalogs. No drive credentials here."""

import json
import re
import threading
import time
from urllib.parse import parse_qs, urlsplit

import httpx
from bs4 import BeautifulSoup

from . import quark_sources as sources
from .connectors import BROWSER_UA, safe_poster_url
from .quark_titles import key, norm, safe_query

SITE = "https://movie.douban.com/"
MOBILE = "https://m.douban.com/movie/subject/"
NO_DATA = "暂时无法获取豆瓣资料，可稍后重试"
ID = r"[0-9]{1,16}"
LOCK = threading.Lock()
_next_lookup = 0.0


def _fetch(url, params=None, *, detail=False):
    global _next_lookup
    with LOCK:
        if _next_lookup - time.monotonic() > 2:
            raise ValueError(NO_DATA)
        time.sleep(max(0, _next_lookup - time.monotonic()))
        _next_lookup = time.monotonic() + 1.05
    headers = {
        "User-Agent": BROWSER_UA,
        "Referer": SITE,
        "Accept": "text/html" if detail else "application/json",
    }
    try:
        # Avoid the default request logger, which would otherwise log personal search terms.
        request = httpx.Request(
            "GET",
            url,
            params=params,
            headers=headers,
            extensions={"timeout": httpx.Timeout(8, connect=4).as_dict()},
        )
        with httpx.HTTPTransport(trust_env=False, retries=0) as transport:
            response = transport.handle_request(request)
            response.request = request
            try:
                if response.status_code in (403, 429):
                    with LOCK:
                        _next_lookup = time.monotonic() + 300
                # The public mobile subject has metadata in its HTML response even when it
                # links to the desktop site. Never follow a redirect or open a login page.
                if response.status_code != 200 and not (
                    detail
                    and response.status_code == 302
                    and urlsplit(response.headers.get("location", "")).hostname == "movie.douban.com"
                ):
                    raise ValueError(NO_DATA)
                raw = bytearray()
                for chunk in response.iter_bytes():
                    raw.extend(chunk)
                    if len(raw) > 1024 * 1024:
                        raise ValueError(NO_DATA)
                return bytes(raw)
            finally:
                response.close()
    except (OSError, httpx.HTTPError):
        raise ValueError(NO_DATA) from None


def lookup(query):
    if not safe_query(query):
        return []
    try:
        rows = json.loads(_fetch(SITE + "j/subject_suggest", {"q": query}))
    except (UnicodeError, ValueError):
        raise ValueError(NO_DATA) from None
    if not isinstance(rows, list):
        raise ValueError(NO_DATA)
    results = []
    for item in rows[:12]:
        if not isinstance(item, dict) or item.get("type") != "movie":
            continue
        sid = str(item.get("id") or "")
        yr = str(item.get("year") or "")
        ep = str(item.get("episode") or "")
        title = norm(item.get("title") or "")[:120]
        if not title or not re.fullmatch(ID, sid):
            continue
        cover = safe_poster_url(item.get("img") or "")
        results.append(
            {
                "subject": sid,
                "title": title,
                "original": norm(item.get("sub_title") or "")[:120],
                "year": int(yr) if re.fullmatch(r"[12]\d{3}", yr) else 0,
                "episodes": int(ep) if re.fullmatch(r"\d{1,5}", ep) else 0,
                "cover": cover,
            }
        )
    return results


def _subject_link(link):
    # Parse the id, never follow any links (including the search redirect).
    if link.startswith("https://www.douban.com/link2/?"):
        link = parse_qs(urlsplit(link).query).get("url", [""])[0]
    m = re.fullmatch(r"https://movie\.douban\.com/subject/([0-9]{1,16})/?", link)
    return m[1] if m else ""


def parse_series_page(raw):
    """Bounded public TV search results have both season ids and direct ratings."""
    soup = BeautifulSoup(raw, "html.parser", from_encoding="utf-8")
    results = []
    for block in soup.select(".result")[:20]:
        heading = block.select_one(".title h3")
        title = heading and heading.select_one("a[href]")
        if not title or not re.search(r"\[电视剧\]", heading.get_text(strip=True)):
            continue
        sid = _subject_link(title.get("href", ""))
        cast = block.select_one(".subject-cast")
        yr = cast and re.search(r"(?:^|/)\s*([12]\d{3})\s*$", cast.get_text(strip=True))
        pic = block.select_one(".pic a")
        if not sid or not yr or not pic or _subject_link(pic.get("href", "")) != sid:
            continue
        rating = block.select_one(".rating_nums")
        score = rating.get_text(strip=True) if rating else ""
        cover = pic.select_one("img[src]")
        results.append(
            {
                "subject": sid,
                "title": norm(title.get_text(strip=True))[:120],
                "original": norm(pic.get("title", ""))[:120],
                "year": int(yr[1]),
                "rating": score
                if re.fullmatch(r"\d(?:\.\d)?|10(?:\.0)?", score) and float(score) > 0
                else "",
                "cover": safe_poster_url(cover["src"]) if cover else "",
            }
        )
    return results


def series_page(title):
    if not safe_query(title):
        return []
    return parse_series_page(
        _fetch("https://www.douban.com/search", {"cat": "1002", "q": title}, detail=True)
    )


def plain_title(s):
    return re.sub(
        r"(?i)\s*(?:第[零一二三四五六七八九十百\d]+季|Season\s*\d+|S\d{1,2})\s*$", "", norm(s)
    ).strip()


def choose(entry, candidates):
    """Prefer no match to an unrelated namesake. Results can also be selected manually."""
    names = {key(plain_title(t)) for t in [entry["title"], *entry.get("aliases", [])] if t}
    serial = entry["kind"] == "series"
    ranked = []
    for rank, c in enumerate(candidates):
        options = {key(plain_title(t)) for t in (c["title"], c["original"]) if t}
        if not names.intersection(options) or not c.get("cover"):
            continue
        series = bool(c["episodes"] > 1 or plain_title(c["title"]) != c["title"])
        delta = abs(c["year"] - entry["year"]) if c["year"] and entry["year"] else None
        if not serial and (series or (delta is not None and delta > 1)):
            continue
        if serial and not series and (len(entry["files"]) > 1 or delta != 0):
            continue
        if serial and delta is not None and delta > 3 and not re.search(r"第.+季", c["title"]):
            continue
        score = (9 if series == serial else 0) + (5 if delta == 0 else 1 if delta == 1 else 0)
        if key(entry["title"]) == key(plain_title(c["title"])):
            score += 2
        if serial and re.search(r"第[一1]季", c["title"]):
            score += 4
        ranked.append((score, -rank, c))
    ranked.sort(reverse=True)
    if not ranked or (len(ranked) > 1 and ranked[0][0] == ranked[1][0]):
        return None
    return ranked[0][-1]


def details(sid):
    if not re.fullmatch(ID, sid):
        return {}
    soup = BeautifulSoup(_fetch(MOBILE + sid + "/", detail=True), "html.parser")

    def meta(attr):
        elem = soup.select_one("meta[" + attr + "]")
        return str(elem.get("content") or "").strip() if elem else ""

    if not re.fullmatch(rf"https?://m\.douban\.com/movie/subject/{sid}/?", meta('property="og:url"')):
        return {}
    score = meta('itemprop="ratingValue"')
    line = soup.select_one(".sub-meta")
    description = meta('property="og:description"')
    intro = re.split("简介[：:]", description, maxsplit=1)
    return {
        "rating": score if re.fullmatch(r"\d(?:\.\d)?|10(?:\.0)?", score) and float(score) > 0 else "",
        "info": line.get_text(" ", strip=True)[:200] if line else "",
        "overview": intro[-1].strip()[:180] if len(intro) == 2 else "",
    }


def find_title(entry, cache):
    """Use typed international metadata and verify localized names against another source."""
    kind = entry["kind"]
    for title in [entry["title"], *entry["aliases"]][:2]:
        if not safe_query(title):
            continue
        lookup_id = (kind, key(title))
        if lookup_id not in cache:
            failed = 0
            try:
                first = sources.catalog(title, kind)
            except ValueError:
                failed += 1
                first = []
            second = []
            if not sources.pick(entry, first):
                try:
                    second = sources.verify(title, kind)
                except ValueError:
                    failed += 1
            local = []
            if not sources.pick(entry, first, second):
                # A run of empty suggestions can mean the service is throttling.
                # Stop calling this fallback for the rest of the current scan.
                if cache.get("empty_suggestions", 0) >= 3:
                    failed += 1
                else:
                    try:
                        local = lookup(title)
                        cache["empty_suggestions"] = 0 if local else cache.get("empty_suggestions", 0) + 1
                    except ValueError:
                        failed += 1
            if failed >= 3:
                raise ValueError(NO_DATA)
            cache[lookup_id] = (first, second, local)
        first, second, local = cache[lookup_id]
        match = sources.pick(entry, first, second) or choose(entry, local)
        if match:
            return match
    return None


def search_options(title, kind):
    if not safe_query(title):
        raise ValueError("请只输入影片名称，不要粘贴文件路径或链接")
    found = []
    errors = 0
    for function, args in (
        (lookup, (title,)),
        (sources.catalog, (title, kind)),
        (sources.verify, (title, kind)),
    ):
        try:
            found.extend(function(*args))
        except ValueError:
            errors += 1
    if errors == 3:
        raise ValueError(NO_DATA)
    unique = {}
    for row in found:
        if row["cover"]:
            unique.setdefault(row["subject"], row)
    return list(unique.values())[:15]
