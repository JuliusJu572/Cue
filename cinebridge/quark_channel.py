"""Opt-in, local text index of public Telegram channels. No Telegram login.

The crawler only reads bounded pages under t.me/s/<validated name>. It never
visits links in posts. Only an explicit preview resolves a Quark share.
"""

import heapq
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
from .quark_episode import Gap, Repair, repair_rank, requested_gaps, requested_item
from .quark_feed import Pages, trim_pages

KEY = "quark_public_channel_v1"
MAX_POSTS = 100000
MAX_SOURCES = 12
SUGGESTIONS = "quark_channel_candidates_v1"
MAX_HTML = 2 * 1024 * 1024
PAGE_SIZE = 20
DELAY = 1.25
INDEX_IDLE_SECONDS = 120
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
    value = re.sub(r"[\W_]+", "", value).replace("奧", "奥").replace("惡", "恶")
    return re.sub(r"(?:恶搞)?恶g之家", "恶搞之家", value)


def headline(value):
    """Ignore references to a different show in a synopsis or cast list."""
    value = re.split(r"(?:资源描述|描述|剧情简介|简介|演员|主演|导演)\s*[:：]|[。！？]", value, 1)[0]
    if value.startswith("《") and "》" in value:
        value = value.partition("》")[0]
    return normalized(value[:96])


def _plain(value):
    return clean(CODE.sub("", re.sub(r"(?:https?://|t\.me/)\S+", "", value)))


OTHER_DRIVES = {
    "alipan.com": "阿里云盘",
    "aliyundrive.com": "阿里云盘",
    "pan.baidu.com": "百度网盘",
    "pan.xunlei.com": "迅雷云盘",
    "115.com": "115 网盘",
    "cloud.189.cn": "天翼云盘",
    "123pan.com": "123 云盘",
    "drive.google.com": "Google Drive",
}
GENERIC_LINK = re.compile(
    r"^(?:夸克(?:网盘|云盘)?|网盘|下载|度|百[度毒](?:网盘)?|阿里(?:云盘)?|链接|点击(?:下载|保存)|电影|动漫|电视剧|韩剧|剧集|资源|[^\w])+$"
)


def _providers(body):
    names = []
    for tag in body.select("a[href]"):
        try:
            host = urlsplit(tag["href"]).hostname or ""
        except ValueError:
            continue
        for domain, label in OTHER_DRIVES.items():
            if host == domain or host.endswith("." + domain):
                names.append(label)
    return list(dict.fromkeys(names))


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
    result, labels, lines, seen, nearby = [], [], [], set(), []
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
            if not GENERIC_LINK.fullmatch(label.strip(" ：:👇↓")):
                nearby.append(label)
        for href, caption, before, after in calls:
            try:
                code, pwd = share_code(href)
            except ValueError:
                continue
            if code in seen or len(result) >= 64:
                continue
            # Don't borrow a pickup code from Baidu/Ali or a different line.
            inline = CODE.match(after.strip(" \t,，|·()（）"))
            if not pwd and inline:
                pwd = inline[1]
            seen.add(code)
            desc = _plain(before).strip(" ：:·-") or caption
            if not desc or GENERIC_LINK.fullmatch(desc.strip(" ：:👇↓")):
                # A common digest puts the film, quality, other providers and
                # the Quark URL on separate lines. Stop at the last Quark link.
                desc = " · ".join(nearby[-3:]) or "夸克网盘"
            nearby.clear()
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
        providers = _providers(body) if body else []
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
                "providers": providers,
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
    proxy = (
        os.environ.get("CUE_TELEGRAM_HTTPS_PROXY")
        or os.environ.get("HTTPS_PROXY")
        or os.environ.get("https_proxy")
        or getproxies().get("https")
    )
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
        self.pages = Pages(store, normalized)
        self.loaded = False
        self.last = 0

    def _ensure(self, *, header=False):
        if self.loaded:
            return
        try:
            if self.data is None:
                encrypted = self.store.get_setting(self.key)
                if not encrypted:
                    self.data = {}
                    self.loaded = True
                    return
                self.data = json.loads(self.store.cipher.decrypt(encrypted.encode()))
            if header and "count" in self.data and not self.data.get("posts"):
                return
            # Older releases have no count or projection. Upgrade one slot
            # at a time without changing any original message or sync cursor.
            posts = {}
            repairs = []
            with self.store.db() as db:
                for block, value, projection in db.execute(
                    "SELECT block,value,projection FROM quark_feed WHERE slot=?", (self.key,)
                ):
                    replacement = self.pages.read(value, projection, posts)
                    if replacement:
                        repairs.append((replacement, self.key, block, value))
            if repairs:
                with self.store.write_db() as db:
                    db.executemany(
                        "UPDATE quark_feed SET projection=? WHERE slot=? AND block=? AND value=?", repairs
                    )
            self.posts = posts
            previous = self.data.pop("posts", None)
            if previous:
                self._merge(previous)
                self.data["limited"] = False
            if previous or self.data.get("count") != len(self.posts):
                self._save(previous or ())
            self.loaded = True
        except (InvalidToken, ValueError, TypeError, KeyError, zlib.error):
            self.data = None
            raise ValueError("本机频道索引不可用，请重新添加频道") from None

    def _save(self, changes=()):
        if changes:
            self.data["oldest"] = self.posts[min(self.posts)].day
            self.data["latest"] = self.posts[max(self.posts)].day
        self.data["count"] = len(self.posts)
        header = self.store.cipher.encrypt(json.dumps(self.data).encode()).decode()
        batches = []
        for block in {p["id"] // 64 for p in changes}:
            rows = [self.posts[n].full() for n in range(block * 64, block * 64 + 64) if n in self.posts]
            batches.append((self.key, block, *self.pages.write(rows, self.posts)))
        with self.store.write_db() as db:
            db.executemany(
                "INSERT OR REPLACE INTO quark_feed(slot,block,value,projection) VALUES (?,?,?,?)", batches
            )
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
            self.pages.unpack.cache_clear()
            self.loaded = True
            self.error, self.data, self.last = "", {}, 0
            with self.store.db() as db:
                db.execute("DELETE FROM settings WHERE key=?", (self.key,))
                db.execute("DELETE FROM quark_feed WHERE slot=?", (self.key,))

    def release(self):
        """Release the expandable search cache, preserving headers and explicit previews."""
        with self.lock:
            if self.running:
                return False
            if self.posts:
                self.posts.clear()
                self.pages.unpack.cache_clear()
                self.loaded = False
            return True

    def _status(self):
        fields = ("name", "anchor", "updated", "limited", "oldest", "latest", "paused")
        return {k: self.data[k] for k in fields if k in self.data} | {
            "pending": self.pending if self.running else "",
            "running": self.running,
            "error": self.error,
            "count": self.data.get("count", len(self.posts)),
            "more": bool(self.data.get("cursor") or self.data.get("gap")),
        }

    def start(self, address="", automatic=False):
        with self.lock:
            self._ensure(header=True)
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
            self._ensure()
            self.running = True
            self.pending = name
            self.last = time.time()
            self.error = ""
            self.cancel = token = threading.Event()
            threading.Thread(
                target=self._run, args=(token, name, anchor), daemon=True, name="public-channel"
            ).start()
            return self._status()

    def _merge(self, posts):
        for row in posts:
            existing = self.posts.get(row["id"])
            prior = existing.full() if existing else {}
            refs = {v["code"]: v["ref"] for v in prior.get("links", [])}
            for link in row["links"]:
                link["ref"] = refs.get(link["code"], link["ref"])
            self.posts[row["id"]] = self.pages.transient(row)

    def _page(self, token, name, anchor, cursor, posts, older, head):
        if older and cursor and older >= cursor:
            raise ValueError(NO_PUBLIC)
        if not self.data:
            self.data = {"name": name, "cursor": older}
            head = False
        if head and not cursor:
            self.data["cutoff"] = max(self.posts, default=0)
        self._merge(posts)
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
            self._ensure(header=True)
            return self._status()

    def rows(self, query="", online=False):
        with self.lock:
            self._ensure()
            name = self.data.get("name")
            rows = list(self.posts.values())
            if not query or not name:
                return rows, ""
            now = time.monotonic()
            self.remote = {q: entry for q, entry in self.remote.items() if now - entry[0] < 1800}
            if query in self.remote:
                return self._union(rows, self.remote[query][1]), ""
            if not online:
                return rows, ""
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
            self._ensure()  # A long network request may outlive an idle cache.
            # Keep public history fetched on demand searchable on the next visit.
            # Never persist the keyword or advance either sync cursor. A newer
            # hit must not raise the cutoff used to detect unseen recent posts.
            newest = max(self.posts, default=0)
            room = max(0, MAX_POSTS - len(self.posts))
            updates = [r for r in extra if r["id"] in self.posts]
            older = [r for r in extra if r["id"] < newest and r["id"] not in self.posts][:room]
            if updates or older:
                self._merge(updates + older)
                self.data["limited"] = len(self.posts) >= MAX_POSTS
                self._save(updates + older)
                rows = list(self.posts.values())
            if len(self.remote) >= 20:
                self.remote.pop(next(iter(self.remote)))
            self.remote[query] = (now, extra)
            return self._union(rows, extra), ""

    def resolve(self, ref):
        with self.lock:
            self._ensure()
            groups = [(entry.full() for entry in self.posts.values() if ref in entry.refs)]
            groups.extend(rows for when, rows in self.remote.values() if time.monotonic() - when < 1800)
            for group in groups:
                for row in group:
                    for link in row["links"]:
                        if link["ref"] == ref:
                            return "https://pan.quark.cn/s/" + link["code"], link["pwd"]
        return None

    def _union(self, rows, extra):
        return rows + [self.pages.transient(row) for row in extra if row["id"] not in self.posts]


class Search(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    query: str = Field(default="", max_length=100)
    page: int = Field(default=1, ge=1, le=MAX_POSTS * MAX_SOURCES // PAGE_SIZE)
    only: bool = False
    related: bool = False
    gap: Gap | None = None
    repair: Repair | None = None
    before: int = Field(default=0, ge=0, le=99999999999)
    anchor: bool = False
    source: str = Field(default="", pattern=f"^(?:{NAME})?$")
    online: bool = False


class PublicPost(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(pattern=f"^{NAME}$")
    post: int = Field(ge=1, le=99999999999)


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
        with store.write_db() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS quark_feed (slot TEXT, block INTEGER, value BLOB NOT NULL, projection BLOB, PRIMARY KEY(slot,block))"
            )
            if not any(row[1] == "projection" for row in db.execute("PRAGMA table_info(quark_feed)")):
                db.execute("ALTER TABLE quark_feed ADD COLUMN projection BLOB")
        self.store = store
        self.direct = {}
        self.verdicts = {}
        self.generation = 0
        self._timer = None
        self._deadline = 0
        self.slots = [Channel(store, KEY if not i else f"{KEY}_{i}") for i in range(MAX_SOURCES)]

    def _touch(self):
        # A single sleeping timer for all slots. Once the cache is empty there
        # is no polling and no timer. In-flight searches own their page snapshots.
        with self.lock:
            self._deadline = time.monotonic() + INDEX_IDLE_SECONDS
            if self._timer is None:
                self._arm(INDEX_IDLE_SECONDS)

    def _arm(self, delay):
        self._timer = threading.Timer(delay, self._expire)
        self._timer.daemon = True
        self._timer.start()

    def _expire(self):
        with self.lock:
            if self._timer is None:
                return
            self._timer = None
            remaining = self._deadline - time.monotonic()
            if remaining > 0:
                self._arm(remaining)
                return
            released = sum(len(slot.posts) for slot in self.slots)
            # Visit every slot, even if one is busy.
            finished = [slot.release() for slot in self.slots]
            if not all(finished):
                self._arm(INDEX_IDLE_SECONDS)
            released -= sum(len(slot.posts) for slot in self.slots)
        if released >= 4096:
            trim_pages()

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
        with self.lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            for channel in self.slots:
                channel.stop()
                channel.release()

    def clear(self, name=""):
        with self.lock:
            self.generation += 1
            self.direct.clear()
            self.verdicts.clear()
            if not name:
                with self.store.write_db() as db:
                    db.execute("DELETE FROM settings WHERE key=?", (SUGGESTIONS,))
            for slot in self.slots:
                if not name or slot.status().get("name") == name:
                    slot.clear()

    def start(self, address="", automatic=False, source=""):
        self._touch()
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
                if name and (not source or name.casefold() == source.casefold()):
                    slot.start(automatic=automatic)
            return {"started": True}

    def resolve(self, ref):
        self._touch()
        with self.lock:
            when, code, pwd = self.direct.get(ref, (0, None, None))
            if code and when > time.monotonic():
                return "https://pan.quark.cn/s/" + code, pwd
        for slot in self.slots:
            result = slot.resolve(ref)
            if result:
                return result
        raise ValueError("分享已更新或过期，请返回频道重新搜索")

    def note_preview(self, ref, available):
        # Only an explicit user preview contacts Quark. Never assume an
        # untested URL works, and never permanently hide a rejected code.
        with self.lock:
            self.verdicts[ref] = (time.monotonic() + 1800, available)
            if len(self.verdicts) > 512:
                self.verdicts.pop(next(iter(self.verdicts)))

    def _previews(self):
        with self.lock:
            now = time.monotonic()
            return {ref: ok for ref, (expiry, ok) in self.verdicts.items() if expiry > now}

    def public_post(self, name, number, imported=()):
        """Resolve an exact public permalink, never a neighbouring message."""
        self._touch()
        previews = self._previews()
        for slot in self.slots:
            with slot.lock:
                if slot.status().get("name", "").casefold() == name.casefold():
                    slot._ensure()
                    row = slot.posts.get(number)
                    if row:
                        return result_row(name, row.full(), imported, previews=previews)
        with self.lock:
            generation = self.generation
        rows, _ = fetch(name, before=number + 1)
        row = next((r for r in rows if r["id"] == number), None)
        if not row:
            raise ValueError("此条公开消息不可见或已删除，请核对原帖")
        with self.lock:
            if generation != self.generation:
                raise ValueError("请重新连接夸克网盘")
            now = time.monotonic()
            self.direct = {k: v for k, v in self.direct.items() if v[0] > now}
            for link in row["links"]:
                self.direct[link["ref"]] = (now + 1800, link["code"], link["pwd"])
            while len(self.direct) > 512:
                self.direct.pop(next(iter(self.direct)))
        return result_row(name, row, imported, previews=previews)

    def search(self, request, imported=(), aliases=(), targets=()):
        if request.gap:
            targets = (request.gap,)
        query = request.query
        if request.online and (
            not normalized(query)
            or re.search(
                r"(?:https?://|(?:t|telegram)\.me/|magnet:|pan\.quark\.cn|密码|提取码|cookie|token=)",
                query,
                re.I,
            )
        ):
            raise ValueError("在线检索仅支持公开的片名或关键词")
        terms = [normalized(word) for word in query.split() if normalized(word)]
        alternate = (
            tuple(dict.fromkeys(normalized(a) for a in aliases if len(normalized(a)) >= 2))[:8]
            if terms
            else ()
        )
        alternatives = [terms] + [[term] for term in alternate if term != "".join(terms)]
        other = filtered = transferable = related = 0
        self._touch()
        previews = self._previews()
        with self.lock:
            info = [(slot, slot.status()) for slot in self.slots]
        sources = [
            entry for _, entry in info if entry.get("name") or entry.get("running") or entry.get("error")
        ]
        selected = [
            (slot, item)
            for slot, item in info
            if item.get("name")
            and (not request.source or request.source.casefold() == item["name"].casefold())
        ]
        results = []
        errors = []

        def read(pair):
            return pair[0].rows(query, request.online)

        if request.online and len(selected) > 1:
            with ThreadPoolExecutor(max_workers=3) as pool:
                pages = list(pool.map(read, selected))
        else:
            pages = [read(pair) for pair in selected]
        for (_, src), (posts, error) in zip(selected, pages, strict=True):
            if error:
                errors.append(src["name"] + " · " + error)
            for entry in posts:
                if request.before and entry.number >= request.before:
                    continue
                if request.anchor and src.get("anchor") and entry.number >= src["anchor"]:
                    continue
                if not terms and not targets:
                    if entry.refs:
                        transferable += 1
                    elif request.only:
                        filtered += 1
                        continue
                    results.append((0, entry.day, entry.number, src["name"], entry, "", ()))
                    continue
                if len(alternatives) == 1 and len(terms) == 1:
                    words = terms if terms[0] in entry.terms else None
                else:
                    words = next((a for a in alternatives if all(w in entry.terms for w in a)), None)
                if words is None:
                    continue
                post = entry.full()
                title = entry.terms.partition(" ")[0]
                label_hits = []
                if words and len(post["links"]) > 1:
                    label_hits = [
                        i
                        for i, v in enumerate(post["links"])
                        if all(w in headline(v["label"]) for w in words)
                    ]
                if targets and label_hits:
                    # A digest may link several seasons separately, often with
                    # the wrong one first. Rank each matched link independently.
                    labels = [(repair_rank(post["links"][i]["label"], targets)[0], i) for i in label_hits]
                    label_hits = [i for n, i in sorted(labels, key=lambda v: -v[0]) if n >= 0]
                    if not label_hits:
                        other += 1
                        continue
                rank, hint = 0, ""
                title_words = headline(post["title"]) if words else title
                title_hit = all(w in title_words for w in words)
                if targets:
                    context = post["links"][label_hits[0]]["label"] if label_hits else post["title"]
                    if len(normalized(context)) < 5 and not label_hits:
                        context += " " + post["text"][:130]
                    # A synopsis can mention a completely different show, even with
                    # season numbers. Keep such matches out of the automatic shortlist.
                    side_story = re.search(
                        r"特别[集篇]|特別[集篇]|番外|剧场版|電影版|电影版|衍生电影", context
                    )
                    if words and ((not title_hit and not label_hits) or side_story):
                        if not request.related:
                            related += 1
                            continue
                        rank, hint = 0, "特别篇" if side_story else "仅正文提及"
                    else:
                        rank, hint = repair_rank(context, targets)
                        if rank < 0:
                            other += 1
                            continue
                shares = bool(post["links"])
                if request.only and not shares:
                    filtered += 1
                    continue
                if shares:
                    transferable += 1
                score = 0
                if words:
                    # Keep matches in unrelated synopses below actual title hits.
                    score = (6 if title_hit or label_hits else 0) + 4 * int(shares)
                    score += int(title.startswith(words[0]))
                    if targets:
                        score += 12 * rank
                    if previews and shares:
                        primary = [post["links"][n] for n in label_hits] if label_hits else post["links"]
                        statuses = [previews.get(v["ref"]) for v in primary]
                        if True in statuses:
                            score += 2
                        elif all(v is False for v in statuses):
                            score -= 6
                results.append((score, entry.day, entry.number, src["name"], entry, hint, label_hits))
        start = (request.page - 1) * PAGE_SIZE
        first = heapq.nlargest(start + PAGE_SIZE, results, key=lambda p: p[:3])
        items = [
            result_row(name, entry.full(), imported, query, hint, hits, previews)
            for _, _, _, name, entry, hint, hits in first[start:]
        ]
        return {
            "sources": sources,
            "candidates": self.suggestions(),
            "capacity": MAX_SOURCES,
            "quark_total": transferable,
            "hidden": filtered,
            "other_episodes": other,
            "related": related,
            "total": len(results),
            "items": items,
            "page": request.page,
            "errors": errors,
            "has_more": start + len(items) < len(results),
        }


def result_row(name, post, imported, query="", hint="", hits=(), previews=None):
    shares = []
    for idx, v in enumerate(post["links"]):
        shares.append(
            {
                "ref": v["ref"],
                "label": v["label"],
                "imported": v["ref"] in imported,
                "matched": idx in hits,
                "preview": (previews or {}).get(v["ref"]),
            }
        )
    if hits:
        matched = set(hits)
        shares = [shares[n] for n in hits] + [s for n, s in enumerate(shares) if n not in matched]
    excerpt = re.sub(r"^(?:名称|标题|片名)\s*[:：]\s*", "", post["text"])
    excerpt = re.sub(r"^描述\s*[:：]\s*", "", excerpt.removeprefix(post["title"]).strip())
    if query:
        at = excerpt.lower().find(query.split()[0].lower())
        if at > 80:
            excerpt = "…" + excerpt[at - 42 :]
    providers = list(post.get("providers", []))
    if not shares and not providers:
        providers = [n for n in ("阿里云盘", "百度网盘", "迅雷云盘", "天翼云盘") if n in post["text"]]
    return {
        "source": name,
        "post": post["id"],
        "day": post["day"],
        "title": shares[0]["label"] if hits and len(shares) > 1 else post["title"],
        "excerpt": excerpt[:160],
        "shares": shares,
        "providers": providers,
        "hint": hint,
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
        aliases = ()
        targets = ()
        if body.gap and body.repair:
            raise ValueError("请只选择一种补集方式")
        if body.gap or body.repair:
            if body.repair:
                show, targets = requested_gaps(library.cinema, body.repair)
            else:
                show = requested_item(library.cinema, body.gap)
            if normalized(body.query) == normalized(show["title"]):
                aliases = [show["original"], show["localTitle"], *show["aliases"]]
        result = channels.search(body, session.get("channel_imports", []), aliases, targets)
        if epoch != library.epoch:
            raise ValueError("请重新连接夸克网盘")
        return result

    @router.post("/channel/post")
    def public_post(body: PublicPost):
        with library.lock:
            session = library.read()
            epoch = library.epoch
        if not session:
            raise ValueError("请先连接夸克网盘")
        result = channels.public_post(body.name, body.post, session.get("channel_imports", []))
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
