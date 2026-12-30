"""Explicit one-off destinations for Cue's existing resource IDs.

No automatic watchlist job can launch a desktop app or target qBittorrent.
The NAS credentials never go into the general source / downloader registry.
"""

import ipaddress
import json
import plistlib
import re
import subprocess
import sys
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import httpx
from cryptography.fernet import InvalidToken
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from .core import magnet_hash

NAS_KEY = "cue_nas_qbit_v1"
CLIENT = "com.quark.desktop"
QB_ERROR = "无法连接 qBittorrent，请检查 Web UI 地址、证书和登录信息"
UNCERTAIN = "未能确认提交结果，请先在 qBittorrent 查看任务，避免重复添加"


class Nas(BaseModel):
    model_config = ConfigDict(extra="forbid")
    endpoint: str = Field(min_length=1, max_length=240)
    username: str = Field(min_length=1, max_length=128)
    password: SecretStr = Field(min_length=1, max_length=512)
    path: str = Field(default="", max_length=512)


class Send(BaseModel):
    model_config = ConfigDict(extra="forbid")
    resource_id: str = Field(pattern=r"^[0-9a-f]{24}$")
    target: Literal["quark", "nas"]
    confirm: Literal[True]


def desktop_available():
    if sys.platform != "darwin":
        return False
    for folder in (Path("/Applications"), Path.home() / "Applications"):
        try:
            with (folder / "Quark.app/Contents/Info.plist").open("rb") as fd:
                info = plistlib.load(fd)
            if info.get("CFBundleIdentifier") == CLIENT and any(
                "magnet" in handler.get("CFBundleURLSchemes", [])
                for handler in info.get("CFBundleURLTypes", [])
            ):
                return True
        except (OSError, plistlib.InvalidFileException, ValueError, AttributeError):
            continue
    return False


def handoff(uri):
    if not desktop_available():
        raise ValueError("请复制磁力，在夸克的「传输 → BT/磁力链下载」中粘贴")
    try:
        subprocess.run(
            ["/usr/bin/open", "-b", CLIENT, uri],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=6,
        )
    except (OSError, subprocess.SubprocessError):
        raise ValueError("未能确认夸克是否打开，请先检查客户端中的下载任务") from None


def nas_settings(body):
    # Only explicit home-network addresses. Never use URL credentials, follow a
    # redirect or allow a third-party source to override the configured host.
    try:
        url = body.endpoint.strip().rstrip("/")
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        if (
            parsed.scheme not in {"http", "https"}
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or parsed.path
            or "\\" in url
            or re.search(r"[\s\x00-\x1f]", url)
            or parsed.port == 0
        ):
            raise ValueError
        if host != "localhost":
            ip = ipaddress.ip_address(host)
            if not (
                ip.is_loopback
                or any(
                    ip in ipaddress.ip_network(net)
                    for net in (
                        "192.168.0.0/16",
                        "172.16.0.0/12",
                        "10.0.0.0/8",
                        "100.64.0.0/10",
                        "fc00::/7",
                    )
                )
            ):
                raise ValueError
    except ValueError:
        raise ValueError("请填写本机或局域网的 Web UI 地址，例如 http://192.168.1.10:8080") from None
    path = body.path.strip()
    if path and (
        not re.match(r"^(?:/|[a-zA-Z]:[/\\])", path)
        or ".." in re.split(r"[/\\]", path)
        or re.search(r"[\x00-\x1f]", path)
    ):
        raise ValueError("请填写下载器中的绝对路径，或留空使用默认目录")
    if not body.username.strip():
        raise ValueError("请填写 qBittorrent 用户名")
    return {
        "endpoint": url,
        "username": body.username.strip(),
        "password": body.password.get_secret_value(),
        "path": path,
    }


def connect(config):
    return httpx.Client(
        base_url=config["endpoint"] + "/api/v2/",
        headers={"Referer": config["endpoint"] + "/", "Origin": config["endpoint"]},
        timeout=httpx.Timeout(10, connect=4),
        follow_redirects=False,
        trust_env=False,
    )


def login(client, config):
    r = client.post("auth/login", data={"username": config["username"], "password": config["password"]})
    if not ((r.status_code == 200 and r.text.strip() == "Ok.") or r.status_code == 204) or not client.cookies:
        raise ValueError(QB_ERROR)
    r = client.get("app/webapiVersion")
    if r.status_code != 200 or not re.fullmatch(r"2(?:\.\d+){1,3}", r.text.strip()):
        raise ValueError(QB_ERROR)


def exists(client, info_hash):
    r = client.get("torrents/info", params={"hashes": info_hash})
    if r.status_code != 200:
        raise ValueError(QB_ERROR)
    try:
        rows = r.json()
    except ValueError:
        raise ValueError(QB_ERROR) from None
    if not isinstance(rows, list):
        raise ValueError(QB_ERROR)
    return any(isinstance(row, dict) and str(row.get("hash", "")).lower() == info_hash for row in rows)


class Targets:
    def __init__(self, store):
        self.store = store
        self.lock = threading.Lock()
        self.recent = OrderedDict()

    def read(self):
        value = self.store.get_setting(NAS_KEY)
        if not value:
            return {}
        try:
            return json.loads(self.store.cipher.decrypt(value.encode()))
        except (InvalidToken, ValueError):
            raise ValueError("NAS 配置不可用，请重新连接") from None

    def configure(self, body):
        with self.lock:
            if body is None:
                with self.store.db() as db:
                    db.execute("DELETE FROM settings WHERE key=?", (NAS_KEY,))
            else:
                config = nas_settings(body)
                try:
                    with connect(config) as client:
                        login(client, config)
                except (httpx.HTTPError, OSError, UnicodeError, httpx.InvalidURL):
                    raise ValueError(QB_ERROR) from None
                encrypted = self.store.cipher.encrypt(json.dumps(config).encode()).decode()
                self.store.set_setting(NAS_KEY, encrypted)
            self.recent.clear()
            return {"ready": body is not None}

    def send(self, target, magnet):
        # A resource can contain untrusted tracker URLs or newlines. Forward
        # a single canonical v1 identity, never a second URL, path or command.
        info_hash = magnet_hash(magnet)
        uri = "magnet:?xt=urn:btih:" + info_hash
        with self.lock:
            key = target, info_hash
            now = time.monotonic()
            if key in self.recent and now - self.recent[key] < 30:
                return {"status": "recent"}
            if target == "quark":
                handoff(uri)
                result = {"status": "opened"}
            else:
                config = self.read()
                if not config:
                    raise ValueError("请先在设置中连接 NAS 下载器")
                try:
                    with connect(config) as client:
                        login(client, config)
                        if exists(client, info_hash):
                            return {"status": "exists"}
                        fields = {"urls": (None, uri)}
                        if config["path"]:
                            fields.update(savepath=(None, config["path"]), autoTMM=(None, "false"))
                        # No automatic replay. The server may accept an add even
                        # if the reply is lost or the client closes mid-request.
                        self.remember(key)
                        r = client.post("torrents/add", files=fields)
                        if r.status_code not in (200, 204) or r.text.strip() == "Fails.":
                            if 400 <= r.status_code < 500 or r.text.strip() == "Fails.":
                                self.recent.pop(key, None)
                                raise ValueError("qBittorrent 未接受任务，请检查资源和下载权限")
                            raise ValueError(UNCERTAIN)
                        try:
                            confirmed = exists(client, info_hash)
                        except ValueError:
                            raise ValueError(UNCERTAIN) from None
                        result = {"status": "added" if confirmed else "pending"}
                except (httpx.HTTPError, OSError, UnicodeError, httpx.InvalidURL):
                    raise ValueError(UNCERTAIN if key in self.recent else QB_ERROR) from None
            self.remember(key)
            return result

    def remember(self, key):
        self.recent[key] = time.monotonic()
        self.recent.move_to_end(key)
        if len(self.recent) > 128:
            self.recent.popitem(last=False)


def mount_targets(router, store, engine):
    targets = Targets(store)

    @router.get("/targets")
    def destinations():
        config = targets.read()
        return {"desktop": desktop_available(), "nas": bool(config), "path": config.get("path", "")}

    @router.post("/targets/nas")
    def configure(body: Nas):
        return targets.configure(body)

    @router.delete("/targets/nas")
    def remove():
        return targets.configure(None)

    @router.post("/targets/send")
    def send(body: Send):
        if not store.resource(body.resource_id):
            raise HTTPException(404, "资源已过期，请重新搜索")
        try:
            magnet = engine.resolve(body.resource_id)
        except Exception:
            raise ValueError("未能解析此片源，请重新搜索") from None
        return targets.send(body.target, magnet)
