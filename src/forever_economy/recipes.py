"""Saved TSM profession scans, scoped by export and native faction-realm."""

import re
import sqlite3
from typing import Any

from .fields import integer, table, text
from .lua import DataError

BOOK = re.compile(rb"f@([^@]+)@internalData@crafts")


def store_profession_skills(db: sqlite3.Connection, digest: str, root: dict[Any, Any]) -> None:
    for key, value in root.items():
        if not isinstance(key, bytes) or not re.fullmatch(
            rb"s@[^@]+@internalData@playerProfessions", key
        ):
            continue
        field = text(key, "playerProfessions")
        for name, record in table(value, field).items():
            profession = text(name, field)
            path = f"{field}[{profession}]"
            info = table(record, path)
            level = cap = None
            issue = None
            try:
                level = integer(info.get(b"level"), path + ".level")
                cap = integer(info.get(b"maxLevel"), path + ".maxLevel", 1)
                if level > cap:
                    raise DataError(f"{path}: recorded level exceeds cap")
            except DataError as exc:
                level = cap = None
                issue = str(exc)
            db.execute(
                "INSERT INTO profession_skills VALUES(?,?,?,?,?,?)",
                (digest, field, profession, level, cap, issue),
            )


def store_recipes(db: sqlite3.Connection, digest: str, root: dict[Any, Any]) -> None:
    for key, value in root.items():
        match = BOOK.fullmatch(key) if isinstance(key, bytes) else None
        if not match:
            continue
        scope = text(match[1], "craft scope")
        field = text(key, "craft field")
        db.execute("INSERT INTO recipe_books VALUES(?,?,?,NULL)", (digest, scope, field))
        db.execute("SAVEPOINT recipe_book")
        try:
            for raw_id, raw_info in table(value, field).items():
                craft = text(raw_id, field)
                path = f"{field}[{craft}]"
                info = table(raw_info, path)
                cd = info.get(b"hasCD")
                if type(cd) is not bool:
                    raise DataError(f"{path}.hasCD: expected boolean")
                ids = (digest, scope, craft)
                db.execute(
                    "INSERT INTO recipes VALUES(?,?,?,?,?,?,?,?)",
                    (
                        *ids,
                        text(info.get(b"name"), path + ".name"),
                        text(info.get(b"profession"), path + ".profession"),
                        text(info.get(b"itemString"), path + ".itemString"),
                        integer(info.get(b"numResult"), path + ".numResult", 1),
                        int(cd),
                    ),
                )
                for mat, qty in table(info.get(b"mats"), path + ".mats").items():
                    db.execute(
                        "INSERT INTO recipe_inputs VALUES(?,?,?,?,?)",
                        (*ids, text(mat, path + ".mats"), integer(qty, path + ".mats", 1)),
                    )
                for owner, details in table(info.get(b"players"), path + ".players").items():
                    if details is not True and not isinstance(details, dict):
                        raise DataError(f"{path}.players: unsupported ownership value")
                    db.execute(
                        "INSERT INTO recipe_owners VALUES(?,?,?,?)",
                        (*ids, text(owner, path + ".players")),
                    )
        except DataError as exc:
            db.execute("ROLLBACK TO recipe_book")
            db.execute(
                "UPDATE recipe_books SET error=? WHERE import_hash=? AND scope=?",
                (str(exc), digest, scope),
            )
        db.execute("RELEASE recipe_book")


def recipe_book(
    db: sqlite3.Connection, scope: str, crafter: str, source_hash: str | None = None
) -> dict[str, Any]:
    captures = [
        r[0]
        for r in db.execute(
            "SELECT hash FROM imports WHERE source='TradeSkillMaster' AND status='accepted' ORDER BY hash"
        )
    ]
    if source_hash is None:
        if len(captures) != 1:
            raise DataError("select a single untimed TSM export with --recipe-hash")
        source_hash = captures[0]
    if source_hash not in captures:
        raise DataError("unknown TSM recipe export")
    book = db.execute(
        "SELECT field_path,error FROM recipe_books WHERE import_hash=? AND scope=?",
        (source_hash, scope),
    ).fetchone()
    if not book or book["error"]:
        raise DataError(book["error"] if book else "no recipe book for that faction-realm")
    recipes = []
    for row in db.execute(
        """SELECT craft,name,profession,output,midpoint_units,cooldown
           FROM recipes JOIN recipe_owners USING(import_hash,scope,craft)
           WHERE import_hash=? AND scope=? AND crafter=? ORDER BY profession,name,craft""",
        (source_hash, scope, crafter),
    ):
        mats = dict(
            db.execute(
                """SELECT reagent,units FROM recipe_inputs
                     WHERE import_hash=? AND scope=? AND craft=? ORDER BY reagent""",
                (source_hash, scope, row["craft"]),
            )
        )
        recipes.append({**dict(row), "inputs": mats, "cooldown": bool(row["cooldown"])})
    field = f"s@{crafter} - {scope}@internalData@playerProfessions"
    skills = {
        r["profession"]: dict(r)
        for r in db.execute(
            """SELECT profession,level,cap,issue FROM profession_skills
               WHERE import_hash=? AND field_path=? ORDER BY profession""",
            (source_hash, field),
        )
    }
    return {
        "scope": scope,
        "crafter": crafter,
        "import_hash": source_hash,
        "field_path": book["field_path"],
        "recipes": recipes,
        "skills": skills,
        "skills_field": field,
    }
