"""Private, encrypted media index for Cue's original Cover Flow stage."""

import json
import secrets
import threading
import time
import zlib
from collections import OrderedDict

from cryptography.fernet import InvalidToken
from fastapi import HTTPException

from . import quark_metadata as metadata
from . import quark_seasons, quark_subtitles, quark_tags
from . import quark_sources as sources
from .connectors import fetch_poster
from .quark import Quark
from .quark_collections import facets, groups
from .quark_episode import gaps
from .quark_scan import scan
from .quark_titles import flag_conflicts, norm, quality, recognize, sort_files

CATALOG_KEY = "quark_cinema_v1"
WATCH_KEY = "quark_progress_v1"
CAPTION_KEY = "quark_caption_choices_v1"
REFRESH_SECONDS = 12 * 3600
NEGATIVE_TTL = 3 * 86400


class Cancelled(Exception):
    pass


def section(item):
    declared = item.get("section")
    info = item.get("extra", {}).get("info", "").lower()
    if declared == "creator":
        return declared
    if declared == "documentary" or "纪录片" in info or "documentary" in info:
        return "documentary"
    if declared == "animation" or "动画" in info or "animation" in info:
        return "animation"
    return item["kind"]


def _art(item):
    return (item.get("match") or {}).get("art") or item.get("art", "")


def _display(item):
    """Project local edits without changing the scanned file names or numbering."""
    notes = item.get("overrides")
    if not notes:
        return item
    files = []
    for original in item["files"]:
        f = dict(original)
        note = notes.get(f["fid"])
        if note:
            if "topic" in note:
                f["originalTopic"] = f["topic"]
            else:
                f["originalPosition"] = [f["season"], f["episode"]]
                f.pop("slot", None)
                f.pop("label", None)
                f.pop("checkSeasons", None)
            f.update(note)
            f["adjusted"] = True
        files.append(f)
    if section(item) != "creator":
        flag_conflicts(files)
    result = dict(item, files=files)
    sort_files(result)
    return result


def _topics(item):
    titles = dict.fromkeys(item["aliases"])
    for f in item["files"]:
        titles[" ".join(str(v) for v in (f.get("episode"), f.get("topic"), f.get("date")) if v)] = None
    return list(titles)


def retain_episode_imports(entries, prior, files):
    """Keep a confirmed association for generic names like 01.mkv on later scans."""
    by_id = {entry["id"]: entry for entry in entries}
    scanned = {f["fid"]: f for f in files}
    by_file = {f["fid"]: entry for entry in entries for f in entry["files"]}
    for old in prior.values():
        imports = [f for f in old["files"] if f.get("episodeImport")]
        if not imports:
            continue
        target = by_id.get(old["id"])
        if not target:
            target = next(
                (
                    by_file[f["fid"]]
                    for f in old["files"]
                    if not f.get("episodeImport") and f["fid"] in by_file
                ),
                None,
            )
        if not target or target["kind"] != "series" or section(target) == "creator":
            continue
        for f in imports:
            raw = scanned.get(f["fid"])
            if not raw or raw["size"] != f["size"] or raw["name"] != f["name"]:
                continue
            assigned = by_file.get(f["fid"])
            if assigned:
                assigned["files"] = [x for x in assigned["files"] if x["fid"] != f["fid"]]
            path = " / ".join(filter(None, [raw.get("root_name"), *map(norm, raw["path"])]))
            target["files"].append(dict(f, folder=path or f["folder"], parent=raw.get("parent")))
        sort_files(target)
    entries[:] = [e for e in entries if e["files"]]


def carry_matches(entries, prior):
    """Retain a match across directory moves, never across conflicting subjects."""
    by_file = {f["fid"]: e for e in prior.values() for f in e["files"]}
    corrected = {
        f["fid"]: (f["size"], f["duration"], old["overrides"][f["fid"]])
        for old in prior.values()
        if old.get("overrides")
        for f in old["files"]
        if f["fid"] in old["overrides"]
    }
    for e in entries:
        for f in e["files"]:
            if f["fid"] in corrected:
                size, duration, edit = corrected[f["fid"]]
                if (
                    e["kind"] == "series"
                    and (size, duration) == (f["size"], f["duration"])
                    and ("topic" in edit) == (section(e) == "creator")
                ):
                    e.setdefault("overrides", {})[f["fid"]] = edit
        existing = prior.get(e["id"], {})
        if existing.get("art") and existing.get("section") == e.get("section"):
            if existing.get("cover_file") in {f["fid"] for f in e["files"]}:
                e.update(art=existing["art"], cover_file=existing["cover_file"])
        if e.get("section") == "creator":
            continue
        previous = {
            old["id"]: old
            for f in e["files"]
            if (old := by_file.get(f["fid"]))
            and old["kind"] == e["kind"]
            and old.get("section") != "creator"
            and (old.get("match") or old.get("manual"))
        }
        if len({(old.get("match") or {}).get("subject") for old in previous.values()}) > 1:
            continue
        old = max(
            previous.values(), key=lambda x: (bool(x.get("manual")), x["id"] == e["id"]), default=existing
        )
        for attr in ("match", "extra", "checked", "manual", "tags", "custom_tags", "seasonInfo"):
            if attr in old:
                e[attr] = old[attr]


def _gaps(item):
    if item["kind"] == "series" and section(item) != "creator":
        return gaps(item["files"], item.get("seasonInfo"))
    return {}


def summarize(item, history, missing=None):
    files = item["files"]
    hit = item.get("match") or {}
    serial = item["kind"] == "series"
    episodes = len({(f["season"], f.get("slot") or f["episode"] or f["fid"]) for f in files}) if serial else 0
    seasons = len({f["season"] for f in files if f["season"]}) if serial else 0
    missing = _gaps(item) if missing is None else missing
    # A Douban season subject is not a whole-series score for the wall or its filters.
    rating = item.get("extra", {}).get("rating", "")
    source = "IMDb" if sources.IMDB.fullmatch(hit.get("subject", "")) else "豆瓣"
    if serial:
        seasons_data = item.get("seasonInfo", {})
        if source != "IMDb":
            rating = ""
        elif not rating and seasons_data.get("tvmaze"):
            rating = seasons_data.get("tvmazeRating", "")
            source = "TVmaze"
    main = max(files, key=lambda f: (f["height"], f["size"]))
    last = max((history.get(f["fid"], {}) for f in files), key=lambda x: x.get("updated", 0), default={})
    return {
        "id": item["id"],
        "kind": item["kind"],
        "section": section(item),
        **facets(item, section(item)),
        "editions": max(0, len(files) - (episodes if serial else 1)),
        **({"topics": _topics(item)} if section(item) == "creator" else {}),
        "title": (metadata.plain_title(hit["title"]) if serial else hit["title"]) if hit else item["title"],
        "original": hit.get("original", ""),
        "year": hit.get("year") or item["year"],
        "localTitle": item["title"],
        "aliases": item.get("aliases", []),
        "art": _art(item),
        "matched": bool(hit),
        "episodes": episodes,
        "seasons": seasons,
        "missing": sum(map(len, missing.values())),
        "quality": main["quality"],
        "duration": 0 if serial else main["duration"],
        "versions": len(files),
        "updated": item["updated"],
        "last": last.get("updated", 0),
        "rating": rating,
        "ratingSource": source if rating else "",
        "manual": bool(item.get("manual")),
    }


def _details(subject, kind):
    if sources.IMDB.fullmatch(subject):
        return sources.facts(subject, kind)
    return metadata.details(subject)


def _plausible_duration(entry, extra):
    """A large runtime mismatch can flag the wrong remake or sequel.

    Do not reject alternate cuts, partial downloads, or TV episodes based on
    movie length. A manual match always takes precedence.
    """
    runtime = extra.get("minutes", 0) * 60
    if entry["kind"] != "movie" or entry["year"] or not runtime:
        return True
    known = [f["duration"] for f in entry["files"] if f["duration"] >= 2700]
    return not known or any(abs(t - runtime) <= max(12 * 60, runtime * 0.15) for t in known)


def _serialize(store, data):
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
    return store.cipher.encrypt(zlib.compress(raw)).decode()


def _load(store, key_name, default):
    raw = store.get_setting(key_name)
    if raw:
        try:
            return json.loads(zlib.decompress(store.cipher.decrypt(raw.encode())))
        except (InvalidToken, zlib.error, ValueError, UnicodeError):
            pass
    return default


def _kind(blob):
    if blob.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if blob.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if blob[:4] == b"RIFF" and blob[8:12] == b"WEBP":
        return "image/webp"
    raise ValueError("海报暂不可用")


class Cinema:
    """All mutations take the library lock. Never hold it during a metadata request."""

    def __init__(self, library):
        self.library = library
        self.store = library.store
        self.lock = library.lock
        self.cancel = threading.Event()
        self.worker = None
        self.status = {"state": "idle"}
        self._data = None
        self.items = {}
        self.history = {}
        self.captions = {}
        self.revision = secrets.token_hex(8)
        self.options = OrderedDict()
        self.seasons = quark_seasons.SeasonCatalog(self)
        self.tag_lock = threading.Lock()
        self.tag_after = 0
        self.art_limit = threading.BoundedSemaphore(4)
        self.art_locks = [threading.Lock() for _ in range(16)]

    def _ensure(self):
        if not self.library.read():
            raise HTTPException(401, "请先连接夸克网盘")
        if self._data is None:
            self._data = _load(
                self.store,
                CATALOG_KEY,
                {"items": [], "updated": 0, "sources": [], "stats": {}, "auto": True, "online": True},
            )
            self.items = {e["id"]: e for e in self._data["items"]}
            self.history = _load(self.store, WATCH_KEY, {})
            self.captions = _load(self.store, CAPTION_KEY, {})
            with self.store.db() as db:
                db.execute("CREATE TABLE IF NOT EXISTS quark_art (ref TEXT PRIMARY KEY, value BLOB NOT NULL)")
        return self._data

    def _save(self):
        self.store.set_setting(CATALOG_KEY, _serialize(self.store, self._data))
        self.changed()

    def changed(self):
        self.revision = secrets.token_hex(8)

    def clear(self):
        with self.lock:
            self.cancel.set()
            self._data = None
            self.items = {}
            self.history = {}
            self.captions = {}
            self.seasons.jobs.clear()
            self.options.clear()
            self.status = {"state": "idle"}
            self.changed()
            with self.store.db() as db:
                db.execute("DELETE FROM settings WHERE key IN (?,?,?)", (CATALOG_KEY, WATCH_KEY, CAPTION_KEY))
                db.execute("DROP TABLE IF EXISTS quark_art")

    def _lookup(self, uid):
        self._ensure()
        if uid not in self.items:
            raise HTTPException(404, "这部影片已不在片库中，请刷新")
        return self.items[uid]

    def _grouped(self):
        # Preserve original groups for later scans and manual corrections. Only
        # titles of the same media type with an identical verified ID can merge.
        groups = {}
        for entry in self.items.values():
            entry = _display(entry)
            sid = (entry.get("match") or {}).get("subject")
            groups.setdefault((entry["kind"], sid or entry["id"]), []).append(entry)
        for entries in groups.values():
            if len(entries) == 1:
                yield entries[0]
                continue
            combined = dict(entries[0])
            combined["files"] = [f for e in entries for f in e["files"]]
            combined["members"] = [e["id"] for e in entries]
            combined["manual"] = any(e.get("manual") for e in entries)
            combined["seasonInfo"] = next((e["seasonInfo"] for e in entries if e.get("seasonInfo")), {})
            combined["extra"] = next((e["extra"] for e in entries if e.get("extra")), {})
            sort_files(combined)
            yield combined

    def _view(self, uid):
        item = self._lookup(uid)
        if not item.get("match"):
            return _display(item)
        return next(e for e in self._grouped() if uid in e.get("members", [e["id"]]))

    def wall(self, revision=""):
        with self.lock:
            data = self._ensure()
            reply = {
                "revision": self.revision,
                "status": dict(self.status),
                "updated": data["updated"],
                "stats": data["stats"],
                "sources": data["sources"],
                "pinned": data.get("pinned", []),
                "tagsDue": bool(
                    data["online"]
                    and self.tag_after < time.time()
                    and quark_tags.pending(self.items.values())
                ),
                "auto": data["auto"],
                "online": data["online"],
                "refresh": time.time() - data["updated"] >= REFRESH_SECONDS,
            }
            if revision != self.revision:
                reply["items"] = [summarize(e, self.history) for e in self._grouped()]
                reply["collections"] = groups(reply["items"])
            return reply

    def item(self, uid):
        with self.lock:
            e = self._view(uid)
            hit = e.get("match") or {}
            missing = _gaps(e)
            return {
                **summarize(e, self.history, missing),
                "gaps": missing,
                **quark_seasons.public(e),
                "seasonsDue": self._data["online"] and quark_seasons.due(e),
                "seasonsBusy": uid in self.seasons.jobs,
                "files": [{**f, "progress": self.history.get(f["fid"])} for f in e["files"]],
                "subject": hit.get("subject", ""),
                "wikidata": e.get("tags", {}).get("work", ""),
                "publishedEpisodes": hit.get("episodes", 0),
                "extra": e.get("extra", {}),
                "online": self._data["online"] and section(e) != "creator",
            }

    def subtitle_versions(self, uid, fid):
        """Select an equivalent copy only on automatic opens. Never write watch progress here."""
        with self.lock:
            item = self._view(uid)
            base = next((f for f in item["files"] if f["fid"] == fid), None)
            if not base:
                raise ValueError("请选择片库中的文件")
            result = {"fid": fid, "labels": {}}
            serial = item["kind"] == "series"
            if (
                section(item) == "creator"
                or not base["quality"]
                or not base["duration"]
                or (serial and not base.get("episode"))
            ):
                return result
            fields = ("quality", "duration") + (("season", "episode", "slot") if serial else ())
            others = [
                f for f in item["files"] if f["fid"] != fid and all(f.get(k) == base.get(k) for k in fields)
            ]
            if not others:
                return result
            epoch = self.library.epoch
            candidates = [base, *others]
            labels = result["labels"]
            for f in candidates:
                hit = self.captions.get(f["fid"])
                if hit and hit["size"] == f["size"] and hit["expires"] > time.time():
                    labels[f["fid"]] = hit["label"]

        # Search all known equivalents. File names only determine probe order,
        # never a switch. Bound new requests and keep going on subsequent opens.
        others.sort(
            key=lambda f: (
                labels.get(f["fid"]) != "中英双语",
                quark_subtitles.language(f["name"])[1] != "中英双语",
            )
        )
        deadline, remaining = time.monotonic() + 5, 4
        for f in [base, *others]:
            key = f["fid"]
            if key not in labels:
                if not remaining or time.monotonic() >= deadline:
                    continue
                remaining -= 1
                try:
                    with self.library.reader() as (client, session):
                        if session != epoch:
                            break
                        label = quark_subtitles.edition_label(client, f, deadline)
                except ValueError:
                    continue
                with self.lock:
                    if self.library.epoch != epoch:
                        raise HTTPException(401, "请重新连接网盘")
                    labels[key] = label
                    self.captions.pop(key, None)
                    self.captions[key] = {
                        "label": label,
                        "size": f["size"],
                        "expires": int(time.time()) + 6 * 3600,
                    }
                    if len(self.captions) > 512:
                        self.captions = dict(list(self.captions.items())[-384:])
                    self.store.set_setting(CAPTION_KEY, _serialize(self.store, self.captions))
            if labels.get(key) == "中英双语":
                result["fid"] = key
                break
        if epoch != self.library.epoch:
            raise HTTPException(401, "请重新连接网盘")
        return result

    def info(self, uid):
        with self.lock:
            item = self._lookup(uid)
            subject = (item.get("match") or {}).get("subject")
            if section(item) == "creator" or not subject or not self._data["online"] or "extra" in item:
                return item.get("extra", {})
            epoch = self.library.epoch
        details = _details(subject, item["kind"])
        with self.lock:
            if (
                epoch != self.library.epoch
                or self.items.get(uid) is not item
                or not self._data["online"]
                or subject != (item.get("match") or {}).get("subject")
            ):
                return {}
            if details:
                item["extra"] = details
                self._save()
            return details

    def has_episode(self, job):
        self._ensure()
        gap = job["gap"]
        if gap["uid"] not in self.items:
            return False
        return any(
            f["season"] == gap["season"] and f["episode"] == gap["episode"]
            for f in self._view(gap["uid"])["files"]
        )

    def add_episode(self, job, row):
        """Publish only the verified saved video. Preserve the global scan timestamp."""
        with self.lock:
            self._ensure()
            gap = job["gap"]
            target = self.items.get(gap["uid"])
            if not target or target["kind"] != "series" or section(target) == "creator":
                return False
            if self.has_episode(job):
                return True
            if any(row["fid"] == f["fid"] for entry in self.items.values() for f in entry["files"]):
                return False
            file = {k: row.get(k, 0) for k in ("fid", "name", "duration", "size", "width", "height")}
            if row.get("parent"):
                file["parent"] = row["parent"]
            file.update(
                folder=job["path"],
                season=gap["season"],
                episode=gap["episode"],
                quality=quality(file),
                episodeImport=True,
            )
            target["files"].append(file)
            sort_files(target)
            target["updated"] = max(target["updated"], row.get("updated", 0))
            stats = self._data["stats"]
            stats["videos"] = stats.get("videos", 0) + 1
            self._save()
            return True

    def tag_batch(self):
        with self.tag_lock:
            with self.lock:
                if not self._ensure()["online"] or time.time() < self.tag_after:
                    return {"more": False}
                batch = quark_tags.pending(self.items.values())[: quark_tags.BATCH]
                epoch = self.library.epoch
                if not batch:
                    return {"more": False}
            try:
                results = quark_tags.fetch(batch)
            except ValueError:
                self.tag_after = time.time() + 900
                return {"more": False, "unavailable": True}
            with self.lock:
                if epoch != self.library.epoch or not self._data or not self._data["online"]:
                    return {"more": False}
                for item in self.items.values():
                    sid = (item.get("match") or {}).get("subject")
                    if sid in results and section(item) != "creator":
                        # A sparse or temporarily ambiguous public record should
                        # not erase useful prior results for this same subject.
                        previous = item.get("tags") or {}
                        incoming = results[sid]
                        if (
                            previous.get("work")
                            and incoming.get("work", previous["work"]) == previous["work"]
                        ):
                            item["tags"] = {**previous, **{k: v for k, v in incoming.items() if v}}
                        else:
                            item["tags"] = incoming
                self._save()
                return {"more": bool(quark_tags.pending(self.items.values()))}

    def save_tags(self, uid, tags):
        with self.lock:
            row = self._view(uid)
            for key in row.get("members", [uid]):
                self.items[key]["custom_tags"] = tags
            self._save()
            return self.item(uid)

    def annotate(self, uid, fid, *, topic=None, season=None, episode=None):
        """Correct a local issue title or one episode's numbering, or restore its automatic label."""
        with self.lock:
            view = self._view(uid)
            f = next((v for v in view["files"] if v["fid"] == fid), None)
            if not f or view["kind"] != "series":
                raise ValueError("请选择片库里的单期视频或剧集")
            edit = None
            targets = {fid}
            if section(view) == "creator":
                if season is not None or episode is not None:
                    raise ValueError("UP 主视频仅支持修改单期标题")
                if topic is not None:
                    if not topic.strip() or len(topic) > 160 or any(ord(c) < 32 for c in topic):
                        raise ValueError("请填写有效的单期标题")
                    edit = {"topic": topic.strip()}
                targets = {v["fid"] for v in view["files"] if v["slot"] == f["slot"]}
            elif topic is not None:
                raise ValueError("剧集仅支持修正季集号")
            elif season is not None or episode is not None:
                if season is None or episode is None or not 0 <= season <= 99 or not 1 <= episode <= 9999:
                    raise ValueError("请同时填写有效的季号和集号")
                edit = {"season": season, "episode": episode}
            for member in view.get("members", [uid]):
                raw = self.items[member]
                for file in raw["files"]:
                    if file["fid"] in targets:
                        if edit:
                            raw.setdefault("overrides", {})[file["fid"]] = edit
                        else:
                            raw.get("overrides", {}).pop(file["fid"], None)
            self._save()
            return self.item(uid)

    def progress(self, uid, fid, seconds, duration, done):
        with self.lock:
            item = self._view(uid)
            if not any(f["fid"] == fid for f in item["files"]):
                raise ValueError("请选择片库中的文件")
            at = min(seconds, duration) if duration else seconds
            self.history[fid] = {
                "at": 0 if done else at,
                "duration": duration,
                "done": done,
                "updated": int(time.time()),
            }
            if len(self.history) > 1500:
                self.history = dict(sorted(self.history.items(), key=lambda pair: pair[1]["updated"])[-1200:])
            self.store.set_setting(WATCH_KEY, _serialize(self.store, self.history))
            self.changed()
            return self.history[fid]

    def _select(self, item, hit, manual=False):
        if hit and hit.get("cover"):
            hit = {**hit, "art": secrets.token_hex(16)}
        if hit:
            item.pop("art", None)
            item.pop("cover_file", None)
        item["match"] = hit
        item.pop("seasonInfo", None)
        item.pop("extra", None)
        item.pop("tags", None)
        item["checked"] = int(time.time())
        item["manual"] = manual

    def options_for(self, uid, title):
        with self.lock:
            initial = self._lookup(uid)
            if section(initial) == "creator":
                raise ValueError("UP 主视频只在本机整理")
            if not self._data["online"]:
                raise ValueError("请先在片库管理中启用在线匹配")
            epoch = self.library.epoch
        values = metadata.search_options(title, initial["kind"])
        with self.lock:
            if self.library.epoch != epoch or self.items.get(uid) is not initial or not self._data["online"]:
                raise ValueError("请重新打开片库")
            result = []
            for value in values:
                token = secrets.token_hex(16)
                self.options[token] = (uid, time.monotonic() + 300, value)
                result.append({**{k: v for k, v in value.items() if k != "cover"}, "token": token})
            while len(self.options) > 48:
                self.options.popitem(last=False)
            return {"items": result}

    def match(self, uid, token):
        with self.lock:
            item = self._view(uid)
            if section(item) == "creator":
                raise ValueError("UP 主视频只在本机整理")
            if token:
                target, expires, hit = self.options.get(token, ("", 0, None))
                if target != uid or expires < time.monotonic():
                    raise ValueError("候选已过期，请重新搜索")
                self.options.pop(token, None)
            else:
                hit = None
            for member in item.get("members", [uid]):
                self._select(self.items[member], hit, True)
            self._save()
            self._prune_art()
            return self.item(uid)

    def _prune_art(self):
        active = {_art(e) for e in self.items.values()}
        active.update(row["art"] for e in self.items.values() for row in quark_seasons.art_rows(e))
        with self.store.db() as db:
            unused = [(row[0],) for row in db.execute("SELECT ref FROM quark_art") if row[0] not in active]
            db.executemany("DELETE FROM quark_art WHERE ref=?", unused)

    def _poster_source(self, ref):
        for e in self.items.values():
            if _art(e) == ref:
                return (e.get("match") or {}) if section(e) != "creator" else {}
            for row in quark_seasons.art_rows(e):
                if row["art"] == ref:
                    return row
        return None

    def poster(self, ref):
        if len(ref) != 32 or not all(c in "0123456789abcdef" for c in ref):
            raise HTTPException(404)
        with self.art_locks[int(ref[0], 16)]:
            with self.lock:
                self._ensure()
                epoch = self.library.epoch
                hit = self._poster_source(ref)
                if hit is None:
                    raise HTTPException(404)
                with self.store.db() as db:
                    cached = db.execute("SELECT value FROM quark_art WHERE ref=?", (ref,)).fetchone()
                if cached:
                    try:
                        image = self.store.cipher.decrypt(cached[0])
                        mime = _kind(image)
                        quark_seasons.check_shape(hit, image)
                        return image, mime
                    except (InvalidToken, ValueError):
                        pass
                if not self._data["online"] or not hit:
                    raise HTTPException(404)
            if not self.art_limit.acquire(timeout=6):
                raise HTTPException(503)
            try:
                if "images" in hit:
                    image = quark_seasons.artwork(hit)
                elif sources.IMDB.fullmatch(hit["subject"]):
                    image = sources.artwork(hit["subject"])
                else:
                    image = fetch_poster(hit["cover"])
                mime = _kind(image)
            except Exception:
                raise HTTPException(404, "海报暂时无法显示") from None
            finally:
                self.art_limit.release()
            with self.lock:
                if (
                    epoch != self.library.epoch
                    or not self._data["online"]
                    or self._poster_source(ref) is not hit
                ):
                    raise HTTPException(404)
                quark_seasons.check_shape(hit, image)
                with self.store.db() as db:
                    db.execute(
                        "INSERT OR REPLACE INTO quark_art VALUES(?,?)",
                        (ref, self.store.cipher.encrypt(image)),
                    )
                return image, mime

    def start(self, *, automatic=False, config=None):
        with self.lock:
            data = self._ensure()
            if self.status.get("state") == "busy":
                return dict(self.status)
            if automatic and data["updated"] and time.time() - data["updated"] < REFRESH_SECONDS:
                return dict(self.status)
            if config is None:
                config = {
                    "auto": data["auto"],
                    "sources": data["sources"],
                    "online": data["online"],
                    "pinned": data.get("pinned", []),
                }
            if not config["auto"] and not config["sources"]:
                raise ValueError("请至少选择一个影视目录")
            if not config["online"] and data["online"]:
                # A long or interrupted scan must not delay a request to go offline.
                data["online"] = False
                self.options.clear()
                self._save()
            self.cancel.set()
            token = self.cancel = threading.Event()
            self.status = {"state": "busy", "phase": "scan", "folders": 0, "videos": 0}
            self.worker = threading.Thread(
                target=self._work,
                args=(token, config),
                name="cue-quark-library",
                daemon=True,
            )
            self.worker.start()
            return dict(self.status)

    def stop(self):
        with self.lock:
            self.cancel.set()
            if self.status.get("state") == "busy":
                self.status = {**self.status, "state": "stopped", "message": "已停止更新"}
                if self._data is not None:
                    self._save()
            return dict(self.status)

    def _work(self, token, config):
        def check():
            if token.is_set() or token is not self.cancel:
                raise Cancelled()

        def tick(stats):
            with self.lock:
                check()
                self.status.update(stats)

        thumbnails = {}

        def fetch(folder, page):
            token.wait(0.22)
            with self.library.reader() as (client, _):
                check()
                client.thumbnails = thumbnails
                return client.files(folder, "", page)

        try:
            snapshot = scan(
                fetch,
                None if config["auto"] else config["sources"],
                pinned=config.get("pinned", []) if config["auto"] else [],
                tick=tick,
                retry=lambda: token.wait(2),
            )
            check()
            self.publish(snapshot, config, token)
            self.enrich(token, thumbnails)
        except Cancelled:
            pass
        except Exception:
            with self.lock:
                if token is self.cancel and not token.is_set():
                    self.status = {
                        **self.status,
                        "state": "error",
                        "message": "片库更新未完成，请检查网盘连接后重试",
                    }

    def publish(self, snapshot, config, token):
        entries = recognize(snapshot["files"])
        stats = snapshot["stats"]
        with self.lock:
            if token.is_set() or token is not self.cancel:
                raise Cancelled()
            previous = self._ensure()
            if (stats["errors"] or stats["limited"]) and previous["updated"]:
                self.status = {
                    **self.status,
                    "state": "error",
                    "message": "目录未读完，已保留原片库。请缩小范围或稍后重试",
                }
                raise Cancelled()
            retain_episode_imports(entries, self.items, snapshot["files"])
            carry_matches(entries, self.items)
            self.items = {e["id"]: e for e in entries}
            self._data = {
                "items": entries,
                "sources": snapshot["sources"],
                "pinned": config.get("pinned", []),
                "stats": stats,
                "updated": int(time.time()),
                "auto": config["auto"],
                "online": config["online"],
            }
            self._save()
            self._prune_art()
            self.status = {
                **stats,
                "state": "busy",
                "phase": "metadata",
                "processed": 0,
                "total": len(entries),
            }

    def _thumbnail(self, entry, thumbnails, token):
        if entry.get("art") or not thumbnails:
            return
        # One private thumbnail per local title. No original file is downloaded.
        for f in entry["files"][:3]:
            url = thumbnails.get(f["fid"])
            if not url:
                continue
            with self.lock:
                if token.is_set() or token is not self.cancel:
                    raise Cancelled()
                client = Quark(self.library.read()["cookies"])
            try:
                img = client.channel_thumbnail(url)
                _kind(img)
            except ValueError:
                continue
            with self.lock:
                if token.is_set() or token is not self.cancel or self.items.get(entry["id"]) is not entry:
                    raise Cancelled()
                if entry.get("match"):
                    return
                ref = secrets.token_hex(16)
                with self.store.db() as db:
                    db.execute("INSERT INTO quark_art VALUES(?,?)", (ref, self.store.cipher.encrypt(img)))
                entry.update(art=ref, cover_file=f["fid"])
                self.changed()
            return

    def enrich(self, token, thumbnails=None):
        with self.lock:
            if token.is_set() or token is not self.cancel:
                raise Cancelled()
            entries = list(self.items.values())
            online = self._data["online"]
        answers = {}
        details = {}
        unavailable = 0
        failures = 0
        for n, e in enumerate(entries, 1):
            if token.is_set():
                raise Cancelled()
            if e.get("section") == "creator" or (not e.get("match") and (e.get("local_only") or not online)):
                self._thumbnail(e, thumbnails, token)
                continue
            with self.lock:
                if token is not self.cancel:
                    raise Cancelled()
                self.status["processed"] = n
                if (
                    e.get("manual")
                    or e.get("local_only")
                    or e.get("match")
                    or time.time() - e.get("checked", 0) < NEGATIVE_TTL
                    or not online
                ):
                    continue
            if failures >= 3:
                continue
            hit = None
            try:
                hit = metadata.find_title(e, answers)
                failures = 0
            except ValueError:
                failures += 1
                unavailable += 1
                continue
            extra = {}
            if hit and not token.is_set():
                subject = hit["subject"]
                if subject not in details:
                    try:
                        details[subject] = _details(subject, e["kind"])
                    except ValueError:
                        # Display the verified cover. Missing details are retried on open.
                        details[subject] = {}
                extra = details[subject]
                if not _plausible_duration(e, extra):
                    hit = None
            with self.lock:
                if token.is_set() or token is not self.cancel:
                    raise Cancelled()
                if not e.get("manual"):
                    self._select(e, hit)
                    if hit and extra:
                        e["extra"] = extra
                    self.changed()
                if n % 15 == 0:
                    self._save()
        with self.lock:
            if token.is_set() or token is not self.cancel:
                raise Cancelled()
            self._save()
            self.status.update(
                state="done", phase="done", matched=sum(bool(e.get("match")) for e in self._grouped())
            )
            if unavailable:
                self.status["message"] = "部分影片资料暂不可用，原有影片仍可播放"
            if self._data["stats"]["errors"] or self._data["stats"]["limited"]:
                self.status["message"] = "部分目录未读完，请刷新或缩小范围"
