"""Value identifiable bag holdings and allocate only explicitly released surplus."""

import sqlite3
from collections import Counter, defaultdict
from typing import Any

from .fields import epoch_seconds, integer
from .lua import DataError
from .market import local_evidence, plain_variant, sale_terms


def holdings(
    db: sqlite3.Connection,
    policy: dict[str, Any],
    as_of: int,
    inventory_hash: str | None,
    cache_hash: str | None,
) -> dict[str, Any]:
    epoch_seconds(as_of, "decision time")
    for key in ("scope", "local_scope", "realm", "postage_per_attachment", "deposit_per_lot"):
        if key not in policy:
            raise DataError(f"configure [holdings].{key}")
    limits = {
        k: integer(policy.get(k, d), k)
        for k, d in {
            "scan_max_age": 900,
            "local_max_age": 7200,
            "history_max_age": 172800,
            "commission_bps": 500,
            "deposit_per_lot": 0,
            "lost_posts": 1,
            "postage_per_attachment": 0,
        }.items()
    }
    if limits["commission_bps"] > 10000:
        raise DataError("invalid commission rate")
    inventory = db.execute(
        """SELECT id,import_hash FROM snapshots WHERE dataset='Syndicator'
              AND (? IS NULL OR import_hash=?)""",
        (inventory_hash, inventory_hash),
    ).fetchall()
    if len(inventory) != 1:
        raise DataError("select a single Syndicator inventory capture")
    sid, digest = inventory[0]
    owners = {
        r["owner"]: dict(r) for r in db.execute("SELECT * FROM balances WHERE snapshot=?", (sid,))
    }
    if not owners:
        raise DataError("character inventory unavailable")
    caches = db.execute(
        "SELECT * FROM item_caches WHERE (? IS NULL OR import_hash=?)", (cache_hash, cache_hash)
    ).fetchall()
    cache = caches[0] if len(caches) == 1 and not caches[0]["error"] else None
    times, sources, issues = local_evidence(db, policy, limits, as_of)
    sources["inventory"] = {"hash": digest}
    if cache:
        sources["item_cache"] = {"hash": cache["import_hash"], "build": cache["build"]}
    else:
        issues["item_cache"] = "select a single supported TSM item cache"
    cash = (
        sum(o["copper"] for o in owners.values())
        if all(o["copper"] is not None for o in owners.values())
        else None
    )
    skips: Counter[str] = Counter()
    positions: dict[tuple[str, int], list[sqlite3.Row]] = defaultdict(list)
    for row in db.execute(
        "SELECT owner,location,slot,item_id,units,bound,variant FROM inventory WHERE snapshot=? ORDER BY owner,location,slot",
        (sid,),
    ):
        owner = owners.get(row["owner"])
        if row["location"] != "bags":
            reason = "excluded location " + row["location"]
        elif row["bound"] != 0:
            reason = "bound or unknown binding"
        elif not plain_variant(row["variant"], row["item_id"]):
            reason = "variant needs inspection"
        elif (
            not owner
            or owner["realm"] != policy["realm"]
            or not all(policy[k].endswith("-" + owner["faction"]) for k in ("scope", "local_scope"))
        ):
            reason = "outside configured realm or faction"
        else:
            positions[row["owner"], row["item_id"]].append(row)
            continue
        skips[reason] += row["units"]
    values = []
    queue = []
    reviews = []
    floor = ceiling = 0
    unknown_market_units = 0
    postage = 0
    remaining = {}
    for owner, reserve in policy.get("cash_reserves", {}).items():
        if owner not in owners or owners[owner]["copper"] is None:
            raise DataError("cash reserve references unknown owner or balance")
        remaining[owner] = max(0, owners[owner]["copper"] - integer(reserve, "owner reserve"))
    for (name, item_id), slots in sorted(positions.items()):
        item = f"i:{item_id}"
        qty = sum(row["units"] for row in slots)
        meta = db.execute(
            "SELECT * FROM item_metadata WHERE import_hash=? AND item=?",
            (cache["import_hash"] if cache else None, item),
        ).fetchone()
        if (
            not meta
            or meta["bind_on_pickup"] != 0
            or meta["class_id"] not in (0, 1, 3, 5, 7, 9, 15)
            or meta["vendor_sell"] is None
        ):
            skips["identity or base payout unavailable"] += qty
            continue
        payout = meta["vendor_sell"] * qty
        sale = sale_terms(db, times, limits, meta, item, qty)
        floor += payout
        ceiling += max(payout, sale["net"] if sale else payout)
        if sale is None:
            unknown_market_units += qty
        entry = {
            "owner": name,
            "item": item,
            "name": meta["name"],
            "units": qty,
            "vendor": payout,
            "ah": sale,
            "decision": "retain",
            "released": 0,
        }
        values.append(entry)
        permitted = integer(policy.get("release", {}).get(name, {}).get(item, 0), "release limit")
        released = min(qty, permitted)
        target = policy.get("mail_to", {}).get(item)
        if target and target not in owners:
            raise DataError(f"{item}: mail target absent from inventory")
        if target == name:
            continue
        if not released:
            if target:
                reviews.append(
                    {
                        "owner": name,
                        "item": item,
                        "name": meta["name"],
                        "units": qty,
                        "recipient": target,
                        "reason": "confirm surplus after progression reserve",
                    }
                )
            continue
        entry["released"] = released
        if target:
            recipient = owners[target]
            if any(owners[name][k] != recipient[k] for k in ("realm", "faction")):
                entry["decision"] = "retain until mail eligibility verified"
                continue
            selected = []
            left = released
            for row in sorted(slots, key=lambda r: (-r["units"], r["slot"])):
                if left <= 0:
                    break
                units = min(left, row["units"])
                selected.append({"slot": row["slot"], "units": units})
                left -= units
            fee = limits["postage_per_attachment"] * len(selected)
            if name not in remaining or fee > remaining[name]:
                entry["decision"] = "retain until postage fits confirmed reserve"
                continue
            remaining[name] -= fee
            postage += fee
            decision = {
                "action": "mail",
                "owner": name,
                "recipient": target,
                "item": item,
                "name": meta["name"],
                "units": released,
                "postage": fee,
                "slots": selected,
                "reason": "configured transfer of released surplus",
            }
            entry["decision"] = "mail"
            queue.append(decision)
        else:
            alternate = sale_terms(db, times, limits, meta, item, released)
            vendor = meta["vendor_sell"] * released
            if alternate is None:
                entry["decision"] = "review missing AH alternative"
                continue
            ah = alternate["net"] > vendor
            entry["decision"] = "consider AH sale" if ah else "consider vendor sale"
            entry["sale_comparison"] = {
                "units": released,
                "vendor": vendor,
                "ah": alternate,
                "de": "no verified disenchant evidence for this holding",
            }
    return {
        "as_of": as_of,
        "scope": policy["scope"],
        "sources": sources,
        "issues": issues,
        "assumptions": limits,
        "cash": cash,
        "priced_units": sum(e["units"] for e in values),
        "excluded_units": dict(sorted(skips.items())),
        "units_without_ah_value": unknown_market_units,
        "bag_vendor_value": floor,
        "bag_scenario_value": ceiling,
        "cash_plus_priced_bags": [cash + floor, cash + ceiling] if cash is not None else None,
        "positions": values,
        "mail_queue": queue,
        "mail_review": reviews,
        "postage": postage,
        "recheck": "Recheck bag slots, variant, recipient, postage, travel and cash before acting. Values cover identifiable bag holdings in the selected market.",
    }
