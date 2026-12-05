import csv
import hashlib
import io
import json
import re
import sqlite3
from collections import Counter
from typing import Any

from .appdata import ITEM
from .fields import epoch_seconds, integer, text
from .lua import DataError
from .storage import snapshot

TRADE = "itemString stackSize quantity price otherPlayer player time source"
CASH = "type amount otherPlayer player time"
UNSOLD = "itemString stackSize quantity player time"
HEADERS = {
    "Buys": TRADE,
    "Sales": TRADE,
    "Income": CASH,
    "Expense": CASH,
    "Expired": UNSOLD,
    "Cancelled": UNSOLD,
}


def number(row: dict[str, str], key: str, minimum: int = 0) -> int:
    value = row[key]
    if not re.fullmatch(r"[0-9]{1,19}", value):
        raise DataError(f"invalid {key}")
    return integer(int(value), key, minimum)


def ingest(db: sqlite3.Connection, digest: str, root: dict[Any, Any]) -> None:
    for key, raw in root.items():
        if not isinstance(key, bytes):
            continue
        match = re.fullmatch(rb"r@([^@]+)@internalData@csv(\w+)", key)
        if not match:
            continue
        scope, kind = text(match[1], "realm"), text(match[2], "CSV kind")
        if kind not in HEADERS:
            raise DataError(f"unsupported accounting table {kind}")
        reader = csv.reader(io.StringIO(text(raw, kind), newline=""), strict=True)
        header = next(reader, [])
        if len(set(header)) != len(header) or not set(HEADERS[kind].split()).issubset(header):
            raise DataError(f"{kind}: invalid CSV header")
        rows = []
        occurrences: Counter[str] = Counter()
        for cells in reader:
            if len(cells) != len(header):
                raise DataError(f"{kind} line {reader.line_num}: wrong CSV width")
            row = dict(zip(header, cells, strict=True))
            epoch = epoch_seconds(number(row, "time"), "time")
            item = row.get("itemString")
            units = stack = amount = None
            if item is not None:
                if not ITEM.fullmatch(item):
                    raise DataError(f"{kind}: invalid itemString")
                units = number(row, "quantity", 1)
                stack = number(row, "stackSize", 1)
                if stack > units or units % stack:
                    raise DataError(f"{kind}: quantity inconsistent with stackSize")
            if "price" in row:
                amount = number(row, "price")
            elif "amount" in row:
                amount = number(row, "amount")
            required = {k: row[k] for k in HEADERS[kind].split()}
            fingerprint = hashlib.sha256(
                json.dumps([scope, kind, required], sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
            occurrences[fingerprint] += 1
            rows.append(
                (
                    fingerprint,
                    occurrences[fingerprint],
                    kind,
                    epoch,
                    item,
                    stack,
                    units,
                    amount,
                    row["player"],
                    row.get("otherPlayer"),
                    row.get("source", row.get("type")),
                )
            )
        # Transaction times identify events. A CSV has no snapshot/export timestamp.
        sid = snapshot(db, digest, "TSM " + kind, scope, None, len(rows))
        db.executemany(
            "INSERT INTO events VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", ((sid, *row) for row in rows)
        )
