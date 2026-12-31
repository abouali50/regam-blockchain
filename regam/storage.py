"""Block storage. Each block is stored with its finality certificate, so a node
restarting (or a new node syncing) re-verifies everything from genesis.

The store also keeps an index address -> (height, position of the transaction), so
a wallet or the explorer can show the history of an address. It is rebuilt by the
replay at start-up when it lags behind the blocks.

A second index keeps, for each address, the native tokens and the unique pieces it
has ever received (tokens.py, nfts.py). It only says where to look: what an address
holds now is always read from the state, never from this index.

A third index keeps the pools with a lock deployed on the chain (pools.py), in the
order of their deployment: (height, position of the transaction) -> address of the
contract. It too only says where to look: what a pool is worth is read from the state.
A store filled before this index existed is completed once, at start-up
(Blockchain._backfill_pools).

The finality certificate of a block is on disk twice: beside the block, and in the
next block, which carries the votes that finalized its parent (Block.votes, checked
one by one, quorum included, before that block is accepted: Blockchain._check_votes).
With post-quantum signatures the two copies are nearly all of an empty chain. A base
may keep only the second one ("compact" base, compacte.py, docs/STOCKAGE.md): the
certificate of a block is then erased when the next block is written, and rebuilt
from it on demand. Only the last block keeps its own. Nothing changes on the network:
a rebuilt certificate is checked like any other by who receives it."""
from __future__ import annotations

import sqlite3
from urllib.request import pathname2url

from .block import PRECOMMIT, Block, Commit
from .codec import CodecError


def carried_certificate(raw_block: bytes, raw_next: bytes) -> bytes | None:
    """The certificate of `raw_block` made from the votes the next block carries, or
    None if they are not votes for this very block, all of one round, one per
    validator. Signatures and quorum are not checked here: they were when the next
    block was accepted, and they are again by whoever uses the certificate."""
    try:
        head, nxt = Block.decode(raw_block).header, Block.decode(raw_next)
    except (CodecError, ValueError):
        return None
    if nxt.header.height != head.height + 1 or nxt.header.parent_hash != head.hash or not nxt.votes:
        return None
    round_ = nxt.votes[0].round
    for v in nxt.votes:
        if (v.chain_id, v.shard_id, v.height, v.round, v.kind, v.block_hash) != \
                (head.chain_id, head.shard_id, head.height, round_, PRECOMMIT, head.hash):
            return None
    if len({v.validator for v in nxt.votes}) != len(nxt.votes):
        return None
    return Commit(head.height, round_, head.hash, nxt.votes).encode()


class MemoryStore:
    def __init__(self) -> None:
        self._blocks: list[tuple[bytes, bytes]] = []
        self._index: dict[bytes, list[tuple[int, int]]] = {}
        self._assets: dict[bytes, dict[tuple[int, bytes], None]] = {}
        self._pools: dict[tuple[int, int], bytes] = {}
        self._pool_owners: dict[tuple[int, int], bytes] = {}
        self._indexed = 0
        self._pools_to = 0

    def height(self) -> int:
        return len(self._blocks)

    def indexed(self) -> int:
        """Last height whose addresses are in the history index."""
        return self._indexed

    def pools_indexed(self) -> int:
        """Last height up to which every pool deployed is in the index of pools."""
        return self._pools_to

    def append(self, height: int, block: bytes, commit: bytes) -> None:
        if height != len(self._blocks) + 1:
            raise ValueError("non-contiguous block height")
        self._blocks.append((block, commit))

    def get(self, height: int) -> tuple[bytes, bytes]:
        return self._blocks[height - 1]

    def index(self, height: int, entries, assets=(), pools=()) -> None:
        if height != self._indexed + 1:
            return   # already indexed, or a hole before it: the next start fills it in order
        for addr, idx in entries:
            self._index.setdefault(bytes(addr), []).append((height, idx))
        for addr, kind, ident in assets:
            self._assets.setdefault(bytes(addr), {})[(kind, bytes(ident))] = None
        self._indexed = height
        self.add_pools(height, pools)
        if self._pools_to == height - 1:
            self._pools_to = height

    def assets(self, addr: bytes, kind: int, limit: int) -> list[bytes]:
        """Ids of the tokens (kind 0) or pieces (kind 1) `addr` ever received, oldest first."""
        return [i for k, i in self._assets.get(bytes(addr), {}) if k == kind][:limit]

    def add_pools(self, height: int, pools) -> None:
        """Pools deployed in the block at `height`: (position of the transaction,
        address, address of who deployed it: its creator, for ever)."""
        for idx, addr, owner in pools:
            self._pools[(height, idx)] = bytes(addr)
            self._pool_owners[(height, idx)] = bytes(owner)

    def mark_pools_indexed(self, height: int) -> None:
        self._pools_to = max(self._pools_to, height)

    def pools(self, limit: int, before: tuple[int, int] | None = None,
              owner: bytes | None = None) -> list[tuple[int, int, bytes]]:
        """(height, position, address) of the pools deployed, latest first, after the
        cursor `before` (a height and a position) when one is given. With `owner`:
        only the pools that address created."""
        rows = sorted(((h, i, a) for (h, i), a in self._pools.items()
                       if (before is None or (h, i) < tuple(before))
                       and (owner is None or self._pool_owners.get((h, i)) == bytes(owner))), reverse=True)
        return rows[:limit]

    def pool_count(self, owner: bytes | None = None) -> int:
        if owner is None:
            return len(self._pools)
        return sum(1 for at in self._pools if self._pool_owners.get(at) == bytes(owner))

    def pools_without_owner(self) -> list[tuple[int, int, bytes]]:
        """Pools listed before their creators were (an older store): to be completed."""
        return sorted((h, i, a) for (h, i), a in self._pools.items() if (h, i) not in self._pool_owners)

    def set_pool_owners(self, rows) -> None:
        """(height, position, address, creator) of pools already listed."""
        for height, idx, _, owner in rows:
            if (height, idx) in self._pools:
                self._pool_owners.setdefault((height, idx), bytes(owner))

    def history(self, addr: bytes, limit: int, before: int,
                before_idx: int | None = None) -> list[tuple[int, int]]:
        cut = (before, before_idx if before_idx is not None else -1)
        rows = [e for e in self._index.get(bytes(addr), [])
                if e[0] < before or (before_idx is not None and e < cut)]
        return sorted(rows, reverse=True)[:limit]

    def close(self) -> None:
        pass


class SqliteStore:
    def __init__(self, path: str, compact: bool | None = None, readonly: bool = False) -> None:
        """`compact` is only given to make a new base (compacte.py): an existing one
        says itself what it is. `readonly` reads the base of a running node."""
        if readonly:
            self.db = sqlite3.connect(f"file:{pathname2url(path)}?mode=ro", uri=True)
            self._read_marks()
            return
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA journal_mode=WAL")
        # FULL: a block written is on disk before the node signs the next one, even
        # if the power goes (with NORMAL a power cut may lose the last writes).
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS blocks ("
            "height INTEGER PRIMARY KEY, block BLOB NOT NULL, commit_cert BLOB NOT NULL)"
        )
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS addr_tx (addr BLOB NOT NULL, height INTEGER NOT NULL, "
            "idx INTEGER NOT NULL, PRIMARY KEY (addr, height, idx)) WITHOUT ROWID"
        )
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS addr_asset (addr BLOB NOT NULL, kind INTEGER NOT NULL, "
            "id BLOB NOT NULL, PRIMARY KEY (addr, kind, id)) WITHOUT ROWID")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS pool (height INTEGER NOT NULL, idx INTEGER NOT NULL, "
            "addr BLOB NOT NULL, PRIMARY KEY (height, idx)) WITHOUT ROWID")
        # Who created each pool, in a table of its own: a node that goes back to an
        # older version of this code still finds the table of the pools as it knew it.
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS pool_owner (owner BLOB NOT NULL, height INTEGER NOT NULL, "
            "idx INTEGER NOT NULL, addr BLOB NOT NULL, PRIMARY KEY (owner, height, idx)) WITHOUT ROWID")
        self.db.execute("CREATE UNIQUE INDEX IF NOT EXISTS pool_owner_at ON pool_owner (height, idx)")
        self.db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value INTEGER)")
        if compact is not None:
            if self.height():
                raise ValueError("compact is chosen when a base is created")
            self.db.execute("INSERT OR REPLACE INTO meta VALUES ('compact', ?)", (int(compact),))
        self.db.commit()
        self._read_marks()

    def _read_marks(self) -> None:
        row = self.db.execute("SELECT value FROM meta WHERE key = 'compact'").fetchone()
        self.compact = bool(row and row[0])
        row = self.db.execute("SELECT value FROM meta WHERE key = 'indexed_to'").fetchone()
        self._indexed = row[0] if row else 0
        row = self.db.execute("SELECT value FROM meta WHERE key = 'pools_to'").fetchone()
        self._pools_to = row[0] if row else 0

    def height(self) -> int:
        return self.db.execute("SELECT COALESCE(MAX(height), 0) FROM blocks").fetchone()[0]

    def indexed(self) -> int:
        """Last height whose addresses are in the history index."""
        return self._indexed

    def pools_indexed(self) -> int:
        """Last height up to which every pool deployed is in the index of pools."""
        return self._pools_to

    def append(self, height: int, block: bytes, commit: bytes) -> None:
        if height != self.height() + 1:
            raise ValueError("non-contiguous block height")
        with self.db:  # one atomic transaction per block
            self.write_block(height, block, commit)

    def write_block(self, height: int, block: bytes, commit: bytes) -> None:
        """Insert one block, inside a transaction opened by the caller. In a compact
        base the certificate of the block before is erased in the same transaction,
        and only if this block really gives it back."""
        self.db.execute("INSERT INTO blocks VALUES (?, ?, ?)", (height, block, commit))
        if self.compact and height > 1:
            before = self.db.execute("SELECT block FROM blocks WHERE height = ?", (height - 1,)).fetchone()
            if before is not None and carried_certificate(bytes(before[0]), block) is not None:
                self.db.execute("UPDATE blocks SET commit_cert = x'' WHERE height = ?", (height - 1,))

    def get(self, height: int) -> tuple[bytes, bytes]:
        row = self.db.execute(
            "SELECT block, commit_cert FROM blocks WHERE height = ?", (height,)
        ).fetchone()
        if row is None:
            raise KeyError(height)
        block, commit = bytes(row[0]), bytes(row[1])
        if not commit:                       # compact base: the next block has the votes
            after = self.db.execute("SELECT block FROM blocks WHERE height = ?", (height + 1,)).fetchone()
            commit = carried_certificate(block, bytes(after[0])) if after is not None else None
            if commit is None:
                raise ValueError(f"block {height}: its certificate is neither on disk nor in the next block")
        return block, commit

    def index(self, height: int, entries, assets=(), pools=()) -> None:
        """Record the addresses touched by the block at `height`, once and in order,
        the tokens and pieces each address received in it, and the pools with a lock
        deployed in it.

        The mark `indexed_to` only moves one height at a time: if indexing a block
        failed, the following ones wait, and the replay at the next start indexes
        from the hole on, so no payment goes missing from a history (second review,
        8 December 2026)."""
        if height != self._indexed + 1:
            return
        with self.db:
            self.db.executemany("INSERT OR IGNORE INTO addr_tx VALUES (?, ?, ?)",
                                [(bytes(a), height, i) for a, i in entries])
            self.db.executemany("INSERT OR IGNORE INTO addr_asset VALUES (?, ?, ?)",
                                [(bytes(a), k, bytes(i)) for a, k, i in assets])
            self.db.execute("INSERT OR REPLACE INTO meta VALUES ('indexed_to', ?)", (height,))
            self._insert_pools(height, pools)
            # The mark of the pools follows block by block; where it lags (a store
            # filled before pools were listed), the next start completes it.
            follows = self._pools_to == height - 1
            if follows:
                self.db.execute("INSERT OR REPLACE INTO meta VALUES ('pools_to', ?)", (height,))
        self._indexed = height
        if follows:
            self._pools_to = height

    def assets(self, addr: bytes, kind: int, limit: int) -> list[bytes]:
        """Ids of the tokens (kind 0) or pieces (kind 1) `addr` ever received, in the
        order of the ids."""
        return [bytes(r[0]) for r in self.db.execute(
            "SELECT id FROM addr_asset WHERE addr = ? AND kind = ? ORDER BY id LIMIT ?",
            (bytes(addr), kind, limit))]

    def _insert_pools(self, height: int, pools) -> None:
        pools = [(i, bytes(a), bytes(o)) for i, a, o in pools]
        self.db.executemany("INSERT OR IGNORE INTO pool VALUES (?, ?, ?)", [(height, i, a) for i, a, _ in pools])
        self.db.executemany("INSERT OR IGNORE INTO pool_owner VALUES (?, ?, ?, ?)",
                            [(o, height, i, a) for i, a, o in pools])

    def add_pools(self, height: int, pools) -> None:
        """Pools deployed in the block at `height`: (position of the transaction,
        address, address of who deployed it: its creator, for ever)."""
        with self.db:
            self._insert_pools(height, pools)

    def mark_pools_indexed(self, height: int) -> None:
        if height > self._pools_to:
            with self.db:
                self.db.execute("INSERT OR REPLACE INTO meta VALUES ('pools_to', ?)", (height,))
            self._pools_to = height

    def pools(self, limit: int, before: tuple[int, int] | None = None,
              owner: bytes | None = None) -> list[tuple[int, int, bytes]]:
        """(height, position, address) of the pools deployed, latest first, after the
        cursor `before` (a height and a position) when one is given. With `owner`:
        only the pools that address created."""
        table, where, args = "pool", [], []
        if owner is not None:
            table, where, args = "pool_owner", ["owner = ?"], [bytes(owner)]
        if before is not None:
            where.append("(height < ? OR (height = ? AND idx < ?))")
            args += [before[0], before[0], before[1]]
        rows = self.db.execute(
            f"SELECT height, idx, addr FROM {table}" + (" WHERE " + " AND ".join(where) if where else "")
            + " ORDER BY height DESC, idx DESC LIMIT ?", (*args, limit))
        return [(r[0], r[1], bytes(r[2])) for r in rows]

    def pool_count(self, owner: bytes | None = None) -> int:
        if owner is None:
            return self.db.execute("SELECT COUNT(*) FROM pool").fetchone()[0]
        return self.db.execute("SELECT COUNT(*) FROM pool_owner WHERE owner = ?", (bytes(owner),)).fetchone()[0]

    def pools_without_owner(self) -> list[tuple[int, int, bytes]]:
        """Pools listed before their creators were (an older store): to be completed."""
        return [(r[0], r[1], bytes(r[2])) for r in self.db.execute(
            "SELECT p.height, p.idx, p.addr FROM pool p WHERE NOT EXISTS "
            "(SELECT 1 FROM pool_owner o WHERE o.height = p.height AND o.idx = p.idx) "
            "ORDER BY p.height, p.idx")]

    def set_pool_owners(self, rows) -> None:
        """(height, position, address, creator) of pools already listed."""
        with self.db:
            self.db.executemany(
                "INSERT OR IGNORE INTO pool_owner SELECT ?, height, idx, addr FROM pool WHERE height = ? AND idx = ?",
                [(bytes(o), h, i) for h, i, _, o in rows])

    def history(self, addr: bytes, limit: int, before: int,
                before_idx: int | None = None) -> list[tuple[int, int]]:
        """The latest (height, position) of transactions of `addr` before the cursor:
        below block `before`, or within it before position `before_idx`."""
        if before_idx is None:
            before_idx = -1
        return [tuple(r) for r in self.db.execute(
            "SELECT height, idx FROM addr_tx WHERE addr = ? AND "
            "(height < ? OR (height = ? AND idx < ?)) "
            "ORDER BY height DESC, idx DESC LIMIT ?",
            (bytes(addr), before, before, before_idx, limit))]

    def close(self) -> None:
        self.db.close()
