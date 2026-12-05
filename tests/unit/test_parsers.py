from decimal import Decimal
from pathlib import Path

import pytest

from forever_economy.appdata import datasets
from forever_economy.diagnostics import Cbor, check_ladder
from forever_economy.lua import DataError, assignments

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def test_binary_decoding_and_unknown_fields():
    data = b"""X={a='\\000\\255\\34\\\\\\n',b=-1.25,unknown={a=true},[9]=false,nil,}"""
    assert assignments(data)[b"X"] == {
        b"a": b'\x00\xff"\\\n',
        b"b": Decimal("-1.25"),
        b"unknown": {b"a": True},
        9: False,
        1: None,
    }
    assert assignments(b'-- header\nX="a\\\r\nb"')[b"X"] == b"a\nb"


@pytest.mark.parametrize(
    "raw",
    [
        b'X=os.execute("date")',
        b'X={} dofile("anything")',
        b"X={function() end}",
        b'X="unfinished',
        b"X={1,2",
        b'X="\\256"',
        b'X="\\x41"',
        b"X=1e",
        b"X=1e99999999999999999999999999999999999999",
        b"--[[ unsupported multi-line comment ]] X=1",
        b"X={a=1,a=2}",
        b"X=1;X=2",
        b"X={1,[1]=2}",
        b"X={x=(1+2)}",
        b"X=" + b"{" * 68 + b"}" * 68,
    ],
)
def test_rejects_nonliteral_truncated_or_ambiguous_data(raw):
    with pytest.raises(DataError):
        assignments(raw)


def test_base32_item_identity_empty_and_sync_time():
    local, region, empty, sync = datasets((FIXTURES / "AppData.lua").read_bytes())
    assert local.rows == {"i:6217": [41], "i:6217::i1": [100]}
    assert region.rows == {"i:6217": [38, 32208, 244]}
    assert not empty.rows
    assert [local.epoch, region.epoch, empty.epoch, sync.epoch] == [20, 12, 10, 99]


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (b"6217,19", b"6217,W"),
        (b"6217,19", b"6217,19,0"),
        (b"6217,19", b"6217,"),
        (b"6217,19", b"6217,19},{6217,0"),
        (b'marketValue"', b'other"'),
        (b'marketValue"', b'marketValue","marketValue"'),
        (b"6217,19", b"6217,system()"),
        (b"SCAN_STAT", b"NEW_TYPE"),
        (b"]])", b"]]) print(1)"),
    ],
)
def test_appdata_rejects_invalid_rows_headers_and_envelopes(old, new):
    line = (FIXTURES / "AppData.lua").read_bytes().splitlines()[0]
    with pytest.raises(DataError):
        list(datasets(line.replace(old, new)))


def test_unknown_metric_preserved_in_original_order():
    line = (FIXTURES / "AppData.lua").read_bytes().splitlines()[0]
    (ds,) = datasets(
        line.replace(b'"marketValue"', b'"newMetric","marketValue"')
        .replace(b",19}", b",A,19}")
        .replace(b",34}", b",B,34}")
    )
    assert ds.fields == ["newMetric", "marketValue"]
    assert ds.rows["i:6217"] == [10, 41]


@pytest.mark.parametrize(
    "data", [b"\xbf", b"\xa1\x43ab", b"\xa2Ax\x01Ax\x01", b"\xf9\x00\x15", b"\x9f"]
)
def test_unsupported_or_corrupt_cbor(data):
    with pytest.raises(DataError):
        Cbor(data).value()


@pytest.mark.parametrize(
    ("values", "quantity", "issue"),
    [
        ([2200, 14, 2250, 1, 6500, 1, 7500, 1], 17, None),
        ([17, 1], 2, "quantity mismatch"),
        ([17, 1, 20], 2, "unpaired ladder entry"),
        ([20, 1, 17, 1], 2, "unordered ladder"),
    ],
)
def test_ladder_invariants(values, quantity, issue):
    assert check_ladder(values, quantity)[1] == issue


def test_appdata_long_string_delimiter_inside_quoted_payload_is_terminal():
    raw = b'select(2, ...).LoadData("APP_INFO","Global",[[return {lastSync=50,msg="]]extra"}]])'
    with pytest.raises(DataError):
        list(datasets(raw))
