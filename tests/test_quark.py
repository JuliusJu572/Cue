"""The entire Quark flow runs against synthetic provider responses, with no account or network."""

import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from cinebridge import quark
from cinebridge.app import create_app

LOCAL = "http://127.0.0.1:8766"
HEADERS = {"X-Cue-Request": "1"}
COOKIE = "private-cookie-for-unit-tests"
SHARE = "https://pan.quark.cn/s/abcdef012345?pwd=Ab12"
VIDEO = {"file_name": "Travel 2024.mp4", "fid": "vid1", "size": 230000, "file_type": 1, "category": 1}
FOLDER = {"file_name": "旅行", "fid": "dir1", "dir": True, "file_type": 0}


class Provider:
    def __init__(self):
        self.calls = []
        self.authorized = False
        self.download = "https://dl.quark.cn/video?signature=secret-url"
        self.expired = False
        self.pending = True

    def __call__(self, req):
        self.calls.append(req)
        path = req.url.path
        params = req.url.params
        body = json.loads(req.content) if req.content else {}

        def ok(data, total=None):
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "status": 200,
                    "data": data,
                    "metadata": {} if total is None else {"_total": total},
                },
            )

        if path.endswith("/getTokenForQrcodeLogin"):
            return httpx.Response(200, json={"status": 2000000, "data": {"members": {"token": "qr-secret"}}})
        if path.endswith("/getServiceTicketByQrcodeToken"):
            assert params["token"] == "qr-secret"
            if not self.authorized:
                return httpx.Response(200, json={"status": 50004001})
            return httpx.Response(
                200, json={"status": 2000000, "data": {"members": {"service_ticket": "ticket-secret"}}}
            )
        if path == "/account/info":
            assert params["st"] == "ticket-secret"
            return httpx.Response(
                200,
                headers={"set-cookie": f"__pus={COOKIE}; Domain=.quark.cn; Path=/"},
                json={"code": 0, "data": {"nickname": "测试用户"}},
            )
        if path == "/video":
            assert req.headers["range"] == "bytes=3-6"
            return httpx.Response(
                206,
                content=b"film",
                headers={
                    "Content-Range": "bytes 3-6/230000",
                    "Set-Cookie": "dont=leak",
                    "X-Original": COOKIE,
                },
            )
        assert req.url.host == "drive-pc.quark.cn"
        assert COOKIE in req.headers["cookie"]
        if self.expired:
            return httpx.Response(401, json={"status": 401, "code": 31001, "message": COOKIE})
        if path.endswith("/file/sort"):
            if params["pdir_fid"] == "dir1":
                return ok({"list": [VIDEO], "path_list": [FOLDER]}, 1)
            if params["_page"] == "2":
                return ok({"list": [VIDEO]}, 51)
            return ok({"list": [FOLDER, dict(VIDEO, download_url="secret-url")]}, 51)
        if path.endswith("/file/search"):
            assert params["q"] == "旅行"
            return ok({"list": [VIDEO]}, 1)
        if path.endswith("/file/download"):
            assert body["fids"] == ["vid1"]
            return ok([dict(VIDEO, download_url=self.download)])
        if path.endswith("/share/sharepage/token"):
            assert body == {"pwd_id": "abcdef012345", "passcode": "Ab12"}
            return ok({"stoken": "share-secret"})
        if path.endswith("/share/sharepage/detail"):
            assert params["stoken"] == "share-secret"
            return ok(
                {
                    "list": [
                        dict(VIDEO, share_fid_token="fid-secret"),
                        dict(FOLDER, share_fid_token="dir-secret"),
                    ]
                },
                2,
            )
        if path.endswith("/share/sharepage/save"):
            assert body["fid_list"] == ["vid1"] and body["fid_token_list"] == ["fid-secret"]
            assert body["to_pdir_fid"] == "dir1" and body["stoken"] == "share-secret"
            return ok({"task_id": "task-secret"})
        if path.endswith("/task"):
            assert params["task_id"] == "task-secret"
            return ok({"status": 0 if self.pending else 2})
        raise AssertionError(f"unexpected provider request: {path}")


@pytest.fixture
def pair(tmp_path, monkeypatch):
    provider = Provider()
    monkeypatch.setattr(quark, "transport", lambda: httpx.MockTransport(provider))
    app = create_app(tmp_path, worker=False)
    with TestClient(app, base_url=LOCAL, client=("127.0.0.1", 5555), headers=HEADERS) as client:
        yield client, provider


def login(client, provider):
    start = client.post("/api/quark/qr/start").json()
    assert "qr-secret" not in str(start) and start["image"].startswith("data:image/png;base64,")
    data = {"id": start["id"]}
    assert client.post("/api/quark/qr/poll", json=data).json()["status"] == "waiting"
    provider.authorized = True
    done = client.post("/api/quark/qr/poll", json=data)
    assert done.json()["status"] == "connected" and COOKIE not in done.text
    assert client.post("/api/quark/qr/poll", json=data).status_code != 200


def test_browse_search_session_and_redaction(pair, tmp_path):
    c, provider = pair
    assert c.get("/api/quark/status").json()["connected"] is False
    login(c, provider)
    result = c.post("/api/quark/files", json={})
    assert "secret-url" not in result.text
    page = result.json()
    assert page["has_more"] and page["total"] == 51
    assert [f["kind"] for f in page["items"]] == ["folder", "video"]
    assert c.post("/api/quark/files", json={"page": 2}).json()["has_more"] is False
    assert c.post("/api/quark/files", json={"query": "旅行"}).json()["items"][0]["name"] == VIDEO["file_name"]
    assert c.post("/api/quark/files", json={"folder": "../x"}).status_code == 422
    assert c.post("/api/quark/home", json={"folder": "dir1", "name": "旅行"}).is_success
    for url in ("/api/cue/state", "/api/connections", "/api/diagnostics", "/api/quark/status"):
        body = c.get(url).text
        assert COOKIE not in body and "ticket-secret" not in body
    assert c.get("/api/diagnostics").json()["connections"] == []
    assert c.get("/api/cue/state").json()["mode"] == "magnet"
    assert all(COOKIE.encode() not in p.read_bytes() for p in Path(tmp_path).glob("cinebridge.db*"))
    with TestClient(
        create_app(tmp_path, worker=False), base_url=LOCAL, client=("127.0.0.1", 1), headers=HEADERS
    ) as reopened:
        assert reopened.get("/api/quark/status").json()["home"]["folder"] == "dir1"
        assert reopened.post("/api/quark/files", json={}).is_success
    provider.expired = True
    res = c.post("/api/quark/files", json={})
    assert res.status_code == 401 and COOKIE not in res.text
    assert c.get("/api/quark/status").json()["connected"] is False


def test_explicit_share_save_only_once(pair):
    c, provider = pair
    login(c, provider)
    for link in ["https://pan.quark.cn.invalid/s/abc", "http://localhost/", "https://example.org/s/abcd"]:
        assert c.post("/api/quark/share/preview", json={"link": link}).status_code == 400
    preview = c.post("/api/quark/share/preview", json={"link": SHARE})
    assert preview.is_success and "share-secret" not in preview.text and "fid-secret" not in preview.text
    assert not any(r.url.path.endswith("/save") for r in provider.calls)
    body = {"id": preview.json()["id"], "fids": ["vid1"], "folder": "dir1"}
    assert c.post("/api/quark/share/save", json=dict(body, fids=["unknown"])).status_code == 400
    save = c.post("/api/quark/share/save", json=body)
    assert save.json()["status"] == "pending" and "task-secret" not in save.text
    assert not c.post("/api/quark/share/save", json=body).is_success
    assert sum(r.url.path.endswith("/save") for r in provider.calls) == 1
    assert c.post("/api/quark/share/status").json()["status"] == "pending"
    provider.pending = False
    assert c.post("/api/quark/share/status").json()["status"] == "completed"


def test_stream_and_disconnect(pair):
    c, provider = pair
    login(c, provider)

    def get_file():
        return c.post("/api/quark/open", json={"fid": "vid1"})

    provider.download = "https://quark.cn.invalid/stolen"
    assert get_file().status_code == 400
    provider.download = "https://dl.quark.cn/video?signature=secret-url"
    opened = get_file()
    assert "secret-url" not in opened.text
    url = opened.json()["url"]
    assert url.startswith("/api/quark/media/")
    assert c.get(url, headers={"Range": "bytes=0-2,5-6"}).status_code == 416
    response = c.get(url, headers={"Range": "bytes=3-6"})
    assert response.status_code == 206 and response.content == b"film"
    assert response.headers["content-range"] == "bytes 3-6/230000"
    assert "set-cookie" not in response.headers and "x-original" not in response.headers
    assert c.delete("/api/quark").is_success
    assert not c.get(url).is_success
    assert not c.post("/api/quark/files", json={}).is_success
    assert c.get("/api/quark/status").json()["connected"] is False


def test_no_demo_remote_or_cross_site_access(tmp_path, pair):
    c, _ = pair
    for h in [
        {"Origin": "https://example.com"},
        {"X-Forwarded-For": "192.168.1.9"},
        {"Host": "some.local"},
        {"X-Cue-Request": ""},
        {"Sec-Fetch-Site": "cross-site"},
    ]:
        assert c.post("/api/quark/qr/start", headers=h).status_code == 403
    with TestClient(
        create_app(tmp_path, worker=False, demo_mode=True),
        base_url=LOCAL,
        client=("127.0.0.1", 1),
        headers=HEADERS,
    ) as demo:
        assert demo.post("/api/quark/qr/start").status_code == 403
    with TestClient(
        create_app(tmp_path, worker=False), base_url=LOCAL, headers=HEADERS, client=("192.168.1.2", 1)
    ) as lan:
        assert lan.get("/api/quark/status").status_code == 403


def test_pending_session_replaced_and_cancelled(pair):
    c, p = pair
    first = c.post("/api/quark/qr/start").json()
    next_qr = c.post("/api/quark/qr/start").json()
    assert first["id"] != next_qr["id"]
    assert c.post("/api/quark/qr/poll", json={"id": first["id"]}).status_code == 400
    c.delete("/api/quark")
    p.authorized = True
    assert c.post("/api/quark/qr/poll", json={"id": next_qr["id"]}).status_code == 400
    assert not c.get("/api/quark/status").json()["connected"]


def test_refresh_cookie_and_reject_unexpected_payloads(pair, monkeypatch):
    c, p = pair
    login(c, p)
    hits = []

    def provider(req):
        hits.append(req)
        if len(hits) == 1:
            return httpx.Response(
                200,
                headers={"set-cookie": "__puus=rotated; Domain=.quark.cn; Path=/"},
                json={"code": 0, "status": 200, "data": {"list": []}},
            )
        assert "__puus=rotated" in req.headers["cookie"]
        if len(hits) == 2:
            return httpx.Response(200, text=f"<html>{COOKIE}</html>")
        if len(hits) == 3:
            return httpx.Response(200, json={"code": 0, "status": 200})
        if len(hits) == 4:
            return httpx.Response(429, json={"msg": COOKIE})
        raise httpx.ReadTimeout("private " + COOKIE)

    monkeypatch.setattr(quark, "transport", lambda: httpx.MockTransport(provider))
    assert c.post("/api/quark/files", json={}).json()["items"] == []
    for _ in range(4):
        res = c.post("/api/quark/files", json={})
        assert res.status_code == 400 and COOKIE not in res.text and "rotated" not in res.text
    assert c.get("/api/quark/status").json()["connected"]


def test_lost_transfer_response_is_not_replayed(pair, monkeypatch):
    c, p = pair
    login(c, p)
    data = c.post(
        "/api/quark/share/preview", json={"link": "链接：" + SHARE.split("?")[0] + " 提取码：Ab12"}
    ).json()
    body = {"id": data["id"], "folder": "dir1", "fids": ["vid1"]}
    calls = []

    def lost(req):
        calls.append(req)
        raise httpx.ReadTimeout("private " + COOKIE)

    monkeypatch.setattr(quark, "transport", lambda: httpx.MockTransport(lost))
    assert c.post("/api/quark/share/save", json=body).json()["detail"] == quark.UNCERTAIN
    assert c.post("/api/quark/share/save", json=body).status_code == 400
    assert len(calls) == 1


def test_file_metadata_and_creation(pair, monkeypatch):
    c, p = pair
    login(c, p)
    assert quark.file_info({"fid": "A", "file_name": "s.zh.srt"})["kind"] == "subtitle"
    assert quark.file_info({"fid": "B", "file_name": "&lt;a&gt;.mkv"})["name"] == "<a>.mkv"
    calls = []

    def create(req):
        calls.append(req)
        assert req.url.path.endswith("/file") and req.method == "POST"
        assert json.loads(req.content)["pdir_fid"] == "dir1"
        assert json.loads(req.content)["file_name"] == "新目录"
        return httpx.Response(200, json={"code": 0, "status": 200, "data": {"fid": "abc"}})

    monkeypatch.setattr(quark, "transport", lambda: httpx.MockTransport(create))
    for invalid in ["..", "/root", "x\\y", "a:b", ""]:
        assert not c.post("/api/quark/folder", json={"folder": "dir1", "name": invalid}).is_success
    assert not calls
    assert c.post("/api/quark/folder", json={"folder": "dir1", "name": "新目录"}).json()["created"]
    assert len(calls) == 1


def test_safe_media_type_and_stream_errors(pair, monkeypatch):
    c, p = pair
    login(c, p)

    def provider(req):
        if req.url.path.endswith("/file/download"):
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": [
                        {
                            "file_name": "notes.html",
                            "fid": "doc",
                            "download_url": "https://dl.quark.cn/item?test=1",
                        }
                    ],
                },
            )
        assert req.url.params["test"] == "1"
        if req.headers.get("range"):
            return httpx.Response(302, headers={"Location": "https://example.com/"})
        return httpx.Response(200, headers={"Content-Type": "text/html"}, content=b"<b>file</b>")

    monkeypatch.setattr(quark, "transport", lambda: httpx.MockTransport(provider))
    info = c.post("/api/quark/open", json={"fid": "doc"}).json()
    res = c.get(info["url"])
    assert res.headers["content-type"] == "application/octet-stream"
    assert res.headers["content-disposition"].startswith("attachment;")
    assert res.headers["cache-control"] == "no-store"
    assert res.content == b"<b>file</b>"
    assert c.get(info["url"], headers={"range": "bytes=0-"}).status_code == 400
    assert c.get(info["url"], headers={"sec-fetch-site": "cross-site"}).status_code == 403


def test_share_token_lifetime_and_invalid_input(pair, monkeypatch):
    c, p = pair
    login(c, p)

    def drop(self, kind, data, seconds):
        self.keys["expired"] = (0, kind, data)
        return "expired"

    from cinebridge.quark_routes import QuarkLibrary

    monkeypatch.setattr(QuarkLibrary, "issue", drop)
    info = c.post("/api/quark/share/preview", json={"link": SHARE}).json()
    assert (
        c.post(
            "/api/quark/share/save", json={"id": info["id"], "folder": "dir1", "fids": ["vid1"]}
        ).status_code
        == 400
    )
    assert not any(r.url.path.endswith("/save") for r in p.calls)
    assert c.post("/api/quark/share/preview", json={"link": SHARE, "passcode": "x\nabc"}).status_code == 400
    body = c.post("/api/quark/files", json={"query": COOKIE * 20}).text
    assert COOKIE not in body


def test_preview_uses_authorized_play_stream_only(pair, monkeypatch):
    c, p = pair
    login(c, p)
    variants = [
        {
            "accessable": False,
            "video_info": {"format": "mp4", "url": "https://unused.quark.cn/denied", "height": 2160},
        },
        {"accessable": True, "video_info": {"format": "m3u8", "url": "https://unused.quark.cn/playlist"}},
        {
            "accessable": True,
            "video_info": {
                "format": "mov,mp4,m4a,3gp,3g2,mj2",
                "url": p.download,
                "height": 1080,
                "codec": "h264",
            },
        },
    ]

    def provider(req):
        if req.url.path.endswith("/file/v2/play"):
            assert json.loads(req.content)["fid"] == "vid1"
            return httpx.Response(
                200, json={"code": 0, "data": {"file_name": "film.mp4", "video_list": variants}}
            )
        if req.url.path.endswith("/file/download"):
            return httpx.Response(
                400, json={"code": 23018, "status": 400, "message": "download file size limit"}
            )
        return p(req)

    monkeypatch.setattr(quark, "transport", lambda: httpx.MockTransport(provider))
    data = c.post("/api/quark/play", json={"fid": "vid1"}).json()
    assert data["height"] == 1080 and "secret-url" not in str(data)
    assert c.get(data["url"], headers={"Range": "bytes=3-6"}).content == b"film"
    assert c.get(data["url"] + "?download=1").status_code == 403
    assert "大小" in c.post("/api/quark/open", json={"fid": "vid1"}).json()["detail"]
    variants.pop()
    assert c.post("/api/quark/play", json={"fid": "vid1"}).status_code == 400


def test_library_entry_only_for_local_cue(pair):
    c, p = pair
    login(c, p)
    state = c.get("/api/cue/state")
    assert state.json()["quark_available"] is True
    assert "测试用户" not in state.text and COOKIE not in state.text
    forwarded = {"x-forwarded-for": "192.168.2.9"}
    assert not c.get("/api/cue/state", headers=forwarded).json().get("quark_available")
    assert c.get("/api/quark/status", headers=forwarded).status_code == 403
    page = c.get("/").text
    for asset in ("quark.js", "quark.css"):
        assert f"/static/{asset}" in page
        assert c.get(f"/static/{asset}").status_code == 200


def test_subtitle_read_download_and_session_isolation(pair, monkeypatch):
    c, p = pair
    login(c, p)
    subtitle = "1\n00:00:05,000 --> 00:00:06,900\n你好，世界！".encode()

    def provider(req):
        if req.url.path.endswith("/file/download"):
            row = {"file_name": "电影.srt", "fid": "sub", "download_url": "https://dl.quark.cn/sub"}
            return httpx.Response(200, json={"code": 0, "data": [row]})
        if req.url.path == "/sub":
            return httpx.Response(200, content=subtitle, headers={"Content-Type": "text/html"})
        return p(req)

    monkeypatch.setattr(quark, "transport", lambda: httpx.MockTransport(provider))
    data = c.post("/api/quark/open", json={"fid": "sub"}).json()
    assert data["mime"] == "text/plain"
    content = c.get(data["url"], headers={"Range": "bytes=0-2097152"})
    assert content.content == subtitle
    assert content.headers["content-type"].startswith("text/plain")
    assert content.headers["content-disposition"].startswith("inline;")
    assert content.headers["x-content-type-options"] == "nosniff"
    download = c.get(data["url"], params={"download": "1"})
    assert download.headers["content-disposition"].startswith("attachment;")
    assert download.content == subtitle
    assert c.delete("/api/quark").is_success
    p.authorized = False
    login(c, p)
    assert c.get(data["url"]).status_code == 400
