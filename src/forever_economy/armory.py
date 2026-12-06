"""Read a single bounded Armory initial-state assignment as data."""

import json
import math
import re
from typing import Any

from .fields import integer
from .lua import DataError

PROFILE_VERSION = 2


def armory_character(data: bytes) -> dict[str, Any]:
    mount = re.compile(
        rb'<script\b[^<>]* id="character-profile-mount-initial-state"[^<>]*>'
        rb"\s*var characterProfileInitialState\s*=\s*"
    )
    match = mount.search(data)
    if not match:
        raise DataError("missing Armory profile JSON")
    if mount.search(data, match.end()):
        raise DataError("multiple Armory profile assignments")
    end = data.find(b"</script>", match.end(), match.end() + 1024 * 1024 + 9)
    if end < 0:
        raise DataError("Armory profile exceeds 1 MiB or lacks closing script tag")
    payload = data[match.end() : end].rstrip().removesuffix(b";").rstrip()

    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = dict(pairs)
        if len(result) != len(pairs):
            raise DataError("duplicate Armory JSON field")
        return result

    def constant(value: str) -> None:
        raise DataError(f"invalid Armory JSON constant {value}")

    try:
        root = json.loads(
            payload.decode("utf-8"),
            object_pairs_hook=unique,
            parse_constant=constant,
        )
    except RecursionError as exc:
        raise DataError("Armory JSON nesting limit") from exc
    pending = [(root, 1)]
    count = 1
    while pending:
        node, depth = pending.pop()
        if isinstance(node, float) and not math.isfinite(node):
            raise DataError("Armory JSON number exceeds supported range")
        if depth > 64:
            raise DataError("Armory JSON nesting limit")
        if isinstance(node, (dict, list)):
            count += len(node)
            if count > 50000:
                raise DataError("Armory JSON value count exceeds limit")
            pending.extend(
                (v, depth + 1) for v in (node.values() if isinstance(node, dict) else node)
            )
    char = root.get("character") if isinstance(root, dict) else None
    if not isinstance(char, dict):
        raise DataError("Armory character must be an object")
    return char


def profile(data: bytes) -> tuple[str, int, dict[str, Any]]:
    char = armory_character(data)
    name = char["name"] + " " + char["surname"]
    labels = [char["region"], char["ruleset"]["name"], char["faction"]["name"], name]
    if any(not isinstance(v, str) or not v.strip() or "/" in v for v in labels):
        raise DataError("invalid Armory character scope")
    scope = "/".join(labels)
    professions = {}
    for profession in char["professions"]["primaries"]:
        for tier in profession["tiers"]:
            title = tier["name"]
            if not isinstance(title, str) or not title or title in professions:
                raise DataError("missing or ambiguous Armory profession tier")
            skill = integer(tier["skillPoints"], "skill")
            cap = integer(tier["maxSkillPoints"], "maximum")
            if skill > cap:
                raise DataError("Armory profession skill exceeds cap")
            professions[title] = [skill, cap]
    epoch = integer(char["lastUpdatedTimestamp"]["epoch"], "epoch ms") // 1000
    return (
        scope,
        epoch,
        {
            "character": name,
            "level": integer(char["level"], "level", 1),
            "primary_professions": professions,
        },
    )
