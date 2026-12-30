"""Private local Quark library. Kept separate from magnet downloaders and search gateways."""

import contextlib
import json
import re
import secrets
import threading
import time
from typing import Annotated

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from . import quark, quark_stream
from .core import parse_host_header
from .quark_channel import Channels, mount_channel
from .quark_cinema import Cinema
from .quark_targets import mount_targets
from .quark_wall_routes import mount_wall

Fid = Annotated[str, Field(pattern=quark.FID)]
SESSION_KEY = "quark_session_v1"
ROOT = {"folder": "0", "name": "全部文件"}
MIME = {
    "mp4": "video/mp4",
    "m4v": "video/mp4",
    "mov": "video/quicktime",
    "webm": "video/webm",
    "mp3": "audio/mpeg",
    "ogg": "audio/ogg",
    "m4a": "audio/mp4",
    "flac": "audio/flac",
    "wav": "audio/wav",
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
    "avif": "image/avif",
    **{ext: "text/plain" for ext in ("txt", "srt", "vtt", "ass", "ssa", "nfo", "md", "lrc")},
}


def is_local(request):
    if not request or not request.client:
        return False
    host, _ = parse_host_header(request.headers.get("host", ""))
    return (
        request.client.host in {"127.0.0.1", "::1"}
        and host in {"localhost", "127.0.0.1", "::1"}
        and not any(
            h in request.headers
            for h in (
                "forwarded",
                "x-real-ip",
                "x-forwarded-for",
                "x-forwarded-host",
                "cf-connecting-ip",
            )
        )
    )


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Identifier(Body):
    id: Fid


class Files(Body):
    reuse: bool = False
    folder: Fid = "0"
    query: str = Field(default="", max_length=100)
    page: int = Field(default=1, ge=1, le=10000)


class Folder(Body):
    folder: Fid
    name: str = Field(min_length=1, max_length=255)


class Preview(Body):
    link: str = Field(default="", max_length=2048)
    channel_ref: str = Field(default="", pattern=r"^(?:[0-9a-f]{32})?$")
    passcode: str = Field(default="", max_length=16)
    page: int = Field(default=1, ge=1, le=10000)


class Save(Identifier):
    folder: Fid
    fids: list[Fid] = Field(min_length=1, max_length=quark.PAGE_SIZE)


class Open(Body):
    fid: Fid


class QuarkLibrary:
    """Serialize session rotation, QR handoff and single-use transfer confirmations."""

    def __init__(self, store):
        self.store = store
        self.lock = threading.RLock()
        self.pending = None
        self.keys = {}
        self.epoch = 0
        self._pool = None
        self.pages = {}
        self.page_version = 0
        self.cinema = Cinema(self)
        self.channel = Channels(store)

    def pool(self):
        # Call under self.lock. HTTPTransport pools sockets only. Each individual
        # request still carries its own validated, per-session cookie snapshot.
        if self._pool is None:
            self._pool = quark.transport()
        return self._pool

    def invalidate_pages(self):
        self.page_version += 1
        self.pages.clear()

    def close(self):
        self.channel.stop()
        self.cinema.stop()
        with self.lock:
            self.epoch += 1
            self.invalidate_pages()
            self.keys.clear()
            if self._pool is not None:
                self._pool.close()
                self._pool = None

    def reset(self):
        self.invalidate_pages()
        self.pending = None
        self.keys.clear()
        self.epoch += 1
        self.cinema.clear()
        self.channel.clear()
        with self.store.db() as db:
            db.execute("DELETE FROM settings WHERE key=?", (SESSION_KEY,))

    def read(self):
        encrypted = self.store.get_setting(SESSION_KEY)
        if encrypted:
            try:
                return json.loads(self.store.cipher.decrypt(encrypted.encode()))
            except (InvalidToken, ValueError):
                raise ValueError("夸克登录信息不可用，请断开后重新扫码") from None
        return {}

    def write(self, session):
        # A separate encrypted record keeps this out of public connections, diagnostics,
        # watchlist processing, and the generic download task dispatcher.
        self.store.set_setting(SESSION_KEY, self.store.cipher.encrypt(json.dumps(session).encode()).decode())

    @contextlib.contextmanager
    def connected(self):
        with self.lock:
            session = self.read()
            if not session:
                raise HTTPException(401, "请先扫码连接夸克网盘")
            client = quark.Quark(session["cookies"])
            before = dict(session)
            try:
                yield client, session
            except quark.SessionExpired:
                self.reset()
                raise HTTPException(401, "夸克登录已过期，请重新扫码") from None
            session["cookies"] = client.cookies
            if session != before:
                self.write(session)

    @contextlib.contextmanager
    def reader(self):
        """Let directory scans, file browsing and player opens run independently.

        Only snapshot and commit hold the session lock. Delayed answers cannot
        restore a disconnected session or undo a concurrent cookie rotation.
        """
        with self.lock:
            session = self.read()
            if not session:
                raise HTTPException(401, "请先扫码连接夸克网盘")
            before, epoch = session["cookies"], self.epoch
            client = quark.Quark(before, pool=self.pool())
        try:
            yield client, epoch
        except quark.SessionExpired:
            with self.lock:
                if self.epoch == epoch:
                    if self.read().get("cookies") != before:
                        raise ValueError("夸克登录状态已更新，请重试") from None
                    self.reset()
            raise HTTPException(401, "夸克登录已过期，请重新扫码") from None
        with self.lock:
            if self.epoch != epoch:
                raise HTTPException(401, "请重新连接网盘")
            if client.cookies != before:
                current = self.read()
                if not current:
                    raise HTTPException(401, "请重新连接网盘")
                for key, value in client.cookies.items():
                    if before.get(key) != value and current["cookies"].get(key) == before.get(key):
                        current["cookies"][key] = value
                self.write(current)

    def files(self, body):
        key = (body.folder, body.query, body.page)
        with self.lock:
            now = time.monotonic()
            self.pages = {k: v for k, v in self.pages.items() if v[0] > now}
            if body.reuse and key in self.pages and self.read():
                return self.pages[key][1]
            version = self.page_version
        with self.reader() as (client, epoch):
            result = client.files(*key)
        with self.lock:
            if epoch != self.epoch:
                raise HTTPException(401, "请重新连接网盘")
            if version == self.page_version:
                self.pages[key] = (time.monotonic() + 30, result)
                if len(self.pages) > 24:
                    del self.pages[next(iter(self.pages))]
            return result

    def issue(self, kind, data, seconds):
        now = time.monotonic()
        self.keys = {k: entry for k, entry in self.keys.items() if entry[0] > now}
        if len(self.keys) >= 48:
            del self.keys[next(iter(self.keys))]
        key = secrets.token_urlsafe(24)
        self.keys[key] = (now + seconds, kind, data)
        return key

    def resolve(self, key, kind):
        expires, purpose, data = self.keys.get(key, (0, "", None))
        if purpose != kind or expires <= time.monotonic():
            self.keys.pop(key, None)
            raise ValueError("预览已失效，请重新打开")
        return data


def attach_quark(app, store, guard_demo):
    library = QuarkLibrary(store)

    def guard(request: Request):
        guard_demo()
        if not is_local(request) or request.headers.get("sec-fetch-site", "same-origin") not in (
            "same-origin",
            "none",
        ):
            raise HTTPException(403, "请从本机地址打开 Cue 使用夸克网盘")
        if request.method != "GET" or not request.url.path.startswith(
            ("/api/quark/media/", "/api/quark/poster/")
        ):
            if request.headers.get("x-cue-request") != "1":
                raise HTTPException(403, "请从 Cue 中操作")

    router = APIRouter(prefix="/api/quark", dependencies=[Depends(guard)])

    @router.get("/status")
    def status():
        with library.lock:
            current = library.read()
            return {
                "connected": bool(current),
                "account": current.get("account", ""),
                "home": current.get("home", ROOT),
                "pending": bool(current.get("task")),
            }

    @router.post("/qr/start")
    def start():
        with library.lock:
            if library.read():
                raise ValueError("已有夸克账号，请先断开连接")
            client = quark.Quark()
            token, image = client.qr_start()
            key = secrets.token_urlsafe(24)
            library.pending = (key, time.monotonic() + 180, token, client)
            return {"id": key, "image": image, "expires_in": 180}

    @router.post("/qr/poll")
    def poll(body: Identifier):
        with library.lock:
            if not library.pending or library.pending[0] != body.id:
                raise ValueError("二维码已失效，请重新获取")
            _, expires, token, client = library.pending
            if time.monotonic() >= expires:
                library.pending = None
                raise ValueError("二维码已过期，请重新获取")
            try:
                session = client.qr_poll(token)
            except quark.SessionExpired:
                library.pending = None
                raise ValueError("未能验证夸克网盘登录，请重新扫码") from None
            if not session:
                return {"status": "waiting"}
            library.pending = None
            library.write(session)
            return {"status": "connected"}

    @router.delete("")
    def disconnect():
        with library.lock:
            library.reset()
        return {"connected": False}

    @router.post("/files")
    def files(body: Files):
        return library.files(body)

    @router.post("/home")
    def home(body: Folder):
        with library.connected() as (_, session):
            session["home"] = body.model_dump() if body.folder != "0" else ROOT
            return session["home"]

    @router.post("/folder")
    def folder(body: Folder):
        with library.connected() as (client, _):
            library.invalidate_pages()
            client.create_folder(body.folder, body.name)
            return {"created": True}

    @router.post("/share/preview")
    def preview(body: Preview):
        with library.connected() as (client, _):
            if bool(body.channel_ref) == bool(body.link):
                raise ValueError("请选择一条频道分享，或输入一个夸克分享链接")
            link, code = library.channel.resolve(body.channel_ref) if body.channel_ref else (body.link, "")
            listing, private = client.preview(link, body.passcode or code, body.page)
            if body.channel_ref:
                private["channel_ref"] = body.channel_ref
            return {**listing, "id": library.issue("share", private, 300)}

    def remember_import(session, ref):
        if ref:
            old = session.get("channel_imports", [])
            session["channel_imports"] = [ref, *(item for item in old if item != ref)][:500]

    @router.post("/share/save")
    def save(body: Save):
        with library.connected() as (client, session):
            if session.get("task"):
                raise ValueError("有转存任务未确认，请先查看进度")
            private = library.resolve(body.id, "share")
            if not all(private["tokens"].get(f) for f in body.fids):
                raise ValueError("请选择当前分享内的文件")
            # Consume before the remote write. A lost reply must not silently replay the transfer.
            del library.keys[body.id]
            library.invalidate_pages()
            task = client.save(private, body.fids, body.folder)
            ref = private.get("channel_ref")
            if task:
                session["task"] = {"id": task, "retry": 0}
                if ref:
                    session["task"]["channel_ref"] = ref
            else:
                remember_import(session, ref)
            return {"status": "pending" if task else "completed"}

    @router.post("/share/status")
    def check():
        with library.connected() as (client, session):
            task = session.get("task")
            if not task:
                return {"status": "idle"}
            state = client.task(task["id"], task["retry"])
            if state == "pending":
                session["task"] = {**task, "retry": task["retry"] + 1}
            else:
                library.invalidate_pages()
                if state == "completed":
                    remember_import(session, task.get("channel_ref"))
                del session["task"]
            return {"status": state}

    @router.post("/play")
    def play(body: Open):
        with library.reader() as (client, epoch):
            variants = client.play(body.fid)
        with library.lock:
            if library.epoch != epoch:
                raise HTTPException(401, "请重新连接网盘")
            return quark_stream.local_renditions(library, variants)

    @router.post("/open")
    def open_file(body: Open):
        with library.connected() as (client, _):
            url, name = client.open_file(body.fid)
            mime = MIME.get(name.rpartition(".")[2].lower(), "application/octet-stream")
            key = library.issue("media", quark_stream.Source(url, name, mime, False), 4 * 3600)
            return {"url": "/api/quark/media/" + key, "mime": mime}

    @router.get("/media/{key}")
    def media(request: Request, key: Fid, download: bool = False, part: int | None = None):
        byte_range = request.headers.get("range", "")
        if byte_range and not re.fullmatch(r"bytes=(?:[0-9]{1,20}-[0-9]{0,20}|-[0-9]{1,20})", byte_range):
            raise HTTPException(416, "不支持的读取范围")
        with library.connected() as (client, _):
            source = library.resolve(key, "media")
            epoch, pool = library.epoch, library.pool()
        return quark_stream.serve(
            source,
            key,
            part,
            byte_range,
            download,
            client.cookies,
            pool,
            lambda: epoch == library.epoch,
        )

    mount_targets(router, store, app.state.engine)
    mount_channel(router, library)
    mount_wall(router, library.cinema)
    app.include_router(router)
    return library
