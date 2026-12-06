"""Scoped observations and conditional proceeds for a manual sale."""

import json
import re
import sqlite3
from typing import Any

from .lua import DataError
from .public_prices import CREDIT

BASE_ITEM = re.compile(r"i:([1-9][0-9]{0,17})")


def market_snapshot(
    db: sqlite3.Connection, dataset: str, scope: str, as_of: int, age: int
) -> sqlite3.Row:
    # Prefer native AppData for equal scan times. It can also identify variants.
    public = "Public " + dataset if dataset.startswith("AUCTIONDB_") else dataset
    found = db.execute(
        """SELECT id,import_hash,epoch,dataset FROM snapshots
           WHERE dataset IN (?,?) AND scope=? AND epoch=(
               SELECT max(epoch) FROM snapshots WHERE dataset IN (?,?) AND scope=? AND epoch<=?)
           ORDER BY dataset,import_hash""",
        (dataset, public, scope, dataset, public, scope, as_of),
    ).fetchall()
    if found and found[0]["dataset"] == dataset:
        found = [r for r in found if r["dataset"] == dataset]
    if len(found) != 1 or as_of - found[0]["epoch"] > age:
        raise DataError(f"{dataset} / {scope}: missing, expired or ambiguous evidence")
    return found[0]


def price_source(row: sqlite3.Row, scope: str) -> dict[str, Any]:
    evidence = {"hash": row["import_hash"], "scope": scope, "epoch": row["epoch"]}
    if row["dataset"].startswith("Public "):
        evidence.update(dataset=row["dataset"], credit=CREDIT)
    return evidence


def sale_terms(
    db: sqlite3.Connection,
    snapshots: dict[str, int],
    limits: dict[str, int],
    m: sqlite3.Row | None,
    item: str,
    qty: int,
) -> dict[str, Any] | None:
    base = BASE_ITEM.fullmatch(item)
    if (
        not base
        or not m
        or m["bind_on_pickup"] != 0
        or not m["max_stack"]
        or m["class_id"] not in (0, 1, 3, 5, 7, 9, 15)
    ):
        return None
    scan = snapshots.get("Journal scan")
    row = db.execute(
        "SELECT issue,ladder FROM scan_items WHERE snapshot=? AND item=?", (scan, int(base[1]))
    ).fetchone()
    if not row or row["issue"] or not row["ladder"]:
        return None
    ladder = json.loads(row["ladder"])
    if not ladder:
        return None
    anchors = [max(0, ladder[0][0] - 1)]
    for dataset, metric in (
        ("AUCTIONDB_NON_COMMODITY_DATA", "marketValueRecent"),
        ("AUCTIONDB_NON_COMMODITY_SCAN_STAT", "marketValue"),
        ("AUCTIONDB_NON_COMMODITY_HISTORICAL", "historical"),
    ):
        p = db.execute(
            "SELECT value FROM prices WHERE snapshot=? AND item=? AND metric=?",
            (snapshots.get(dataset), item, metric),
        ).fetchone()
        if not p or not p[0]:
            return None
        anchors.append(p[0])
    unit = min(anchors)
    gross = unit * qty
    full, rem = divmod(qty, m["max_stack"])
    lots = full + bool(rem)

    def fee(units: int) -> int:
        return (unit * units * limits["commission_bps"] + 9999) // 10000

    commission = full * fee(m["max_stack"]) + fee(rem)
    deposit = lots * limits["deposit_per_lot"]
    lost = deposit * limits["lost_posts"]
    return {
        "unit_target": unit,
        "gross": gross,
        "commission": commission,
        "lost_deposits": lost,
        "returned_deposits": deposit,
        "net": gross - commission - lost,
    }


def plain_variant(link: str | None, item: int) -> bool:
    """Allow display level and specialization fields on an otherwise unmodified base link."""
    if not link:
        return False
    parts = link.split(":")
    return parts[:2] == ["item", str(item)] and all(
        v in ("", "0") or index in (9, 10) and v.isascii() and v.isdigit()
        for index, v in enumerate(parts[2:], 2)
    )


def local_evidence(
    db: sqlite3.Connection, policy: dict[str, Any], limits: dict[str, int], as_of: int
) -> tuple[dict[str, int], dict[str, dict[str, Any]], dict[str, str]]:
    sources: dict[str, dict[str, Any]] = {}
    snapshots = {}
    issues = {}
    for ds, scope, age in (
        ("Journal tracking", policy["scope"], limits["scan_max_age"]),
        ("Journal scan", policy["scope"], limits["scan_max_age"]),
        ("AUCTIONDB_NON_COMMODITY_DATA", policy["local_scope"], limits["local_max_age"]),
        ("AUCTIONDB_NON_COMMODITY_SCAN_STAT", policy["local_scope"], limits["local_max_age"]),
        ("AUCTIONDB_NON_COMMODITY_HISTORICAL", policy["local_scope"], limits["history_max_age"]),
    ):
        try:
            s = market_snapshot(db, ds, scope, as_of, age)
            snapshots[ds] = s["id"]
            sources[ds] = {
                **price_source(s, scope),
                "expires_at": s["epoch"] + age,
            }
        except DataError as exc:
            issues[ds] = str(exc)

    return snapshots, sources, issues
