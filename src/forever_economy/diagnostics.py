"""Diagnostic observations; neither history nor a saved scan is an executable quote."""

import json
import sqlite3
from collections import Counter
from typing import Any

from .fields import array, epoch_seconds, integer, table, text
from .lots import parse_lots, store_lots
from .lua import MAX_NODES, DataError
from .storage import snapshot


class Cbor:
    """The observed CBOR subset: integers, bytes, booleans, empty arrays and definite maps."""

    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0
        self.nodes = 0

    def read(self, count: int) -> bytes:
        if self.pos + count > len(self.data):
            raise DataError(f"CBOR byte {self.pos}: truncated value")
        start = self.pos
        self.pos += count
        return self.data[start : self.pos]

    def value(self, depth: int = 0) -> Any:
        self.nodes += 1
        if depth > 12 or self.nodes > MAX_NODES:
            raise DataError("CBOR complexity limit")
        major, arg = divmod(self.read(1)[0], 32)
        if major == 7:
            if arg in (20, 21):
                return arg == 21
            raise DataError("unsupported CBOR simple or float value")
        if 24 <= arg <= 27:
            arg = int.from_bytes(self.read(1 << (arg - 24)))
        elif arg >= 28:
            raise DataError(f"CBOR byte {self.pos}: unsupported length")
        if major == 0:
            return arg
        if major == 2:
            return self.read(arg)
        if major == 4 and arg == 0:
            return []
        if major != 5 or arg > 250000:
            raise DataError(f"CBOR byte {self.pos}: unsupported type {major} or map length")
        result = {}
        for _ in range(arg):
            key = self.value(depth + 1)
            if not isinstance(key, bytes) or key in result:
                raise DataError(f"CBOR byte {self.pos}: invalid or duplicate map key")
            result[key] = self.value(depth + 1)
        return result


def auctionator(db: sqlite3.Connection, digest: str, root: dict[Any, Any]) -> None:
    price_db = table(root[b"AUCTIONATOR_PRICE_DATABASE"], "price database")
    if price_db.get(b"__dbversion") != 8:
        raise DataError("unsupported Auctionator database version")
    config = root[b"AUCTIONATOR_SAVEDVARS"]
    for scope, realm in price_db.items():
        if scope == b"__dbversion":
            continue
        realm = table(realm, "realm")
        if realm.get(b"serialized") is not True:
            raise DataError("unsupported Auctionator realm encoding")
        chunks = array({k: v for k, v in realm.items() if k != b"serialized"}, "CBOR chunks")
        keys: set[bytes] = set()
        shapes: Counter[str] = Counter()
        rod = {}
        for chunk in chunks:
            if not isinstance(chunk, bytes):
                raise DataError("invalid Auctionator chunk")
            decoder = Cbor(chunk)
            entries = table(decoder.value(), "CBOR chunk")
            if decoder.pos != len(chunk) or keys.intersection(entries):
                raise DataError("trailing CBOR or duplicate item across chunks")
            keys.update(entries)
            for key, entry in entries.items():
                if key == b"suffixes" and type(entry) is bool:
                    continue
                if key == b"version" and type(entry) is int:
                    continue
                fields = table(entry, "history record")
                shapes.update(["/".join(sorted(text(k, "history field") for k in fields))])
                for label, value in fields.items():
                    if label in (b"a", b"h", b"l"):
                        if value == []:
                            continue
                        for day, observation in table(value, "day series").items():
                            if not day.isdigit():
                                raise DataError("invalid history day key")
                            integer(observation, "history observation")
                    elif label == b"m":
                        integer(value, "history m")
                if key == b"6217":
                    rod = {
                        text(k, "field"): (
                            {text(day, "day"): v for day, v in val.items()}
                            if isinstance(val, dict)
                            else val
                        )
                        for k, val in fields.items()
                    }
        snapshot(
            db,
            digest,
            "Auctionator history",
            text(scope, "realm"),
            integer(config[b"TimeOfLastReplicateScan"], "replicate scan"),
            sum(shapes.values()),
            {
                "chunks": len(chunks),
                "variant_keys": sum(k.startswith(b"gr:") for k in keys),
                "browse_epoch": epoch_seconds(config[b"TimeOfLastBrowseScan"], "browse scan")
                if b"TimeOfLastBrowseScan" in config
                else None,
                "record_shapes": dict(shapes),
                "rod_history": rod,
            },
        )


def check_ladder(values: list[Any], quantity: int) -> tuple[list[list[int]], str | None]:
    if len(values) % 2:
        return [], "unpaired ladder entry"
    pairs = [
        [integer(p, "ladder price"), integer(q, "ladder units", 1)]
        for p, q in zip(values[::2], values[1::2], strict=True)
    ]
    if sum(q for _, q in pairs) != quantity:
        return pairs, "quantity mismatch"
    if any(a[0] > b[0] for a, b in zip(pairs, pairs[1:], strict=False)):
        return pairs, "unordered ladder"
    return pairs, None


def journal(db: sqlite3.Connection, digest: str, root: dict[Any, Any]) -> None:
    for scope, track in table(root.get(b"track", {}), "track").items():
        book = parse_lots(track)
        sid = snapshot(
            db,
            digest,
            "Journal tracking",
            text(scope, "scope"),
            integer(track[b"time"], "time"),
            book.signatures,
            {"represented_listings": sum(book.offers.values()), "version": 3},
        )
        store_lots(db, sid, book)
    for scope, scan in table(root.get(b"scans", {}), "scans").items():
        items = table(scan[b"items"], "scan items")
        sid = snapshot(
            db,
            digest,
            "Journal scan",
            text(scope, "scope"),
            integer(scan[b"time"], "time"),
            len(items),
            {"declared_unique": scan.get(b"unique"), "declared_total": scan.get(b"total")},
        )
        for item, entry in items.items():
            quantity = integer(entry[b"quantity"], "quantity")
            pairs = issue = None
            if b"ladder" in entry:
                levels, issue = check_ladder(array(entry[b"ladder"], "ladder"), quantity)
                pairs = json.dumps(levels)
            db.execute(
                "INSERT INTO scan_items VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    sid,
                    integer(item, "item", 1),
                    integer(entry[b"minUnit"], "minUnit") if b"minUnit" in entry else None,
                    integer(entry[b"avgUnit"], "avgUnit") if b"avgUnit" in entry else None,
                    integer(entry[b"median"], "median") if b"median" in entry else None,
                    quantity,
                    integer(entry[b"listings"], "listings"),
                    pairs,
                    issue,
                ),
            )
