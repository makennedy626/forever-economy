import re
import sqlite3
from collections.abc import Iterator
from typing import Any

from .fields import integer, table, text
from .lua import DataError
from .storage import snapshot


def slots(value: Any, path: tuple[int, ...] = ()) -> Iterator[tuple[str, dict[Any, Any]]]:
    """Walk only explicitly selected slot trees. Metadata siblings are never iterated."""
    node = table(value, "slots")
    if b"itemID" in node:
        yield "/".join(map(str, path)), node
    elif b"slots" in node:
        yield from slots(node[b"slots"], path)
    else:
        for index, child in node.items():
            integer(index, "slot index")
            yield from slots(child, (*path, index))


def record_slots(db: sqlite3.Connection, sid: int, owner: str, location: str, value: Any) -> None:
    for address, slot in slots(value):
        item_id = integer(slot[b"itemID"], "itemID", 1)
        units = integer(slot.get(b"itemCount"), "itemCount", 1)
        bound = slot.get(b"isBound")
        if bound is not None and type(bound) is not bool:
            raise DataError("invalid isBound")
        link = text(slot[b"itemLink"], "itemLink") if b"itemLink" in slot else None
        match = re.search(r"\|H(item:(\d+)[^|]*)\|h", link) if link else None
        if match and int(match[2]) != item_id:
            raise DataError("itemLink and itemID disagree")
        db.execute(
            "INSERT INTO inventory VALUES(?,?,?,?,?,?,?,?,?)",
            (
                sid,
                owner,
                location,
                address,
                item_id,
                match[1] if match else None,
                link,
                units,
                bound,
            ),
        )


def ingest(db: sqlite3.Connection, digest: str, root: dict[Any, Any]) -> None:
    if root.get(b"Version") != 2:
        raise DataError("unsupported Syndicator data version")
    characters = table(root.get(b"Characters"), "Characters")
    sid = snapshot(db, digest, "Syndicator", "account", None, len(characters))
    for raw_owner, char in characters.items():
        owner = text(raw_owner, "character key")
        details = table(char[b"details"], "details")
        name, realm, faction = [
            text(details[k], k.decode()) for k in (b"character", b"realm", b"faction")
        ]
        cash = integer(char[b"money"], "money") if b"money" in char else None
        db.execute(
            "INSERT INTO balances VALUES(?,?,?,?,?,?)", (sid, owner, name, realm, faction, cash)
        )
        for location in ("bags", "equipped", "mail", "auctions", "void"):
            record_slots(db, sid, owner, location, char.get(location.encode(), {}))
        if char.get(b"bankTabs"):
            record_slots(db, sid, owner, "bankTabs", char[b"bankTabs"])
        else:
            record_slots(db, sid, owner, "bank", char.get(b"bank", {}))
    for index, warband in table(root.get(b"Warband", {}), "Warband").items():
        record_slots(db, sid, f"Warband/{index}", "sharedBank", warband.get(b"bank", {}))
