"""Conservative single-lot AH resale. All targets and fees are scenarios, in copper."""

import json
import sqlite3
from collections import Counter
from fractions import Fraction
from typing import Any

from .fields import epoch_seconds, integer
from .ledger import roi_percent
from .lua import DataError, assignments
from .market import market_snapshot


def resale_terms(
    *,
    stack: int,
    buyout: int,
    ladder: list[list[int]],
    anchors: list[int],
    commission_bps: int,
    deposit: int,
    losses: int,
    min_roi: int,
    max_buy_percent: int,
    max_competing_stacks: int = 10,
    competition_band_bps: int = 1000,
) -> dict[str, Any]:
    """Remove just one purchasable stack; a higher rung is reachable only if supply remains."""
    for value, field in ((stack, "stack"), (buyout, "buyout")):
        integer(value, field, 1)
    if not anchors or min(anchors) <= 0:
        return {"skip": "missing local price anchor"}
    low_unit = (2 * buyout + stack) // (2 * stack)
    if not ladder or ladder[0][0] != low_unit or ladder[0][1] < stack:
        return {"skip": "lot does not reconcile to cheapest ladder level"}
    if len(ladder) == 1 and ladder[0][1] == stack:
        return {"skip": "purchase would clear all observed buyout supply"}
    standing_price = ladder[0][0] if ladder[0][1] > stack else ladder[1][0]
    # The last level of a full 40-level ladder may be compressed. The second level is exact.
    target = max(0, min(min(anchors), standing_price - 1))
    integer(max_competing_stacks, "maximum competing stacks")
    integer(competition_band_bps, "competition band in basis points")
    band_limit = target + max(1, target * competition_band_bps // 10000)
    competing = 0
    for index, (price, units) in enumerate(ladder):
        # The last rung of a full ladder may include listings below its weighted mean.
        lower_bound = ladder[index - 1][0] if index == 39 else price
        if lower_bound <= band_limit:
            competing += units - (stack if index == 0 else 0)
    gross = target * stack
    fee = (gross * commission_bps + 9999) // 10000
    lost = deposit * losses
    net = gross - fee - lost
    profit = net - buyout
    # ROI denominator is buyout plus forfeited deposits; returned deposit still ties up cash.
    basis = buyout + lost
    ceiling = max(
        0,
        min(
            stack * min(anchors) * max_buy_percent // 100,
            (gross - fee) * 100 // (100 + min_roi) - lost,
        ),
    )
    skip = None
    if profit <= 0 or buyout > ceiling:
        skip = "below net return or buy ceiling"
    elif competing > max_competing_stacks * stack:
        skip = "competing supply near target exceeds configured limit"
    return {
        "near_target_units_upper": competing,
        "near_target_price_limit": band_limit,
        "competition_limit_units": max_competing_stacks * stack,
        "target_unit": target,
        "competing_floor": standing_price,
        "remaining_units": sum(q for _, q in ladder) - stack,
        "gross": gross,
        "commission": fee,
        "forfeited_deposits": lost,
        "projected_profit": profit,
        "roi_percent": roi_percent(profit, basis),
        "capital": basis + deposit,
        "buyout_ceiling": ceiling,
        "skip": skip,
    }


def resale_plan(
    db: sqlite3.Connection,
    *,
    scope: str,
    owner: str,
    budget: int,
    cash_reserve: int,
    as_of: int,
    policy: dict[str, Any],
    item: int | None = None,
    inventory_hash: str | None = None,
    cache_hash: str | None = None,
    candidates_only: bool = False,
) -> dict[str, Any]:
    epoch_seconds(as_of, "decision time")
    budget = integer(budget, "budget")
    cash_reserve = integer(cash_reserve, "cash reserve")
    if item is not None:
        integer(item, "item", 1)
    mandatory = (
        "local_scope",
        "region_scope",
        "profile",
        "group",
        "deposit_per_lot",
        "outstanding",
        "speculative_outstanding",
    )
    for field in mandatory:
        if field not in policy:
            raise DataError(f"configure [flip].{field}")
    local = policy["local_scope"]
    region = policy["region_scope"]
    values = {
        k: integer(policy.get(k, d), k)
        for k, d in {
            "deposit_per_lot": 0,
            "outstanding": 0,
            "speculative_outstanding": 0,
            "lost_posts": 1,
            "commission_bps": 500,
            "min_roi_percent": 30,
            "max_buy_percent": 65,
            "max_competing_stacks": 10,
            "competition_band_bps": 1000,
            "exposure_limit": 5000,
            "per_item_limit": 2500,
            "speculative_limit": 10000,
            "scan_max_age": 900,
            "local_max_age": 7200,
            "history_max_age": 172800,
        }.items()
    }
    if values["commission_bps"] > 10000 or values["max_buy_percent"] > 100:
        raise DataError("invalid flip percentages")
    result: dict[str, Any] = {
        "kind": "flip",
        "scope": scope,
        "owner": owner,
        "as_of": as_of,
        "assumptions": values,
        "budget": budget,
        "cash_reserve": cash_reserve,
        "profile": policy["profile"],
        "group": policy["group"],
        "allocated": 0,
        "projected_profit": 0,
        "queue": [],
        "skips": {},
        "blockers": [],
        "sources": {},
        "item_checks": [],
        "recheck": "Check seller, prices, deposits, existing exposure and local demand before buying. Sale timing and proceeds are uncertain.",
    }
    try:
        snapshots = {}
        for ds, native, age in (
            ("Journal tracking", scope, values["scan_max_age"]),
            ("Journal scan", scope, values["scan_max_age"]),
            ("AUCTIONDB_NON_COMMODITY_DATA", local, values["local_max_age"]),
            ("AUCTIONDB_NON_COMMODITY_SCAN_STAT", local, values["local_max_age"]),
            ("AUCTIONDB_NON_COMMODITY_HISTORICAL", local, values["history_max_age"]),
        ):
            s = market_snapshot(db, ds, native, as_of, age)
            snapshots[ds] = s
            result["sources"][ds] = {
                "hash": s["import_hash"],
                "scope": native,
                "epoch": s["epoch"],
                "expires_at": s["epoch"] + age,
            }
        scan = snapshots["Journal scan"]
        track = snapshots["Journal tracking"]
        if scan["epoch"] != track["epoch"] or scan["import_hash"] != track["import_hash"]:
            raise DataError("exact lots and depth come from different captures")
        balances = db.execute(
            """SELECT s.import_hash,b.copper,b.faction,s.id FROM snapshots s LEFT JOIN balances b
            ON s.id=b.snapshot AND b.owner=? WHERE dataset='Syndicator' AND (? IS NULL OR import_hash=?)""",
            (owner, inventory_hash, inventory_hash),
        ).fetchall()
        if len(balances) != 1 or balances[0]["copper"] is None:
            raise DataError("select an unambiguous inventory capture with character cash")
        balance = balances[0]
        if not all(s.endswith("-" + balance["faction"]) for s in (scope, local)):
            raise DataError("character and market factions disagree")
        md = db.execute(
            """SELECT c.*,i.original FROM item_caches c JOIN imports i ON i.hash=c.import_hash
                      WHERE (? IS NULL OR c.import_hash=?)""",
            (cache_hash, cache_hash),
        ).fetchall()
        if len(md) != 1 or md[0]["error"]:
            raise DataError("select a supported and unambiguous TSM profile and item cache")
        cache = md[0]
        root = assignments(cache["original"])[b"TradeSkillMasterDB"]
        mapping = root.get(f"p@{policy['profile']}@userData@items".encode())
        if not isinstance(mapping, dict) or not policy["group"]:
            raise DataError("TSM item group or profile unavailable")
        group = policy["group"].encode()
        items = {
            int(k[2:])
            for k, v in mapping.items()
            if isinstance(v, bytes)
            and (v == group or v.startswith(group + b"`"))
            and isinstance(k, bytes)
            and k.startswith(b"i:")
            and k[2:].isdigit()
        }
        if not items:
            raise DataError("no base items in selected TSM group")
    except DataError as exc:
        result["blockers"].append(str(exc))
        return result
    if item is not None:
        items.intersection_update([item])
    result["sources"]["inventory"] = {"hash": balance["import_hash"]}
    result["sources"]["item_cache"] = {"hash": cache["import_hash"], "build": cache["build"]}
    try:
        regional = market_snapshot(
            db, "AUCTIONDB_REGION_SALE", region, as_of, values["history_max_age"]
        )
        result["sources"]["region_sale"] = {
            "hash": regional["import_hash"],
            "scope": region,
            "epoch": regional["epoch"],
        }
    except DataError:
        regional = None
    remaining = max(
        0,
        min(
            budget,
            balance["copper"] - cash_reserve,
            values["exposure_limit"] - values["outstanding"],
            values["speculative_limit"] - values["speculative_outstanding"],
        ),
    )
    result["spend_limit"] = remaining
    result["examined_items"] = len(items)
    skipped: Counter[str] = Counter()
    candidates = []

    def review(item_id: int, reason: str) -> None:
        skipped[reason] += 1
        if item is not None:
            result["item_checks"].append({"item": item_id, "skip": reason})

    for iid in sorted(items):
        key = f"i:{iid}"
        meta = db.execute(
            "SELECT * FROM item_metadata WHERE import_hash=? AND item=?",
            (cache["import_hash"], key),
        ).fetchone()
        if (
            not meta
            or meta["bind_on_pickup"] != 0
            or meta["class_id"] not in (0, 3, 5, 7, 9)
            or not meta["name"]
        ):
            review(iid, "tradeable material identity unavailable")
            continue
        if db.execute(
            "SELECT 1 FROM inventory WHERE snapshot=? AND item_id=? LIMIT 1", (balance["id"], iid)
        ).fetchone():
            review(iid, "existing account holdings require allocation before buying more")
            continue
        depth = db.execute(
            "SELECT ladder,issue FROM scan_items WHERE snapshot=? AND item=?", (scan["id"], iid)
        ).fetchone()
        if not depth or depth["issue"] or not depth["ladder"]:
            review(iid, "no reconciled price ladder")
            continue
        anchors = {}
        for metric, ds in (
            ("marketValueRecent", "AUCTIONDB_NON_COMMODITY_DATA"),
            ("marketValue", "AUCTIONDB_NON_COMMODITY_SCAN_STAT"),
            ("historical", "AUCTIONDB_NON_COMMODITY_HISTORICAL"),
        ):
            row = db.execute(
                "SELECT value FROM prices WHERE snapshot=? AND item=? AND metric=?",
                (snapshots[ds]["id"], key, metric),
            ).fetchone()
            if row:
                anchors[metric] = row[0]
        if len(anchors) != 3:
            review(iid, "missing local price anchor")
            continue
        volumes = (
            dict(
                db.execute(
                    "SELECT metric,value FROM prices WHERE snapshot=? AND item=?",
                    (regional["id"], key),
                )
            )
            if regional
            else {}
        )
        lots = list(
            db.execute(
                "SELECT stack,buyout,listings FROM journal_lots WHERE snapshot=? AND item=?",
                (track["id"], iid),
            )
        )
        if not lots:
            review(iid, "no exact observed lot")
        for stack, buyout, listings in lots:
            if meta["max_stack"] is None or stack > meta["max_stack"]:
                review(iid, "invalid observed stack size")
                continue
            terms = resale_terms(
                stack=stack,
                buyout=buyout,
                ladder=json.loads(depth["ladder"]),
                anchors=list(anchors.values()),
                commission_bps=values["commission_bps"],
                deposit=values["deposit_per_lot"],
                losses=values["lost_posts"],
                min_roi=values["min_roi_percent"],
                max_buy_percent=values["max_buy_percent"],
                max_competing_stacks=values["max_competing_stacks"],
                competition_band_bps=values["competition_band_bps"],
            )
            detail = {
                "item": iid,
                "item_string": key,
                "name": meta["name"],
                "stack": stack,
                "buyout": buyout,
                "listings": listings,
                "local_anchors": anchors,
                "regional_metrics_raw": volumes,
                **terms,
            }
            if item is not None:
                result["item_checks"].append(detail)
            if terms["skip"]:
                skipped[terms["skip"]] += 1
            else:
                candidates.append(detail)
    if candidates_only:
        result["candidates"] = [r for r in candidates if r["capital"] <= values["per_item_limit"]]
        result["skips"] = dict(sorted(skipped.items()))
        return result
    used = set()
    for r in sorted(
        candidates,
        key=lambda r: (
            -r["projected_profit"],
            -Fraction(r["projected_profit"], r["capital"]),
            r["item"],
            r["stack"],
            r["buyout"],
        ),
    ):
        if r["item"] in used or r["capital"] > min(remaining, values["per_item_limit"]):
            skipped["capital limit or another lot selected for item"] += 1
            continue
        used.add(r["item"])
        remaining -= r["capital"]
        result["allocated"] += r["capital"]
        result["projected_profit"] += r["projected_profit"]
        result["queue"].append(
            {
                **r,
                "lots": 1,
                "status": "candidate",
                "action": "manually verify one lot for AH resale",
            }
        )
    result["skips"] = dict(sorted(skipped.items()))
    return result
