"""Cost a specific learned craft as a manual scenario on one market capture."""

import sqlite3
from collections import Counter
from decimal import Decimal
from graphlib import CycleError, TopologicalSorter
from typing import Any

from .fields import epoch_seconds, integer
from .ledger import roi_percent
from .lua import DataError, assignments
from .market import BASE_ITEM, local_evidence, plain_variant, sale_terms
from .recipes import recipe_book

MAX_UNITS = 1000


def material_bill(
    book: list[dict[str, Any]], target: str, batches: int, via: list[str], surplus: dict[str, int]
) -> dict[str, Any]:
    """Aggregate all parents' demand before rounding a shared intermediate to batches."""
    by_id = {r["craft"]: r for r in book}
    if target not in by_id or any(key not in by_id for key in via):
        raise DataError("selected craft lacks a learned record for this character")
    if not 1 <= integer(batches, "craft batches", 1) <= MAX_UNITS:
        raise DataError("batch count exceeds planning limit")
    makers = {by_id[k]["output"]: k for k in via}
    if len(makers) != len(via):
        raise DataError("choose one intermediate recipe per output")
    graph: TopologicalSorter[str] = TopologicalSorter()
    pending = [target]
    seen = set()
    while pending:
        craft = pending.pop()
        if craft in seen:
            continue
        seen.add(craft)
        deps = [makers[item] for item in by_id[craft]["inputs"] if item in makers]
        graph.add(craft, *deps)
        pending.extend(deps)
    if set(via) - seen:
        raise DataError("selected intermediate is unused by the target")
    try:
        order = list(graph.static_order())
    except CycleError as exc:
        raise DataError("cycle in selected recipe route") from exc
    needs: Counter[str] = Counter()
    owned: dict[str, int] = {}
    steps = []
    for craft in reversed(order):
        r = by_id[craft]
        count = batches
        out = r["output"]
        if craft != target:
            required = needs.pop(out, 0)
            take = min(required, surplus.get(out, 0))
            if take:
                owned[out] = take
            required -= take
            count = (required + r["midpoint_units"] - 1) // r["midpoint_units"]
        if count == 0:
            continue
        if r["cooldown"]:
            raise DataError(f"{craft}: cooldown availability unverified")
        if not r["inputs"]:
            raise DataError(f"{craft}: reagent requirements unavailable")
        steps.append(
            {
                "craft": craft,
                "batches": count,
                "output": out,
                "midpoint_units_produced": count * r["midpoint_units"],
            }
        )
        needs.update({i: q * count for i, q in r["inputs"].items()})
        if any(q > MAX_UNITS for q in needs.values()):
            raise DataError("ingredient demand exceeds planning limit")
    for item in list(needs):
        take = min(surplus.get(item, 0), needs[item])
        if take:
            owned[item] = take
            needs[item] -= take
    return {
        "steps": list(reversed(steps)),
        "owned": owned,
        "to_buy": {k: v for k, v in sorted(needs.items()) if v > 0},
    }


def shopping_lots(need: int, offers: list[tuple[int, int, int]]) -> dict[str, Any] | None:
    """Bounded minimum cash cover, with surplus units receiving no resale credit."""
    if not 1 <= need <= MAX_UNITS:
        raise DataError("lot demand exceeds planning limit")
    # Cost, units, and a linked path of whole lot groups. Cap the DP index at demand.
    states: dict[int, tuple[int, int, Any]] = {0: (0, 0, None)}
    work = 0
    for stack, buyout, available in sorted(offers):
        count = min(available, (need + stack - 1) // stack)
        block = 1
        while count:
            take = min(count, block)
            count -= take
            block *= 2
            work += len(states)
            if work > 1_000_000:
                raise DataError("whole-lot search exceeds planning limit")
            for qty, (cost, units, prev) in list(states.items()):
                if qty == need:
                    continue
                total = units + stack * take
                key = min(need, total)
                metrics = (cost + buyout * take, total)
                if key not in states or metrics < states[key][:2]:
                    states[key] = (*metrics, (prev, stack, buyout, take))
    if need not in states:
        return None
    cost, units, path = states[need]
    selected: Counter[tuple[int, int]] = Counter()
    while path:
        path, stack, buyout, take = path
        selected[stack, buyout] += take
    return {
        "required": need,
        "bought": units,
        "cash": cost,
        "lots": [{"stack": s, "buyout": b, "count": n} for (s, b), n in sorted(selected.items())],
    }


def craft_cost(
    db: sqlite3.Connection,
    *,
    target: str,
    batches: int,
    via: list[str],
    as_of: int,
    policy: dict[str, Any],
    recipe_hash: str | None,
    inventory_hash: str | None,
    budget: int | None,
) -> dict[str, Any]:
    epoch_seconds(as_of, "decision time")
    for k in (
        "recipe_scope",
        "crafter",
        "owner",
        "scope",
        "local_scope",
        "cash_reserve",
        "budget",
        "outstanding",
        "speculative_outstanding",
        "deposit_per_lot",
    ):
        if k not in policy:
            raise DataError(f"configure [craft].{k}")
    limits = {
        k: integer(policy.get(k, d), k)
        for k, d in {
            "cash_reserve": 0,
            "outstanding": 0,
            "speculative_outstanding": 0,
            "exposure_limit": 2500,
            "speculative_limit": 10000,
            "commission_bps": 500,
            "deposit_per_lot": 0,
            "lost_posts": 1,
            "min_roi_percent": 30,
            "scan_max_age": 900,
            "local_max_age": 7200,
            "history_max_age": 172800,
        }.items()
    }
    if limits["commission_bps"] > 10000:
        raise DataError("invalid commission rate")
    budget = integer(policy["budget"] if budget is None else budget, "budget")
    book = recipe_book(db, policy["recipe_scope"], policy["crafter"], recipe_hash)
    result: dict[str, Any] = {
        "craft": target,
        "crafter": book["crafter"],
        "as_of": as_of,
        "recipe_scope": book["scope"],
        "market_scope": policy["scope"],
        "local_scope": policy["local_scope"],
        "sources": {"recipes": {"hash": book["import_hash"], "field": book["field_path"]}},
        "assumptions": limits,
        "budget": budget,
        "scenarios": [],
        "recheck": "Verify actual yield range, profession skill, tools, stocked vendors, sellers, deposits and market availability in game. Each route is an independent estimate.",
    }
    owners = db.execute(
        """SELECT s.id,s.import_hash,b.copper,b.character,b.faction FROM snapshots s
        LEFT JOIN balances b ON s.id=b.snapshot AND b.owner=? WHERE s.dataset='Syndicator'
        AND (? IS NULL OR s.import_hash=?)""",
        (policy["owner"], inventory_hash, inventory_hash),
    ).fetchall()
    if len(owners) != 1 or owners[0]["copper"] is None or owners[0]["character"] != book["crafter"]:
        raise DataError("select an unambiguous inventory capture for the crafter and their cash")
    owner = owners[0]
    faction, sep, ruleset = book["scope"].partition(" - ")
    if (
        not sep
        or not ruleset
        or faction != owner["faction"]
        or not policy["scope"].endswith("-" + faction)
        or policy["local_scope"] != f"{ruleset}-{faction}"
    ):
        raise DataError("craft and inventory market factions or rulesets disagree")
    result["sources"]["inventory"] = {"hash": owner["import_hash"]}
    result["spend_limit"] = max(
        0,
        min(
            budget,
            owner["copper"] - limits["cash_reserve"],
            limits["exposure_limit"] - limits["outstanding"],
            limits["speculative_limit"] - limits["speculative_outstanding"],
        ),
    )
    snapshots, sources, issues = local_evidence(db, policy, limits, as_of)
    result["sources"].update(sources)

    result["sources"]["profession_skills"] = {
        "hash": book["import_hash"],
        "field": book["skills_field"],
        "epoch": None,
    }
    professions = {r["craft"]: r["profession"] for r in book["recipes"]}

    def meta(item: str) -> sqlite3.Row | None:
        return db.execute(
            "SELECT * FROM item_metadata WHERE import_hash=? AND item=?",
            (book["import_hash"], item),
        ).fetchone()

    merchant_cache = {}
    captures = list(
        db.execute("SELECT hash FROM imports WHERE source='Auctionator' AND status='accepted'")
    )
    selected = policy.get("merchant_cache_hash")
    if selected is not None:
        captures = [r for r in captures if r["hash"] == selected]
    if len(captures) == 1:
        digest = captures[0]["hash"]
        raw = db.execute("SELECT original FROM imports WHERE hash=?", (digest,)).fetchone()[0]
        cache = assignments(raw).get(b"AUCTIONATOR_VENDOR_PRICE_CACHE")
        if isinstance(cache, dict):
            merchant_cache = cache
            result["sources"]["merchant cache"] = {
                "hash": digest,
                "field": "AUCTIONATOR_VENDOR_PRICE_CACHE",
            }
    elif captures or selected:
        issues["merchant cache"] = "select an observed Auctionator merchant_cache_hash"
    surplus: dict[str, int] = {}
    permitted = policy.get("surplus", {})
    if not isinstance(permitted, dict):
        raise DataError("craft surplus must be a table of permitted item quantities")
    for item, limit in permitted.items():
        m = meta(item)
        base = BASE_ITEM.fullmatch(item)
        if not base or not m or m["class_id"] not in (5, 7):
            raise DataError("surplus requires a cached base reagent or trade good")
        qty = sum(
            row["units"]
            for row in db.execute(
                """SELECT variant,units FROM inventory
                WHERE snapshot=? AND owner=? AND location='bags' AND bound=0 AND item_id=?""",
                (owner["id"], policy["owner"], int(base[1])),
            )
            if plain_variant(row["variant"], int(base[1]))
        )
        surplus[item] = min(qty, integer(limit, "surplus limit"))
    result["released_units"] = surplus
    for route in [[], via] if via else [[]]:
        scenario: dict[str, Any] = {"via": route, "blockers": [], "shopping": {}, "owned_value": {}}
        result["scenarios"].append(scenario)
        try:
            bill = material_bill(book["recipes"], target, batches, route, surplus)
            scenario.update(bill)
        except DataError as exc:
            scenario["blockers"].append(str(exc))
            continue
        for step in bill["steps"]:
            profession = professions[step["craft"]]
            skill = book["skills"].get(profession, {})
            level, cap = skill.get("level"), skill.get("cap")
            step["progression"] = {
                "profession": profession,
                "observed_level": level,
                "observed_cap": cap,
                "room_at_observed_cap": cap - level
                if cap is not None and level is not None
                else None,
                "expected_skill_gain": None,
                "issue": skill.get("issue") if skill else "no scoped profession observation",
            }
        scenario["cached_merchant_unit_copper"] = {}
        for item, qty in bill["to_buy"].items():
            base = BASE_ITEM.fullmatch(item)
            m = meta(item)
            if (
                not base
                or not m
                or m["class_id"] not in (0, 3, 5, 7, 9, 15)
                or m["bind_on_pickup"] != 0
                or not m["max_stack"]
            ):
                scenario["blockers"].append(f"{item}: base reagent identity unverified")
                continue
            hint = merchant_cache.get(base[1].encode())
            if (
                isinstance(hint, (int, Decimal))
                and not isinstance(hint, bool)
                and 0 < hint <= 2**63 - 1
            ):
                scenario["cached_merchant_unit_copper"][item] = str(hint)
            offers = [
                tuple(row)
                for row in db.execute(
                    """SELECT stack,buyout,listings FROM journal_lots
                    WHERE snapshot=? AND item=? AND stack<=? ORDER BY stack,buyout""",
                    (snapshots.get("Journal tracking"), int(base[1]), m["max_stack"]),
                )
            ]
            merchant = policy.get("merchant", {}).get(item)
            merchant_offer = None
            if merchant is not None:
                if (
                    not isinstance(merchant, dict)
                    or not isinstance(merchant.get("source"), str)
                    or not merchant["source"].strip()
                ):
                    raise DataError(f"{item}: merchant package requires a local source reference")
                when = epoch_seconds(merchant.get("observed_at"), "merchant observation")
                if 0 <= as_of - when <= limits["scan_max_age"]:
                    stack, buyout, available = (
                        integer(merchant.get(k), "merchant " + k, 1)
                        for k in ("stack", "buyout", "available")
                    )
                    if stack > m["max_stack"]:
                        raise DataError(f"{item}: merchant package exceeds cached stack limit")
                    merchant_offer = (stack, buyout, available)
                    offers.append(merchant_offer)
                    result["sources"]["merchant " + item] = {
                        "reference": merchant["source"],
                        "epoch": when,
                        "expires_at": when + limits["scan_max_age"],
                    }
            quote = shopping_lots(qty, offers)
            if quote:
                for lot in quote["lots"]:
                    lot["available"] = sum(
                        n
                        for stack, buyout, n in offers
                        if (stack, buyout) == (lot["stack"], lot["buyout"])
                    )
            if quote and merchant_offer:
                for lot in quote["lots"]:
                    if (lot["stack"], lot["buyout"]) == merchant_offer[:2]:
                        lot["merchant_count"] = min(lot["count"], merchant_offer[2])
            if quote is None:
                scenario["blockers"].append(f"{item}: insufficient whole-lot supply")
            else:
                scenario["shopping"][item] = quote
        for item, qty in bill["owned"].items():
            sale = sale_terms(db, snapshots, limits, meta(item), item, qty)
            if sale is None:
                scenario["blockers"].append(
                    f"{item}: missing alternative sale value for owned material"
                )
            else:
                m = meta(item)
                npc = m["vendor_sell"] if m else None
                if npc is None:
                    scenario["blockers"].append(f"{item}: NPC alternative unknown")
                else:
                    scenario["owned_value"][item] = max(npc * qty, sale["net"])
        last = bill["steps"][-1]
        sale = sale_terms(
            db,
            snapshots,
            limits,
            meta(last["output"]),
            last["output"],
            last["midpoint_units_produced"],
        )
        scenario["output_sale"] = sale
        cash = (
            None
            if len(scenario["shopping"]) != len(bill["to_buy"])
            else sum(q["cash"] for q in scenario["shopping"].values())
        )
        scenario["cash_for_inputs"] = cash
        out_item = last["output"]
        out_meta = meta(out_item)
        out_base = BASE_ITEM.fullmatch(out_item)
        qty_out = last["midpoint_units_produced"]
        scenario["personal_use"] = None
        if (
            cash is not None
            and out_base
            and out_meta
            and out_meta["class_id"] in (0, 1, 3, 5, 7, 9, 15)
            and out_meta["bind_on_pickup"] == 0
            and out_meta["max_stack"]
            and qty_out <= MAX_UNITS
        ):
            purchase = shopping_lots(
                qty_out,
                [
                    tuple(row)
                    for row in db.execute(
                        """SELECT stack,buyout,listings FROM journal_lots WHERE snapshot=? AND item=? AND stack<=?""",
                        (
                            snapshots.get("Journal tracking"),
                            int(out_base[1]),
                            out_meta["max_stack"],
                        ),
                    )
                ],
            )
            if purchase:
                scenario["personal_use"] = {
                    "buy_finished": purchase,
                    "cash_saved": purchase["cash"] - cash,
                    "economic_saving": purchase["cash"]
                    - cash
                    - sum(scenario["owned_value"].values())
                    if len(scenario["owned_value"]) == len(bill["owned"])
                    else None,
                }
        if sale is None:
            scenario["blockers"].append("output sale value unavailable")
        if scenario["blockers"] or sale is None or cash is None:
            continue
        owned = sum(scenario["owned_value"].values())
        profit = sale["net"] - cash - owned
        basis = cash + owned + sale["lost_deposits"]
        capital = cash + sale["lost_deposits"] + sale["returned_deposits"]
        scenario.update(
            projected_profit=profit, capital=capital, roi_percent=roi_percent(profit, basis)
        )
        if capital > result["spend_limit"]:
            scenario["blockers"].append("exceeds spend limit")
        if profit <= 0 or profit * 100 < basis * limits["min_roi_percent"]:
            scenario["blockers"].append("below required return")
    result["market_issues"] = issues
    return result
