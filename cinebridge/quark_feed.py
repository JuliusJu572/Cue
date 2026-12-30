"""Small, encrypted search projections for the channel history.

A page covers 64 public post numbers. Keep only search keys and shared packed
pages in RAM. Decode full pages for hits, never for an idle status check.
"""

import hashlib
import json
import sys
import zlib
from functools import lru_cache, partial
from typing import Callable, NamedTuple

from cryptography.fernet import InvalidToken


def trim_pages():
    """Return free arenas after a large search on glibc-based hosts.

    Long-lived containers can otherwise keep the entire peak of a search
    resident even when all messages have been discarded. Optional on musl.
    """
    if sys.platform == "linux":
        try:
            import ctypes

            ctypes.CDLL(None).malloc_trim(ctypes.c_size_t(0))
        except (ImportError, AttributeError, OSError):
            pass


class Message(NamedTuple):
    number: int
    day: str
    terms: str
    refs: str
    page: Callable

    def full(self):
        return self.page()[self.number]


def _pack(rows):
    return zlib.compress(json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode(), 3)


def _unpack(packed):
    try:
        return {row["id"]: row for row in json.loads(zlib.decompress(packed))}
    except (ValueError, KeyError, TypeError, zlib.error):
        raise ValueError("本机频道索引不可用，请重新添加频道") from None


class Pages:
    def __init__(self, store, normalize):
        self.cipher = store.cipher
        self.normalize = normalize
        self.unpack = lru_cache(maxsize=6)(_unpack)

    def fields(self, row):
        # A space cannot occur in a normalized term. A match cannot cross
        # between the title and body, even for multi-word or CJK queries.
        title = self.normalize(row["title"])
        body = self.normalize(row["text"] + " " + row["day"])
        refs = " ".join(link["ref"] for link in row["links"])
        return row["id"], row["day"], title + " " + body, refs

    def transient(self, row):
        return Message(*self.fields(row), lambda: {row["id"]: row})

    def _projection(self, packed, fields):
        # Bind this disposable index to the corresponding source page. Older
        # Cue versions replace rows without a projection, triggering a rebuild.
        return self.cipher.encrypt(b"v1" + hashlib.sha256(packed).digest() + _pack(fields))

    def write(self, rows, posts):
        packed = _pack(rows)
        page = partial(self.unpack, packed)
        fields = [self.fields(row) for row in rows]
        for info in fields:
            posts[info[0]] = Message(*info, page)
        return self.cipher.encrypt(packed), self._projection(packed, fields)

    def read(self, value, projection, posts):
        packed = self.cipher.decrypt(value)
        page = partial(self.unpack, packed)
        fields = None
        if projection:
            try:
                data = self.cipher.decrypt(projection)
                if data[:34] == b"v1" + hashlib.sha256(packed).digest():
                    fields = json.loads(zlib.decompress(data[34:]))
            except (InvalidToken, ValueError, zlib.error):
                pass  # Derived data can be rebuilt from the authenticated originals.
        if fields is None:
            fields = [self.fields(row) for row in page().values()]
            replacement = self._projection(packed, fields)
        else:
            replacement = None
        for info in fields:
            posts[info[0]] = Message(*info, page)
        return replacement
