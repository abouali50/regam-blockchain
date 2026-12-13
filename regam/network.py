"""In-process network of nodes, used by the tests, the demo and the benchmark.

It delivers proposals and votes between nodes instantly and lets a test take
nodes offline or lose messages. A real deployment replaces this file with a
peer-to-peer transport; the Node logic stays the same.
"""
from __future__ import annotations

import time

from . import polw
from .block import Commit, Vote
from .chain import Genesis
from .config import Params
from .consensus import quorum, select_proposer
from .crypto import KeyPair
from .mempool import MempoolError
from .node import Node
from .transaction import ticket


class NoQuorum(Exception):
    pass


class LocalNetwork:
    def __init__(self, nodes: list[Node]) -> None:
        self.nodes = nodes
        self._by_addr = {n.address: n for n in nodes if n.address is not None}
        self._next_round: dict[int, int] = {}   # a height that failed resumes at a later round

    @classmethod
    def create(cls, stakes: list[int], balances: dict[bytes, int],
               params: Params | None = None, observers: int = 0,
               timestamp_ms: int = 1_700_000_000_000, liquid: int = 0):
        """Build a network with one validator per deposit; each validator also gets
        `liquid` spendable coins (to pay its ticket fees). Returns (network, keys, genesis)."""
        params = params or Params()
        keys = [KeyPair.generate() for _ in stakes]
        balances = dict(balances)
        if liquid:
            for k in keys:
                balances[k.address] = balances.get(k.address, 0) + liquid
        genesis = Genesis(params, timestamp_ms, balances,
                          [(k.public, s) for k, s in zip(keys, stakes)])
        nodes = [Node(genesis, k, name=f"validator-{i + 1}") for i, k in enumerate(keys)]
        nodes += [Node(genesis, name=f"observer-{i + 1}") for i in range(observers)]
        return cls(nodes), keys, genesis

    def add_node(self, node: Node) -> None:
        """Attach one more node (an observer, or a future validator with its own key)."""
        self.nodes.append(node)
        if node.address is not None:
            self._by_addr[node.address] = node

    def next_proposer(self) -> Node:
        """The node that proposes the next block (round 0): a test that puts
        transactions in one mempool and wants them in the very next block uses this
        one, instead of waiting for node 0 to be drawn (second review, December 2026)."""
        best = max(self.nodes, key=lambda n: n.chain.height)
        chain = best.chain
        height = chain.height + 1
        round_ = self._next_round.get(height, 0)
        return self._by_addr[select_proposer(chain.validators, chain.tip_hash, height, round_)]

    def submit(self, tx, offline=()) -> int:
        """Gossip a transaction. Returns how many nodes accepted it."""
        accepted = 0
        for node in self.nodes:
            if node in offline:
                continue
            try:
                node.submit_tx(tx)
                accepted += 1
            except MempoolError:
                pass
        return accepted

    def submit_many(self, txs, offline=()) -> None:
        for node in self.nodes:
            if node not in offline:
                node.submit_many(txs)

    def mine(self, extra_keys=(), offline=()) -> int:
        """Solve and submit this epoch's ticket for every online node identity
        (candidates for the committee) and for `extra_keys` (light miners, who
        only earn their share of the pool). Returns how many tickets were accepted."""
        ref = next(n for n in self.nodes if n not in offline)
        chain, p = ref.chain, ref.chain.params
        epoch, seed = chain.mining_info()
        keys = [n.kp for n in self.nodes if n.kp is not None and n not in offline]
        sent = 0
        for kp in keys + list(extra_keys):
            is_node = kp in keys
            acc = chain.state.committed(kp.address)
            if acc.jailed or acc.stake < p.min_deposit or acc.ticket_epoch == epoch:
                continue
            if kp.address in ref.mempool.tickets:
                continue
            proof = polw.make_proof(p, chain.puzzle_version(), seed, kp, epoch,
                                    chain.onion_of(kp.address))
            tx = ticket(kp, epoch, proof,
                        ref.mempool.pending_nonce(kp.address),
                        p.base_fee * p.max_fee_multiplier, p.chain_id, candidate=is_node)
            sent += bool(self.submit(tx, offline))
        return sent

    def broadcast_vote(self, vote: Vote, offline=()) -> None:
        for node in self.nodes:
            if node not in offline:
                node.observe_vote(vote)

    def step(self, offline=(), now_ms: int | None = None, max_rounds: int = 8,
             lose_precommits_in_rounds=()):
        """Run consensus for one height. Returns (block, commit)."""
        online = [n for n in self.nodes if n not in offline]
        best = max(online, key=lambda n: n.chain.height)
        for node in online:
            node.sync_from(best)
        chain = best.chain
        height = chain.height + 1
        validators = chain.validators
        need = quorum(sum(validators.values()))
        if now_ms is None:   # simulated clock: blocks follow each other without waiting
            now_ms = max(int(time.time() * 1000),
                         chain.tip.timestamp_ms + chain.params.block_time_ms)

        def gather(make_vote):
            votes = []
            for node in online:
                vote = make_vote(node)
                if vote is not None:
                    votes.append(vote)
                    self.broadcast_vote(vote, offline)
            return votes

        def stake_for(votes, block_hash):
            return sum(validators[v.validator] for v in votes if v.block_hash == block_hash)

        first = self._next_round.get(height, 0)
        self._next_round[height] = first + max_rounds
        for round_ in range(first, first + max_rounds):
            proposer = self._by_addr.get(select_proposer(validators, chain.tip_hash, height, round_))
            if proposer is None or proposer in offline:
                continue   # proposer timed out: next round, next proposer
            proposal = proposer.propose(round_, now_ms)
            if proposal is None:
                continue   # it already proposed for this round before a restart
            block = proposal.block
            prevotes = gather(lambda n: n.on_proposal(proposal, now_ms))
            polka = [v for v in prevotes if v.block_hash == block.hash]
            if stake_for(polka, block.hash) < need:
                continue
            precommits = gather(lambda n: n.on_polka(block, round_, polka))
            if round_ in lose_precommits_in_rounds:
                continue
            good = [v for v in precommits if v.block_hash == block.hash]
            if stake_for(good, block.hash) < need:
                continue
            commit = Commit(height, round_, block.hash, tuple(good))
            for node in online:
                node.on_commit(block, commit)
            self._next_round.pop(height, None)
            return block, commit
        raise NoQuorum(f"height {height}: no 2/3 quorum after {max_rounds} rounds")
