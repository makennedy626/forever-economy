"""Value identifiable bag holdings and allocate only explicitly released surplus."""

import sqlite3
from collections import Counter, defaultdict
from typing import Any

from .disenchant import disenchant
from .fields import epoch_seconds, integer
from .lua import DataError
from .market import local_evidence, plain_variant, sale_terms


def holdings(
    db: sqlite3.Connection,
    policy: dict[str, Any],
    as_of: int,
    inventory_hash: str | None,
    cache_hash: str | None,
    de_policy: dict[str, Any] | None = None,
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
    positions: dict[tuple[str, str, int], list[sqlite3.Row]] = defaultdict(list)
    valuations: dict[str, Counter[str]] = defaultdict(Counter)
    market_owners = {
        name
        for name, owner in owners.items()
        if owner["realm"] == policy["realm"]
        and all(policy[k].endswith("-" + owner["faction"]) for k in ("scope", "local_scope"))
    }
    for row in db.execute(
        "SELECT owner,location,slot,item_id,units,bound,variant FROM inventory WHERE snapshot=? ORDER BY owner,location,slot",
        (sid,),
    ):
        location = row["location"]
        valuations[location]["observed_units"] += row["units"]
        if location != "bags":
            skips["excluded location " + location] += row["units"]
        if location not in ("bags", "bank", "bankTabs", "sharedBank"):
            continue
        if row["bound"] != 0:
            reason = "bound or unknown binding"
        elif not plain_variant(row["variant"], row["item_id"]):
            reason = "variant needs inspection"
        elif not (
            row["owner"] in market_owners
            or location == "sharedBank"
            and len(market_owners) == len(owners)
        ):
            reason = "outside configured realm or faction"
        else:
            positions[location, row["owner"], row["item_id"]].append(row)
            continue
        if location == "bags":
            skips[reason] += row["units"]
    values = []
    queue = []
    reviews = []
    gear_checks = []
    unknown_market_units = 0
    postage = 0
    remaining = {}
    for owner, reserve in policy.get("cash_reserves", {}).items():
        if owner not in owners or owners[owner]["copper"] is None:
            raise DataError("cash reserve references unknown owner or balance")
        remaining[owner] = max(0, owners[owner]["copper"] - integer(reserve, "owner reserve"))
    for (location, name, item_id), slots in sorted(positions.items()):
        item = f"i:{item_id}"
        qty = sum(row["units"] for row in slots)
        meta = db.execute(
            "SELECT * FROM item_metadata WHERE import_hash=? AND item=?",
            (cache["import_hash"] if cache else None, item),
        ).fetchone()
        if (
            not meta
            or meta["class_id"] not in (0, 1, 2, 3, 4, 5, 7, 9, 15)
            or meta["bind_on_pickup"] != 0
            or meta["vendor_sell"] is None
        ):
            if location == "bags":
                skips["identity or base payout unavailable"] += qty
            continue
        payout = meta["vendor_sell"] * qty
        sale = sale_terms(db, times, limits, meta, item, qty)
        totals = valuations[location]
        totals["priced_units"] += qty
        totals["vendor"] += payout
        totals["scenario"] += max(payout, sale["net"] if sale else payout)
        if location != "bags":
            continue
        if not sale:
            unknown_market_units += qty
        permitted = integer(policy.get("release", {}).get(name, {}).get(item, 0), "release limit")
        released = min(qty, permitted)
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
        if meta["class_id"] in (2, 4):
            entry["released"] = released
            if not released or de_policy is None:
                continue
            if (
                de_policy["scope"] != policy["scope"]
                or de_policy["local_scope"] != policy["local_scope"]
            ):
                entry["decision"] = "retain until market scopes agree"
                continue
            target = policy.get("mail_to", {}).get(item)
            if target and target != de_policy["enchanter"]:
                entry["decision"] = "retain for configured material recipient"
                continue
            reserve = policy.get("cash_reserves", {}).get(name)
            if reserve is None:
                entry["decision"] = "retain until owner cash reserve is available"
                continue
            sending = name != de_policy["enchanter"]
            gear_postage = limits["postage_per_attachment"] if sending else 0
            reserves = {
                k: integer(v, "owner reserve") for k, v in policy.get("cash_reserves", {}).items()
            }
            for role, key in (("owner", "cash_reserve"), ("enchanter", "enchanter_cash_reserve")):
                if key in de_policy:
                    who = de_policy[role]
                    reserves[who] = max(reserves.get(who, 0), integer(de_policy[key], key))
            selected_policy = de_policy | {
                "owner": name,
                "cash_reserve": reserves[name],
                "postage": gear_postage,
            }
            if de_policy["enchanter"] in reserves:
                selected_policy["enchanter_cash_reserve"] = reserves[de_policy["enchanter"]]
            check = disenchant(
                db,
                item_id,
                as_of,
                selected_policy,
                digest,
                meta["import_hash"],
                held_slot=slots[0]["slot"],
            )
            if check.get("alternative_net"):
                # The manual quote covers exactly one released piece.
                ah_net = check["alternative_net"]["ah"]
                entry["quoted_piece_ah_net"] = ah_net
                totals["scenario"] += max(0, ah_net - meta["vendor_sell"])
                unknown_market_units -= 1
            check["name"] = meta["name"]
            gear_checks.append(check)
            if check["status"] == "candidate":
                entry["decision"] = (
                    "mail one piece for disenchanting"
                    if sending
                    else "disenchant one released piece"
                )
            elif (
                check.get("alternative_net")
                and "vendor or AH alternative is at least as valuable" in check["blockers"]
            ):
                entry["decision"] = (
                    "consider intact AH sale"
                    if check["alternative_net"]["ah"] > meta["vendor_sell"]
                    else "consider intact vendor sale"
                )
            else:
                entry["decision"] = "retain pending evidence or risk limits"
            continue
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
    floor = valuations["bags"]["vendor"]
    ceiling = valuations["bags"]["scenario"]
    account_low = sum(v["vendor"] for v in valuations.values())
    account_high = sum(v["scenario"] for v in valuations.values())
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
        "account_valuation": {
            "cash_plus_priced_assets": [cash + account_low, cash + account_high]
            if cash is not None
            else None,
            "unpriced_units": sum(
                v["observed_units"] - v["priced_units"] for v in valuations.values()
            ),
            "locations": {
                k: {
                    "observed_units": v["observed_units"],
                    "priced_units": v["priced_units"],
                    "vendor": v["vendor"] if v["priced_units"] else None,
                    "conditional_sale": v["scenario"] if v["priced_units"] else None,
                }
                for k, v in sorted(valuations.items())
            },
        },
        "positions": values,
        "held_gear": gear_checks,
        "mail_queue": queue,
        "mail_review": reviews,
        "postage": postage,
        "recheck": "Recheck bag slots, variant, recipient, postage, travel and cash before acting. Values cover identifiable bag holdings in the selected market.",
    }
