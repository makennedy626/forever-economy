import argparse
import json
import re
import sqlite3
import sys
import time
import tomllib
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path
from typing import Any

from .craft_cost import craft_cost
from .daily import daily, daily_markdown
from .disenchant import disenchant
from .holdings import holdings
from .ingest import import_file, source_for
from .lots import observed_lots
from .lua import DataError
from .ownership import recipe_evidence
from .performance import ACTIVITIES, performance, record_activity
from .public_prices import CREDIT
from .recipes import recipe_book
from .reports import markdown, md_table, report, resale_markdown, rows, vendor_markdown
from .resale import resale_plan
from .storage import connect
from .vendor import vendor_plan


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read locally saved WoW Forever economy evidence.")
    parser.add_argument("--db", type=Path)
    parser.add_argument("--config", type=Path, help="TOML file with database and inbox paths")
    subs = parser.add_subparsers(dest="command", required=True)
    ingest = subs.add_parser("ingest")
    ingest.add_argument("paths", nargs="*", type=Path)
    lots = subs.add_parser("lots", help="Read observed exact-stack buyouts for an item")
    lots.add_argument("item", type=int)
    lots.add_argument("--scope", required=True, help="native Journal market scope")
    lots.add_argument("--format", choices=("json", "markdown"), default="markdown")
    offers = subs.add_parser(
        "opportunities", help="Evaluate observed auction lots for manual trading"
    )
    offers.add_argument("--kind", choices=["vendor", "flip"], default="vendor")
    offers.add_argument("--scope", help="native Journal scope")
    offers.add_argument("--owner", help="Syndicator character-realm key")
    offers.add_argument(
        "--item", type=int, help="focus on one item and include rejected lot groups"
    )
    offers.add_argument("--as-of", type=int, help="decision time, UTC epoch seconds (default now)")
    offers.add_argument("--budget", type=int, help="maximum copper to allocate")
    offers.add_argument("--cash-reserve", type=int, help="protected character cash in copper")
    offers.add_argument("--inventory-hash")
    offers.add_argument("--cache-hash")
    offers.add_argument("--format", choices=("markdown", "json"), default="markdown")
    crafts = subs.add_parser("crafts", help="Inspect learned inputs and saved output estimates")
    crafts.add_argument("--scope", required=True, help="native TSM faction-realm")
    crafts.add_argument("--crafter", required=True, help="TSM character name")
    crafts.add_argument("--recipe-hash", help="select one untimed TSM export")
    crafts.add_argument("--format", choices=("markdown", "json"), default="markdown")
    ownership = subs.add_parser(
        "recipe-evidence", help="Compare named TSM and Journal learned spell observations"
    )
    ownership.add_argument("--scope", required=True)
    ownership.add_argument("--crafter", required=True)
    ownership.add_argument("--spell", action="append", type=int, default=[])
    ownership.add_argument("--recipe-hash")
    ownership.add_argument("--journal-hash")
    ownership.add_argument("--format", choices=("markdown", "json"), default="markdown")
    cost = subs.add_parser(
        "craft-cost", help="Compare the cash and economic cost of a learned craft"
    )
    cost.add_argument("craft", help="TSM craft string")
    cost.add_argument("--batches", type=int, default=1)
    cost.add_argument(
        "--via", action="append", default=[], help="craft this intermediate on the comparison route"
    )
    cost.add_argument("--recipe-hash")
    cost.add_argument("--inventory-hash")
    cost.add_argument("--as-of", type=int)
    cost.add_argument("--budget", type=int)
    cost.add_argument("--format", choices=("markdown", "json"), default="markdown")
    de = subs.add_parser(
        "disenchant", help="Model a single observed gear purchase and its possible outcomes"
    )
    de.add_argument("item", type=int)
    de.add_argument("--as-of", type=int)
    de.add_argument("--inventory-hash")
    de.add_argument("--cache-hash")
    de.add_argument("--format", choices=("markdown", "json"), default="markdown")
    for name in ("holdings", "mail-queue"):
        sub = subs.add_parser(
            name, help="Review eligible bag value and configured surplus transfers"
        )
        sub.add_argument("--as-of", type=int)
        sub.add_argument("--inventory-hash")
        sub.add_argument("--cache-hash")
        sub.add_argument("--format", choices=("markdown", "json"), default="markdown")
    day = subs.add_parser("daily", help="Fit manual economic actions into a time and cash budget")
    day.add_argument("--minutes", type=int, required=True)
    day.add_argument("--save", action="store_true", help="archive this exact decision run locally")
    runs = subs.add_parser("daily-run", help="Read the saved daily run or list run IDs")
    runs.add_argument("run_id", nargs="?")
    runs.add_argument("--format", choices=("json", "markdown"), default="markdown")
    day.add_argument("--as-of", type=int)
    day.add_argument("--inventory-hash")
    day.add_argument("--cache-hash")
    day.add_argument("--format", choices=("markdown", "json"), default="markdown")
    log = subs.add_parser("log-time", help="Record a manual economic activity interval locally")
    log.add_argument("--start", type=int, required=True)
    log.add_argument("--minutes", type=int, required=True)
    log.add_argument("--activity", choices=ACTIVITIES, required=True)
    perf = subs.add_parser("performance", help="Summarize observed trading and manual active time")
    perf.add_argument("--as-of", type=int, help="exclusive period end in epoch seconds")
    perf.add_argument("--days", type=int, default=7)
    perf.add_argument("--basis", choices=("fifo", "lifo"), default="fifo")
    perf.add_argument("--format", choices=("json", "markdown"), default="markdown")
    for name in ("account", "ledger", "status", "report", "inventory"):
        sub = subs.add_parser(name)
        sub.add_argument("--format", choices=("json", "markdown"), default="markdown")
        sub.add_argument("--inventory-hash", help="explicitly select an untimed Syndicator export")
    args = parser.parse_args(argv)
    try:
        config = {}
        base = Path.cwd()
        if args.config:
            with args.config.open("rb") as f:
                config = tomllib.load(f)
            base = args.config.resolve().parent
        path = args.db or base / config.get("database", "data/economy.sqlite")
        if args.command != "ingest" and not path.is_file():
            raise DataError("database missing; run ingest first")
        save_run = args.command == "daily" and args.save
        with closing(
            connect(path, readonly=args.command not in ("ingest", "log-time") and not save_run)
        ) as db:
            if args.command == "ingest":
                paths: set[Path] = set()
                for entry in args.paths or [base / config.get("inbox", "data/inbox")]:
                    if entry.is_dir():
                        paths.update(p.resolve() for p in entry.iterdir() if source_for(p))
                    else:
                        paths.add(entry.resolve())
                if not paths:
                    raise DataError("no recognized exports")
                failed = False
                for export in sorted(paths):
                    try:
                        print(f"{export.name}: {import_file(db, export)}")
                    except (OSError, DataError) as exc:
                        failed = True
                        print(f"{export.name}: {exc}", file=sys.stderr)
                return int(failed)
            if args.command == "log-time":
                print(record_activity(db, args.start, args.minutes, args.activity))
                return 0
            db.execute("BEGIN IMMEDIATE" if save_run else "BEGIN")
            if (
                args.format == "markdown"
                and args.command
                in {
                    "opportunities",
                    "holdings",
                    "mail-queue",
                    "craft-cost",
                    "disenchant",
                }
                and db.execute(
                    "SELECT 1 FROM snapshots WHERE dataset LIKE 'Public AUCTIONDB_%' LIMIT 1"
                ).fetchone()
            ):
                print(CREDIT + "\n")
            if args.command == "daily-run":
                if args.run_id:
                    saved = db.execute(
                        "SELECT report FROM daily_runs WHERE run_id=?", (args.run_id,)
                    ).fetchone()
                    if not saved:
                        raise DataError("unknown daily run")
                    print(
                        saved[0] if args.format == "json" else daily_markdown(json.loads(saved[0]))
                    )
                else:
                    history = rows(
                        db, "SELECT run_id,as_of FROM daily_runs ORDER BY as_of DESC,run_id"
                    )
                    print(
                        json.dumps(history, sort_keys=True, indent=2)
                        if args.format == "json"
                        else "\n".join(
                            md_table(
                                ["Run ID", "Decision epoch"],
                                [[r["run_id"], r["as_of"]] for r in history],
                            )
                        )
                    )
                return 0
            if args.command == "daily":
                day_plan = daily(
                    db,
                    config,
                    args.minutes,
                    int(time.time()) if args.as_of is None else args.as_of,
                    args.inventory_hash,
                    args.cache_hash,
                )
                raw = json.dumps(day_plan, indent=2, sort_keys=True)
                if save_run:
                    db.execute(
                        "INSERT INTO daily_runs VALUES(?,?,?,?) ON CONFLICT(run_id) DO NOTHING",
                        (day_plan["run_id"], day_plan["as_of"], day_plan["inventory_hash"], raw),
                    )
                    db.commit()
                print(raw if args.format == "json" else daily_markdown(day_plan))
                return 0
            if args.command == "performance":
                end = int(time.time()) if args.as_of is None else args.as_of
                item = performance(db, max(0, end - 86400 * args.days), end, args.basis)
                if args.format == "json":
                    print(json.dumps(item, indent=2, sort_keys=True))
                else:
                    print(
                        f"# Observed trading performance\n\nPeriod [{item['start']}, {end}) with {args.basis.upper()} basis.\n"
                    )
                    print(
                        "\n".join(
                            md_table(
                                ["Measure", "Value"],
                                [
                                    ["Verified trade profit (c)", item["verified_trade_profit"]],
                                    ["Losses on verified trades (c)", item["realized_losses"]],
                                    [
                                        "Sales without verified profit",
                                        item["sales_without_verified_profit"],
                                    ],
                                    [
                                        "Verified profit after recorded postage (c)",
                                        item["verified_profit_after_postage"],
                                    ],
                                    [
                                        "Open observed purchase basis (c)",
                                        item["purchase_basis_still_open"],
                                    ],
                                    ["Mean days to sale", item["mean_days_to_sale"]],
                                    ["Observed inventory turnover", item["turnover"]],
                                    ["Logged active seconds", item["active_seconds"]],
                                    [
                                        "Verified trade copper per active minute",
                                        item["verified_trade_copper_per_active_minute"],
                                    ],
                                ],
                            )
                        )
                    )
                return 0
            if args.command == "disenchant":
                estimate = disenchant(
                    db,
                    args.item,
                    int(time.time()) if args.as_of is None else args.as_of,
                    config.get("de", {}),
                    args.inventory_hash,
                    args.cache_hash,
                )
                if args.format == "json":
                    print(json.dumps(estimate, indent=2, sort_keys=True))
                else:
                    print(
                        f"# Disenchant {estimate['item']}\n\nStatus {estimate['status']}. Observed single-piece buyout (c) {estimate['observed_piece_buyout']}.\n"
                    )
                    for reason in estimate["blockers"]:
                        print(f"- {reason}")
                    if "expected_profit_copper" in estimate:
                        print(
                            f"\nExpected profit {estimate['expected_profit_copper']}c. Worst outcome {estimate['worst_profit']}c. Loss probability {estimate['loss_probability_bps']} basis points."
                        )
                    print("\n" + estimate["recheck"])
                return 0
            if args.command in ("holdings", "mail-queue"):
                view = holdings(
                    db,
                    config.get("holdings", {}),
                    int(time.time()) if args.as_of is None else args.as_of,
                    args.inventory_hash,
                    args.cache_hash,
                    config.get("de"),
                )
                if args.command == "mail-queue":
                    view = {
                        k: view[k]
                        for k in (
                            "as_of",
                            "scope",
                            "mail_queue",
                            "held_gear",
                            "mail_review",
                            "postage",
                            "sources",
                            "assumptions",
                            "recheck",
                            "issues",
                        )
                    }
                if args.format == "json":
                    print(json.dumps(view, indent=2, sort_keys=True))
                else:
                    print(
                        "# "
                        + ("Holdings" if args.command == "holdings" else "Manual mail queue")
                        + "\n"
                    )
                    if "positions" in view:
                        value = view["account_valuation"]
                        worth = value["cash_plus_priced_assets"]
                        if worth:
                            print(
                                f"Cash plus priced bag and bank assets: {worth[0]}c at NPC payouts to {worth[1]}c under modeled sales. Unpriced units: {value['unpriced_units']}.\n"
                            )
                        print(
                            f"Cash {view['cash']}c. NPC value of priced bags {view['bag_vendor_value']}c. Conditional sale value {view['bag_scenario_value']}c.\n"
                        )
                        print(
                            "\n".join(
                                md_table(
                                    ["Owner", "Item", "Units", "NPC (c)", "AH net (c)", "Decision"],
                                    [
                                        [
                                            r["owner"],
                                            r["name"],
                                            r["units"],
                                            r["vendor"],
                                            r["ah"]["net"] if r["ah"] else None,
                                            r["decision"],
                                        ]
                                        for r in view["positions"]
                                    ],
                                )
                            )
                        )
                    print(
                        f"Confirmed surplus transfers {len(view['mail_queue'])}. Estimated postage {view['postage']}c.\n"
                    )
                    for r in view["mail_queue"]:
                        print(
                            f"- {r['owner']} mails {r['units']} × {r['name']} to {r['recipient']} for {r['postage']}c."
                        )
                    for r in view["held_gear"]:
                        if r["status"] == "candidate" and r["owner"] != r["enchanter"]:
                            print(
                                f"- Conditional gear transfer: {r['owner']} to {r['enchanter']}, 1 × {r['name']}. Check the daily queue for shared allocation before mailing."
                            )
                    for r in view["mail_review"]:
                        print(
                            f"- {r['owner']} holds {r['units']} × {r['name']}. Confirm surplus before mailing to {r['recipient']}."
                        )
                    print("\n" + view["recheck"])
                return 0
            if args.command == "craft-cost":
                plan = craft_cost(
                    db,
                    target=args.craft,
                    batches=args.batches,
                    via=args.via,
                    policy=config.get("craft", {}),
                    as_of=int(time.time()) if args.as_of is None else args.as_of,
                    recipe_hash=args.recipe_hash,
                    inventory_hash=args.inventory_hash,
                    budget=args.budget,
                )
                if args.format == "json":
                    print(json.dumps(plan, indent=2, sort_keys=True))
                else:
                    print(f"# Craft cost for {args.craft} on {plan['crafter']}\n")
                    print(f"Spend limit {plan['spend_limit']}c. Decision epoch {plan['as_of']}.\n")
                    for route in plan["scenarios"]:
                        print(
                            "## "
                            + (
                                "Make intermediates " + ", ".join(route["via"])
                                if route["via"]
                                else "Buy missing inputs"
                            )
                            + "\n"
                        )
                        for step in route.get("steps", []):
                            print(
                                f"- {step['batches']} × {step['craft']} gives an estimated {step['midpoint_units_produced']} × {step['output']}."
                            )
                            skill = step["progression"]
                            observed = (
                                f"{skill['observed_level']}/{skill['observed_cap']}"
                                if skill["observed_cap"] is not None
                                else "unknown"
                            )
                            print(
                                f"  {skill['profession']} skill in the saved capture was {observed}. Expected skill gain is unknown."
                            )
                        for item, quote in route["shopping"].items():
                            print(
                                f"- {item} needs {quote['required']} units. Buy {quote['bought']} for {quote['cash']}c."
                            )
                        for item, value in route["owned_value"].items():
                            print(f"- Use {route['owned'][item]} × {item}, valued at {value}c.")
                        print(
                            f"\nCash for inputs (c) {route.get('cash_for_inputs') if route.get('cash_for_inputs') is not None else 'unknown'}."
                        )
                        for item, price in route.get("cached_merchant_unit_copper", {}).items():
                            print(
                                f"Merchant cache shows {price}c per {item}. Verify package size, stock and current price."
                            )
                        if route.get("personal_use"):
                            print(
                                f"Buying the estimated output requires {route['personal_use']['buy_finished']['cash']}c."
                            )
                        if "projected_profit" in route:
                            print(
                                f"Projected profit {route['projected_profit']}c. ROI {route['roi_percent']}%."
                            )
                        for reason in route["blockers"]:
                            print(f"- Blocked by {reason}.")
                        print()
                    print(plan["recheck"] + "\n")
                    for name, source in plan["sources"].items():
                        print(
                            f"- {name} {source.get('hash', source.get('reference'))} at {source.get('epoch', 'unknown time')}"
                        )
                return 0
            if args.command == "recipe-evidence":
                evidence = recipe_evidence(
                    db, args.scope, args.crafter, args.spell, args.recipe_hash, args.journal_hash
                )
                if args.format == "json":
                    print(json.dumps(evidence, indent=2, sort_keys=True))
                else:
                    print(
                        f"# Learned spell evidence for {args.crafter}\n\n{evidence['identity_evidence']}. Matched Journal owners {evidence['matched_journal_keys']} of {evidence['journal_owner_keys']}.\n"
                    )
                    print(
                        "\n".join(
                            md_table(
                                ["Spell", "Ownership", "TSM recipe", "Journal profession"],
                                [
                                    [
                                        r["spell"],
                                        r["ownership"],
                                        ", ".join(v["name"] for v in r["tsm_records"]),
                                        ", ".join(r["journal_professions"]),
                                    ]
                                    for r in evidence["spells"]
                                ],
                            )
                        )
                    )
                return 0
            if args.command == "crafts":
                book = recipe_book(db, args.scope, args.crafter, args.recipe_hash)
                if args.format == "json":
                    print(json.dumps(book, indent=2, sort_keys=True))
                else:
                    print(f"# Saved recipes for {args.crafter} in {args.scope}\n")
                    print(f"Source {book['import_hash']} at {book['field_path']}.\n")
                    print(
                        "Yield is the rounded-down midpoint of the client range. Check actual yield, tools and readiness in game.\n"
                    )
                    print(
                        "\n".join(
                            md_table(
                                [
                                    "Profession",
                                    "Recipe",
                                    "Craft",
                                    "Output",
                                    "Midpoint yield",
                                    "Inputs",
                                    "Cooldown",
                                ],
                                [
                                    [
                                        r["profession"],
                                        r["name"],
                                        r["craft"],
                                        r["output"],
                                        r["midpoint_units"],
                                        ", ".join(
                                            f"{units} × {key}" for key, units in r["inputs"].items()
                                        ),
                                        r["cooldown"],
                                    ]
                                    for r in book["recipes"]
                                ],
                            )
                        )
                    )
                return 0
            if args.command == "opportunities":
                policy = config.get(args.kind, {})

                def option(key: str) -> Any:
                    value = getattr(args, key)
                    if value is None:
                        value = policy.get(key)
                    if value is None:
                        raise DataError(f"provide --{key.replace('_', '-')} or [{args.kind}].{key}")
                    return value

                shared: dict[str, Any] = dict(
                    scope=option("scope"),
                    owner=option("owner"),
                    budget=option("budget"),
                    cash_reserve=option("cash_reserve"),
                    as_of=int(time.time()) if args.as_of is None else args.as_of,
                    item=args.item,
                    inventory_hash=args.inventory_hash,
                    cache_hash=args.cache_hash,
                )
                if args.kind == "flip":
                    plan = resale_plan(db, **shared, policy=policy)
                else:
                    plan = vendor_plan(
                        db,
                        **shared,
                        max_age=policy.get("max_age_seconds", 900),
                        exposure_limit=policy.get("exposure_limit", 15000),
                        outstanding=policy.get("outstanding", 0),
                        reserve_per_unit=policy.get("min_unit_profit", 50),
                        max_buy_percent=policy.get("max_buy_percent", 90),
                    )
                if args.format == "json":
                    print(json.dumps(plan, sort_keys=True, indent=2))
                else:
                    print(vendor_markdown(plan) if args.kind == "vendor" else resale_markdown(plan))
                return 0
            if args.command == "lots":
                book = observed_lots(db, args.scope, args.item)
                if args.format == "json":
                    print(json.dumps(book, indent=2, sort_keys=True))
                else:
                    print(f"# Saved lots for item {args.item} in {args.scope}\n")
                    print(
                        f"Observed at epoch {book['epoch']}. Source SHA-256 {book['import_hash']}.\n"
                    )
                    print("Verify seller, variant and availability in-game before purchase.\n")
                    print(
                        "\n".join(
                            md_table(
                                ["Units per lot", "Whole-lot buyout (c)", "Observed listings"],
                                [[r["stack"], r["buyout"], r["listings"]] for r in book["lots"]],
                            )
                        )
                    )
                return 0
            data = report(db, args.inventory_hash)
            if args.command == "inventory":
                a = data["account"]
                if not a["snapshot"]:
                    raise DataError(a["state"])
                items = rows(
                    db,
                    """SELECT owner,location,slot,item_id,variant,link,units,bound FROM inventory i
                             JOIN snapshots s ON s.id=i.snapshot WHERE s.import_hash=?
                             ORDER BY owner,location,slot""",
                    (a["snapshot"],),
                )
                if args.format == "json":
                    for entry in items:
                        for key in ("variant", "link"):
                            if entry[key]:
                                entry[key] = re.sub(
                                    r"Player-[0-9]+-[0-9A-Fa-f]+", "[creator withheld]", entry[key]
                                )
                    print(json.dumps(items, indent=2, sort_keys=True))
                else:
                    print(
                        "\n".join(
                            md_table(
                                ["Owner", "Location", "Slot", "Item", "Units", "Bound"],
                                [
                                    [
                                        r[k]
                                        for k in (
                                            "owner",
                                            "location",
                                            "slot",
                                            "item_id",
                                            "units",
                                            "bound",
                                        )
                                    ]
                                    for r in items
                                ],
                            )
                        )
                    )
            elif args.format == "json":
                section = {"status": "market"}.get(args.command, args.command)
                print(
                    json.dumps(
                        data if section == "report" else data[section], indent=2, sort_keys=True
                    )
                )
            else:
                print(markdown(data, args.command), end="")
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(f"forever-economy: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
