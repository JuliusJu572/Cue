"""One bounded, in-memory lookahead for the selected Quark preview.

WebKit opens overlapping byte ranges even for a single MP4. Serve those reads
from the same validated blocks. For native HLS cache whole upcoming TS segments.
No provider URL, session cookie or media data is written to disk.
"""

import re
import threading
import time
from collections import OrderedDict

import httpx
from fastapi import Response
from fastapi.responses import StreamingResponse

from . import quark, quark_timed_text

MB = 1024 * 1024
# Keep sequential CDN requests large, but never wait for a whole 2 MiB
# prefix when WebKit seeks into the middle of an uncached range.
BLOCK = 256 * 1024
FETCH = 2 * MB
CHUNK = 64 * 1024
MAX_BYTES = 96 * MB
SEGMENT_LIMIT = 10 * MB
IDLE = 45
WORKERS = 2


def interval(header, size):
    match = re.fullmatch(r"bytes=(\d{0,20})-(\d{0,20})", header)
    if not match or not any(match.groups()):
        return None
    if not match[1]:
        start, end = max(0, size - int(match[2])), size - 1
    else:
        start = int(match[1])
        end = min(int(match[2]) if match[2] else size - 1, size - 1)
    return (start, end) if 0 <= start <= end < size else None


def headers(start, end, size, partial=True):
    result = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(end - start + 1),
        "Content-Disposition": "inline",
        "Cross-Origin-Resource-Policy": "same-origin",
    }
    if partial:
        result["Content-Range"] = f"bytes {start}-{end}/{size}"
    return result


class Window:
    """Locked state for a single rendition. Only worker threads talk to the CDN."""

    def __init__(self, source, cookies, pool, valid):
        self.source = source
        self.cookies, self.pool, self.valid = cookies, pool, valid
        self.hls = source.mime == quark.HLS
        self.cv = threading.Condition()
        self.probe_lock = threading.Lock()
        self.started = self.closed = self.unsupported = False
        self.idle = False
        self.expires = time.monotonic() + IDLE
        self.seconds = self.cursor = self.size = 0
        self.etag = None
        self.first = b""
        self.part = -1
        self.seeking = False
        self.delivered = set()
        self.data = OrderedDict()
        self.running = set()
        self.failed = set()
        self.waiting = {}
        self.allocated = 0
        self.generation = 0
        self.request = self.latest_read = 0
        self.text_index = None

    def close(self, *, idle=False):
        with self.cv:
            self.closed = True
            self.idle = idle
            self.data.clear()
            if not idle:
                self.text_index = None
            self.allocated = 0
            self.cv.notify_all()

    def resume(self):
        """Keep only immutable sample offsets over a long pause, never media payloads."""
        with self.cv:
            if not self.idle or not self.valid():
                return self
            fresh = Window(self.source, self.cookies, self.pool, self.valid)
            fresh.size, fresh.first, fresh.etag = self.size, self.first, self.etag
            fresh.text_index, self.text_index = self.text_index, None
            self.idle = False
            return fresh

    def _cached(self, offset, length):
        if offset < 0 or offset + length > self.size:
            return None
        parts = []
        while length > 0:
            n, inside = divmod(offset, BLOCK)
            block = self.data.get(n)
            size = min(length, BLOCK - inside)
            if not block or inside + size > len(block):
                return None
            parts.append(memoryview(block)[inside : inside + size])
            offset += size
            length -= size
        return b"".join(parts)

    def update(self, seconds, paused, seeking=False, position=0, managed=False):
        with self.cv:
            if seeking and not self.seeking and not self.hls:
                self.generation += 1
                self.cursor = 0
            self.seeking = seeking
            # The MediaSource player already queues the full target. Keep only
            # the next few segments in front of its sequential fetches.
            self.seconds = min(seconds, 16) if managed and self.hls else seconds
            if paused or (seeking and not self.hls):
                self.seconds = 0
            self.expires = time.monotonic() + IDLE
            self.cv.notify_all()
            # Only count contiguous data not already handed to the local player.
            if self.hls:
                count = 0
                if self.part >= 0:
                    for i in range(self.part + 1, self.part + 49):
                        if i not in self.data or i in self.running:
                            break
                        count += len(self.data[i])
            else:
                until = self.cursor
                while (block := self.data.get(until // BLOCK)) is not None:
                    end = until // BLOCK * BLOCK + len(block)
                    if end <= until:
                        break
                    until = end
                count = until - self.cursor
            result = {"bytes": count}
            if self.source.mime == "video/mp4" and self.size and not self.closed:
                if self.text_index is None:
                    self.text_index = quark_timed_text.index(self._cached)
                if self.text_index:
                    result["embedded"] = quark_timed_text.cues(
                        self.text_index, self._cached, position, 600 if paused else 120
                    )
            return result

    def _start(self):
        if self.started or self.closed:
            return
        self.started = True
        for _ in range(WORKERS):
            threading.Thread(target=self._worker, name="quark-lookahead", daemon=True).start()
        # A distant seek need not wait behind both in-flight lookahead reads.
        if not self.hls:
            threading.Thread(target=self._worker, args=(True,), name="quark-seek", daemon=True).start()

    def _next(self, demand_only=False):
        # Requests made by the player always take priority over speculation.
        for n in self.waiting:
            if n not in self.data and n not in self.running and n not in self.failed:
                return n
        if demand_only or not self.seconds:
            return None
        if self.hls:
            if self.part < 0 or self.allocated >= MAX_BYTES - SEGMENT_LIMIT * WORKERS:
                return None
            durations, _ = self.source._playlist
            ahead = 0
            for n in range(self.part + 1, min(len(durations), self.part + 49)):
                if ahead >= self.seconds or n in self.failed:
                    break
                if n not in self.data and n not in self.running and n not in self.delivered:
                    return n
                ahead += float(durations[n])
        elif self.size and self.cursor:
            # Use the selected rendition's rate, never the original file's size.
            rate = self.size / self.source.duration if self.source.duration else self.source.bitrate * 125
            limit = min(MAX_BYTES - 4 * FETCH, int(rate * self.seconds))
            end = min(self.size, self.cursor + limit)
            for n in range(self.cursor // BLOCK, (end + BLOCK - 1) // BLOCK):
                if n in self.failed:
                    break
                if n not in self.data and n not in self.running:
                    return n
        return None

    def _drop(self, n):
        if n in self.data:
            self.allocated -= len(self.data.pop(n))

    def _room(self, needed):
        while self.allocated + needed > MAX_BYTES:
            old = next((i for i in self.data if i not in self.running and i not in self.waiting), None)
            if old is None:
                return False
            self._drop(old)
        return True

    def _batch(self, start):
        if self.hls:
            return range(start, start + 1)
        stop = min(start + FETCH // BLOCK, (self.size + BLOCK - 1) // BLOCK)
        for n in range(start + 1, stop):
            if n in self.data or n in self.running or n in self.failed:
                return range(start, n)
        return range(start, stop)

    def _worker(self, demand_only=False):
        while True:
            with self.cv:
                while True:
                    remaining = self.expires - time.monotonic()
                    if self.closed:
                        return
                    if not self.valid():
                        self.close()
                        return
                    if remaining <= 0:
                        self.close(idle=True)
                        return
                    n = self._next(demand_only)
                    if n is not None:
                        break
                    self.cv.wait(remaining)
                blocks = self._batch(n)
                self.running.update(blocks)
                gen = self.generation
            try:
                if self.hls:
                    self._fetch_segment(n, gen)
                else:
                    self._fetch_blocks(blocks, gen)
            except (ValueError, httpx.HTTPError, OSError):
                with self.cv:
                    for part in blocks:
                        if self.hls or len(self.data.get(part, b"")) < min(BLOCK, self.size - part * BLOCK):
                            self._drop(part)
                            self.failed.add(part)
            finally:
                with self.cv:
                    self.running.difference_update(blocks)
                    self.cv.notify_all()

    def _fetch_segment(self, n, gen):
        url = self.source._playlist[1][n]
        res = quark.open_stream(url, self.cookies, "", pool=self.pool)
        try:
            length = quark.number(res.headers.get("content-length"))
            if res.status_code != 200 or length > SEGMENT_LIMIT:
                raise ValueError(quark.INVALID)
            payload = bytearray()
            for piece in res.iter_bytes(CHUNK):
                if self.closed or not self.valid() or (gen != self.generation and n != self.part):
                    return
                if len(payload) + len(piece) > SEGMENT_LIMIT:
                    raise ValueError(quark.INVALID)
                payload.extend(piece)
            if not payload or (length and length != len(payload)):
                raise ValueError(quark.INVALID)
            with self.cv:
                if not self.closed and self._room(len(payload)):
                    self.data[n] = payload
                    self.allocated += len(payload)
        finally:
            res.close()

    def segment(self, part, byte_range):
        with self.cv:
            if self.closed or not self.valid():
                return None
            # Seeks should not leave a full window behind the new playhead.
            if part != self.part:
                if self.part >= 0 and abs(part - self.part) > 3:
                    self.generation += 1
                self.part = part
                self.delivered = {n for n in self.delivered if abs(n - part) < 8}
                self.delivered.add(part)
                for old in list(self.data):
                    if old < part - 1 or old > part + 48:
                        self._drop(old)
                self._start()
                self.cv.notify_all()
            if part in self.running:
                self.cv.wait_for(lambda: self.closed or part not in self.running, timeout=10)
            payload = self.data.get(part)
            if not payload or self.closed or not self.valid():
                return None
            size = len(payload)
            span = interval(byte_range, size) if byte_range else (0, size - 1)
            if not span:
                return None
            start, end = span
            return Response(
                bytes(memoryview(payload)[start : end + 1]),
                status_code=206 if byte_range else 200,
                media_type="video/mp2t",
                headers=headers(start, end, size, bool(byte_range)),
            )

    def _probe(self):
        with self.probe_lock:
            if self.size or self.unsupported or self.closed:
                return
            res = quark.open_stream(self.source.url, self.cookies, "bytes=0-1", pool=self.pool)
            try:
                tag = res.headers.get("etag", "")
                window = re.fullmatch(r"bytes 0-1/(\d{1,20})", res.headers.get("content-range", ""))
                if (
                    res.status_code != 206
                    or not window
                    or not tag
                    or tag.startswith("W/")
                    or res.headers.get("content-length") != "2"
                    or res.headers.get("content-encoding", "identity") != "identity"
                ):
                    self.unsupported = True
                    return
                self.first = next(res.iter_bytes(2), b"")
                if len(self.first) != 2:
                    self.unsupported = True
                    return
                self.etag = tag
                self.size = int(window[1])
            except (httpx.HTTPError, OSError):
                raise ValueError(quark.NETWORK_ERROR) from None
            finally:
                res.close()

    def _fetch_blocks(self, blocks, gen):
        offset = blocks.start * BLOCK
        end = min(blocks.stop * BLOCK, self.size) - 1
        for attempt in range(2):
            res = quark.open_stream(self.source.url, self.cookies, f"bytes={offset}-{end}", pool=self.pool)
            try:
                if (
                    res.status_code != 206
                    or res.headers.get("etag") != self.etag
                    or res.headers.get("content-range") != f"bytes {offset}-{end}/{self.size}"
                    or quark.number(res.headers.get("content-length")) != end - offset + 1
                    or res.headers.get("content-encoding", "identity") != "identity"
                ):
                    raise ValueError(quark.INVALID)
                for piece in res.iter_bytes(CHUNK):
                    with self.cv:
                        if self.closed or not self.valid():
                            return
                        n, inside = divmod(offset, BLOCK)
                        if gen != self.generation and not any(k in self.waiting for k in blocks):
                            if inside:
                                self._drop(n)
                            return
                        if len(piece) > end - offset + 1 or not self._room(len(piece)):
                            raise ValueError(quark.INVALID)
                        self.data.setdefault(n, bytearray()).extend(piece[: BLOCK - inside])
                        if len(piece) > BLOCK - inside:
                            self.data.setdefault(n + 1, bytearray()).extend(piece[BLOCK - inside :])
                        offset += len(piece)
                        self.allocated += len(piece)
                        self.cv.notify_all()
                if offset == end + 1:
                    return
            except (httpx.HTTPError, OSError):
                if attempt or offset > end:
                    raise
            finally:
                res.close()
        raise ValueError(quark.NETWORK_ERROR)

    def _read(self, pos, end, request):
        n, index = divmod(pos, BLOCK)
        with self.cv:
            if self.closed or not self.valid():
                return None
            # WebKit may continue draining its current HTTP request even when
            # paused. A read is activity but does not re-enable speculation.
            self.expires = time.monotonic() + IDLE
            self._start()
            self.waiting[n] = self.waiting.get(n, 0) + 1
            self.cv.notify_all()
            try:
                ok = self.cv.wait_for(
                    lambda: self.closed or n in self.failed or len(self.data.get(n, b"")) > index,
                    timeout=25,
                )
                if self.closed or not self.valid():
                    return None
                if not ok or n in self.failed:
                    raise ValueError(quark.NETWORK_ERROR)
                block = self.data[n]
                self.data.move_to_end(n)
                data = bytes(memoryview(block)[index : index + min(2 * CHUNK, end + 1 - pos)])
                # A cancelled range may complete just after a distant seek.
                # Late delivery must not move the lookahead back to that range.
                if request >= self.latest_read or abs(self.cursor - pos) < FETCH:
                    self.cursor = pos + len(data)
                    self.latest_read = max(request, self.latest_read)
                return data
            finally:
                self.waiting[n] -= 1
                if not self.waiting[n]:
                    del self.waiting[n]

    def progressive(self, byte_range):
        if not byte_range or self.closed or self.unsupported:
            return None
        self._probe()
        span = interval(byte_range, self.size)
        if not span or self.closed or not self.valid():
            return None
        start, end = span
        # A bounded local response can finish cleanly before a long pause.
        # The player can request the next interval via the same local handle.
        end = min(end, start + 4 * FETCH - 1)
        hdr = headers(start, end, self.size)
        if end < len(self.first):
            return Response(
                self.first[start : end + 1], status_code=206, media_type=self.source.mime, headers=hdr
            )
        with self.cv:
            self.request += 1
            request = self.request
            self.latest_read = request
        first = self._read(start, end, request)
        if first is None:
            return None

        def chunks():
            pos = start
            piece = first
            try:
                while piece and self.valid() and not self.closed:
                    yield piece
                    pos += len(piece)
                    if pos > end:
                        return
                    piece = self._read(pos, end, request)
            except ValueError:
                # The player will request the interrupted range again. Do not
                # combine it with data bearing a different validator.
                return

        return StreamingResponse(chunks(), status_code=206, media_type=self.source.mime, headers=hdr)
