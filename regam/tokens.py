"""Native tokens: assets created and moved by transactions of the chain itself.

No contract code runs. A token is a record of the state, its balances are records
of the state, and the rules below are the same for every token, checked by every
node. They apply from the block where the rule TOKENS starts (upgrades.py).

Records live in the same Merkle tree as the accounts, under keys derived by hash:
  token    h("regam/token", id)                 -> creator, supply, decimals, open, symbol, name
  balance  h("regam/token-bal", id | holder)      -> amount

The id of a token is the hash of its creator and of the nonce of the transaction
that created it: it is unique, and nobody can choose it or take one already used.
Two tokens may carry the same symbol; only the id tells them apart.

Creating a token costs a creation fee on top of the fee of the block, burned in
full: the state is paid for, and the network is not flooded with empty tokens.
The fee is small, 0.1 REGAM, and may be changed from a given height (upgrades.py;
decided 10 December 2026, in place of the 100 REGAM of the day before): the state
gives the fee of a block with State.create_fee(height). Anyone may create a token.

Supply. A token is created either closed or open, and says so in its record:
  closed  the quantity given at creation is all there will ever be;
  open    its creator, and nobody else, may issue more (TOKEN_MINT), until the
          creator closes the issue (TOKEN_CLOSE). Closing cannot be undone.
Any holder may destroy units it holds (TOKEN_BURN): the supply falls by as much.
The supply of a token never exceeds MAX_SUPPLY, so a balance always fits its record.

Author: Aziz Mernissi
"""
from __future__ import annotations

from .codec import CodecError, Reader, Writer
from .upgrades import CREATE_FEE
from .crypto import ADDR_LEN, HASH_LEN, h

TOKEN_CREATE_FEE = CREATE_FEE          # where no change is scheduled (upgrades.py)
MAX_DECIMALS = 18
MAX_SYMBOL = 12
MAX_NAME = 48
MAX_SUPPLY = (1 << 128) - 1
U64 = 1 << 64
_SYMBOL = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")


class TokenError(ValueError):
    pass


def token_id(creator: bytes, nonce: int) -> bytes:
    return h(b"regam/token-id", creator + nonce.to_bytes(8, "big"))


def token_key(tid: bytes) -> bytes:
    return h(b"regam/token", tid)


def balance_key(tid: bytes, holder: bytes) -> bytes:
    return h(b"regam/token-bal", tid + holder)


def parse_create(payload: bytes) -> tuple[int, bool, str, str]:
    """Payload of a creation: decimals (1 byte) | open (1 byte, 0 or 1) | symbol |
    name, each of the two with its length on one byte. Returns (decimals, open,
    symbol, name). Raises TokenError."""
    if len(payload) < 5:
        raise TokenError("malformed token description")
    decimals, is_open, n = payload[0], payload[1], payload[2]
    symbol = payload[3:3 + n]
    rest = payload[3 + n:]
    if decimals > MAX_DECIMALS:
        raise TokenError("too many decimals")
    if is_open > 1:
        raise TokenError("a token is created closed (0) or open (1)")
    if not 1 <= n <= MAX_SYMBOL or len(symbol) != n or not set(symbol) <= _SYMBOL:
        raise TokenError("a symbol is 1 to 12 capital letters or digits")
    if not rest or len(rest) != 1 + rest[0] or not 1 <= rest[0] <= MAX_NAME:
        raise TokenError("a name is 1 to 48 bytes")
    try:
        name = rest[1:].decode("utf-8")
    except UnicodeDecodeError as e:
        raise TokenError("the name is not valid text") from e
    if name != name.strip() or any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise TokenError("the name has control characters or outer spaces")
    return decimals, bool(is_open), symbol.decode("ascii"), name


def create_payload(decimals: int, symbol: str, name: str, is_open: bool = False) -> bytes:
    s, n = symbol.encode("ascii"), name.encode("utf-8")
    payload = bytes([decimals, 1 if is_open else 0, len(s)]) + s + bytes([len(n)]) + n
    parse_create(payload)
    return payload


class Token:
    __slots__ = ("creator", "supply", "decimals", "open", "symbol", "name", "created")

    def __init__(self, creator: bytes, supply: int, decimals: int, symbol: str, name: str,
                 created: int, is_open: bool = False) -> None:
        self.creator = creator
        self.supply = supply
        self.decimals = decimals
        self.open = is_open               # the creator may still issue more
        self.symbol = symbol
        self.name = name
        self.created = created            # height of the block that created it

    def encode(self) -> bytes:
        w = Writer()
        w.u8(1).raw(self.creator).u128(self.supply).u8(self.decimals).u8(1 if self.open else 0)
        w.var(self.symbol.encode("ascii")).var(self.name.encode("utf-8")).u64(self.created)
        return w.done()

    @classmethod
    def decode(cls, data: bytes) -> "Token":
        r = Reader(data)
        try:
            if r.u8() != 1:
                raise TokenError("unknown token record")
            creator, supply, decimals, is_open = r.raw(ADDR_LEN), r.u128(), r.u8(), r.u8()
            if is_open > 1:
                raise TokenError("malformed token record")
            t = cls(creator, supply, decimals, r.var(MAX_SYMBOL).decode("ascii"),
                    r.var(MAX_NAME).decode("utf-8"), r.u64(), bool(is_open))
            r.end()
        except (CodecError, UnicodeDecodeError) as e:
            raise TokenError(f"malformed token record: {e}") from e
        return t


def get_token(state, tid: bytes, committed: bool = False) -> Token | None:
    raw = (state.committed_record if committed else state.record)(token_key(tid))
    return Token.decode(raw) if raw is not None else None


def put_token(state, tid: bytes, token: Token) -> None:
    state.set_record(token_key(tid), token.encode())


def balance_of(state, tid: bytes, holder: bytes, committed: bool = False) -> int:
    """`committed`: as of the last final block, ignoring a block being executed."""
    raw = (state.committed_record if committed else state.record)(balance_key(tid, holder))
    return int.from_bytes(raw, "big") if raw is not None else 0


def set_balance(state, tid: bytes, holder: bytes, amount: int) -> None:
    # A holder left with nothing keeps no record: the state holds no dust.
    state.set_record(balance_key(tid, holder), amount.to_bytes(16, "big") if amount else None)


assert HASH_LEN == ADDR_LEN == 32
