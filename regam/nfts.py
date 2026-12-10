"""Collections and unique tokens (NFT), native to the chain like the tokens of tokens.py.

No contract code runs: the rules below are the same for every collection, checked by
every node, from the block where the rule TOKENS starts (upgrades.py).

A collection is a numbered series of unique pieces. Its creator, and nobody else,
adds pieces to it, one transaction each, until the creator closes the collection;
closing cannot be undone. Each piece has one owner at a time, who may give it to
another address or destroy it; nobody else may (decided 9 December 2026).

A piece carries what it stands for, written once and never changed:
  digest  32 bytes, the hash of a document or of a picture kept elsewhere
          (zero when there is none): anyone who holds the document can check it;
  label   up to 96 bytes of text (a title, a reference, a link).

Records, in the same Merkle tree as the accounts:
  collection  h("regam/coll", id)            -> creator, minted, live, open, symbol, name
  piece       h("regam/nft", id | number)    -> owner, digest, label

The id of a collection is the hash of its creator and of the nonce of the transaction
that created it. Pieces are numbered 1, 2, 3… in the order they are added; the number
of a destroyed piece is never given again. Creating a collection costs the same burned
fee as creating a token (State.create_fee, see upgrades.py).

Author: Aziz Mernissi
"""
from __future__ import annotations

from .codec import CodecError, Reader, Writer
from .crypto import ADDR_LEN, HASH_LEN, h
from .tokens import MAX_NAME, MAX_SYMBOL, TOKEN_CREATE_FEE, _SYMBOL

COLLECTION_CREATE_FEE = TOKEN_CREATE_FEE
MAX_LABEL = 96
MAX_PIECES = (1 << 64) - 1
PIECE_ID_LEN = HASH_LEN + 8          # collection id | number on 8 bytes


class NftError(ValueError):
    pass


def collection_id(creator: bytes, nonce: int) -> bytes:
    return h(b"regam/coll-id", creator + nonce.to_bytes(8, "big"))


def collection_key(cid: bytes) -> bytes:
    return h(b"regam/coll", cid)


def piece_key(cid: bytes, number: int) -> bytes:
    return h(b"regam/nft", cid + number.to_bytes(8, "big"))


def piece_id(cid: bytes, number: int) -> bytes:
    return cid + number.to_bytes(8, "big")


def split_piece_id(payload: bytes) -> tuple[bytes, int]:
    if len(payload) != PIECE_ID_LEN:
        raise NftError("a piece is named by its collection and its number")
    number = int.from_bytes(payload[HASH_LEN:], "big")
    if number == 0:
        raise NftError("pieces are numbered from 1")
    return payload[:HASH_LEN], number


def _text(raw: bytes, what: str) -> str:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as e:
        raise NftError(f"the {what} is not valid text") from e
    if text != text.strip() or any(ord(c) < 32 or ord(c) == 127 for c in text):
        raise NftError(f"the {what} has control characters or outer spaces")
    return text


def parse_collection(payload: bytes) -> tuple[str, str]:
    """Payload of a collection: symbol | name, each with its length on one byte.
    Returns (symbol, name). Raises NftError."""
    if len(payload) < 4:
        raise NftError("malformed collection description")
    n = payload[0]
    symbol, rest = payload[1:1 + n], payload[1 + n:]
    if not 1 <= n <= MAX_SYMBOL or len(symbol) != n or not set(symbol) <= _SYMBOL:
        raise NftError("a symbol is 1 to 12 capital letters or digits")
    if not rest or len(rest) != 1 + rest[0] or not 1 <= rest[0] <= MAX_NAME:
        raise NftError("a name is 1 to 48 bytes")
    return symbol.decode("ascii"), _text(rest[1:], "name")


def collection_payload(symbol: str, name: str) -> bytes:
    s, n = symbol.encode("ascii"), name.encode("utf-8")
    if len(s) > 255 or len(n) > 255:
        raise NftError("symbol or name too long")
    payload = bytes([len(s)]) + s + bytes([len(n)]) + n
    parse_collection(payload)
    return payload


def parse_piece(payload: bytes) -> tuple[bytes, bytes, str]:
    """Payload of a new piece: collection id | digest (32 bytes) | label with its
    length on one byte. Returns (collection id, digest, label). Raises NftError."""
    if len(payload) < 2 * HASH_LEN + 1:
        raise NftError("malformed piece")
    cid, digest = payload[:HASH_LEN], payload[HASH_LEN:2 * HASH_LEN]
    rest = payload[2 * HASH_LEN:]
    if len(rest) != 1 + rest[0] or rest[0] > MAX_LABEL:
        raise NftError("a label is at most 96 bytes")
    return cid, digest, _text(rest[1:], "label")


def piece_payload(cid: bytes, digest: bytes = bytes(HASH_LEN), label: str = "") -> bytes:
    text = label.encode("utf-8")
    if len(cid) != HASH_LEN or len(digest) != HASH_LEN:
        raise NftError("a collection id and a digest are 32 bytes each")
    if len(text) > MAX_LABEL:
        raise NftError("a label is at most 96 bytes")
    payload = cid + digest + bytes([len(text)]) + text
    parse_piece(payload)
    return payload


class Collection:
    __slots__ = ("creator", "minted", "live", "open", "symbol", "name", "created")

    def __init__(self, creator: bytes, symbol: str, name: str, created: int, minted: int = 0,
                 live: int = 0, is_open: bool = True) -> None:
        self.creator = creator
        self.minted = minted              # pieces ever added: the number of the last one
        self.live = live                  # pieces that still exist
        self.open = is_open               # the creator may still add pieces
        self.symbol = symbol
        self.name = name
        self.created = created            # height of the block that created it

    def encode(self) -> bytes:
        w = Writer()
        w.u8(1).raw(self.creator).u64(self.minted).u64(self.live).u8(1 if self.open else 0)
        w.var(self.symbol.encode("ascii")).var(self.name.encode("utf-8")).u64(self.created)
        return w.done()

    @classmethod
    def decode(cls, data: bytes) -> "Collection":
        r = Reader(data)
        try:
            if r.u8() != 1:
                raise NftError("unknown collection record")
            creator, minted, live, is_open = r.raw(ADDR_LEN), r.u64(), r.u64(), r.u8()
            if is_open > 1 or live > minted:
                raise NftError("malformed collection record")
            c = cls(creator, r.var(MAX_SYMBOL).decode("ascii"), r.var(MAX_NAME).decode("utf-8"),
                    r.u64(), minted, live, bool(is_open))
            r.end()
        except (CodecError, UnicodeDecodeError) as e:
            raise NftError(f"malformed collection record: {e}") from e
        return c


class Piece:
    __slots__ = ("owner", "digest", "label")

    def __init__(self, owner: bytes, digest: bytes, label: str) -> None:
        self.owner = owner
        self.digest = digest
        self.label = label

    def encode(self) -> bytes:
        return Writer().u8(1).raw(self.owner).raw(self.digest).var(self.label.encode("utf-8")).done()

    @classmethod
    def decode(cls, data: bytes) -> "Piece":
        r = Reader(data)
        try:
            if r.u8() != 1:
                raise NftError("unknown piece record")
            p = cls(r.raw(ADDR_LEN), r.raw(HASH_LEN), r.var(MAX_LABEL).decode("utf-8"))
            r.end()
        except (CodecError, UnicodeDecodeError) as e:
            raise NftError(f"malformed piece record: {e}") from e
        return p


def get_collection(state, cid: bytes, committed: bool = False) -> Collection | None:
    raw = (state.committed_record if committed else state.record)(collection_key(cid))
    return Collection.decode(raw) if raw is not None else None


def put_collection(state, cid: bytes, collection: Collection) -> None:
    state.set_record(collection_key(cid), collection.encode())


def get_piece(state, cid: bytes, number: int, committed: bool = False) -> Piece | None:
    raw = (state.committed_record if committed else state.record)(piece_key(cid, number))
    return Piece.decode(raw) if raw is not None else None


def put_piece(state, cid: bytes, number: int, piece: Piece | None) -> None:
    """None: the piece is destroyed and its record leaves the state."""
    state.set_record(piece_key(cid, number), piece.encode() if piece is not None else None)
