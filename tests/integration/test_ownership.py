import hashlib
import json
from contextlib import closing
from pathlib import Path

import pytest

from forever_economy.cli import main
from forever_economy.ingest import import_file
from forever_economy.lua import DataError
from forever_economy.ownership import recipe_evidence
from forever_economy.storage import connect

FIX = Path(__file__).parents[1] / "fixtures"


def test_cross_source_spell_identity_conflict_absence_and_capture_selection(tmp_path, capsys):
    # Fictional test identity generated from the avatar number to exercise hex conversion.
    guid = "Player-" + str(999) + "-" + format(42, "08X")
    t = tmp_path / "TradeSkillMaster.lua"
    named = (
        '["s@First Test - Horde - Test@internalData@playerProfessions"]={Weaving={link="|Htrade:'
        + guid
        + ':1:2|h[Weaving]|h"}},'
    )
    t.write_text("TradeSkillMasterDB={" + named + '["f@Horde - Test@internalData@crafts"]={}}')
    j = tmp_path / "CraftersJournal.lua"
    j.write_bytes(
        (FIX / j.name)
        .read_bytes()
        .replace(
            b"CraftersJournalDB = {",
            (
                'CraftersJournalDB = {known={["Alias-'
                + guid
                + '"]={Weaving={45}},["Legacy"]={Weaving={46}}},'
            ).encode(),
        )
    )
    a = tmp_path / "First Test - Character.htm"
    avatar = '"avatar":{"url":"https://render.worldofwarcraft.com/forever-us/character/999/42/42-avatar.jpg"},'
    a.write_text((FIX / a.name).read_text().replace('"name":"First"', avatar + '"name":"First"'))
    dbpath = tmp_path / "db"
    with closing(connect(dbpath)) as db:
        for p in (t, j, a):
            import_file(db, p)
    args = [
        "--db",
        str(dbpath),
        "recipe-evidence",
        "--scope",
        "Horde - Test",
        "--crafter",
        "First Test",
        "--spell",
        "45",
        "--spell",
        "46",
        "--format",
        "json",
    ]
    assert main(args) == 0
    out = capsys.readouterr().out
    assert guid not in out
    r = json.loads(out)
    assert r["identity_evidence"] == "TSM trade link corroborated by Armory avatar"
    assert [s["ownership"] for s in r["spells"]] == ["observed", "unknown"]
    assert r["matched_journal_keys"] == 1 and r["journal_owner_keys"] == 2
    with closing(connect(dbpath)) as db:
        a.write_text(a.read_text().replace("/42-avatar", "/13-avatar").replace("100000", "200000"))
        import_file(db, a)
        conflict = recipe_evidence(db, "Horde - Test", "First Test", [45], None, None)
        assert (
            conflict["matched_journal_keys"] == 0
            and conflict["spells"][0]["ownership"] == "unknown"
        )
        assert "disagree" in conflict["identity_evidence"]
        chosen = hashlib.sha256(j.read_bytes()).hexdigest()
        j.write_bytes(j.read_bytes() + b"\n")
        import_file(db, j)
        with pytest.raises(DataError, match="--journal-hash"):
            recipe_evidence(db, "Horde - Test", "First Test", [], None, None)
        assert (
            recipe_evidence(db, "Horde - Test", "First Test", [], None, chosen)["sources"][
                "journal"
            ]["hash"]
            == chosen
        )
