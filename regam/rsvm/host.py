"""What the machine sees of the world: balances, records, code, the block.

The machine never touches the chain state directly. Everything goes through a
host that keeps the changes of the transaction in an overlay, with a journal:
a frame that reverts takes back its own writes and nothing else, and only a
transaction that ends well is flushed to the state, in one go. Until then the
state has not moved, which keeps the rule of apply_tx: a transaction that fails
before running leaves the state untouched.

Two hosts share this logic:
  StateHost   over a regam.state.State, used by the chain;
  MemoryHost  over plain dictionaries, used to run and test contracts alone.

Contract storage and code are records of the state, in the same Merkle tree as
the accounts and the native tokens:
  code      h("regam/rsvm-code", contract)        -> bytecode
  storage   h("regam/rsvm-st", contract | key)    -> 32-byte value (absent when zero)

Author: Aziz Mernissi
"""
from __future__ import annotations

from .. import nfts, tokens
from ..crypto import ADDR_LEN, HASH_LEN, ZERO_ADDR, h, verify
from ..upgrades import CALL_TOKENS

WORD_BYTES = 32


def code_key(contract: bytes) -> bytes:
    return h(b"regam/rsvm-code", contract)


def storage_key(contract: bytes, key: bytes) -> bytes:
    return h(b"regam/rsvm-st", contract + key)


def contract_address(deployer: bytes, nonce: int) -> bytes:
    """The address of the contract a transaction deploys: the hash of its sender and
    of its nonce, like a token id. Nobody can choose it or take one already used,
    and it can never collide with the address of a key pair (another domain tag)."""
    return h(b"regam/contract", deployer + nonce.to_bytes(8, "big"))[:ADDR_LEN]


class Log:
    __slots__ = ("address", "topics", "data")

    def __init__(self, address: bytes, topics: tuple, data: bytes) -> None:
        self.address = address
        self.topics = topics            # tuple of 32-byte values
        self.data = data

    def __repr__(self) -> str:
        return f"Log({self.address.hex()[:8]}, {[t.hex()[:8] for t in self.topics]}, {len(self.data)} bytes)"


class BaseHost:
    """Overlay and journal over an underlying store. Subclasses give the base
    reads (_base_record, _base_balance) and the final flush."""

    def __init__(self, chain_id: int, height: int, timestamp_ms: int, epoch: int,
                 origin: bytes = ZERO_ADDR, call_tokens: bool = False,
                 contract_nfts: bool = False) -> None:
        self.chain_id = chain_id
        self.height = height
        self.timestamp_ms = timestamp_ms
        self.epoch = epoch
        self.origin = origin
        # Does the rule CALL_TOKENS apply to this block? Without it the instructions
        # TOKENID and TOKENVALUE are invalid, as they were before the rule existed.
        self.call_tokens = call_tokens
        # The same for the rule CONTRACT_NFTS and its four instructions (NFTOWNER,
        # NFTSEND, NFTID, NFTNUMBER).
        self.contract_nfts = contract_nfts
        self._records: dict[bytes, bytes | None] = {}
        self._balances: dict[bytes, int] = {}
        self._journal: list[tuple] = []          # ("r", key, old) | ("b", addr, old)
        self.logs: list[Log] = []
        # (receiver, token id) of each native-token move that still stands. Not
        # consensus: it only lets a node list what an address received from a contract
        # (the index behind GET /assets), which no transaction field says.
        self.token_moves: list[tuple[bytes, bytes]] = []
        # The same for unique pieces: (receiver, piece id) of each move that stands.
        self.piece_moves: list[tuple[bytes, bytes]] = []

    # ------------------------------------------------------------- to override
    def _base_record(self, key: bytes) -> bytes | None:
        raise NotImplementedError

    def _base_balance(self, addr: bytes) -> int:
        raise NotImplementedError

    def _flush_record(self, key: bytes, value: bytes | None) -> None:
        raise NotImplementedError

    def _flush_balance(self, addr: bytes, value: int) -> None:
        raise NotImplementedError

    # ------------------------------------------------------- records (overlay)
    def record(self, key: bytes) -> bytes | None:
        if key in self._records:
            return self._records[key]
        return self._base_record(key)

    def set_record(self, key: bytes, value: bytes | None) -> None:
        old = self._records[key] if key in self._records else self._base_record(key)
        if old == value:
            return
        self._journal.append(("r", key, self._records.get(key, _ABSENT)))
        self._records[key] = value

    # ------------------------------------------------------------- balances
    def balance(self, addr: bytes) -> int:
        if addr in self._balances:
            return self._balances[addr]
        return self._base_balance(addr)

    def add_balance(self, addr: bytes, delta: int) -> None:
        new = self.balance(addr) + delta
        if new < 0:
            raise ValueError("balance would go below zero")
        self._journal.append(("b", addr, self._balances.get(addr, _ABSENT)))
        self._balances[addr] = new

    def transfer(self, src: bytes, dst: bytes, amount: int) -> bool:
        """Move REGAM between two addresses; False (and nothing done) if `src`
        cannot pay or `dst` is the zero address."""
        if amount < 0 or dst == ZERO_ADDR or len(dst) != ADDR_LEN:
            return False
        if self.balance(src) < amount:
            return False
        if amount and src != dst:
            self.add_balance(src, -amount)
            self.add_balance(dst, amount)
        return True

    # ------------------------------------------------------------------ code
    def code(self, contract: bytes) -> bytes:
        return self.record(code_key(contract)) or b""

    def set_code(self, contract: bytes, code: bytes) -> None:
        self.set_record(code_key(contract), code)

    # --------------------------------------------------------------- storage
    def sload(self, contract: bytes, key: bytes) -> bytes:
        return self.record(storage_key(contract, key)) or bytes(WORD_BYTES)

    def sstore(self, contract: bytes, key: bytes, value: bytes) -> None:
        self.set_record(storage_key(contract, key), None if value == bytes(WORD_BYTES) else value)

    # ---------------------------------------------------------- native tokens
    def token_balance(self, tid: bytes, holder: bytes) -> int:
        if tokens.get_token(self, tid) is None:
            return 0
        return tokens.balance_of(self, tid, holder)

    def token_send(self, tid: bytes, src: bytes, dst: bytes, amount: int) -> bool:
        if amount <= 0 or dst == ZERO_ADDR or tokens.get_token(self, tid) is None:
            return False
        held = tokens.balance_of(self, tid, src)
        if held < amount:
            return False
        if src != dst:
            tokens.set_balance(self, tid, src, held - amount)
            tokens.set_balance(self, tid, dst, tokens.balance_of(self, tid, dst) + amount)
            self.token_moves.append((dst, tid))
        return True

    # ---------------------------------------------------------- unique pieces
    def nft_owner(self, cid: bytes, number: int) -> bytes:
        """The owner of the piece `number` of the collection `cid`; the zero address
        if there is no such piece (never added, destroyed, or a number no piece has)."""
        if not 0 < number <= nfts.MAX_PIECES:
            return ZERO_ADDR
        piece = nfts.get_piece(self, cid, number)
        return piece.owner if piece is not None else ZERO_ADDR

    def nft_send(self, cid: bytes, number: int, src: bytes, dst: bytes) -> bool:
        """Give the piece to `dst`; False (and nothing done) unless `src` owns it and
        `dst` is a real address. Only its owner moves a piece, here as everywhere."""
        if dst == ZERO_ADDR or len(dst) != ADDR_LEN or not 0 < number <= nfts.MAX_PIECES:
            return False
        piece = nfts.get_piece(self, cid, number)
        if piece is None or piece.owner != src:
            return False
        if src != dst:
            piece.owner = dst
            nfts.put_piece(self, cid, number, piece)
            self.piece_moves.append((dst, nfts.piece_id(cid, number)))
        return True

    # ------------------------------------------------------------ signatures
    @staticmethod
    def pq_verify(pub: bytes, msg: bytes, sig: bytes) -> bool:
        return verify(pub, msg, sig)

    # --------------------------------------------------------------- journal
    def checkpoint(self) -> tuple[int, int, int, int]:
        return (len(self._journal), len(self.logs), len(self.token_moves), len(self.piece_moves))

    def rollback(self, cp) -> None:
        n, nlogs, nmoves, npieces = cp
        while len(self._journal) > n:
            kind, key, old = self._journal.pop()
            target = self._records if kind == "r" else self._balances
            if old is _ABSENT:
                del target[key]
            else:
                target[key] = old
        del self.logs[nlogs:]
        del self.token_moves[nmoves:]
        del self.piece_moves[npieces:]

    def flush(self) -> None:
        """Write the overlay to the underlying store (the transaction ended well)."""
        for key, value in self._records.items():
            self._flush_record(key, value)
        for addr, value in self._balances.items():
            self._flush_balance(addr, value)
        self._records.clear()
        self._balances.clear()
        self._journal.clear()


_ABSENT = object()


class StateHost(BaseHost):
    """Host over the state of the chain, for one transaction.

    With `committed=True` every base read comes from the last *final* block, never
    from a block the node is executing or has executed speculatively: the view a
    read-only simulation must have (second review, December 2026). Such a host is
    never flushed."""

    def __init__(self, state, height: int, timestamp_ms: int, origin: bytes,
                 epoch: int | None = None, committed: bool = False) -> None:
        super().__init__(state.params.chain_id, height, timestamp_ms,
                         state.epoch if epoch is None else epoch, origin,
                         state.rule(CALL_TOKENS, height), state.nft_calls(height))
        self.state = state
        self.committed = committed

    def _base_record(self, key: bytes) -> bytes | None:
        if self.committed:
            return self.state.committed_record(key)
        return self.state.record(key)

    def _base_balance(self, addr: bytes) -> int:
        if self.committed:
            return self.state.committed(addr).balance
        return self.state.get(addr).balance

    def _flush_record(self, key: bytes, value: bytes | None) -> None:
        if self.committed:
            raise RuntimeError("a committed view is read-only")
        self.state.set_record(key, value)

    def _flush_balance(self, addr: bytes, value: int) -> None:
        if self.committed:
            raise RuntimeError("a committed view is read-only")
        self.state.mut(addr).balance = value


class MemoryHost(BaseHost):
    """Host over dictionaries: a sandbox to run contracts without a chain."""

    def __init__(self, chain_id: int = 7342, height: int = 1, timestamp_ms: int = 0,
                 epoch: int = 0, origin: bytes = ZERO_ADDR, call_tokens: bool = False,
                 contract_nfts: bool = False) -> None:
        super().__init__(chain_id, height, timestamp_ms, epoch, origin, call_tokens, contract_nfts)
        self.records: dict[bytes, bytes] = {}
        self.balances: dict[bytes, int] = {}

    def _base_record(self, key: bytes) -> bytes | None:
        return self.records.get(key)

    def _base_balance(self, addr: bytes) -> int:
        return self.balances.get(addr, 0)

    def _flush_record(self, key: bytes, value: bytes | None) -> None:
        if value is None:
            self.records.pop(key, None)
        else:
            self.records[key] = value

    def _flush_balance(self, addr: bytes, value: int) -> None:
        if value:
            self.balances[addr] = value
        else:
            self.balances.pop(addr, None)

    # conveniences for tests and the sandbox
    def fund(self, addr: bytes, amount: int) -> None:
        self.balances[addr] = self.balances.get(addr, 0) + amount

    def committed_record(self, key: bytes) -> bytes | None:
        return self.records.get(key)


assert HASH_LEN == ADDR_LEN == WORD_BYTES
