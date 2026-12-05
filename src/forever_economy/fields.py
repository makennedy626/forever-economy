"""Validation at the boundary between untrusted export values and storage."""

from typing import Any

from .lua import DataError


def integer(value: Any, field: str, minimum: int = 0) -> int:
    if type(value) is not int or not minimum <= value <= 2**63 - 1:
        raise DataError(f"{field}: expected integer in range")
    return value


def table(value: Any, field: str) -> dict[Any, Any]:
    if not isinstance(value, dict):
        raise DataError(f"{field}: expected table")
    return value


def array(value: Any, field: str) -> list[Any]:
    entries = table(value, field)
    if any(type(i) is not int or not 1 <= i <= len(entries) for i in entries):
        raise DataError(f"{field}: expected dense one-based array")
    return [entries[i] for i in range(1, len(entries) + 1)]


def text(value: Any, field: str) -> str:
    if not isinstance(value, bytes):
        raise DataError(f"{field}: expected text")
    try:
        return value.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise DataError(f"{field}: invalid UTF-8") from exc


def epoch_seconds(value: Any, field: str) -> int:
    # Reports render UTC epochs in America/Chicago using Python datetime.
    epoch = integer(value, field)
    if epoch > 253402300799:
        raise DataError(f"{field}: epoch exceeds the supported calendar range")
    return epoch
