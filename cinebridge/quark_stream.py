"""Local-only stream handles. Never persist signed URLs, media bytes or playlists."""

import re
import threading
from dataclasses import dataclass, field
from urllib.parse import quote

import httpx
from fastapi import HTTPException, Response
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from . import quark


@dataclass
class Source:
    url: str = field(repr=False)
    name: str
    mime: str
    playback: bool = True
    duration: int = 0
    bitrate: int = 0
    _playlist: tuple | None = field(init=False, default=None, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def playlist(self, cookies, pool):
        # Fetch only a selected rendition. Concurrent native player requests
        # for the manifest and its segments must share one validated playlist.
        with self._lock:
            if self._playlist is None:
                self._playlist = quark.read_playlist(self.url, cookies, pool=pool)
            return self._playlist


def local_renditions(library, variants):
    """Return only the same-origin handle and allowlisted presentation fields."""
    choices = []
    for variant in variants:
        source = Source(
            variant["url"],
            "preview",
            variant["mime"],
            duration=variant.get("duration", 0),
            bitrate=variant.get("bitrate", 0),
        )
        key = library.issue("media", source, 4 * 3600)
        choices.append(
            {
                "url": "/api/quark/media/" + key,
                "mime": source.mime,
                "lookahead": source.mime == quark.HLS or bool(source.duration or source.bitrate),
                **{k: variant[k] for k in ("height", "width", "bitrate", "codec")},
            }
        )
    # A conservative initial rendition for older clients. Modern clients can
    # adapt this using the connection estimate and the viewer's preference.
    default = next(
        (q for q in choices if 0 < q["height"] <= 1080 and q["codec"] not in {"hevc", "h265"}), choices[-1]
    )
    return {**default, "qualities": choices}


def byte_window(response):
    """Determine the original immutable byte interval, or disallow resumption."""
    if response.headers.get("content-encoding", "identity") != "identity":
        return None
    length = quark.number(response.headers.get("content-length"))
    if not length:
        return None
    if response.status_code == 200 and response.headers.get("accept-ranges") == "bytes":
        return (0, length - 1, length)
    match = re.fullmatch(r"bytes (\d{1,20})-(\d{1,20})/(\d{1,20})", response.headers.get("content-range", ""))
    if response.status_code == 206 and match:
        first, last, size = map(int, match.groups())
        if first <= last < size and last - first + 1 == length:
            return (first, last, size)
    return None


def chunks(response, url, cookies, pool, valid, playback):
    """Stream promptly. Recover one interrupted read at the first unsent byte.

    Never combine mismatched ranges, encodings or validators, and don't retry
    downloads. The player can still retry or choose another rendition.
    """
    window = byte_window(response) if playback else None
    etag = response.headers.get("etag")
    sent = 0
    try:
        for attempt in range(2):
            try:
                for data in response.iter_bytes(chunk_size=32 * 1024):
                    if not valid():
                        return
                    sent += len(data)
                    yield data
                return
            except (httpx.HTTPError, OSError):
                if attempt or not window or not valid():
                    return
                first, end, size = window
                offset = first + sent
                if offset > end:
                    return
                response.close()
                response = quark.open_stream(url, cookies, f"bytes={offset}-{end}", pool=pool)
                if response.status_code != 206 or byte_window(response) != (offset, end, size):
                    return
                if etag is not None and etag != response.headers.get("etag"):
                    return
    except (ValueError, httpx.HTTPError, OSError):
        # Media failures must never serialize provider URLs back to the client.
        return
    finally:
        response.close()


def serve(source, key, part, byte_range, download, cookies, pool, valid, buffer=None):
    if download and source.playback:
        raise HTTPException(403, "在线播放地址仅限预览")
    url, mime, name = source.url, source.mime, source.name
    headers = {"Cross-Origin-Resource-Policy": "same-origin"}
    if mime == quark.HLS:
        durations, segments = source.playlist(cookies, pool)
        if not valid():
            raise HTTPException(401, "请重新连接网盘")
        if part is None:
            return Response(quark.local_playlist(key, durations), media_type=mime, headers=headers)
        if part < 0 or part >= len(segments):
            raise HTTPException(404)
        if buffer:
            cached = buffer.segment(part, byte_range)
            if cached is not None:
                return cached
        url, name, mime = segments[part], "video.ts", "video/mp2t"
    elif part is not None:
        raise HTTPException(404)
    elif buffer:
        cached = buffer.progressive(byte_range)
        if cached is not None:
            return cached

    response = quark.open_stream(url, cookies, byte_range, pool=pool)
    if not valid():
        response.close()
        raise HTTPException(401, "请重新连接网盘")
    disposition = "attachment" if download or mime == "application/octet-stream" else "inline"
    headers["Content-Disposition"] = f"{disposition}; filename*=UTF-8''{quote(name, safe='')}"
    for field_name in ("Content-Length", "Content-Range", "Accept-Ranges"):
        if field_name in response.headers:
            headers[field_name] = response.headers[field_name]
    return StreamingResponse(
        chunks(response, url, cookies, pool, valid, source.playback),
        status_code=response.status_code,
        media_type=mime,
        headers=headers,
        background=BackgroundTask(response.close),
    )
