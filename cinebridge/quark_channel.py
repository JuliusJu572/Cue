"""Opt-in, local text index of public Telegram channels. No Telegram login.

The crawler only reads bounded pages under t.me/s/<validated name>. It never
visits links in posts. Only an explicit preview resolves a Quark share.
"""

import json
import os
import re
import secrets
import threading
import time
import unicodedata
import zlib
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit
from urllib.request import getproxies

import httpx
from bs4 import BeautifulSoup
from cryptography.fernet import InvalidToken
from pydantic import BaseModel, ConfigDict, Field

from .quark import share_code

KEY = "quark_public_channel_v1"
MAX_POSTS = 100000
MAX_SOURCES = 8
SUGGESTIONS = "quark_channel_candidates_v1"
MAX_HTML = 2 * 1024 * 1024
PAGE_SIZE = 20
DELAY = 1.25
NAME = r"[A-Za-z][A-Za-z0-9_]{3,31}"
PUBLIC = re.compile(
    rf"(?:@({NAME})|(?:https://)?t\.me/(?:s/)?({NAME})(?:/[1-9]\d{{0,10}})?/?"
    r"(?:\?before=([1-9]\d{0,10}))?)",
    re.I,
)
QUARK_LINK = re.compile(r"https://pan\.quark\.cn/s/[a-zA-Z0-9_-]{4,64}(?:[?#][^\s<>]*)?", re.I)
CODE = re.compile(r"(?:提取码|访问码|密码)\s*[:：]?\s*([a-zA-Z0-9]{4,12})\b")
UNAVAILABLE = "暂时无法读取 Telegram 公开页面，请检查本机网络或稍后更新"
NO_PUBLIC = "未找到公开消息，请检查频道链接及网页预览权限"


def parse_channel(address):
    match = PUBLIC.fullmatch(address.strip())
    if not match:
        raise ValueError("请输入公开频道的 https://t.me/s/… 链接或 @频道名")
    return match[1] or match[2], int(match[3] or 0)


def clean(value):
    value = re.sub(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]", "", value)
    return " ".join(value.split()).strip(" ▎|•｜")


def normalized(value):
    value = unicodedata.normalize("NFKC", value).casefold()
    return re.sub(r"[\W_]+", "", value)


def _plain(value):
    return clean(CODE.sub("", re.sub(r"(?:https?://|t\.me/)\S+", "", value)))


def _text_and_links(body):
    """Keep text, hashtags and per-link labels, but never HTML or remote images."""
    for tag in body.select("script,style,iframe,video,audio,img"):
        tag.decompose()
    for br in body.select("br"):
        br.replace_with("\n")
    links = []
    # Only trust an anchor's destination. A deceptive anchor label isn't a share.
    for tag in body.select("a[href]"):
        href = tag["href"].strip()
        if QUARK_LINK.fullmatch(href) and len(href) <= 512:
            links.append((href, _plain(tag.get_text(" ", strip=True))))
            tag.replace_with(f"\x1e{len(links)}\x1f")
        elif href.startswith(("https://", "http://", "tg:")):
            tag.replace_with(" " + _plain(tag.get_text(" ", strip=True)) + " ")
    text = body.get_text()
    result, labels, lines, seen = [], [], [], set()
    for line in text.split("\n"):
        parts = re.split(r"\x1e(\d+)\x1f", line)
        calls = []
        for i in range(1, len(parts), 2):
            index = int(parts[i]) - 1
            if 0 <= index < len(links):
                calls.append((*links[index], parts[i - 1], parts[i + 1]))
        for match in QUARK_LINK.finditer(line):
            if not match.start() or line[match.start() - 1] not in "/=.?&:":
                calls.append((match[0], "", line[: match.start()], line[match.end() :]))
        label = _plain(" ".join(parts[::2]))
        if label:
            lines.append(label)
        for href, caption, before, after in calls:
            try:
                code, pwd = share_code(href)
            except ValueError:
                continue
            if code in seen or len(result) >= 24:
                continue
            # Don't borrow a pickup code from Baidu/Ali or a different line.
            inline = CODE.match(after.strip(" \t,，|·()（）"))
            if not pwd and inline:
                pwd = inline[1]
            seen.add(code)
            desc = _plain(before).strip(" ：:·-") or caption
            if not desc or desc in {"夸克", "夸克网盘", "链接", "点击下载"}:
                desc = lines[-1] if lines else "夸克网盘"
            labels.append(desc)
            result.append({"ref": secrets.token_hex(16), "code": code, "pwd": pwd, "label": desc[:90]})
    title = next((s for s in lines if len(normalized(s)) >= 2), "") or next(iter(labels), "频道消息")
    title = re.sub(r"^(?:名称|标题|片名)\s*[:：]\s*", "", title) or title
    return title[:140], clean(" ".join(dict.fromkeys([*lines, *labels])))[:2000], result


def parse_page(html, name, before=0):
    soup = BeautifulSoup(html, "html.parser")
    rows = []
    for post in soup.select(".tgme_widget_message[data-post]")[:100]:
        match = re.fullmatch(re.escape(name) + r"/([1-9]\d{0,10})", post["data-post"], re.I)
        if not match or (before and int(match[1]) >= before):
            continue
        body = post.select_one(".tgme_widget_message_text:not(.js-message_reply_text)")
        quote = post.select_one(".js-message_reply_text")
        date = post.select_one("time[datetime]")
        day = date["datetime"][:10] if date else ""
        title, text, links = _text_and_links(body) if body else ("频道消息", "", [])
        if quote:
            text = (text + " " + _plain(quote.get_text(" ", strip=True)))[:2000]
        rows.append(
            {
                "id": int(match[1]),
                "day": day if re.fullmatch(r"\d{4}-\d\d-\d\d", day) else "",
                "title": title,
                "text": text,
                "links": links,
            }
        )
    if not rows:
        raise ValueError(NO_PUBLIC)
    cursor = 0
    # Derive only the numeric cursor, never follow a supplied URL.
    for tag in soup.select("a.tme_messages_more[href]"):
        m = re.fullmatch(r"/s/" + re.escape(name) + r"\?before=([1-9]\d{0,10})", tag["href"], re.I)
        if m and int(m[1]) == min(p["id"] for p in rows):
            cursor = int(m[1])
    return rows, cursor


def _public_client():
    # Only Telegram HTML uses the existing HTTPS proxy. No shared cookie jar.
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or getproxies().get("https")
    if proxy and urlsplit(proxy).scheme not in ("http", "https"):
        proxy = None
    return httpx.Client(
        proxy=proxy,
        trust_env=False,
        timeout=httpx.Timeout(12, connect=6),
        follow_redirects=False,
        headers={"Accept": "text/html", "Accept-Encoding": "gzip"},
    )


def fetch(name, before=0, *, query="", client=None):
    parse_channel("@" + name)
    try:
        if client is None:
            with _public_client() as client:
                return fetch(name, before, query=query, client=client)
        params = {"before": before} if before else {}
        if query:
            params["q"] = query
        client.cookies.clear()
        with client.stream("GET", f"https://t.me/s/{name}", params=params) as r:
            if r.status_code == 429:
                raise ValueError("频道请求过于频繁，请稍后更新")
            if r.status_code != 200 or "text/html" not in r.headers.get("content-type", ""):
                raise ValueError(NO_PUBLIC if r.status_code in (302, 404) else UNAVAILABLE)
            raw = bytearray()
            for chunk in r.iter_bytes(chunk_size=32768):
                raw.extend(chunk)
                if len(raw) > MAX_HTML:
                    raise ValueError("频道页面过大，已停止读取")
    except (httpx.HTTPError, httpx.InvalidURL, OSError, ImportError):
        raise ValueError(UNAVAILABLE) from None
    html = raw.decode("utf-8", errors="replace")
    if query and "tgme_channel_info" in html and "data-post=" not in html:
        return [], 0
    return parse_page(html, name, before)


class Channel:
    """An encrypted per-channel cache. A page and its cursor commit together."""

    def __init__(self, store, key=KEY):
        self.key = key
        self.remote = {}
        self.store = store
        self.lock = threading.RLock()
        self.cancel = threading.Event()
        self.running = False
        self.error = ""
        self.data = None
        self.posts = {}
        self.last = 0

    def _ensure(self):
        if self.data is not None:
            return
        encrypted = self.store.get_setting(self.key)
        if not encrypted:
            self.data = {}
            return
        try:
            state = json.loads(self.store.cipher.decrypt(encrypted.encode()))
            self.posts.clear()
            with self.store.db() as db:
                for row in db.execute("SELECT value FROM quark_feed WHERE slot=?", (self.key,)):
                    payload = zlib.decompress(self.store.cipher.decrypt(row[0]))
                    for post in json.loads(payload):
                        self._index(post)
            self.data = state
            previous = state.pop("posts", None)
            if previous:
                for post in previous:
                    self._index(post)
                self.data["limited"] = False
                self._save(previous)
        except (InvalidToken, ValueError, zlib.error):
            raise ValueError("本机频道索引不可用，请重新添加频道") from None

    def _index(self, post):
        post["_title"] = normalized(post["title"])
        post["_text"] = normalized(post["text"] + " " + post["day"])
        self.posts[post["id"]] = post

    def _save(self, changes=()):
        if changes:
            self.data["oldest"] = self.posts[min(self.posts)]["day"]
            self.data["latest"] = self.posts[max(self.posts)]["day"]
        header = self.store.cipher.encrypt(json.dumps(self.data).encode()).decode()
        batches = []
        for block in {p["id"] // 64 for p in changes}:
            rows = [
                {k: v for k, v in self.posts[n].items() if not k.startswith("_")}
                for n in range(block * 64, block * 64 + 64)
                if n in self.posts
            ]
            blob = json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode()
            batches.append((self.key, block, self.store.cipher.encrypt(zlib.compress(blob, 3))))
        with self.store.write_db() as db:
            db.executemany("INSERT OR REPLACE INTO quark_feed(slot,block,value) VALUES (?,?,?)", batches)
            db.execute("INSERT OR REPLACE INTO settings(key,value) VALUES (?,?)", (self.key, header))

    def stop(self, pause=False):
        with self.lock:
            self.cancel.set()
            self.running = False
            if pause:
                self._ensure()
                if self.data:
                    self.data["paused"] = True
                    self._save()

    def clear(self):
        with self.lock:
            self.stop()
            self.remote.clear()
            self.posts.clear()
            self.error, self.data, self.last = "", {}, 0
            with self.store.db() as db:
                db.execute("DELETE FROM settings WHERE key=?", (self.key,))
                db.execute("DELETE FROM quark_feed WHERE slot=?", (self.key,))

    def _status(self):
        fields = ("name", "anchor", "updated", "limited", "oldest", "latest", "paused")
        return {k: self.data[k] for k in fields if k in self.data} | {
            "pending": self.pending if self.running else "",
            "running": self.running,
            "error": self.error,
            "count": len(self.posts),
            "more": bool(self.data.get("cursor") or self.data.get("gap")),
        }

    def start(self, address="", automatic=False):
        with self.lock:
            self._ensure()
            if self.running:
                if address:
                    raise ValueError("频道正在更新，请稍后更改")
                return self._status()
            if address:
                name, anchor = parse_channel(address)
            elif self.data:
                name, anchor = self.data["name"], self.data["anchor"]
            else:
                raise ValueError("请先添加公开频道")
            if automatic and (self.data.get("paused") or self.data.get("limited")):
                return self._status()
            age = time.time() - max(self.last, self.data.get("updated", 0))
            if automatic and not self._status()["more"] and age < 900:
                return self._status()
            if not address and not self.data.get("paused") and time.time() - self.last < 10:
                return self._status()
            self.running = True
            self.pending = name
            self.last = time.time()
            self.error = ""
            self.cancel = token = threading.Event()
            threading.Thread(
                target=self._run, args=(token, name, anchor), daemon=True, name="public-channel"
            ).start()
            return self._status()

    def _page(self, token, name, anchor, cursor, posts, older, head):
        if older and cursor and older >= cursor:
            raise ValueError(NO_PUBLIC)
        if not self.data:
            self.data = {"name": name, "cursor": older}
            head = False
        if head and not cursor:
            self.data["cutoff"] = max(self.posts, default=0)
        for row in posts:
            prior = self.posts.get(row["id"], {})
            refs = {v["code"]: v["ref"] for v in prior.get("links", [])}
            for link in row["links"]:
                link["ref"] = refs.get(link["code"], link["ref"])
            self._index(row)
        if head:
            # Close gaps after a long absence independently of older backfill.
            self.data["gap"] = older if older and older > self.data.get("cutoff", 0) else 0
        else:
            self.data["cursor"] = older
        self.data.update(
            anchor=anchor, updated=int(time.time()), paused=False, limited=len(self.posts) >= MAX_POSTS
        )
        self._save(posts)

    def _run(self, token, name, anchor):
        try:
            last_head = 0
            page = 0
            with _public_client() as client:
                while not token.is_set():
                    if page and token.wait(DELAY):
                        return
                    with self.lock:
                        if token.is_set():
                            return
                        cursor = self.data.get("gap", 0)
                        head = bool(cursor) or not page or time.monotonic() - last_head > 900
                        if not head:
                            cursor = self.data.get("cursor", 0)
                            if not cursor:
                                return
                        elif not cursor:
                            last_head = time.monotonic()
                    for attempt in range(3):
                        if token.is_set():
                            return
                        try:
                            posts, older = fetch(name, cursor, client=client)
                            break
                        except ValueError as exc:
                            if attempt == 2 or str(exc) != UNAVAILABLE:
                                raise
                            if token.wait(4 * (attempt + 1)):
                                return
                    with self.lock:
                        if token.is_set():
                            return
                        self._page(token, name, anchor, cursor, posts, older, head)
                        page += 1
                        if self.data["limited"] or not self._status()["more"]:
                            return
        except Exception as exc:
            with self.lock:
                if not token.is_set():
                    self.error = (
                        str(exc)
                        if type(exc) is ValueError
                        and str(exc)
                        in {NO_PUBLIC, "频道请求过于频繁，请稍后更新", "频道页面过大，已停止读取"}
                        else UNAVAILABLE
                    )
        finally:
            with self.lock:
                if not token.is_set():
                    self.running = False

    def status(self):
        with self.lock:
            self._ensure()
            return self._status()

    def rows(self, query="", online=False):
        with self.lock:
            self._ensure()
            name = self.data.get("name")
            rows = list(self.posts.values())
            if not online or not name:
                return rows, ""
            now = time.monotonic()
            self.remote = {q: entry for q, entry in self.remote.items() if now - entry[0] < 1800}
            if query in self.remote:
                return _union(rows, self.remote[query][1]), ""
            if now - getattr(self, "requested", -10) < 2:
                return rows, "请稍后再查询频道历史"
            self.requested = now
        try:
            extra, _ = fetch(name, query=query)
        except Exception:
            return rows, UNAVAILABLE
        with self.lock:
            if self.data.get("name") != name:
                return [], ""
            if len(self.remote) >= 20:
                self.remote.pop(next(iter(self.remote)))
            self.remote[query] = (now, extra)
            return _union(rows, extra), ""

    def resolve(self, ref):
        with self.lock:
            self._ensure()
            groups = [self.posts.values()]
            groups.extend(rows for when, rows in self.remote.values() if time.monotonic() - when < 1800)
            for group in groups:
                for row in group:
                    for link in row["links"]:
                        if link["ref"] == ref:
                            return "https://pan.quark.cn/s/" + link["code"], link["pwd"]
        return None


def _union(rows, extra):
    seen = {p["id"] for p in rows}
    return rows + [row for row in extra if row["id"] not in seen]


class Search(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    query: str = Field(default="", max_length=100)
    page: int = Field(default=1, ge=1, le=MAX_POSTS * MAX_SOURCES // PAGE_SIZE)
    only: bool = True
    anchor: bool = False
    source: str = Field(default="", pattern=f"^(?:{NAME})?$")
    online: bool = False


class Update(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    address: str = Field(default="", max_length=160)
    automatic: bool = False
    source: str = Field(default="", pattern=f"^(?:{NAME})?$")


class Suggestion(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    address: str = Field(min_length=1, max_length=160)
    remove: bool = False


class Channels:
    """Avoid plaintext identifiers on disk. Each channel owns a stable encrypted slot."""

    def __init__(self, store):
        self.lock = threading.RLock()
        with store.db() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS quark_feed (slot TEXT, block INTEGER, value BLOB NOT NULL, PRIMARY KEY(slot,block))"
            )
        self.store = store
        self.slots = [Channel(store, KEY if not i else f"{KEY}_{i}") for i in range(MAX_SOURCES)]

    def suggestions(self):
        with self.lock:
            try:
                encrypted = self.store.get_setting(SUGGESTIONS)
                return json.loads(self.store.cipher.decrypt(encrypted.encode())) if encrypted else []
            except (InvalidToken, ValueError, TypeError):
                return []

    def suggest(self, address, remove=False, *, label=""):
        """Remember an optional public address locally without contacting it."""
        name, anchor = parse_channel(address)
        with self.lock:
            items = [s for s in self.suggestions() if s["name"].casefold() != name.casefold()]
            if not remove:
                if len(items) >= 40:
                    raise ValueError("最多可保存 40 个候选频道")
                items.append({"name": name, "anchor": anchor, "label": label[:40]})
            encoded = json.dumps(items, ensure_ascii=False).encode()
            self.store.set_setting(SUGGESTIONS, self.store.cipher.encrypt(encoded).decode())
            return {"candidates": items}

    def stop(self):
        for channel in self.slots:
            channel.stop()

    def clear(self, name=""):
        with self.lock:
            if not name:
                with self.store.write_db() as db:
                    db.execute("DELETE FROM settings WHERE key=?", (SUGGESTIONS,))
            for slot in self.slots:
                if not name or slot.status().get("name") == name:
                    slot.clear()

    def start(self, address="", automatic=False, source=""):
        with self.lock:
            if address:
                name, _ = parse_channel(address)
                free = None
                for slot in self.slots:
                    info = slot.status()
                    current = info.get("name") or info.get("pending")
                    if current and current.casefold() == name.casefold():
                        return slot.start(address)
                    if not current and free is None:
                        free = slot
                if not free:
                    raise ValueError(f"最多可添加 {MAX_SOURCES} 个公开频道")
                return free.start(address)
            for slot in self.slots:
                name = slot.status().get("name")
                if name and (not source or name == source):
                    slot.start(automatic=automatic)
            return {"started": True}

    def resolve(self, ref):
        for slot in self.slots:
            result = slot.resolve(ref)
            if result:
                return result
        raise ValueError("分享已更新或过期，请返回频道重新搜索")

    def search(self, request, imported=()):
        query = request.query
        if request.online and (
            not normalized(query)
            or re.search(r"(?:https?://|magnet:|pan\.quark\.cn|密码|提取码|cookie|token=)", query, re.I)
        ):
            raise ValueError("在线检索仅支持公开的片名或关键词")
        terms = [normalized(word) for word in query.split() if normalized(word)]
        with self.lock:
            info = [(slot, slot.status()) for slot in self.slots]
        sources = [
            entry for _, entry in info if entry.get("name") or entry.get("running") or entry.get("error")
        ]
        selected = [
            (slot, item)
            for slot, item in info
            if item.get("name") and (not request.source or request.source == item["name"])
        ]
        results = []
        errors = []

        def read(pair):
            return pair[0].rows(query, request.online)

        if request.online and len(selected) > 1:
            with ThreadPoolExecutor(max_workers=2) as pool:
                pages = list(pool.map(read, selected))
        else:
            pages = [read(pair) for pair in selected]
        for (_, src), (posts, error) in zip(selected, pages, strict=True):
            if error:
                errors.append(src["name"] + " · " + error)
            for post in posts:
                if request.only and not post["links"]:
                    continue
                if request.anchor and src.get("anchor") and post["id"] >= src["anchor"]:
                    continue
                score = 0
                if terms:
                    title = post.get("_title") or normalized(post["title"])
                    text = post.get("_text") or normalized(post["text"] + " " + post["day"])
                    if not all(word in text or word in title for word in terms):
                        continue
                    score = sum(word in title for word in terms) + int(title.startswith(terms[0]))
                results.append((score, post["day"], post["id"], src["name"], post))
        results.sort(key=lambda p: p[:3], reverse=True)
        start = (request.page - 1) * PAGE_SIZE
        items = []
        for _, day, pid, name, post in results[start : start + PAGE_SIZE]:
            shares = [
                {"ref": v["ref"], "label": v["label"], "imported": v["ref"] in imported}
                for v in post["links"]
            ]
            excerpt = re.sub(r"^(?:名称|标题|片名)\s*[:：]\s*", "", post["text"])
            excerpt = re.sub(r"^描述\s*[:：]\s*", "", excerpt.removeprefix(post["title"]).strip())
            items.append(
                {
                    "source": name,
                    "post": pid,
                    "day": day,
                    "title": post["title"],
                    "excerpt": excerpt[:160],
                    "shares": shares,
                }
            )
        return {
            "sources": sources,
            "candidates": self.suggestions(),
            "total": len(results),
            "items": items,
            "page": request.page,
            "errors": errors,
            "has_more": start + len(items) < len(results),
        }


def mount_channel(router, library):
    channels = library.channel

    @router.post("/channel/search")
    def search(body: Search):
        with library.lock:
            session = library.read()
            epoch = library.epoch
        if not session:
            raise ValueError("请先连接夸克网盘")
        result = channels.search(body, session.get("channel_imports", []))
        if epoch != library.epoch:
            raise ValueError("请重新连接夸克网盘")
        return result

    @router.post("/channel/candidates")
    def candidate(body: Suggestion):
        with library.lock:
            if not library.read():
                raise ValueError("请先连接夸克网盘")
            return channels.suggest(**body.model_dump())

    @router.post("/channel/sync")
    def sync(body: Update):
        with library.lock:
            if not library.read():
                raise ValueError("请先连接夸克网盘")
            return channels.start(**body.model_dump())

    @router.post("/channel/{name}/pause")
    def pause(name: str):
        with library.lock:
            if not library.read():
                raise ValueError("请先连接夸克网盘")
            with channels.lock:
                for slot in channels.slots:
                    if name and name in (slot.status().get("name"), slot.status().get("pending")):
                        slot.stop(pause=True)
                        return {"paused": True}
        raise ValueError("请选择正在同步的频道")

    @router.delete("/channel/{name}")
    def clear(name: str):
        if not re.fullmatch(NAME, name):
            raise ValueError("请选择已添加的公开频道")
        with library.lock:
            if not library.read():
                raise ValueError("请先连接夸克网盘")
            channels.clear(name)
            return {"removed": True}
