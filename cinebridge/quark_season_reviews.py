"""Optional whole-season audience reviews for shows with gaps in the Douban catalogue."""

import json
import re
import threading
import time

import httpx
from bs4 import BeautifulSoup

from .quark_titles import key, safe_query

ORIGIN = "https://www.rottentomatoes.com"
PATH = re.compile(r"/tv/[a-z0-9_]{1,80}(?:/s[0-9]{2})?")
THROTTLE = threading.Lock()
_next = 0.0


def _page(path):
    global _next
    if not PATH.fullmatch(path):
        raise ValueError("地址无效")
    with THROTTLE:
        delay = max(0.0, _next - time.monotonic())
        if delay > 5:
            raise ValueError("稍后重试")
        _next = time.monotonic() + delay + 1.2
    if delay:
        time.sleep(delay)
    try:
        with httpx.stream(
            "GET",
            ORIGIN + path,
            timeout=httpx.Timeout(10, connect=7),
            trust_env=False,
            follow_redirects=False,
            headers={"Accept": "text/html", "User-Agent": "Cue/2.1 (https://github.com/JuliusJu572/Cue)"},
        ) as response:
            if response.status_code in (403, 429):
                with THROTTLE:
                    _next = time.monotonic() + 300
            if response.status_code != 200 or not response.headers.get("Content-Type", "").lower().startswith(
                "text/html"
            ):
                raise ValueError("暂无评分")
            body = bytearray()
            for chunk in response.iter_bytes(65536):
                body.extend(chunk)
                if len(body) > 1536 * 1024:
                    raise ValueError("页面过大")
        return BeautifulSoup(body, "html.parser", from_encoding="utf-8")
    except (OSError, httpx.HTTPError):
        raise ValueError("暂时无法读取季评分") from None


def _identity(doc, path, kind):
    for script in doc.select('script[type="application/ld+json"]')[:5]:
        try:
            data = json.loads(script.string or "")
        except (TypeError, ValueError):
            continue
        if isinstance(data, dict) and data.get("@type") == kind and data.get("url") == ORIGIN + path:
            return data
    return {}


def _season_path(doc, path, n, row):
    """Different catalogues may count prequels as seasons. Require year and a matching title or number."""
    options = set()
    for tile in doc.select("tile-season[href]")[:99]:
        ref = tile["href"]
        date = tile.select_one('[slot="air-date"]')
        title = tile.select_one('[slot="title"]')
        if not PATH.fullmatch(ref) or not ref.startswith(path + "/s") or not date or not title:
            continue
        if not date.get_text(strip=True).endswith(str(row["year"])):
            continue
        label = key(title.get_text(strip=True))
        if not label:
            continue
        if label.startswith("season"):
            if ref != f"{path}/s{n:02}" or label != f"season{n}":
                continue
        elif label in ("limitedseries", "miniseries"):
            if n != 1 or ref != f"{path}/s01":
                continue
        elif label != key(row.get("name", "").split(":")[-1]):
            continue
        options.add((ref, label))
    return next(iter(options)) if len(options) == 1 else None


def _audience(doc, ref, label, show, title, year):
    season = _identity(doc, ref, "TVSeason")
    parent = season.get("partOfSeries") or {}
    if (
        parent.get("@type") != "TVSeries"
        or key(parent.get("name", "")) != key(title)
        or parent.get("url") != ORIGIN + show
        or key(season.get("name", "")) != label
        or not str(season.get("dateCreated", "")).startswith(str(year) + "-")
    ):
        return ""
    script = doc.select_one("script#media-scorecard-json")
    if not script:
        return ""
    data = json.loads(script.string or "")
    scores = data.get("audienceScore") or {}
    rating = str(scores.get("averageRating") or "")
    if (
        data.get("hideAudienceScore") is False
        and scores.get("bandedRatingCount")
        and re.fullmatch(r"[0-4](?:\.\d{1,2})?|5(?:\.0{1,2})?", rating)
        and float(rating) > 0
    ):
        return rating
    return ""


def season_scores(hit, data, active):
    """Read up to six missing seasons per visit. The original five-point scale is preserved."""
    needed = [
        (int(k), v)
        for k, v in data["entries"].items()
        if not v.get("rating") and v.get("year") and time.time() - v.get("rtChecked", 0) > 14 * 86400
    ]
    title = hit.get("original", "")
    if (
        not needed
        or not hit.get("year")
        or not safe_query(title)
        or not re.fullmatch(r"[a-zA-Z0-9 :.,&'!-]+", title)
    ):
        return
    slug = re.sub(r"[^a-z0-9]+", "_", title.lower().replace("'", "")).strip("_")
    path = "/tv/" + slug
    if not active() or not PATH.fullmatch(path):
        return
    try:
        doc = _page(path)
        show = _identity(doc, path, "TVSeries")
        if (
            key(show.get("name", "")) != key(title)
            or abs(int(show.get("dateCreated", "")[:4]) - hit["year"]) > 1
        ):
            return
        for n, record in needed[:6]:
            choice = _season_path(doc, path, n, record)
            if not choice or not active():
                continue
            ref, label = choice
            try:
                rating = _audience(_page(ref), ref, label, path, title, record["year"])
            except (ValueError, TypeError, AttributeError):
                continue
            if rating:
                yield str(n), {"rt": ref, "rtRating": rating, "rtChecked": int(time.time())}
    except (ValueError, TypeError, KeyError, AttributeError):
        return
