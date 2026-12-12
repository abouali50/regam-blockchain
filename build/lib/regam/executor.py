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

from .shard import shard_of
from .state import State, apply_tx
from . import nfts, tokens
from .transaction import (COLLECTION_CLOSE, COLLECTION_CREATE, CONTRACT_KINDS, NFT_BURN, NFT_MINT,
                          NFT_TRANSFER, TICKET, TOKEN_BURN, TOKEN_CLOSE, TOKEN_CREATE, TOKEN_MINT,
                          TOKEN_TRANSFER, TRANSFER, Transaction)


_TICKETS = b"regam/tickets"   # every mining ticket appends to the epoch's shared list
_OUTBOX = b"regam/outbox/"    # receipts sent to one shard are numbered one after another
# A smart contract may read or write any account or record: a contract transaction
# is a barrier, run after everything before it and before everything after it.
BARRIER = b"regam/rsvm"


def touched(tx: Transaction, shard_count: int = 1, shard_id: int = 0) -> tuple:
    if tx.kind == TRANSFER:
        dest = shard_of(tx.to, shard_count)
        if dest != shard_id:
            return (tx.sender, _OUTBOX + dest.to_bytes(4, "big"))
        return (tx.sender, tx.to)
    if tx.kind == TICKET:
        return (tx.sender, _TICKETS)
    if tx.kind == TOKEN_TRANSFER:      # the two balances of that token, and the fee payer
        return (tx.sender, tokens.balance_key(tx.payload, tx.sender),
                tokens.balance_key(tx.payload, tx.to))
    if tx.kind == TOKEN_CREATE:
        return (tx.sender, tokens.token_key(tokens.token_id(tx.sender, tx.nonce)))
    # The three below read and write the record of the token itself (supply, open).
    if tx.kind == TOKEN_MINT:
        return (tx.sender, tokens.token_key(tx.payload), tokens.balance_key(tx.payload, tx.to))
    if tx.kind == TOKEN_BURN:
        return (tx.sender, tokens.token_key(tx.payload), tokens.balance_key(tx.payload, tx.sender))
    if tx.kind == TOKEN_CLOSE:
        return (tx.sender, tokens.token_key(tx.payload))
    if tx.kind == COLLECTION_CREATE:
        return (tx.sender, nfts.collection_key(nfts.collection_id(tx.sender, tx.nonce)))
    # A new piece takes the next number of its collection: two additions to the same
    # collection never share a wave, and the record of the collection stands for the
    # piece whose number is not known before the one ahead has run.
    if tx.kind in (NFT_MINT, COLLECTION_CLOSE):
        return (tx.sender, nfts.collection_key(tx.payload[:32]))
    # Giving or destroying a piece waits for the collection too: the piece may have
    # been added earlier in the same block.
    if tx.kind in (NFT_TRANSFER, NFT_BURN):
        return (tx.sender, nfts.collection_key(tx.payload[:32]), tx.payload)
    if tx.kind in CONTRACT_KINDS:
        return (tx.sender, BARRIER)
    return (tx.sender,)


def schedule_waves(txs, shard_count: int = 1, shard_id: int = 0) -> list[list[Transaction]]:
    last_wave: dict[bytes, int] = {}
    waves: list[list[Transaction]] = []
    barrier = -1                      # the wave of the last contract transaction
    for tx in txs:
        keys = touched(tx, shard_count, shard_id)
        wave = 1 + max(barrier, *(last_wave.get(k, -1) for k in keys))
        if BARRIER in keys:
            wave = len(waves)         # alone in its wave, after everything so far
            barrier = wave
        if wave == len(waves):
            waves.append([])
        waves[wave].append(tx)
        for k in keys:
            last_wave[k] = wave
    return waves


def apply_waves(state: State, txs, base_fee: int, height: int) -> int:
    fees = 0
    for wave in schedule_waves(txs, state.params.shard_count, state.shard_id):
        for tx in wave:
            fees += apply_tx(state, tx, base_fee, height)
    return fees


def parallelism(txs, shard_count: int = 1, shard_id: int = 0) -> float:
    """Average number of transactions that could run at the same time."""
    waves = schedule_waves(txs, shard_count, shard_id)
    return len(txs) / len(waves) if waves else 0.0
