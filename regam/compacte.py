"""Copy the base of a node into one without the certificates that are on disk twice
(storage.py), or back into one that has them all.

The source is only read, even while its node runs. The copy can be completed later:
a first long run beside the running node, then a short one once it is stopped. Every
block copied is read again from the copy: same bytes, and a certificate for it.
Replacing the base of a node by the copy is left to the operator (docs/STOCKAGE.md)."""
from __future__ import annotations

import os

from .block import Block, Commit
from .storage import SqliteStore

BATCH = 500


def copy_base(source: str, target: str, compact: bool = True, say=lambda line: None) -> dict:
    if not os.path.isfile(source):
        raise ValueError(f"base introuvable : {source}")
    if os.path.exists(target) and os.path.samefile(source, target):
        raise ValueError("la copie ne peut pas être la base elle-même")
    src = SqliteStore(source, readonly=True)
    fresh = not os.path.exists(target)
    dst = SqliteStore(target, compact=compact) if fresh else SqliteStore(target)
    try:
        if dst.compact != compact:
            raise ValueError(f"{target} existe déjà et n'est pas de la forme demandée")
        done, top = dst.height(), src.height()
        if done > top or (done and src.get(done)[0] != dst.get(done)[0]):
            raise ValueError(f"{target} n'est pas une copie de cette base")
        first = done + 1
        while done < top:
            last = min(done + BATCH, top)
            with dst.db:
                for height in range(done + 1, last + 1):
                    dst.write_block(height, *src.get(height))
            for height in range(max(done, 1), last + 1):
                _check(src, dst, height)
            if last // 50_000 != done // 50_000:
                say(f"  bloc {last} sur {top}")
            done = last
        _copy_indexes(src, dst, top)
        if dst.db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("la copie est abîmée")
        kept = dst.db.execute("SELECT COUNT(*) FROM blocks WHERE commit_cert != x''").fetchone()[0]
        dst.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        out = {"height": top, "copied": top - first + 1, "certificates": kept,
               "before": _size(src), "after": _size(dst)}
    finally:
        src.close()
        dst.close()
    say(f"RÉUSSI : {out['copied']} blocs copiés et relus, jusqu'au bloc {top} ; "
        f"{out['before'] / 1e9:.2f} Go -> {out['after'] / 1e9:.2f} Go")
    return out


def _size(store: SqliteStore) -> int:
    """Bytes of the base, what its running node has not yet moved from the WAL included."""
    return store.db.execute("PRAGMA page_count").fetchone()[0] * store.db.execute("PRAGMA page_size").fetchone()[0]


def _check(src: SqliteStore, dst: SqliteStore, height: int) -> None:
    block, raw_commit = dst.get(height)
    if block != src.get(height)[0]:
        raise ValueError(f"bloc {height} : la copie diffère")
    commit = Commit.decode(raw_commit)
    if commit.height != height or commit.block_hash != Block.decode(block).hash or not commit.votes:
        raise ValueError(f"bloc {height} : son certificat n'est pas le sien")


def _copy_indexes(src: SqliteStore, dst: SqliteStore, top: int) -> None:
    """The three indexes, up to block `top`. A mark is never put beyond what is copied:
    the node completes the rest at its next start."""
    marks = {"indexed_to": min(src.indexed(), top), "pools_to": min(src.pools_indexed(), top)}
    with dst.db:
        for table, where, args in (
                ("addr_tx", "WHERE height > ? AND height <= ?", (dst.indexed(), marks["indexed_to"])),
                ("addr_asset", "", ()),
                ("pool", "WHERE height <= ?", (top,)),
                ("pool_owner", "WHERE height <= ?", (top,))):
            rows = src.db.execute(f"SELECT * FROM {table} {where}", args)
            holes = ", ".join("?" * len(rows.description))
            dst.db.executemany(f"INSERT OR IGNORE INTO {table} VALUES ({holes})", rows)
        dst.db.executemany("INSERT OR REPLACE INTO meta VALUES (?, ?)", marks.items())
