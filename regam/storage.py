"""Block storage. Each block is stored with its finality certificate, so a node
restarting (or a new node syncing) re-verifies everything from genesis.

The store also keeps an index address -> (height, position of the transaction), so
a wallet or the explorer can show the history of an address. It is rebuilt by the
replay at start-up when it lags behind the blocks."""
from __future__ import annotations

import sqlite3


class MemoryStore:
    def __init__(self) -> None:
        self._blocks: list[tuple[bytes, bytes]] = []
        self._index: dict[bytes, list[tuple[int, int]]] = {}
        self._indexed = 0

    def height(self) -> int:
        return len(self._blocks)

    def append(self, height: int, block: bytes, commit: bytes) -> None:
        if height != len(self._blocks) + 1:
            raise ValueError("non-contiguous block height")
        self._blocks.append((block, commit))

    def get(self, height: int) -> tuple[bytes, bytes]:
        return self._blocks[height - 1]

    def index(self, height: int, entries) -> None:
        if height != self._indexed + 1:
            return   # already indexed, or a hole before it: the next start fills it in order
        for addr, idx in entries:
            self._index.setdefault(bytes(addr), []).append((height, idx))
        self._indexed = height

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
        self.db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value INTEGER)")
        self.db.commit()
        row = self.db.execute("SELECT value FROM meta WHERE key = 'indexed_to'").fetchone()
        self._indexed = row[0] if row else 0

    def height(self) -> int:
        return self.db.execute("SELECT COALESCE(MAX(height), 0) FROM blocks").fetchone()[0]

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

    def index(self, height: int, entries) -> None:
        """Record the addresses touched by the block at `height`, once and in order.

        The mark `indexed_to` only moves one height at a time: if indexing a block
        failed, the following ones wait, and the replay at the next start indexes
        from the hole on, so no payment goes missing from a history (second review,
        8 December 2026)."""
        if height != self._indexed + 1:
            return
        with self.db:
            self.db.executemany("INSERT OR IGNORE INTO addr_tx VALUES (?, ?, ?)",
                                [(bytes(a), height, i) for a, i in entries])
            self.db.execute("INSERT OR REPLACE INTO meta VALUES ('indexed_to', ?)", (height,))
        self._indexed = height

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
