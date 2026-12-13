"""Deterministic binary encoding.

Everything that is hashed or signed goes through this module, so there is exactly
one byte representation of every object (no JSON key-order or whitespace ambiguity).
"""
from __future__ import annotations


class CodecError(ValueError):
    pass


class Writer:
    __slots__ = ("_parts",)

    def __init__(self) -> None:
        self._parts: list[bytes] = []

    def _int(self, v: int, size: int) -> "Writer":
        self._parts.append(v.to_bytes(size, "big"))  # raises on negative / overflow
        return self

    def u8(self, v: int) -> "Writer":
        return self._int(v, 1)

    def u32(self, v: int) -> "Writer":
        return self._int(v, 4)

    def u64(self, v: int) -> "Writer":
        return self._int(v, 8)

    def u128(self, v: int) -> "Writer":
        return self._int(v, 16)

    def raw(self, b: bytes) -> "Writer":
        self._parts.append(b)
        return self

    def var(self, b: bytes) -> "Writer":
        self._parts.append(len(b).to_bytes(4, "big"))
        self._parts.append(b)
        return self

    def done(self) -> bytes:
        return b"".join(self._parts)


class Reader:
    __slots__ = ("_d", "_i")

    def __init__(self, data: bytes) -> None:
        self._d = data
        self._i = 0

    def raw(self, n: int) -> bytes:
        j = self._i + n
        if n < 0 or j > len(self._d):
            raise CodecError("truncated input")
        out = self._d[self._i:j]
        self._i = j
        return out

    def u8(self) -> int:
        return int.from_bytes(self.raw(1), "big")

    def u32(self) -> int:
        return int.from_bytes(self.raw(4), "big")

    def u64(self) -> int:
        return int.from_bytes(self.raw(8), "big")

    def u128(self) -> int:
        return int.from_bytes(self.raw(16), "big")

    def var(self, max_len: int = 1 << 26) -> bytes:
        n = self.u32()
        if n > max_len:
            raise CodecError("field too long")
        return self.raw(n)

    def left(self) -> int:
        """Bytes not read yet."""
        return len(self._d) - self._i

    def end(self) -> None:
        if self._i != len(self._d):
            raise CodecError("trailing bytes")
