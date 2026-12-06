import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from fractions import Fraction
from pathlib import Path

import pytest

from forever_economy.cli import main
from forever_economy.ingest import import_file
from forever_economy.lua import DataError
from forever_economy.performance import performance, record_activity
from forever_economy.storage import connect

FIX = Path(__file__).parents[1] / "fixtures/TradeSkillMaster.lua"


def test_prior_basis_windowed_pnl_turnover_missing_time_and_expenses(tmp_path):
    path = tmp_path / FIX.name
    path.write_bytes(FIX.read_bytes().replace(b"i:6217,1,1,20,Trader", b"i:6217,1,1,30,Trader"))
    dbpath = tmp_path / "db"
    with closing(connect(dbpath)) as db:
        import_file(db, path)
        first = performance(db, 11, 13, "fifo")
        # At second 11, two earlier units at 20 plus one new unit at 30. All sell at 12.
        assert first["verified_trade_profit"] == 2 and first["mean_days_to_sale"] == str(
            Fraction(5, 3 * 86400)
        )
        assert first["turnover"] == "2" and first["purchase_basis_still_open"] == 0
        assert (
            first["active_seconds"] is None
            and first["verified_trade_copper_per_active_minute"] is None
        )
        assert performance(db, 10, 12, "fifo")["purchase_basis_still_open"] == 70
        recorded = record_activity(db, 10, 1, "vendor")
        assert recorded == "recorded" and record_activity(db, 10, 1, "vendor") == "already recorded"
        with pytest.raises(DataError, match="overlaps"):
            record_activity(db, 40, 1, "mail")
        r = performance(db, 11, 71, "fifo")
        assert r["verified_trade_profit"] == 2 and r["operating_expenses"] == {"Postage": 30}
        assert r["verified_profit_after_postage"] == -28 and r["active_seconds"] == 59
        assert (
            r["sales_without_verified_profit"] == 1
            and r["verified_trade_copper_per_active_minute"] == "120/59"
        )
        assert record_activity(db, 70, 1, "mail") == "recorded"
    assert (
        main(
            [
                "--db",
                str(dbpath),
                "log-time",
                "--start",
                "72",
                "--minutes",
                "1",
                "--activity",
                "auction",
            ]
        )
        == 1
    )


def test_cost_basis_methods_and_realized_losses(tmp_path):
    path = tmp_path / FIX.name
    path.write_bytes(
        FIX.read_bytes()
        .replace(b"i:6217,1,1,20,Trader", b"i:6217,1,1,30,Trader")
        .replace(b"i:6217,1,3,24,Merchant", b"i:6217,1,1,24,Merchant")
    )
    with closing(connect(tmp_path / "db")) as db:
        import_file(db, path)
        fifo = performance(db, 0, 13, "fifo")
        lifo = performance(db, 0, 13, "lifo")
        assert fifo["verified_trade_profit"] == 4 and fifo["purchase_basis_still_open"] == 50
        assert (
            lifo["verified_trade_profit"] == -6
            and lifo["realized_losses"] == 6
            and lifo["purchase_basis_still_open"] == 40
        )


def test_concurrent_retry_and_public_cli(tmp_path, capsys):
    path = tmp_path / "db"
    with closing(connect(path)) as db:
        db.execute("drop table public_sources")
        db.execute("drop table profession_skills")
        db.execute("drop table daily_runs")
        db.execute("drop table activity")
        db.execute("pragma user_version=4")
        db.commit()

    def log(_):
        with closing(connect(path)) as db:
            return record_activity(db, 60, 1, "review")

    with ThreadPoolExecutor(2) as workers:
        assert sorted(workers.map(log, range(2))) == ["already recorded", "recorded"]
    assert main(["--db", str(path), "performance", "--as-of", "90", "--format", "json"]) == 0
    r = json.loads(capsys.readouterr().out)
    assert r["verified_trade_profit"] is None and r["active_seconds"] == 30


def test_collected_auction_sale_uses_recorded_net_unit_price_once(tmp_path):
    p = tmp_path / FIX.name
    p.write_bytes(FIX.read_bytes().replace(b"First,12,Vendor", b"First,12,Auction"))
    with closing(connect(tmp_path / "db")) as db:
        import_file(db, p)
        view = performance(db, 0, 14, "fifo")
        assert view["sales"][0]["profit"] == 12 and view["verified_trade_profit"] == 12
        assert view["sales"][1]["profit"] is None
        from forever_economy.ledger import ledger

        assert ledger(db)["matched_vendor_profit"] == 0
