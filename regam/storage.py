"""Block storage. Each block is stored with its finality certificate, so a node
restarting (or a new node syncing) re-verifies everything from genesis.

The store also keeps an index address -> (height, position of the transaction), so
a wallet or the explorer can show the history of an address. It is rebuilt by the
replay at start-up when it lags behind the blocks.

A second index keeps, for each address, the native tokens and the unique pieces it
has ever received (tokens.py, nfts.py). It only says where to look: what an address
holds now is always read from the state, never from this index.

The store also keeps the last checkpoints of the state (checkpoint.py), so that a
restart replays only the latest blocks. They are a convenience of this node alone:
losing them costs a full replay, nothing else."""
from __future__ import annotations

import sqlite3


class MemoryStore:
    def __init__(self) -> None:
        self._blocks: list[tuple[bytes, bytes]] = []
        self._index: dict[bytes, list[tuple[int, int]]] = {}
        self._assets: dict[bytes, dict[tuple[int, bytes], None]] = {}
        self._indexed = 0
        self._checkpoints: dict[int, bytes] = {}

    def height(self) -> int:
        return len(self._blocks)

    def indexed_to(self) -> int:
        return self._indexed

    def save_checkpoint(self, height: int, data: bytes, keep: int = 2) -> None:
        self._checkpoints[height] = bytes(data)
        for old in sorted(self._checkpoints)[:-keep]:
            del self._checkpoints[old]

    def checkpoints(self) -> list[tuple[int, bytes]]:
        """The checkpoints kept, latest first."""
        return sorted(self._checkpoints.items(), reverse=True)

    def append(self, height: int, block: bytes, commit: bytes) -> None:
        if height != len(self._blocks) + 1:
            raise ValueError("non-contiguous block height")
        self._blocks.append((block, commit))

    def get(self, height: int) -> tuple[bytes, bytes]:
        return self._blocks[height - 1]

    def index(self, height: int, entries, assets=()) -> None:
        if height != self._indexed + 1:
            return   # already indexed, or a hole before it: the next start fills it in order
        for addr, idx in entries:
            self._index.setdefault(bytes(addr), []).append((height, idx))
        for addr, kind, ident in assets:
            self._assets.setdefault(bytes(addr), {})[(kind, bytes(ident))] = None
        self._indexed = height

    def assets(self, addr: bytes, kind: int, limit: int) -> list[bytes]:
        """Ids of the tokens (kind 0) or pieces (kind 1) `addr` ever received, oldest first."""
        return [i for k, i in self._assets.get(bytes(addr), {}) if k == kind][:limit]

    def history(self, addr: bytes, limit: int, before: int,
                before_idx: int | None = None) -> list[tuple[int, int]]:
        cut = (before, before_idx if before_idx is not None else -1)
        rows = [e for e in self._index.get(bytes(addr), [])
                if e[0] < before or (before_idx is not None and e < cut)]
        return sorted(rows, reverse=True)[:limit]

    def close(self) -> None:
        pass


class SqliteStore:
    def __init__(self, path: str) -> None:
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
        self.db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value INTEGER)")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS checkpoints (height INTEGER PRIMARY KEY, data BLOB NOT NULL)")
        self.db.commit()
        row = self.db.execute("SELECT value FROM meta WHERE key = 'indexed_to'").fetchone()
        self._indexed = row[0] if row else 0

    def height(self) -> int:
        return self.db.execute("SELECT COALESCE(MAX(height), 0) FROM blocks").fetchone()[0]

    def indexed_to(self) -> int:
        return self._indexed

    def save_checkpoint(self, height: int, data: bytes, keep: int = 2) -> None:
        """Write a checkpoint and drop all but the `keep` latest, in one transaction."""
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO checkpoints VALUES (?, ?)", (height, data))
            self.db.execute(
                "DELETE FROM checkpoints WHERE height NOT IN "
                "(SELECT height FROM checkpoints ORDER BY height DESC LIMIT ?)", (keep,))

    def checkpoints(self) -> list[tuple[int, bytes]]:
        """The checkpoints kept, latest first."""
        return [(r[0], bytes(r[1])) for r in self.db.execute(
            "SELECT height, data FROM checkpoints ORDER BY height DESC")]

    def append(self, height: int, block: bytes, commit: bytes) -> None:
        if height != self.height() + 1:
            raise ValueError("non-contiguous block height")
        with self.db:  # one atomic transaction per block
            self.db.execute("INSERT INTO blocks VALUES (?, ?, ?)", (height, block, commit))

    def get(self, height: int) -> tuple[bytes, bytes]:
        row = self.db.execute(
            "SELECT block, commit_cert FROM blocks WHERE height = ?", (height,)
        ).fetchone()
        if row is None:
            raise KeyError(height)
        return bytes(row[0]), bytes(row[1])

    def index(self, height: int, entries, assets=()) -> None:
        """Record the addresses touched by the block at `height`, once and in order,
        and the tokens and pieces each address received in it.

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
        self._indexed = height

    def assets(self, addr: bytes, kind: int, limit: int) -> list[bytes]:
        """Ids of the tokens (kind 0) or pieces (kind 1) `addr` ever received, in the
        order of the ids."""
        return [bytes(r[0]) for r in self.db.execute(
            "SELECT id FROM addr_asset WHERE addr = ? AND kind = ? ORDER BY id LIMIT ?",
            (bytes(addr), kind, limit))]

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
