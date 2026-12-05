import hashlib
import json
from contextlib import closing
from pathlib import Path

import pytest

from forever_economy.daily import daily
from forever_economy.disenchant import disenchant, distribution
from forever_economy.ingest import import_file
from forever_economy.lua import DataError
from forever_economy.storage import connect, snapshot

FIX = Path(__file__).parents[1] / "fixtures"


def test_discrete_outcomes_use_exact_probabilities_and_downside():
    assert distribution([(7500, 3), (2500, 10)], 5) == {
        "expected_net_copper": "19/4",
        "expected_profit_copper": "-1/4",
        "conservative_profit": -1,
        "variance_copper_squared": "147/16",
        "loss_probability_bps": 7500,
        "worst_profit": -2,
        "best_profit": 5,
    }
    for outcomes in ([], [(5000, 10)], [(10000, 5), (0, 10)]):
        with pytest.raises(DataError):
            distribution(outcomes, 5)


def test_scoped_single_piece_scenario_and_missing_forever_evidence(tmp_path):
    with closing(connect(tmp_path / "db")) as db:
        raw = (
            (FIX / "Syndicator.lua")
            .read_bytes()
            .replace(b"First-Test", b"First Test-Test")
            .replace(b'character="First"', b'character="First Test"')
        )
        path = tmp_path / "Syndicator.lua"
        path.write_bytes(raw)
        import_file(db, path)
        path = tmp_path / "First Test - Character.htm"
        path.write_bytes((FIX / path.name).read_bytes().replace(b"Test craft", b"Enchanting"))
        import_file(db, path)
        tsm = FIX / "TradeSkillMaster.lua"
        import_file(db, tsm)
        h = hashlib.sha256(tsm.read_bytes()).hexdigest()
        db.execute("insert into item_caches values(?,?,?,null)", (h, "synthetic", "test-build"))
        for item, cls, payout in [("i:100", 4, 2), ("i:101", 7, 1)]:
            db.execute(
                """insert into item_metadata(import_hash,item,name,item_level,max_stack,vendor_sell,class_id,quality,bind_on_pickup)
                     values(?,?,?,12,20,?,?,2,0)""",
                (h, item, "Test", payout, cls),
            )
        for ds, metric in [
            ("AUCTIONDB_NON_COMMODITY_DATA", "marketValueRecent"),
            ("AUCTIONDB_NON_COMMODITY_SCAN_STAT", "marketValue"),
            ("AUCTIONDB_NON_COMMODITY_HISTORICAL", "historical"),
        ]:
            sid = snapshot(db, h, ds, "Test-Horde", 120, 1)
            db.execute("insert into prices values(?,?,?,?)", (sid, "i:101", metric, 200))
        sid = snapshot(db, h, "Journal tracking", "test-Horde", 120, 1)
        db.execute("insert into journal_lots values(?,100,1,10,1)", (sid,))
        sid = snapshot(db, h, "Journal scan", "test-Horde", 120, 1)
        db.execute(
            "insert into scan_items values(?,101,101,101,null,4,1,?,null)",
            (sid, json.dumps([[101, 4]])),
        )
        policy = dict(
            scope="test-Horde",
            local_scope="Test-Horde",
            armory_scope="us/Test/Horde/First Test",
            owner="First Test-Test",
            enchanter="First Test-Test",
            budget=100,
            cash_reserve=30,
            postage=0,
            outstanding=0,
            speculative_outstanding=0,
            deposit_per_lot=3,
        )

        def run(p):
            return disenchant(db, 100, 120, p, None, None)

        assert run(policy)["blockers"] == [
            "verified Forever eligibility and outcome distribution unavailable"
        ]
        rule = dict(
            source="Synthetic unit-test evidence",
            game="Forever",
            build="test-build",
            class_id=4,
            quality=2,
            item_level=12,
            min_skill=10,
            gear_quote=dict(
                source="Synthetic client quote",
                variant="i:100",
                buyout=10,
                scope="test-Horde",
                observed_at=120,
                ah_net=12,
            ),
            outcomes=[
                dict(probability_bps=2500, materials={}),
                dict(probability_bps=7500, materials={"i:101": 1}),
            ],
        )

        def with_rule(**changes):
            return run(policy | {"items": {"i:100": rule | changes}})

        r = with_rule()
        assert r["status"] == "candidate" and r["worst_profit"] == -10 and r["best_profit"] == 82
        assert r["expected_profit_copper"] == "59" and r["loss_probability_bps"] == 2500
        assert r["capital"] == 16 and r["alternative_net"] == {"vendor": 2, "ah": 12}
        config = {
            "de": policy | {"items": {"i:100": rule}},
            "daily": {"minutes_per_action": {"de": 4}},
        }
        plan = daily(db, config, 4, 120, None, None)
        assert [(x["kind"], x["capital"]) for x in plan["queue"]] == [("de", 16)]
        assert not daily(db, config, 3, 120, None, None)["queue"]
        assert not daily(
            db,
            config | {"de": config["de"] | {"speculative_outstanding": 9990}},
            4,
            120,
            None,
            None,
        )["queue"]
        for changes in [
            dict(game="Classic"),
            dict(build="mismatch"),
            dict(min_skill=11),
            dict(gear_quote=rule["gear_quote"] | {"ah_net": 100}),
            dict(gear_quote={}),
            dict(outcomes=[dict(probability_bps=10000, materials={"i:999": 1})]),
        ]:
            assert with_rule(**changes)["status"] == "blocked"
        blocked = run(policy | {"armory_scope": "wrong", "items": {"i:100": rule}})
        assert "verified enchanter skill unavailable" in blocked["blockers"]
