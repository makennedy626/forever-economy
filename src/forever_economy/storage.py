import json
import sqlite3
from collections.abc import Mapping
from importlib.resources import files
from pathlib import Path
from typing import Any

from .armory import PROFILE_VERSION, profile
from .fields import epoch_seconds
from .item_cache import store_item_cache
from .lots import parse_lots, store_lots
from .lua import DataError, assignments
from .recipes import store_profession_skills, store_recipes


def connect(path: Path, *, readonly: bool = False) -> sqlite3.Connection:
    if readonly:
        db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    try:
        db.execute("BEGIN" if readonly else "BEGIN IMMEDIATE")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        migrations = (
            "001_initial.sql",
            "002_journal_lots.sql",
            "003_item_cache.sql",
            "004_recipes.sql",
            "005_activity.sql",
            "006_daily_runs.sql",
            "007_profession_skills.sql",
            "008_public_sources.sql",
        )
        if not 0 <= version <= len(migrations):
            raise DataError(f"unsupported database version {version}")
        if version == 0:
            if readonly or db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone():
                raise DataError("expected a Forever Economy database")
        if readonly and version < len(migrations):
            raise DataError("database requires migration; run ingest first")
        for index, name in enumerate(migrations, 1):
            if version >= index:
                continue
            migration = files("forever_economy").joinpath("migrations", name).read_text()
            statement = ""
            for line in migration.splitlines(keepends=True):
                statement += line
                if sqlite3.complete_statement(statement):
                    db.execute(statement)
                    statement = ""
            if index == 2:
                for digest, raw in db.execute("""SELECT hash,original FROM imports
                        WHERE source='CraftersJournal' AND status='accepted' ORDER BY hash"""):
                    tracks = assignments(raw)[b"CraftersJournalDB"].get(b"track", {})
                    for sid, scope in db.execute(
                        """SELECT id,scope FROM snapshots
                            WHERE import_hash=? AND dataset='Journal tracking'""",
                        (digest,),
                    ):
                        store_lots(db, sid, parse_lots(tracks[scope.encode()]))
            if index == 3:
                for digest, raw in db.execute("""SELECT hash,original FROM imports
                        WHERE source='TradeSkillMaster' AND status='accepted' ORDER BY hash"""):
                    store_item_cache(db, digest, assignments(raw).get(b"TSMItemInfoDB"))
            if index == 4:
                for digest, raw in db.execute("""SELECT hash,original FROM imports
                        WHERE source='TradeSkillMaster' AND status='accepted' ORDER BY hash"""):
                    store_recipes(db, digest, assignments(raw)[b"TradeSkillMasterDB"])
            if index == 7:
                for digest, raw in db.execute("""SELECT hash,original FROM imports
                        WHERE source='TradeSkillMaster' AND status='accepted' ORDER BY hash"""):
                    store_profession_skills(db, digest, assignments(raw)[b"TradeSkillMasterDB"])
                for digest, raw in db.execute("""SELECT hash,original FROM imports
                        WHERE source='Armory' AND status='accepted' ORDER BY hash""").fetchall():
                    try:
                        profile(raw)
                    except (KeyError, ValueError, TypeError) as exc:
                        # Preserve the old observation, but exclude it from skill and identity joins.
                        db.execute(
                            "UPDATE snapshots SET dataset='Unverified legacy profile' WHERE import_hash=? AND dataset='Armory'",
                            (digest,),
                        )
                        db.execute(
                            "UPDATE imports SET status='failed', error=? WHERE hash=?",
                            (f"Armory: {exc}", digest),
                        )
                    db.execute(
                        "UPDATE imports SET parser_version=? WHERE hash=?",
                        (PROFILE_VERSION, digest),
                    )
            db.execute(f"PRAGMA user_version={index}")
        db.commit()
    except BaseException:
        db.close()
        raise
    return db


def snapshot(
    db: sqlite3.Connection,
    digest: str,
    dataset: str,
    scope: str,
    epoch: int | None,
    records: int,
    info: Mapping[str, Any] | None = None,
) -> int:
    if epoch is not None:
        epoch_seconds(epoch, dataset)
    row = db.execute(
        "INSERT INTO snapshots(import_hash,dataset,scope,epoch,records,info) VALUES(?,?,?,?,?,?)",
        (digest, dataset, scope, epoch, records, json.dumps(info or {}, sort_keys=True)),
    )
    assert row.lastrowid is not None
    return row.lastrowid
