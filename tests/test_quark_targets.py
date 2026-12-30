"""Simulate official desktop handoff and qBittorrent without real downloads."""

import subprocess
from urllib.parse import parse_qs

import httpx
import pytest
from test_quark import pair as pair

from cinebridge import quark_targets as targets

BASE = "/api/quark/targets"
HASH = "a5" * 20
MAGNET = "magnet:?xt=urn:btih:" + HASH
CFG = {
    "endpoint": "http://192.168.11.55:8888",
    "username": "demo-nas-user",
    "password": "private-test-password",
    "path": "/downloads/test-films",
}


def send_body(c, target="nas"):
    item = c.post(
        "/api/import", json={"title": "Cue 示例", "magnet": MAGNET + "&tr=https://example.invalid/tr"}
    ).json()
    return {"target": target, "confirm": True, "resource_id": item["id"]}


def test_desktop_handoff_only_for_an_explicit_local_resource(pair, monkeypatch):
    c, _ = pair
    sent = []
    monkeypatch.setattr(targets, "desktop_available", lambda: True)
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: sent.append(args))
    body = send_body(c, "quark")
    url = BASE + "/send"
    assert c.post(url, json=dict(body, confirm=False)).status_code == 422
    assert c.post(url, json=dict(body, uri="https://untrusted.example")).status_code == 422
    assert c.post(url, json=body, headers={"X-Forwarded-For": "192.168.0.3"}).status_code == 403
    assert c.post(url, json=body, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert c.post(url, json=body, headers={"X-Cue-Request": ""}).status_code == 403
    assert c.post(url, json=dict(body, resource_id="f" * 24)).status_code == 404
    assert not sent
    assert c.post(url, json=body).json() == {"status": "opened"}
    assert c.post(url, json=body).json() == {"status": "recent"}
    assert sent == [["/usr/bin/open", "-b", "com.quark.desktop", MAGNET]]
    assert c.get("/api/tasks").json() == []


@pytest.mark.parametrize(
    "value",
    [
        "http://169.254.169.254",
        "https://example.org",
        "http://127.0.0.1@127.0.0.2",
        "http://127.0.0.1/endpoint",
        "file:///tmp/test",
        "http://127.0.0.1:65539",
        "http://127.0.0.1?x=2",
        "http://127.0.0.1:0",
        "https://[::ffff:203.0.113.1]",
    ],
)
def test_nas_rejects_unexpected_hosts(value):
    with pytest.raises(ValueError):
        targets.nas_settings(targets.Nas(**dict(CFG, endpoint=value)))


@pytest.mark.parametrize("status,cookie", [(200, "SID"), (204, "QBT_SID_8888")])
def test_nas_probes_before_submit_and_does_not_disclose_credentials(pair, monkeypatch, status, cookie):
    c, _ = pair
    calls = []

    def qb(req):
        assert req.url.host == "192.168.11.55" and req.url.port == 8888
        assert req.headers["origin"] == CFG["endpoint"]
        path = req.url.path
        assert path.startswith("/api/v2/")
        calls.append(path)
        if path.endswith("/auth/login"):
            assert parse_qs(req.content.decode())["password"] == [CFG["password"]]
            return httpx.Response(
                status,
                text="Ok." if status == 200 else "",
                headers={"Set-Cookie": cookie + "=test-session; Path=/"},
            )
        assert req.headers["cookie"] == cookie + "=test-session"
        if path.endswith("webapiVersion"):
            return httpx.Response(200, text="2.11.5")
        if path.endswith("/info"):
            assert req.url.params["hashes"] == HASH
            return httpx.Response(200, json=[{"hash": HASH}] if "/api/v2/torrents/add" in calls else [])
        assert path == "/api/v2/torrents/add"
        assert req.method == "POST" and b"magnet:?" in req.content and MAGNET.encode() in req.content
        assert b"example.invalid" not in req.content and CFG["path"].encode() in req.content
        return httpx.Response(200, text="Ok.")

    monkeypatch.setattr(
        targets,
        "connect",
        lambda cfg: httpx.Client(
            transport=httpx.MockTransport(qb),
            base_url=cfg["endpoint"] + "/api/v2/",
            headers={"Origin": cfg["endpoint"]},
        ),
    )
    body = send_body(c)
    assert c.post(BASE + "/send", json=body).status_code == 400
    assert c.post(BASE + "/nas", json=CFG).json() == {"ready": True}
    assert c.get(BASE).json()["nas"]
    assert c.get("/api/cue/state").json()["nas_ready"]
    assert c.post(BASE + "/send", json=body).json() == {"status": "added"}
    assert c.post(BASE + "/send", json=body).json() == {"status": "recent"}
    assert c.post(BASE + "/nas", json=CFG).is_success
    assert c.post(BASE + "/send", json=body).json() == {"status": "exists"}
    assert calls.count("/api/v2/torrents/add") == 1
    for url in ["/api/diagnostics", "/api/cue/state", "/api/connections", BASE]:
        text = c.get(url).text
        assert not any(v in text for v in [CFG["username"], CFG["password"], CFG["endpoint"], "test-session"])
    encrypted = c.app.state.store.get_setting(targets.NAS_KEY)
    assert all(v not in encrypted for v in CFG.values())
    assert c.delete(BASE + "/nas").is_success and not c.get(BASE).json()["nas"]


def test_nas_lost_add_reply_is_not_replayed(pair, monkeypatch):
    c, p = pair
    calls = []

    def qb(req):
        path = req.url.path
        if path.endswith("login"):
            return httpx.Response(204, headers={"set-cookie": "SID=sid; Path=/"})
        if path.endswith("webapiVersion"):
            return httpx.Response(200, text="2.11")
        if path.endswith("/info"):
            return httpx.Response(200, json=[])
        calls.append(path)
        raise httpx.ReadTimeout(CFG["password"])

    monkeypatch.setattr(
        targets,
        "connect",
        lambda cfg: httpx.Client(transport=httpx.MockTransport(qb), base_url=cfg["endpoint"] + "/api/v2/"),
    )
    assert c.post(BASE + "/nas", json=CFG).is_success
    body = send_body(c)
    assert c.post(BASE + "/send", json=body).json()["detail"] == targets.UNCERTAIN
    assert c.post(BASE + "/send", json=body).json() == {"status": "recent"}
    assert len(calls) == 1 and not p.calls
