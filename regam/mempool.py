"""Pending transactions.

The fee is fixed, so there is no auction: transactions leave in arrival order,
each sender's in nonce order. Designed against spam: cheap checks run before the
signature check, the costly puzzle check of a mining ticket runs last, every
sender has a bounded queue and the pool has a bounded size.
"""
from __future__ import annotations

import heapq

from . import beacon, polw
from .shard import shard_of
from .state import check_ticket2, mandate_backing
from .upgrades import MANDATE_LOCK
from . import nfts, tokens
from .rsvm import contracts as rsvm
from .transaction import (CALL_KINDS, CALL_NFT_HEAD, COLLECTION_CLOSE, COLLECTION_CREATE, CONTRACT_CALL_NFT,
                          CONTRACT_CALL_TOKEN,
                          CONTRACT_DEPLOY,
                          CONTRACT_KINDS, NFT_BURN, NFT_KINDS,
                          NFT_MINT, NFT_TRANSFER, STAKE, TICKET, TOKEN_BURN, TOKEN_CLOSE, TOKEN_CREATE,
                          TOKEN_KINDS, TOKEN_MINT, TOKEN_TRANSFER, TRANSFER, UNSTAKE,
                          Transaction, TxError)
from .upgrades import CALL_TOKENS, CONTRACTS, POLW2, TOKENS


class MempoolError(Exception):
    pass


# A transaction whose nonce leaves a gap cannot be included until the gap is
# filled. A few are accepted (gossip may deliver a burst out of order), but they
# expire, so that funded accounts cannot fill the pool with transactions that
# never run and turn honest payments away (security review, December 2026, point 7).
MAX_NONCE_GAP = 16
GAP_EXPIRY_BLOCKS = 150          # five minutes


class Mempool:
    def __init__(self, chain, max_size: int = 20_000, max_per_sender: int = 64) -> None:
        self.chain = chain
        self.max_size = max_size
        self.max_per_sender = max_per_sender
        self.by_sender: dict[bytes, dict[int, tuple[int, Transaction]]] = {}
        self.size = 0
        self.tickets: dict[bytes, int] = {}      # sender -> nonce of its pending ticket
        self._strikes: set[bytes] = set()        # senders of a bad ticket this epoch
        self._epoch = -1
        self._seq = 0
        self._born: dict[tuple[bytes, int], int] = {}   # (sender, nonce) -> height it arrived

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
            self._born.pop((sender, nonce), None)
            self.size -= 1
            if not queue:
                del self.by_sender[sender]

    def add(self, tx: Transaction) -> None:
        chain = self.chain
        p = chain.params
        try:
            tx.check_static(p, chain.state.rule(TOKENS, chain.height + 1),
                            chain.state.rule(CONTRACTS, chain.height + 1),
                            chain.state.rule(POLW2, chain.height + 1),
                            chain.state.rule(CALL_TOKENS, chain.height + 1),
                            chain.state.nft_calls(chain.height + 1))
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
        if tx.nonce >= acc.nonce + self.max_per_sender or \
                tx.nonce > self.pending_nonce(sender) + MAX_NONCE_GAP:
            raise MempoolError("nonce too far ahead")
        if tx.fee < chain.next_base_fee():
            raise MempoolError("fee below the current fee")
        height = chain.height + 1
        # Everything this sender has pending, in any order of arrival, must fit in
        # what it holds: the queue stays executable from the first nonce to the last
        # (reviews of 8 December 2026, point 7). A replacement takes its old place.
        others = [t for n, (_, t) in self.by_sender.get(sender, {}).items() if n != tx.nonce]
        created = chain.state.create_fee(height)
        if acc.spendable(height) < _cost(tx, created) + sum(_cost(t, created) for t in others):
            raise MempoolError("insufficient balance")
        if tx.kind in TOKEN_KINDS and tx.kind != TOKEN_CREATE:
            token = tokens.get_token(chain.state, tx.payload, committed=True)
            if token is None:
                raise MempoolError("unknown token")
            if tx.kind in (TOKEN_MINT, TOKEN_CLOSE):
                if token.creator != sender:
                    raise MempoolError("only the creator of a token may issue it or close its issue")
                # A closing that waits counts as done, and the issues that wait count
                # in the supply: what enters the queue can run, first nonce to last.
                same = [t for t in others if t.payload == tx.payload]
                if not token.open or any(t.kind == TOKEN_CLOSE for t in same):
                    raise MempoolError("the issue of this token is closed")
                queued = sum(t.amount for t in same if t.kind == TOKEN_MINT)
                if token.supply + queued + tx.amount > tokens.MAX_SUPPLY:
                    raise MempoolError("the token would exceed the largest supply")
            else:
                # Same rule for a token: all that is pending for it, sent, destroyed
                # or joined to a contract call, must fit in what is held.
                queued = sum(_token_spent(t, tx.payload) for t in others)
                if tokens.balance_of(chain.state, tx.payload, sender,
                                     committed=True) < tx.amount + queued:
                    raise MempoolError("insufficient token balance")
        if tx.kind in NFT_KINDS and tx.kind != COLLECTION_CREATE:
            self._check_piece(tx, sender, others)
        if tx.kind in CONTRACT_KINDS:
            # What apply_tx would refuse for sure is refused now, so a transaction
            # that can never run does not sit in the queue: a call to an address
            # without a contract (as of the last final block), or a fee that does
            # not even buy the gas the transaction needs before its first instruction.
            if tx.kind in CALL_KINDS and \
                    chain.state.committed_record(rsvm.code_key(tx.to)) is None:
                raise MempoolError("no contract at this address")
            if tx.kind == CONTRACT_DEPLOY:
                runtime = rsvm.parse_deploy(tx.payload)[1]
                needed = rsvm.intrinsic_gas(tx.payload, True, len(runtime))
            else:
                needed = rsvm.intrinsic_gas(tx.payload, False,
                                            joins_tokens=tx.kind == CONTRACT_CALL_TOKEN,
                                            joins_piece=tx.kind == CONTRACT_CALL_NFT)
            if rsvm.gas_limit_of(tx.fee, chain.next_base_fee()) < needed:
                raise MempoolError("the fee does not cover the gas of the transaction")
            if tx.kind == CONTRACT_CALL_TOKEN:
                # The tokens joined to the call are spent like a transfer: with all
                # that already waits for this token, they must fit in what is held.
                tid = tx.call_token
                if tokens.get_token(chain.state, tid, committed=True) is None:
                    raise MempoolError("unknown token")
                queued = sum(_token_spent(t, tid) for t in others)
                if tokens.balance_of(chain.state, tid, sender,
                                     committed=True) < tx.call_token_amount + queued:
                    raise MempoolError("insufficient token balance")
            if tx.kind == CONTRACT_CALL_NFT:
                # The piece joined to the call is given like any piece: its sender
                # owns it, and nothing waiting already gives, destroys or joins it.
                pid = tx.payload[:CALL_NFT_HEAD]
                piece = nfts.get_piece(chain.state, tx.call_piece, tx.call_piece_number,
                                       committed=True)
                if piece is None:
                    raise MempoolError("unknown piece")
                if piece.owner != sender:
                    raise MempoolError("only the owner of a piece may join it to a call")
                if any(_piece_given(t) == pid for t in others):
                    raise MempoolError("this piece is already being given or destroyed")
        if tx.kind == UNSTAKE and \
                acc.stake < tx.amount + sum(t.amount for t in others if t.kind == UNSTAKE):
            raise MempoolError("insufficient deposit")
        if tx.kind == UNSTAKE:
            if acc.stake < tx.amount:
                raise MempoolError("insufficient deposit")
            st = chain.state
            if st.rule(MANDATE_LOCK, height):
                s = st.committed_scalars()
                queued = sum(t.amount for n, (_, t) in self.by_sender.get(sender, {}).items()
                             if t.kind == UNSTAKE and n != tx.nonce)
                if acc.stake - tx.amount - queued < mandate_backing(
                        s["committee"], s["committee_votes"], sender, p):
                    raise MempoolError("this deposit backs the votes of a committee member: "
                                       "it can be withdrawn once the member leaves the committee")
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
        if tx.kind == TICKET and chain.puzzle_version() == 2:
            # Equihash and the hash onion: a few microseconds, nothing to strike.
            try:
                check_ticket2(chain.state, tx, sender, tx.ticket_epoch,
                              chain.state.committed_record(beacon.onion_key(sender)), seed)
            except TxError as e:
                raise MempoolError(str(e)) from e
        elif tx.kind == TICKET and not polw.verify(p, seed, tx.sender_pub, tx.puzzle_nonce):
            self._strikes.add(sender)         # one costly check per identity and per epoch
            raise MempoolError("the ticket does not solve the puzzle")
        if old is None:
            if self.size >= self.max_size and not self._evict_stuck():
                raise MempoolError("mempool full")
            self.size += 1
            self._seq += 1
            seq = self._seq
        else:
            seq = old[0]                      # a replacement keeps its place in the queue
            if old[1].kind == TICKET:
                self.tickets.pop(sender, None)
        queue = self.by_sender.get(sender)   # an eviction may have just emptied it
        if queue is None:
            queue = self.by_sender[sender] = {}
        queue[tx.nonce] = (seq, tx)
        self._born[(sender, tx.nonce)] = height
        if tx.kind == TICKET:
            self.tickets[sender] = tx.nonce

    def _check_piece(self, tx: Transaction, sender: bytes, others: list) -> None:
        """What a block would refuse for a collection or a piece, seen from the last
        final block and from what this sender already has waiting."""
        state = self.chain.state
        cid = tx.payload[:32]
        collection = nfts.get_collection(state, cid, committed=True)
        if collection is None:
            raise MempoolError("unknown collection")
        if tx.kind in (NFT_MINT, COLLECTION_CLOSE):
            if collection.creator != sender:
                raise MempoolError("only the creator of a collection may add a piece or close it")
            if not collection.open or any(
                    t.kind == COLLECTION_CLOSE and t.payload == cid for t in others):
                raise MempoolError("this collection is closed")
            return
        number = int.from_bytes(tx.payload[32:], "big")
        piece = nfts.get_piece(state, cid, number, committed=True)
        if piece is None:
            raise MempoolError("unknown piece")
        if piece.owner != sender:
            raise MempoolError("only the owner of a piece may give it or destroy it")
        if any(_piece_given(t) == tx.payload for t in others):
            raise MempoolError("this piece is already being given or destroyed")

    def _piece_lost(self, tx: Transaction, sender: bytes) -> bool:
        """Does this pending transaction give, destroy or join a piece that, as of the
        last final block, no longer exists or is no longer its sender's?"""
        pid = _piece_given(tx)
        if pid is None or len(pid) != CALL_NFT_HEAD:
            return False
        piece = nfts.get_piece(self.chain.state, pid[:32], int.from_bytes(pid[32:], "big"),
                               committed=True)
        return piece is None or piece.owner != sender

    def _stuck(self, sender: bytes, queue: dict) -> list[int]:
        """Nonces of `sender` that wait behind a missing one."""
        ready = self.chain.state.committed(sender).nonce
        while ready in queue:
            ready += 1
        return [n for n in queue if n > ready]

    def _evict_stuck(self) -> bool:
        """Full pool: make room by dropping the newest transaction that cannot run
        before a missing nonce arrives. False if every pending one can run."""
        newest = None
        for sender, queue in self.by_sender.items():
            for n in self._stuck(sender, queue):
                seq = queue[n][0]
                if newest is None or seq > newest[0]:
                    newest = (seq, sender, n)
        if newest is None:
            return False
        self._remove(newest[1], newest[2])
        return True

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
        """Drop transactions made obsolete by a committed block, and those stuck
        behind a missing nonce for too long."""
        state = self.chain.state
        for sender in set(senders):
            queue = self.by_sender.get(sender)
            if not queue:
                continue
            nonce = state.committed(sender).nonce
            for n in [n for n in queue if n < nonce]:
                self._remove(sender, n)
            # A piece that left its owner with this block (given, destroyed, joined to a
            # call) may still be named by another transaction of the same owner, taken
            # by this node before it knew. No block will ever carry it: left here, it
            # would hold the owner's next nonce for nothing, and everything the owner
            # sends after it would wait behind it (review of 22 December 2026).
            for n in [n for n, (_, tx) in queue.items() if self._piece_lost(tx, sender)]:
                self._remove(sender, n)
        horizon = self.chain.height - GAP_EXPIRY_BLOCKS
        if horizon > 0 and self._born:
            for sender, queue in list(self.by_sender.items()):
                for n in [n for n in self._stuck(sender, queue)
                          if self._born.get((sender, n), horizon) < horizon]:
                    self._remove(sender, n)
        self._roll_epoch(self.chain.mining_info()[0])


def _token_spent(tx: Transaction, tid: bytes) -> int:
    """Units of the token `tid` that a pending transaction takes from its sender:
    sent, destroyed, or joined to a contract call."""
    if tx.kind in (TOKEN_TRANSFER, TOKEN_BURN):
        return tx.amount if tx.payload == tid else 0
    if tx.kind == CONTRACT_CALL_TOKEN:
        return tx.call_token_amount if tx.call_token == tid else 0
    return 0


def _piece_given(tx: Transaction) -> bytes | None:
    """The piece (collection id | number) a pending transaction takes from its sender:
    given, destroyed, or joined to a contract call. None for any other transaction."""
    if tx.kind in (NFT_TRANSFER, NFT_BURN):
        return tx.payload
    if tx.kind == CONTRACT_CALL_NFT:
        return tx.payload[:CALL_NFT_HEAD]
    return None


def _cost(tx: Transaction, created: int) -> int:
    """The most a transaction can take from the spendable balance; `created` is the
    creation fee of the next block (State.create_fee)."""
    if tx.kind in (TOKEN_CREATE, COLLECTION_CREATE):
        return tx.fee + created
    # A contract transaction may spend its whole fee (block fee plus all its gas)
    # and sends its amount along.
    return tx.fee + (tx.amount if tx.kind in (TRANSFER, STAKE) or tx.kind in CONTRACT_KINDS else 0)
