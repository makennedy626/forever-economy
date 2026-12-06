import json
from contextlib import closing
from email.message import Message
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from forever_economy import cli, sync
from forever_economy.ingest import import_file
from forever_economy.lua import DataError
from forever_economy.market import market_snapshot
from forever_economy.public_prices import FEEDS, REALM, REGION, public_datasets
from forever_economy.storage import connect, snapshot

FIX = Path(__file__).parents[1] / "fixtures"
HEADER = b"itemId,name,marketValue,minBuyout,recent,historical,updatedAt\n"
ROW = b'100,"Fiber, blue",34,15,21,60,2026-01-01T00:00:00Z\n'
REGIONAL = (
    b"itemId,name,marketValue,historical,avgSalePrice,saleRate,soldPerDay,updatedAt\n"
    b"100,,40,70,45,0.124,12.35,2026-01-01T00:00:00Z\n"
)
HTML = (
    (FIX / "First Test - Character.htm")
    .read_bytes()
    .replace(b'"ruleset":{"name":"Test"}', b'"slug":"first-test","ruleset":{"name":"Normal"}')
)


@pytest.mark.parametrize(
    "data",
    [
        b"",
        HEADER,
        HEADER + ROW + ROW,
        HEADER + ROW.replace(b"34,", b"-1,"),
        HEADER + ROW.replace(b"34,", b"1.5,"),
        HEADER + ROW.replace(b"100,", b"i:100,"),
        HEADER + ROW.replace(b"15,", b""),
        HEADER + ROW + ROW.replace(b"100,", b"110,").replace(b"2026", b"2025"),
        HEADER + ROW.replace(b"00Z", b"00+02:00"),
        HEADER + ROW.replace(b"100,", b"0,"),
    ],
)
def test_bad_realm_data_fails_closed(data):
    with pytest.raises(DataError):
        list(public_datasets(REALM, data))


def test_regional_precision_and_order():
    sale = list(public_datasets(REGION, REGIONAL))[-1]
    assert sale.scope == "Forever-US"
    assert dict(zip(sale.fields, sale.rows["i:100"], strict=True)) == {
        "regionSale": 45,
        "regionSalePercent": 124,
        "regionSoldPerDay": 12350,
    }
    for value in (b"0.0124", b"1.001", b"1e-2"):
        with pytest.raises(DataError):
            list(public_datasets(REGION, REGIONAL.replace(b"0.124", value)))


def test_public_prices_preserve_prior_evidence_scope_and_clock(tmp_path, monkeypatch):
    tick = 2000000000
    monkeypatch.setattr(sync.time, "time", lambda: tick)
    fetch = MagicMock(return_value=(HEADER + ROW, '"tag"', None))
    monkeypatch.setattr(sync, "download", fetch)
    with closing(connect(tmp_path / "db")) as db:
        assert sync.refresh(db, REALM) == "imported"
        assert sync.refresh(db, REALM) == "cached" and fetch.call_count == 1
        public = db.execute(
            "select * from snapshots where dataset='Public AUCTIONDB_NON_COMMODITY_DATA'"
        ).fetchone()
        ds = "AUCTIONDB_NON_COMMODITY_DATA"
        epoch = public["epoch"]

        def choose(at, scope="Normal-Horde"):
            return market_snapshot(db, ds, scope, at, 500)["id"]

        assert choose(epoch) == public["id"]
        for when, scope in [
            (epoch - 1, "Normal-Horde"),
            (epoch + 501, "Normal-Horde"),
            (epoch, "Other-Horde"),
        ]:
            with pytest.raises(DataError):
                choose(when, scope)
        assert dict(
            db.execute("select metric,value from prices where snapshot=?", (public["id"],))
        ) == {"minBuyout": 15, "marketValueRecent": 21}
        assert db.execute("select original from imports").fetchone()[0] == HEADER + ROW
        tick += 14400
        fetch.return_value = None
        assert sync.refresh(db, REALM) == "unchanged"
        assert fetch.call_args.args[1]["etag"] == '"tag"'
        tick += 14400
        fetch.return_value = (HEADER + ROW + ROW, "bad", None)
        with pytest.raises(DataError, match="duplicate"):
            sync.refresh(db, REALM)
        assert db.execute("select count(*) from imports").fetchone()[0] == 1
        assert db.execute("select etag from public_sources").fetchone()[0] == '"tag"'
        import_file(db, FIX / "Syndicator.lua")
        digest = db.execute("select hash from imports where source='Syndicator'").fetchone()[0]
        native = snapshot(db, digest, ds, "Normal-Horde", epoch, 1)
        assert choose(epoch) == native


def test_companion_uses_local_roster_caches_and_keeps_reports_offline(
    tmp_path, monkeypatch, capsys
):
    folder = tmp_path / "local"
    folder.mkdir()
    (folder / "Syndicator.lua").write_bytes(
        (FIX / "Syndicator.lua")
        .read_bytes()
        .replace(b'character="First"', b'character="First Test"')
        .replace(b'character="Second"', b'character="Second Test"')
    )
    cfg = tmp_path / "private.toml"
    cfg.write_text(
        'database="db"\n[sync]\nprices=true\narmory=true\nrealm="Test"\nsaved_variables="local"\n'
    )
    monkeypatch.setattr(sync.time, "sleep", lambda _: None)
    calls = []

    def get(url, cached):
        calls.append(url)
        if url == FEEDS[REALM]:
            return HEADER + ROW, None, None
        if url == FEEDS[REGION]:
            return REGIONAL, None, None
        return HTML, None, None  # Second Test receives a mismatched response.

    monkeypatch.setattr(sync, "download", get)
    args = ["--config", str(cfg), "--format", "json"]
    assert sync.main(args) == 1
    output = capsys.readouterr()
    assert "different character" in output.err
    data = json.loads(output.out)
    assert len(data["armory"]) == 1 and len(data["market"]["sources"]) == 6
    assert calls == [*FEEDS.values(), sync.ARMORY + "first-test/", sync.ARMORY + "second-test/"]
    calls.clear()
    assert cli.main(["--config", str(cfg), "report", "--format", "json"]) == 0
    assert not calls and json.loads(capsys.readouterr().out) == data
    assert sync.main(args) == 1 and calls == [sync.ARMORY + "second-test/"]
    assert json.loads(capsys.readouterr().out) == data
    with closing(connect(tmp_path / "db")) as db:
        modified = tmp_path / "Syndicator.lua"
        modified.write_bytes((folder / modified.name).read_bytes() + b"\n")
        import_file(db, modified)
        with pytest.raises(DataError, match="inventory-hash"):
            sync.roster(db, "Test", None)


def test_network_boundary_and_conditional_request(monkeypatch):
    transport = MagicMock()
    monkeypatch.setattr(sync.http.client, "HTTPSConnection", transport)
    with pytest.raises(DataError, match="unsupported public URL"):
        sync.download("https://example.org/", None)
    assert not transport.called
    response = transport.return_value.getresponse.return_value.__enter__.return_value
    response.headers = Message()
    response.headers["Content-Type"] = "text/csv"
    response.getheader.return_value = None
    response.status = 304
    assert sync.download(FEEDS[REALM], {"etag": '"ok"', "modified": None}) is None
    assert transport.return_value.request.call_args.kwargs["headers"]["If-None-Match"] == '"ok"'
    for status in (301, 302, 401, 403, 429, 500):
        response.status = status
        with pytest.raises(DataError, match=str(status)):
            sync.download(FEEDS[REALM], None)
    response.status = 200
    response.read.return_value = b"short"
    response.getheader.return_value = "42"
    with pytest.raises(DataError, match="truncated"):
        sync.download(FEEDS[REALM], None)
    response.getheader.return_value = str(sync.MAX_CSV + 1)
    with pytest.raises(DataError, match="length"):
        sync.download(FEEDS[REALM], None)
