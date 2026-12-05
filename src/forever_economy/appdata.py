"""TSM's market row language is positional and is distinct from Lua literals."""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from .fields import array, integer, text
from .lua import NAME, DataError, Reader

BASE32 = re.compile(rb"[0-9A-V]{1,13}")
ITEM = re.compile(r"i:[1-9][0-9]*(?::[A-Za-z0-9_-]*)*")
DIGITS = re.compile(rb"[1-9][0-9]{0,17}")
ENVELOPE = re.compile(
    rb'\s*select\(2,\s*\.\.\.\)\.LoadData\("([A-Z_]+)",\s*"([^"\r\n]+)",\s*'
    rb"\[\["
)
FIELDS = {
    "AUCTIONDB_REGION_SALE": {"regionSale", "regionSoldPerDay", "regionSalePercent"},
    "AUCTIONDB_REGION_HISTORICAL": {"regionHistorical"},
    "AUCTIONDB_COMMODITY_HISTORICAL": {"historical"},
    "AUCTIONDB_NON_COMMODITY_DATA": {"minBuyout", "numAuctions", "marketValueRecent"},
    "AUCTIONDB_NON_COMMODITY_SCAN_STAT": {"marketValue"},
    "AUCTIONDB_NON_COMMODITY_HISTORICAL": {"historical"},
    "AUCTIONDB_REGION_STAT": {"regionMarketValue"},
}


@dataclass
class Dataset:
    kind: str
    scope: str
    epoch: int
    fields: list[str]
    rows: dict[str, list[int]]


def market_rows(reader: Reader) -> dict[str, list[int]]:
    rows = {}
    reader.need(b"{")
    while not reader.take(b"}"):
        reader.need(b"{")
        reader.space()
        if reader.data[reader.pos : reader.pos + 1] == b'"':
            item = text(reader.string(), "itemString")
            if not ITEM.fullmatch(item):
                raise reader.fail("invalid itemString")
        else:
            item = "i:" + reader.match(DIGITS).decode()
        if item in rows:
            raise reader.fail(f"duplicate item {item}")
        values = []
        while reader.take(b","):
            token = reader.match(BASE32)
            values.append(integer(int(token, 32), "base32"))
            if len(values) > 128:
                raise reader.fail("excessive row width")
        reader.need(b"}")
        rows[item] = values
        if len(rows) > 250000:
            raise reader.fail("too many rows")
        if not reader.take(b","):
            reader.need(b"}")
            break
    return rows


def datasets(data: bytes) -> Iterator[Dataset]:
    seen = set()
    for line_no, line in enumerate(data.split(b"\n"), 1):
        if not line.strip():
            continue
        envelope = ENVELOPE.match(line)
        if not envelope:
            raise DataError(f"AppData line {line_no}: invalid envelope")
        kind, scope = text(envelope[1], "type"), text(envelope[2], "scope")
        if (kind, scope) in seen:
            raise DataError(f"duplicate envelope {kind}/{scope}")
        seen.add((kind, scope))
        payload_bytes, terminator, tail = line[envelope.end() :].partition(b"]]")
        if not terminator or not re.fullmatch(rb"\s*\)\s*(?:--[^\r\n]*)?\s*", tail):
            raise DataError(f"AppData line {line_no}: invalid long-string terminator or trailer")
        reader = Reader(payload_bytes)
        reader.need(b"return")
        reader.need(b"{")
        payload: dict[bytes, Any] = {}
        while not reader.take(b"}"):
            key = reader.match(NAME)
            reader.need(b"=")
            if key in payload:
                raise reader.fail("duplicate payload field")
            payload[key] = market_rows(reader) if key == b"data" else reader.value()
            if not reader.take(b","):
                reader.need(b"}")
                break
        reader.end()
        if kind == "APP_INFO":
            yield Dataset(kind, scope, integer(payload.get(b"lastSync"), "lastSync"), [], {})
            continue
        if kind not in FIELDS:
            raise DataError(f"unsupported dataset {kind}")
        fields = [text(k, "field") for k in array(payload.get(b"fields"), "fields")]
        if fields[:1] != ["itemString"] or len(fields) != len(set(fields)):
            raise DataError(f"{kind}: invalid or duplicate fields")
        if not FIELDS[kind].issubset(fields):
            raise DataError(f"{kind}: missing required metric")
        rows = payload.get(b"data")
        if not isinstance(rows, dict) or any(len(v) != len(fields) - 1 for v in rows.values()):
            raise DataError(f"{kind}: invalid data or row width")
        yield Dataset(
            kind, scope, integer(payload.get(b"downloadTime"), "downloadTime"), fields[1:], rows
        )
    if not seen:
        raise DataError("empty AppData")
