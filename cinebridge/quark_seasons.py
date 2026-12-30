"""TVmaze season artwork/air dates and direct, independently reviewed Douban season scores.

The provider is queried by public title or IMDb id only. We never read, average,
store or expose individual episode scores.
"""

import re
import secrets
import threading
import time
from datetime import date, datetime, timezone

from . import quark_metadata as metadata
from . import quark_sources as sources
from .connectors import fetch_poster, safe_poster_url
from .quark_season_reviews import season_scores
from .quark_titles import NUM, chinese_number, key, safe_query

DAY = 86400
CATALOG_VERSION = 3
SEASON_NAME = re.compile(rf"(?i)(?:第\s*([{NUM}]{{1,3}})\s*季|(?:Season|S)\s*(\d{{1,2}}))\s*$")
PUBLIC_KEYS = ("year", "rating", "douban", "art", "landscape", "rt", "rtRating", "doubanArt")


def _numbers(item):
    return sorted({f["season"] for f in item["files"] if 1 <= f.get("season", 0) <= 99})


def due(item):
    hit = item.get("match") or {}
    if item["kind"] != "series" or item.get("section") == "creator":
        return False
    if not sources.IMDB.fullmatch(hit.get("subject", "")):
        return False
    stored = item.get("seasonInfo", {})
    numbers = _numbers(item)
    return bool(
        numbers
        and (
            stored.get("version") != CATALOG_VERSION
            or stored.get("until", 0) <= time.time()
            or numbers != stored.get("numbers")
            or any(row.get("retryPortrait") for row in stored.get("entries", {}).values())
        )
    )


def _card(record):
    data = {k: record[k] for k in PUBLIC_KEYS if record.get(k)}
    images = record.get("images")
    if images and safe_poster_url(images[0]):
        data["doubanArt"] = True
    return data


def public(item):
    info = item.get("seasonInfo", {})
    return {
        "tvmaze": info.get("tvmaze", 0),
        "seasonRegion": info.get("region", ""),
        "seasonInfo": {n: _card(record) for n, record in info.get("entries", {}).items()},
    }


def art_rows(item):
    return (v for v in item.get("seasonInfo", {}).get("entries", {}).values() if v.get("art"))


def _wide_image(blob):
    """Read common poster dimensions from a bounded header, without decoding the image."""
    if blob.startswith(b"\x89PNG\r\n\x1a\n") and len(blob) >= 24:
        return int.from_bytes(blob[16:20], "big") >= int.from_bytes(blob[20:24], "big") > 0
    if blob[:4] == b"RIFF" and blob[8:16] == b"WEBPVP8X" and len(blob) >= 30:
        return int.from_bytes(blob[24:27], "little") >= int.from_bytes(blob[27:30], "little")
    if blob[:2] != b"\xff\xd8":
        return False
    index = 2
    # JPEG APP and comment segments can contain embedded thumbnails. Follow
    # their declared lengths to the primary frame instead of searching bytes.
    for _ in range(64):
        if index + 4 > len(blob) or blob[index] != 255:
            return False
        marker = blob[index + 1]
        size = int.from_bytes(blob[index + 2 : index + 4], "big")
        if size < 2 or index + 2 + size > len(blob) or marker in (0xD9, 0xDA):
            return False
        if marker in (0xC0, 0xC1, 0xC2) and size >= 8:
            height = int.from_bytes(blob[index + 5 : index + 7], "big")
            width = int.from_bytes(blob[index + 7 : index + 9], "big")
            return width >= height > 0
        index += 2 + size
    return False


def check_shape(entry, blob):
    """A season portrait in the provider's index may actually be square."""
    images = entry.get("images")
    if not images or entry.get("landscape") or not sources.MAZE_IMAGE.fullmatch(images[0]):
        return
    if _wide_image(blob):
        entry["landscape"] = True
        if entry.get("douban"):
            entry["retryPortrait"] = True


def artwork(entry):
    for url in entry.get("images", []):
        if safe_poster_url(url):
            try:
                return fetch_poster(url)
            except ValueError:
                continue
        if sources.MAZE_IMAGE.fullmatch(url):
            try:
                return sources._get(url, picture=True)
            except ValueError:
                continue
    raise ValueError(sources.UNAVAILABLE)


def _aired(ep, now):
    try:
        if ep.get("airstamp"):
            return datetime.fromisoformat(ep["airstamp"]) <= now
        # Date-only listings have no timezone. Wait until the day has ended.
        return date.fromisoformat(ep.get("airdate", "")) < now.date()
    except (TypeError, ValueError):
        return False


def _urls(row):
    image = row.get("image")
    if not isinstance(image, dict):
        return []
    return [
        s
        for k in ("original", "medium")
        if isinstance(s := image.get(k), str) and sources.MAZE_IMAGE.fullmatch(s)
    ]


def parse_show(show, sid, maze_id, numbers, old, now):
    """First verify the whole show. Unnumbered specials and future episodes are excluded."""
    if (
        show.get("id") != maze_id
        or (show.get("externals") or {}).get("imdb") != sid
        or not isinstance(show.get("_embedded"), dict)
    ):
        raise ValueError(sources.UNAVAILABLE)
    parts = show["_embedded"]
    rows = {}
    used = set()
    for season in parts.get("seasons", []):
        n = season.get("number")
        if type(n) is not int or n not in numbers:
            continue
        try:
            year = date.fromisoformat(season.get("premiereDate") or "").year
        except (TypeError, ValueError):
            year = 0
        record = {"year": year, "name": str(season.get("name") or "")[:120], "aired": [], "images": []}
        images = _urls(season)
        if images and images[0] not in used:
            record["images"] = images
            used.add(images[0])
        rows[str(n)] = record
    for ep in parts.get("episodes", []):
        record = rows.get(str(ep.get("season")))
        number = ep.get("number")
        if not record or type(number) is not int or not 1 <= number <= 500 or not _aired(ep, now):
            continue
        record["aired"].append(number)
        if not record["images"] and (images := _urls(ep)) and images[0] not in used:
            record.update(images=images, landscape=True)
            used.add(images[0])
    if not rows:
        raise ValueError(sources.UNAVAILABLE)
    for number in numbers:
        rows.setdefault(str(number), {"year": 0, "aired": [], "images": []})
    for n, row in rows.items():
        row["aired"] = sorted(set(row["aired"]))
        previous = old.get(n, {})
        # A refreshed listing can offer a new episode still but no portrait.
        # Keep a verified poster (and its cache key) for the same season.
        previous_images = previous.get("images") or []
        if row["images"] and row["images"] == previous_images and previous.get("landscape"):
            row["landscape"] = True
        upgraded = previous.get("doubanArt") and row["images"] and row["images"][0] in previous_images[1:]
        if (
            (not row["images"] or row.get("landscape") or upgraded)
            and previous_images
            and previous_images[0] not in used
            and (not row["year"] or previous.get("year") == row["year"])
            and not previous.get("landscape")
            and (safe_poster_url(previous_images[0]) or sources.MAZE_IMAGE.fullmatch(previous_images[0]))
        ):
            row["images"] = previous_images
            used.add(previous_images[0])
            row["year"] = row["year"] or previous.get("year", 0)
            row.pop("landscape", None)
            if safe_poster_url(previous_images[0]):
                row["doubanArt"] = True
        if previous.get("year") == row["year"]:
            row.update(
                {
                    k: previous[k]
                    for k in ("douban", "rating", "scored", "rt", "rtRating", "rtChecked")
                    if k in previous
                }
            )
        if row["images"]:
            same = previous.get("images") == row["images"]
            row["art"] = (same and previous.get("art")) or secrets.token_hex(16)
    return rows


def fetch(hit, numbers, old, active):
    sid = hit["subject"]
    if not sources.IMDB.fullmatch(sid):
        raise ValueError(sources.UNAVAILABLE)
    maze_id = old.get("tvmaze") or sources._get(f"{sources.MAZE}/lookup/shows?imdb={sid}").get("id")
    if type(maze_id) is not int or not 1 <= maze_id < 10**9 or not active():
        raise ValueError(sources.UNAVAILABLE)
    show = sources._get(f"{sources.MAZE}/shows/{maze_id}?embed[]=seasons&embed[]=episodes")
    rows = parse_show(show, sid, maze_id, numbers, old.get("entries", {}), datetime.now(timezone.utc))
    network = show.get("network") or show.get("webChannel") or {}
    country = (network.get("country") or {}).get("code") or ""
    region = country if re.fullmatch("[A-Z]{2}", country) else ""
    # Only the show's own aggregate can back up a missing IMDb score.
    aggregate = show.get("rating")
    rating = str(aggregate.get("average") or "") if isinstance(aggregate, dict) else ""
    if not re.fullmatch(r"[0-9](?:\.[0-9])?|10(?:\.0)?", rating) or float(rating) <= 0:
        rating = ""
    return {
        "tvmaze": maze_id,
        "tvmazeRating": rating,
        "numbers": numbers,
        "entries": rows,
        "region": region,
    }


def _suffix(n):
    digits = "零一二三四五六七八九"
    tens, ones = divmod(n, 10)
    return (
        "第"
        + (digits[tens] if tens > 1 else "")
        + ("十" if tens else "")
        + (digits[ones] if ones else "")
        + "季"
    )


def _number(row):
    matched = SEASON_NAME.search(row["title"])
    if not matched:
        return 0
    try:
        return chinese_number(matched[1] or matched[2])
    except ValueError:
        return -1


def _pick(candidates, hit, n, year):
    """Never use a namesake with a different premiere year for a season rating."""
    title = key(metadata.plain_title(hit["title"]))
    original = key(metadata.plain_title(hit.get("original", "")))
    possible = {}
    for row in candidates:
        if not year or row["year"] != year:
            continue
        name = key(metadata.plain_title(row["original"]))
        base = key(metadata.plain_title(row["title"]))
        number = _number(row)
        if not number and n == 1:
            # Some regional catalogues omit 第一季 on a split series. The
            # second separately rated subject must corroborate the first.
            if not any(_number(v) == 2 and key(metadata.plain_title(v["title"])) == base for v in candidates):
                continue
        elif number != n:
            continue
        same = (original and name == original) or (
            title == base and bool(re.search(r"[\u3400-\u9fff]", title))
        )
        if same:
            possible[row["subject"]] = row
    if len(possible) == 1:
        return next(iter(possible.values()))
    return None


def _split(candidates, hit, n, entries):
    """A missing international season can exist as two local parts.

    Require a complete title, original title and adjacent-season match. These
    records can supply artwork and a score, never an inferred episode count.
    """
    if n <= 1:
        return None
    first = _pick(candidates, hit, 1, hit.get("year"))
    if not first:
        return None
    title = key(metadata.plain_title(first["title"]))
    original = key(metadata.plain_title(first["original"]))
    if not title or not original:
        return None
    earliest = entries.get(str(n - 1), {}).get("year") or first["year"]
    latest = entries.get(str(n + 1), {}).get("year") or earliest + 3
    matches = [
        row
        for row in {v["subject"]: v for v in candidates}.values()
        if _number(row) == n
        and earliest <= row["year"] <= latest
        and key(metadata.plain_title(row["title"])) == title
        and key(metadata.plain_title(row["original"])) in (original, original + str(n))
    ]
    return matches[0] if len(matches) == 1 else None


def _season_data(hit, entries, candidates, n, record):
    row = _pick(candidates, hit, n, record.get("year"))
    if not row and record.get("name") and record["name"].startswith(hit.get("original", "") + ":"):
        row = _pick(candidates, {**hit, "original": record["name"]}, n, record.get("year"))
    if not row and not record.get("year"):
        row = _split(candidates, hit, n, entries)
    if not row:
        return {}
    data = {"douban": row["subject"], "year": row["year"]}
    if row.get("rating"):
        data.update(rating=row["rating"], scored=int(time.time()))
    cover = row.get("cover")
    if (
        (not record.get("art") or record.get("landscape"))
        and cover
        and not any(cover in v.get("images", []) for v in entries.values())
    ):
        data.update(
            images=[cover, *record.get("images", [])[:2]],
            art=secrets.token_hex(16),
            landscape=False,
            doubanArt=True,
        )
    return data


def scores(hit, data, active):
    """Read multiple independently reviewed season subjects in a single public search."""
    entries = data["entries"]
    needed = {
        int(n): row
        for n, row in entries.items()
        if not row.get("art")
        or (row.get("landscape") and row.get("douban"))
        or time.time() - max(row.get("scored", 0), row.get("rtChecked", 0)) > 14 * DAY
    }
    title = metadata.plain_title(hit["title"])
    if not needed or not safe_query(title) or not active():
        return
    candidates = metadata.series_page(title)
    # Localized and international catalogues may have different official
    # titles. A single secondary search uses the verified public name.
    original = metadata.plain_title(hit.get("original", ""))
    for idx in range(2):
        for n, record in list(needed.items()):
            update = _season_data(hit, entries, candidates, n, record)
            if update:
                yield str(n), update
                del needed[n]
        if not needed or not active() or idx or key(original) == key(title) or not safe_query(original):
            break
        if len(needed) <= 3 and candidates:
            break
        candidates.extend(metadata.series_page(original))
    # A search page holds at most 20 subjects. For a long-running show,
    # check at most four remaining seasons, never enumerate a whole index.
    if not candidates:
        return
    for n, record in list(needed.items())[:4]:
        if not active():
            return
        query = f"{title} {_suffix(n)}"
        matches = metadata.series_page(query)
        if not matches:
            break
        update = _season_data(hit, entries, [*candidates, *matches], n, record)
        if update:
            yield str(n), update


class SeasonCatalog:
    """Populate posters first, then fill ratings without delaying playback or local navigation."""

    def __init__(self, cinema):
        self.cinema = cinema
        self.jobs = {}

    def load(self, uid, retry=False):
        cinema = self.cinema
        with cinema.lock:
            item = cinema._view(uid)
            cached = item.get("seasonInfo", {})
            entries = cached.get("entries", {})
            no_aggregate = not item.get("extra", {}).get("rating") and not cached.get("tvmazeRating")
            missing = any(
                not v.get("art")
                or (v.get("landscape") and v.get("douban"))
                or not (v.get("rating") or v.get("rtRating"))
                for v in entries.values()
            )
            if (
                retry
                and cinema._data["online"]
                and cached
                and (not entries or missing or no_aggregate)
                and uid not in self.jobs
            ):
                if time.time() - cached.get("checked", 0) < 60:
                    raise ValueError("刚刚匹配过分季资料，请稍后再试")
                cached["until"] = 0
            if cinema._data["online"] and due(item) and uid not in self.jobs and len(self.jobs) < 4:
                if retry and no_aggregate:
                    cached = {**cached, "listed": 0}
                args = (uid, cinema.library.epoch, item["match"], _numbers(item), cached)
                worker = threading.Thread(target=self._run, args=args, name="cue-season-info", daemon=True)
                self.jobs[uid] = worker
                worker.start()
            detail = cinema.item(uid)
            return {
                k: detail[k]
                for k in (
                    "id",
                    "subject",
                    "rating",
                    "ratingSource",
                    "tvmaze",
                    "seasonInfo",
                    "seasonsDue",
                    "seasonsBusy",
                    "gaps",
                )
            }

    def _run(self, uid, epoch, hit, numbers, old):
        cinema = self.cinema
        worker = threading.current_thread()

        def active():
            with cinema.lock:
                return (
                    self.jobs.get(uid) is worker
                    and epoch == cinema.library.epoch
                    and cinema._data
                    and cinema._data["online"]
                    and cinema.items.get(uid, {}).get("match") is hit
                )

        def publish(data):
            with cinema.lock:
                if not active():
                    return
                for entry in cinema.items.values():
                    if (entry.get("match") or {}).get("subject") == hit["subject"]:
                        entry["seasonInfo"] = data
                cinema._save()

        data = None
        try:
            if not active():
                return
            try:
                if (
                    old.get("entries")
                    and numbers == old.get("numbers")
                    and old.get("version") == CATALOG_VERSION
                    and all(v.get("art") for v in old["entries"].values())
                    and time.time() - old.get("listed", 0) < DAY
                ):
                    data = {**old, "entries": {n: dict(v) for n, v in old["entries"].items()}}
                else:
                    data = fetch(hit, numbers, old, active)
                    data["listed"] = int(time.time())
            except ValueError:
                data = {
                    **old,
                    "numbers": numbers,
                    "entries": {
                        str(n): dict(
                            old.get("entries", {}).get(str(n))
                            or {"year": hit.get("year", 0) if n == 1 else 0, "images": [], "aired": []}
                        )
                        for n in numbers
                    },
                }
                data["listed"] = 0
            data["version"] = CATALOG_VERSION
            for record in data["entries"].values():
                record.pop("retryPortrait", None)
            publish(data)
            ttl = DAY if data.get("listed") else 1800
            for provider in (scores, season_scores):
                try:
                    for n, score in provider(hit, data, active):
                        with cinema.lock:
                            if not active():
                                return
                            data["entries"][n].update(score)
                except (ValueError, TypeError, AttributeError, KeyError, OSError):
                    ttl = 1800
            data = {**data, "until": int(time.time()) + ttl, "checked": int(time.time())}
        except (ValueError, TypeError, AttributeError, KeyError, OSError):
            # Preserve cached posters and ratings on network failure or throttling.
            data = {
                **(data or old),
                "version": CATALOG_VERSION,
                "numbers": numbers,
                "until": int(time.time()) + 1800,
                "checked": int(time.time()),
            }
        finally:
            with cinema.lock:
                try:
                    if data and active():
                        publish(data)
                        cinema._prune_art()
                finally:
                    if self.jobs.get(uid) is worker:
                        self.jobs.pop(uid, None)
