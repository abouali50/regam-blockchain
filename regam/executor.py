"""Conflict-free execution schedule (the idea behind Solana Sealevel / Aptos Block-STM).

Every transaction declares the accounts it touches, so a block can be cut into
"waves" of transactions that share no account. Transactions inside one wave are
independent and can run on separate CPU cores; waves run in order. The result
is identical to running the block sequentially.

In this Python reference the waves run one after another (the interpreter lock
makes threads useless for this work); the schedule itself is real and tested, and
is what a native runtime would hand to its worker threads.
"""
from __future__ import annotations

from .state import State, apply_tx
from .transaction import TICKET, TRANSFER, Transaction


_TICKETS = b"regam/tickets"   # every mining ticket appends to the epoch's shared list


def touched(tx: Transaction) -> tuple:
    if tx.kind == TRANSFER:
        return (tx.sender, tx.to)
    if tx.kind == TICKET:
        return (tx.sender, _TICKETS)
    return (tx.sender,)


def schedule_waves(txs) -> list[list[Transaction]]:
    last_wave: dict[bytes, int] = {}
    waves: list[list[Transaction]] = []
    for tx in txs:
        keys = touched(tx)
        wave = 1 + max(last_wave.get(k, -1) for k in keys)
        if wave == len(waves):
            waves.append([])
        waves[wave].append(tx)
        for k in keys:
            last_wave[k] = wave
    return waves


def apply_waves(state: State, txs, base_fee: int, height: int) -> int:
    fees = 0
    for wave in schedule_waves(txs):
        for tx in wave:
            fees += apply_tx(state, tx, base_fee, height)
    return fees


def parallelism(txs) -> float:
    """Average number of transactions that could run at the same time."""
    waves = schedule_waves(txs)
    return len(txs) / len(waves) if waves else 0.0
