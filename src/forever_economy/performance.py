"""Period trading performance with observed lot basis and explicit manual time."""

import sqlite3
from collections import Counter, defaultdict, deque
from fractions import Fraction
from typing import Any

from .fields import epoch_seconds, integer
from .ledger import ledger, match_sale
from .lua import DataError

ACTIVITIES = ("auction", "vendor", "craft", "disenchant", "mail", "travel", "review")


def record_activity(db: sqlite3.Connection, start: int, minutes: int, category: str) -> str:
    epoch_seconds(start, "activity start")
    integer(minutes, "active minutes", 1)
    finish = epoch_seconds(start + 60 * minutes, "activity end")
    if category not in ACTIVITIES:
        raise DataError("unknown economic activity")
    with db:
        db.execute("BEGIN IMMEDIATE")
        overlap = db.execute(
            "SELECT start,finish,category FROM activity WHERE start<? AND finish>?", (finish, start)
        ).fetchone()
        if overlap:
            if tuple(overlap) == (start, finish, category):
                return "already recorded"
            raise DataError("activity overlaps an existing session")
        db.execute("INSERT INTO activity VALUES(?,?,?)", (start, finish, category))
    return "recorded"


def performance(db: sqlite3.Connection, start: int, end: int, method: str) -> dict[str, Any]:
    epoch_seconds(start, "period start")
    epoch_seconds(end, "period end")
    if start >= end or method not in ("fifo", "lifo"):
        raise DataError("require a positive period and fifo or lifo basis")
    evidence = ledger(db)
    lots: dict[tuple[str, str], deque[list[int]]] = defaultdict(deque)
    open_cost = cost_area = hold_seconds = matched_units = matched_cost = 0
    previous = start
    sales = []
    sources = set()
    costs: Counter[str] = Counter()
    for entry in evidence["entries"]:
        epoch = entry["epoch"]
        if epoch >= end:
            break
        sources.update(entry["imports"])
        if epoch >= start:
            cost_area += open_cost * (epoch - previous)
            previous = epoch
        key = (entry["scope"], entry["item"])
        if entry["kind"] == "Buys":
            lots[key].append([entry["units"], entry["amount"], epoch])
            open_cost += entry["units"] * entry["amount"]
        elif entry["kind"] == "Sales":
            sale, age = match_sale(entry, lots[key], method)
            open_cost -= sale["matched_basis"]
            if epoch >= start:
                sales.append(sale)
                hold_seconds += age
                matched_units += sale["units"] - sale["unmatched_units"]
                matched_cost += sale["matched_basis"]
        elif epoch >= start and entry["kind"] == "Expense" and entry["source"] != "Money Transfer":
            costs[entry["source"]] += entry["amount"]
    cost_area += open_cost * (end - previous)
    active: Counter[str] = Counter()
    for a, b, category in db.execute(
        "SELECT start,finish,category FROM activity WHERE start<? AND finish>? ORDER BY start",
        (end, start),
    ):
        active[category] += min(end, b) - max(start, a)
    seconds = sum(active.values())
    known = [s["profit"] for s in sales if s["profit"] is not None]
    kinds = list(evidence["coverage"].values())
    trade_coverage = bool(kinds) and all({"Buys", "Sales"}.issubset(k) for k in kinds)
    expense_coverage = bool(kinds) and all("Expense" in k for k in kinds)
    pnl = sum(known) if trade_coverage else None
    return {
        "start": start,
        "end_exclusive": end,
        "basis": method,
        "coverage": evidence["coverage"],
        "source_hashes": sorted(sources),
        "sales": sales,
        "sale_count": len(sales),
        "sales_without_verified_profit": sum(s["profit"] is None for s in sales),
        "verified_trade_profit": pnl,
        "realized_losses": sum(-p for p in known if p < 0) if trade_coverage else None,
        "purchase_basis_still_open": open_cost if trade_coverage else None,
        "matched_units_sold": matched_units,
        "mean_days_to_sale": str(Fraction(hold_seconds, matched_units * 86400))
        if matched_units
        else None,
        "turnover": str(Fraction(matched_cost * (end - start), cost_area))
        if trade_coverage and cost_area
        else None,
        "operating_expenses": dict(sorted(costs.items())) if expense_coverage else None,
        "verified_profit_after_postage": pnl - costs["Postage"]
        if pnl is not None and expense_coverage
        else None,
        "active_seconds": seconds if seconds else None,
        "activity_seconds": dict(sorted(active.items())),
        "verified_trade_copper_per_active_minute": str(Fraction(pnl * 60, seconds))
        if seconds and pnl is not None
        else None,
    }
