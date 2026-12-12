"""Local simulator of a REGAM network cut into several shards.

Everything runs in one process, like LocalNetwork: one group of validators per
shard, each group running the real consensus on its own chain, and a relay that
carries the receipts of cross-shard transfers from one shard to another.

What is simulated, and what a real sharded network still needs:

  - the BEACON below stands for the coordination chain that tells every shard
    which blocks of the other shards are final. Here it is one object shared by
    all the nodes; it only accepts a block that comes with its finality
    certificate, but it is told each shard's committee by the simulator;
  - the RELAY is a function call; on a real network the receipts travel over
    the encrypted peer-to-peer protocol;
  - validators belong to the shard where their own account lives. A real
    network must shuffle them between shards at random, or an attacker could
    gather his identities on a single shard.

The rules that protect the money are the real ones and are enforced by every
validator: a receipt is only credited with the proof that a final block of its
source shard contains it, once, and in order.
"""
from __future__ import annotations

import random
import time
from dataclasses import replace

from .chain import Genesis
from .config import UNIT, Params
from .consensus import verify_commit
from .crypto import KeyPair
from .mempool import MempoolError
from .network import LocalNetwork
from .node import Node
from .shard import CrossShard, shard_of
from .transaction import transfer


class Beacon(CrossShard):
    """Simulated coordination chain: remembers, for every final block of every
    shard, the root of the receipts that block sent to the other shards."""

    def __init__(self) -> None:
        self._roots: dict[tuple[int, int], bytes] = {}

    def record(self, header, commit, validators: dict, pubkeys: dict) -> None:
        """Accept a block only with the finality certificate of its shard's committee."""
        verify_commit(commit, header.hash, header.height, header.chain_id, header.shard_id,
                      validators, pubkeys)
        self._roots[(header.shard_id, header.height)] = header.receipt_root

    def receipt_root(self, shard: int, height: int) -> bytes | None:
        return self._roots.get((shard, height))


def keys_on_shard(shard: int, count: int, shard_count: int) -> list:
    """Fresh identities whose account lives on `shard`."""
    out = []
    while len(out) < count:
        kp = KeyPair.generate()
        if shard_of(kp.address, shard_count) == shard:
            out.append(kp)
    return out


class ShardedNetwork:
    def __init__(self, shards: list, beacon: Beacon, genesis: Genesis, keys: list) -> None:
        self.shards = shards          # one LocalNetwork per shard
        self.beacon = beacon
        self.genesis = genesis
        self.keys = keys              # validator keys, per shard
        self.params = genesis.params
        self.tick = 0

    @classmethod
    def create(cls, shard_count: int, validators_per_shard: int, balances: dict,
               params: Params | None = None, deposit: int | None = None, liquid: int = 0,
               timestamp_ms: int = 1_700_000_000_000) -> "ShardedNetwork":
        """One genesis for the whole network; every shard starts with the accounts
        and the validators that live on it."""
        params = replace(params or Params(), shard_count=shard_count)
        deposit = params.min_deposit if deposit is None else deposit
        keys = [keys_on_shard(s, validators_per_shard, shard_count) for s in range(shard_count)]
        balances = dict(balances)
        if liquid:
            for group in keys:
                for k in group:
                    balances[k.address] = balances.get(k.address, 0) + liquid
        genesis = Genesis(params, timestamp_ms, balances,
                          [(k.public, deposit) for group in keys for k in group])
        beacon = Beacon()
        shards = []
        for s, group in enumerate(keys):
            nodes = [Node(genesis, k, name=f"shard{s + 1}-validator{i + 1}", shard_id=s,
                          cross=beacon) for i, k in enumerate(group)]
            shards.append(LocalNetwork(nodes))
        return cls(shards, beacon, genesis, keys)

    # ------------------------------------------------------------------- access
    def home(self, address: bytes) -> int:
        return shard_of(address, self.params.shard_count)

    def chain(self, shard: int):
        return max(self.shards[shard].nodes, key=lambda n: n.chain.height).chain

    def account(self, address: bytes):
        return self.chain(self.home(address)).state.committed(address)

    def submit(self, tx) -> int:
        """Send a transaction to the shard where its sender lives."""
        return self.shards[self.home(tx.sender)].submit(tx)

    def submit_many(self, txs) -> None:
        groups: dict[int, list] = {}
        for tx in txs:
            groups.setdefault(self.home(tx.sender), []).append(tx)
        for s, group in groups.items():
            self.shards[s].submit_many(group)

    # ------------------------------------------------------------------- blocks
    def step_shard(self, shard: int):
        """One block on one shard, reported to the beacon with its certificate."""
        chain = self.chain(shard)
        validators, pubkeys = dict(chain.validators), dict(chain.pubkeys)
        block, commit = self.shards[shard].step()
        self.beacon.record(block.header, commit, validators, pubkeys)
        return block, commit

    def deliver(self, receipts) -> None:
        """Hand proven receipts to every node of their destination shard."""
        for inb in receipts:
            for node in self.shards[inb.receipt.dest].nodes:
                node.submit_inbound(inb)

    def step(self) -> list:
        """One block on every shard; then the receipts these blocks emitted are
        relayed, so a destination shard can credit them in its next block."""
        self.tick += 1
        results = [self.step_shard(s) for s in range(len(self.shards))]
        for s, (block, _) in enumerate(results):
            self.deliver(self.chain(s).outgoing_receipts(block.header.height))
        return results

    def settle(self, max_ticks: int = 50) -> int:
        """Run blocks until no transaction waits and no receipt is on its way."""
        ticks = 0
        while self.busy():
            if ticks >= max_ticks:
                raise RuntimeError("the shards did not settle")
            self.step()
            ticks += 1
        return ticks

    def busy(self) -> bool:
        return self.in_flight() > 0 or any(len(n.mempool) for net in self.shards
                                           for n in net.nodes)

    # -------------------------------------------------------------------- audit
    def in_flight(self) -> int:
        """Coins that left a shard and are not credited on another one yet."""
        states = [self.chain(s).state for s in range(len(self.shards))]
        return sum(st.exported for st in states) - sum(st.imported for st in states)

    def audit(self) -> dict:
        """Check, across all shards, that no coin was created, lost or credited twice."""
        chains = [self.chain(s) for s in range(len(self.shards))]
        states = [c.state for c in chains]
        g = self.genesis
        founded = sum(g.balances.values()) + sum(d for _, d in g.validators)
        supply = sum(st.total_supply for st in states)
        minted = sum(st.minted for st in states)
        burned = sum(st.burned for st in states)
        in_flight = self.in_flight()
        # Counted a second way: the receipts whose number the destination has not reached.
        waiting = sum(r.amount for c in chains for receipts in c.outgoing.values()
                      for r in receipts if r.seq >= states[r.dest].inbox[r.source])
        ordered = all(states[d].inbox[s] <= states[s].outbox[d]
                      for s in range(len(states)) for d in range(len(states)))
        return {
            "founded": founded, "supply": supply, "minted": minted, "burned": burned,
            "in_flight": in_flight,
            "supply_conserved": supply + in_flight == founded + minted - burned,
            "receipts_exact": waiting == in_flight and ordered,
            "shards_balanced": all(st.check_supply() for st in states),
            "nodes_agree": all(len({n.chain.state.root() for n in net.nodes}) == 1
                               for net in self.shards),
        }


# ---------------------------------------------------------------------- load test

def run_load(shard_count: int, validators: int, n_txs: int, cross_percent: float,
             block_size: int, seed: int = 1, per_sender: int = 10) -> dict:
    """Push `n_txs` signed transfers through a network of `shard_count` shards,
    `cross_percent` of them towards an account of another shard, and time each
    shard separately (they all share this one process)."""
    rng = random.Random(seed)
    per_shard = max(2, n_txs // per_sender // shard_count)
    users: list[list] = [[] for _ in range(shard_count)]
    while any(len(group) < per_shard for group in users):
        kp = KeyPair.generate()
        group = users[shard_of(kp.address, shard_count)]
        if len(group) < per_shard:
            group.append(kp)
    params = Params(max_block_txs=block_size, committee_min=validators)
    net = ShardedNetwork.create(shard_count, validators,
                                {u.address: 1_000 * UNIT for group in users for u in group},
                                params)
    p = net.params
    fee = p.base_fee * p.max_fee_multiplier
    txs: list[list] = [[] for _ in range(shard_count)]
    outgoing = [0] * shard_count
    total = 0
    for nonce in range(per_sender):
        for s, group in enumerate(users):
            for u in group:
                if total >= n_txs:
                    break
                dest = s
                if shard_count > 1 and rng.random() * 100 < cross_percent:
                    dest = rng.choice([d for d in range(shard_count) if d != s])
                    outgoing[s] += 1
                to = rng.choice(users[dest]).address
                txs[s].append(transfer(u, to, UNIT, nonce, fee, p.chain_id))
                total += 1

    seconds = [0.0] * shard_count
    blocks = [0] * shard_count
    credited = [0] * shard_count
    for s in range(shard_count):                       # admission: signatures are checked
        t = time.perf_counter()
        net.shards[s].submit_many(txs[s])
        seconds[s] += time.perf_counter() - t
    emitted: dict[tuple, int] = {}                     # receipt -> tick of its block
    delays = []
    while net.busy():
        net.tick += 1
        if net.tick > 10_000:
            raise RuntimeError("the shards did not settle")
        results = []
        for s in range(shard_count):
            t = time.perf_counter()
            block, _ = net.step_shard(s)
            spent = time.perf_counter() - t
            if block.txs or block.inbound:             # an empty block is not transaction work
                seconds[s] += spent
                blocks[s] += 1
            credited[s] += len(block.inbound)
            for inb in block.inbound:
                r = inb.receipt
                delays.append(net.tick - emitted.pop((r.source, r.dest, r.seq)))
            results.append(block)
        for s, block in enumerate(results):
            receipts = net.chain(s).outgoing_receipts(block.header.height)   # the relay's work
            by_dest: dict[int, list] = {}
            for inb in receipts:
                r = inb.receipt
                emitted[(r.source, r.dest, r.seq)] = net.tick
                by_dest.setdefault(r.dest, []).append(inb)
            for dest, batch in by_dest.items():        # checking the proofs: the destination's work
                t = time.perf_counter()
                net.deliver(batch)
                seconds[dest] += time.perf_counter() - t

    rows = []
    for s in range(shard_count):
        sent = len(txs[s])
        rows.append({
            "shard": s, "accounts": len(users[s]), "txs": sent, "outgoing": outgoing[s],
            "credited": credited[s], "blocks": blocks[s], "seconds": seconds[s],
            # the validators of a shard take turns in this process: one node's share of the time
            "tps": sent / (seconds[s] / validators) if seconds[s] else 0.0,
        })
    return {
        "shards": shard_count, "validators": validators, "txs": total,
        "cross": sum(outgoing), "rows": rows,
        "tps_sum": sum(r["tps"] for r in rows),
        "tps_process": total / sum(seconds) if sum(seconds) else 0.0,
        "delay_mean": sum(delays) / len(delays) if delays else 0.0,
        "delay_max": max(delays, default=0),
        "audit": net.audit(),
    }


def try_submit(node: Node, tx) -> str:
    """'' when the node accepts the transaction, else the reason of the refusal."""
    try:
        node.submit_tx(tx)
        return ""
    except MempoolError as e:
        return str(e)
