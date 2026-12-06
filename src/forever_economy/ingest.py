import csv
import hashlib
import os
import re
import sqlite3
import stat
from pathlib import Path

from . import accounting, diagnostics, syndicator
from .appdata import datasets
from .armory import PROFILE_VERSION, profile
from .fields import table
from .item_cache import store_item_cache
from .lua import MAX_BYTES, DataError, assignments
from .public_prices import CREDIT, FEEDS, public_datasets
from .recipes import store_profession_skills, store_recipes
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


def normalize(db: sqlite3.Connection, digest: str, source: str, data: bytes) -> None:
    if source == "AppData" or source in FEEDS:
        for ds in datasets(data) if source == "AppData" else public_datasets(source, data):
            metadata: dict[str, object] = {"fields": ds.fields}
            if source in FEEDS:
                metadata.update(url=FEEDS[source], credit=CREDIT)
            sid = snapshot(db, digest, ds.kind, ds.scope, ds.epoch, len(ds.rows), metadata)
            db.executemany(
                "INSERT INTO prices VALUES(?,?,?,?)",
                (
                    (sid, item, metric, value)
                    for item, values in ds.rows.items()
                    for metric, value in zip(ds.fields, values, strict=True)
                ),
            )
    elif source == "Armory":
        scope, epoch, info = profile(data)
        snapshot(db, digest, "Armory", scope, epoch, 1, info)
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
            store_profession_skills(db, digest, tsm)
            store_item_cache(db, digest, root.get(b"TSMItemInfoDB"))


def import_file(db: sqlite3.Connection, path: Path) -> str:
    source = source_for(path)
    if source is None:
        raise DataError(f"unrecognized export name: {path.name}")
    data = stable_read(path)
    with db:
        db.execute("BEGIN IMMEDIATE")
        status, error = store_capture(db, source, str(path.resolve()), data)
    if error:
        raise DataError(error)
    return status


def store_capture(
    db: sqlite3.Connection, source: str, origin: str, data: bytes
) -> tuple[str, str | None]:
    """Store within the caller's write transaction, including failure diagnostics."""
    version = PROFILE_VERSION if source == "Armory" else PARSER_VERSION
    digest = hashlib.sha256(data).hexdigest()
    error = None
    existing = db.execute("SELECT status,source FROM imports WHERE hash=?", (digest,)).fetchone()
    if existing and existing["source"] != source:
        raise DataError("identical bytes labeled as different sources")
    if existing and existing["status"] == "accepted":
        return "already imported", None
    db.execute(
        "INSERT OR IGNORE INTO imports VALUES(?,?,?,?,?,'accepted',NULL,?)",
        (digest, origin, source, len(data), version, data),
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
        ("failed" if error else "accepted", error, version, digest),
    )
    return ("failed" if error else "imported"), error
