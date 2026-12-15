#!/usr/bin/env python3
"""Vecteurs des règles du vote (regam/node.py) pour le code Rust.

Auteur : Aziz Mernissi

Deux petits réseaux Python vivent quelques dizaines de blocs. Le premier validateur de
chacun est le témoin : tout ce qu'on lui demande est noté avec ce qu'il répond. Une
proposition reçue et son vote, un quorum de votes et son engagement, un bloc final et son
certificat, le vote d'un autre, une proposition qu'il fait lui-même, un bloc qu'il compose.
Après chaque demande : son état (à quel bloc il est attaché, ce qu'il a signé, les preuves
de double vote qu'il garde) et le contenu exact de ses deux fichiers de signature.

Le réseau ne fait pas que des blocs sans histoire. Il y a des tours perdus, des blocs
proposés une seconde fois avec leur preuve, un validateur attaché à un bloc que les autres
abandonnent, des propositions fausses ou mal signées, un bloc au bon titre et au mauvais
contenu, des certificats insuffisants, des redémarrages au milieu d'un tour, un fichier de
signature abîmé, un double vote puni, des votes arrivés en retard, une époque sans siège.

Rust rejoue le tout avec la clé du témoin (rust/regam-core/tests/vote.rs) et doit répondre
la même chose à chaque ligne : les mêmes blocs à l'octet près, les mêmes votes, le même
état, les mêmes fichiers. Les signatures du témoin diffèrent (Python tire un aléa, Rust
non) : celles de Rust sont vérifiées, pas comparées.

    python3 rust/vecteurs_vote.py            -> rust/regam-core/tests/vecteurs-vote.json.gz
"""
import argparse
import base64
import collections
import gzip
import json
import os
import random
import sys
import tempfile
from dataclasses import replace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from vecteurs_regles import Sim, key                                   # noqa: E402

from regam import UNIT, Node, Params, mempool                          # noqa: E402
from regam.block import (NIL, PRECOMMIT, PREVOTE, Block, Commit, Evidence, Proposal,  # noqa: E402
                         proposal_hash)
from regam.chain import BlockError, CertificateError                   # noqa: E402
from regam.codec import Writer                                         # noqa: E402
from regam.consensus import make_vote, select_proposer                 # noqa: E402
from regam.crypto import h, verify                                     # noqa: E402
from regam.mempool import MempoolError                                 # noqa: E402
from regam.transaction import TICKET, stake, transfer, unstake                  # noqa: E402
from regam.upgrades import NEVER                                       # noqa: E402

ROUNDS_TOLD = 6          # at each height: who proposes in the first rounds


def b64(data):
    return base64.b64encode(data).decode()


def digest(data):
    return h(b"regam/test", data).hex()[:16]


def kept_block(height, round_, block, votes):
    """The file that keeps the block a validator is attached to, as the node writes it."""
    w = Writer().u64(height).u32(round_).var(block.encode()).u32(len(votes))
    for vote in votes:
        w.raw(vote.encode())
    return w.done()


class Witness:
    """Everything the first node is asked, and what it answers."""

    def __init__(self, sim, path):
        self.sim, self.path = sim, path
        self.txs, self.votes, self.blocks = {}, {}, {}     # each one once, by its number
        self.events, self.last = [], None
        self.counts = collections.Counter()
        self.attach(sim.net.nodes[0])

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
        assert Proposal.decode(p.encode()).encode() == p.encode()
        return [p.height, p.round, self.block(p.block), p.pol_round, [self.vote(v) for v in p.pol],
                p.proposer.hex(), b64(p.signature), digest(p.encode())]

    def said(self, vote):
        """A vote of the witness: its content. Its signature is checked, not kept."""
        if vote is None:
            return None
        node = self.node
        assert vote.validator == node.address and verify(node.kp.public, vote.sign_hash, vote.signature)
        assert (vote.chain_id, vote.shard_id) == (self.sim.cid, 0)
        return [vote.height, vote.round, vote.kind, vote.block_hash.hex()]

    # ----------------------------------------------------------------- state
    def state(self):
        n, c = self.node, self.node.chain
        text = block = None
        if os.path.exists(self.path):
            with open(self.path) as f:
                text = f.read()
        if os.path.exists(self.path + ".block"):
            with open(self.path + ".block", "rb") as f:
                block = digest(f.read())
        members = b"".join(a + votes.to_bytes(4, "big") for a, votes in sorted(c.validators.items()))
        return [c.height, c.tip_hash.hex()[:16], c.tip_round,
                [self.vote(c.tip_votes[a]) for a in sorted(c.tip_votes)],
                digest(members), n.is_validator,
                n.locked_hash.hex() if n.locked_hash else "", n.locked_round,
                n.valid_block.hash.hex() if n.valid_block else "", n.valid_round,
                [self.vote(v) for v in n.valid_polka],
                [[hh, r, k, v.hex()[:16]] for (hh, r, k), v in n.signed.items()],
                [[self.vote(e.vote_a), self.vote(e.vote_b)] for e in n.evidence.values()],
                len(n.seen), len(n.mempool),
                digest(c._pending_raw) if c._pending_raw else "",
                text, block]

    def note(self, *event):
        state = self.state()
        self.events.append([*event, None if state == self.last else state])
        self.last = state
        self.counts[event[0]] += 1

    # ------------------------------------------------- the node, listened to
    def attach(self, node):
        """Put the recorder between the network and the node."""
        self.node = node
        node.sign_state_path = self.path
        w, cls = self, type(node)
        add, tip_vote = node.mempool.add, node.chain.add_tip_vote

        def offered(tx):
            try:
                add(tx)
            except MempoolError as e:
                w.note("tx", w.tx(tx), str(e))
                raise
            w.note("tx", w.tx(tx), "")

        def propose(round_, now_ms):
            p = cls.propose(node, round_, now_ms)
            w.note("propose", round_, now_ms, None if p is None else
                   [w.block(p.block), p.pol_round, [w.vote(v) for v in p.pol], node.check_proposal(p)])
            if p is not None:
                w.counts["propose: " + ("un bloc déjà voté" if p.pol_round >= 0 else "un bloc neuf")] += 1
                assert verify(node.kp.public, proposal_hash(w.sim.cid, p.height, p.round, p.block.hash,
                                                            p.pol_round), p.signature)
            else:
                w.counts["propose: rien"] += 1
            return p

        def on_proposal(p, now_ms=None):
            vote = cls.on_proposal(node, p, now_ms)
            w.note("proposal", w.proposal(p), now_ms, w.said(vote))
            w.counts["proposal: " + ("pas de vote" if vote is None else "vote blanc" if vote.block_hash == NIL
                                     else "vote pour un autre bloc" if vote.block_hash != p.block.hash
                                     else "vote pour le bloc")] += 1
            return vote

        def on_polka(block, round_, prevotes):
            prevotes = tuple(prevotes)
            vote = cls.on_polka(node, block, round_, prevotes)
            w.note("polka", w.block(block), round_, [w.vote(v) for v in prevotes], w.said(vote))
            w.counts["polka: " + ("rien" if vote is None else "engagement blanc" if vote.block_hash == NIL
                                  else "engagement")] += 1
            return vote

        def on_commit(block, commit):
            told = [w.block(block), [commit.height, commit.round, commit.block_hash.hex(),
                                     [w.vote(v) for v in commit.votes]]]
            try:
                cls.on_commit(node, block, commit)
            except CertificateError as e:
                w.note("commit", *told, "certificate: " + str(e))
                w.counts["commit: certificat refusé"] += 1
                raise
            except BlockError as e:
                w.note("commit", *told, "block: " + str(e))
                w.counts["commit: bloc refusé"] += 1
                raise
            w.note("commit", *told, "")

        def observe_vote(vote):
            before = len(node.evidence), [e.encode() for e in node.evidence.values()]
            ok = cls.observe_vote(node, vote)
            w.note("vote", w.vote(vote), ok)
            after = len(node.evidence), [e.encode() for e in node.evidence.values()]
            w.counts["vote: " + ("refusé" if not ok else "preuve de double vote" if after != before
                                 else "noté")] += 1
            return ok

        def sign_nil(round_, kind):
            vote = cls.sign_nil(node, round_, kind)
            w.note("nil", round_, kind, w.said(vote))
            w.counts["nil: " + ("rien" if vote is None else "blanc" if vote.block_hash == NIL
                                else "le premier vote, redit")] += 1
            return vote

        def add_tip_vote(vote):
            ok = tip_vote(vote)
            w.note("tipvote", w.vote(vote), ok)
            w.counts["tipvote: " + ("pris" if ok else "refusé")] += 1
            return ok

        node.mempool.add = offered
        node.propose, node.on_proposal, node.on_polka, node.on_commit = propose, on_proposal, on_polka, on_commit
        node.observe_vote, node.sign_nil = observe_vote, sign_nil
        node.chain.add_tip_vote = add_tip_vote

    # ------------------------------------------------- asked by the scenario
    def check(self, p):
        ok = self.node.check_proposal(p)
        self.note("check", self.proposal(p), ok)
        return ok

    def who(self):
        c = self.node.chain
        self.note("who", [select_proposer(c.validators, c.tip_hash, c.height + 1, r).hex()
                          for r in range(ROUNDS_TOLD)])

    def build(self, candidates, evidence, timestamp_ms):
        """A block the witness composes from what it is handed, in that order."""
        candidates, evidence = list(candidates), list(evidence)
        node = self.node
        block = node.chain.build_block(candidates, evidence, node.address, timestamp_ms)
        self.note("build", [self.tx(t) for t in candidates],
                  [[self.vote(e.vote_a), self.vote(e.vote_b)] for e in evidence], timestamp_ms, self.block(block))
        self.counts["build: transactions laissées"] += len(candidates) - len(block.txs)
        self.counts["build: preuves laissées"] += len(evidence) - len(block.evidence)
        self.counts["build: preuves prises"] += len(block.evidence)
        return block

    def restart(self):
        """The witness stops and starts again: a new node, from what is on disk."""
        sim, old = self.sim, self.node
        assert not any(sim.rules.values()), "a restart replays the chain with the rules of an unlisted network"
        node = Node(sim.genesis, old.kp, store=old.chain.store, name=old.name, sign_state_path=self.path)
        node.chain.state.activations = dict(sim.rules)
        node.chain.state.create_fees = sim.fees
        assert node.chain.tip_hash == old.chain.tip_hash
        sim.net.nodes[sim.net.nodes.index(old)] = node
        sim.net._by_addr[node.address] = node
        sim.chain = node.chain
        self.attach(node)
        self.note("restart")
        return node

    def damage(self, how, *parts):
        """The file that keeps the attached block, lost or spoiled."""
        path = self.path + ".block"
        if how == "gone":
            os.remove(path)
            self.note("damage", "gone")
        elif how in ("cut", "more"):
            with open(path, "rb") as f:
                data = f.read()
            with open(path, "wb") as f:
                f.write(data[:-1] if how == "cut" else data + b"\0")
            self.note("damage", how)
        else:
            height, round_, block, votes = parts
            with open(path, "wb") as f:
                f.write(kept_block(height, round_, block, votes))
            self.note("damage", "write", height, round_, self.block(block), [self.vote(v) for v in votes])

    def output(self):
        blocks = [parts for _, parts in sorted(self.blocks.values())]
        return {"seed": self.node.kp.seed().hex(),
                "queue": [self.node.mempool.max_size, self.node.mempool.max_per_sender],
                "gap_expiry": mempool.GAP_EXPIRY_BLOCKS,
                "txs": [b64(raw) for raw in self.txs], "votes": [b64(raw) for raw in self.votes],
                "blocks": blocks, "events": self.events}


class Rig:
    """The network, driven one step at a time: who hears what is chosen at each step."""

    def __init__(self, sim, rng, folder, rest=()):
        self.sim, self.rng, self.p = sim, rng, sim.p
        self.w = Witness(sim, os.path.join(folder, sim.name + ".json"))
        self.rest = set(rest)                      # epochs in which the witness does not mine
        self.outsider = key(rng)                   # a key the chain does not know
        self.bystander = key(rng)                  # an account that made a deposit once, and took it back

    # ------------------------------------------------------------------ helpers
    @property
    def nodes(self):
        return self.sim.net.nodes

    @property
    def W(self):
        return self.nodes[0]

    @property
    def others(self):
        return self.nodes[1:]

    @property
    def height(self):
        return self.W.chain.height + 1

    def now(self):
        return self.W.chain.tip.timestamp_ms + self.p.block_time_ms + self.rng.choice((0, 0, 0, 700))

    def who(self, round_):
        c = self.W.chain
        return self.sim.net._by_addr[select_proposer(c.validators, c.tip_hash, c.height + 1, round_)]

    def first_round(self, start, mine):
        """The first round from `start` that the witness proposes (or does not)."""
        return next(r for r in range(start, start + 400) if (self.who(r) is self.W) == mine)

    def signed(self, by, round_, block, pol_round=-1, pol=(), height=None, name=None):
        """A proposal put together by hand, signed with the key of `by`."""
        height = self.height if height is None else height
        sig = by.kp.sign(proposal_hash(self.sim.cid, height, round_, block.hash, pol_round))
        return Proposal(height, round_, block, pol_round, tuple(pol), name or by.address, sig)

    def ballot(self, node, round_, kind, block_hash, height=None, chain_id=None, shard=0):
        kp = getattr(node, "kp", node)
        return make_vote(kp, self.sim.cid if chain_id is None else chain_id, shard,
                         self.height if height is None else height, round_, kind, block_hash)

    def cast(self, votes, to=None):
        for vote in votes:
            for node in to or self.nodes:
                node.observe_vote(vote)

    def prevotes(self, p, now, nodes=None, heard_by=None):
        votes = [v for n in nodes or self.nodes if (v := n.on_proposal(p, now)) is not None]
        self.cast(votes, heard_by)
        return votes

    def precommits(self, block, round_, polka, nodes=None, heard_by=None):
        votes = [v for n in nodes or self.nodes if (v := n.on_polka(block, round_, polka)) is not None]
        self.cast(votes, heard_by)
        return votes

    def final(self, block, round_, votes):
        commit = Commit(self.height, round_, block.hash, tuple(votes))
        height = self.height
        for node in self.nodes:
            node.on_commit(block, commit)
        self.sim.net._next_round.pop(height, None)
        return commit

    def mine(self, users=()):
        epoch, _ = self.sim.ref().chain.mining_info()
        keys = [(k, True) for i, k in enumerate(self.sim.vkeys) if i or epoch not in self.rest]
        self.sim.mine(keys + [(k, False) for k in users])

    # ---------------------------------------------------------------- scenarios
    def normal(self, **kw):
        """A height as the in-process network runs it: everybody hears everything."""
        return self.sim.net.step(now_ms=self.now(), max_rounds=60, **kw)

    def no_seat(self):
        """An epoch in which the witness has no seat: it follows, and signs nothing."""
        W = self.W
        assert not W.is_validator
        assert W.sign_nil(0, PREVOTE) is None and W.sign_nil(0, PRECOMMIT) is None
        self.normal()
        assert not W.signed

    def idle_then_normal(self):
        """A round in which no proposal comes: everybody votes for no block."""
        W = self.W
        for kind in (PREVOTE, PRECOMMIT):
            self.cast([v for n in self.nodes if (v := n.sign_nil(0, kind)) is not None])
        assert W.sign_nil(0, PREVOTE).block_hash == NIL
        self.sim.net._next_round[self.height] = 1
        self.normal()

    def relock(self):
        """The quorum forms and the commitments are lost: the block comes back in a later
        round, proposed by the witness with the votes that prove it."""
        W, now = self.W, self.now()
        r = self.first_round(0, mine=False)
        p = self.who(r).propose(r, now)
        polka = self.prevotes(p, now)
        self.precommits(p.block, r, polka)                      # ... lost on the way
        k = self.first_round(r + 1, mine=True)
        again = W.propose(k, now + 900)
        assert again.block.hash == p.block.hash and again.pol_round == r and again.pol == tuple(polka)
        assert W.propose(k, now + 950).block.hash == p.block.hash     # asked twice: the same
        polka = self.prevotes(again, now + 900)
        assert len(polka) == len(self.nodes) and all(v.block_hash == p.block.hash for v in polka)
        self.final(p.block, k, self.precommits(p.block, k, polka))

    def refusals(self):
        """Proposals that deserve no vote, or a vote for no block."""
        W, now, height, drift = self.W, self.now(), self.height, self.p.max_clock_drift_ms
        boss = self.who(0)
        late = boss.propose(0, now + drift + 1)                 # a block dated one millisecond too far ahead
        block = late.block
        assert block.header.timestamp_ms == now + drift + 1
        stranger = next(n for n in self.others if n is not boss)
        for p in (self.signed(boss, 0, block, height=height + 1),             # signed for another height
                  Proposal(height + 1, 0, block, -1, (), boss.address, late.signature),      # ... or only said to be
                  self.signed(stranger, 0, block),                            # not the proposer of the round
                  self.signed(stranger, 0, block, name=boss.address),         # its name, another's signature
                  Proposal(height, 0, block, -1, (), stranger.address, late.signature),      # its signature, another's name
                  Proposal(height, 0, block, 0, (), boss.address, late.signature),           # signed without that proof
                  Proposal(height, 9, block, -1, (), self.who(9).address, late.signature)):  # ... for another round
            assert not self.w.check(p) and W.on_proposal(p, now) is None
        assert self.w.check(late) and W.on_proposal(late, now).block_hash == NIL
        boss = self.who(1)
        edge = boss.propose(1, now + drift)                     # as far ahead as the clocks may differ
        assert edge.block.header.timestamp_ms == now + drift
        assert W.on_proposal(edge, now).block_hash == edge.block.hash
        boss = self.who(2)
        late = boss.propose(2, now + 60_000)
        assert W.on_proposal(late).block_hash == late.block.hash                 # no clock given: no check
        boss = self.who(3)
        p = boss.propose(3, now)
        wrong = Block(replace(p.block.header, state_root=h(b"regam/test", b"racine")), p.block.txs,
                      p.block.evidence, (), p.block.votes)
        assert W.on_proposal(self.signed(boss, 3, wrong), now).block_hash == NIL     # does not execute
        boss = self.who(4)
        p = boss.propose(4, now)
        assert p.block.votes
        lighter = Block(p.block.header, p.block.txs, p.block.evidence, (), p.block.votes[:-1])
        forged = Proposal(height, 4, lighter, -1, (), boss.address, p.signature)     # good title, other content
        assert self.w.check(forged) and W.on_proposal(forged, now).block_hash == NIL
        assert W.on_proposal(p, now).block_hash == NIL                           # the first vote stands
        for r in range(5):
            assert W.sign_nil(r, PRECOMMIT).block_hash == NIL
        self.sim.net._next_round[height] = 5
        self.normal()

    def double(self):
        """A proposer that proposes two blocks for one round."""
        W, now = self.W, self.now()
        r = self.first_round(0, mine=False)
        boss = self.who(r)
        first = boss.propose(r, now)
        second = self.signed(boss, r, boss.chain.build_block([], [], boss.address, now + 1))
        assert second.block.hash != first.block.hash
        assert W.on_proposal(first, now).block_hash == first.block.hash
        assert W.on_proposal(second, now).block_hash == first.block.hash          # its first vote, again
        assert W.sign_nil(r, PREVOTE).block_hash == first.block.hash
        # the others heard the second only: its quorum forms without the witness
        polka = self.prevotes(second, now, self.others)
        votes = self.precommits(second.block, r, polka)
        assert len(votes) == len(self.nodes) and W.locked_hash == second.block.hash
        self.final(second.block, r, votes)

    def late_polka(self):
        """The quorum reaches the witness after its timer: it already committed to no block."""
        W, now = self.W, self.now()
        r = self.first_round(0, mine=False)
        p = self.who(r).propose(r, now)
        polka = self.prevotes(p, now)
        assert W.sign_nil(r, PRECOMMIT).block_hash == NIL
        vote = W.on_polka(p.block, r, polka)
        assert vote.block_hash == NIL and W.locked_hash == p.block.hash           # attached all the same
        votes = self.precommits(p.block, r, polka, self.others)
        self.cast([vote])
        self.final(p.block, r, votes)
        block = self.w.build(W.mempool.select(W.chain.next_base_fee(), 100), [], self.now())
        assert W.address not in {v.validator for v in block.votes}       # its own absence, counted by itself

    def forgeries(self):
        """A block with the right title and another content; certificates that prove nothing."""
        W, sim, now, height = self.W, self.sim, self.now(), self.height
        r = self.first_round(0, mine=False)
        boss = self.who(r)
        boss.submit_tx(transfer(sim.users[4], sim.users[5].address, UNIT, boss.mempool.pending_nonce(
            sim.users[4].address), sim.fee, sim.cid))
        p = boss.propose(r, now)
        block = p.block
        assert block.txs and block.votes
        polka = self.prevotes(p, now)
        lighter = Block(block.header, block.txs[:-1], block.evidence, (), block.votes)
        assert W.on_polka(lighter, r, polka) is None and W.locked_hash is None
        assert W.on_polka(block, r, polka[:2]) is None                            # not a quorum
        assert W.on_polka(block, r + 1, polka) is None                            # votes of another round
        votes = self.precommits(block, r, polka)
        good = tuple(votes)
        bare = Block(block.header, block.txs, block.evidence, (), ())
        before = W.chain.store.get(height - 1)
        for bad_block, bad_commit, kind in (
                (Block.decode(before[0]), Commit.decode(before[1]), CertificateError),      # the block before, again
                (lighter, Commit(height, r, block.hash, good), BlockError),
                (bare, Commit(height, r, block.hash, good), BlockError),
                (block, Commit(height, r, block.hash, good[:2]), CertificateError),
                (block, Commit(height, r + 1, block.hash, good), CertificateError),
                (block, Commit(height, r, block.hash, tuple(polka)), CertificateError),
                (block, Commit(height + 1, r, block.hash, good), CertificateError),
                (block, Commit(height, r, NIL, good), CertificateError)):
            try:
                W.on_commit(bad_block, bad_commit)
            except kind as e:
                assert (kind is CertificateError) == isinstance(e, CertificateError)
            else:
                raise AssertionError("un bloc faux est passé")
            assert W.chain.height == height - 1 and W.locked_hash == block.hash
        self.final(block, r, votes)

    def late_votes(self):
        """A block made final without the vote of a slow validator: the vote arrives after."""
        W, now, height = self.W, self.now(), self.height
        r = self.first_round(1, mine=False)                     # not the first round: the round counts
        p = self.who(r).propose(r, now)
        polka = self.prevotes(p, now)
        votes = self.precommits(p.block, r, polka)
        slow_node = self.others[-1]
        slow = next(v for v in votes if v.validator == slow_node.address)
        x, y = h(b"regam/test", b"x"), h(b"regam/test", b"y")
        early = self.ballot(self.others[0], 9, PREVOTE, x)
        assert W.observe_vote(early)
        self.final(p.block, r, [v for v in votes if v is not slow])
        # a second, different vote for the height that just ended: nothing is remembered of it
        assert W.observe_vote(self.ballot(self.others[0], 9, PREVOTE, y, height=height)) and not W.evidence
        mine = next(v for v in votes if v.validator == W.address)
        for vote in (self.ballot(slow_node, r, PREVOTE, p.block.hash, height=height),
                     self.ballot(slow_node, r - 1, PRECOMMIT, p.block.hash, height=height),
                     self.ballot(slow_node, r, PRECOMMIT, NIL, height=height),
                     self.ballot(slow_node, r, PRECOMMIT, p.block.hash, height=height + 1),
                     replace(slow, signature=mine.signature),
                     self.ballot(self.outsider, r, PRECOMMIT, p.block.hash, height=height),
                     mine):
            assert not W.chain.add_tip_vote(vote)
        waiting = W.mempool.select(W.chain.next_base_fee(), 100)
        block = self.w.build(waiting, [], self.now())           # without the slow one: its absence is counted
        assert len(block.votes) == len(votes) - 1
        assert W.chain.add_tip_vote(slow) and not W.chain.add_tip_vote(slow)
        for node in self.others:
            node.chain.add_tip_vote(slow)
        behind = W.chain.tip.timestamp_ms - 5_000              # its clock is late: the block is dated after the tip
        block = self.w.build(W.mempool.select(W.chain.next_base_fee(), 100), [], behind)
        assert len(block.votes) == len(votes)
        assert block.header.timestamp_ms == W.chain.tip.timestamp_ms + self.p.block_time_ms

    def restart_locked(self):
        """The witness restarts after its vote, after its commitment, after its proposal."""
        w, now = self.w, self.now()
        r = self.first_round(0, mine=False)
        boss = self.who(r)
        p = boss.propose(r, now)
        vote = self.W.on_proposal(p, now)
        W = w.restart()
        assert W.signed and W.on_proposal(p, now).block_hash == vote.block_hash == p.block.hash
        other = self.signed(boss, r, boss.chain.build_block([], [], boss.address, now + 1))
        assert W.on_proposal(other, now).block_hash == p.block.hash
        polka = [vote] + self.prevotes(p, now, self.others)
        first = W.on_polka(p.block, r, polka)
        for node in self.others:
            node.on_polka(p.block, r, polka)                    # they attach too; all commitments are lost
        W = w.restart()
        assert W.locked_hash == p.block.hash and W.valid_block.hash == p.block.hash and W.valid_polka == tuple(polka)
        assert W.sign_nil(r, PRECOMMIT).block_hash == first.block_hash == p.block.hash
        k = self.first_round(r + 1, mine=True)
        again = W.propose(k, now + 900)
        assert again.block.hash == p.block.hash and again.pol_round == r
        W = w.restart()
        same = W.propose(k, now + 990)
        assert same is not None and same.block.encode() == p.block.encode() and same.pol == tuple(polka)
        polka = self.prevotes(same, now + 900)
        self.final(p.block, k, self.precommits(p.block, k, polka))
        W = w.restart()                                         # after the end: the old lock means nothing
        assert W.locked_hash is None and not W.signed and W.chain.height == p.height

    def restart_after_proposing(self):
        """The witness proposes, restarts, and is asked to propose again for the same round."""
        w, now = self.w, self.now()
        k = self.first_round(0, mine=True)
        p = self.W.propose(k, now)
        assert p.pol_round == -1
        W = w.restart()
        assert W.propose(k, now + 5) is None                    # never a second block for one round
        polka = self.prevotes(p, now)                           # the first one travelled: it is voted
        self.final(p.block, k, self.precommits(p.block, k, polka))

    def lost_block(self):
        """The witness is attached to a block and the file that keeps the block is spoiled."""
        w, now, height = self.w, self.now(), self.height
        r0 = self.first_round(0, mine=False)
        p = self.who(r0).propose(r0, now)
        first = self.prevotes(p, now)
        self.precommits(p.block, r0, first)                     # everyone attached; commitments lost
        r = self.first_round(r0 + 1, mine=False)
        boss = self.who(r)
        again = boss.propose(r, now + 900)                      # the block comes back: attached again, lost again
        assert again.block.hash == p.block.hash and again.pol_round == r0
        polka = self.prevotes(again, now + 900)
        self.precommits(p.block, r, polka)
        other = boss.chain.build_block([], [], boss.address, now + 1)
        twins = [self.ballot(n, r, PREVOTE, other.hash) for n in self.others]    # a quorum for another block, same round
        good = ("write", height, r, p.block, polka)
        for how in (("more",),                                  # something after the end
                    good,
                    ("cut",),                                   # the end is missing
                    ("write", height, r, p.block, polka[:2]),   # votes that are no quorum
                    ("write", height, r0, p.block, first),      # the quorum of the earlier round
                    ("write", height, r + 1, p.block, polka),   # another round
                    ("write", height + 1, r, p.block, polka),   # another height
                    ("write", height, r, other, polka),         # another block, with these votes
                    ("write", height, r, other, twins),         # another block, with a quorum of its own
                    good,                                       # the right one, written again
                    ("gone",)):
            w.damage(*how)
            W = w.restart()
            assert W.locked_hash == p.block.hash and W.locked_round == r
            assert (W.valid_block is not None) == (how == good), how[:3]
        k = self.first_round(r + 1, mine=True)
        fresh = W.propose(k, now + 1800)                        # it lost the block: it can only make a new one
        assert fresh.pol_round == -1 and fresh.block.hash != p.block.hash
        votes = self.prevotes(fresh, now + 1800)
        assert all(v.block_hash == NIL for v in votes)          # nobody leaves the block they hold
        lost, k = k, self.first_round(k + 1, mine=False)
        again = self.who(k).propose(k, now + 2700)
        assert again.block.hash == p.block.hash and again.pol_round == r
        polka = self.prevotes(again, now + 2700)
        assert len(polka) == len(self.nodes) and all(v.block_hash == p.block.hash for v in polka)
        votes = self.precommits(p.block, k, polka)
        assert W.valid_block.hash == p.block.hash
        assert W.propose(lost, now + 3000) is None              # in that round it proposed another block
        self.final(p.block, k, votes)
        assert self.W.valid_block is None and os.path.exists(w.path + ".block")

    def unlock(self):
        """The witness alone is attached to a block; the others move to another one. Only
        the proof of a later quorum may detach it."""
        W, now, height = self.W, self.now(), self.height
        r0 = self.first_round(0, mine=False)
        a = self.who(r0).propose(r0, now)
        deaf = next(n for n in self.others if n is not self.who(r0))
        hearers = [n for n in self.nodes if n is not deaf]
        votes_a = self.prevotes(a, now, hearers, heard_by=[W])
        assert W.on_polka(a.block, r0, votes_a).block_hash == a.block.hash
        r1 = self.first_round(r0 + 1, mine=False)
        b = self.who(r1).propose(r1, now + 900)
        assert b.pol_round == -1 and b.block.hash != a.block.hash
        assert W.on_proposal(b, now + 900).block_hash == NIL               # attached to A: no vote for B
        votes_b = self.prevotes(b, now + 900, self.others)
        assert all(v.block_hash == b.block.hash for v in votes_b)
        self.precommits(b.block, r1, votes_b, self.others)                 # they attach to B; commitments lost
        # a quorum for B in the very round of the lock on A: two validators voted twice there
        twins = [self.ballot(n, r0, PREVOTE, b.block.hash) for n in self.others]
        proofs = [(r1, votes_b[:2]),                 # too few votes to be a quorum
                  (None, None),                      # a quorum of the round itself: not an earlier one
                  (r0, twins),                       # a quorum no newer than the lock
                  (r1, votes_a),                     # the votes of the other block
                  (r1 + 1, votes_b)]                 # the votes of another round
        mine_done, r, t = False, r1, now + 900
        while True:
            r, t = r + 1, t + 900
            boss = self.who(r)
            if boss is W:
                if mine_done:
                    continue
                mine_done = True
                back = W.propose(r, t)                                     # its own block again, with its proof
                assert back.block.hash == a.block.hash and back.pol_round == r0
                votes = self.prevotes(back, t)
                assert [v.block_hash for v in votes] == [a.block.hash] + [NIL] * len(self.others)
            elif proofs:
                pol_round, pol = proofs.pop(0)
                if pol_round is None:
                    pol_round, pol = r, [self.ballot(n, r, PREVOTE, b.block.hash) for n in self.others]
                p = self.signed(boss, r, b.block, pol_round, pol)
                assert self.w.check(p) and W.on_proposal(p, t).block_hash == NIL
            else:
                break
        again = boss.propose(r, t)
        assert again.block.hash == b.block.hash and again.pol_round == r1
        polka = self.prevotes(again, t)
        assert len(polka) == len(self.nodes) and all(v.block_hash == b.block.hash for v in polka)
        votes = self.precommits(b.block, r, polka)
        assert W.locked_hash == b.block.hash and W.locked_round == r
        self.final(b.block, r, votes)
        assert self.height == height + 1

    def away(self, heights=2):
        """The witness hears nothing for a few blocks, then catches up."""
        for _ in range(heights):
            self.mine()
            self.sim.net.step(offline=(self.W,), now_ms=self.sim.ref().chain.tip.timestamp_ms
                              + self.p.block_time_ms, max_rounds=60)
        assert self.sim.ref().chain.height == self.W.chain.height + heights

    def double_sign(self):
        """A validator signed two votes for one step of the block before: the proof, kept,
        composed, punished."""
        w, W, now, height = self.w, self.W, self.now(), self.height
        past, depth = height - 1, self.p.unbonding_blocks
        traitor, second = self.others[-1], self.others[0]
        x, y = h(b"regam/test", b"x"), h(b"regam/test", b"y")
        a, b, c = (self.ballot(traitor, 0, PREVOTE, hh, height=past) for hh in (x, NIL, y))
        for vote in (a, a, b, c):
            assert W.observe_vote(vote)
        assert list(W.evidence.values()) == [Evidence(a, c)]
        d, e = (self.ballot(second, 2, PRECOMMIT, hh, height=past) for hh in (x, y))
        f, g = (self.ballot(traitor, 1, PRECOMMIT, hh, height=past) for hh in (x, NIL))
        for vote in (d, e, f, g):
            assert W.observe_vote(vote)
        assert list(W.evidence.values()) == [Evidence(f, g), Evidence(d, e)]      # replaced at its place
        for vote in (self.ballot(self.outsider, 0, PREVOTE, x),                   # not a validator
                     self.ballot(traitor, 0, PREVOTE, x, chain_id=self.sim.cid + 1),
                     self.ballot(traitor, 0, PREVOTE, x, shard=1),
                     replace(a, block_hash=y)):                                   # a signature for another vote
            assert not W.observe_vote(vote)
        staker, idle = self.sim.users[0], self.bystander       # a deposit and no seat; a deposit taken back
        assert W.chain.state.get(staker.address).stake
        gone = W.chain.state.get(idle.address)
        assert gone.pubkey and not gone.stake and not gone.unbonding and not gone.jailed

        def pair(who, at, **kw):
            return Evidence(*(self.ballot(who, 0, PREVOTE, hh, height=at, **kw) for hh in (x, y)))
        # a deposit answers for a double vote, seat or not, as long as it can still be taken
        seatless = pair(staker, height - depth + 1)
        def twin(**kw):
            args = dict(node=traitor, round_=0, kind=PREVOTE, block_hash=y, height=past)
            args.update(kw)
            return Evidence(a, self.ballot(**args))
        assert a.block_hash == x and (a.round, a.kind, a.height) == (0, PREVOTE, past)
        # the traitor's own second vote, under the name of another validator
        renamed = Evidence(a, replace(self.ballot(traitor, 0, PREVOTE, y, height=past), validator=second.address))
        junk = [Evidence(a, a), twin(node=second), renamed, twin(round_=1), twin(kind=PRECOMMIT), twin(height=past - 1),
                twin(chain_id=self.sim.cid + 1), twin(shard=1), Evidence(a, d), Evidence(a, f),
                pair(traitor, height - depth),                 # one block too old
                pair(traitor, height),                         # the block being made: too early
                pair(traitor, past, chain_id=self.sim.cid + 1),
                pair(idle, past), pair(self.outsider, past),
                Evidence(a, replace(b, signature=a.signature))]
        held = list(W.evidence.values())
        waiting = W.mempool.select(W.chain.next_base_fee(), 100)
        block = w.build(waiting[::-1] + waiting, junk + held + [Evidence(a, b), seatless] + held, now)
        assert list(block.evidence) == held + [seatless]
        W = w.restart()                                          # the proofs are not kept on disk
        assert not W.evidence and not W.seen
        # the same again, in front of the witness only; the witness proposes
        k = self.first_round(0, mine=True)
        again = pair(traitor, past)
        self.cast([again.vote_a, again.vote_b], to=[W])
        p = W.propose(k, now)
        assert list(p.block.evidence) == [again]
        polka = self.prevotes(p, now)
        self.final(p.block, k, self.precommits(p.block, k, polka))
        assert traitor.address not in W.chain.validators and not W.evidence

    def two_thirds(self):
        """Three validators left: two of them are not more than two thirds."""
        W, now, height = self.W, self.now(), self.height
        voters = [n for n in self.nodes if n.is_validator]
        assert len(voters) == 3 and W in voters
        r = self.first_round(0, mine=False)
        p = self.who(r).propose(r, now)
        polka = self.prevotes(p, now)
        ally = next(n for n in voters if n is not W)
        two = [v for v in polka if v.validator in (W.address, ally.address)]
        assert len(two) == 2 and W.on_polka(p.block, r, two) is None
        pair = tuple(self.ballot(n, r, PRECOMMIT, p.block.hash) for n in (W, ally))
        try:
            W.on_commit(p.block, Commit(height, r, p.block.hash, pair))
        except CertificateError:
            pass
        else:
            raise AssertionError("deux votes sur trois ont suffi")
        self.final(p.block, r, self.precommits(p.block, r, polka))

    def tickets_over_the_cap(self):
        """More tickets wait than a block may carry."""
        W, sim = self.W, self.sim
        for i in range(7):
            sim.send(transfer, sim.users[2 + i % 3], sim.users[0].address, UNIT + i)
        waiting = W.mempool.select(W.chain.next_base_fee(), 100)
        tickets = sum(t.kind == TICKET for t in waiting)
        cap = W.chain.ticket_cap(self.height)
        assert tickets > cap and len(waiting) - tickets + cap > self.p.max_block_txs, (tickets, cap, len(waiting))
        # ... and too many of them are among the first to be served: the choice itself must hold some back
        first = W.mempool.select(W.chain.next_base_fee(), self.p.max_block_txs)
        assert sum(t.kind == TICKET for t in first) > cap, [t.kind for t in first]
        block = self.w.build(waiting, [], self.now())
        assert sum(t.kind == TICKET for t in block.txs) == cap and len(block.txs) == self.p.max_block_txs
        k = self.first_round(0, mine=True)                      # ... and in the block it proposes
        p = W.propose(k, self.now())
        assert sum(t.kind == TICKET for t in p.block.txs) == cap
        polka = self.prevotes(p, self.now())
        self.final(p.block, k, self.precommits(p.block, k, polka))
        assert sim.ref().chain.height == W.chain.height


def run(name, rng, params, rules, plan, folder, validators=4, rest=(), tokens_from=1, contracts_on=True):
    sim = Sim(name, rng, params, (10,) * validators, rules=rules)
    rig = Rig(sim, rng, folder, rest)
    w, seats = rig.w, []
    for step in plan:
        height = sim.ref().chain.height + 1
        if step == "away":
            rig.away()
            continue
        if height == 1:
            for k in sim.users[:2]:
                sim.send(stake, k, 2 * params.min_deposit)
            sim.send(transfer, sim.users[5], rig.bystander.address, params.min_deposit + UNIT)
        elif height == 3:                              # its key is known to the chain from then on
            assert sim.send(stake, rig.bystander, params.min_deposit)
        elif height == 5:                              # ... and nothing of the deposit is left after a few blocks
            assert sim.send(unstake, rig.bystander, params.min_deposit)
        elif step == "tickets_over_the_cap":
            pass                                       # nothing else arrives before the tickets
        elif height >= max(tokens_from, 2) and sim.token is None:
            sim.create_assets(True, contracts_on)
        elif rng.random() < 0.55:
            sim.traffic(height > tokens_from, contracts_on)
        rig.mine(sim.users[:2] if step == "tickets_over_the_cap" else ())
        w.who()
        getattr(rig, step)()
        best = sim.ref()
        for node in rig.nodes:
            node.sync_from(best)
        assert len({n.chain.tip_hash for n in rig.nodes}) == 1 and rig.height == height + 1, (step, height)
        assert sim.chain.state.check_supply()
        seats.append("".join("x" if n.is_validator else "." for n in rig.nodes))
    out = {"name": name, "genesis": sim.genesis.to_json(), "genesis_hash": sim.chain.genesis_hash.hex(),
           "rules": dict(sim.rules), "create_fees": [[a, str(b)] for a, b in sim.fees], "heights": rig.height - 1}
    out.update(w.output())
    return out, w.counts, seats


# What the witness must have gone through at least once in the set kept in the repository.
EXPECTED = (
    "propose: un bloc neuf", "propose: un bloc déjà voté", "propose: rien",
    "proposal: vote pour le bloc", "proposal: vote blanc", "proposal: pas de vote", "proposal: vote pour un autre bloc",
    "polka: engagement", "polka: engagement blanc", "polka: rien",
    "commit: certificat refusé", "commit: bloc refusé",
    "vote: noté", "vote: refusé", "vote: preuve de double vote",
    "nil: blanc", "nil: rien", "nil: le premier vote, redit",
    "tipvote: pris", "tipvote: refusé",
    "build: transactions laissées", "build: preuves laissées", "build: preuves prises",
    "restart", "damage", "who", "check", "tx", "commit",
)


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--sortie", default=os.path.join(here, "regam-core", "tests", "vecteurs-vote.json.gz"))
    ap.add_argument("--graine", type=int, default=7342)
    ap.add_argument("--detail", action="store_true", help="qui a un siège après chaque étape, et les comptes")
    args = ap.parse_args()
    rng = random.Random(args.graine)
    base = dict(epoch_blocks=5, committee_min=3, max_block_txs=8, puzzle_log_n=4, puzzle_r=1, puzzle_bits=2,
                unbonding_blocks=7, max_unbonding_entries=3)
    never = {r: NEVER for r in ("contracts", "contract_receipts", "polw2", "call_tokens", "deposit_shares")}
    with tempfile.TemporaryDirectory() as folder:
        runs = [
            # every rule from the first block; the witness goes through everything, restarts included.
            # A double vote takes half of the deposit here, so that "already punished" and "nothing
            # left to take" are two different refusals.
            # Epoch 3 (blocks 16 to 20): it does not mine, and has no seat in epoch 4 (blocks 21 to 25).
            run("tout", rng, Params(**base, slash_bps=5_000), None,
                ["normal", "normal", "idle_then_normal", "relock", "refusals", "double", "forgeries",
                 "late_votes", "restart_locked", "restart_after_proposing", "lost_block", "unlock",
                 "away", "normal", "late_polka", "normal", "normal",
                 "normal", "normal", "normal", "no_seat", "normal", "normal", "normal", "normal",
                 "normal", "double_sign", "two_thirds", "normal"], folder, rest={3}),
            # as the mainnet today: no contracts, version 1 tickets, at most three tickets in a block here
            run("ancien", rng, Params(**base, max_block_tickets=3), {**never, "tokens": 5, "mandate_lock": 4},
                ["normal", "normal", "relock", "normal", "normal", "tickets_over_the_cap", "late_votes",
                 "normal", "unlock", "normal", "normal", "normal"], folder, tokens_from=5, contracts_on=False),
        ]
    counts = collections.Counter()
    for _, c, _ in runs:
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
          f"{sum(len(r[0]['events']) for r in runs)} demandes au témoin, "
          f"{sum(len(r[0]['votes']) for r in runs)} votes, {sum(len(r[0]['txs']) for r in runs)} transactions")
    if args.detail:
        for chain, _, seats in runs:
            print(f"  {chain['name']} : sièges après chaque étape (le témoin d'abord) : {' '.join(seats)}")
        for name, n in sorted(counts.items()):
            print(f"  {n:5d}  {name}")


if __name__ == "__main__":
    main()
