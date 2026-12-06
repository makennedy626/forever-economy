import hashlib
import json
from contextlib import closing
from pathlib import Path

import pytest

from forever_economy.cli import main
from forever_economy.ingest import import_file
from forever_economy.lua import DataError
from forever_economy.recipes import recipe_book
from forever_economy.storage import connect

FIELDS = b"""["f@Horde - Test@internalData@crafts"] = {
 ["c:11"]={name="Split",profession="Weaving",itemString="i:10:1",hasCD=false,
           mats={["i:12"]=2},numResult=3,players={First={maxRecipeQuality=1}}},
 ["c:12"]={name="Join",profession="Weaving",itemString="i:12",hasCD=true,
           mats={["i:10:1"]=3},numResult=2,players={First=true,Second=true}}},
"""
SOURCE = (Path(__file__).parents[1] / "fixtures/TradeSkillMaster.lua").read_bytes()
SCOPE = "Horde - Test"


def write_source(path, fields=FIELDS):
    raw = SOURCE.replace(b"TradeSkillMasterDB = {", b"TradeSkillMasterDB = {" + fields)
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def test_selected_recipes_migration_and_public_cli(tmp_path, capsys):
    path, database = tmp_path / "TradeSkillMaster.lua", tmp_path / "db"
    digest = write_source(
        path,
        FIELDS
        + b"""["s@First - Horde - Test@internalData@playerProfessions"]={
        Weaving={level=14,maxLevel=15}, Station={level=0,maxLevel=0},
        Invalid={level=22,maxLevel=10}, NoLevel={link="test"}},""",
    )
    with closing(connect(database)) as db:
        import_file(db, path)
        first = recipe_book(db, SCOPE, "First")
        assert len(first["recipes"]) == 2
        assert first["skills"]["Weaving"]["level"] == 14 and first["skills"]["Weaving"]["cap"] == 15
        for name in ("Station", "Invalid", "NoLevel"):
            assert first["skills"][name]["level"] is None and first["skills"][name]["issue"]
        assert not recipe_book(db, SCOPE, "Second")["skills"]
        for t in (
            "public_sources",
            "profession_skills",
            "daily_runs",
            "activity",
            "recipe_inputs",
            "recipe_owners",
            "recipes",
            "recipe_books",
        ):
            db.execute(f"DROP TABLE {t}")
        db.execute("PRAGMA user_version=3")
        db.commit()
    with closing(connect(database)) as db:
        assert recipe_book(db, SCOPE, "First") == first
        assert import_file(db, path) == "already imported"
        assert not list(db.execute("PRAGMA foreign_key_check"))
        assert not recipe_book(db, SCOPE, "Third")["recipes"]
        later = write_source(path, b"")
        import_file(db, path)
        with pytest.raises(DataError, match="single untimed"):
            recipe_book(db, SCOPE, "Second")
        with pytest.raises(DataError, match="no recipe book"):
            recipe_book(db, SCOPE, "Second", later)
    args = [
        "--db",
        str(database),
        "crafts",
        "--scope",
        SCOPE,
        "--crafter",
        "Second",
        "--recipe-hash",
        digest,
    ]
    assert main([*args, "--format", "json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["recipes"] == [
        dict(
            name="Join",
            profession="Weaving",
            output="i:12",
            craft="c:12",
            cooldown=True,
            midpoint_units=2,
            inputs={"i:10:1": 3},
        )
    ]
    assert main(args) == 0
    assert "3 × i:10:1" in capsys.readouterr().out


@pytest.mark.parametrize(
    "before,after",
    [
        (b"numResult=2", b"numResult=0"),
        (b"hasCD=true", b"hasCD=1"),
        (b"Second=true", b"Second=false"),
        (b'["i:10:1"]=3', b'["i:10:1"]=-1'),
    ],
)
def test_malformed_book_retains_independent_accounting_no_partial_recipes(tmp_path, before, after):
    path = tmp_path / "TradeSkillMaster.lua"
    write_source(path, FIELDS.replace(before, after))
    with closing(connect(tmp_path / "db")) as db:
        import_file(db, path)
        assert db.execute("SELECT count(*) FROM recipes").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM events").fetchone()[0] > 0
        with pytest.raises(DataError, match="c:12"):
            recipe_book(db, SCOPE, "First")
