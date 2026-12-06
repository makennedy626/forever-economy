import json
from contextlib import closing
from pathlib import Path

import pytest

from forever_economy.cli import main
from forever_economy.ingest import import_file
from forever_economy.lots import observed_lots, parse_lots
from forever_economy.lua import DataError
from forever_economy.storage import connect

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "CraftersJournal.lua"


def test_migration_backfills_historical_lots_and_preserves_duplicate_detection(tmp_path):
    path = tmp_path / "db"
    with closing(connect(path)) as db:
        import_file(db, FIXTURE)
        expected = observed_lots(db, "test-Horde", 100)
        assert expected["lots"] == [dict(stack=1, buyout=17, listings=7)]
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
        db.execute("drop table journal_lots")
        db.execute("pragma user_version=1")
        db.commit()
    with pytest.raises(DataError, match="migration"):
        connect(path, readonly=True)
    with closing(connect(path)) as db:
        assert observed_lots(db, "test-Horde", 100) == expected
        assert import_file(db, FIXTURE) == "already imported"
        assert not list(db.execute("pragma foreign_key_check"))


def test_cli_lots_use_precise_price_and_whole_stack_shape(tmp_path, capsys):
    path = tmp_path / FIXTURE.name
    path.write_bytes(
        FIXTURE.read_bytes().replace(
            b";100:1:17:?=4001000002", b";100:3:10:?=1;100:2:7:A=1;100:2:7:B=1000;100:1:4:?=1"
        )
    )
    args = ["--db", str(tmp_path / "db")]
    assert main([*args, "ingest", str(path)]) == 0
    capsys.readouterr()
    assert main([*args, "lots", "100", "--scope", "test-Horde", "--format", "json"]) == 0
    r = json.loads(capsys.readouterr().out)
    assert r["epoch"] == 45 and r["lots"] == [
        dict(stack=3, buyout=10, listings=1),
        dict(stack=2, buyout=7, listings=2),
        dict(stack=1, buyout=4, listings=1),
    ]
    assert main([*args, "lots", "100", "--scope", "other"]) == 1


@pytest.mark.parametrize("packed", [b";100:0:10:?=1", b";100:1:0:?=2", b";100:1:10:?=0"])
def test_zero_or_invalid_lots_are_rejected(packed):
    with pytest.raises(DataError):
        parse_lots({b"v": 3, b"packed": packed})
