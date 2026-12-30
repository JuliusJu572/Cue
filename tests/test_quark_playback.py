"""Playback, directory latency and account isolation. All content is synthetic."""

import json
import threading
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from test_quark import COOKIE, login
from test_quark import pair as pair
from test_quark_organized import SAMPLE

from cinebridge import quark


def variant(height, format="mp4", access=True, **values):
    return dict(
        accessable=access,
        video_info={
            "height": height,
            "width": round(height * 16 / 9),
            "codec": "h264",
            "format": format,
            "url": f"https://video.quark.cn/v{height}?key=private",
            "bitrate": 1234.5,
            **values,
        },
    )


def reply(data):
    return httpx.Response(200, json={"code": 0, "data": data})


def playback(c, p, monkeypatch, variants, read):
    login(c, p)
    calls = []

    def provider(req):
        calls.append(req.url.path)
        assert COOKIE in req.headers["cookie"]
        if req.url.path.endswith("/file/v2/play"):
            return reply({"video_list": variants})
        assert req.url.host == "video.quark.cn"
        return read(req)

    monkeypatch.setattr(quark, "transport", lambda: httpx.MockTransport(provider))
    r = c.post("/api/quark/play", json={"fid": "vid1"})
    assert "quark.cn" not in r.text and "private" not in r.text and COOKIE not in r.text
    assert r.is_success
    return r.json(), calls


def test_qualities_are_local_filtered_and_lazy(pair, monkeypatch):
    c, p = pair
    variants = [
        variant(2160),
        variant(1080, "m3u8"),
        variant(540),
        variant(270, "m3u8"),
        variant(540),
        variant(1440, access=False),
        variant(480, success=False),
        variant(720, url="https://untrusted.example/v.mp4"),
        variant(360, "m3u8", codec="unknown"),
    ]

    def read(req):
        if req.url.path == "/v1080":
            return httpx.Response(
                200, content=SAMPLE.replace(b"#EXTM3U\n", b"#EXTM3U\n#EXT-X-ALLOW-CACHE:YES\n")
            )
        assert req.url.path in {"/v540", "/v2160", "/chunk.ts"}
        return httpx.Response(200, content=b"sample video")

    result, calls = playback(c, p, monkeypatch, variants, read)
    qs = result["qualities"]
    assert [q["height"] for q in qs] == [2160, 1080, 540, 270]
    assert result["height"] == 1080 and result["url"] == qs[1]["url"]
    assert qs[0]["width"] == 3840 and qs[0]["bitrate"] == 1234
    assert all(q["url"].startswith("/api/quark/media/") for q in qs)
    assert len({q["url"] for q in qs}) == 4 and len(calls) == 1
    for q in qs:
        assert c.get(q["url"] + "?download=1").status_code == 403
    assert c.get(qs[0]["url"]).content == b"sample video"
    manifest = c.get(qs[1]["url"])
    assert manifest.is_success and "ALLOW-CACHE" not in manifest.text and "private" not in manifest.text
    assert c.get(qs[1]["url"] + "?part=0").content == b"sample video"
    assert c.get(qs[2]["url"]).content == b"sample video"
    assert calls.count("/v1080") == 1 and "/v270" not in calls
    assert sum(s.endswith("/file/v2/play") for s in calls) == 1
    c.delete("/api/quark")
    for q in qs:
        assert c.get(q["url"]).status_code == 401


def test_retry_only_transient_media_reads(pair, monkeypatch):
    c, p = pair
    states = [503, 206, 403]

    def read(req):
        assert req.headers["range"] == "bytes=0-3"
        status = states.pop(0)
        return httpx.Response(status, content=b"data" if status == 206 else b"private")

    result, calls = playback(c, p, monkeypatch, [variant(1080)], read)
    url = result["url"]
    assert c.get(url, headers={"Range": "bytes=0-3"}).content == b"data"
    denied = c.get(url, headers={"Range": "bytes=0-3"})
    assert not denied.is_success and "private" not in denied.text
    assert not states and len(calls) == 4


def test_transient_disconnect_resumes_at_exact_offset(pair, monkeypatch):
    c, p = pair
    block = b"abc1" * (32 * 1024)

    class Cut(httpx.SyncByteStream):
        def __iter__(self):
            yield block
            raise httpx.ReadError("private")

    def read(req):
        if req.headers["range"] == "bytes=5-":
            return httpx.Response(
                206,
                stream=Cut(),
                headers={"Content-Range": "bytes 5-131080/131081", "Content-Length": str(len(block) + 4)},
            )
        assert req.headers["range"] == "bytes=131077-131080"
        return httpx.Response(206, content=b"tail", headers={"Content-Range": "bytes 131077-131080/131081"})

    result, calls = playback(c, p, monkeypatch, [variant(720)], read)
    assert c.get(result["url"], headers={"Range": "bytes=5-"}).content == block + b"tail"
    assert len(calls) == 3


def test_directory_cache_is_opt_in_bounded_and_invalidated(pair, monkeypatch):
    c, p = pair
    login(c, p)
    body = {"reuse": True}
    path = "/api/quark/files"

    def visits():
        return sum(req.url.path.endswith("/file/sort") for req in p.calls)

    start = visits()
    assert c.post(path, json=body).is_success
    assert c.post(path, json=body).is_success and visits() == start + 1
    assert c.post(path, json={**body, "page": 2}).is_success and visits() == start + 2
    assert c.post(path, json={"reuse": False}).is_success and visits() == start + 3
    p.authorized = False
    assert c.delete("/api/quark").is_success
    assert c.post(path, json=body).status_code == 401
    login(c, p)
    assert c.post(path, json=body).is_success and visits() == start + 5


@pytest.mark.parametrize("action", ["browse", "disconnect"])
def test_slow_scan_does_not_block_playback_or_revive_login(pair, monkeypatch, action):
    c, p = pair
    login(c, p)
    waiting, release = threading.Event(), threading.Event()
    lib = c.app.state.quark

    def provider(req):
        if req.url.path.endswith("/file/sort"):
            waiting.set()
            assert release.wait(5)
            return httpx.Response(
                200,
                json={"code": 0, "data": {"list": []}},
                headers={"set-cookie": "key=late; Domain=.quark.cn; Path=/"},
            )
        assert req.url.path.endswith("/file/v2/play")
        assert json.loads(req.content)["fid"] == "vid1"
        return reply({"video_list": [variant(720)]})

    monkeypatch.setattr(quark, "transport", lambda: httpx.MockTransport(provider))
    with ThreadPoolExecutor(2) as executor:
        slow = executor.submit(c.post, "/api/quark/files", json={"reuse": True})
        assert waiting.wait(2)
        try:
            if action == "disconnect":
                fast = executor.submit(c.delete, "/api/quark")
            else:
                fast = executor.submit(c.post, "/api/quark/play", json={"fid": "vid1"})
            assert fast.result(timeout=2).is_success
        finally:
            release.set()
        assert slow.result(timeout=2).status_code == (401 if action == "disconnect" else 200)
    if action == "disconnect":
        assert not lib.read()
    else:
        assert lib.read()["cookies"]["key"] == "late"


def test_select_muxed_playlist_over_video_only_fmp4(pair, monkeypatch):
    c, p = pair
    login(c, p)
    seen = []

    def provider(req):
        seen.append(req.url.path)
        if req.url.path.endswith("/file/v2/play"):
            body = json.loads(req.content)
            assert "m3u8" in body["supports"].split(",")
            assert "fmp4_av" not in body["supports"].split(",")
            return reply(
                {
                    "video_list": [
                        variant(
                            810,
                            "m3u8",
                            hls_type="fmp4_av",
                            url="https://video.quark.cn/only-video",
                            audio_url="https://video.quark.cn/private-audio",
                        ),
                        variant(810, "m3u8", hls_type="none"),
                        variant(540, "m3u8"),
                    ]
                }
            )
        assert req.url.path == "/v810"
        return httpx.Response(200, content=SAMPLE)

    monkeypatch.setattr(quark, "transport", lambda: httpx.MockTransport(provider))
    r = c.post("/api/quark/play", json={"fid": "vid1"})
    assert r.is_success and "private-audio" not in r.text and "quark.cn" not in r.text
    stream = r.json()
    assert stream["height"] == 810 and len(stream["qualities"]) == 2
    assert c.get(stream["url"]).text.startswith("#EXTM3U")
    assert len(seen) == 2
