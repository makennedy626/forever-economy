"""Allocate independent manual actions against time, cash and observed stock once."""

import hashlib
import json
import sqlite3
from collections import Counter
from dataclasses import dataclass
from fractions import Fraction
from typing import Any

from .craft_cost import craft_cost
from .disenchant import disenchant
from .fields import epoch_seconds, integer
from .holdings import holdings
from .lua import DataError
from .market import BASE_ITEM
from .public_prices import CREDIT
from .recipes import recipe_book
from .resale import resale_plan
from .vendor import vendor_plan

type Resource = tuple[str, ...]


@dataclass
class Action:
    kind: str
    owner: str
    item: str
    description: str
    repeats: int
    minutes: int
    profit: int | None
    costs: dict[Resource, int]
    evidence: dict[str, Any]


def allocate(
    actions: list[Action], capacities: dict[Resource, int], minutes: int
) -> dict[str, Any]:
    remaining = dict(capacities)
    remaining[("time",)] = integer(minutes, "daily minutes", 1)
    queue = []
    touched_markets: set[Resource] = set()
    resale_markets: set[Resource] = set()
    skipped: Counter[str] = Counter()
    for a in sorted(
        actions,
        key=lambda a: (
            a.profit is None,
            -Fraction(a.profit or 0, a.minutes),
            -(a.profit or 0),
            a.kind,
            a.owner,
            a.item,
            a.description,
        ),
    ):
        costs = {**a.costs, ("time",): a.minutes}
        markets = {k[:3] for k in costs if k[0] == "listing"}
        if markets & resale_markets or (a.kind == "flip" and markets & touched_markets):
            skipped["resale requires untouched competing supply"] += 1
            continue
        count = min([a.repeats] + [remaining.get(k, 0) // v for k, v in costs.items() if v])
        if not count:
            for k, v in costs.items():
                if v > remaining.get(k, 0):
                    skipped["insufficient " + k[0]] += 1
            continue
        for k, v in costs.items():
            remaining[k] = remaining.get(k, 0) - v * count
        touched_markets.update(markets)
        if a.kind == "flip":
            resale_markets.update(markets)
        queue.append(
            {
                "kind": a.kind,
                "owner": a.owner,
                "item": a.item,
                "action": a.description,
                "repetitions": count,
                "minutes": a.minutes * count,
                "capital": sum(v * count for k, v in costs.items() if k[0] == "cash"),
                "projected_profit": None if a.profit is None else count * a.profit,
                "evidence": a.evidence,
            }
        )
    return {
        "queue": queue,
        "minutes_available": minutes,
        "minutes_used": minutes - remaining[("time",)],
        "capital_reserved": sum(a["capital"] for a in queue),
        "skips": dict(sorted(skipped.items())),
    }


class DailyPlanner:
    """Read one set of captures and share its resource limits across decision engines."""

    def __init__(
        self,
        db: sqlite3.Connection,
        config: dict[str, Any],
        as_of: int,
        inventory_hash: str | None,
        cache_hash: str | None,
    ):
        self.db = db
        self.as_of = epoch_seconds(as_of, "decision time")
        self.options = config.get("daily", {})
        self.durations = self.options.get("minutes_per_action", {})
        self.capacities: dict[Resource, int] = {}
        self.actions: list[Action] = []
        self.status: dict[str, Any] = {}
        self.cache_hash = cache_hash
        inv = db.execute(
            """SELECT id,import_hash FROM snapshots WHERE dataset='Syndicator'
                          AND (? IS NULL OR import_hash=?)""",
            (inventory_hash, inventory_hash),
        ).fetchall()
        if len(inv) != 1:
            raise DataError("select a single inventory capture for the daily queue")
        self.inventory_hash = inv[0]["import_hash"]
        self.cash = dict(
            db.execute("SELECT owner,copper FROM balances WHERE snapshot=?", (inv[0]["id"],))
        )

        speculative = [config[k] for k in ("flip", "craft", "de") if config.get(k)]
        experiments = [config[k] for k in ("craft", "de") if config.get(k)]
        for pool, policies, limit, used, default in (
            ("speculative", speculative, "speculative_limit", "speculative_outstanding", 10000),
            ("experiments", experiments, "exposure_limit", "outstanding", 2500),
        ):
            if policies:
                # These fields describe the same account pool from different workflows.
                self.capacities[("exposure", pool)] = (
                    max(
                        0,
                        min(integer(p.get(limit, default), limit) for p in policies)
                        - max(integer(p[used], used) for p in policies if used in p),
                    )
                    if all(used in p for p in policies)
                    else 0
                )

    def protect(self, owner: str, reserve: int) -> None:
        if owner not in self.cash or self.cash[owner] is None:
            self.capacities["cash", owner] = 0
        else:
            key = ("cash", owner)
            self.capacities[key] = min(
                self.capacities.get(key, self.cash[owner]),
                max(0, self.cash[owner] - integer(reserve, "cash reserve")),
            )

    def stock(self, scope: str, item: str, stack: int, buyout: int, available: int) -> Resource:
        key = ("listing", scope, item, str(stack), str(buyout))
        self.capacities[key] = max(self.capacities.get(key, 0), available)
        return key

    def bag_costs(
        self, owner: str, item: str, kind: str, units: int, released: int
    ) -> dict[Resource, int]:
        bag = ("bag", owner, item)
        release = ("release", kind, owner, item)
        self.capacities[bag] = max(self.capacities.get(bag, 0), released)
        self.capacities[release] = released
        return {bag: units, release: units}

    def duration(self, kind: str) -> int:
        return integer(self.durations.get(kind), f"daily.minutes_per_action.{kind}", 1)

    def trading(self, policy: dict[str, Any], kind: str) -> None:
        for field in ("scope", "owner", "cash_reserve", "budget"):
            if field not in policy:
                raise DataError(f"configure [{kind}].{field}")
        owner = policy["owner"]
        shared = dict(
            scope=policy["scope"],
            owner=owner,
            budget=policy["budget"],
            cash_reserve=policy["cash_reserve"],
            as_of=self.as_of,
            inventory_hash=self.inventory_hash,
            cache_hash=self.cache_hash,
            candidates_only=True,
        )
        self.protect(owner, policy["cash_reserve"])
        if kind == "vendor":
            plan = vendor_plan(
                self.db,
                **shared,
                max_age=policy.get("max_age_seconds", 900),
                exposure_limit=policy.get("exposure_limit", 15000),
                outstanding=policy.get("outstanding", 0),
                reserve_per_unit=policy.get("min_unit_profit", 50),
                max_buy_percent=policy.get("max_buy_percent", 90),
            )
            source = {
                "market": plan["market_evidence"],
                "cache": plan["item_evidence"],
                "inventory": plan["inventory_evidence"],
            }
        else:
            plan = resale_plan(self.db, **shared, policy=policy)
            source = plan["sources"]
        self.status[kind] = {
            "blockers": plan["blockers"],
            "examined": plan.get("examined_lot_groups", plan.get("examined_items", 0)),
            "rejections": plan["skips"],
            "sources": source,
        }
        self.capacities["exposure", kind] = plan.get("spend_limit") or 0
        for row in plan.get("candidates", []):
            item = f"i:{row['item']}"
            lot = self.stock(policy["scope"], item, row["stack"], row["buyout"], row["listings"])
            capital = row["buyout"] if kind == "vendor" else row["capital"]
            costs = {("cash", owner): capital, ("exposure", kind): capital, lot: 1}
            if kind == "flip":
                key: Resource = ("flip item", policy["scope"], item)
                self.capacities[key] = 1
                costs.update({key: 1, ("exposure", "speculative"): capital})
            self.actions.append(
                Action(
                    kind,
                    owner,
                    item,
                    "buy whole lot and vendor" if kind == "vendor" else "buy one lot for AH resale",
                    row["listings"] if kind == "vendor" else 1,
                    self.duration(kind),
                    row["profit_per_lot"] if kind == "vendor" else row["projected_profit"],
                    costs,
                    {**row, "sources": source, "recheck": plan["recheck"]},
                )
            )

    def crafting(self, policy: dict[str, Any]) -> None:
        owner = policy["owner"]
        self.protect(owner, policy["cash_reserve"])
        self.status["craft"] = {"blockers": [], "checks": []}
        try:
            book = recipe_book(self.db, policy["recipe_scope"], policy["crafter"], self.cache_hash)
            recipes = {r["craft"]: r for r in book["recipes"]}
            targets = self.options.get("craft_targets", sorted(recipes))
            if not isinstance(targets, list) or not all(isinstance(t, str) for t in targets):
                raise DataError("daily.craft_targets must be an array of TSM craft strings")
            for target in sorted(set(targets)):
                via = self.options.get("craft_via", {}).get(target, [])
                result = craft_cost(
                    self.db,
                    target=target,
                    batches=1,
                    via=via,
                    as_of=self.as_of,
                    policy=policy,
                    recipe_hash=book["import_hash"],
                    inventory_hash=self.inventory_hash,
                    budget=None,
                )
                self.capacities["budget", "craft"] = result["budget"]
                for scenario in result["scenarios"]:
                    blockers = list(scenario["blockers"])
                    readiness = {}
                    for step in scenario.get("steps", []):
                        craft = step["craft"]
                        observation = policy.get("readiness", {}).get(craft, {})
                        # The saved midpoint cannot verify an exact quantity in a multi-step plan.
                        if (
                            observation.get("recipe_hash") != book["import_hash"]
                            or observation.get("crafter") != book["crafter"]
                            or observation.get("ready") is not True
                            or not isinstance(observation.get("source"), str)
                            or not observation["source"].strip()
                            or type(observation.get("fixed_yield")) is not int
                            or observation["fixed_yield"] != recipes[craft]["midpoint_units"]
                            or not 0
                            <= self.as_of
                            - epoch_seconds(observation.get("observed_at"), "readiness time")
                            <= result["assumptions"]["scan_max_age"]
                        ):
                            blockers.append(
                                f"{craft}: confirm fixed yield, skill and tools on the crafter"
                            )
                        else:
                            readiness[craft] = observation
                    self.status["craft"]["checks"].append(
                        {
                            "target": target,
                            "via": scenario["via"],
                            "blockers": blockers,
                            "sources": result["sources"],
                            "projected_profit": scenario.get("projected_profit"),
                        }
                    )
                    if blockers:
                        continue
                    capital = scenario["capital"]
                    choice = ("recipe", owner, target)
                    self.capacities[choice] = 1
                    costs = {
                        ("cash", owner): capital,
                        ("budget", "craft"): capital,
                        ("exposure", "speculative"): capital,
                        ("exposure", "experiments"): capital,
                        choice: 1,
                    }
                    for item, qty in scenario["owned"].items():
                        costs.update(
                            self.bag_costs(
                                owner, item, "craft", qty, result["released_units"][item]
                            )
                        )
                    for item, quote in scenario["shopping"].items():
                        for lot_info in quote["lots"]:
                            stack, buyout = lot_info["stack"], lot_info["buyout"]
                            merchant = policy.get("merchant", {}).get(item, {})
                            merchant_qty = lot_info.get("merchant_count", 0)
                            available = lot_info["available"]
                            if merchant_qty:
                                key = ("merchant", policy["scope"], item, str(stack), str(buyout))
                                self.capacities[key] = merchant["available"]
                                costs[key] = merchant_qty
                                available -= merchant["available"]
                            auction_qty = lot_info["count"] - merchant_qty
                            if auction_qty:
                                costs[
                                    self.stock(policy["scope"], item, stack, buyout, available)
                                ] = auction_qty
                    self.actions.append(
                        Action(
                            "craft",
                            owner,
                            recipes[target]["output"],
                            "craft and list " + recipes[target]["name"],
                            1,
                            self.duration("craft") * sum(x["batches"] for x in scenario["steps"]),
                            scenario["projected_profit"],
                            costs,
                            {
                                **scenario,
                                "name": recipes[target]["name"],
                                "sources": result["sources"],
                                "readiness": readiness,
                                "recheck": result["recheck"],
                            },
                        )
                    )
        except DataError as exc:
            self.status["craft"]["blockers"].append(str(exc))

    def disenchanting(self, policy: dict[str, Any]) -> None:
        owner = policy["owner"]
        actor = policy["enchanter"]
        self.protect(owner, policy["cash_reserve"])
        if actor != owner and "enchanter_cash_reserve" in policy:
            self.protect(actor, policy["enchanter_cash_reserve"])
        self.status["de"] = {"checks": [], "blockers": []}
        items = self.options.get("de_items", sorted(policy.get("items", {})))
        if not items:
            self.status["de"]["blockers"].append("no item-specific Forever distribution configured")
        for item in sorted(set(items)):
            base = BASE_ITEM.fullmatch(item)
            if not base:
                raise DataError("daily.de_items requires base item strings")
            result = disenchant(
                self.db, int(base[1]), self.as_of, policy, self.inventory_hash, self.cache_hash
            )
            self.status["de"]["checks"].append(
                {"item": item, "blockers": result["blockers"], "sources": result["sources"]}
            )
            if result["status"] != "candidate":
                continue
            capital = result["capital"]
            buyout = result["observed_piece_buyout"]
            buyer_cost = buyout + result["assumptions"]["postage"]
            self.capacities["budget", "de"] = result["assumptions"]["budget"]
            costs = {
                ("cash", owner): buyer_cost,
                ("budget", "de"): capital,
                ("exposure", "experiments"): capital,
                ("exposure", "speculative"): capital,
                self.stock(policy["scope"], item, 1, buyout, 1): 1,
            }
            costs["cash", actor] = costs.get(("cash", actor), 0) + capital - buyer_cost
            self.actions.append(
                Action(
                    "de",
                    owner,
                    item,
                    "buy one verified piece for disenchanting",
                    1,
                    self.duration("de"),
                    result["conservative_profit"],
                    costs,
                    result,
                )
            )

    def holdings(self, policy: dict[str, Any], de_policy: dict[str, Any] | None) -> None:
        view = holdings(
            self.db, policy, self.as_of, self.inventory_hash, self.cache_hash, de_policy
        )
        for owner, reserve in policy.get("cash_reserves", {}).items():
            self.protect(owner, reserve)
        self.status["mail"] = {
            "review": view["mail_review"],
            "issues": view["issues"],
            "sources": view["sources"],
        }
        self.status["held gear"] = {
            "checks": [
                {
                    "item": r["item"],
                    "owner": r["owner"],
                    "blockers": r["blockers"],
                    "sources": r["sources"],
                }
                for r in view["held_gear"]
            ]
        }
        for result in view["held_gear"]:
            if result["status"] != "candidate":
                continue
            owner = result["owner"]
            actor = result["enchanter"]
            item = result["item"]
            self.capacities["budget", "de"] = result["assumptions"]["budget"]
            costs = self.bag_costs(owner, item, "held gear", 1, 1)
            costs.update(
                {
                    ("cash", owner): result["buyer_cost"],
                    ("budget", "de"): result["capital"],
                    ("exposure", "experiments"): result["exposure"],
                    ("exposure", "speculative"): result["exposure"],
                }
            )
            costs["cash", actor] = costs.get(("cash", actor), 0) + result["posting_capital"]
            minutes = self.duration("de") + (self.duration("mail") if owner != actor else 0)
            self.actions.append(
                Action(
                    "held gear",
                    owner,
                    item,
                    "mail and disenchant one released piece"
                    if owner != actor
                    else "disenchant one released piece",
                    1,
                    minutes,
                    result["conservative_profit"],
                    costs,
                    result,
                )
            )
        for row in view["mail_queue"]:
            owner = row["owner"]
            item = row["item"]
            self.actions.append(
                Action(
                    "mail",
                    owner,
                    item,
                    "mail released surplus",
                    1,
                    self.duration("mail"),
                    None,
                    {
                        ("cash", owner): row["postage"],
                        **self.bag_costs(owner, item, "mail", row["units"], row["units"]),
                    },
                    row,
                )
            )
        for position in view["positions"]:
            compare = position.get("sale_comparison")
            if not compare:
                continue
            owner = position["owner"]
            item = position["item"]
            ah = compare["ah"]
            sell_at_ah = ah["net"] > compare["vendor"]
            if max(ah["net"], compare["vendor"]) <= 0:
                continue
            costs = self.bag_costs(owner, item, "sell", compare["units"], position["released"])
            costs["cash", owner] = (
                ah["lost_deposits"] + ah["returned_deposits"] if sell_at_ah else 0
            )
            self.actions.append(
                Action(
                    "sell",
                    owner,
                    item,
                    "list released surplus" if sell_at_ah else "vendor released surplus",
                    1,
                    self.duration("sell"),
                    None,
                    costs,
                    {
                        **compare,
                        "name": position["name"],
                        "sources": view["sources"],
                        "recheck": view["recheck"],
                    },
                )
            )


def daily(
    db: sqlite3.Connection,
    config: dict[str, Any],
    minutes: int,
    as_of: int,
    inventory_hash: str | None,
    cache_hash: str | None,
) -> dict[str, Any]:
    planner = DailyPlanner(db, config, as_of, inventory_hash, cache_hash)
    for kind in ("vendor", "flip"):
        if kind in config:
            planner.trading(config[kind], kind)
    if "craft" in config:
        planner.crafting(config["craft"])
    if "de" in config:
        planner.disenchanting(config["de"])
    if "holdings" in config:
        planner.holdings(config["holdings"], config.get("de"))
    report = {
        **allocate(planner.actions, planner.capacities, minutes),
        "policy_version": 2,
        "as_of": as_of,
        "status": planner.status,
        "inventory_hash": planner.inventory_hash,
        "time_assumptions": planner.durations,
        "limits": [
            {"resource": list(k), "available": v}
            for k, v in sorted(planner.capacities.items())
            if k[0] in ("cash", "exposure", "budget")
        ],
        "configuration_hash": hashlib.sha256(
            json.dumps(
                {
                    k: config[k]
                    for k in ("vendor", "flip", "craft", "de", "holdings", "daily")
                    if k in config
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest(),
    }
    report["run_id"] = hashlib.sha256(
        json.dumps(report, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return report


def daily_markdown(plan: dict[str, Any]) -> str:
    from .reports import stamp

    lines = [
        "# Manual daily queue",
        "",
        f"{stamp(plan['as_of'])}. {plan['minutes_used']} of {plan['minutes_available']} minutes allocated. Reserved capital {plan['capital_reserved']}c.",
        "",
    ]
    if CREDIT in json.dumps(plan):
        lines.extend([CREDIT, ""])
    if not plan["queue"]:
        lines.extend(["No qualifying actions.", ""])
    for job in plan["queue"]:
        e = job["evidence"]
        lines += [
            f"## {job['owner']} · {job['action']}",
            "",
            f"{e.get('name', job['item'])} ({job['item']}). Allow {job['minutes']} minutes. Reserve {job['capital']}c.",
        ]
        if job["kind"] in ("vendor", "flip"):
            lines.append(
                f"Buy {job['repetitions']} whole lot(s) of {e['stack']} at {e['buyout']}c per lot. Ceiling {e.get('ceiling', e.get('buyout_ceiling'))}c per lot."
            )
            if job["kind"] == "flip":
                lines.append(f"Conditional posting target {e['target_unit']}c per unit.")
        if job["kind"] == "craft":
            for item, quote in e["shopping"].items():
                for lot in quote["lots"]:
                    lines.append(
                        f"- Source {lot['count']} lot(s) of {lot['stack']} × {item} at {lot['buyout']}c per lot ({lot.get('merchant_count', 0)} from merchant)."
                    )
            for item, qty in e["owned"].items():
                lines.append(f"- Consume {qty} × {item} from released bag stock.")
            for step in e["steps"]:
                lines.append(
                    f"- Perform {step['batches']} × {step['craft']} for {step['midpoint_units_produced']} × {step['output']}."
                )
            lines.append(f"Conditional posting target {e['output_sale']['unit_target']}c per unit.")
        if job["kind"] == "de":
            lines.append(
                f"Verify buyout {e['observed_piece_buyout']}c. Disenchant on {e['enchanter']}. Worst modeled profit {e['worst_profit']}c. Loss probability {e['loss_probability_bps']} basis points."
            )
        if job["kind"] == "held gear":
            lines.append(
                f"Use bag slot {e['slot']}. Enchanter {e['enchanter']}. Foregone intact value {e['foregone_intact_value']}c. Postage {e['buyer_cost']}c. Worst modeled profit {e['worst_profit']}c."
            )
        if job["kind"] == "mail":
            lines.append(f"Send {e['units']} units to {e['recipient']}. Postage {e['postage']}c.")
        if job["kind"] == "sell":
            lines.append(
                f"Release {e['units']} units. Vendor {e['vendor']}c or conditional AH net {e['ah']['net']}c."
            )
        if job["projected_profit"] is not None:
            lines.append(f"Projected profit {job['projected_profit']}c.")
        lines.extend([e.get("recheck", "Verify recipient, slots and postage in game."), ""])
    for kind, state in plan["status"].items():
        for reason in state.get("blockers", []):
            lines.append(f"- {kind} blocked by {reason}.")
        if state.get("examined") is not None:
            lines.append(f"- {kind} examined {state['examined']}.")
        if state.get("checks"):
            counts = Counter(reason for r in state["checks"] for reason in r["blockers"])
            lines.append(
                f"- {kind} evaluated {len(state['checks'])} scenarios, {sum(bool(r['blockers']) for r in state['checks'])} blocked."
            )
            for reason, count in counts.most_common(3):
                lines.append(f"  - {reason} ({count})")
    for row in plan["status"].get("mail", {}).get("review", []):
        lines.append(f"- Review surplus {row['name']} on {row['owner']} before mailing.")
    return "\n".join([*lines, "", f"Run ID {plan['run_id']}."])
