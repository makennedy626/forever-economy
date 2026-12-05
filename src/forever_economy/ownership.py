"""Compare positive spell observations while keeping private identity keys out of reports."""

import re
import sqlite3
from collections import defaultdict
from typing import Any

from .fields import array, integer, table, text
from .ingest import armory_character
from .lua import DataError, assignments
from .recipes import recipe_book

GUID = rb"Player-([1-9][0-9]{0,9})-([a-fA-F0-9]{8})"
TRADE_LINK = re.compile(rb"\|Htrade:" + GUID + rb":")
KNOWN_KEY = re.compile(rb"(?:^|-)" + GUID + rb"$")
AVATAR = re.compile(
    r"https://render\.worldofwarcraft\.com/forever-[a-z]+/character/([1-9][0-9]{0,9})/[0-9]{1,3}/([0-9]{1,10})-avatar\.jpg"
)


def recipe_evidence(
    db: sqlite3.Connection,
    scope: str,
    crafter: str,
    spells: list[int],
    tsm_hash: str | None,
    journal_hash: str | None,
) -> dict[str, Any]:
    book = recipe_book(db, scope, crafter, tsm_hash)
    faction, sep, realm = scope.partition(" - ")
    if not sep:
        raise DataError("expected a native TSM faction - realm scope")
    sources: dict[str, Any] = {
        "tsm": {"hash": book["import_hash"], "field": book["field_path"]},
        "identity_field": "character-scoped internalData.playerProfessions[*].link",
    }
    original = db.execute(
        "SELECT original FROM imports WHERE hash=?", (book["import_hash"],)
    ).fetchone()[0]
    root = assignments(original)[b"TradeSkillMasterDB"]
    owners: dict[tuple[int, int], set[str]] = defaultdict(set)
    suffix = f" - {scope}@internalData@playerProfessions".encode()
    for key, profs in root.items():
        if not isinstance(key, bytes) or not key.startswith(b"s@") or not key.endswith(suffix):
            continue
        name = text(key[2 : -len(suffix)], "TSM profession owner")
        for info in table(profs, "playerProfessions").values():
            link = table(info, "playerProfessions entry").get(b"link")
            if isinstance(link, bytes) and (match := TRADE_LINK.search(link)):
                owners[int(match[1]), int(match[2], 16)].add(name)
    identities = {guid for guid, names in owners.items() if crafter in names}
    identity = next(iter(identities)) if len(identities) == 1 else None
    if identity is not None and len(owners[identity]) != 1:
        identity = None
    state = (
        "unique named TSM trade link" if identity else "missing or conflicting named trade links"
    )
    avatars = set()
    for region_profile in db.execute("""SELECT l.scope,l.import_hash,l.tied,i.original FROM latest l
           JOIN imports i ON i.hash=l.import_hash WHERE dataset='Armory' ORDER BY l.scope"""):
        if region_profile["scope"].split("/")[1:] != [realm, faction, crafter]:
            continue
        char = armory_character(region_profile["original"])
        avatar = char.get("avatar")
        url = avatar.get("url") if isinstance(avatar, dict) else None
        sources.setdefault("armory", []).append(
            {"hash": region_profile["import_hash"], "field": "character.avatar.url"}
        )
        if region_profile["tied"] != 1:
            identity = None
            state = "ambiguous Armory capture"
        if isinstance(url, str) and (m := AVATAR.fullmatch(url)):
            avatars.add((int(m[1]), int(m[2])))
    if identity and avatars:
        if avatars == {identity}:
            state = "TSM trade link corroborated by Armory avatar"
        else:
            identity = None
            state = "Armory and trade link identity disagree"
    captures = db.execute(
        """SELECT hash FROM imports WHERE source='CraftersJournal' AND status='accepted'
            AND (? IS NULL OR hash=?) ORDER BY hash""",
        (journal_hash, journal_hash),
    ).fetchall()
    if len(captures) != 1:
        raise DataError("select one Journal export with --journal-hash")
    digest = captures[0][0]
    raw = db.execute("SELECT original FROM imports WHERE hash=?", (digest,)).fetchone()[0]
    known = table(
        assignments(raw)[b"CraftersJournalDB"].get(b"known", {}), "CraftersJournalDB.known"
    )
    matches = []
    for raw_key, profs in known.items():
        guid = KNOWN_KEY.search(raw_key) if isinstance(raw_key, bytes) else None
        if guid and (int(guid[1]), int(guid[2], 16)) == identity:
            matches.append(profs)
    learned: dict[int, set[str]] = defaultdict(set)
    if len(matches) == 1:
        for profession, ids in table(matches[0], "known[matched owner]").items():
            prof = text(profession, "known profession")
            for value in array(ids, "known[matched owner]." + prof):
                learned[integer(value, "known spell", 1)].add(prof)
    elif len(matches) > 1:
        state = "multiple Journal keys match identity"
    sources["journal"] = {
        "hash": digest,
        "field": "CraftersJournalDB.known[matched owner][profession]",
    }
    tsm: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for recipe in book["recipes"]:
        spell_match = re.fullmatch(r"c:([1-9][0-9]*)", recipe["craft"])
        if spell_match:
            tsm[int(spell_match[1])].append(recipe)
    observed = sorted(
        {integer(i, "spell", 1) for i in spells} if spells else set(tsm) | set(learned)
    )
    return {
        "scope": scope,
        "crafter": crafter,
        "identity_evidence": state,
        "sources": sources,
        "journal_owner_keys": len(known),
        "matched_journal_keys": len(matches),
        "spells": [
            {
                "spell": i,
                "tsm_records": tsm.get(i, []),
                "journal_professions": sorted(learned.get(i, ())),
                "ownership": "observed" if i in tsm or i in learned else "unknown",
            }
            for i in observed
        ],
    }
