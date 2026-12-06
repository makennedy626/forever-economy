"""Bounded data-only reader for the two verified Forever US public TSM item feeds."""

import csv
import io
import re
from collections.abc import Iterator
from datetime import datetime
from decimal import Decimal

from .appdata import Dataset
from .fields import epoch_seconds, integer
from .lua import DataError

REALM = "TSM public US Normal-Horde"
REGION = "TSM public Forever-US"
FEEDS = {
    REALM: "https://public-data.tradeskillmaster.com/forever/us/realm/normal-horde/items.csv",
    REGION: "https://public-data.tradeskillmaster.com/forever/us/region/items.csv",
}
CREDIT = "[Pricing data from TradeSkillMaster](https://tradeskillmaster.com)"
MAX_CSV = 16 * 1024 * 1024


def scaled(raw: str, field: str) -> int:
    if field in ("saleRate", "soldPerDay"):
        if not re.fullmatch(r"[0-9]{1,16}(?:\.[0-9]{1,3})?", raw):
            raise DataError(f"invalid {field}")
        value = int(Decimal(raw) * 1000)
        if field == "saleRate" and value > 1000:
            raise DataError("saleRate exceeds one")
    else:
        if not re.fullmatch(r"[0-9]{1,19}", raw):
            raise DataError(f"invalid {field}")
        value = int(raw)
    return integer(value, field)


def public_datasets(source: str, data: bytes) -> Iterator[Dataset]:
    if len(data) > MAX_CSV or source not in FEEDS:
        raise DataError("unsupported public price file or size")
    if source == REALM:
        scope = "Normal-Horde"
        metrics = ["marketValue", "minBuyout", "recent", "historical"]
        groups = [
            ("NON_COMMODITY_SCAN_STAT", ["marketValue"]),
            ("NON_COMMODITY_DATA", ["minBuyout", "marketValueRecent"]),
            ("NON_COMMODITY_HISTORICAL", ["historical"]),
        ]
    else:
        scope = "Forever-US"
        metrics = ["marketValue", "historical", "avgSalePrice", "saleRate", "soldPerDay"]
        groups = [
            ("REGION_STAT", ["regionMarketValue"]),
            ("REGION_HISTORICAL", ["regionHistorical"]),
            ("REGION_SALE", ["regionSale", "regionSalePercent", "regionSoldPerDay"]),
        ]
    reader = csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
    header = ["itemId", "name", *metrics, "updatedAt"]
    if next(reader, None) != header:
        raise DataError("unexpected public price header")
    stamp = None
    datasets = [Dataset("Public AUCTIONDB_" + k, scope, 0, fields, {}) for k, fields in groups]
    for row in reader:
        try:
            if len(row) != len(header) or reader.line_num > 250001:
                raise DataError("invalid width or too many lines")
            if not re.fullmatch("[1-9][0-9]{0,17}", row[0]):
                raise DataError("invalid itemId")
            item = "i:" + row[0]
            if item in datasets[0].rows:
                raise DataError("duplicate base item")
            if stamp is None:
                stamp = row[-1]
                if not re.fullmatch(
                    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", stamp
                ):
                    raise DataError("expected UTC updatedAt")
                epoch = epoch_seconds(int(datetime.fromisoformat(stamp).timestamp()), "updatedAt")
                for ds in datasets:
                    ds.epoch = epoch
            if stamp != row[-1]:
                raise DataError("mixed updatedAt values")
            values = [scaled(v, k) for k, v in zip(metrics, row[2:-1], strict=True)]
            offset = 0
            for ds in datasets:
                ds.rows[item] = values[offset : offset + len(ds.fields)]
                offset += len(ds.fields)
        except ValueError as exc:
            raise DataError(f"CSV line {reader.line_num}: {exc}") from exc
    if stamp is None:
        raise DataError("empty public price file")
    yield from datasets
