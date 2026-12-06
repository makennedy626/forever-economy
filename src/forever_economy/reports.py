import json
import sqlite3
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from .ledger import ledger
from .lua import DataError
from .public_prices import CREDIT


def rows(db: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    return [dict(r) for r in db.execute(sql, params)]


def stamp(epoch: int | None) -> str:
    if epoch is None:
        return "unknown"
    return (
        datetime.fromtimestamp(epoch, UTC)
        .astimezone(ZoneInfo("America/Chicago"))
        .strftime("%Y-%m-%d %H:%M:%S %Z")
    )


def account(db: sqlite3.Connection, digest: str | None = None) -> dict[str, Any]:
    snapshots = rows(
        db, "SELECT id,import_hash FROM snapshots WHERE dataset='Syndicator' ORDER BY import_hash"
    )
    if digest is not None:
        snapshots = [s for s in snapshots if s["import_hash"] == digest]
        if not snapshots:
            raise DataError("selected Syndicator hash is unavailable")
    if len(snapshots) != 1:
        return {
            "state": "choose --inventory-hash from the manifest" if snapshots else "missing export",
            "balances": [],
            "locations": [],
            "total": None,
            "snapshot": None,
        }
    sid = snapshots[0]["id"]
    balances = rows(
        db,
        "SELECT character,realm,faction,copper FROM balances WHERE snapshot=? ORDER BY owner",
        (sid,),
    )
    locations = rows(
        db,
        """SELECT location,count(*) AS slots,sum(units) AS units,
                    sum(CASE WHEN bound=1 THEN units ELSE 0 END) AS bound_units
                    FROM inventory WHERE snapshot=? GROUP BY location ORDER BY location""",
        (sid,),
    )
    return {
        "state": "observed, capture time unknown",
        "snapshot": snapshots[0]["import_hash"],
        "balances": balances,
        "locations": locations,
        "total": sum(b["copper"] for b in balances)
        if balances and all(b["copper"] is not None for b in balances)
        else None,
    }


def market(db: sqlite3.Connection) -> dict[str, Any]:
    sources = rows(
        db,
        """SELECT dataset,scope,epoch,records,import_hash,tied,info FROM latest
                   WHERE dataset NOT LIKE 'TSM %' AND dataset NOT IN ('Armory','Syndicator')
                   ORDER BY dataset,scope""",
    )
    for s in sources:
        s["info"] = json.loads(s["info"])
    prices = rows(
        db,
        """SELECT scope,dataset,metric,value,epoch FROM prices p JOIN latest s
                    ON s.id=p.snapshot WHERE p.item='i:6217' ORDER BY scope,dataset,metric""",
    )
    coverage = rows(
        db,
        """SELECT scope,count(*) AS items,count(ladder) AS ladders,
                      count(issue) AS flagged FROM scan_items i JOIN latest s ON s.id=i.snapshot
                      GROUP BY scope ORDER BY scope""",
    )
    issues = rows(
        db,
        """SELECT scope,item,quantity,issue,
                 (SELECT sum(json_extract(value,'$[1]')) FROM json_each(i.ladder)) AS ladder_units
                 FROM scan_items i JOIN latest s ON s.id=i.snapshot WHERE issue IS NOT NULL
                 ORDER BY scope,item""",
    )
    examples = rows(
        db,
        """SELECT scope,item,min_unit,quantity,listings,ladder,issue FROM scan_items i
                    JOIN latest s ON s.id=i.snapshot WHERE item IN (6217,255727) ORDER BY scope,item""",
    )
    for row in examples:
        if row["ladder"] is not None:
            row["ladder"] = json.loads(row["ladder"])
    return {
        "sources": sources,
        "rod_prices": prices,
        "item_caches": rows(
            db,
            """SELECT c.import_hash,c.build,c.error,count(m.item) AS items
                  FROM item_caches c LEFT JOIN item_metadata m ON m.import_hash=c.import_hash
                  GROUP BY c.import_hash ORDER BY c.import_hash""",
        ),
        "journal_coverage": coverage,
        "journal_issues": issues,
        "journal_samples": examples,
    }


def report(db: sqlite3.Connection, digest: str | None = None) -> dict[str, Any]:
    profiles = rows(db, "SELECT epoch,scope,info FROM latest WHERE dataset='Armory' ORDER BY scope")
    for profile in profiles:
        profile["info"] = json.loads(profile["info"])
    return {
        "policy_version": 1,
        "account": account(db, digest),
        "ledger": ledger(db),
        "market": market(db),
        "armory": profiles,
        "manifest": rows(
            db, "SELECT source,hash,size,parser_version,status FROM imports ORDER BY source,hash"
        ),
        "opportunities": {
            "qualified": None,
            "state": "Run opportunities with a market scope, trading character and protected cash reserve.",
        },
    }


def md_table(headers: list[str], values: list[list[Any]]) -> list[str]:
    def cell(v: Any) -> str:
        return "unknown" if v is None else str(v).replace("|", r"\|").replace("\n", " ")

    return [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join(["---"] * len(headers)) + " |",
        *["| " + " | ".join(cell(x) for x in row) + " |" for row in values],
        "",
    ]


def markdown(data: dict[str, Any], section: str = "report") -> str:
    lines = [
        "# Forever Economy · " + ("account and market report" if section == "report" else section),
        "",
    ]
    if section in ("account", "report"):
        a = data["account"]
        lines += ["## Character cash", "", f"Snapshot {a['state']}.", ""]
        lines += md_table(
            ["Character", "Realm", "Faction", "Copper"],
            [[b[k] for k in ("character", "realm", "faction", "copper")] for b in a["balances"]],
        )
        total = a["total"]
        if total is not None:
            lines += [
                f"**Total {total:,}c ({total // 10000}g {total // 100 % 100}s {total % 100}c).**",
                "",
            ]
        lines += ["### Inventory by location", ""]
        lines += md_table(
            ["Location", "Occupied slots", "Units", "Bound units"],
            [list(x.values()) for x in a["locations"]],
        )
        lines += [
            "Counts include equipment and outstanding auction observations. Sale eligibility requires a separate review.",
            "",
        ]
        if data["armory"]:
            lines += ["### Armory observations", ""]
            lines += md_table(
                ["Character", "Level", "Primary professions", "Updated (Central)"],
                [
                    [
                        p["info"]["character"],
                        p["info"]["level"],
                        ", ".join(
                            f"{k} {v[0]}/{v[1]}"
                            for k, v in p["info"]["primary_professions"].items()
                        ),
                        stamp(p["epoch"]),
                    ]
                    for p in data["armory"]
                ],
            )
    if section in ("ledger", "report"):
        led = data["ledger"]
        lines += [
            "## Recorded sales and costs",
            "",
            "Copper amounts use the recorded unit price and total quantity.",
            "",
        ]
        if not led["coverage"]:
            lines += ["TSM accounting export unavailable.", ""]
        for scope, kinds in led["coverage"].items():
            lines += [f"Accounting coverage for {scope} includes {', '.join(kinds)}.", ""]
        buys = [e for e in led["entries"] if e["kind"] == "Buys"]
        if buys:
            lines += md_table(
                ["Purchase", "Scope", "Units", "Unit copper", "Cost", "Recorded (Central)"],
                [
                    [
                        e["item"],
                        e["scope"],
                        e["units"],
                        e["amount"],
                        e["units"] * e["amount"],
                        stamp(e["epoch"]),
                    ]
                    for e in buys
                ],
            )
        lines += md_table(
            [
                "Item",
                "Channel",
                "Units",
                "Recorded proceeds",
                "Matched cost",
                "Uncosted units",
                "Realized profit",
                "ROI %",
            ],
            [
                [
                    s[k]
                    for k in (
                        "item",
                        "source",
                        "units",
                        "recorded_proceeds",
                        "matched_basis",
                        "unmatched_units",
                        "profit",
                        "roi_percent",
                    )
                ]
                for s in led["sales"]
            ],
        )
        if led["coverage"]:
            lines += [f"Matched vendor profit **{led['matched_vendor_profit']}c**.", ""]
            if led["postage"] is not None:
                lines += [
                    f"Postage **{led['postage']}c**. Matched vendor profit less postage "
                    f"**{led['matched_vendor_profit'] - led['postage']}c**.",
                    "",
                ]
            lines += [
                f"Paired internal transfers **{led['transfer_pairs']}** totaling **{led['internal_amount']}c**. "
                f"Consolidated effect **0c**. Unmatched legs **{led['unmatched_transfer_legs']}**.",
                "",
                f"Recorded sale proceeds with unknown acquisition cost **{led['proceeds_with_unknown_basis']}c**. "
                "Aggregate realized P&L remains unknown when basis or auction fee treatment is unresolved.",
                "",
            ]
            for k in ("other_income", "other_expense"):
                if led[k] is not None:
                    lines += [f"{k.replace('_', ' ').capitalize()} {led[k]}c.", ""]
    if section in ("status", "report"):
        m = data["market"]
        lines += [
            "## Market-data status",
            "",
            "Times are embedded source times. APP_INFO reports application sync. "
            "Auctionator history uses its replicate scan time for context.",
            "",
        ]
        lines += md_table(
            ["Dataset", "Scope", "Time (Central)", "Records", "Source SHA-256 prefix"],
            [
                [s["dataset"], s["scope"], stamp(s["epoch"]), s["records"], s["import_hash"][:12]]
                for s in m["sources"]
            ],
        )
        if any("credit" in s["info"] for s in m["sources"]):
            lines.extend([CREDIT, ""])
        for s in m["sources"]:
            info = s["info"]
            if s["tied"] > 1:
                lines += [
                    f"{s['dataset']} / {s['scope']} has {s['tied']} exports at the same timestamp. "
                    "The smallest SHA-256 identifies the displayed copy.",
                    "",
                ]
            if s["dataset"] == "Auctionator history":
                lines += [
                    f"Auctionator decoded {info['chunks']} complete CBOR chunks and {info['variant_keys']:,} "
                    f"gr keys. Browse scan {stamp(info['browse_epoch'])}. "
                    f"Copper Rod last-seen minimum {info['rod_history'].get('m', 'unknown')}c.",
                    "",
                ]
            if s["dataset"] == "Journal tracking":
                lines += [
                    f"Journal tracking grouped {info['represented_listings']:,} represented auctions "
                    f"into {s['records']:,} signatures in {s['scope']}.",
                    "",
                ]
        if m["journal_issues"]:
            lines += md_table(
                ["Scope", "Flagged item", "Reported units", "Ladder units", "Issue"],
                [
                    [r[k] for k in ("scope", "item", "quantity", "ladder_units", "issue")]
                    for r in m["journal_issues"]
                ],
            )
        for c in m["journal_coverage"]:
            lines += [
                f"Journal scan {c['scope']} contains {c['ladders']:,} ladders for {c['items']:,} items. "
                f"Validation flagged {c['flagged']} ladders.",
                "",
            ]
        lines += md_table(
            ["Journal item", "Scope", "Min (c)", "Units", "Ladder · unit copper × units"],
            [
                [
                    r["item"],
                    r["scope"],
                    r["min_unit"],
                    r["quantity"],
                    ", ".join(f"{p} × {q}" for p, q in r["ladder"])
                    if r["ladder"] is not None
                    else None,
                ]
                for r in m["journal_samples"]
            ],
        )
        if m["item_caches"]:
            lines += md_table(
                ["Item cache build", "Items", "SHA-256", "Decode status"],
                [
                    [c["build"], c["items"], c["import_hash"], c["error"] or "accepted"]
                    for c in m["item_caches"]
                ],
            )
        lines += ["### Copper Rod · TSM item 6217", ""]
        lines += md_table(
            ["Scope", "Source", "Time (Central)", "Metric", "Decoded value"],
            [
                [
                    r["scope"],
                    "TSM public" if r["dataset"].startswith("Public ") else "AppData",
                    stamp(r["epoch"]),
                    r["metric"],
                    r["value"],
                ]
                for r in m["rod_prices"]
            ],
        )
        lines += [
            "Price metrics are copper. Auction counts are counts. Divide the raw regional sold/day and sale-rate integers by 1,000 "
            "for units per day and sale-rate fraction, respectively.",
            "",
            "## Decision support",
            "",
            data["opportunities"]["state"],
            "",
            "## Source manifest",
            "",
        ]
        lines += md_table(
            ["Export", "SHA-256", "Bytes", "Parser", "Status"],
            [
                [r[k] for k in ("source", "hash", "size", "parser_version", "status")]
                for r in data["manifest"]
            ],
        )
    return "\n".join(lines).rstrip() + "\n"


def vendor_markdown(plan: dict[str, Any]) -> str:
    lines = [
        "# Vendor opportunities",
        "",
        f"{plan['owner']} · {plan['scope']} · {stamp(plan['as_of'])}",
        "",
    ]
    for reason in plan["blockers"]:
        lines.append(f"- Blocked: {reason}")
    lines += [
        "",
        f"Planned capital **{plan['allocated']}c**. Projected profit **{plan['projected_profit']}c**.",
        "",
        plan["recheck"],
        "",
    ]
    for label, key in (("Market", "market_evidence"), ("Item cache", "item_evidence")):
        evidence = plan[key]
        if evidence:
            lines.append(f"{label} source {evidence['hash']}.")
    if plan["item_evidence"]:
        lines.append(f"Cache build {plan['item_evidence']['build']}.")
    if plan["market_evidence"]:
        lines.append(
            f"Capture {stamp(plan['market_evidence']['observed_at'])}. Recheck by {stamp(plan['market_evidence']['expires_at'])}."
        )
    if plan["queue"]:
        lines += [
            "",
            "Buy the selected whole lots after checking the listings, then sell to an NPC.",
            "",
        ]
        lines += md_table(
            [
                "Item",
                "ID",
                "Lots × stack",
                "Lot buyout",
                "Lot ceiling",
                "Capital",
                "NPC/unit",
                "Profit",
                "ROI %",
            ],
            [
                [
                    r["name"],
                    r["item"],
                    f"{r['lots']} × {r['stack']}",
                    r["buyout"],
                    r["ceiling"],
                    r["capital"],
                    r["vendor_sell"],
                    r["projected_profit"],
                    r["roi_percent"],
                ]
                for r in plan["queue"]
            ],
        )
    else:
        lines += ["", "No purchases qualify for this plan.", ""]
    if plan["skips"]:
        lines += md_table(["Reason", "Lot groups"], [[k, v] for k, v in plan["skips"].items()])
    if plan["item_checks"]:
        lines += md_table(
            ["Item", "Stack", "Lot buyout", "NPC/unit", "Lot profit", "Price check"],
            [
                [
                    r["item"],
                    r["stack"],
                    r["buyout"],
                    r["vendor_sell"],
                    r.get("profit_per_lot"),
                    r["price_check"],
                ]
                for r in plan["item_checks"]
            ],
        )
    return "\n".join(lines).rstrip()


def resale_markdown(plan: dict[str, Any]) -> str:
    lines = [
        "# Auction resale candidates",
        "",
        f"{plan['owner']} · {plan['scope']} · {stamp(plan['as_of'])}",
        "",
        f"Planned capital **{plan['allocated']}c**. Conditional net profit **{plan['projected_profit']}c**.",
        "",
        plan["recheck"],
        "",
    ]
    for reason in plan["blockers"]:
        lines.extend([f"Blocked: {reason}.", ""])
    a = plan["assumptions"]
    lines.extend(
        [
            f"Scenario uses {a['commission_bps']} basis points commission and {a['lost_posts']} lost posting(s) at {a['deposit_per_lot']}c per lot.",
            "",
        ]
    )
    if plan["queue"]:
        lines += md_table(
            [
                "Item",
                "Units",
                "Buyout",
                "Ceiling",
                "Resale/unit",
                "Commission",
                "Lost deposits",
                "Net profit",
                "ROI %",
            ],
            [
                [
                    r[k]
                    for k in (
                        "name",
                        "stack",
                        "buyout",
                        "buyout_ceiling",
                        "target_unit",
                        "commission",
                        "forfeited_deposits",
                        "projected_profit",
                        "roi_percent",
                    )
                ]
                for r in plan["queue"]
            ],
        )
    else:
        lines += ["No lots qualify under this scenario.", ""]
    lines += md_table(["Rejection reason", "Count"], [[k, v] for k, v in plan["skips"].items()])
    lines += md_table(
        ["Evidence", "Scope", "Time (Central)", "Source SHA-256"],
        [[k, v.get("scope"), stamp(v.get("epoch")), v["hash"]] for k, v in plan["sources"].items()],
    )
    return "\n".join(lines).rstrip()
