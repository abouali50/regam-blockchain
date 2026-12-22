#!/usr/bin/env python3
"""Vecteurs de la file des transactions (regam/mempool.py) pour le code Rust.

Auteur : Aziz Mernissi

Deux petits réseaux Python vivent quelques dizaines de blocs. Tout ce qui est présenté à la
file du premier nœud est noté avec ce que la file en dit : acceptée, ou refusée et pourquoi,
mot pour mot. S'y ajoutent, à chaque bloc, des transactions faites pour être refusées :
trous dans les numéros d'ordre, remplacements, doublons, soldes dépassés par ce qui attend
déjà, jetons et pièces demandés deux fois, tickets d'une autre époque ou faux, signatures
fausses. Une seconde file, toute petite, reçoit les mêmes transactions : elle déborde, et
montre ce qui est écarté quand la place manque.

Après chaque bloc : ce qui reste en file, ce que la file donnerait au prochain bloc et dans
quel ordre, le prochain numéro d'ordre de chaque compte.

Rust rejoue le tout (rust/regam-core/tests/file.rs) et doit dire la même chose à chaque
ligne. Les transactions sont notées par leurs champs ; Rust les signe lui-même avec les clés
d'essai, dont les graines sont dans le fichier.

    python3 rust/vecteurs_file.py            -> rust/regam-core/tests/vecteurs-file.json.gz
"""
import argparse
import base64
import gzip
import json
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import vecteurs_regles as vr                                          # noqa: E402
from vecteurs_regles import COMPTEUR, GALERIE, GUICHET, NO_SIG, Sim, key       # noqa: E402

from regam import UNIT, Params, mempool, nfts, polw, tokens           # noqa: E402
from regam.block import Block                                         # noqa: E402
from regam.crypto import h, verify                                    # noqa: E402
from regam.mempool import Mempool, MempoolError                       # noqa: E402
from regam.transaction import (Transaction, collection_close, collection_create, contract_call,  # noqa: E402
                               contract_call_nft, contract_call_token, nft_burn, nft_mint, nft_transfer, stake, ticket,
                               token_burn, token_close, token_create, token_mint, token_transfer, transfer,
                               unstake)
from regam.upgrades import MANDATE_LOCK, NEVER, POLW2                  # noqa: E402

# What the queue must have said at least once, whatever the seed.
EXPECTED = (
    "", "wrong chain id", "nonce already used", "nonce too far ahead", "fee below the current fee",
    "insufficient balance", "unknown token", "only the creator of a token may issue it or close its issue",
    "the issue of this token is closed", "insufficient token balance", "insufficient deposit",
    "this deposit backs the votes of a committee member: it can be withdrawn once the member leaves "
    "the committee",
    "ticket for another epoch", "mining requires the minimum deposit",
    "this identity already has a ticket for the epoch", "already known",
    "a transaction with this nonce is already pending; a replacement must accept a higher fee",
    "invalid signature", "the ticket does not solve the puzzle", "mempool full", "unknown collection",
    "only the creator of a collection may add a piece or close it", "this collection is closed",
    "unknown piece", "only the owner of a piece may give it or destroy it",
    "this piece is already being given or destroyed", "unknown transaction kind",
)
EXPECTED_V1 = ("an invalid ticket was already sent for this epoch",)
EXPECTED_V2 = ("no contract at this address", "the fee does not cover the gas of the transaction",
               "the revealed value does not follow the anchored chain")


class Recorder:
    """Everything offered to the queue of the first node, and to a second, tiny one."""

    def __init__(self, sim, rng, small=(10, 5)):
        self.sim, self.rng = sim, rng
        self.node = sim.net.nodes[0]
        self.chain = self.node.chain
        self.extra = key(rng)                       # an identity the genesis does not know
        self.keys = sim.users + sim.vkeys + [sim.frozen, self.extra]
        self.index = {k.public: i for i, k in enumerate(self.keys)}
        self.payloads, self.events, self.said = {}, [], {}
        self.small = Mempool(self.chain, *small)
        self.sizes = [[self.node.mempool.max_size, self.node.mempool.max_per_sender], list(small)]
        self.recent = []
        self.waiting = None                        # (key, nonce) of a transaction to replace a block later
        self._add = self.node.mempool.add
        self.node.mempool.add = self.offered       # what the network hands to this node

    # ------------------------------------------------------------ recording
    def signer(self, tx):
        if tx.signature == NO_SIG:
            return -1
        if tx.verify_signature():
            return self.index[tx.sender_pub]
        for i, k in enumerate(self.keys):
            if verify(k.public, tx.hash, tx.signature):
                return i
        raise AssertionError("a signature of no key of the table")

    def offered(self, tx):
        """The first node's own `add`, recorded; the small queue is offered the same."""
        verdicts, error = [], None
        for add in (self._add, self.small.add):
            try:
                add(tx)
                verdicts.append("")
            except MempoolError as e:
                verdicts.append(str(e))
                error = error or (e if add is self._add else None)
        for v in verdicts:
            self.said[v] = self.said.get(v, 0) + 1
        payload = self.payloads.setdefault(tx.payload, len(self.payloads))
        self.events.append(["a", self.index[tx.sender_pub], tx.kind, tx.nonce, tx.to.hex(), tx.amount, tx.fee,
                            tx.payload_type, payload, tx.chain_id, self.signer(tx), tx.hash.hex()[:16],
                            verdicts])
        if not verdicts[0]:
            self.recent.append(tx)
        if error is not None:
            raise error

    def offer(self, tx, signed_by=None):
        """A transaction sent to the network. `signed_by`: the key that signs it (its
        sender's own by default), or False to leave it unsigned. True if the first
        node took it."""
        if signed_by is False:
            tx.signature = NO_SIG
        elif signed_by is not None:
            tx.signature = signed_by.sign(tx.hash)
        before = len(self.events)
        self.sim.net.submit(tx)                  # every node hears it; this one's answer is recorded
        return self.events[before][-1][0] == ""

    def block(self):
        last = self.sim.blocks[-1]
        self.events.append(["b", last["block"], last["commit"]])
        block = Block.decode(base64.b64decode(last["block"]))
        self.small.prune(tx.sender for tx in block.txs)     # as the node does for its own queue
        chain, p = self.chain, self.chain.params
        base = chain.next_base_fee()
        for q, queue in enumerate((self.node.mempool, self.small)):
            def picked(*args):
                return [tx.hash.hex()[:16] for tx in queue.select(*args)]
            self.events.append(["s", q, {
                "taille": len(queue),
                "prochain": picked(base, p.max_block_txs, chain.ticket_cap(chain.height + 1)),
                "trois": picked(base, 3, None),
                "sans_ticket": picked(base + 1, 1000, 0),
                "cher": picked(1 << 62, 1000, None),
                "tickets": sorted(self.index[self.pub_of(a)] for a in queue.tickets),
                "numeros": [queue.pending_nonce(k.address) for k in self.keys],
            }])

    def pub_of(self, address):
        return next(k.public for k in self.keys if k.address == address)

    # --------------------------------------------- what a queue must refuse
    def attack(self, tokens_on, contracts_on):
        sim, rng, chain, mp = self.sim, self.rng, self.chain, self.node.mempool
        p, cid, fee, users = sim.p, sim.cid, sim.fee, sim.users
        height = chain.height + 1
        base = chain.next_base_fee()
        other = h(b"regam/test", b"ailleurs")

        def nonce(kp):
            return mp.pending_nonce(kp.address)

        def acc(kp):
            return chain.state.committed(kp.address)

        # a fresh transfer bent in every direction, signed or not, or signed by another key
        a, b = rng.sample(users, 2)
        tx = transfer(a, b.address, rng.choice((1, UNIT)), nonce(a), fee, cid)
        for v in vr.variants(rng, tx, base, acc(a).spendable(height))[1:]:
            roll = rng.random()
            self.offer(v, a if roll < 0.6 else False if roll < 0.85 else b)
        # the same for what the traffic sent lately (tokens, pieces, contracts, tickets)
        for tx in rng.sample(self.recent, min(3, len(self.recent))):
            kp = self.keys[self.index[tx.sender_pub]]
            bent = vr.variants(rng, tx, base, acc(kp).spendable(height))[1:]
            for v in rng.sample(bent, min(8, len(bent))):
                self.offer(v, kp if rng.random() < 0.7 else False)
        del self.recent[:-12]

        # holes in the nonces: a few are accepted and wait, too far is refused
        u = users[height % 6]
        for gap in (2, 16, 17):
            self.offer(transfer(u, b.address, 1, nonce(u) + gap, fee, cid))
        self.offer(transfer(u, b.address, 1, acc(u).nonce + mp.max_per_sender, fee, cid))
        if acc(u).nonce:
            self.offer(transfer(u, b.address, 1, acc(u).nonce - 1, fee, cid))

        # the same transaction twice, then a replacement at the same fee, then at a higher
        # one: at once, or a block later, when others have arrived in between (it keeps the
        # turn of the one it replaces)
        if self.waiting is not None:
            v, n = self.waiting
            if n in mp.by_sender.get(v.address, {}):
                self.offer(transfer(v, b.address, 3, n, fee, cid))
            self.waiting = None
        v = users[(height + 1) % 6]
        n = nonce(v)
        first = transfer(v, b.address, 2, n, base, cid)
        if self.offer(first):
            self.offer(first)
            self.offer(transfer(v, b.address, 3, n, base, cid))
            if height % 3 == 0:
                self.offer(transfer(v, b.address, 3, n, base + 1, cid))
            else:
                self.waiting = (v, n)

        # three transfers of a third of what the account holds: with the fees, the third does not fit
        w = users[(height + 2) % 6]
        third = acc(w).spendable(height) // 3
        if 0 < third < 1 << 64:
            for _ in range(3):
                self.offer(transfer(w, other, third, nonce(w), fee, cid))

        # an account under a vesting schedule sends all that is free at this very block, to the unit
        frozen = sim.frozen
        if 0 < acc(frozen).locked(height) < acc(frozen).locked(height - 1):
            owed = sum(mempool._cost(t, chain.state.create_fee(height))
                       for _, t in mp.by_sender.get(frozen.address, {}).values())
            amount = acc(frozen).spendable(height) - owed - fee
            if 0 < amount < 1 << 64:
                self.offer(transfer(frozen, b.address, amount, nonce(frozen), fee, cid))
                self.offer(transfer(frozen, b.address, 1, nonce(frozen), fee, cid))     # and not one unit more

        # the deposit withdrawn twice; a committee member's deposit, once the rule protects it
        if height % 4 == 0:
            s = users[(height // 4) % 6]
            if 0 < acc(s).stake < 1 << 64:
                self.offer(unstake(s, acc(s).stake, nonce(s), fee, cid))
                self.offer(unstake(s, 1, nonce(s), fee, cid))
        if chain.state.rule(MANDATE_LOCK, height):
            member = sim.vkeys[height % len(sim.vkeys)]
            self.offer(unstake(member, acc(member).stake, nonce(member), fee, cid))

        if tokens_on and acc(self.extra).spendable(height) >= fee:
            # enough for the fee, not for the fee and the creation fee together
            poor = self.extra
            self.offer(token_create(poor, 10, 0, "PAUVRE", "Jeton sans le sou", nonce(poor), fee, cid))
            self.offer(collection_create(poor, "PAUVRE", "Collection sans le sou", nonce(poor), fee, cid))
        if tokens_on and sim.token and tokens.get_token(chain.state, sim.token):
            creator, tid = users[0], sim.token
            self.offer(token_mint(users[4], tid, b.address, 5, nonce(users[4]), fee, cid))
            held = tokens.balance_of(chain.state, tid, users[5].address)
            self.offer(token_transfer(users[5], tid, b.address, held + 1, nonce(users[5]), fee, cid))
            if held > 1:                               # two sendings that fit one by one, not together
                self.offer(token_transfer(users[5], tid, b.address, held - 1, nonce(users[5]), fee, cid))
                self.offer(token_transfer(users[5], tid, other, 2, nonce(users[5]), fee, cid))
            self.offer(token_transfer(a, h(b"regam/test", b"jeton"), b.address, 1, nonce(a), fee, cid))
            # whoever holds the most: units destroyed and sent, or sent and joined to a call,
            # that fit one by one and not together
            def free(k):                               # held, less what already waits to leave
                waiting = mp.by_sender.get(k.address, {}).values()
                return tokens.balance_of(chain.state, tid, k.address) - sum(
                    mempool._token_spent(t, tid) for _, t in waiting)
            rich = max(users, key=free)
            most = free(rich)
            turn = height % 3 if contracts_on and sim.guichet else 0
            joined = GUICHET.call_data("deposit")
            if most > 3 and turn == 0:
                self.offer(token_burn(rich, tid, most // 2 + 1, nonce(rich), fee, cid))
                self.offer(token_transfer(rich, tid, other, most // 2 + 1, nonce(rich), fee, cid))
            elif most > 3 and turn == 1:
                self.offer(token_transfer(rich, tid, b.address, most - 1, nonce(rich), fee, cid))
                self.offer(contract_call_token(rich, sim.guichet, tid, 2, joined, nonce(rich), base, cid, 150_000))
            elif most > 3:
                self.offer(contract_call_token(rich, sim.guichet, tid, most - 1, joined, nonce(rich), base, cid,
                                               150_000))
                self.offer(token_transfer(rich, tid, b.address, 2, nonce(rich), fee, cid))
            if height % 9 == 0:                        # the issue closed while it waits: no more units
                self.offer(token_close(creator, tid, nonce(creator), fee, cid))
                self.offer(token_mint(creator, tid, b.address, 1, nonce(creator), fee, cid))
        if tokens_on and sim.collection and nfts.get_collection(chain.state, sim.collection):
            col, maker = sim.collection, users[1]
            self.offer(nft_mint(users[3], col, a.address, nonce(users[3]), fee, cid, digest=bytes(32), label="x"))
            self.offer(nft_mint(a, h(b"regam/test", b"collection"), a.address, nonce(a), fee, cid,
                                digest=bytes(32), label="x"))
            self.offer(nft_transfer(a, col, 999_999, b.address, nonce(a), fee, cid))
            for number in range(1, sim.pieces + 1):
                piece = nfts.get_piece(chain.state, col, number)
                owner = next((k for k in users if piece and k.address == piece.owner), None)
                if owner is None:
                    continue
                stranger = next(k for k in users if k is not owner)
                self.offer(nft_transfer(stranger, col, number, b.address, nonce(stranger), fee, cid))
                # given and destroyed at once: whichever comes second is refused
                both = [nft_transfer(owner, col, number, b.address, nonce(owner), fee, cid),
                        nft_burn(owner, col, number, nonce(owner), fee, cid)]
                self.offer(both[height % 2])
                late = both[1 - height % 2]
                self.offer(Transaction(late.chain_id, late.kind, late.sender_pub, nonce(owner), late.to, late.amount,
                                       late.fee, late.payload_type, late.payload, NO_SIG), owner)
                break
            if height % 11 == 0:
                self.offer(collection_close(maker, col, nonce(maker), fee, cid))
                self.offer(nft_mint(maker, col, a.address, nonce(maker), fee, cid, digest=bytes(32), label="y"))
        if contracts_on:
            data = COMPTEUR.call_data("increment")
            self.offer(contract_call(a, other, data, nonce(a), base, cid, 100_000))
            if sim.contract:
                self.offer(contract_call(a, sim.contract, data, nonce(a), base, cid, 100_000))
                low = contract_call(a, sim.contract, data, nonce(a), base, cid, 100_000)
                self.offer(Transaction(low.chain_id, low.kind, low.sender_pub, low.nonce, low.to, 0, base,
                                       0, low.payload, NO_SIG), a)        # a fee that buys no gas at all
            if sim.guichet and sim.token:
                call = GUICHET.call_data("deposit")
                held = tokens.balance_of(chain.state, sim.token, a.address)
                self.offer(contract_call_token(a, sim.guichet, sim.token, held + 1, call, nonce(a), base, cid, 150_000))
                self.offer(contract_call_token(a, sim.guichet, h(b"regam/test", b"jeton"), 1, call, nonce(a), base,
                                               cid, 150_000))
            if sim.galerie and sim.collection:
                # a unique piece joined to a call (rule CONTRACT_NFTS): unknown, a stranger's,
                # to an address without a contract, with a fee that does not buy its move
                col, keep = sim.collection, GALERIE.call_data("deposit")
                if self.offer(nft_mint(users[1], col, a.address, nonce(users[1]), fee, cid, digest=bytes(32),
                                       label="galerie")):
                    sim.pieces += 1                    # one more piece, so that one of them is free
                self.offer(contract_call_nft(a, sim.galerie, col, 999_999, keep, nonce(a), base, cid, 200_000))
                self.offer(contract_call_nft(a, sim.galerie, h(b"regam/test", b"collection"), 1, keep, nonce(a),
                                             base, cid, 200_000))
                def taken(k, number):                  # something of its owner already waits for this piece
                    waiting = mp.by_sender.get(k.address, {}).values()
                    return any(mempool._piece_given(t) == nfts.piece_id(col, number) for _, t in waiting)
                owned = [(number, k) for number in range(sim.pieces, 0, -1) for k in users
                         for piece in (nfts.get_piece(chain.state, col, number),)
                         if piece is not None and piece.owner == k.address]
                owned.sort(key=lambda pair: taken(pair[1], pair[0]))     # a free piece first, if there is one
                for number, owner in owned[:1]:
                    stranger = next(k for k in users if k is not owner)
                    self.offer(contract_call_nft(stranger, sim.galerie, col, number, keep, nonce(stranger), base,
                                                 cid, 200_000))
                    self.offer(contract_call_nft(owner, other, col, number, keep, nonce(owner), base, cid, 200_000))
                    self.offer(contract_call_nft(owner, sim.galerie, col, number, keep, nonce(owner), base, cid,
                                                 30_000))
                    # joined, given and destroyed at once: only the first one that comes waits
                    three = [contract_call_nft(owner, sim.galerie, col, number, keep, nonce(owner), base, cid, 200_000),
                             nft_transfer(owner, col, number, b.address, nonce(owner), fee, cid),
                             nft_burn(owner, col, number, nonce(owner), fee, cid)]
                    first = three.pop(height % 3)
                    self.offer(first)
                    for late in three:
                        self.offer(Transaction(late.chain_id, late.kind, late.sender_pub, nonce(owner), late.to,
                                               late.amount, late.fee, late.payload_type, late.payload, NO_SIG), owner)

    def tickets(self):
        """After the miners of the block: what a queue refuses of a ticket."""
        sim, rng, chain, mp = self.sim, self.rng, self.chain, self.node.mempool
        p, cid, fee = sim.p, sim.cid, sim.fee
        epoch, seed = chain.mining_info()
        version = chain.puzzle_version()

        def make(kp, at=epoch, proof=None, candidate=False):
            proof = proof or polw.make_proof(p, version, seed, kp, at, chain.onion_of(kp.address))
            return ticket(kp, at, proof, mp.pending_nonce(kp.address), fee, cid, candidate=candidate)

        idle = [k for k in sim.users + sim.vkeys
                if chain.state.committed(k.address).stake >= p.min_deposit and k.address not in mp.tickets
                and chain.state.committed(k.address).ticket_epoch != epoch
                and not chain.state.committed(k.address).jailed]
        busy = [k for k in sim.users + sim.vkeys if k.address in mp.tickets]
        if busy:
            self.offer(make(rng.choice(busy)))                      # a second ticket for the epoch
        self.offer(make(self.extra))                                # an account without a deposit
        poor = [k for k in sim.users + [sim.frozen]
                if chain.state.committed(k.address).stake < p.min_deposit
                and chain.state.committed(k.address).spendable(chain.height + 1) >= fee]
        if poor:
            self.offer(make(rng.choice(poor)))                      # no deposit: no mining
        if not idle:
            return
        def can_pay(k):                              # the fee of one more transaction, on top of what waits
            owed = sum(mempool._cost(t, chain.state.create_fee(chain.height + 1))
                       for _, t in mp.by_sender.get(k.address, {}).values())
            return chain.state.committed(k.address).spendable(chain.height + 1) - owed >= 2 * fee
        idle.sort(key=can_pay, reverse=True)         # those that can pay first: their tickets are judged as tickets
        kp = idle[0]
        second = idle[1] if len(idle) > 1 and can_pay(idle[1]) else None
        if second is not None:
            self.offer(make(second))                                # a good ticket: it waits for a block...
            self.offer(make(second))                                # ... and no second one while it waits
        self.offer(make(kp, at=epoch + 1))                          # another epoch
        good = polw.make_proof(p, version, seed, kp, epoch, chain.onion_of(kp.address))
        if version == 1:
            wrong = next(n for n in (bytes([i]) * 8 for i in range(256))
                         if not polw.verify(p, seed, kp.public, n))
            self.offer(make(kp, proof=wrong))                       # the puzzle is not solved
            self.offer(make(kp))                                    # ... and that identity waits for the next epoch
        else:
            n = polw.proof_len(p)
            flipped = bytes([good[0] ^ 1]) + good[1:]
            self.offer(make(kp, proof=flipped))                     # the puzzle is not solved
            mode, value = good[n], good[n + 1:]
            self.offer(make(kp, proof=good[:n] + bytes([1 - mode]) + value))     # anchor for reveal, or the reverse
            self.offer(make(kp, proof=good[:n] + bytes([mode]) + h(b"regam/test", value)))
            self.offer(make(kp, proof=good, candidate=True), False)  # a good ticket, unsigned


def run(name, rng, params, rules, blocks, tokens_on, contracts_on):
    sim = Sim(name, rng, params, (10, 10, 10), rules=rules)
    rec = Recorder(sim, rng)
    for height in range(1, blocks + 1):
        if height == 1:
            for k in sim.users[:5]:
                sim.send(stake, k, 2 * params.min_deposit)
            # an account that can pay a fee, and never a creation fee on top of it
            sim.send(transfer, sim.users[5], rec.extra.address, 3 * sim.fee + vr.CREATE_FEE // 2)
        start = max(sim.rules[r] for r in ("tokens", "contracts")) if contracts_on else sim.rules["tokens"]
        if tokens_on and height >= max(start, 1) and sim.token is None:
            sim.create_assets(tokens_on, contracts_on)
        elif height > 1:
            sim.traffic(tokens_on and height > sim.rules["tokens"], contracts_on)
        if sim.collection and not sim.pieces and nfts.get_collection(sim.chain.state, sim.collection):
            sim.pieces = 1                         # a first piece early, for the cases about pieces
            sim.send(lambda k, *x: nft_mint(k, sim.collection, sim.users[2].address, *x, digest=bytes(32),
                                            label="première"), sim.users[1])
        rec.attack(tokens_on and height > sim.rules["tokens"], contracts_on)
        sim.mine(sim.miners(share=0.7))
        rec.tickets()
        sim.step()
        rec.block()
    out = sim.output()
    del out["blocks"]                              # each block is in the events, at its place
    out.update(events=rec.events, payloads=[x.hex() for x in rec.payloads],
               seeds=[k.seed().hex() for k in rec.keys], queues=rec.sizes,
               gap_expiry=mempool.GAP_EXPIRY_BLOCKS)
    return out, rec.said


def run_stale(name, rng, params, rules, contracts_on):
    """A quiet chain for one thing (review of 22 December 2026): a request that a block
    makes stale. The other nodes hear the owner dispose of a piece (given, destroyed, or
    joined to a call); this node, which does not, takes another request of the same owner
    on the same piece, one number later. Once the first is in a block the second can never
    run: both queues must drop it and say again the number the chain waits for, so that
    the owner's next payment goes through; a request on another piece stays; the new
    owner disposes of the piece. Rust must show the same queues, block after block."""
    sim = Sim(name, rng, params, (10, 10, 10), rules=rules)
    rec = Recorder(sim, rng)
    node, mp, chain = rec.node, rec.node.mempool, rec.chain
    owner, friend, maker, cid, fee = sim.users[0], sim.users[3], sim.users[1], sim.cid, sim.fee

    def blocks(n=1):
        for _ in range(n):
            sim.step()
            rec.block()

    def holder(number):
        piece = nfts.get_piece(chain.state, col, number)
        return piece.owner if piece is not None else None

    col = nfts.collection_id(maker.address, sim.nonce(maker))
    sim.send(lambda k, *x: collection_create(k, "ART", "Collection d'essai", *x), maker)
    if contracts_on:
        sim.galerie = vr.contract_address(sim.users[4].address, sim.nonce(sim.users[4]))
        sim.gas(vr.contract_deploy, sim.users[4], GALERIE.runtime, gas=1_500_000, init=GALERIE.init,
                args=GALERIE.init_args(int.from_bytes(col, "big")))
    blocks(2)
    for _ in range(7):                                   # pieces 1 to 7, all to the same owner
        sim.send(lambda k, *x: nft_mint(k, col, owner.address, *x, digest=bytes(32), label="périmée"), maker)
    blocks(3)
    assert all(holder(number) == owner.address for number in range(1, 8))
    cases = [("don", "don"), ("don", "destruction"), ("destruction", "don")]
    if contracts_on:
        cases += [("don", "appel"), ("appel", "don"), ("appel", "destruction")]
    for number, (first, late) in enumerate(cases, 1):
        n = mp.pending_nonce(owner.address)
        base = chain.next_base_fee()

        def make(what, nonce, to):
            if what == "don":
                return nft_transfer(owner, col, number, to, nonce, fee, cid)
            if what == "destruction":
                return nft_burn(owner, col, number, nonce, fee, cid)
            return contract_call_nft(owner, sim.galerie, col, number, GALERIE.call_data("deposit"), nonce, base,
                                     cid, 200_000)
        assert sim.net.submit(make(first, n, friend.address), offline=[node]) == 2    # every node but this one
        assert rec.offer(make(late, n + 1, sim.users[5].address))                     # this node takes it
        # another piece of the same owner, one number later still: it must stay
        assert rec.offer(nft_transfer(owner, col, 7, friend.address, n + 2, fee, cid)) or number > 1
        for _ in range(8):                               # until another node proposes
            blocks()
            if holder(number) != owner.address:
                break
        assert holder(number) != owner.address and chain.state.committed(owner.address).nonce == n + 1
        assert mp.pending_nonce(owner.address) == n + 1, "the stale request still holds the next number"
        # the next payment of the old owner, at the number the queue says: in a block at once
        assert rec.offer(transfer(owner, friend.address, UNIT, mp.pending_nonce(owner.address), fee, cid))
        if first == "don":                               # the new owner disposes of the piece
            assert rec.offer(nft_transfer(friend, col, number, sim.users[2].address, sim.nonce(friend), fee, cid))
        blocks(3)
        assert chain.state.committed(owner.address).nonce >= n + 2
        if first == "don":
            assert holder(number) == sim.users[2].address
    assert holder(7) == friend.address                   # the request on another piece stayed, and ran
    out = sim.output()
    del out["blocks"]
    out.update(events=rec.events, payloads=[x.hex() for x in rec.payloads],
               seeds=[k.seed().hex() for k in rec.keys], queues=rec.sizes,
               gap_expiry=mempool.GAP_EXPIRY_BLOCKS)
    return out, rec.said


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--sortie", default=os.path.join(here, "regam-core", "tests", "vecteurs-file.json.gz"))
    ap.add_argument("--blocs", type=int, default=16)
    ap.add_argument("--graine", type=int, default=7342)
    args = ap.parse_args()
    rng = random.Random(args.graine)
    # Stuck transactions expire after 150 blocks on a real network: after 6 here, so
    # that a short chain sees it happen. Rust is told (gap_expiry).
    mempool.GAP_EXPIRY_BLOCKS = 6
    base = dict(epoch_blocks=5, committee_min=3, max_block_txs=8, puzzle_log_n=4, puzzle_r=1, puzzle_bits=2,
                unbonding_blocks=7, max_unbonding_entries=3)
    never = {r: NEVER for r in ("contracts", "contract_receipts", "polw2", "call_tokens", "deposit_shares",
                                "contract_nfts")}
    runs = [
        # every rule from the first block: contracts, tokens joined to calls, version 2 tickets
        run("tout", rng, Params(**base), None, max(args.blocs, 12), True, True),
        # as the mainnet today: tokens start on the way, no contracts, version 1 tickets
        run("ancien", rng, Params(**base), {**never, "tokens": 5, "mandate_lock": 4}, max(args.blocs - 2, 14),
            True, False),
        # a request on a piece that a block makes stale, under every rule and as the mainnet today
        run_stale("piece-perimee", rng, Params(**base), None, True),
        run_stale("piece-perimee-ancien", rng, Params(**base), {**never, "tokens": 0, "mandate_lock": 0}, False),
    ]
    said = {}
    for _, counts in runs:
        for verdict, n in counts.items():
            said[verdict] = said.get(verdict, 0) + n
    missing = [m for m in EXPECTED if m not in said]
    missing += [m for m in EXPECTED_V2 if m not in runs[0][1]] + [m for m in EXPECTED_V1 if m not in runs[1][1]]
    # The default set, kept in the repository, must hold every refusal; another seed may
    # miss a rare one (a piece minted too late to be fought over), and says so.
    assert not missing or args.graine != 7342, f"jamais dit par la file : {missing}"
    if missing:
        print(f"note : jamais dit par la file avec cette graine : {missing}")
    data = {"chains": [r[0] for r in runs], "verdicts": dict(sorted(said.items(), key=lambda kv: -kv[1]))}
    with (gzip.open if args.sortie.endswith(".gz") else open)(args.sortie, "wt") as f:
        json.dump(data, f, separators=(",", ":"))
    adds = sum(1 for r in runs for e in r[0]["events"] if e[0] == "a")
    print(f"{args.sortie} : {os.path.getsize(args.sortie) // 1024} Ko, "
          f"{sum(1 for r in runs for e in r[0]['events'] if e[0] == 'b')} blocs sur {len(runs)} chaînes, "
          f"{adds} transactions "
          f"présentées à deux files, {said.get('', 0)} acceptées, {len(said) - 1} motifs de refus différents")


if __name__ == "__main__":
    main()
