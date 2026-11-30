"""Pending transactions.

Designed against spam: cheap checks run before the signature check, every
sender has a bounded queue, the pool has a bounded size and evicts the
lowest-paying transaction when full.
"""
from __future__ import annotations

import heapq

from .transaction import UNSTAKE, Transaction, TxError


class MempoolError(Exception):
    pass


class Mempool:
    def __init__(self, chain, max_size: int = 100_000, max_per_sender: int = 64) -> None:
        self.chain = chain
        self.max_size = max_size
        self.max_per_sender = max_per_sender
        self.by_sender: dict[bytes, dict[int, Transaction]] = {}
        self.size = 0

    def __len__(self) -> int:
        return self.size

    def add(self, tx: Transaction) -> None:
        chain = self.chain
        try:
            tx.check_static(chain.params)
        except TxError as e:
            raise MempoolError(str(e)) from e
        if tx.chain_id != chain.params.chain_id:
            raise MempoolError("wrong chain id")
        sender = tx.sender
        acc = chain.state.committed(sender)
        if tx.nonce < acc.nonce:
            raise MempoolError("nonce already used")
        if tx.nonce >= acc.nonce + self.max_per_sender:
            raise MempoolError("nonce too far ahead")
        if tx.max_fee < chain.next_base_fee():
            raise MempoolError("max_fee below the current base fee")
        if acc.balance < tx.max_fee + (0 if tx.kind == UNSTAKE else tx.amount):
            raise MempoolError("insufficient balance")
        queue = self.by_sender.get(sender)
        old = queue.get(tx.nonce) if queue else None
        if old is not None:
            if old.hash == tx.hash:
                raise MempoolError("already known")
            if tx.tip <= old.tip or tx.tip * 10 < old.tip * 11:
                raise MempoolError("replacement needs a tip at least 10% higher")
        if not chain.verify_tx_sig(tx):
            raise MempoolError("invalid signature")
        if old is None:
            if self.size >= self.max_size:
                self._evict_cheaper_than(tx.tip)
            self.size += 1
        if queue is None:
            queue = self.by_sender[sender] = {}
        queue[tx.nonce] = tx

    def _evict_cheaper_than(self, tip: int) -> None:
        victim = None
        for sender, queue in self.by_sender.items():
            last = queue[max(queue)]   # only a sender's last tx can go without leaving a gap
            if victim is None or last.tip < victim.tip:
                victim = last
        if victim is None or victim.tip >= tip:
            raise MempoolError("mempool full")
        queue = self.by_sender[victim.sender]
        del queue[victim.nonce]
        if not queue:
            del self.by_sender[victim.sender]
        self.size -= 1

    def select(self, base_fee: int, limit: int) -> list[Transaction]:
        """Highest tip first, while keeping each sender's transactions in nonce order."""
        state = self.chain.state

        def entry(tx):
            return (-min(tx.tip, tx.max_fee - base_fee), tx.hash, tx)

        heap = []
        for sender, queue in self.by_sender.items():
            tx = queue.get(state.committed(sender).nonce)
            if tx is not None and tx.max_fee >= base_fee:
                heap.append(entry(tx))
        heapq.heapify(heap)
        out: list[Transaction] = []
        while heap and len(out) < limit:
            tx = heapq.heappop(heap)[2]
            out.append(tx)
            nxt = self.by_sender[tx.sender].get(tx.nonce + 1)
            if nxt is not None and nxt.max_fee >= base_fee:
                heapq.heappush(heap, entry(nxt))
        return out

    def prune(self, senders) -> None:
        """Drop transactions made obsolete by a committed block."""
        state = self.chain.state
        for sender in set(senders):
            queue = self.by_sender.get(sender)
            if not queue:
                continue
            nonce = state.committed(sender).nonce
            for n in [n for n in queue if n < nonce]:
                del queue[n]
                self.size -= 1
            if not queue:
                del self.by_sender[sender]
