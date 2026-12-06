import json
from contextlib import closing
from pathlib import Path

import pytest

from forever_economy.cli import main
from forever_economy.holdings import holdings
from forever_economy.ingest import import_file
from forever_economy.lua import DataError
from forever_economy.storage import connect

FIX = Path(__file__).parents[1] / "fixtures"
POLICY = dict(
    scope="test-Horde",
    local_scope="Test-Horde",
    realm="Test",
    postage_per_attachment=30,
    deposit_per_lot=2,
    mail_to={"i:100": "Second-Test", "i:110": "Second-Test"},
)


def test_holdings_conservative_coverage_partial_release_cash_and_scopes(tmp_path):
    with closing(connect(tmp_path / "db")) as db:
        inv = tmp_path / "Syndicator.lua"
        inv.write_bytes((FIX / inv.name).read_bytes().replace(b"item:100::test", b"item:100"))
        import_file(db, inv)
        tsm = FIX / "TradeSkillMaster.lua"
        import_file(db, tsm)
        digest = db.execute("select hash from imports where source='TradeSkillMaster'").fetchone()[
            0
        ]
        db.execute("insert into item_caches values(?,?,?,NULL)", (digest, "20", "synthetic"))
        for i in (100, 110):
            db.execute(
                """insert into item_metadata(import_hash,item,name,max_stack,vendor_sell,class_id,bind_on_pickup)
                values(?,?,?,10,9,7,0)""",
                (digest, f"i:{i}", "Fiber"),
            )
        sid = db.execute("select id from snapshots where dataset='Syndicator'").fetchone()[0]
        for slot, item, variant, units in [
            ("2", 100, "item:100", 1),
            ("3", 110, "item:110", 8),
            ("4", 110, "item:110:22", 3),
        ]:
            db.execute(
                "insert into inventory values(?,?,?,?,?,?,?, ?,?)",
                (sid, "First-Test", "bags", slot, item, variant, None, units, 0),
            )
        r = holdings(db, POLICY, 50, None, None)
        assert (
            r["cash"] == 250
            and r["bag_vendor_value"] == 117
            and r["cash_plus_priced_bags"] == [367, 367]
        )
        assert r["priced_units"] == 13 and r["units_without_ah_value"] == 13
        assert not r["mail_queue"] and len(r["mail_review"]) == 2
        assert r["excluded_units"]["variant needs inspection"] == 3
        assert r["excluded_units"]["excluded location equipped"] == 1
        policy = POLICY | {
            "release": {"First-Test": {"i:100": 3, "i:110": 9}},
            "cash_reserves": {"First-Test": 210},
        }
        r = holdings(db, policy, 50, None, None)
        assert [(q["item"], q["units"], q["postage"]) for q in r["mail_queue"]] == [
            ("i:100", 3, 30)
        ]
        assert len(r["mail_queue"][0]["slots"]) == 1
        assert r["positions"][1]["decision"] == "retain until postage fits confirmed reserve"
        assert not holdings(db, policy | {"realm": "Other"}, 50, None, None)["positions"]
        with pytest.raises(DataError, match="unknown owner"):
            holdings(db, policy | {"cash_reserves": {"Outside": 0}}, 50, None, None)


def test_inventory_json_redacts_embedded_creator_and_keeps_stored_evidence(tmp_path, capsys):
    path = tmp_path / "Syndicator.lua"
    # Construct the synthetic identifier in pieces so it cannot resemble a real account in Git.
    creator = "Player-" + "999-" + "AB"
    path.write_bytes((FIX / path.name).read_bytes().replace(b"::test", ("::" + creator).encode()))
    args = ["--db", str(tmp_path / "db")]
    assert main([*args, "ingest", str(path)]) == 0
    capsys.readouterr()
    assert main([*args, "inventory", "--format", "json"]) == 0
    out = capsys.readouterr().out
    assert creator not in out and "creator withheld" in out
    with closing(connect(tmp_path / "db", readonly=True)) as db:
        assert creator in db.execute("select link from inventory where item_id=100").fetchone()[0]
    assert (
        main(
            [
                *args,
                "--config",
                str(Path(__file__).parents[2] / "config.example.toml"),
                "mail-queue",
                "--format",
                "json",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["mail_queue"] == []


def test_account_valuation_prices_stored_assets_without_releasing_bank_or_mail(tmp_path):
    with closing(connect(tmp_path / "db")) as db:
        import_file(db, FIX / "Syndicator.lua")
        import_file(db, FIX / "TradeSkillMaster.lua")
        h = db.execute("select hash from imports where source='TradeSkillMaster'").fetchone()[0]
        db.execute("insert into item_caches values(?,?,?,null)", (h, "synthetic", "test"))
        for iid in (101, 103, 105):
            db.execute(
                """insert into item_metadata(import_hash,item,name,max_stack,vendor_sell,class_id,bind_on_pickup)
                values(?,?,?,20,10,7,0)""",
                (h, f"i:{iid}", "Fiber"),
            )
        db.execute(
            "update inventory set variant='item:'||item_id, bound=0 where item_id in (101,103,105)"
        )
        released = POLICY | {"release": {"First-Test": {"i:101": 20, "i:103": 20}}}
        r = holdings(db, released, 50, None, None)
        assert not r["positions"] and not r["mail_queue"]
        v = r["account_valuation"]
        assert v["cash_plus_priced_assets"] == [310, 310] and r["cash_plus_priced_bags"] == [
            250,
            250,
        ]
        assert (
            v["locations"]["bankTabs"]["vendor"] == 20
            and v["locations"]["sharedBank"]["vendor"] == 40
        )
        assert (
            v["locations"]["mail"]["observed_units"] == 2
            and v["locations"]["mail"]["priced_units"] == 0
        )
        db.execute("update balances set faction='Alliance' where owner='Second-Test'")
        assert holdings(db, released, 50, None, None)["account_valuation"][
            "cash_plus_priced_assets"
        ] == [270, 270]
