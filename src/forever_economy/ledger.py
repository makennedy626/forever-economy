"""Consolidated FIFO for observed purchases and sales, scoped to TSM realm and variant."""

import sqlite3
from collections import Counter, defaultdict, deque
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from typing import Any


def roi_percent(profit: int | None, cost: int) -> str | None:
    if profit is None or cost == 0:
        return None
    with localcontext(Context(prec=60, rounding=ROUND_HALF_EVEN)):
        return str((Decimal(profit) * 100 / Decimal(cost)).quantize(Decimal("0.01")))


def match_sale(e: Any, lots: deque[list[int]], method: str) -> tuple[dict[str, Any], int]:
    remaining = e["units"]
    cost = age_seconds = 0
    while remaining and lots:
        lot = lots[0] if method == "fifo" else lots[-1]
        n = min(remaining, lot[0])
        cost += n * lot[1]
        age_seconds += n * (e["epoch"] - lot[2])
        remaining -= n
        lot[0] -= n
        if not lot[0]:
            if method == "fifo":
                lots.popleft()
            else:
                lots.pop()
    proceeds = e["units"] * e["amount"]
    profit = proceeds - cost if not remaining and e["source"] in ("Vendor", "Auction") else None
    return {
        "scope": e["scope"],
        "item": e["item"],
        "source": e["source"],
        "epoch": e["epoch"],
        "units": e["units"],
        "unit_copper": e["amount"],
        "recorded_proceeds": proceeds,
        "unmatched_units": remaining,
        "matched_basis": cost,
        "profit": profit,
        "roi_percent": roi_percent(profit, cost),
    }, age_seconds


def ledger(db: sqlite3.Connection) -> dict[str, Any]:
    # max occurrences per export, implemented by selecting distinct fingerprint/ordinal.
    events = db.execute("""
        SELECT s.scope,e.fingerprint,e.occurrence,e.kind,e.epoch,e.item,e.stack,e.units,
            e.amount,e.player,e.other,e.source,group_concat(s.import_hash) as hashes
        FROM events e JOIN snapshots s ON s.id=e.snapshot
        GROUP BY e.fingerprint,e.occurrence
        ORDER BY e.epoch,e.kind DESC,e.fingerprint,e.occurrence
    """).fetchall()
    lots: dict[tuple[str, str], deque[list[int]]] = defaultdict(deque)
    transfers: dict[tuple[str, str, str, int], dict[str, deque[int]]] = {}
    tables: dict[str, set[str]] = defaultdict(set)
    for scope, dataset in db.execute(
        "SELECT DISTINCT scope,dataset FROM snapshots WHERE dataset LIKE 'TSM %'"
    ):
        tables[scope].add(dataset.removeprefix("TSM "))

    def covered(kind: str) -> bool:
        return bool(tables) and all(kind in kinds for kinds in tables.values())

    sales = []
    entries = []
    cash: Counter[str] = Counter()
    kinds: Counter[str] = Counter()
    internal = pairs = 0
    for e in events:
        kind = e["kind"]
        entries.append(
            {
                k: e[k]
                for k in (
                    "scope",
                    "kind",
                    "epoch",
                    "item",
                    "stack",
                    "units",
                    "amount",
                    "source",
                    "fingerprint",
                    "occurrence",
                )
            }
            | {"imports": sorted(e["hashes"].split(","))}
        )
        kinds[kind] += 1
        key = (e["scope"], e["item"])
        if kind == "Buys":
            lots[key].append([e["units"], e["amount"], e["epoch"]])
        elif kind == "Sales":
            sale, _ = match_sale(e, lots[key], "fifo")
            sales.append(sale)
        elif kind in ("Income", "Expense"):
            if e["source"] == "Money Transfer":
                sender, recipient = (
                    (e["player"], e["other"]) if kind == "Expense" else (e["other"], e["player"])
                )
                transfer_key = (e["scope"], sender, recipient, e["amount"])
                legs = transfers.setdefault(transfer_key, {"Income": deque(), "Expense": deque()})
                opposite = legs["Income" if kind == "Expense" else "Expense"]
                # Both sides must appear as the recording character on their corresponding leg.
                while opposite and e["epoch"] - opposite[0] > 300:
                    opposite.popleft()
                    cash["unmatched_transfer_legs"] += 1
                if opposite:
                    opposite.popleft()
                    internal += e["amount"]
                    pairs += 1
                else:
                    legs[kind].append(e["epoch"])
            elif kind == "Expense" and e["source"] == "Postage":
                cash["postage"] += e["amount"]
            else:
                cash[kind.lower()] += e["amount"]
    cash["unmatched_transfer_legs"] += sum(
        len(q) for legs in transfers.values() for q in legs.values()
    )
    return {
        "event_counts": {k: kinds[k] for k in sorted(set().union(*tables.values()))},
        "coverage": {scope: sorted(kinds) for scope, kinds in sorted(tables.items())},
        "entries": entries,
        "sales": sales,
        "internal_amount": internal,
        "transfer_pairs": pairs,
        "unmatched_transfer_legs": cash["unmatched_transfer_legs"],
        "postage": cash["postage"] if covered("Expense") else None,
        "other_income": cash["income"] if covered("Income") else None,
        "other_expense": cash["expense"] if covered("Expense") else None,
        "matched_vendor_profit": sum(
            s["profit"] for s in sales if s["profit"] is not None and s["source"] == "Vendor"
        ),
        "proceeds_with_unknown_basis": sum(s["unmatched_units"] * s["unit_copper"] for s in sales),
    }
