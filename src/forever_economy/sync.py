"""Optional online companion. The offline CLI never imports this module."""

import argparse
import hashlib
import http.client
import re
import sqlite3
import sys
import time
import tomllib
from collections.abc import Sequence
from contextlib import closing, redirect_stdout
from pathlib import Path
from urllib.parse import urlsplit

from . import cli
from .armory import armory_character, profile
from .ingest import source_for, store_capture
from .lua import DataError
from .public_prices import FEEDS, MAX_CSV
from .storage import connect

ARMORY = "https://worldofwarcraft.blizzard.com/en-us/forever/us/armory/character/"


class RateLimited(DataError):
    """Stop further requests to a provider that asked us to wait."""


def download(url: str, cached: sqlite3.Row | None) -> tuple[bytes, str | None, str | None] | None:
    if url not in FEEDS.values() and not (
        url.startswith(ARMORY) and re.fullmatch(r"[a-z]+-[a-z]+/", url[len(ARMORY) :])
    ):
        raise DataError("unsupported public URL")
    endpoint = urlsplit(url)
    headers = {"User-Agent": "Forever-Economy/0.1", "Accept-Encoding": "identity"}
    if cached:
        if cached["etag"]:
            headers["If-None-Match"] = cached["etag"]
        if cached["modified"]:
            headers["If-Modified-Since"] = cached["modified"]
    armory = url.startswith(ARMORY)
    limit = 4 * 1024 * 1024 if armory else MAX_CSV
    mime = "text/html" if armory else "text/csv"
    with closing(http.client.HTTPSConnection(endpoint.netloc, timeout=12)) as connection:
        connection.request("GET", endpoint.path, headers=headers)
        with connection.getresponse() as response:
            if response.status == 304 and cached:
                return None
            if response.status == 429:
                raise RateLimited("HTTP 429, try again later")
            if response.status != 200 or response.headers.get_content_type() != mime:
                raise DataError(f"expected {mime}, received HTTP {response.status}")
            length = response.getheader("Content-Length")
            if length is not None and not 0 < int(length) <= limit:
                raise DataError("invalid download length")
            body = response.read(limit + 1)
            if len(body) > limit or (length is not None and len(body) != int(length)):
                raise DataError("oversized or truncated download")
            return body, response.getheader("ETag"), response.getheader("Last-Modified")


def refresh(db: sqlite3.Connection, source: str, character: str | None = None) -> str:
    if character is not None:
        if not re.fullmatch(r"[A-Za-z]+ [A-Za-z]+", character):
            raise DataError("unsupported Forever character name")
        slug = character.lower().replace(" ", "-")
        url = ARMORY + slug + "/"
    else:
        url = FEEDS[source]
    # Serialize each URL check with the cache update, including concurrent invocations.
    with db:
        db.execute("BEGIN IMMEDIATE")
        cached = db.execute("SELECT * FROM public_sources WHERE url=?", (url,)).fetchone()
        now = int(time.time())
        if cached and 0 <= now - cached["checked_at"] < (3600 if character else 14400):
            return "cached"
        try:
            result = download(url, cached)
        finally:
            if character:
                time.sleep(1)
        if result is None:
            db.execute("UPDATE public_sources SET checked_at=? WHERE url=?", (now, url))
            return "unchanged"
        body, etag, modified = result
        if character:
            scope, epoch, _ = profile(body)
            char = armory_character(body)
            if scope != f"us/Normal/Horde/{character}" or char.get("slug") != slug:
                raise DataError("Armory returned a different character, faction or ruleset")
            if char.get("isOutdated") is True:
                raise DataError("Armory marks this profile outdated")
            # Site templates can change without a new character observation.
            for old in db.execute(
                """SELECT i.original FROM snapshots s JOIN imports i ON i.hash=s.import_hash
                   WHERE s.dataset='Armory' AND s.scope=? AND s.epoch=? ORDER BY i.hash""",
                (scope, epoch),
            ):
                if armory_character(old["original"]) == char:
                    body = old["original"]
                    break
        status, error = store_capture(db, source, url, body)
        if error:
            raise DataError(error)
        db.execute(
            """INSERT INTO public_sources VALUES(?,?,?,?,?) ON CONFLICT(url) DO UPDATE SET
               import_hash=excluded.import_hash,checked_at=excluded.checked_at,
               etag=excluded.etag,modified=excluded.modified""",
            (url, hashlib.sha256(body).hexdigest(), now, etag, modified),
        )
    return status


def roster(db: sqlite3.Connection, realm: str, inventory_hash: str | None) -> list[str]:
    rows = db.execute(
        """SELECT id FROM snapshots WHERE dataset='Syndicator' AND (? IS NULL OR import_hash=?)""",
        (inventory_hash, inventory_hash),
    ).fetchall()
    if len(rows) != 1:
        raise DataError("select one Syndicator capture with --inventory-hash for Armory refresh")
    names = [
        r[0]
        for r in db.execute(
            """SELECT DISTINCT character FROM balances WHERE snapshot=? AND realm=? AND faction='Horde'
               ORDER BY character LIMIT 51""",
            (rows[0][0], realm),
        )
    ]
    if not 1 <= len(names) <= 50:
        raise DataError("expected 1 to 50 characters in the configured Horde realm")
    return names


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Refresh local exports and public Forever US Normal-Horde evidence."
    )
    parser.add_argument("--config", type=Path, default=Path("config.toml"))
    parser.add_argument("--inventory-hash")
    parser.add_argument("--cache-hash", help="select an untimed TSM export for a daily queue")
    parser.add_argument(
        "--minutes", type=int, help="show a daily queue instead of the account report"
    )
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    args = parser.parse_args(argv)
    try:
        config = tomllib.loads(args.config.read_text(encoding="utf-8"))
        base = args.config.resolve().parent
        options = config.get("sync", {})
        if not isinstance(options, dict) or not any(
            options.get(k) is True for k in ("prices", "armory")
        ):
            raise DataError("enable [sync].prices or [sync].armory in your private config")
        common = ["--config", str(args.config)]
        inbox = base / config.get("inbox", "data/inbox")
        locations = []
        if inbox.is_dir() and any(source_for(p) for p in inbox.iterdir()):
            locations.append(inbox)
        for key in ("saved_variables", "app_data"):
            if key in options:
                locations.append(base / options[key])
        failed = False
        with redirect_stdout(sys.stderr):
            if locations:
                failed = bool(cli.main([*common, "ingest", *map(str, locations)]))
        with closing(connect(base / config.get("database", "data/economy.sqlite"))) as db:
            jobs: list[tuple[str, str | None]] = []
            if options.get("prices") is True:
                jobs.extend((k, None) for k in FEEDS)
            if failed and options.get("armory") is True:
                print("Armory skipped because a local import failed.", file=sys.stderr)
            elif options.get("armory") is True:
                try:
                    names = roster(db, options.get("realm", "PvE"), args.inventory_hash)
                    jobs.extend(("Armory", name) for name in names)
                except DataError as exc:
                    failed = True
                    print(f"Armory: {exc}", file=sys.stderr)
            paused = set()
            for source, name in jobs:
                provider = "Blizzard" if name else "TSM"
                if provider in paused:
                    continue
                try:
                    status = refresh(db, source, name)
                    print(f"{name or source}: {status}", file=sys.stderr)
                except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError) as exc:
                    if isinstance(exc, RateLimited):
                        paused.add(provider)
                    print(
                        f"{name or source}: refresh failed ({exc}). Prior data retained.",
                        file=sys.stderr,
                    )
                    failed = True
        command = (
            ["daily", "--minutes", str(args.minutes)] if args.minutes is not None else ["report"]
        )
        if args.minutes is not None and args.cache_hash:
            command.extend(["--cache-hash", args.cache_hash])
        if args.inventory_hash:
            command.extend(["--inventory-hash", args.inventory_hash])
        result = cli.main([*common, *command, "--format", args.format])
        return result or int(failed)
    except (OSError, sqlite3.Error, ValueError, TypeError) as exc:
        print(f"forever-sync: {exc}", file=sys.stderr)
        return 1
