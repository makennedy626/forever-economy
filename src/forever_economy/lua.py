"""Bounded reader for the SavedVariables literal subset. All strings remain bytes."""

import re
from decimal import Decimal, InvalidOperation
from typing import Any

MAX_BYTES = 32 * 1024 * 1024
MAX_DEPTH = 64
MAX_NODES = 1_500_000
SPACE = re.compile(rb"(?:[ \t\n\r]+|--(?!\[=*\[)[^\r\n]*)*")
NAME = re.compile(rb"[A-Za-z_][A-Za-z_0-9]*")
NUMBER = re.compile(rb"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?")
STRING_RUNS = {q: re.compile(b"[^" + q + rb"\\\r\n]*") for q in (b'"', b"'")}
ESCAPES = dict(zip(b"abfnrtv", b"\a\b\f\n\r\t\v", strict=True))
ESCAPES.update({ord(c): ord(c) for c in ("\\", "'", '"')})


class DataError(ValueError):
    """Invalid export, with a byte offset or a field path."""


class Reader:
    def __init__(self, data: bytes):
        if len(data) > MAX_BYTES:
            raise DataError("input exceeds byte limit")
        self.data = data
        self.pos = 0
        self.nodes = 0

    def fail(self, message: str) -> DataError:
        return DataError(f"byte {self.pos}: {message}")

    def space(self) -> None:
        match = SPACE.match(self.data, self.pos)
        assert match is not None
        self.pos = match.end()

    def take(self, token: bytes) -> bool:
        self.space()
        if self.data.startswith(token, self.pos):
            self.pos += len(token)
            return True
        return False

    def need(self, token: bytes) -> None:
        if not self.take(token):
            raise self.fail(f"expected {token!r}")

    def match(self, pattern: re.Pattern[bytes]) -> bytes:
        self.space()
        match = pattern.match(self.data, self.pos)
        if match is None:
            raise self.fail("unexpected token")
        self.pos = match.end()
        return match[0]

    def string(self) -> bytes:
        self.space()
        q = self.data[self.pos : self.pos + 1]
        if q not in STRING_RUNS:
            raise self.fail("expected quoted string")
        self.pos += 1
        out = bytearray()
        while True:
            run = STRING_RUNS[q].match(self.data, self.pos)
            assert run is not None
            out.extend(run[0])
            self.pos = run.end() + 1
            char = self.data[run.end() : self.pos]
            if char == q:
                return bytes(out)
            if char != b"\\" or self.pos >= len(self.data):
                raise self.fail("unterminated string")
            c = self.data[self.pos]
            self.pos += 1
            if 48 <= c <= 57:
                start = self.pos - 1
                while self.pos < min(start + 3, len(self.data)) and 48 <= self.data[self.pos] <= 57:
                    self.pos += 1
                value = int(self.data[start : self.pos])
                if value > 255:
                    raise self.fail("escape exceeds one byte")
                out.append(value)
            elif c in ESCAPES:
                out.append(ESCAPES[c])
            elif c in (10, 13):
                if c == 13 and self.data[self.pos : self.pos + 1] == b"\n":
                    self.pos += 1
                out.append(10)
            else:
                raise self.fail("unsupported string escape")

    def value(self, depth: int = 0) -> Any:
        self.nodes += 1
        if depth > MAX_DEPTH or self.nodes > MAX_NODES:
            raise self.fail("literal complexity limit")
        self.space()
        c = self.data[self.pos : self.pos + 1]
        if c in STRING_RUNS:
            return self.string()
        if self.take(b"{"):
            return self.table(depth)
        if c == b"-" or c.isdigit():
            token = self.match(NUMBER)
            if len(token) > 64:
                raise self.fail("number too long")
            if b"." in token or b"e" in token.lower():
                try:
                    return Decimal(token.decode("ascii"))
                except InvalidOperation as exc:
                    raise self.fail("decimal outside supported range") from exc
            return int(token)
        word = self.match(NAME)
        if word not in (b"nil", b"true", b"false"):
            raise self.fail("literal expected")
        return {b"nil": None, b"true": True, b"false": False}[word]

    def table(self, depth: int) -> dict[Any, Any]:
        result: dict[Any, Any] = {}
        index = 1
        while not self.take(b"}"):
            if self.take(b"["):
                key = self.value(depth + 1)
                if type(key) not in (int, bytes):
                    raise self.fail("unsupported table key")
                self.need(b"]")
                self.need(b"=")
            else:
                start = self.pos
                ident = NAME.match(self.data, start)
                if ident:
                    self.pos = ident.end()
                if ident and self.take(b"="):
                    key = ident[0]
                else:
                    self.pos = start
                    key = index
                    index += 1
            if key in result:
                raise self.fail("duplicate table key")
            result[key] = self.value(depth + 1)
            if not self.take(b",") and not self.take(b";"):
                self.need(b"}")
                break
        return result

    def end(self) -> None:
        self.space()
        if self.pos != len(self.data):
            raise self.fail("unexpected trailing content")


def assignments(data: bytes) -> dict[bytes, Any]:
    reader = Reader(data)
    result = {}
    reader.space()
    while reader.pos < len(data):
        name = reader.match(NAME)
        reader.need(b"=")
        if name in result:
            raise reader.fail("duplicate assignment")
        result[name] = reader.value()
        reader.take(b";")
        reader.space()
    return result
