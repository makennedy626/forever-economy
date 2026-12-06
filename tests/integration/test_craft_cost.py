import itertools
import json
from contextlib import closing
from pathlib import Path

import pytest

from forever_economy.cli import main
from forever_economy.craft_cost import material_bill, shopping_lots
from forever_economy.ingest import import_file
from forever_economy.lua import DataError
from forever_economy.market import plain_variant
from forever_economy.storage import connect

FIX = Path(__file__).parents[1] / "fixtures"


def test_bounded_shopping_matches_exhaustive_combinations():
    for offers in (
        [(3, 7, 2), (2, 5, 3), (1, 4, 4)],
        [(4, 9, 3), (1, 3, 1)],
        [(2, 2, 2), (2, 3, 4)],
    ):
        for need in range(1, 18):
            choices = []
            for counts in itertools.product(*(range(x[2] + 1) for x in offers)):
                units = sum(n * x[0] for n, x in zip(counts, offers, strict=True))
                cash = sum(n * x[1] for n, x in zip(counts, offers, strict=True))
                if units >= need:
                    choices.append((cash, units))
            r = shopping_lots(need, offers)
            if choices:
                assert (r["cash"], r["bought"]) == min(choices)
                assert sum(lot["count"] * lot["buyout"] for lot in r["lots"]) == r["cash"]
            else:
                assert r is None


def test_shared_inputs_round_once_and_detect_cycles():
    def r(key, mats, n=1):
        return dict(craft=key, output=key, inputs=mats, midpoint_units=n, cooldown=False)

    book = [r("A", {"B": 1, "C": 1}), r("B", {"D": 3}), r("C", {"D": 2}), r("D", {"E": 2}, 4)]
    bill = material_bill(book, "A", 1, ["B", "C", "D"], {"D": 1, "E": 1})
    assert bill["to_buy"] == {"E": 1} and bill["owned"] == {"D": 1, "E": 1}
    assert bill["steps"][0]["batches"] == 1 and bill["steps"][-1]["craft"] == "A"
    funded = material_bill(book, "A", 1, ["B", "C", "D"], {"B": 1, "C": 1})
    assert funded["to_buy"] == {} and len(funded["steps"]) == 1
    book[-1]["inputs"] = {"B": 1}
    with pytest.raises(DataError, match="cycle"):
        material_bill(book, "A", 1, ["B", "C", "D"], {})
    book[-1]["inputs"] = {"E": 1}
    book[-1]["cooldown"] = True
    with pytest.raises(DataError, match="cooldown"):
        material_bill(book, "A", 1, ["B", "C", "D"], {})
    with pytest.raises(DataError, match="unused"):
        material_bill(book, "A", 1, ["D"], {})
    with pytest.raises(DataError, match="lacks a learned"):
        material_bill(book, "missing", 1, [], {})


def test_only_neutral_base_links_release_configured_surplus():
    assert plain_variant("item:100::::::::18:100:::::::::", 100)
    assert plain_variant("item:100", 100)
    for link in (None, "item:100:2", "item:101", "item:100::::::23", "item:100::::::::18:100::1"):
        assert not plain_variant(link, 100)


def test_recipe_scenario_real_cli_fees_surplus_merchant_and_staleness(tmp_path, capsys):
    dbfile = tmp_path / "db"
    with closing(connect(dbfile)) as db:
        tsm = tmp_path / "TradeSkillMaster.lua"
        tsm.write_text(
            'TradeSkillMasterDB={["s@First - Horde - Test@internalData@playerProfessions"]={Weaving={level=19,maxLevel=25}},["f@Horde - Test@internalData@crafts"]={["c:1"]={name="Ribbon",profession="Weaving",itemString="i:101",numResult=3,hasCD=false,mats={["i:100"]=4},players={First=true}}}}'
        )
        import_file(db, tsm)
        h = db.execute("select hash from imports").fetchone()[0]
        db.execute("insert into item_caches values(?,?,?,NULL)", (h, "synthetic", "test-build"))
        for item in ("i:100", "i:101"):
            db.execute(
                """insert into item_metadata(import_hash,item,name,class_id,max_stack,bind_on_pickup,vendor_sell)
                         values(?,?,?,7,2,0,1)""",
                (h, item, "Weave"),
            )
        db.commit()
        inv = tmp_path / "Syndicator.lua"
        inv.write_bytes((FIX / inv.name).read_bytes().replace(b"item:100::test", b"item:100"))
        import_file(db, inv)
        jr = tmp_path / "CraftersJournal.lua"
        jr.write_text(
            'CraftersJournalDB={track={["test-Horde"]={v=3,time=45,packed=";100:2:10:?=2;101:2:40:?=3"}},scans={["test-Horde"]={time=45,items={[100]={minUnit=5,avgUnit=5,listings=2,quantity=4,ladder={5,4}},[101]={minUnit=20,avgUnit=20,listings=3,quantity=6,ladder={20,6}}}}}}'
        )
        import_file(db, jr)
        source = tmp_path / "AppData.lua"
        source.write_text(
            "\n".join(
                f'select(2, ...).LoadData("AUCTIONDB_NON_COMMODITY_{ds}","Test-Horde",[[return {{downloadTime=45,fields={{"itemString","{metric}"}},data={{{{100,{tokens}}},{{101,{tokens}}}}}}}]])'
                for ds, metric, tokens in [
                    ("SCAN_STAT", "marketValue", "20"),
                    ("DATA", 'minBuyout","numAuctions","marketValueRecent', "A,B,20"),
                    ("HISTORICAL", "historical", "20"),
                ]
            )
        )
        import_file(db, source)
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        (Path(__file__).parents[2] / "config.example.toml").read_text()
        + """
[craft.surplus]
"i:100"=1
[craft.merchant."i:100"]
source="Synthetic client observation"
stack=1
buyout=2
available=2
observed_at=45
"""
    )
    args = ["--db", str(dbfile), "--config", str(cfg), "craft-cost", "c:1", "--format", "json"]
    assert main([*args, "--as-of", "45"]) == 0
    r = json.loads(capsys.readouterr().out)["scenarios"][0]
    assert r["steps"][0]["progression"] == {
        "profession": "Weaving",
        "observed_level": 19,
        "observed_cap": 25,
        "room_at_observed_cap": 6,
        "expected_skill_gain": None,
        "issue": None,
    }
    assert r["owned"] == {"i:100": 1} and r["owned_value"] == {"i:100": 1}
    assert (
        r["cash_for_inputs"] == 12
        and sum(x.get("merchant_count", 0) for x in r["shopping"]["i:100"]["lots"]) == 1
    )
    assert r["output_sale"] == dict(
        unit_target=19, gross=57, commission=3, lost_deposits=10, returned_deposits=10, net=44
    )
    assert r["personal_use"]["cash_saved"] == 68 and r["personal_use"]["economic_saving"] == 67
    assert r["projected_profit"] == 31 and r["capital"] == 32 and r["roi_percent"] == "134.78"
    assert not r["blockers"]
    assert main([*args, "--as-of", "200000"]) == 0
    stale = json.loads(capsys.readouterr().out)
    assert stale["market_issues"] and stale["scenarios"][0]["cash_for_inputs"] is None
    assert "projected_profit" not in stale["scenarios"][0]

    daily_args = [
        "--db",
        str(dbfile),
        "--config",
        str(cfg),
        "daily",
        "--as-of",
        "45",
        "--minutes",
        "10",
        "--format",
        "json",
    ]
    assert main(daily_args) == 0
    blocked = json.loads(capsys.readouterr().out)
    assert not blocked["queue"] and any(
        "confirm fixed yield" in x for x in blocked["status"]["craft"]["checks"][0]["blockers"]
    )
    cfg.write_text(
        cfg.read_text()
        + f"""
[craft.readiness."c:1"]
recipe_hash="{h}"
crafter="First"
source="Synthetic current profession window"
observed_at=45
fixed_yield=3
ready=true
[holdings.release.First-Test]
"i:100"=1
[holdings.mail_to]
"i:100"="Second-Test"
[holdings.cash_reserves]
First-Test=100
"""
    )
    assert main([*daily_args, "--save"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert [(job["kind"], job["projected_profit"]) for job in plan["queue"]] == [("craft", 31)]
    assert plan["skips"]["insufficient bag"] == 1 and plan["capital_reserved"] == 32
    assert main([*daily_args, "--save"]) == 0
    assert json.loads(capsys.readouterr().out) == plan
    assert main(["--db", str(dbfile), "daily-run", plan["run_id"], "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out) == plan
    assert main(["--db", str(dbfile), "daily-run", plan["run_id"]]) == 0
    assert "1 from merchant" in capsys.readouterr().out
    assert main(["--db", str(dbfile), "daily-run", "--format", "json"]) == 0
    assert len(json.loads(capsys.readouterr().out)) == 1
