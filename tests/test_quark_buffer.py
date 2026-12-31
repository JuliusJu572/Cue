"""In-memory local stream tests with deterministic, synthetic CDN responses."""

import re
import threading

import httpx
import pytest
from test_quark import pair as pair
from test_quark_playback import playback, variant

from cinebridge import quark
from cinebridge import quark_buffer as buf
from cinebridge import quark_stream as media

PATH = "/api/quark/buffer"


def part(data, req, etag='"stable"'):
    marker = re.fullmatch(r"bytes=(\d+)-(\d*)", req.headers["range"])
    start = int(marker[1])
    end = min(int(marker[2]) if marker[2] else len(data) - 1, len(data) - 1)
    return httpx.Response(
        206,
        content=data[start : end + 1],
        headers={"Content-Range": f"bytes {start}-{end}/{len(data)}", "ETag": etag},
    )


@pytest.mark.parametrize(
    "header,span",
    [
        ("bytes=0-1", (0, 1)),
        ("bytes=3-", (3, 9)),
        ("bytes=-4", (6, 9)),
        ("bytes=9-12", (9, 9)),
        ("bytes=11-", None),
        ("bytes=-", None),
        ("bytes=-0", None),
        ("bytes=2-1", None),
        ("bytes=1-4,5-9", None),
        ("bytes=7-x", None),
    ],
)
def test_ranges(header, span):
    assert buf.interval(header, 10) == span


def test_overlap_seek_and_release(pair, monkeypatch):
    c, p = pair
    data = bytes(range(251)) * 31000
    ranges = []

    def read(req):
        ranges.append(req.headers["range"])
        return part(data, req)

    result, calls = playback(c, p, monkeypatch, [variant(720, duration=120)], read)
    url = result["url"]
    key = url.rsplit("/", 1)[-1]
    settings = dict(id=key, seconds=180, paused=True)
    assert c.post(PATH, json=settings).json() == {"bytes": 0}
    assert len(calls) == 1 and result["lookahead"]
    assert c.post(PATH, json={**settings, "seconds": 999}).status_code == 422
    assert c.post(PATH, json={**settings, "position": -1}).status_code == 422
    assert c.post(PATH, json={**settings, "id": result["subtitles"]}).status_code == 400
    assert c.get(url, headers={"Range": "bytes=0-1"}).content == data[:2]
    for first, last in [(0, buf.BLOCK + 204), (300, 700), (buf.BLOCK - 9, buf.BLOCK + 64)]:
        r = c.get(url, headers={"Range": f"bytes={first}-{last}"})
        assert r.status_code == 206 and r.content == data[first : last + 1]
        assert r.headers["content-range"] == f"bytes {first}-{last}/{len(data)}"
    assert ranges == ["bytes=0-1", f"bytes=0-{buf.FETCH - 1}"]
    assert c.post(PATH, json={**settings, "seeking": True}).is_success
    far = len(data) - 505
    assert c.get(url, headers={"Range": f"bytes={far}-"}).content == data[far:]
    assert ranges[-1] == f"bytes={far // buf.BLOCK * buf.BLOCK}-{len(data) - 1}"
    assert c.get(url, headers={"Range": "bytes=-128"}).content == data[-128:]
    assert len(ranges) == 3
    lib = c.app.state.quark
    window = lib.buffers[key]
    assert window.allocated <= buf.MAX_BYTES
    assert c.post(PATH, json={"id": key, "seconds": 0}).is_success
    assert not lib.buffers and window.closed and not window.data


def test_weak_validator_uses_direct_stream(pair, monkeypatch):
    c, p = pair
    ranges = []

    def read(req):
        ranges.append(req.headers["range"])
        return part(b"012345678", req, 'W/"not-immutable"')

    result, _ = playback(c, p, monkeypatch, [variant(720, duration=120)], read)
    url = result["url"]
    key = url.rsplit("/", 1)[-1]
    assert c.post(PATH, json={"id": key, "seconds": 60}).is_success
    assert c.get(url, headers={"Range": "bytes=3-4"}).content == b"34"
    assert c.get(url, headers={"Range": "bytes=6-7"}).content == b"67"
    assert ranges == ["bytes=0-1", "bytes=3-4", "bytes=6-7"]


def test_different_validator_never_mixed(pair, monkeypatch):
    c, p = pair

    def read(req):
        return part(b"abcdefg", req, '"a"' if req.headers["range"] == "bytes=0-1" else '"b"')

    result, _ = playback(c, p, monkeypatch, [variant(720, duration=120)], read)
    url = result["url"]
    key = url.rsplit("/", 1)[-1]
    assert c.post(PATH, json={"id": key, "seconds": 180}).is_success
    r = c.get(url, headers={"Range": "bytes=2-3"})
    assert not r.is_success and "abcdefg" not in r.text
    assert not c.app.state.quark.buffers[key].data


def test_buffer_hls_uses_only_the_active_playlist_and_drops_on_logout(pair, monkeypatch):
    c, p = pair
    playlist = b"#EXTM3U\n#EXT-X-TARGETDURATION:6\n#EXTINF:6,\na.ts\n#EXTINF:6,\nb.ts\n#EXT-X-ENDLIST\n"
    read_b = threading.Event()

    def read(req):
        if req.url.path == "/v720":
            return httpx.Response(200, content=playlist)
        assert req.url.path in {"/a.ts", "/b.ts"}
        if req.url.path == "/b.ts":
            read_b.set()
        return httpx.Response(200, content=req.url.path.encode() + b"-segment")

    result, calls = playback(c, p, monkeypatch, [variant(720, "m3u8")], read)
    url = result["url"]
    key = url.rsplit("/", 1)[-1]
    assert c.post(PATH, json={"id": key, "seconds": 300, "managed": True}).is_success
    assert "quark.cn" not in c.get(url).text
    assert "/b.ts" not in calls
    assert c.get(url + "?part=0").content == b"/a.ts-segment"
    assert read_b.wait(3)
    assert c.get(url + "?part=1", headers={"Range": "bytes=1-4"}).content == b"b.ts"
    assert calls.count("/b.ts") == 1 and calls.count("/a.ts") == 1
    lib = c.app.state.quark
    window = lib.buffers[key]
    assert c.delete("/api/quark").is_success
    assert not lib.buffers and window.closed and not window.data
    assert c.get(url + "?part=1").status_code == 401


def test_interrupted_block_retries_from_exact_partial_offset():
    data = bytes(range(211)) * 8500
    requests = []

    class Stream(httpx.SyncByteStream):
        def __iter__(self):
            yield data[: buf.BLOCK + 3]
            raise httpx.ReadError("private")

    def read(req):
        requests.append(req.headers["range"])
        if len(requests) == 2:
            return httpx.Response(
                206,
                stream=Stream(),
                headers={
                    "Content-Range": f"bytes 0-{len(data) - 1}/{len(data)}",
                    "Content-Length": str(len(data)),
                    "ETag": '"stable"',
                },
            )
        return part(data, req)

    src = media.Source("https://video.quark.cn/preview", "preview", "video/mp4", duration=120)
    window = buf.Window(src, {}, httpx.MockTransport(read), lambda: True)
    try:
        window.update(180, False)
        window._probe()
        window._fetch_blocks(window._batch(0), 0)
        assert window._cached(0, len(data)) == data
        assert requests[-1] == f"bytes={buf.BLOCK}-{len(data) - 1}"
    finally:
        window.close()


def test_buffer_pressure_skips_pinned_blocks(monkeypatch):
    monkeypatch.setattr(buf, "MAX_BYTES", 8)
    src = media.Source("https://video.quark.cn/preview", "preview", quark.HLS)
    window = buf.Window(src, {}, None, lambda: True)
    window.data.update({0: b"aaaa", 1: b"bbbb"})
    window.allocated = 8
    window.waiting[0] = 1
    window.running.add(1)
    assert not window._room(2)
    window.running.clear()
    assert window._room(4) and list(window.data) == [0] and window.allocated == 4
    window.close()


def test_idle_releases_video_bytes_but_retains_only_the_track_index():
    src = media.Source("https://video.quark.cn/preview", "preview", "video/mp4")
    live = True
    window = buf.Window(src, {}, None, lambda: live)
    window.size = buf.BLOCK
    window.etag = '"initial"'
    window.text_index = {"zh": [(2, 4, 4096, 5)]}
    window.data[0] = b"x" * 2000
    window.allocated = 2000
    window.expires = 0
    window._worker()
    assert window.closed and window.idle and not window.data and window.allocated == 0
    fresh = window.resume()
    assert fresh is not window and not fresh.closed
    assert fresh.size == window.size and fresh.etag == window.etag
    assert fresh.text_index == {"zh": [(2, 4, 4096, 5)]} and window.text_index is None
    fresh.close(idle=True)
    live = False
    assert fresh.resume().closed
    fresh.close()
    assert fresh.text_index is None and not fresh.idle
