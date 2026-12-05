"""Read the version-20 TSM client item cache. Keep decode failures local to metadata."""

import base64
import binascii
import io
import re
import sqlite3
import zlib
from collections.abc import Iterator
from typing import Any

from .appdata import ITEM
from .fields import table, text
from .lua import DataError

MAX_DECODED = 16 * 1024 * 1024
MAX_ROWS = 100_000
VERSION = re.compile(r"20,([A-Za-z]{4}),(1\.60\.\d+),(\d{1,9})")
# Signed fields in serialized order following the item string and display name.
WIDTHS = (12, 12, 12, 30, 6, 30, 6, 6, 6, 6, 6, 6, 6)


def _inflate(encoded: bytes) -> bytes:
    try:
        compressed = base64.b64decode(encoded, validate=True)
        reader = zlib.decompressobj(-zlib.MAX_WBITS)
        raw = reader.decompress(compressed, MAX_DECODED + 1)
    except (binascii.Error, zlib.error) as exc:
        raise DataError("invalid item cache base64 or deflate stream") from exc
    if len(raw) > MAX_DECODED or not reader.eof or reader.unused_data:
        raise DataError("oversized, truncated or trailing item cache stream")
    return raw


class FlatArray:
    def __init__(self, raw: bytes):
        self.stream = io.BytesIO(raw)

    def read(self, length: int) -> bytes:
        if length > MAX_DECODED:
            raise DataError("item cache value exceeds size limit")
        data = self.stream.read(length)
        if len(data) != length:
            raise DataError(f"truncated item cache at byte {self.stream.tell()}")
        return data

    def header(self, allowed: tuple[int, ...]) -> tuple[int, int]:
        kind, value = divmod(self.read(1)[0], 32)
        if kind not in allowed or value > 27:
            raise DataError(f"unsupported item cache token at byte {self.stream.tell() - 1}")
        if value >= 24:
            value = int.from_bytes(self.read(1 << (value - 24)))
        return kind, value

    def string(self, field: str) -> str:
        _, length = self.header((2,))
        return text(self.read(length), field)

    def number(self, width: int) -> int | None:
        kind, value = self.header((0, 1))
        if kind == 1 and value == 0:
            return None
        if kind != 0 or value >= (1 << width) - 1:
            raise DataError("out-of-range item metadata")
        return value


def decode_rows(encoded: bytes) -> Iterator[tuple[Any, ...]]:
    reader = FlatArray(_inflate(encoded))
    _, fields = reader.header((4,))
    if fields % 15 or fields > MAX_ROWS * 15:
        raise DataError("invalid item cache array length")
    seen = set()
    for _ in range(fields // 15):
        item = reader.string("itemString")
        name = reader.string("item name")
        if not ITEM.fullmatch(item) or item in seen:
            raise DataError("unsupported or duplicate item key in item cache")
        seen.add(item)
        yield (item, name, *(reader.number(width) for width in WIDTHS))
    if reader.stream.read(1):
        raise DataError("trailing CBOR item cache data")


def store_item_cache(db: sqlite3.Connection, digest: str, cache: Any) -> None:
    if cache is None:
        return
    version = ""
    db.execute("SAVEPOINT item_metadata")
    try:
        data = table(cache, "TSMItemInfoDB")
        version = text(data.get(b"versionStr"), "item cache version")
        match = VERSION.fullmatch(version)
        if not match or not isinstance(data.get(b"data"), bytes):
            raise DataError("unsupported version, game version or item cache layout")
        db.execute(
            "INSERT INTO item_caches VALUES(?,?,?,NULL)",
            (digest, version, match[2] + "." + match[3]),
        )
        db.executemany(
            "INSERT INTO item_metadata VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ((digest, *row) for row in decode_rows(data[b"data"])),
        )
    except DataError as exc:
        db.execute("ROLLBACK TO item_metadata")
        db.execute("INSERT INTO item_caches VALUES(?,?,NULL,?)", (digest, version, str(exc)))
    db.execute("RELEASE item_metadata")
