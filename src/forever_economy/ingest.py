import csv
import hashlib
import json
import os
import re
import sqlite3
import stat
from pathlib import Path
from typing import Any

from . import accounting, diagnostics, syndicator
from .appdata import datasets
from .fields import integer, table
from .item_cache import store_item_cache
from .lua import MAX_BYTES, DataError, assignments
from .recipes import store_recipes
from .storage import snapshot

PARSER_VERSION = 1
NAMES = {"AppData", "Auctionator", "CraftersJournal", "Syndicator", "TradeSkillMaster"}


def source_for(path: Path) -> str | None:
    stem = re.sub(r"\s*\(\d+\)$", "", path.stem)
    if path.suffix.lower() == ".lua" and stem in NAMES:
        return stem
    if path.suffix.lower() in {".htm", ".html"} and stem.endswith(" - Character"):
        return "Armory"
    return None


def stable_read(path: Path) -> bytes:
    def identity(s: os.stat_result) -> tuple[int, ...]:
        return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns

    before = path.stat()
    if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_BYTES:
        raise DataError(f"{path.name}: expected regular export within size limit")
    with path.open("rb") as file:
        opened = os.fstat(file.fileno())
        data = file.read(MAX_BYTES + 1)
        after = os.fstat(file.fileno())
    if (
        len({identity(s) for s in (before, opened, after, path.stat())}) != 1
        or len(data) != before.st_size
    ):
        raise DataError(f"{path.name}: export changed during read")
    return data


def armory_character(data: bytes) -> dict[str, Any]:
    match = re.search(
        rb'<script\b[^>]* id="character-profile-mount-initial-state"[^>]*>'
        rb"\s*var characterProfileInitialState\s*=\s*(.*?)\s*;?\s*</script>",
        data,
        re.DOTALL,
    )
    if not match:
        raise DataError("missing Armory profile JSON")
    char = json.loads(match[1])["character"]
    if not isinstance(char, dict):
        raise DataError("Armory character must be an object")
    return char


def armory(db: sqlite3.Connection, digest: str, data: bytes) -> None:
    char = armory_character(data)
    name = char["name"] + " " + char["surname"]
    scope = "/".join([char["region"], char["ruleset"]["name"], char["faction"]["name"], name])
    professions = {
        t["name"]: [integer(t["skillPoints"], "skill"), integer(t["maxSkillPoints"], "maximum")]
        for p in char["professions"]["primaries"]
        for t in p["tiers"]
    }
    snapshot(
        db,
        digest,
        "Armory",
        scope,
        integer(char["lastUpdatedTimestamp"]["epoch"], "epoch ms") // 1000,
        1,
        {
            "character": name,
            "level": integer(char["level"], "level", 1),
            "primary_professions": professions,
        },
    )


def normalize(db: sqlite3.Connection, digest: str, source: str, data: bytes) -> None:
    if source == "AppData":
        for ds in datasets(data):
            sid = snapshot(
                db, digest, ds.kind, ds.scope, ds.epoch, len(ds.rows), {"fields": ds.fields}
            )
            db.executemany(
                "INSERT INTO prices VALUES(?,?,?,?)",
                (
                    (sid, item, metric, value)
                    for item, values in ds.rows.items()
                    for metric, value in zip(ds.fields, values, strict=True)
                ),
            )
    elif source == "Armory":
        armory(db, digest, data)
    else:
        root = assignments(data)
        if source == "Syndicator":
            syndicator.ingest(db, digest, table(root[b"SYNDICATOR_DATA"], "SYNDICATOR_DATA"))
        elif source == "Auctionator":
            diagnostics.auctionator(db, digest, root)
        elif source == "CraftersJournal":
            diagnostics.journal(db, digest, table(root[b"CraftersJournalDB"], "CraftersJournalDB"))
        elif source == "TradeSkillMaster":
            tsm = table(root[b"TradeSkillMasterDB"], "TradeSkillMasterDB")
            accounting.ingest(db, digest, tsm)
            store_recipes(db, digest, tsm)
            store_item_cache(db, digest, root.get(b"TSMItemInfoDB"))


def import_file(db: sqlite3.Connection, path: Path) -> str:
    source = source_for(path)
    if source is None:
        raise DataError(f"unrecognized export name: {path.name}")
    data = stable_read(path)
    digest = hashlib.sha256(data).hexdigest()
    error = None
    with db:
        db.execute("BEGIN IMMEDIATE")
        existing = db.execute(
            "SELECT status,source FROM imports WHERE hash=?", (digest,)
        ).fetchone()
        if existing and existing["source"] != source:
            raise DataError("identical bytes labeled as different sources")
        if existing and existing["status"] == "accepted":
            return "already imported"
        db.execute(
            "INSERT OR IGNORE INTO imports VALUES(?,?,?,?,?,'accepted',NULL,?)",
            (digest, str(path.resolve()), source, len(data), PARSER_VERSION, data),
        )
        db.execute("SAVEPOINT normalize")
        try:
            normalize(db, digest, source, data)
        except (
            DataError,
            KeyError,
            ValueError,
            TypeError,
            AttributeError,
            OverflowError,
            RecursionError,
            csv.Error,
            sqlite3.IntegrityError,
        ) as exc:
            db.execute("ROLLBACK TO normalize")
            error = f"{source}: {exc}"
        db.execute("RELEASE normalize")
        db.execute(
            "UPDATE imports SET status=?, error=?, parser_version=? WHERE hash=?",
            ("failed" if error else "accepted", error, PARSER_VERSION, digest),
        )
    if error:
        raise DataError(error)
    return "imported"
