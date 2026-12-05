"""Exact observed stack offers from Crafter's Journal v3 signatures."""

import re
import sqlite3
from collections import Counter
from dataclasses import dataclass
from typing import Any

from .fields import integer
from .lua import DataError

SIGNATURE = re.compile(rb"([0-9]{1,19}):([0-9]{1,19}):([0-9]{1,19}):[^:;=]*=([0-9]{1,12})")


@dataclass
class LotBook:
    signatures: int
    offers: Counter[tuple[int, int, int]]


def parse_lots(track: dict[Any, Any]) -> LotBook:
    if track.get(b"v") != 3:
        raise DataError("unsupported tracking version")
    packed = track.get(b"packed")
    if not isinstance(packed, bytes) or (packed and not packed.startswith(b";")):
        raise DataError("malformed packed tracking data")
    signatures = set()
    offers: Counter[tuple[int, int, int]] = Counter()
    for part in packed.split(b";")[1:]:
        record = SIGNATURE.fullmatch(part)
        sig = part.partition(b"=")[0]
        if not record or sig in signatures:
            raise DataError("malformed or duplicate tracking signature")
        signatures.add(sig)
        item, stack, buyout, buckets = map(int, record.groups())
        for n, field in (
            (item, "item"),
            (stack, "stack"),
            (buyout, "buyout"),
            (buckets, "buckets"),
        ):
            integer(n, field, 1)
        offers[item, stack, buyout] += sum(
            buckets // base % 1000 for base in (1, 1000, 10**6, 10**9)
        )
    return LotBook(len(signatures), offers)


def store_lots(db: sqlite3.Connection, sid: int, book: LotBook) -> None:
    db.executemany(
        "INSERT INTO journal_lots VALUES(?,?,?,?,?)",
        ((sid, *key, count) for key, count in book.offers.items()),
    )


def observed_lots(db: sqlite3.Connection, scope: str, item: int) -> dict[str, Any]:
    """Order by exact cost per unit, even for lots with a fractional unit price."""
    from fractions import Fraction

    integer(item, "item", 1)
    snapshot = db.execute(
        """SELECT id,epoch,import_hash,tied FROM latest WHERE
                          dataset='Journal tracking' AND scope=?""",
        (scope,),
    ).fetchone()
    if snapshot is None:
        raise DataError(f"no Journal tracking snapshot for {scope}")
    offers = [
        dict(row)
        for row in db.execute(
            """SELECT stack,buyout,listings FROM journal_lots
                      WHERE snapshot=? AND item=?""",
            (snapshot["id"], item),
        )
    ]
    offers.sort(key=lambda r: (Fraction(r["buyout"], r["stack"]), r["buyout"], r["stack"]))
    return {
        "scope": scope,
        "item": item,
        "epoch": snapshot["epoch"],
        "import_hash": snapshot["import_hash"],
        "tied_snapshots": snapshot["tied"],
        "lots": offers,
    }
