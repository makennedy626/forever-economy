import argparse
import json
import sqlite3
import sys
import tomllib
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path

from .ingest import import_file, source_for
from .lots import observed_lots
from .lua import DataError
from .reports import markdown, md_table, report, rows
from .storage import connect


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
        with closing(connect(path, readonly=args.command != "ingest")) as db:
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
            db.execute("BEGIN")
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
