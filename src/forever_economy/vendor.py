"""Replay observed vendor trades and price exact stacks using integer copper."""

import sqlite3
from collections import Counter
from dataclasses import dataclass
from fractions import Fraction
from typing import Any

from .fields import epoch_seconds, integer
from .ledger import roi_percent
from .lua import DataError


@dataclass(frozen=True)
class VendorMargin:
    cost: int
    proceeds: int
    profit: int
    max_stack_buyout: int
    meets_margin: bool


def vendor_margin(
    stack: int, buyout: int, sell_unit: int, *, reserve_per_unit: int, max_buy_percent: int
) -> VendorMargin:
    """Apply the two client vendorflip limits to a whole purchasable lot."""
    integer(stack, "stack size", 1)
    integer(buyout, "stack buyout", 1)
    integer(sell_unit, "NPC unit payout")
    integer(reserve_per_unit, "minimum unit profit")
    integer(max_buy_percent, "maximum percent of proceeds")
    if max_buy_percent > 100:
        raise ValueError("maximum buy percentage must be within 0–100")
    proceeds = stack * sell_unit
    ceiling = max(0, min(proceeds * max_buy_percent // 100, proceeds - stack * reserve_per_unit))
    return VendorMargin(
        buyout, proceeds, proceeds - buyout, ceiling, buyout <= ceiling and proceeds > buyout
    )


def vendor_plan(
    db: sqlite3.Connection,
    *,
    scope: str,
    owner: str,
    as_of: int,
    budget: int,
    cash_reserve: int,
    exposure_limit: int,
    outstanding: int,
    max_age: int,
    reserve_per_unit: int,
    max_buy_percent: int,
    item: int | None = None,
    inventory_hash: str | None = None,
    cache_hash: str | None = None,
    candidates_only: bool = False,
) -> dict[str, Any]:
    """Allocate once against cash and exposure. Report gross vendor receipts without AH fees."""
    epoch_seconds(as_of, "decision time")
    for value, label in (
        (budget, "budget"),
        (cash_reserve, "cash reserve"),
        (exposure_limit, "exposure limit"),
        (outstanding, "outstanding exposure"),
        (max_age, "maximum scan age"),
        (reserve_per_unit, "minimum profit per unit"),
        (max_buy_percent, "maximum buy percent"),
    ):
        integer(value, label)
    if max_buy_percent > 100:
        raise DataError("maximum buy percent exceeds 100")
    if item is not None:
        integer(item, "item", 1)
    plan: dict[str, Any] = {
        "kind": "vendor",
        "policy_version": 1,
        "scope": scope,
        "owner": owner,
        "as_of": as_of,
        "budget": budget,
        "cash_reserve": cash_reserve,
        "exposure_limit": exposure_limit,
        "outstanding": outstanding,
        "max_age": max_age,
        "min_unit_profit": reserve_per_unit,
        "max_buy_percent": max_buy_percent,
        "fee_copper": 0,
        "cash": None,
        "spend_limit": None,
        "allocated": 0,
        "projected_profit": 0,
        "market_evidence": None,
        "item_evidence": None,
        "inventory_evidence": None,
        "blockers": [],
        "examined_lot_groups": 0,
        "skips": {},
        "queue": [],
        "item_checks": [],
        "recheck": "Confirm this client build, available cash, variant, NPC payout, seller, whole-stack price and quantity in game.",
    }
    snapshots = db.execute(
        """SELECT id,import_hash,epoch FROM snapshots WHERE dataset='Journal tracking'
           AND scope=? AND epoch=(SELECT max(epoch) FROM snapshots WHERE dataset='Journal tracking'
           AND scope=? AND epoch<=?) ORDER BY import_hash""",
        (scope, scope, as_of),
    ).fetchall()
    if len(snapshots) != 1:
        plan["blockers"].append(
            "ambiguous market snapshot" if snapshots else "no market snapshot at decision time"
        )
    else:
        snap = snapshots[0]
        plan["market_evidence"] = {
            "hash": snap["import_hash"],
            "observed_at": snap["epoch"],
            "expires_at": min(253402300799, snap["epoch"] + max_age),
        }
        if as_of - snap["epoch"] > max_age:
            plan["blockers"].append("market snapshot expired")
    caches = db.execute(
        """SELECT * FROM item_caches WHERE (? IS NULL OR import_hash=?) ORDER BY import_hash""",
        (cache_hash, cache_hash),
    ).fetchall()
    if len(caches) != 1:
        plan["blockers"].append("select an item cache hash" if caches else "missing item cache")
    else:
        cache = caches[0]
        plan["item_evidence"] = {
            "hash": cache["import_hash"],
            "build": cache["build"],
            "version": cache["version"],
        }
        if cache["error"]:
            plan["blockers"].append(cache["error"])
    inv = db.execute(
        """SELECT id,import_hash FROM snapshots WHERE dataset='Syndicator'
                   AND (? IS NULL OR import_hash=?)""",
        (inventory_hash, inventory_hash),
    ).fetchall()
    if len(inv) != 1:
        plan["blockers"].append("select an inventory hash" if inv else "missing inventory snapshot")
    else:
        plan["inventory_evidence"] = inv[0]["import_hash"]
        row = db.execute(
            "SELECT copper,faction FROM balances WHERE snapshot=? AND owner=?",
            (inv[0]["id"], owner),
        ).fetchone()
        if row is None or row[0] is None:
            plan["blockers"].append("character cash unavailable")
        elif not scope.endswith("-" + row["faction"]):
            plan["blockers"].append("character faction differs from market scope")
        else:
            plan["cash"] = row[0]
            plan["spend_limit"] = max(
                0, min(budget, row[0] - cash_reserve, exposure_limit - outstanding)
            )
    if len(snapshots) != 1 or len(caches) != 1 or caches[0]["error"]:
        return plan

    skipped: Counter[str] = Counter()
    eligible = []
    for r in db.execute(
        """SELECT l.item,l.stack,l.buyout,l.listings,m.name,m.vendor_sell,m.max_stack,
               m.bind_on_pickup,m.class_id FROM journal_lots l LEFT JOIN item_metadata m
               ON m.item='i:'||l.item AND m.import_hash=? WHERE l.snapshot=? AND (? IS NULL OR l.item=?)
               ORDER BY l.item,l.stack,l.buyout""",
        (cache["import_hash"], snap["id"], item, item),
    ):
        plan["examined_lot_groups"] += 1
        reason = None
        evidence = dict(r)
        if r["vendor_sell"] is None:
            reason = "missing NPC payout"
        elif r["vendor_sell"] == 0:
            reason = "no NPC sale value"
        else:
            margin = vendor_margin(
                r["stack"],
                r["buyout"],
                r["vendor_sell"],
                reserve_per_unit=reserve_per_unit,
                max_buy_percent=max_buy_percent,
            )
            evidence.update(
                profit_per_lot=margin.profit,
                ceiling=margin.max_stack_buyout,
                proceeds_per_lot=margin.proceeds,
            )
            if not margin.meets_margin:
                reason = "below margin policy"
            elif r["bind_on_pickup"] != 0 or r["max_stack"] is None or r["stack"] > r["max_stack"]:
                reason = "tradeability or stack size unconfirmed"
            elif r["class_id"] not in (0, 5, 7, 9):
                reason = "variant-sensitive class requires exact item evidence"
            elif not r["name"]:
                reason = "item identity incomplete"
        if item is not None:
            plan["item_checks"].append({**evidence, "price_check": reason or "meets policy"})
        if reason:
            skipped[reason] += 1
        else:
            eligible.append(evidence)
    if candidates_only:
        plan["candidates"] = eligible if not plan["blockers"] else []
        plan["skips"] = dict(sorted(skipped.items()))
        return plan
    remaining = plan["spend_limit"] or 0

    def rank(r: dict[str, Any]) -> tuple[Any, ...]:
        n = min(r["listings"], remaining // r["buyout"])
        return (
            -n * r["profit_per_lot"],
            -Fraction(r["profit_per_lot"], r["buyout"]),
            r["item"],
            r["stack"],
            r["buyout"],
        )

    for r in sorted(eligible, key=rank):
        if plan["blockers"]:
            skipped["decision blocked"] += 1
            continue
        n = min(r["listings"], remaining // r["buyout"])
        if not n:
            skipped["insufficient unallocated capital"] += 1
            continue
        cost = n * r["buyout"]
        profit = n * r["profit_per_lot"]
        plan["queue"].append(
            {
                **r,
                "item_string": f"i:{r['item']}",
                "lots": n,
                "units": n * r["stack"],
                "action": "buy whole lots and sell to NPC",
                "confidence": "conditional on live verification",
                "capital": cost,
                "projected_proceeds": cost + profit,
                "projected_profit": profit,
                "roi_percent": roi_percent(profit, cost),
            }
        )
        remaining -= cost
        plan["allocated"] += cost
        plan["projected_profit"] += profit
    plan["skips"] = dict(sorted(skipped.items()))
    return plan
