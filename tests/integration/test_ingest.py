import hashlib
import json
import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest

from forever_economy.cli import main
from forever_economy.ingest import import_file, source_for, stable_read
from forever_economy.lua import DataError
from forever_economy.reports import account, market, report
from forever_economy.storage import connect

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


@pytest.fixture
def db(tmp_path):
    with closing(connect(tmp_path / "economy.db")) as conn:
        yield conn


def test_public_cli_end_to_end(tmp_path, capsys):
    args = ["--db", str(tmp_path / "economy.db")]
    assert main([*args, "ingest", str(FIXTURES)]) == 0
    capsys.readouterr()
    assert main([*args, "report", "--format", "json"]) == 0
    raw = capsys.readouterr().out
    assert "Seller, A" not in raw and "Trader" not in raw
    data = json.loads(raw)
    assert len(data["manifest"]) == 6 and all(r["status"] == "accepted" for r in data["manifest"])
    assert data["account"]["total"] == 250
    locations = {r["location"]: r["units"] for r in data["account"]["locations"]}
    assert locations == dict(bags=4, bankTabs=2, equipped=1, mail=2, auctions=1, sharedBank=4)
    assert data["ledger"]["sales"][0]["profit"] == 12
    assert data["ledger"]["sales"][0]["roi_percent"] == "20.00"
    assert data["ledger"]["sales"][1]["profit"] is None
    assert data["ledger"]["proceeds_with_unknown_basis"] == 52
    assert data["ledger"]["internal_amount"] == 200 and data["ledger"]["transfer_pairs"] == 1
    assert data["ledger"]["postage"] == 30
    assert data["market"]["journal_issues"][0]["ladder_units"] == 1
    assert data["armory"][0]["info"]["level"] == 12
    assert data["opportunities"]["qualified"] is None
    assert main([*args, "ingest", str(FIXTURES)]) == 0
    assert capsys.readouterr().out.count("already imported") == 6
    assert main([*args, "report", "--format", "json"]) == 0
    assert capsys.readouterr().out == raw
    assert main([*args, "inventory", "--format", "json"]) == 0
    inventory = json.loads(capsys.readouterr().out)
    assert next(i for i in inventory if i["item_id"] == 100)["variant"] == "item:100::test"
    assert next(i for i in inventory if i["item_id"] == 102)["bound"] == 1
    assert next(i for i in inventory if i["item_id"] == 103)["bound"] is None


def test_temporal_selection_per_dataset_and_scope(db, tmp_path):
    path = FIXTURES / "AppData.lua"
    import_file(db, path)
    # Suffix and mtime conflict with both timelines in opposite directions.
    copy = tmp_path / "AppData(99).lua"
    copy.write_bytes(
        path.read_bytes()
        .replace(b"downloadTime=20", b"downloadTime=5")
        .replace(b"downloadTime=12", b"downloadTime=21")
        .replace(b"6217,19", b"6217,11")
        .replace(b"6217,16", b"6217,20")
    )
    import_file(db, copy)
    observed = {(p["scope"], p["metric"]): p["value"] for p in market(db)["rod_prices"]}
    assert observed["Test-Horde", "marketValue"] == 41
    assert observed["Test-US", "regionSale"] == 64
    assert db.execute("select count(*) from snapshots").fetchone()[0] == 8


def test_unordered_untimed_exports_require_selection(db, tmp_path):
    export = FIXTURES / "Syndicator.lua"
    import_file(db, export)
    another = tmp_path / "Syndicator(2).lua"
    another.write_bytes(export.read_bytes().replace(b"money=240", b"money=3"))
    import_file(db, another)
    assert account(db)["total"] is None
    assert account(db, hashlib.sha256(another.read_bytes()).hexdigest())["total"] == 13
    with pytest.raises(DataError):
        account(db, "absent")


def test_overlap_csv_occurrences_fifo_scope_and_transfers(db, tmp_path):
    export = FIXTURES / "TradeSkillMaster.lua"
    import_file(db, export)
    copy = tmp_path / "TradeSkillMaster(2).lua"
    content = export.read_bytes().replace(
        b"First,13,Vendor", b"First,13,Vendor\\ni:150,1,1,25,X,First,14,Auction"
    )
    copy.write_bytes(content)
    import_file(db, copy)
    data = report(db)["ledger"]
    assert data["event_counts"] == dict(
        Buys=3, Sales=3, Income=1, Expense=2, Cancelled=0, Expired=0
    )
    assert data["matched_vendor_profit"] == 12 and data["postage"] == 30
    assert data["proceeds_with_unknown_basis"] == 77
    assert data["unmatched_transfer_legs"] == 0
    copy.write_bytes(
        content.replace(b"r@Test@", b"r@Elsewhere@")
        .replace(b"i:6217,1,3,24", b"i:222,1,3,24")
        .replace(b"Second,First,40", b"Second,First,900")
    )
    import_file(db, copy)
    more = report(db)["ledger"]
    assert more["transfer_pairs"] == 1 and more["unmatched_transfer_legs"] == 2
    assert any(
        s["scope"] == "Elsewhere" and s["item"] == "i:222" and s["profit"] is None
        for s in more["sales"]
    )


@pytest.mark.parametrize(
    ("name", "old", "new"),
    [
        ("AppData", b"lastSync=99", b"lastSync=system()"),
        ("Auctionator", b"__dbversion=8", b"__dbversion=9"),
        ("Auctionator", b'\\128"', b'\\128x"'),
        ("CraftersJournal", b"v=3", b"v=4"),
        ("Syndicator", b"Version=2", b"Version=9"),
        ("TradeSkillMaster", b"i:6217,1,3,24", b"i:6217,2,3,24"),
        ("TradeSkillMaster", b"quantity,price", b"quantity,cost"),
    ],
)
def test_failure_is_atomic_and_auditable(db, tmp_path, name, old, new):
    path = tmp_path / (name + ".lua")
    raw = (FIXTURES / path.name).read_bytes().replace(old, new)
    path.write_bytes(raw)
    with pytest.raises(DataError):
        import_file(db, path)
    row = db.execute("select * from imports").fetchone()
    assert row["status"] == "failed" and row["error"]
    assert row["original"] == raw and row["hash"] == hashlib.sha256(raw).hexdigest()
    assert db.execute("select count(*) from snapshots").fetchone()[0] == 0
    assert not list(db.execute("pragma foreign_key_check"))


def test_unstable_copy_rejected(tmp_path, monkeypatch):
    path = tmp_path / "Syndicator.lua"
    path.write_bytes(b"123")
    actual = Path.stat
    calls = 0

    def stat(self, *args, **kwargs):
        nonlocal calls
        if self == path:
            calls += 1
            if calls == 2:
                with self.open("ab") as f:
                    f.write(b"4")
        return actual(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    with pytest.raises(DataError, match="changed"):
        stable_read(path)


def test_concurrent_import_and_schema_guard(tmp_path):
    path = tmp_path / "db"

    def run(_):
        with closing(connect(path)) as db:
            return import_file(db, FIXTURES / "AppData.lua")

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(run, range(2))) == ["already imported", "imported"]
    with closing(connect(path)) as db:
        assert db.execute("pragma foreign_keys").fetchone()[0] == 1
        db.execute("pragma user_version=99")
    with pytest.raises(DataError, match="version"):
        connect(path)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("pragma user_version").fetchone()[0] == 99


def test_config_and_missing_exports(tmp_path, capsys):
    config = tmp_path / "config.toml"
    config.write_text(f'database="db"\ninbox="{FIXTURES.as_posix()}"')
    assert main(["--config", str(config), "ingest"]) == 0
    assert (tmp_path / "db").exists()
    assert main(["--db", str(tmp_path / "missing"), "account"]) == 1
    assert "database missing" in capsys.readouterr().err


@pytest.mark.private
def test_private_export_replay(db):
    private_data = FIXTURES.parents[1] / "data"
    root = Path(os.environ.get("FOREVER_INBOX", private_data / "inbox"))
    baseline = Path(
        os.environ.get("FOREVER_BASELINE", private_data / "private-regression/expected-report.json")
    )
    if not baseline.is_file():
        pytest.fail("provide a reviewed local baseline via FOREVER_BASELINE")
    expected = json.loads(baseline.read_bytes())
    files = sorted(p for p in root.iterdir() if p.is_file() and source_for(p))
    assert files, "private regression requires local exports"
    for p in files:
        assert import_file(db, p) == "imported"
    result = report(db)
    assert result == expected
    for p in reversed(files):
        assert import_file(db, p) == "already imported"
    assert report(db) == result
    assert not list(db.execute("pragma foreign_key_check"))
    assert db.execute("pragma integrity_check").fetchone()[0] == "ok"


def test_missing_prices_and_missing_cash_remain_unknown(db, tmp_path):
    j = tmp_path / "CraftersJournal.lua"
    j.write_text("CraftersJournalDB={scans={test={time=2,items={[100]={quantity=3,listings=1}}}}}")
    import_file(db, j)
    assert (
        tuple(db.execute("select min_unit,avg_unit,median,ladder from scan_items").fetchone())
        == (None,) * 4
    )
    assert account(db)["total"] is None
    s = tmp_path / "Syndicator.lua"
    s.write_bytes((FIXTURES / s.name).read_bytes().replace(b"money=240,", b""))
    import_file(db, s)
    assert account(db)["total"] is None and report(db)["ledger"]["postage"] is None


def test_fifo_rounding_and_recorded_auction_net(db, tmp_path):
    p = tmp_path / "TradeSkillMaster.lua"
    raw = (FIXTURES / p.name).read_bytes().replace(b"i:6217,1,1,20,", b"i:6217,1,1,3,")
    p.write_bytes(
        raw.replace(b"i:6217,1,3,24", b"i:6217,1,2,4").replace(
            b"i:6217,1,2,26,Merchant,First,13,Vendor", b"i:6217,1,1,26,Trader,First,13,Auction"
        )
    )
    import_file(db, p)
    vendor, auction = report(db)["ledger"]["sales"]
    assert vendor["matched_basis"] == 6 and vendor["roi_percent"] == "33.33"
    assert auction["matched_basis"] == 3 and auction["profit"] == 23


def test_non_economy_db_stays_intact(tmp_path):
    path = tmp_path / "other.db"
    with closing(sqlite3.connect(path)) as db:
        db.execute("create table user_table (data text)")
    with pytest.raises(DataError):
        connect(path)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("select name from sqlite_schema").fetchall() == [("user_table",)]


def test_raw_archive_replays_unknown_fields(db, tmp_path):
    p = tmp_path / "Syndicator.lua"
    raw = (FIXTURES / p.name).read_bytes() + b'Extra={opaque="\\255"}'
    p.write_bytes(raw)
    import_file(db, p)
    archive = db.execute("select hash,original from imports").fetchone()
    assert archive["original"] == raw
    assert archive["hash"] == hashlib.sha256(raw).hexdigest()


@pytest.mark.parametrize(
    "bad,reason",
    [
        (b'{"character":{}, "character":{}}', "duplicate"),
        (b'{"character":{"x":NaN}}', "constant"),
        (b'{"character":{"x":' + b"[" * 65 + b"]" * 65 + b"}}", "nesting"),
        (b'{"character":{"x":[' + b"0," * 50000 + b"0]}}", "count"),
        (b'{"character":{"x":"' + b"x" * (1024 * 1024) + b'"}}', "1 MiB"),
        (b'{"character":{}}; arbitraryCall()', "Extra data"),
    ],
)
def test_armory_rejects_ambiguous_or_unbounded_profile(tmp_path, bad, reason):
    p = tmp_path / "Example - Character.htm"
    p.write_bytes(
        b'<script id="character-profile-mount-initial-state">var characterProfileInitialState = '
        + bad
        + b";</script>"
    )
    with closing(connect(tmp_path / "db")) as db:
        with pytest.raises(DataError, match=reason):
            import_file(db, p)
        assert db.execute("select count(*) from snapshots").fetchone()[0] == 0
        row = db.execute("select status,original from imports").fetchone()
        assert row["status"] == "failed" and row["original"] == p.read_bytes()


def test_v7_revalidates_legacy_profiles_without_discarding_old_observations(tmp_path):
    path = tmp_path / "db"
    raw = (
        (FIXTURES / "First Test - Character.htm")
        .read_bytes()
        .replace(b'"level":12', b'"level":9,"level":12')
    )
    digest = hashlib.sha256(raw).hexdigest()
    with closing(connect(path)) as db:
        db.execute("drop table public_sources")
        db.execute("drop table profession_skills")
        db.execute("pragma user_version=6")
        db.execute(
            "insert into imports values(?, 'synthetic', 'Armory', ?, 1, 'accepted', null, ?)",
            (digest, len(raw), raw),
        )
        db.execute(
            "insert into snapshots(import_hash,dataset,scope,epoch,records,info) values(?, 'Armory','us/Test/Horde/First Test',100,1,?)",
            (digest, '{"level":12}'),
        )
        db.commit()
    with closing(connect(path)) as db:
        assert not report(db)["armory"]
        status, version, archive = db.execute(
            "select status,parser_version,original from imports"
        ).fetchone()
        assert (status, version, archive) == ("failed", 2, raw)
        assert db.execute("select info from snapshots").fetchone()[0] == '{"level":12}'


def test_v7_migration_failure_rolls_back_schema_and_preserves_archive(tmp_path):
    path = tmp_path / "db"
    with closing(connect(path)) as db:
        import_file(db, FIXTURES / "TradeSkillMaster.lua")
        db.execute("drop table public_sources")
        db.execute("drop table profession_skills")
        db.execute("pragma user_version=6")
        db.commit()
    from unittest.mock import patch

    with patch(
        "forever_economy.storage.store_profession_skills", side_effect=DataError("interrupted")
    ):
        with pytest.raises(DataError, match="interrupted"):
            connect(path)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("pragma user_version").fetchone()[0] == 6
        assert not db.execute(
            "select 1 from sqlite_schema where name='profession_skills'"
        ).fetchone()
        assert (
            db.execute("select original from imports").fetchone()[0]
            == (FIXTURES / "TradeSkillMaster.lua").read_bytes()
        )
    with closing(connect(path)) as db:
        assert db.execute("pragma user_version").fetchone()[0] == 8
