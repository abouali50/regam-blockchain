"""Block storage. Each block is stored with its finality certificate, so a node
restarting (or a new node syncing) re-verifies everything from genesis."""
from __future__ import annotations

import sqlite3


class MemoryStore:
    def __init__(self) -> None:
        self._blocks: list[tuple[bytes, bytes]] = []

    def height(self) -> int:
        return len(self._blocks)

    def append(self, height: int, block: bytes, commit: bytes) -> None:
        if height != len(self._blocks) + 1:
            raise ValueError("non-contiguous block height")
        self._blocks.append((block, commit))

    def get(self, height: int) -> tuple[bytes, bytes]:
        return self._blocks[height - 1]

    def close(self) -> None:
        pass


class SqliteStore:
    def __init__(self, path: str) -> None:
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS blocks ("
            "height INTEGER PRIMARY KEY, block BLOB NOT NULL, commit_cert BLOB NOT NULL)"
        )
        self.db.commit()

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

    def close(self) -> None:
        self.db.close()
