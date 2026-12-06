import base64
import json
import zlib
from contextlib import closing
from pathlib import Path

import pytest

from forever_economy.cli import main
from forever_economy.ingest import import_file
from forever_economy.item_cache import decode_rows
from forever_economy.lua import DataError
from forever_economy.storage import connect

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def compressed(raw):
    return base64.b64encode(zlib.compress(raw, wbits=-15))


def cache_blob():
    # Two flat rows. 100 is a trade good; 101 is a weapon priced by variant.
    fields = bytes([5, 0, 20, 0x18, 120, 0x18, 31, 0, 7, 0, 1, 0, 1, 0, 0x20])
    return compressed(
        b"\x98\x1eEi:100COre" + fields + b"Ei:101CArm" + fields.replace(b"\x07", b"\x02")
    )


def tsm_file(path, blob, version=b"20,enUS,1.60.9,123"):
    path.write_bytes(
        (FIXTURES / "TradeSkillMaster.lua").read_bytes()
        + b'TSMItemInfoDB={versionStr="'
        + version
        + b'",data="'
        + blob
        + b'"}'
    )


def test_cache_decoder_and_bounds(monkeypatch):
    rows = list(decode_rows(cache_blob()))
    assert len(rows) == 2 and rows[0][:7] == ("i:100", "Ore", 5, 0, 20, 120, 31)
    assert rows[0][-1] is None
    monkeypatch.setattr("forever_economy.item_cache.MAX_DECODED", 24)
    with pytest.raises(DataError, match="oversized"):
        list(decode_rows(cache_blob()))


@pytest.mark.parametrize(
    "raw", [b"\x81", b"\x80trailing", b"\x9f", b"\x8f\x81", b"\x8fAiAq" + bytes([0]) * 13]
)
def test_malformed_rows_fail_closed(raw):
    with pytest.raises(DataError):
        list(decode_rows(compressed(raw)))


def test_unknown_cache_retains_accounting_and_no_partial_prices(tmp_path):
    path = tmp_path / "TradeSkillMaster.lua"
    with closing(connect(tmp_path / "db")) as db:
        for blob, version in [
            (cache_blob(), b"99,enUS,1.60.9,123"),
            (b"invalid", b"20,enUS,1.60.9,123"),
        ]:
            tsm_file(path, blob, version)
            assert import_file(db, path) == "imported"
        assert (
            db.execute("select count(*) from item_caches where error is not null").fetchone()[0]
            == 2
        )
        assert db.execute("select count(*) from item_metadata").fetchone()[0] == 0
        assert db.execute("select count(*) from events").fetchone()[0] > 0


def test_vendor_cli_allocates_once_and_explains_rejections(tmp_path, capsys):
    db_path = tmp_path / "db"
    config = tmp_path / "config.toml"
    config.write_text(
        '[vendor]\nscope="test-Horde"\nowner="First-Test"\nbudget=1000\ncash_reserve=100\n'
        "outstanding=115\nexposure_limit=200\nmax_age_seconds=10"
    )
    with closing(connect(db_path)) as db:
        import_file(db, FIXTURES / "Syndicator.lua")
        p = tmp_path / "TradeSkillMaster.lua"
        tsm_file(p, cache_blob())
        import_file(db, p)
        j = tmp_path / "CraftersJournal.lua"
        j.write_bytes(
            (FIXTURES / j.name)
            .read_bytes()
            .replace(
                b";100:1:17:?=4001000002", b";100:1:17:?=10;100:2:33:?=1;101:1:9:?=1;102:1:7:?=1"
            )
        )
        import_file(db, j)
        # Migrate a real v2 storage state from immutable archived bytes.
        for table in (
            "public_sources",
            "profession_skills",
            "daily_runs",
            "activity",
            "recipe_inputs",
            "recipe_owners",
            "recipes",
            "recipe_books",
        ):
            db.execute(f"DROP TABLE {table}")
        db.execute("drop table item_metadata")
        db.execute("drop table item_caches")
        db.execute("pragma user_version=2")
        db.commit()
    with closing(connect(db_path)) as db:
        assert db.execute("select count(*) from item_metadata").fetchone()[0] == 2

    args = ["--db", str(db_path), "--config", str(config), "opportunities", "--format", "json"]

    def plan(*extra):
        assert main([*args, *extra]) == 0
        return json.loads(capsys.readouterr().out)

    result = plan("--as-of", "45")
    assert result["blockers"] == []
    assert result["spend_limit"] == 85 and result["allocated"] == 85
    assert [(r["lots"], r["stack"]) for r in result["queue"]] == [(5, 1)]
    assert result["projected_profit"] == 515
    assert result["item_evidence"]["build"] == "1.60.9.123"
    assert result["skips"]["variant-sensitive class requires exact item evidence"] == 1
    assert result["skips"]["missing NPC payout"] == 1
    config.write_text(config.read_text() + "\n[daily.minutes_per_action]\nvendor=2\n")
    assert main(args[:4] + ["daily", "--minutes", "2", "--as-of", "45", "--format", "json"]) == 0
    daily_result = json.loads(capsys.readouterr().out)
    # A single larger stack beats repeating the standalone allocator's selected group.
    assert [
        (r["repetitions"], r["projected_profit"], r["capital"]) for r in daily_result["queue"]
    ] == [(1, 207, 33)]
    assert plan("--as-of", "56")["queue"] == []
    assert plan("--as-of", "44")["market_evidence"] is None
    assert plan("--as-of", "45", "--cash-reserve", "240")["allocated"] == 0
    assert plan("--as-of", "45", "--scope", "other")["queue"] == []
    assert plan("--as-of", "45", "--item", "100", "--budget", "16")["allocated"] == 0
