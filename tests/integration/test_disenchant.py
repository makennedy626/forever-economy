import hashlib
import json
from contextlib import closing
from pathlib import Path

import pytest

from forever_economy.daily import daily
from forever_economy.disenchant import disenchant, distribution
from forever_economy.holdings import holdings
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


@pytest.fixture
def gear_market(tmp_path):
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

        yield db, policy, rule


def test_scoped_single_piece_scenario_and_missing_forever_evidence(gear_market):
    db, policy, rule = gear_market

    def run(p):
        return disenchant(db, 100, 120, p, None, None)

    assert run(policy)["blockers"] == [
        "verified Forever eligibility and outcome distribution unavailable"
    ]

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


def held_fixture(gear_market):
    db, policy, rule = gear_market
    sid = db.execute("select id from snapshots where dataset='Syndicator'").fetchone()[0]
    db.execute(
        "insert into inventory values(?,?,?,?,?,?,?,?,?)",
        (sid, "Second-Test", "bags", "gear-slot", 100, "item:100", None, 1, 0),
    )
    db.execute("delete from journal_lots")  # No market purchase is available.
    owner = "Second-Test"
    hp = dict(
        scope="test-Horde",
        local_scope="Test-Horde",
        realm="Test",
        deposit_per_lot=3,
        postage_per_attachment=2,
        release={owner: {"i:100": 1}},
        cash_reserves={owner: 8, "First Test-Test": 230},
    )
    return db, hp, policy | {"items": {"i:100": rule}}


def test_held_piece_uses_foregone_proceeds_and_splits_cash_by_character(gear_market):
    db, hp, de = held_fixture(gear_market)
    result = holdings(db, hp, 120, None, None, de)
    (held,) = result["held_gear"]
    assert held["status"] == "candidate" and held["slot"] == "gear-slot"
    assert held["foregone_intact_value"] == 12 and held["observed_piece_buyout"] is None
    assert held["buyer_cost"] == 2 and held["posting_capital"] == 6 and held["capital"] == 8
    assert (
        held["exposure"] == 20
        and held["expected_profit_copper"] == "55"
        and held["worst_profit"] == -14
    )
    assert result["postage"] == 0 and not result["mail_queue"]
    cfg = {"de": de, "holdings": hp, "daily": {"minutes_per_action": {"de": 4, "mail": 2}}}
    day = daily(db, cfg, 6, 120, None, None)
    (job,) = day["queue"]
    assert job["kind"] == "held gear" and job["minutes"] == 6 and job["capital"] == 8
    assert not daily(db, cfg, 5, 120, None, None)["queue"]
    assert not daily(db, cfg | {"de": de | {"exposure_limit": 19}}, 6, 120, None, None)["queue"]
    for owner, reserve in [("Second-Test", 9), ("First Test-Test", 235)]:
        reduced = hp | {"cash_reserves": hp["cash_reserves"] | {owner: reserve}}
        assert not daily(db, cfg | {"holdings": reduced}, 6, 120, None, None)["queue"]


def test_held_piece_preserves_stricter_cash_policy_for_each_actor(gear_market):
    db, hp, de = held_fixture(gear_market)
    for policy in (
        de | {"cash_reserve": 239},
        de | {"owner": "Second-Test", "cash_reserve": 9},
        de | {"enchanter_cash_reserve": 239},
    ):
        (piece,) = holdings(db, hp, 120, None, None, policy)["held_gear"]
        assert piece["status"] == "blocked"


@pytest.mark.parametrize(
    "location,bound,variant,release",
    [
        ("equipped", 0, "item:100", 1),
        ("bags", 1, "item:100", 1),
        ("bags", None, "item:100", 1),
        ("bankTabs", 0, "item:100", 1),
        ("bags", 0, "item:100:42", 1),
        ("bags", 0, "item:100", 0),
    ],
)
def test_protected_piece_never_enters_held_de(gear_market, location, bound, variant, release):
    db, hp, de = held_fixture(gear_market)
    db.execute(
        "update inventory set location=?, bound=?, variant=? where slot='gear-slot'",
        (location, bound, variant),
    )
    hp["release"]["Second-Test"]["i:100"] = release
    assert not holdings(db, hp, 120, None, None, de)["held_gear"]


def test_held_piece_prefers_the_better_intact_sale(gear_market):
    db, hp, de = held_fixture(gear_market)
    de["items"]["i:100"]["gear_quote"]["ah_net"] = 200
    view = holdings(db, hp, 120, None, None, de)
    (held,) = view["held_gear"]
    assert held["status"] == "blocked" and held["foregone_intact_value"] == 200
    assert any(p["decision"] == "consider intact AH sale" for p in view["positions"])
    assert not view["mail_queue"]


def test_enchanter_name_and_faction_alone_cannot_match_another_ruleset(gear_market):
    db, policy, rule = gear_market
    wrong = "us/Other/Horde/First Test"
    db.execute("update snapshots set scope=? where dataset='Armory'", (wrong,))
    result = disenchant(
        db, 100, 120, policy | {"armory_scope": wrong, "items": {"i:100": rule}}, None, None
    )
    assert result["status"] == "blocked" and result["enchanting_skill"] is None
