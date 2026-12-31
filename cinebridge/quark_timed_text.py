"""Read clear MP4 tx3g Chinese/English cues from bytes already in the playback window.

This lets WebKit display two original languages simultaneously. Only a regular
sample table and a single, normal-rate edit (optionally with a lead-in) are
supported. Other tracks stay available through the browser's native controls.
"""

import struct
from bisect import bisect_left
from itertools import islice

MAX_INDEX = 16 * 1024 * 1024
MAX_SAMPLES = 30000
INVALID = (ValueError, IndexError, struct.error, ZeroDivisionError)


def _u32(buf, offset):
    return struct.unpack_from(">I", buf, offset)[0]


def _boxes(buf):
    at = 0
    for _ in range(256):
        if at + 8 > len(buf):
            return
        n, kind = struct.unpack_from(">I4s", buf, at)
        if n < 8 or at + n > len(buf):
            raise ValueError
        yield kind, buf[at + 8 : at + n]
        at += n


def _box(buf, kind):
    return next((v for k, v in _boxes(buf) if k == kind), b"")


def _rows(table, fmt):
    n = _u32(table, 4)
    if n > MAX_SAMPLES or len(table) != 8 + n * struct.calcsize(fmt):
        raise ValueError
    return struct.iter_unpack(fmt, table[8:])


def _timebase(header):
    if header[0] not in (0, 1):
        raise ValueError
    return _u32(header, 20 if header[0] else 12)


def _start(track, scale, clock):
    table = _box(_box(track, b"edts"), b"elst")
    if not table:
        return 0
    if _u32(table, 4) not in (1, 2):
        raise ValueError
    rows = list(_rows(table, ">QqI" if table[0] else ">IiI"))
    lead = 0
    if len(rows) == 2:
        duration, offset, speed = rows[0]
        if offset != -1 or speed != 65536:
            raise ValueError
        lead = duration / clock
    _, offset, speed = rows[-1]
    if speed != 65536 or offset < 0:
        raise ValueError
    return lead - offset / scale


def _samples(table, scale, first):
    stsz = _box(table, b"stsz")
    uniform, count = struct.unpack_from(">II", stsz, 4)
    if not 0 < count <= MAX_SAMPLES or (not uniform and len(stsz) != 12 + 4 * count):
        raise ValueError
    runs = _rows(_box(table, b"stts"), ">II")
    durations = (duration for n, duration in runs for _ in range(n))
    sizes = _rows(_box(table, b"stsc"), ">III")
    changes = next(sizes, None)
    offsets = _box(table, b"stco")
    chunks = _rows(offsets, ">I") if offsets else _rows(_box(table, b"co64"), ">Q")
    samples = []
    portion = t = i = 0
    for n, (offset,) in enumerate(chunks, 1):
        if changes and n == changes[0]:
            _, portion, description = changes
            if description != 1 or not portion or portion > count - i:
                raise ValueError
            changes = next(sizes, None)
        if not portion:
            raise ValueError
        for _ in range(portion):
            duration = next(durations, None)
            if duration is None or i >= count:
                raise ValueError
            length = uniform or _u32(stsz, 12 + 4 * i)
            if duration and 2 < length <= 8192:
                samples.append(
                    (round(first + t / scale, 3), round(first + (t + duration) / scale, 3), offset, length)
                )
            t += duration
            offset += length
            i += 1
    if i != count or next(durations, None) is not None:
        raise ValueError
    return samples


def _index(moov):
    tracks = {}
    clock = _timebase(_box(moov, b"mvhd"))
    remaining = 4 * MAX_SAMPLES
    for kind, tr in _boxes(moov):
        if kind != b"trak":
            continue
        try:
            md = _box(tr, b"mdia")
            if _box(md, b"hdlr")[8:12] not in (b"sbtl", b"subt", b"text"):
                continue
            hd = _box(md, b"mdhd")
            lang = struct.unpack_from(">H", hd, 32 if hd[0] else 20)[0]
            iso = "".join(chr(96 + ((lang >> shift) & 31)) for shift in (10, 5, 0))
            code = {"chi": "zh", "zho": "zh", "eng": "en"}.get(iso)
            if not code:
                continue
            table = _box(_box(md, b"minf"), b"stbl")
            if _box(table, b"stsd")[12:16] != b"tx3g" or _box(table, b"ctts"):
                continue
            count = _u32(_box(table, b"stsz"), 8)
            if count > remaining:
                continue
            remaining -= count
            scale = _timebase(hd)
            samples = _samples(table, scale, _start(tr, scale, clock))
            # Prefer a complete dialogue stream over a short forced-signs track.
            if len(samples) > len(tracks.get(code, ())):
                tracks[code] = samples
        except INVALID:
            continue
    return tracks


def _movie(read):
    at = 0
    for _ in range(16):
        header = read(at, 16)
        if not header:
            return None
        length, kind = struct.unpack_from(">I4s", header)
        skip = 8
        if length == 1:
            length = struct.unpack_from(">Q", header, 8)[0]
            skip = 16
        if length < skip:
            raise ValueError
        if kind == b"moov":
            if length > MAX_INDEX:
                raise ValueError
            return at + skip, at + length
        at += length
    raise ValueError


def index(read):
    """None means the regular player has not read this part of the file yet."""
    try:
        bounds = _movie(read)
        if not bounds:
            return None
        start, end = bounds
        body = read(start, end - start)
        return None if not body else _index(memoryview(body))
    except INVALID:
        return {}


def languages(read, duration):
    """Probe metadata only. Skip large video/audio sample tables by box size.

    A preview can list just the first few languages even with dozens of tracks.
    Ignore short signs-only tracks when deciding to switch to a different file.
    """
    try:
        start, end = _movie(read) or (0, 0)
        header = b""
        for _ in range(16):
            if start + 8 > end:
                break
            if end - start <= 1280 * 1024:
                tracks = _index(memoryview(header + read(start, end - start)))
                minimum = max(2, min(100, int(duration / 60)))
                return {code for code, rows in tracks.items() if len(rows) >= minimum}
            size, kind = struct.unpack(">I4s", read(start, 8))
            if size < 8 or start + size > end:
                break
            if kind == b"mvhd" and size <= 1024:
                header = read(start, size)
            start += size
    except INVALID:
        pass
    return set()


def cues(tracks, read, position, ahead=120):
    """Return a small, overlapping interval. Never issue a network request here."""
    result = {}
    for code, samples in tracks.items():
        rows = []
        start = bisect_left(samples, position - 20, key=lambda s: s[1])
        budget = 64 * 1024
        for a, b, offset, length in islice(samples, start, start + 512):
            if a > position + ahead or budget < length:
                break
            payload = read(offset, length)
            if not payload:
                continue
            n = int.from_bytes(payload[:2], "big")
            if not 0 < n <= length - 2:
                continue
            raw = payload[2 : 2 + n]
            try:
                text = raw.decode("utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")
            except UnicodeError:
                continue
            if text.strip() and "\0" not in text:
                rows.append([a, b, text])
                budget -= length
        result[code] = rows
    return result
