"""Single-piece disenchant scenarios with explicit Forever evidence and discrete outcomes."""

import hashlib
import json
import sqlite3
from fractions import Fraction
from typing import Any

from .fields import epoch_seconds, integer
from .lua import DataError
from .market import BASE_ITEM, local_evidence, market_snapshot, plain_variant, sale_terms


def distribution(summary: list[tuple[int, int]], cost: int) -> dict[str, Any]:
    """Values are mutually exclusive outcome receipts after modeled selling costs."""
    if (
        not summary
        or len(summary) > 100
        or sum(integer(p, "probability bps", 1) for p, _ in summary) != 10000
    ):
        raise DataError("disenchant outcome probabilities must sum to 10000 basis points")
    expected = sum(Fraction(p * v, 10000) for p, v in summary)
    variance = sum((v - expected) ** 2 * p / 10000 for p, v in summary)
    return {
        "expected_net_copper": str(expected),
        "expected_profit_copper": str(expected - cost),
        "conservative_profit": expected.numerator // expected.denominator - cost,
        "variance_copper_squared": str(variance),
        "loss_probability_bps": sum(p for p, v in summary if v < cost),
        "worst_profit": min(v - cost for _, v in summary),
        "best_profit": max(v - cost for _, v in summary),
    }


def disenchant(
    db: sqlite3.Connection,
    item_id: int,
    as_of: int,
    policy: dict[str, Any],
    inventory_hash: str | None,
    cache_hash: str | None,
    *,
    held_slot: str | None = None,
) -> dict[str, Any]:
    item = f"i:{integer(item_id, 'item', 1)}"
    epoch_seconds(as_of, "decision time")
    for key in (
        "scope",
        "local_scope",
        "armory_scope",
        "owner",
        "enchanter",
        "budget",
        "cash_reserve",
        "postage",
        "outstanding",
        "speculative_outstanding",
        "deposit_per_lot",
    ):
        if key not in policy:
            raise DataError(f"configure [de].{key}")
    limits = {
        k: integer(policy.get(k, d), k)
        for k, d in {
            "scan_max_age": 900,
            "local_max_age": 7200,
            "history_max_age": 172800,
            "skill_max_age": 172800,
            "commission_bps": 500,
            "deposit_per_lot": 0,
            "lost_posts": 1,
            "min_roi_percent": 40,
            "budget": 0,
            "cash_reserve": 0,
            "postage": 0,
            "exposure_limit": 2500,
            "piece_limit": 1500,
            "outstanding": 0,
            "speculative_outstanding": 0,
            "speculative_limit": 10000,
        }.items()
    }
    if limits["commission_bps"] > 10000:
        raise DataError("invalid commission rate")
    times, sources, issues = local_evidence(db, policy, limits, as_of)
    blockers: list[str] = []
    result: dict[str, Any] = {
        "item": item,
        "as_of": as_of,
        "status": "blocked",
        "input": "released bag piece" if held_slot is not None else "auction purchase",
        "sources": sources,
        "assumptions": limits,
        "owner": policy["owner"],
        "enchanter": policy["enchanter"],
        "scope": policy["scope"],
        "blockers": blockers,
        "issues": issues,
        "outcomes": [],
        "recheck": "Confirm exact unmodified gear, eligibility, skill, loot evidence, sellers, postage and material demand before any purchase. An individual roll can lose money.",
    }
    captures = db.execute(
        """SELECT id,import_hash FROM snapshots WHERE dataset='Syndicator' AND
        (? IS NULL OR import_hash=?)""",
        (inventory_hash, inventory_hash),
    ).fetchall()
    actor = trader = None
    if len(captures) == 1:
        sid, digest = captures[0]
        sources["inventory"] = {"hash": digest}
        if held_slot is not None:
            piece = db.execute(
                """SELECT variant FROM inventory WHERE snapshot=? AND owner=? AND location='bags'
                          AND slot=? AND item_id=? AND units>=1 AND bound=0""",
                (sid, policy["owner"], held_slot, item_id),
            ).fetchone()
            if not piece or not plain_variant(piece["variant"], item_id):
                blockers.append("held slot lacks an eligible unbound base piece")
            result["slot"] = held_slot
        for key in ("enchanter", "owner"):
            row = db.execute(
                "SELECT * FROM balances WHERE snapshot=? AND owner=?", (sid, policy[key])
            ).fetchone()
            if key == "owner":
                trader = row
            else:
                actor = row
    if not trader or trader["copper"] is None or not actor:
        blockers.append("select one inventory with the buyer balance and enchanter")
    elif (
        actor["realm"] != trader["realm"]
        or actor["faction"] != trader["faction"]
        or not all(policy[k].endswith("-" + actor["faction"]) for k in ("scope", "local_scope"))
    ):
        blockers.append("buyer, enchanter and market do not share the selected realm/faction")
    skill = None
    try:
        a = market_snapshot(db, "Armory", policy["armory_scope"], as_of, limits["skill_max_age"])
        details = json.loads(
            db.execute("SELECT info FROM snapshots WHERE id=?", (a["id"],)).fetchone()[0]
        )
        if (
            actor
            and details["character"] == actor["character"]
            and policy["armory_scope"].split("/")[1:]
            == [
                policy["local_scope"].removesuffix("-" + actor["faction"]),
                actor["faction"],
                actor["character"],
            ]
        ):
            recorded = details["primary_professions"].get("Enchanting")
            skill = recorded[0] if recorded else None
        sources["skill"] = {
            "hash": a["import_hash"],
            "epoch": a["epoch"],
            "scope": policy["armory_scope"],
        }
    except DataError as exc:
        issues["skill"] = str(exc)
    result["enchanting_skill"] = skill
    if skill is None:
        blockers.append("verified enchanter skill unavailable")
    caches = db.execute(
        "SELECT * FROM item_caches WHERE (? IS NULL OR import_hash=?)", (cache_hash, cache_hash)
    ).fetchall()
    meta = None
    digest = None
    if len(caches) == 1 and not caches[0]["error"]:
        digest = caches[0]["import_hash"]
        sources["item_cache"] = {"hash": digest, "build": caches[0]["build"]}
        meta = db.execute(
            "SELECT * FROM item_metadata WHERE import_hash=? AND item=?", (digest, item)
        ).fetchone()
    if (
        not meta
        or meta["class_id"] not in (2, 4)
        or meta["quality"] not in (2, 3, 4)
        or meta["item_level"] is None
        or meta["bind_on_pickup"] != 0
        or meta["vendor_sell"] is None
    ):
        blockers.append("unsupported or unknown tradeable gear identity and NPC alternative")
    if meta and meta["quality"] in (3, 4):
        blockers.append("speculative rare and epic gear excluded")
    listing = db.execute(
        "SELECT min(buyout) FROM journal_lots WHERE snapshot=? AND item=? AND stack=1",
        (times.get("Journal tracking"), item_id),
    ).fetchone()[0]
    result["observed_piece_buyout"] = listing
    if held_slot is None and listing is None:
        blockers.append("no fresh single-piece buyout")
    rule = policy.get("items", {}).get(item)
    if not rule:
        blockers.append("verified Forever eligibility and outcome distribution unavailable")
        return result
    if not isinstance(rule, dict):
        raise DataError("expected per-item disenchant evidence table")
    sources["distribution"] = {
        "reference": rule.get("source"),
        "build": rule.get("build"),
        "sha256": hashlib.sha256(
            json.dumps(rule, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest(),
    }
    if (
        not isinstance(rule.get("source"), str)
        or not rule["source"].strip()
        or rule.get("game") != "Forever"
    ):
        blockers.append("missing Forever evidence reference")
    if meta and (
        caches[0]["build"] != rule.get("build")
        or any(meta[k] != integer(rule.get(k), k) for k in ("quality", "class_id", "item_level"))
    ):
        blockers.append("mechanics evidence does not match client build or item metadata")
    if skill is not None and skill < integer(rule.get("min_skill"), "required enchanting skill", 1):
        blockers.append("insufficient enchanting skill")
    quote = rule.get("gear_quote", {})
    if (
        not isinstance(quote, dict)
        or not isinstance(quote.get("source"), str)
        or not quote["source"].strip()
        or quote.get("variant") != item
        or (held_slot is None and quote.get("buyout") != listing)
        or quote.get("scope") != policy["scope"]
    ):
        blockers.append("verify the exact unmodified piece, buyout and net AH resale alternative")
    elif (
        not 0
        <= as_of - epoch_seconds(quote.get("observed_at"), "gear quote")
        <= limits["scan_max_age"]
    ):
        blockers.append("manual gear quote expired or after decision time")
    if blockers:
        return result
    assert meta is not None and trader is not None
    alt = integer(quote.get("ah_net"), "net AH resale alternative")
    result["alternative_net"] = {"vendor": meta["vendor_sell"], "ah": alt}
    outcomes = rule.get("outcomes")
    if not isinstance(outcomes, list) or not 1 <= len(outcomes) <= 100:
        raise DataError("expected 1 to 100 mutually exclusive disenchant outcomes")
    proceeds = []
    max_posting = 0
    expected_lost = Fraction(0)
    for outcome in outcomes:
        if not isinstance(outcome, dict) or not isinstance(outcome.get("materials"), dict):
            raise DataError("each disenchant outcome requires material quantities")
        prob = integer(outcome.get("probability_bps"), "probability bps", 1)
        materials = outcome["materials"]
        terms = {}
        for output, quantity in materials.items():
            if not BASE_ITEM.fullmatch(output):
                raise DataError("disenchant output needs a base material string")
            m = db.execute(
                "SELECT * FROM item_metadata WHERE import_hash=? AND item=?", (digest, output)
            ).fetchone()
            term = sale_terms(
                db, times, limits, m, output, integer(quantity, "disenchant quantity", 1)
            )
            if not term:
                blockers.append(f"{output}: missing conservative material sale value")
                return result
            terms[output] = term
        net = sum(t["net"] for t in terms.values())
        lost = sum(t["lost_deposits"] for t in terms.values())
        expected_lost += Fraction(prob * lost, 10000)
        max_posting = max(max_posting, lost + sum(t["returned_deposits"] for t in terms.values()))
        proceeds.append((prob, net))
        result["outcomes"].append(
            {"probability_bps": prob, "materials": materials, "sales": terms, "net": net}
        )
    foregone = max(alt, meta["vendor_sell"]) if held_slot is not None else 0
    purchase = 0 if held_slot is not None else integer(listing, "purchase", 1)
    sender_cost = purchase + limits["postage"]
    cost = foregone + sender_cost
    result["foregone_intact_value"] = foregone
    analysis = distribution(proceeds, cost)
    result.update(analysis)
    profit = Fraction(analysis["expected_profit_copper"])
    basis = cost + expected_lost
    capital = sender_cost + max_posting
    result["expected_roi_percent"] = str(100 * profit / basis) if basis else None
    result["capital"] = capital
    result["buyer_cost"] = sender_cost
    result["exposure"] = foregone + capital
    result["posting_capital"] = max_posting
    result["spend_limit"] = max(
        0,
        min(
            limits["budget"],
            trader["copper"]
            - limits["cash_reserve"]
            + (max_posting if policy["owner"] != policy["enchanter"] else 0),
            limits["exposure_limit"] - limits["outstanding"] - foregone,
            limits["speculative_limit"] - limits["speculative_outstanding"] - foregone,
        ),
    )
    if policy["owner"] != policy["enchanter"]:
        reserve = policy.get("enchanter_cash_reserve")
        if (
            not actor
            or actor["copper"] is None
            or reserve is None
            or actor["copper"] - integer(reserve, "enchanter cash reserve") < max_posting
        ):
            blockers.append("enchanter posting cash after reserve unavailable")
    if (
        max(purchase, foregone) > limits["piece_limit"]
        or capital > result["spend_limit"]
        or result["exposure"]
        > min(
            limits["exposure_limit"] - limits["outstanding"],
            limits["speculative_limit"] - limits["speculative_outstanding"],
        )
    ):
        blockers.append("exceeds piece or shared cash and exposure limit")
    if profit <= 0 or 100 * profit < basis * limits["min_roi_percent"]:
        blockers.append("below required expected return")
    if Fraction(analysis["expected_net_copper"]) - limits["postage"] <= max(
        alt, meta["vendor_sell"]
    ):
        blockers.append("vendor or AH alternative is at least as valuable")
    if held_slot is not None:
        result["recheck"] = (
            "Verify the released bag slot, its variant and intact sale value. Confirm recipient, skill, output prices, deposits and travel before mailing or destroying the piece."
        )
    if not blockers:
        result["status"] = "candidate"
    return result
