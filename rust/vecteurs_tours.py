#!/usr/bin/env python3
"""Vecteurs des tours du consensus et de leurs délais (regam/driver.py) pour le code Rust.

Auteur : Aziz Mernissi

Des validateurs Python tournent ensemble sur une horloge simulée : chacun a son pilote des
tours (ConsensusDriver), ses délais, et les messages voyagent avec un retard tiré au hasard.
Le réseau est malmené : un proposeur coupé du réseau, le témoin isolé pendant que les
autres avancent, des messages lents, des engagements perdus, une proposition qui n'arrive
jamais au témoin, une horloge en avance, un double vote, des redémarrages au milieu d'un
tour. Dans quatre autres chaînes le témoin est seul, et une main lui écrit chaque proposition
et chaque vote : la mémoire des blocs gardés remplie jusqu'à son plafond, des voix inégales
aux bornes exactes d'un tiers et d'un quorum, un témoin sans siège, un disque qui refuse ce
que le témoin signe puis le reprend (le vote décidé part alors, redemandé à chaque période).

Python tire un aléa à chaque signature : une même graine ne redonne pas deux fois le même
réseau. Le jeu écrit pour le dépôt (graine 7342) doit contenir chacun des cas de la liste
EXPECTED ; sinon rien n'est écrit, et il suffit de relancer.

Le premier validateur est le témoin. Tout ce qui arrive à son pilote est noté, avec
l'heure : un délai qui sonne, une proposition, un vote, des blocs reçus en rattrapage. Et
tout ce qu'il en sort : ce qu'il envoie, les blocs qu'il rend finals, puis son état (tour,
étape, votes par tour, blocs gardés, délais armés, fichiers de signature).

Rust rejoue le tout (rust/regam-core/tests/tours.rs) aux mêmes heures et doit sortir la
même chose à chaque ligne, octet pour octet. Pour que les octets puissent être comparés,
Rust signe avec les signatures que Python a faites (elles sont dans le fichier, et
vérifiées) : la signature de Rust elle-même est essayée ailleurs (tests/vote.rs).

    python3 rust/vecteurs_tours.py           -> rust/regam-core/tests/vecteurs-tours.json.gz
"""
import argparse
import collections
import gzip
import heapq
import itertools
import json
import os
import random
import struct
import sys
import tempfile
from dataclasses import replace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from vecteurs_regles import Sim, key                                   # noqa: E402
from vecteurs_vote import b64, digest                                  # noqa: E402

from regam import UNIT, Node, Params, mempool                          # noqa: E402
from regam import driver as driver_mod                                 # noqa: E402
from regam.block import (NIL, PRECOMMIT, PREVOTE, PROPOSAL, Block, Commit, Proposal, Vote,  # noqa: E402
                         proposal_hash)
from regam.chain import BlockError, CertificateError                   # noqa: E402
from regam.codec import Reader                                         # noqa: E402
from regam.consensus import make_vote, select_proposer                 # noqa: E402
from regam.crypto import h, verify                                     # noqa: E402
from regam.driver import ConsensusDriver, Timing                       # noqa: E402
from regam.mempool import MempoolError                                 # noqa: E402
from regam.p2p import MSG_PROPOSAL, MSG_VOTE                           # noqa: E402
from regam.transaction import stake, transfer                          # noqa: E402
from regam.upgrades import NEVER                                       # noqa: E402

WHEN_IT_CAN = ("verrou_du_temoin",)     # troubles that need a block where the witness proposes second
MAX_HELD = driver_mod.MAX_HELD_BYTES
WALL = 1_700_000_100_000          # the time of day when the simulated clock reads zero
SYNC_BATCH = 50
ALARMS = ("_propose", "_timeout_propose", "_timeout_prevote", "_timeout_precommit")


def bits(x):
    """A time, written as the 64 bits of the number: no reader can round it."""
    return int.from_bytes(struct.pack(">d", x), "big")


class Handle:
    __slots__ = ("when", "seq", "fn", "args", "cancelled", "done")

    def __init__(self, when, seq, fn, args):
        self.when, self.seq, self.fn, self.args = when, seq, fn, args
        self.cancelled = self.done = False

    def cancel(self):
        self.cancelled = True


class Loop:
    """What a driver asks of asyncio: the time, and to be called back later."""

    def __init__(self, net, owner):
        self.net, self.owner, self.handles = net, owner, []

    def time(self):
        return self.net.now

    def call_later(self, delay, fn, *args):
        handle = Handle(self.net.now + delay, next(self.net.seq), fn, args)
        self.handles.append(handle)
        self.net.at(handle.when, self.net.ring, self.owner, handle, seq=handle.seq)
        return handle

    def pending(self):
        self.handles = [x for x in self.handles if not x.cancelled and not x.done]
        return sorted(self.handles, key=lambda x: (x.when, x.seq))


class Pen:
    """The key of the witness, watched: every signature it makes is noted."""

    def __init__(self, kp, made):
        self._kp, self._made = kp, made

    def sign(self, msg):
        sig = self._kp.sign(msg)
        self._made.append((msg, sig))
        return sig

    def __getattr__(self, name):
        return getattr(self._kp, name)


class Witness:
    """Everything that reaches the driver of the first node, and everything that leaves it."""

    def __init__(self, net, path):
        self.net, self.path = net, path
        self.txs, self.votes, self.blocks = {}, {}, {}     # each one once, by its number
        self.events, self.last = [], None
        self.counts = collections.Counter()
        self.out, self.made, self.open = [], [], False

    # ---------------------------------------------------------------- tables
    def tx(self, tx):
        return self.txs.setdefault(tx.encode(), len(self.txs))

    def vote(self, vote):
        return self.votes.setdefault(vote.encode(), len(self.votes))

    def block(self, block):
        raw = block.encode()
        if raw not in self.blocks:
            assert not block.inbound
            parts = [b64(block.header.encode()), [self.tx(t) for t in block.txs],
                     [[self.vote(e.vote_a), self.vote(e.vote_b)] for e in block.evidence],
                     [self.vote(v) for v in block.votes]]
            self.blocks[raw] = (len(self.blocks), parts)
        return self.blocks[raw][0]

    def proposal(self, p):
        return [p.height, p.round, self.block(p.block), p.pol_round, [self.vote(v) for v in p.pol],
                p.proposer.hex(), b64(p.signature), digest(p.encode())]

    def commit(self, c):
        return [c.height, c.round, c.block_hash.hex(), [self.vote(v) for v in c.votes]]

    # ------------------------------------------------- what the driver gives out
    def sent(self, mtype, payload):
        assert self.open, "the witness sent something outside a noted event"
        if mtype == MSG_VOTE:
            r = Reader(payload)
            vote = Vote.read(r)
            self.out.append(["V", self.vote(vote)])
            self.counts["sortie : un vote blanc" if vote.block_hash == NIL else "sortie : un vote pour un bloc"] += 1
        else:
            p = Proposal.decode(payload)
            self.block(p.block)
            self.out.append(["P", digest(payload), p.round, p.pol_round])
            self.counts["sortie : un bloc déjà voté" if p.pol_round >= 0 else "sortie : un bloc neuf"] += 1

    def final(self, block, commit):
        assert self.open
        self.out.append(["F", self.block(block), self.commit(commit)])
        self.counts["sortie : un bloc final"] += 1

    # ----------------------------------------------------------------- state
    def state(self):
        d, n = self.net.drivers[0], self.net.nodes[0]
        c = n.chain
        text = kept = None
        if os.path.exists(self.path):
            with open(self.path) as f:
                text = f.read()
        if os.path.exists(self.path + ".block"):
            with open(self.path + ".block", "rb") as f:
                kept = digest(f.read())
        members = b"".join(a + votes.to_bytes(4, "big") for a, votes in sorted(c.validators.items()))
        table = lambda t: [[r, [self.vote(v) for v in votes.values()]] for r, votes in t.items()]   # noqa: E731
        return [d.height, d.round, d.step, d._running, sorted(d.proposals),
                table(d.prevotes), table(d.precommits),
                [[digest(raw), d._body_round[raw]] for bodies in d._bodies.values() for raw in bodies],
                [[digest(raw), r] for raw, r in d._body_round.items()],
                d._held, len(d._failed),
                [[bits(x.when), ALARMS.index(x.fn.__name__), *x.args] for x in self.net.loops[0].pending()],
                bits(d.last_commit),
                c.height, c.tip_hash.hex()[:16], c.tip_round,
                [self.vote(c.tip_votes[a]) for a in sorted(c.tip_votes)],
                digest(members), n.is_validator,
                n.locked_hash.hex() if n.locked_hash else "", n.locked_round,
                n.valid_block.hash.hex() if n.valid_block else "", n.valid_round,
                [self.vote(v) for v in n.valid_polka],
                [[hh, r, k, v.hex()[:16]] for (hh, r, k), v in n.signed.items()],
                [[self.vote(e.vote_a), self.vote(e.vote_b)] for e in n.evidence.values()],
                len(n.seen), len(n.mempool),
                digest(c._pending_raw) if c._pending_raw else "",
                text, kept, d._polka is not None]

    # ---------------------------------------------------------------- events
    def begin(self):
        assert not self.open
        self.out, self.open = [], True
        del self.made[:]

    def end(self, kind, *args):
        """Close the event: what was asked, what came out, what the witness signed
        while answering, and its state after."""
        self.open = False
        mine = self.net.nodes[0].kp
        signed = []
        for msg, sig in self.made:
            assert verify(mine.public, msg, sig)
            signed.append([msg.hex(), b64(sig)])
        state = self.state()
        self.events.append([kind, bits(self.net.now), self.net.wall(0), *args, self.out, signed,
                            None if state == self.last else state])
        self.last = state
        self.counts[kind] += 1
        if any(o[0] == "F" for o in self.out):
            self.net.landed(0)

    def output(self):
        node = self.net.nodes[0]
        return {"seed": node.kp.seed().hex(),
                "queue": [node.mempool.max_size, node.mempool.max_per_sender],
                "gap_expiry": mempool.GAP_EXPIRY_BLOCKS,
                "txs": [b64(raw) for raw in self.txs], "votes": [b64(raw) for raw in self.votes],
                "blocks": [parts for _, parts in sorted(self.blocks.values())], "events": self.events}


class Net:
    """Validators, their drivers, one clock, and messages that take their time."""

    def __init__(self, sim, rng, folder, timing, budget=None):
        self.sim, self.rng, self.t = sim, rng, timing
        self.now, self.queue, self.seq = 0.0, [], itertools.count()
        self.nodes = sim.net.nodes
        self.w = Witness(self, os.path.join(folder, sim.name + ".json"))
        count = len(self.nodes)
        self.loops = [Loop(self, i) for i in range(count)]
        self.drivers = [None] * count
        self.heard = [set() for _ in range(count)]     # messages each node already took
        self.cut, self.down = set(), set()             # hear nothing and say nothing; stopped
        self.skew = [0] * count                        # clocks ahead, in milliseconds
        self.filters = []                              # (sender, target, type, payload) -> None | "drop" | delay
        self.latency = (0.004, 0.04)
        self.sync_until = [0.0] * count
        self.top, self.acting = 0, None
        self.on_height = None
        self.budget = budget
        self.outsider = key(rng)
        made = self.w.made
        self.nodes[0].kp = Pen(self.nodes[0].kp, made)
        self.nodes[0].sign_state_path = self.w.path
        driver_mod._now_ms = lambda: self.wall(self.acting)
        for i in range(count):
            self.drivers[i] = self.driver(i)

    # -------------------------------------------------------------- the clock
    def wall(self, i):
        return WALL + int(round(self.now * 1000)) + (self.skew[i] if i is not None else 0)

    def at(self, when, fn, *args, seq=None):
        heapq.heappush(self.queue, (when, next(self.seq) if seq is None else seq, fn, args))

    def run(self, until=None, stop=None):
        while self.queue and not (stop and stop()):
            when = self.queue[0][0]
            if until is not None and when > until:
                break
            _, _, fn, args = heapq.heappop(self.queue)
            self.now = max(self.now, when)
            fn(*args)
        if until is not None and not (stop and stop()):
            self.now = max(self.now, until)

    # ----------------------------------------------------------------- drivers
    def driver(self, i):
        def broadcast(mtype, payload):
            if i == 0:
                self.w.sent(mtype, payload)
            self.broadcast(i, mtype, payload)

        def committed(block, commit):
            if i == 0:
                self.w.final(block, commit)
            else:
                self.landed(i)
        d = ConsensusDriver(self.nodes[i], broadcast, self.t, committed)
        d.loop = self.loops[i]
        return d

    def start(self, i, at=0.0):
        def go():
            d = self.drivers[i]
            self.acting = i
            if i == 0:
                self.w.begin()
            d.last_commit, d._running = d.loop.time(), True      # ConsensusDriver.start, on this clock
            d.new_height()
            if i == 0:
                self.w.end("start")
            self.at(self.now + self.rng.uniform(0.05, self.t.gossip), self.tick, i)
        self.at(at, go)

    def ring(self, i, handle):
        if handle.cancelled or i in self.down:
            return
        handle.done, self.acting = True, i
        if i == 0:
            self.w.begin()
        handle.fn(*handle.args)
        if i == 0:
            self.w.end("timer", ALARMS.index(handle.fn.__name__), *handle.args)
            self.w.counts["délai : " + handle.fn.__name__.lstrip("_")] += 1

    def landed(self, i):
        """A node made a block final: the others learn how far it is."""
        height = self.nodes[i].chain.height
        if height > self.top:
            self.top = height
            if self.on_height:
                self.on_height(height)
        for j in range(len(self.nodes)):
            if j != i:
                self.at(self.now + self.rng.uniform(*self.latency) + min(0.5, self.t.block_interval + 0.1),
                        self.sync_if_behind, j)

    # ---------------------------------------------------------------- messages
    def broadcast(self, i, mtype, payload):
        self.heard[i].add(h(b"regam/msg", bytes([mtype]), payload))
        for j in range(len(self.nodes)):
            if j != i:
                self.send(i, j, mtype, payload)

    def send(self, i, j, mtype, payload):
        if i in self.cut or j in self.cut or i in self.down:
            return
        extra = 0.0
        for rule in self.filters:
            verdict = rule(i, j, mtype, payload)
            if verdict == "drop":
                return
            extra += verdict or 0.0
        self.at(self.now + self.rng.uniform(*self.latency) + extra, self.deliver, j, i, mtype, payload)

    def deliver(self, j, sender, mtype, payload):
        """What NodeService does with a vote or a proposal: once, to the driver, then on."""
        if j in self.cut or j in self.down:
            return
        mark = h(b"regam/msg", bytes([mtype]), payload)
        if mark in self.heard[j]:
            return
        d, self.acting = self.drivers[j], j
        if mtype == MSG_VOTE:
            r = Reader(payload)
            vote = Vote.read(r)
            r.end()
            if j == 0:
                self.w.begin()
            ok = d.on_vote(vote)
            if j == 0:
                self.w.end("vote", self.w.vote(vote), ok)
                self.w.counts["vote : " + ("pris" if ok else "laissé")] += 1
        else:
            proposal = Proposal.decode(payload)
            if j == 0:
                self.w.begin()
            ok = d.on_proposal(proposal)
            if j == 0:
                self.w.end("proposal", self.w.proposal(proposal), ok)
                self.w.counts["proposition : " + ("prise" if ok else "laissée")] += 1
        if ok:
            self.heard[j].add(mark)
            for k in range(len(self.nodes)):
                if k not in (j, sender):
                    self.send(j, k, mtype, payload)

    def inject(self, j, mtype, payload, delay=0.0):
        """A message that reaches node `j` from outside (a dishonest peer)."""
        self.at(self.now + delay, self.deliver, j, None, mtype, payload)

    # ---------------------------------------------- status, re-sending, catching up
    def tick(self, i):
        self.at(self.now + self.t.gossip, self.tick, i)
        if i in self.down:
            return
        d, self.acting = self.drivers[i], i
        if i == 0:
            self.w.begin()
        d.retry()                              # a vote the disk refused to record: asked again
        if i == 0:
            self.w.end("retry")
        if self.now - d.last_commit > self.t.block_interval + self.t.gossip:
            if i == 0:
                self.w.begin()
            d.regossip()                       # no block for a while: heal lost messages
            if i == 0:
                self.w.end("regossip")
        self.sync_if_behind(i)

    def sync_if_behind(self, i):
        if i in self.cut or i in self.down or self.now < self.sync_until[i]:
            return
        height = self.nodes[i].chain.height
        ahead = [j for j in range(len(self.nodes)) if j != i and j not in self.cut and j not in self.down
                 and self.nodes[j].chain.height > height]
        if not ahead:
            return
        best = max(ahead, key=lambda j: self.nodes[j].chain.height)
        self.sync_until[i] = self.now + 3.0
        self.at(self.now + 2 * self.rng.uniform(*self.latency), self.give_blocks, best, i, height + 1)

    def give_blocks(self, best, i, start):
        store, top = self.nodes[best].chain.store, self.nodes[best].chain.height
        pairs = [store.get(height) for height in range(start, min(start + SYNC_BATCH, top + 1))]
        self.at(self.now + 2 * self.rng.uniform(*self.latency), self.take_blocks, i,
                [(Block.decode(b), Commit.decode(c)) for b, c in pairs])

    def take_blocks(self, i, pairs):
        """NodeService._on_blocks."""
        if i in self.cut or i in self.down:
            return
        node, d = self.nodes[i], self.drivers[i]
        start, refused, self.acting = node.chain.height, "", i
        if i == 0:
            self.w.begin()
        try:
            with d.block_execution():
                for block, commit in pairs:
                    if block.header.height != node.chain.height + 1:
                        continue
                    node.on_commit(block, commit)
        except CertificateError as e:
            refused = "certificate: " + str(e)
        except BlockError as e:
            refused = "block: " + str(e)
        finally:
            applied = node.chain.height - start
            if applied:
                d.last_commit = d.loop.time()
                d.new_height()
        if i == 0:
            self.w.end("blocks", [[self.w.block(b), self.w.commit(c)] for b, c in pairs], applied, refused)
            self.w.counts["rattrapage : blocs pris"] += applied
        self.sync_until[i] = 0.0
        if applied:
            self.landed(i)
            self.sync_if_behind(i)

    # -------------------------------------------------- the witness stops and starts
    def restart(self):
        """The witness stops dead and starts again from what is on disk."""
        sim, old = self.sim, self.nodes[0]
        assert not any(sim.rules.values()), "a restart replays the chain with the rules of an unlisted network"
        self.drivers[0].stop()
        for handle in self.loops[0].handles:
            handle.cancel()
        node = Node(sim.genesis, old.kp, store=old.chain.store, name=old.name, sign_state_path=self.w.path)
        node.chain.state.activations = dict(sim.rules)
        node.chain.state.create_fees = sim.fees
        assert node.chain.tip_hash == old.chain.tip_hash
        self.nodes[0] = node
        sim.net._by_addr[node.address] = node
        sim.chain = node.chain
        self.watch_queue()
        self.heard[0] = set()
        self.drivers[0] = d = self.driver(0)
        self.acting = 0
        self.w.begin()
        d.last_commit, d._running = d.loop.time(), True
        d.new_height()
        self.w.end("restart")

    def watch_queue(self):
        """The transactions the witness is offered, noted with what its queue says."""
        node, w = self.nodes[0], self.w
        add = node.mempool.add

        def offered(tx):
            said = ""
            w.begin()
            try:
                add(tx)
            except MempoolError as e:
                said = str(e)
                raise
            finally:
                w.end("tx", w.tx(tx), said)
        node.mempool.add = offered


# ------------------------------------------------------------------ disturbances
def is_kind(payload, kind):
    r = Reader(payload)
    return Vote.read(r).kind == kind


def trouble(net, name, height):
    """What goes wrong while the block `height` is being made. Each one mends itself."""
    rng, t, count = net.rng, net.t, len(net.nodes)
    chain = net.sim.ref().chain
    members = [i for i, n in enumerate(net.nodes) if n.is_validator]
    boss = next(i for i, n in enumerate(net.nodes)
                if n.address == select_proposer(chain.validators, chain.tip_hash, height, 0))

    def cut(i, seconds, after=0.0):
        net.at(net.now + after, net.cut.add, i)
        net.at(net.now + after + seconds, net.cut.discard, i)

    def during(rule, seconds, after=0.0):
        net.at(net.now + after, net.filters.append, rule)
        net.at(net.now + after + seconds, lambda: rule in net.filters and net.filters.remove(rule))

    def who(round_):
        return next(i for i, n in enumerate(net.nodes)
                    if n.address == select_proposer(chain.validators, chain.tip_hash, height, round_))

    if name == "verrou_du_temoin":
        # The witness alone sees the quorum and attaches to the block; the others see split
        # votes and commit to no block. The round fails, the next one is the witness's: it
        # proposes its block again, with the votes that prove it.
        quiet = (not net.cut and not net.filters and not any(net.skew)
                 and min(n.chain.height for n in net.nodes) >= height - 2)
        if boss == 0 or who(1) != 0 or len(members) < 4 or not quiet:
            return False                    # not at this block: the witness must propose the second round
        deaf = next(i for i in members if i not in (0, boss))
        during(lambda i, j, m, p: "drop" if j == deaf and m == MSG_PROPOSAL else None,
               t.block_interval + t.propose * 1.2)
        during(lambda i, j, m, p: "drop" if i == 0 else None, t.block_interval + t.propose + t.prevote * 1.5)
    elif name == "proposeur_coupe":         # the proposer of the first round is away: the round times out
        cut(boss, t.block_interval + t.propose * 1.6)
    elif name == "temoin_coupe":            # the witness alone while the others go on
        cut(0, t.block_interval + rng.uniform(5.0, 9.0))
    elif name == "temoin_coupe_long":       # ... for several blocks: it catches up afterwards
        cut(0, rng.uniform(14.0, 18.0))
    elif name == "lent":                    # every message is slow, and out of order
        during(lambda i, j, m, p: rng.uniform(0.3, 1.6), t.block_interval + 6.0)
    elif name == "engagements_perdus":      # the commitments do not arrive: re-sending heals it
        during(lambda i, j, m, p: "drop" if m == MSG_VOTE and is_kind(p, PRECOMMIT) else None,
               t.block_interval + 2.5)
    elif name == "votes_perdus_temoin":     # nothing the witness says arrives for a while
        during(lambda i, j, m, p: "drop" if i == 0 else None, t.block_interval + t.propose * 2.2)
    elif name == "sans_proposition":        # the witness never gets the block: it must catch up
        during(lambda i, j, m, p: "drop" if j == 0 and m == MSG_PROPOSAL else None,
               t.block_interval + t.propose * 1.4)
    elif name == "proposition_tardive":     # the proposals reach the witness after its delay
        during(lambda i, j, m, p: t.propose * 1.3 if j == 0 and m == MSG_PROPOSAL else None,
               t.block_interval + 8.0)
    elif name == "horloge":                 # the proposer's clock is 9 seconds ahead: its block is refused
        net.skew[boss] = 9_000
        net.at(net.now + t.block_interval + t.propose * 1.5, lambda: net.skew.__setitem__(boss, 0))
    elif name == "redemarrage":             # the witness restarts in the middle of the height
        net.at(net.now + t.block_interval + rng.uniform(0.05, 0.6), net.restart)
    elif name == "redemarrage_tardif":      # ... after rounds have failed
        cut(boss, t.block_interval + t.propose * 1.6)
        net.at(net.now + t.block_interval + t.propose * 1.3, net.restart)
    elif name == "double_vote":             # a validator signs two votes for one step
        # The proposer is away: the round has no block. The traitor's vote for some block goes
        # round first; when the delay is over it votes for no block like everyone, and that
        # second vote is the proof, in every hand long before the round ends.
        traitor = next(i for i in reversed(members) if i != 0)
        quiet = (not net.cut and not net.filters and not any(net.skew)
                 and min(n.chain.height for n in net.nodes) >= height - 2)
        if boss in (0, traitor) or len(members) < 4 or not quiet:
            return False                    # not at this block
        cut(boss, t.block_interval + t.propose * 1.6)
        net.awaiting = height + 6           # the chain goes on until a block carries the proof
        kp = net.sim.vkeys[traitor]
        other = make_vote(kp, net.sim.cid, 0, height, 0, PREVOTE, h(b"regam/test", b"autre")).encode()
        for target in range(count):
            net.inject(target, MSG_VOTE, other, delay=t.block_interval * rng.uniform(0.2, 0.9))
    elif name == "faux_messages":           # what a driver must leave alone
        kp = net.sim.vkeys[boss]
        stray = [make_vote(kp, net.sim.cid, 0, height + 3, 0, PREVOTE, NIL),          # a height to come
                 make_vote(kp, net.sim.cid, 0, height, 200, PREVOTE, NIL),            # a round far ahead
                 make_vote(kp, net.sim.cid, 0, height, 0, 0, NIL),                    # not a vote
                 make_vote(net.outsider, net.sim.cid, 0, height, 0, PREVOTE, NIL),    # not a validator
                 make_vote(kp, net.sim.cid, 0, max(height - 3, 0), 0, PRECOMMIT, NIL),    # long past
                 make_vote(kp, net.sim.cid, 0, height - 1, 7, PRECOMMIT, chain.tip_hash),  # the tip, another round
                 make_vote(net.outsider, net.sim.cid, 0, height - 1, chain.tip_round, PRECOMMIT, chain.tip_hash)]
        for vote in stray:
            net.inject(0, MSG_VOTE, vote.encode(), delay=rng.uniform(0.0, t.block_interval))
        block = chain.build_block([], [], kp.address, WALL)
        chain.drop_pending()
        def proposal(by, round_, at=height):
            sig = by.sign(proposal_hash(net.sim.cid, at, round_, block.hash, -1))
            return Proposal(at, round_, block, -1, (), by.address, sig)
        far = next(r for r in range(70, 400) if select_proposer(chain.validators, chain.tip_hash, height, r)
                   == kp.address)
        for p in (proposal(kp, 0, at=height + 1), proposal(net.outsider, 0), proposal(kp, far)):
            net.inject(0, MSG_PROPOSAL, p.encode(), delay=rng.uniform(0.0, t.block_interval))
    else:
        assert name == "calme", name
    return True


def live(name, rng, params, rules, deposits, plan, folder, timing, tokens_from=1, contracts_on=True):
    """A network that lives through `plan`, one trouble per block."""
    sim = Sim(name, rng, params, deposits, rules=rules)
    net = Net(sim, rng, folder, timing)
    net.watch_queue()
    todo = list(plan)

    def on_height(height):
        nxt = height + 1
        if net.awaiting:
            landed = next(n for n in net.nodes if n.chain.height >= height)
            if height > net.awaiting or Block.decode(landed.chain.store.get(height)[0]).evidence:
                net.awaiting = 0
        if nxt == 2:
            for k in sim.users[:2]:
                sim.send(stake, k, 2 * params.min_deposit)
        elif nxt >= max(tokens_from, 3) and sim.token is None:
            sim.create_assets(True, contracts_on)
        elif rng.random() < 0.5:
            sim.traffic(nxt > tokens_from, contracts_on)
        sim.mine([(k, True) for k in sim.vkeys])
        for name, at, before in list(tried):
            if height >= at:                # did it happen? if not, it is tried again at another block
                tried.remove((name, at, before))
                if net.w.counts["sortie : un bloc déjà voté"] == before:
                    todo.insert(0, name)
                if os.environ.get("REGAM_TRACE"):
                    print("  ", name, "au bloc", at, ":", net.w.counts["sortie : un bloc déjà voté"] - before)
        waiting = [name for name in todo if name in WHEN_IT_CAN]
        if waiting and not tried and trouble(net, waiting[0], nxt):
            todo.remove(waiting[0])
            tried.append((waiting[0], nxt, net.w.counts["sortie : un bloc déjà voté"]))
        else:
            rest = [name for name in todo if name not in WHEN_IT_CAN]
            # a validator is put aside after a double vote: what needs four of them comes before
            if rest and not (rest[0] == "double_vote" and (waiting or tried)) and trouble(net, rest[0], nxt):
                todo.remove(rest[0])
        if not todo and not tried and not end and not net.awaiting:
            end.append(nxt + 1)             # two quiet blocks, and it is over
    net.on_height = on_height
    net.awaiting = 0
    end, tried = [], []
    sim.mine([(k, True) for k in sim.vkeys])
    first = next(name for name in todo if name not in WHEN_IT_CAN)
    assert trouble(net, first, 1)
    todo.remove(first)
    for i in range(len(net.nodes)):
        net.start(i, at=rng.uniform(0.0, 0.2))
    net.run(until=60.0 * len(plan) + 600.0,
            stop=lambda: end and min(n.chain.height for n in net.nodes) >= end[0])
    heights = [n.chain.height for n in net.nodes]
    assert end and min(heights) >= end[0], (name, heights, net.now, todo)
    assert len({n.chain.store.get(end[0])[0] for n in net.nodes}) == 1
    out, counts = finish(sim, net)
    if any(e[-1] and e[-1][25] for e in net.w.events):
        counts["réseau : un double vote, la preuve en main du témoin"] += 1
    if any(parts[2] for parts in out["blocks"]):
        counts["réseau : un bloc porte la preuve d'un double vote"] += 1
    return out, counts


class Hand:
    """One witness, and a hand that writes every proposal and every vote it receives.

    The network lives two quiet blocks, then only the witness goes on: what reaches it is
    made here, with the keys of the validators."""

    def __init__(self, name, rng, params, folder, timing, deposits, spectator=False):
        self.sim = sim = Sim(name, rng, params, deposits)
        self.params, self.rng = params, rng
        if spectator:                           # the witness is one more node, with a key and no seat
            extra = Node(sim.genesis, key(rng), name="témoin")
            extra.chain.state.activations = dict(sim.rules)
            extra.chain.state.create_fees = sim.fees
            sim.net.nodes.insert(0, extra)
            sim.chain = extra.chain
        self.net = net = Net(sim, rng, folder, timing)
        net.watch_queue()
        self.w = net.w
        self.vals = sim.vkeys if spectator else sim.vkeys[1:]       # the validators that are not the witness
        sim.mine([(k, True) for k in sim.vkeys])
        sim.send(stake, sim.users[0], 2 * params.min_deposit)
        for i in range(len(net.nodes)):
            net.start(i, at=rng.uniform(0.0, 0.2))
        net.run(until=90.0, stop=lambda: min(n.chain.height for n in net.nodes) >= 2)
        assert min(n.chain.height for n in net.nodes) >= 2
        net.down.update(range(1, len(net.nodes)))                    # from here on, the witness alone
        self.scratch = net.nodes[1].chain                            # the same tip: blocks are composed here
        self.seq = itertools.count(1)
        self.ceilings = [[0, MAX_HELD]]
        self.sent = []                                               # the proposals the witness sent, as bytes
        keep = net.w.sent

        def sent(mtype, payload):
            if mtype == MSG_PROPOSAL:
                self.sent.append(payload)
            keep(mtype, payload)
        net.w.sent = sent

    @property
    def W(self):
        return self.net.nodes[0]

    @property
    def d(self):
        return self.net.drivers[0]

    @property
    def height(self):
        return self.W.chain.height + 1

    def step(self, seconds=0.001):
        self.net.run(until=self.net.now + seconds)

    def ceiling(self, cap):
        driver_mod.MAX_HELD_BYTES = cap
        self.ceilings.append([len(self.w.events), cap])              # Rust changes its own at the same line

    def body(self, n_txs=1):
        """A valid block for the next height, with an id of its own."""
        sim, scratch = self.sim, self.scratch
        user = sim.users[1]
        nonce = scratch.state.committed(user.address).nonce
        txs = [transfer(user, sim.users[2].address, UNIT + k, nonce + k, sim.fee, sim.cid) for k in range(n_txs)]
        block = scratch.build_block(txs, [], sim.vkeys[1].address,
                                    scratch.tip.timestamp_ms + self.params.block_time_ms + next(self.seq))
        scratch.drop_pending()
        return block

    def boss(self, round_):
        c = self.W.chain
        addr = select_proposer(c.validators, c.tip_hash, c.height + 1, round_)
        return next(k for k in self.sim.vkeys if k.address == addr)

    def other_round(self, start):
        """The first round from `start` that the witness does not propose."""
        mine = self.W.address
        return next(r for r in range(start, start + 400) if self.boss(r).address != mine)

    def my_round(self, start):
        """The first round from `start` that the witness proposes."""
        mine = self.W.address
        return next(r for r in range(start, start + 400) if self.boss(r).address == mine)

    def told(self, before, kind):
        got = [e for e in self.w.events[before:] if e[0] == kind]
        return got[0][4] if got else None

    def propose(self, round_, block, pol_round=-1, pol=(), signer=None, height=None):
        """True or False: what the driver said of it. None: the node never showed it to the driver."""
        kp = self.boss(round_)
        height = self.height if height is None else height
        sig = (signer or kp).sign(proposal_hash(self.sim.cid, height, round_, block.hash, pol_round))
        return self.tell(Proposal(height, round_, block, pol_round, tuple(pol), kp.address, sig).encode())

    def tell(self, payload):
        before = len(self.w.events)
        self.net.inject(0, MSG_PROPOSAL, payload)
        self.step()
        return self.told(before, "proposal")

    def vote(self, kp, round_, kind, block_hash, height=None):
        v = make_vote(kp, self.sim.cid, 0, self.height if height is None else height, round_, kind, block_hash)
        before = len(self.w.events)
        self.net.inject(0, MSG_VOTE, v.encode())
        self.step()
        return v, self.told(before, "vote")

    def votes(self, keys, round_, kind, block_hash):
        return [self.vote(kp, round_, kind, block_hash)[0] for kp in keys]

    def forged(self, kp, signer, round_, kind, block_hash):
        """A vote that bears the name of one validator under the signature of another key."""
        v = make_vote(signer, self.sim.cid, 0, self.height, round_, kind, block_hash)
        v = Vote(v.chain_id, v.shard_id, v.height, v.round, v.kind, v.block_hash, kp.address, v.signature)
        before = len(self.w.events)
        self.net.inject(0, MSG_VOTE, v.encode())
        self.step()
        return v, self.told(before, "vote")

    def disk(self, sign=True, block=True):
        """The disk of the witness takes (True) or refuses (False) its signing state, and the
        block it attaches to: a folder sits where the file is written before it takes its
        place. Noted as a line, so that Rust does the same to its own files at the same place."""
        for takes, tmp in ((sign, self.w.path + ".tmp"), (block, self.w.path + ".block.tmp")):
            if takes and os.path.isdir(tmp):
                os.rmdir(tmp)
            elif not takes and not os.path.isdir(tmp):
                os.mkdir(tmp)
        self.w.begin()
        self.w.end("disk", [sign, block])

    def retry(self):
        """Ask again, as the node does at every period. What left the witness, as vote numbers."""
        self.net.acting = 0
        self.w.begin()
        self.d.retry()
        self.w.end("retry")
        return [o[1] for o in self.w.events[-1][-3] if o[0] == "V"]

    def follow(self, pause=0.0):
        """The witness made a block final: the place where blocks are composed takes it too.
        `pause`: let the clock run before the next block (a block is dated at least one
        block time after the one before: the clock must keep up with them)."""
        store, height = self.W.chain.store, self.W.chain.height
        block, commit = Block.decode(store.get(height)[0]), Commit.decode(store.get(height)[1])
        if self.net.nodes[1].chain.height < height:
            self.net.nodes[1].on_commit(block, commit)
        if pause:
            self.step(pause)
        return block, commit

    def check(self):
        d = self.d
        held = {raw for bodies in d._bodies.values() for raw in bodies}
        assert d._held == sum(len(raw) for raw in held)
        assert d._held <= driver_mod.MAX_HELD_BYTES + sum(len(r) for r in d._needed() if r in held)
        return len(held)

    def holds(self, block):
        return any(block.encode() in bodies for bodies in self.d._bodies.values())

    def alarms(self):
        return [x.fn.__name__ for x in self.net.loops[0].pending()]

    def finish(self):
        out, counts = finish(self.sim, self.net)
        out["max_held_bytes"] = self.ceilings
        return out, counts


def lighter(block):
    return Block(block.header, block.txs, block.evidence, (), block.votes[:-1])


def bare(block):
    return Block(block.header, (), block.evidence, (), block.votes)


def lightest(block):
    assert len(block.votes) >= 3
    return Block(block.header, block.txs, block.evidence, (), block.votes[:-2])


def ceiling(name, rng, params, folder, timing):
    """The memory of held blocks, filled to its ceiling by dishonest proposers."""
    hand = Hand(name, rng, params, folder, timing, (10, 10, 10, 10))
    net, w, others, count = hand.net, hand.w, hand.vals, hand.w.counts
    propose, vote, votes, body, check = hand.propose, hand.vote, hand.votes, hand.body, hand.check
    W, d = hand.W, hand.d
    r = d.round
    # --- the ceiling comes down while two bodies are held: the next arrival puts the count right first
    first, second = body(), body()
    size = len(first.encode())
    assert propose(r + 3, first) and propose(r + 4, second) and check() == 2
    hand.ceiling(size + size // 2)
    assert propose(r + 5, body()) is False and check() == 1 and hand.holds(first)
    count["plafond : le compte est rétabli à l'arrivée"] += 1
    hand.ceiling(4 * size + size // 2)                                # room for four bodies from here on
    # --- two bodies under one id, not three
    one = body()
    assert propose(r + 6, one) and propose(r + 7, lighter(one))
    assert propose(r + 30, bare(one)) is False and check() == 3
    # --- the same body again, in an earlier round: held once, known by its latest round
    assert propose(r + 2, one) and check() == 3 and d._body_round[one.encode()] == r + 6
    # --- a second proposal for a round that has one; a proposal signed by another key
    assert propose(r + 6, body()) is False and propose(r + 8, body(), signer=net.outsider) is False
    assert check() == 3 and (r + 8) not in d.proposals
    # --- how far ahead a round may be: 64 rounds, not 65
    assert vote(others[0], r + 65, PREVOTE, NIL)[1] is False and vote(others[0], r + 64, PREVOTE, NIL)[1] is True
    assert propose(r + 65, body()) is False and propose(r + 64, body()) and check() == 4
    # --- what a driver leaves alone: a vote of no known kind, of another block, of a signer without
    #     a seat, and one that bears the name of a validator under the signature of another key
    quiet = others[2]
    assert vote(quiet, r, 0, NIL)[1] is False and vote(quiet, r, 3, NIL)[1] is False
    assert vote(quiet, r, PREVOTE, NIL, height=hand.height + 2)[1] is False
    assert vote(quiet, r, PREVOTE, NIL, height=hand.height - 2)[1] is False
    assert vote(net.outsider, r, PREVOTE, NIL)[1] is False
    assert hand.forged(quiet, net.outsider, r, PRECOMMIT, NIL)[1] is False
    assert all(quiet.address not in votes for table in (d.prevotes, d.precommits) for votes in table.values())
    count["plafond : des votes qu'un pilote laisse"] += 1
    # --- rounds to come are refused once the budget is taken
    assert propose(r + 9, body()) is False and check() == 4
    # --- the round being voted comes first: the farthest round makes room for it
    now_block = body()
    assert propose(r, now_block) and check() == 4 and (r + 64) not in d.proposals
    assert W.chain._pending_raw == now_block.encode()               # the witness voted it: it is executed
    count["plafond : le tour courant fait de la place"] += 1
    # --- blocks it already has, offered again while it is in the middle of a round: nothing moves
    known = hand.follow()
    before = (d.round, d.step, hand.alarms(), sorted(d.proposals))
    net.take_blocks(0, [known])
    assert (d.round, d.step, hand.alarms(), sorted(d.proposals)) == before
    # --- more than a third of the votes are forty rounds ahead: the witness joins them
    ahead = hand.other_round(r + 40)
    votes(others[1:], ahead, PRECOMMIT, NIL)
    assert d.round == ahead
    count["plafond : saut de tour"] += 1
    hand.step()
    # --- an id that loses its last body, then comes back: it is the newest again
    gone, stays = body(), body()
    assert propose(r + 10, gone) and propose(r + 11, stays)
    late = r + 12
    while hand.holds(gone):                                         # rounds gone by: the oldest make room
        assert propose(late, body()) and late < r + 20
        late += 1
        check()
    assert hand.holds(stays) and propose(r + 19, stays)             # brought again: no longer the oldest
    assert propose(r + 20, gone) and list(d._bodies).index(gone.hash) > list(d._bodies).index(stays.hash)
    count["plafond : un identifiant revient"] += 1
    for late in range(r + 21, r + 27):
        assert propose(late, body())
        check()
    count["plafond : les vieux tours font de la place"] += 1
    taken = []
    for far in range(8):                                            # ... and rounds to come are refused,
        taken.append(propose(ahead + 40 + far, body()))             # once the room left is taken
        check()
    assert taken[-3:] == [False, False, False] and check() >= 4, taken
    # --- a quorum for the block of the round: the witness attaches to it
    current = d.round
    if current not in d.proposals:
        assert propose(current, body())
    mine = d.proposals[current].block
    polka_round = current
    votes(others[:2], current, PREVOTE, mine.hash)
    assert W.locked_hash == mine.hash and W.valid_block is not None
    count["plafond : bloc tenu"] += 1
    # --- its block stays, whatever comes: bodies of other rounds, a forged body under its id
    for k in range(6):
        propose(current + 3 + k, body(n_txs=2))
        check()
    propose(current + 10, lighter(mine))
    assert hand.holds(mine)
    # --- it restarts: its block comes back from the file, and is not among the bodies held
    net.restart()
    W, d = hand.W, hand.d
    assert W.valid_block is not None and not d._bodies
    r = d.round
    taken = [propose(r + 20 + k, body()) for k in range(6)]
    assert taken == [True] * 4 + [False] * 2, taken                 # it takes no room: four bodies fit, not five
    assert propose(r + 40, mine) and check() == 5                   # ... and is taken when it comes, room or not
    count["plafond : le bloc tenu est pris sans place"] += 1
    # --- it restarts: two forged bodies take the id, then its own block takes the place of one
    net.restart()
    W, d = hand.W, hand.d
    r = d.round
    assert propose(r + 5, lighter(mine)) and propose(r + 6, lightest(mine)) and propose(r + 7, mine)
    assert check() == 2 and mine.encode() in d._bodies[mine.hash]
    count["plafond : le bloc tenu reprend sa place"] += 1
    # --- it restarts: two forged bodies under the id, its own block not among them; the commitments
    #     come, and the block it holds is the one made final
    net.restart()
    W, d = hand.W, hand.d
    r = d.round
    assert propose(r + 5, lighter(mine)) and propose(r + 6, lightest(mine)) and not hand.holds(mine)
    votes(others, polka_round, PRECOMMIT, mine.hash)
    assert W.chain.height == mine.header.height, "the block the witness held is final"
    count["plafond : le bloc tenu est final sans être gardé"] += 1
    hand.follow(pause=0.9 * timing.block_interval)
    # --- next block: the commitments come when only a forged body is held
    good, other = body(), body()
    r = d.round
    current = hand.other_round(r + 3)
    assert propose(current + 4, lighter(good))
    votes(others, current, PRECOMMIT, good.hash)
    assert W.chain.height == good.header.height - 1 and len(d._failed) == 1      # refused
    count["plafond : corps refusé"] += 1
    assert d.round == current and propose(current, other)
    assert W.chain._pending_raw == other.encode()                  # it votes another block meanwhile
    vote(others[0], current, PREVOTE, NIL)                         # the votes are counted again:
    assert W.chain._pending_raw == other.encode() and len(d._failed) == 1     # the refused body is not tried again
    assert propose(current + 1, good)                              # the good body comes, in another round
    assert W.chain.height == good.header.height - 1
    vote(others[1], current, PREVOTE, NIL)                         # counted again: this time the block is final
    assert W.chain.height == good.header.height
    count["plafond : le bon corps est essayé, pas le refusé"] += 1
    hand.follow(pause=0.9 * timing.block_interval)
    # --- next block: the witness is rounds ahead when a block gathers its commitments in an old round;
    #     the block itself comes last, and is final at once
    good = body()
    r = d.round
    far = hand.other_round(r + 6)
    votes(others[:2], far, PRECOMMIT, NIL)
    assert d.round == far
    votes(others, r + 2, PRECOMMIT, good.hash)
    assert W.chain.height == good.header.height - 1
    assert propose(r + 2, good) and W.chain.height == good.header.height
    count["plafond : le bon corps arrive après les votes"] += 1
    hand.follow(pause=0.9 * timing.block_interval)
    # --- next block: a forged body and the good one under the same id, the forged one first
    good = body()
    r = d.round
    assert propose(r + 1, bare(good)) and propose(r + 2, good)
    votes(others, r + 3, PRECOMMIT, good.hash)
    assert W.chain.height == good.header.height
    count["plafond : le bon corps après le faux"] += 1
    hand.follow(pause=0.9 * timing.block_interval)
    # --- next block: the votes are split, then agree before the delay of the split rings: it rings for nothing
    r = d.round
    if hand.boss(r).address == W.address:
        hand.step(0.2 * timing.block_interval)                     # its turn: it proposes, and votes its block
        agreed = d.proposals[r].block
    else:
        agreed = body()
        assert propose(r, agreed)
    assert d.round == r and d.step == driver_mod.S_PREVOTE and W.chain._pending_raw == agreed.encode()
    vote(others[0], r, PREVOTE, agreed.hash)
    vote(others[1], r, PREVOTE, NIL)
    assert "_timeout_prevote" in hand.alarms() and W.locked_hash is None
    vote(others[2], r, PREVOTE, agreed.hash)
    assert W.locked_hash == agreed.hash and d.step == driver_mod.S_PRECOMMIT
    mark = len(w.events)
    hand.step(timing.prevote + 0.05)
    rung = [e for e in w.events[mark:] if e[0] == "timer" and e[3] == 2]
    assert len(rung) == 1 and rung[0][-3] == [], rung               # it rang, and nothing left the witness
    assert d.round == r and d.step == driver_mod.S_PRECOMMIT
    count["plafond : le délai des votes partagés sonne après l'accord"] += 1
    votes(others[:2], r, PRECOMMIT, agreed.hash)
    assert W.chain.height == agreed.header.height
    hand.follow(pause=0.9 * timing.block_interval)
    # --- a validator signs two votes for one step: the second is not counted, and the proof is kept
    r = d.round
    cheat = others[0]
    assert cheat.address not in W.evidence
    one, two = vote(cheat, r + 1, PRECOMMIT, NIL), vote(cheat, r + 1, PRECOMMIT, h(b"regam/test", b"un autre bloc"))
    assert one[1] is True and two[1] is False and d.round == r
    assert (W.evidence[cheat.address].vote_a, W.evidence[cheat.address].vote_b) == (one[0], two[0])
    assert len(d.precommits[r + 1]) == 1
    count["plafond : double vote, la preuve est gardée"] += 1
    hand.step()
    return hand.finish()


def weights(name, rng, params, folder, timing):
    """Unequal votes: 5 for the witness, then 13, 12 and 6. Of 36, a quorum is 25, a third is 12."""
    hand = Hand(name, rng, params, folder, timing, (5, 13, 12, 6))
    net, w, count = hand.net, hand.w, hand.w.counts
    big, mid, small = hand.vals
    propose, vote, votes, body = hand.propose, hand.vote, hand.votes, hand.body
    W, d = hand.W, hand.d
    assert sum(W.chain.validators.values()) == 36
    r = d.round
    # --- exactly a third of the votes in a later round is not more than a third: the witness stays
    vote(mid, r + 2, PRECOMMIT, NIL)
    vote(mid, r + 2, PREVOTE, NIL)                                  # the same validator twice: counted once
    assert d.round == r
    # --- one more voter, and with it two thirds of the commitments: it joins the round, its last delay armed
    vote(big, r + 2, PRECOMMIT, NIL)
    assert d.round == r + 2 and "_timeout_precommit" in hand.alarms()
    count["poids : rejoint un tour déjà presque fini"] += 1
    # --- that delay ends the round; then the delay of the first round rings, long after its round
    hand.step(timing.precommit + 0.05)
    assert d.round == r + 3
    if d.step == driver_mod.S_PROPOSE:
        hand.step(timing.block_interval + timing.propose)            # the proposal delay of round 0 is over by now
        assert d.round == r + 3 and d.step == driver_mod.S_PROPOSE     # ... and changes nothing in round 3
        count["poids : un délai d'un tour passé ne fait rien"] += 1
        hand.step(timing.propose * 2.5)                             # its own delay: it votes for no block
    assert d.step == driver_mod.S_PREVOTE
    current = d.round
    # --- the votes of the round are split: after a delay, it commits to no block
    vote(big, current, PREVOTE, h(b"regam/test", b"un bloc"))
    vote(mid, current, PREVOTE, NIL)
    assert "_timeout_prevote" in hand.alarms()
    hand.step(timing.prevote + 0.05)
    assert d.step == driver_mod.S_PRECOMMIT and d.round == current
    count["poids : votes partagés"] += 1
    # --- a quorum of votes for the block of a round gone by: too late to attach to it
    old = body()
    assert propose(r + 1, old)
    votes((big, mid), r + 1, PREVOTE, old.hash)
    assert W.locked_hash is None
    count["poids : quorum d'un tour passé"] += 1
    # --- exactly a quorum of commitments (25 of 36) makes a block final
    exact = body()
    if current not in d.proposals:
        assert propose(current, exact)
    else:
        assert propose(current + 1, exact)
    vote(big, current + 5, PRECOMMIT, exact.hash)
    assert W.chain.height == exact.header.height - 1
    vote(mid, current + 5, PRECOMMIT, exact.hash)
    assert W.chain.height == exact.header.height
    count["poids : quorum exact d'engagements"] += 1
    hand.follow()
    # --- next block: the witness votes for no block, the block comes late, and exactly a quorum votes it
    hand.step(timing.block_interval + timing.propose + 0.05)
    r = d.round
    late = body()
    if r in d.proposals:                                            # it was its turn: it voted its own block
        late = d.proposals[r].block
    else:
        assert d.step == driver_mod.S_PREVOTE and propose(r, late)
    vote(big, r, PREVOTE, late.hash)
    assert W.locked_hash is None
    vote(mid, r, PREVOTE, late.hash)
    assert W.locked_hash == late.hash
    count["poids : quorum exact de votes"] += 1
    # --- its turn comes in a later round: it proposes its block again; it restarts; its own proposal
    #     comes back to it before its turn does: it does not propose a second time
    turn = hand.my_round(d.round + 1)
    del hand.sent[:]
    vote(big, turn, PRECOMMIT, NIL)                                 # 13 of 36: more than a third alone
    hand.step()
    assert d.round == turn and hand.sent and len(set(hand.sent)) == 1, (d.round, turn, len(hand.sent))
    again = hand.sent[0]
    assert Proposal.decode(again).block.hash == late.hash and Proposal.decode(again).pol_round == r
    net.restart()
    W, d = hand.W, hand.d
    mark = len(w.events)
    assert hand.tell(again) and turn in d.proposals
    vote(big, turn, PREVOTE, NIL)                                   # 13 of 36 again: it joins that round
    hand.step()
    assert d.round == turn and d.step != driver_mod.S_PROPOSE
    rung = [e for e in w.events[mark:] if e[0] == "timer" and e[3] == 0 and e[5] == turn]
    assert len(rung) == 1 and rung[0][-3] == [], rung               # its turn came, and it sent nothing
    count["poids : sa proposition revenue, il ne repropose pas"] += 1
    votes((big, mid), turn, PRECOMMIT, late.hash)
    assert W.chain.height == late.header.height
    hand.follow()
    hand.step()
    return hand.finish()


def spectator(name, rng, params, folder, timing):
    """A witness without a seat: it follows the rounds, makes blocks final, and never signs."""
    hand = Hand(name, rng, params, folder, timing, (5, 12, 12, 6), spectator=True)
    w, count, vals = hand.w, hand.w.counts, hand.vals
    propose, vote, votes, body = hand.propose, hand.vote, hand.votes, hand.body
    W, d = hand.W, hand.d
    assert not W.is_validator and W.chain.height >= 2             # it followed the first blocks by itself
    assert [W.chain.validators[k.address] for k in vals] == [5, 12, 12, 6]   # of 35, a quorum is 24
    # --- a block proposed, voted, committed in front of it
    block = body()
    r = d.round
    assert propose(r, block) and d.step == driver_mod.S_PREVOTE
    votes(vals[:3], r, PREVOTE, block.hash)
    assert d.step == driver_mod.S_PRECOMMIT and W.locked_hash is None
    votes(vals[:3], r, PRECOMMIT, block.hash)
    assert W.chain.height == block.header.height
    hand.follow()
    # --- no proposal: the votes for no block are already there when its delay rings
    r = d.round
    votes(vals[:3], r, PREVOTE, NIL)
    assert d.step == driver_mod.S_PROPOSE
    hand.step(timing.block_interval + timing.propose + 0.05)
    assert d.step == driver_mod.S_PRECOMMIT and d.round == r
    count["spectateur : suit sans voter"] += 1
    votes(vals[:3], r, PRECOMMIT, NIL)
    assert r == 0 and "_timeout_precommit" in hand.alarms()
    hand.step(timing.precommit + 0.05)
    assert d.round == r + 1
    block = body()
    assert propose(r + 1, block)
    votes(vals[1:], r + 1, PREVOTE, block.hash)
    votes(vals[1:], r + 1, PRECOMMIT, block.hash)
    assert W.chain.height == block.header.height and not W.signed
    hand.follow(pause=0.9 * timing.block_interval)
    # --- next block. One validator with 12 votes of 35: one vote more than a third, enough to be joined
    low, one, two, last = vals
    r = d.round
    vote(last, r + 3, PREVOTE, NIL)
    vote(low, r + 3, PREVOTE, NIL)                                 # 11 of 35: not a third
    assert d.round == r
    vote(one, r + 4, PREVOTE, NIL)                                 # 12 of 35, alone
    assert d.round == r + 4
    count["spectateur : un tiers et une voix"] += 1
    # --- exactly a quorum of commitments (24 of 35), for no block: the last delay of the round is armed;
    #     before it rings the witness is three rounds further: it rings for nothing
    vote(one, r + 4, PRECOMMIT, NIL)
    assert "_timeout_precommit" not in hand.alarms()
    vote(two, r + 4, PRECOMMIT, NIL)
    assert "_timeout_precommit" in hand.alarms()
    vote(two, r + 7, PREVOTE, NIL)
    assert d.round == r + 7
    mark = len(w.events)
    hand.step(timing.precommit + 0.05)
    rung = [e for e in w.events[mark:] if e[0] == "timer" and e[3] == 3 and e[5] == r + 4]
    assert len(rung) == 1 and d.round == r + 7, (rung, d.round)
    count["spectateur : le dernier délai d'un tour passé ne fait rien"] += 1
    # --- exactly a quorum of votes (24 of 35), split between a block and no block: a delay, then no block
    block = body()
    assert propose(r + 7, block) and d.step == driver_mod.S_PREVOTE and "_timeout_prevote" not in hand.alarms()
    vote(one, r + 7, PREVOTE, block.hash)
    assert "_timeout_prevote" in hand.alarms()
    hand.step(timing.prevote + 0.05)
    assert d.step == driver_mod.S_PRECOMMIT and d.round == r + 7
    count["spectateur : votes partagés, un quorum juste"] += 1
    votes((one, two), r + 7, PRECOMMIT, block.hash)                # exactly a quorum again: the block is final
    assert W.chain.height == block.header.height and not W.signed
    hand.follow()
    # --- next block: the last delay of the first round is armed again, as it was three blocks ago
    assert d.round == 0
    votes(vals[:3], 0, PRECOMMIT, NIL)
    assert "_timeout_precommit" in hand.alarms()
    hand.step(timing.precommit + 0.05)
    assert d.round == 1
    count["spectateur : un délai armé de nouveau à un autre bloc"] += 1
    hand.step()
    assert not any(e[-2] for e in w.events)                        # it never signed anything
    return hand.finish()


def disk(name, rng, params, folder, timing):
    """The disk of the witness refuses to keep what it signs, then takes it again: the vote
    it had decided, and could not give, leaves when it is asked again. Never another one."""
    hand = Hand(name, rng, params, folder, timing, (10, 10, 10, 10))
    net, w, vals, count = hand.net, hand.w, hand.vals, hand.w.counts
    propose, votes, body = hand.propose, hand.votes, hand.body
    pause = 0.9 * timing.block_interval
    number = lambda v: w.votes[v.encode()]                           # noqa: E731

    def mine(round_, kind):
        """The vote of the witness for this step, as the driver holds it."""
        table = hand.d.prevotes if kind == PREVOTE else hand.d.precommits
        return table.get(round_, {}).get(hand.W.address)

    def quiet_block():
        """A block as usual: proposed (by the witness if it is its turn), voted by all, final."""
        d, r = hand.d, hand.d.round
        hand.step(0.2 * timing.block_interval)
        if r in d.proposals:
            block = d.proposals[r].block
        else:
            block = body()
            assert propose(r, block)
        votes(vals[:2], r, PREVOTE, block.hash)
        votes(vals[:2], r, PRECOMMIT, block.hash)
        assert hand.W.chain.height == block.header.height
        hand.follow(pause=pause)

    def turn_of(witness):
        """Go to a block whose first round is proposed by the witness, or by another validator."""
        while (hand.boss(0).address == hand.W.address) != witness:
            quiet_block()
        assert hand.d.round == 0 and hand.d.step == driver_mod.S_PROPOSE

    def final(block):
        """The three other validators commit to the block at a round further on: it is final."""
        votes(vals, hand.d.round + 3, PRECOMMIT, block.hash)
        assert hand.W.chain.height == block.header.height
        hand.follow(pause=pause)

    quiet_block()
    # --- the vote for a block: decided while the disk refuses, it leaves when the disk is back
    turn_of(False)
    W, d = hand.W, hand.d
    hand.disk(sign=False, block=False)
    block = body()
    assert propose(0, block) and d.step == driver_mod.S_PREVOTE and mine(0, PREVOTE) is None
    assert W.signed[(hand.height, 0, PREVOTE)] == block.hash and W.storage_error
    assert hand.retry() == [] and hand.retry() == []                 # the disk still refuses
    hand.disk()
    given = hand.retry()
    assert given == [number(mine(0, PREVOTE))] and mine(0, PREVOTE).block_hash == block.hash
    assert hand.retry() == [] and W.storage_error is None            # given once
    count["disque : le vote pour un bloc part au retour du disque"] += 1
    votes(vals[:2], 0, PREVOTE, block.hash)                          # the quorum: it attaches and commits as usual
    assert mine(0, PRECOMMIT).block_hash == block.hash
    votes(vals[:2], 0, PRECOMMIT, block.hash)
    assert W.chain.height == block.header.height
    hand.follow(pause=pause)

    # --- the vote for no block, and with it the quorum: its commitment leaves in the same breath
    turn_of(False)
    hand.disk(sign=False, block=False)
    hand.step(0.1 * timing.block_interval + timing.propose + 0.05)   # no proposal: its delay rings
    assert d.step == driver_mod.S_PREVOTE and mine(0, PREVOTE) is None
    votes(vals[:2], 0, PREVOTE, NIL)
    assert d.step == driver_mod.S_PREVOTE                            # two votes of four: no quorum without its own
    hand.disk()
    given = hand.retry()
    assert given == [number(mine(0, PREVOTE)), number(mine(0, PRECOMMIT))]
    assert mine(0, PREVOTE).block_hash == NIL and mine(0, PRECOMMIT).block_hash == NIL
    count["disque : le vote dû apporte le quorum"] += 1
    votes(vals[:2], 0, PRECOMMIT, NIL)
    hand.step(timing.precommit + 0.05)
    assert d.round == 1
    quiet_block()

    # --- the commitment for no block
    turn_of(False)
    hand.step(0.1 * timing.block_interval + timing.propose + 0.05)
    assert mine(0, PREVOTE).block_hash == NIL
    hand.disk(sign=False, block=False)
    votes(vals[:2], 0, PREVOTE, NIL)                                 # the quorum comes while the disk refuses
    assert d.step == driver_mod.S_PRECOMMIT and mine(0, PRECOMMIT) is None and not d._polka
    assert hand.retry() == []
    hand.disk()
    assert hand.retry() == [number(mine(0, PRECOMMIT))] and mine(0, PRECOMMIT).block_hash == NIL
    assert hand.retry() == []
    count["disque : l'engagement pour aucun bloc part au retour du disque"] += 1
    votes(vals[:2], 0, PRECOMMIT, NIL)
    hand.step(timing.precommit + 0.05)
    assert d.round == 1
    quiet_block()

    # --- only the block it attaches to cannot be kept: its vote left, its commitment did not.
    #     It is asked again for the lock itself.
    turn_of(False)
    block = body()
    assert propose(0, block) and mine(0, PREVOTE).block_hash == block.hash
    hand.disk(sign=True, block=False)
    votes(vals[:2], 0, PREVOTE, block.hash)
    assert d.step == driver_mod.S_PRECOMMIT and mine(0, PRECOMMIT) is None and d._polka
    assert (hand.height, 0, PRECOMMIT) not in W.signed and W.locked_hash == block.hash
    assert hand.retry() == [] and d._polka
    hand.disk()
    assert hand.retry() == [number(mine(0, PRECOMMIT))] and mine(0, PRECOMMIT).block_hash == block.hash
    assert not d._polka and hand.retry() == []
    count["disque : le verrou dû est redemandé"] += 1
    votes(vals[:2], 0, PRECOMMIT, block.hash)
    assert W.chain.height == block.header.height
    hand.follow(pause=pause)

    # --- the block is kept, the signing state is refused: the commitment is decided, and owed
    turn_of(False)
    block = body()
    assert propose(0, block)
    hand.disk(sign=False, block=True)
    votes(vals[:2], 0, PREVOTE, block.hash)
    assert d.step == driver_mod.S_PRECOMMIT and mine(0, PRECOMMIT) is None
    assert W.signed[(hand.height, 0, PRECOMMIT)] == block.hash
    assert hand.retry() == []
    hand.disk()
    assert hand.retry() == [number(mine(0, PRECOMMIT))] and mine(0, PRECOMMIT).block_hash == block.hash
    assert not d._polka
    count["disque : l'engagement décidé part au retour du disque"] += 1
    votes(vals[:2], 0, PRECOMMIT, block.hash)
    assert W.chain.height == block.header.height
    hand.follow(pause=pause)

    # --- the round is left while a vote and a lock are owed: nothing is asked for it afterwards
    turn_of(False)
    block = body()
    assert propose(0, block)
    hand.disk(sign=True, block=False)
    votes(vals[:2], 0, PREVOTE, block.hash)
    assert d._polka and mine(0, PRECOMMIT) is None
    votes(vals[:2], 1, PRECOMMIT, NIL)                               # the others are in the next round
    assert d.round == 1 and not d._polka
    hand.disk()
    assert hand.retry() == [] and (hand.height, 0, PRECOMMIT) not in W.signed
    assert W.locked_hash == block.hash and W.locked_round == 0      # it stays attached to that block
    count["disque : rien n'est redemandé pour un tour quitté"] += 1
    final(block)

    # --- its own proposal while the disk refuses: lost for the round, which goes on without a block
    turn_of(True)
    hand.disk(sign=False, block=False)
    mark = len(w.events)
    hand.step(0.2 * timing.block_interval)                           # its turn: it has nothing to send
    assert d.step == driver_mod.S_PROPOSE and 0 not in d.proposals
    assert (hand.height, 0, PROPOSAL) in W.signed
    hand.disk()
    assert hand.retry() == [] and d.step == driver_mod.S_PROPOSE     # a proposal is not asked again
    hand.step(timing.propose + 0.05)
    assert mine(0, PREVOTE).block_hash == NIL
    assert not any(o[0] == "P" for e in w.events[mark:] for o in e[-3])
    count["disque : sa proposition perdue pour le tour"] += 1
    votes(vals[:2], 0, PREVOTE, NIL)
    votes(vals[:2], 0, PRECOMMIT, NIL)
    hand.step(timing.precommit + 0.05)
    assert d.round == 1
    quiet_block()

    # --- it voted, then restarted: back before the step of the vote, nothing is "owed"
    turn_of(False)
    block = body()
    assert propose(0, block)
    voted = mine(0, PREVOTE)
    net.restart()
    W, d = hand.W, hand.d
    assert d.step == driver_mod.S_PROPOSE and W.signed[(hand.height, 0, PREVOTE)] == block.hash
    assert hand.retry() == []                                        # not before its step
    assert propose(0, block)                                         # the proposal again: its vote is the one it gave
    assert mine(0, PREVOTE).block_hash == voted.block_hash == block.hash
    count["disque : un vote donné avant un redémarrage n'est pas dû"] += 1
    votes(vals[:2], 0, PREVOTE, block.hash)
    votes(vals[:2], 0, PRECOMMIT, block.hash)
    assert W.chain.height == block.header.height
    hand.follow()
    hand.step()
    return hand.finish()


def finish(sim, net):
    out = {"name": sim.name, "genesis": sim.genesis.to_json(), "genesis_hash": sim.chain.genesis_hash.hex(),
           "rules": dict(sim.rules), "create_fees": [[a, str(b)] for a, b in sim.fees],
           "timing": [net.t.block_interval, net.t.propose, net.t.prevote, net.t.precommit, net.t.gossip],
           "max_held_bytes": [[0, MAX_HELD]], "heights": net.nodes[0].chain.height}
    out.update(net.w.output())
    return out, net.w.counts


# What the witness must have gone through at least once in the set kept in the repository.
EXPECTED = (
    "start", "restart", "timer", "vote", "proposal", "blocks", "regossip", "tx", "retry", "disk",
    "délai : propose", "délai : timeout_propose", "délai : timeout_prevote", "délai : timeout_precommit",
    "sortie : un bloc neuf", "sortie : un bloc déjà voté", "sortie : un vote pour un bloc",
    "sortie : un vote blanc", "sortie : un bloc final", "rattrapage : blocs pris",
    "vote : pris", "vote : laissé", "proposition : prise", "proposition : laissée",
    "réseau : un double vote, la preuve en main du témoin", "réseau : un bloc porte la preuve d'un double vote",
    "plafond : le compte est rétabli à l'arrivée", "plafond : le tour courant fait de la place",
    "plafond : des votes qu'un pilote laisse",
    "plafond : saut de tour", "plafond : un identifiant revient", "plafond : les vieux tours font de la place",
    "plafond : bloc tenu", "plafond : le bloc tenu est pris sans place", "plafond : le bloc tenu reprend sa place",
    "plafond : le bloc tenu est final sans être gardé", "plafond : corps refusé",
    "plafond : le bon corps est essayé, pas le refusé",
    "plafond : le bon corps arrive après les votes", "plafond : le bon corps après le faux",
    "plafond : le délai des votes partagés sonne après l'accord", "plafond : double vote, la preuve est gardée",
    "poids : rejoint un tour déjà presque fini", "poids : votes partagés", "poids : quorum d'un tour passé",
    "poids : quorum exact d'engagements", "poids : quorum exact de votes",
    "poids : sa proposition revenue, il ne repropose pas", "spectateur : suit sans voter",
    "spectateur : un tiers et une voix", "spectateur : le dernier délai d'un tour passé ne fait rien",
    "spectateur : votes partagés, un quorum juste", "spectateur : un délai armé de nouveau à un autre bloc",
    "disque : le vote pour un bloc part au retour du disque", "disque : le vote dû apporte le quorum",
    "disque : l'engagement pour aucun bloc part au retour du disque", "disque : le verrou dû est redemandé",
    "disque : l'engagement décidé part au retour du disque", "disque : rien n'est redemandé pour un tour quitté",
    "disque : sa proposition perdue pour le tour", "disque : un vote donné avant un redémarrage n'est pas dû",
)


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--sortie", default=os.path.join(here, "regam-core", "tests", "vecteurs-tours.json.gz"))
    ap.add_argument("--graine", type=int, default=7342)
    ap.add_argument("--detail", action="store_true", help="les comptes de ce que le témoin a traversé")
    args = ap.parse_args()
    rng = random.Random(args.graine)
    base = dict(epoch_blocks=10, committee_min=3, max_block_txs=8, puzzle_log_n=4, puzzle_r=1, puzzle_bits=2,
                unbonding_blocks=7, max_unbonding_entries=3, block_time_ms=1000)
    timing = Timing(block_interval=1.0, propose=2.0, prevote=1.0, precommit=1.0, gossip=1.0)
    never = {r: NEVER for r in ("contracts", "contract_receipts", "polw2", "call_tokens", "deposit_shares")}
    real_now = driver_mod._now_ms
    try:
        with tempfile.TemporaryDirectory() as folder:
            runs = [
                # four validators of equal weight, every rule from the first block
                live("égal", rng, Params(**base), None, (10, 10, 10, 10),
                     ["calme", "calme", "proposeur_coupe", "lent", "engagements_perdus", "temoin_coupe",
                      "redemarrage", "sans_proposition", "faux_messages", "proposition_tardive", "horloge",
                      "votes_perdus_temoin", "redemarrage_tardif", "temoin_coupe_long", "calme", "lent",
                      "verrou_du_temoin", "double_vote", "calme"], folder, timing),
                # unequal weights (the witness has 5 votes of 25), the rules of the mainnet today
                live("inégal", rng, Params(**base), {**never, "tokens": 5, "mandate_lock": 4}, (5, 10, 7, 3),
                     ["calme", "proposeur_coupe", "temoin_coupe", "lent", "engagements_perdus",
                      "proposition_tardive", "calme", "sans_proposition", "lent", "calme"], folder, timing,
                     tokens_from=5, contracts_on=False),
                # the memory of held blocks at its ceiling
                ceiling("plafond", rng, Params(**base), folder, timing),
                # unequal votes, at the exact bounds of a third and of a quorum
                weights("poids", rng, Params(**base), folder, timing),
                # a node without a seat
                spectator("spectateur", rng, Params(**base), folder, timing),
                # the disk of the witness refuses what it signs, then takes it again
                disk("disque", rng, Params(**base), folder, timing),
            ]
    finally:
        driver_mod._now_ms, driver_mod.MAX_HELD_BYTES = real_now, MAX_HELD
    counts = collections.Counter()
    for _, c in runs:
        counts.update(c)
    missing = [m for m in EXPECTED if not counts[m]]
    assert not missing or args.graine != 7342, f"jamais vu par le témoin : {missing}"
    if missing:
        print(f"note : jamais vu par le témoin avec cette graine : {missing}")
    data = {"chains": [r[0] for r in runs], "counts": dict(sorted(counts.items()))}
    with (gzip.open if args.sortie.endswith(".gz") else open)(args.sortie, "wt") as f:
        json.dump(data, f, separators=(",", ":"))
    print(f"{args.sortie} : {os.path.getsize(args.sortie) // 1024} Ko, "
          f"{sum(r[0]['heights'] for r in runs)} blocs sur {len(runs)} chaînes, "
          f"{sum(len(r[0]['events']) for r in runs)} événements pour le témoin, "
          f"{sum(len(r[0]['votes']) for r in runs)} votes, {sum(len(r[0]['txs']) for r in runs)} transactions")
    if args.detail:
        for name, n in sorted(counts.items()):
            print(f"  {n:5d}  {name}")


if __name__ == "__main__":
    main()
