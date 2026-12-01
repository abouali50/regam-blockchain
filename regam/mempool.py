"""Pending transactions.

The fee is fixed, so there is no auction: transactions leave in arrival order,
each sender's in nonce order. Designed against spam: cheap checks run before the
signature check, the costly puzzle check of a mining ticket runs last, every
sender has a bounded queue and the pool has a bounded size.
"""
from __future__ import annotations

import heapq

from . import polw
from .shard import shard_of
from .transaction import STAKE, TICKET, TRANSFER, UNSTAKE, Transaction, TxError


class MempoolError(Exception):
    pass


class Mempool:
    def __init__(self, chain, max_size: int = 100_000, max_per_sender: int = 64) -> None:
        self.chain = chain
        self.max_size = max_size
        self.max_per_sender = max_per_sender
        self.by_sender: dict[bytes, dict[int, tuple[int, Transaction]]] = {}
        self.size = 0
        self.tickets: dict[bytes, int] = {}      # sender -> nonce of its pending ticket
        self._strikes: set[bytes] = set()        # senders of a bad ticket this epoch
        self._epoch = -1
        self._seq = 0

    def __len__(self) -> int:
        return self.size

    def pending_nonce(self, sender: bytes) -> int:
        """Nonce the sender's next transaction should use."""
        nonce = self.chain.state.committed(sender).nonce
        queue = self.by_sender.get(sender, ())
        while nonce in queue:
            nonce += 1
        return nonce

    def _roll_epoch(self, epoch: int) -> None:
        if epoch == self._epoch:
            return
        self._epoch = epoch
        self._strikes.clear()
        for sender, nonce in list(self.tickets.items()):   # tickets of the epoch that ended
            self._remove(sender, nonce)

    def _remove(self, sender: bytes, nonce: int) -> None:
        queue = self.by_sender.get(sender)
        if queue and nonce in queue:
            if queue[nonce][1].kind == TICKET:
                self.tickets.pop(sender, None)
            del queue[nonce]
            self.size -= 1
            if not queue:
                del self.by_sender[sender]

    def add(self, tx: Transaction) -> None:
        chain = self.chain
        p = chain.params
        try:
            tx.check_static(p)
        except TxError as e:
            raise MempoolError(str(e)) from e
        if tx.chain_id != p.chain_id:
            raise MempoolError("wrong chain id")
        sender = tx.sender
        if p.shard_count > 1 and shard_of(sender, p.shard_count) != chain.shard_id:
            raise MempoolError("the sender's account lives on another shard")
        acc = chain.state.committed(sender)
        if tx.nonce < acc.nonce:
            raise MempoolError("nonce already used")
        if tx.nonce >= acc.nonce + self.max_per_sender:
            raise MempoolError("nonce too far ahead")
        if tx.fee < chain.next_base_fee():
            raise MempoolError("fee below the current fee")
        height = chain.height + 1
        need = tx.fee + (tx.amount if tx.kind in (TRANSFER, STAKE) else 0)
        if acc.spendable(height) < need:
            raise MempoolError("insufficient balance")
        if tx.kind == UNSTAKE and acc.stake < tx.amount:
            raise MempoolError("insufficient deposit")
        seed = b""
        if tx.kind == TICKET:
            epoch, seed = chain.mining_info()
            self._roll_epoch(epoch)
            if tx.ticket_epoch != epoch:
                raise MempoolError("ticket for another epoch")
            if acc.jailed or acc.stake < p.min_deposit:
                raise MempoolError("mining requires the minimum deposit")
            if acc.ticket_epoch == epoch or sender in self.tickets:
                raise MempoolError("this identity already has a ticket for the epoch")
            if sender in self._strikes:
                raise MempoolError("an invalid ticket was already sent for this epoch")
        queue = self.by_sender.get(sender)
        old = queue.get(tx.nonce) if queue else None
        if old is not None:
            if old[1].hash == tx.hash:
                raise MempoolError("already known")
            if tx.fee <= old[1].fee:
                raise MempoolError("a transaction with this nonce is already pending; "
                                   "a replacement must accept a higher fee")
        if not chain.verify_tx_sig(tx):
            raise MempoolError("invalid signature")
        if tx.kind == TICKET and not polw.verify(p, seed, tx.sender_pub, tx.puzzle_nonce):
            self._strikes.add(sender)         # one costly check per identity and per epoch
            raise MempoolError("the ticket does not solve the puzzle")
        if old is None:
            if self.size >= self.max_size:
                raise MempoolError("mempool full")
            self.size += 1
            self._seq += 1
            seq = self._seq
        else:
            seq = old[0]                      # a replacement keeps its place in the queue
            if old[1].kind == TICKET:
                self.tickets.pop(sender, None)
        if queue is None:
            queue = self.by_sender[sender] = {}
        queue[tx.nonce] = (seq, tx)
        if tx.kind == TICKET:
            self.tickets[sender] = tx.nonce

    def select(self, base_fee: int, limit: int, max_tickets: int | None = None) -> list[Transaction]:
        """First come, first served, keeping each sender's transactions in nonce order."""
        state = self.chain.state
        heap = []
        for sender, queue in self.by_sender.items():
            entry = queue.get(state.committed(sender).nonce)
            if entry is not None:
                heap.append((entry[0], entry[1].hash, entry[1]))
        heapq.heapify(heap)
        out: list[Transaction] = []
        tickets = 0
        while heap and len(out) < limit:
            tx = heapq.heappop(heap)[2]
            if tx.fee < base_fee:
                continue                      # waits until the congestion surcharge falls
            if tx.kind == TICKET:
                if max_tickets is not None and tickets >= max_tickets:
                    continue                  # next block
                tickets += 1
            out.append(tx)
            entry = self.by_sender[tx.sender].get(tx.nonce + 1)
            if entry is not None:
                heapq.heappush(heap, (entry[0], entry[1].hash, entry[1]))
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
                self._remove(sender, n)
        self._roll_epoch(self.chain.mining_info()[0])
