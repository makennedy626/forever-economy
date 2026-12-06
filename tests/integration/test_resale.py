import json
from contextlib import closing
from pathlib import Path

from forever_economy.cli import main
from forever_economy.ingest import import_file
from forever_economy.resale import resale_terms
from forever_economy.storage import connect


def test_resale_net_costs_and_depth():
    case = dict(
        stack=2,
        buyout=15,
        ladder=[[8, 2], [60, 20]],
        anchors=[70, 80, 90],
        commission_bps=500,
        deposit=5,
        losses=2,
        min_roi=30,
        max_buy_percent=65,
    )
    crowded = resale_terms(**(case | {"ladder": [[8, 2], [60, 21], [80, 100]]}))
    assert crowded["skip"] == "competing supply near target exceeds configured limit"
    assert crowded["near_target_units_upper"] == 21 and crowded["competition_limit_units"] == 20
    r = resale_terms(**case)
    assert r["skip"] is None and r["target_unit"] == 59
    assert r["commission"] == 6 and r["forfeited_deposits"] == 10
    assert r["capital"] == 30 and r["projected_profit"] == 87 and r["roi_percent"] == "348.00"
    assert (
        resale_terms(**(case | {"ladder": [[8, 3], [60, 20]]}))["skip"]
        == "below net return or buy ceiling"
    )
    assert (
        resale_terms(**(case | {"ladder": [[8, 2]]}))["skip"]
        == "purchase would clear all observed buyout supply"
    )
    assert (
        resale_terms(**(case | {"ladder": [[7, 2], [8, 10]]}))["skip"]
        == "lot does not reconcile to cheapest ladder level"
    )


def test_resale_cli_uses_local_group_and_capital(tmp_path, capsys):
    fixtures = Path(__file__).resolve().parents[1] / "fixtures"
    file = tmp_path / "AppData.lua"

    def ds(kind, fields, values):
        return (
            'select(2, ...).LoadData("AUCTIONDB_NON_COMMODITY_'
            + kind
            + '","Test-Horde",[[return {downloadTime=40,fields={"itemString",'
            + fields
            + "},data={{200,"
            + values
            + "},{201,"
            + values
            + "}}}]])"
        )

    file.write_text(
        "\n".join(
            [
                ds("DATA", '"minBuyout","numAuctions","marketValueRecent"', "A,B,26"),
                ds("HISTORICAL", '"historical"', "26"),
                ds("SCAN_STAT", '"marketValue"', "26"),
            ]
        )
    )
    db_path = tmp_path / "db"
    with closing(connect(db_path)) as db:
        import_file(db, file)
        import_file(db, fixtures / "Syndicator.lua")
        p = tmp_path / "TradeSkillMaster.lua"
        p.write_text(
            'TradeSkillMasterDB={["p@Test@userData@items"]={["i:200"]="Materials",["i:201"]="Materials"}}'
        )
        import_file(db, p)
        digest = db.execute("select hash from imports where source='TradeSkillMaster'").fetchone()[
            0
        ]
        db.execute(
            "insert into item_caches values(?,?,?,NULL)", (digest, "synthetic", "test-build")
        )
        for item in ("i:200", "i:201"):
            db.execute(
                """insert into item_metadata(import_hash,item,name,class_id,max_stack,bind_on_pickup)
                          values(?,?,?,7,20,0)""",
                (digest, item, "Test material"),
            )
        db.commit()
        j = tmp_path / "CraftersJournal.lua"
        entry = "{minUnit=10,avgUnit=40,quantity=5,listings=3,ladder={10,2,70,3}}"
        j.write_text(
            'CraftersJournalDB={track={["test-Horde"]={v=3,time=45,packed=";200:2:20:?=1;201:2:20:?=1"}},'
            'scans={["test-Horde"]={time=45,items={[200]=' + entry + ",[201]=" + entry + "}}}}"
        )
        import_file(db, j)
    config = tmp_path / "policy.toml"
    config.write_text(
        '[flip]\nscope="test-Horde"\nlocal_scope="Test-Horde"\nregion_scope="Test-US"\n'
        'profile="Test"\ngroup="Materials"\nowner="First-Test"\nbudget=220\ncash_reserve=210\n'
        "outstanding=0\nspeculative_outstanding=0\ndeposit_per_lot=3\n"
    )
    args = [
        "--db",
        str(db_path),
        "--config",
        str(config),
        "opportunities",
        "--kind",
        "flip",
        "--format",
        "json",
    ]
    assert main([*args, "--as-of", "45"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert not plan["blockers"] and plan["examined_items"] == 2
    assert plan["allocated"] == 26 and [r["item"] for r in plan["queue"]] == [200]
    assert (
        plan["queue"][0]["regional_metrics_raw"] == {} and plan["queue"][0]["status"] == "candidate"
    )
    assert main([*args, "--as-of", "100000"]) == 0
    assert json.loads(capsys.readouterr().out)["blockers"]

    config.write_text(config.read_text() + "\n[daily.minutes_per_action]\nflip=2\n")
    day = args[:4] + ["daily", "--minutes", "3", "--as-of", "45", "--format", "json"]
    assert main(day) == 0
    plan = json.loads(capsys.readouterr().out)
    assert [r["kind"] for r in plan["queue"]] == ["flip"]
    assert plan["minutes_used"] == 2 and plan["capital_reserved"] == 26
