"""Vecteurs des règles pour le code Rust : des chaînes entières et des transactions d'essai.

Auteur : Aziz Mernissi

Trois petits réseaux Python vivent quelques dizaines de blocs, avec tout ce que la
chaîne sait faire : dépôts, retraits et leur libération, tickets de minage (les deux
versions), tirage du comité, membre mis à l'écart, double vote confisqué, jetons,
pièces uniques, contrats, frais qui montent quand les blocs sont pleins, récompense
divisée par deux, réserve épuisée, règles qui démarrent en cours de route.

  chaines   le fichier genesis, les règles et tous les blocs, chacun avec son certificat
            de finalité. Rust repart du genesis, vérifie le certificat et les votes de
            chaque bloc, l'applique et doit retrouver la racine d'état de son en-tête.
  certificats  un bloc et son certificat abîmés de toutes les façons (votes retirés,
            en double, d'un autre tour, d'un autre bloc, proposeur étranger…), avec ce
            que Python en dit. Rust doit dire la même chose.
  essais    à plusieurs hauteurs, le point de reprise du nœud et des centaines de
            transactions, bonnes ou mauvaises, avec ce que Python en dit : acceptée
            (part des frais pour le proposeur, racine d'état obtenue) ou refusée
            (le motif, mot pour mot). Rust doit dire la même chose.

    python3 rust/vecteurs_regles.py            -> rust/regam-core/tests/vecteurs-regles.json.gz
"""
import argparse
import base64
import gzip
import json
import os
import random
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from regam import UNIT, KeyPair, LocalNetwork, Node, Params, checkpoint, nfts, polw, tokens  # noqa: E402
from dataclasses import replace  # noqa: E402

from regam.block import PRECOMMIT, PREVOTE, Block, Commit  # noqa: E402
from regam.chain import BlockError, Blockchain, Genesis  # noqa: E402
from regam.network import NoQuorum  # noqa: E402
from regam.consensus import make_vote  # noqa: E402
from regam.crypto import SIG_LEN, ZERO_ADDR, h  # noqa: E402
from regam.rsvm import contracts as rsvm  # noqa: E402
from regam.rsvm.host import contract_address  # noqa: E402
from regam.rsvm.script import compile_script  # noqa: E402
from regam.state import apply_tx  # noqa: E402
from regam.transaction import (Transaction, TxError, collection_close, collection_create,  # noqa: E402
                               contract_call, contract_call_nft, contract_call_token, contract_deploy, nft_burn, nft_mint,
                               nft_transfer, stake,
                               ticket, token_burn, token_close, token_create, token_mint,
                               token_transfer, transfer, unstake)
from regam.upgrades import (CALL_TOKENS, CONTRACT_NFTS, CONTRACT_RECEIPTS, CONTRACTS, CREATE_FEE, DEPOSIT_SHARES, MANDATE_LOCK,  # noqa: E402
                            NEVER, POLW2, RULES, TOKENS, activation_heights, recoveries)

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
MAINNET = "0568fed9d5d2378f056064cd9a5ba1a59536f775bf0b273016557c9d8ff16bcd"
COMPTEUR = compile_script(open(os.path.join(ROOT, "docs", "exemples-rsvm", "compteur.rsc")).read())
# A contract that takes native tokens joined to a call (rule CALL_TOKENS): it reads which
# token and how many with `token_in` and `token_value` (the instructions TOKENID, TOKENVALUE).
GUICHET = compile_script("""
contract Guichet {
    storage wanted: u256;
    storage taken: u256;
    map credit: address => u256;

    init(t: u256) { wanted = t; }

    pub token_payable fn deposit() -> u256 {
        require(token_in == wanted, "wrong token");
        require(token_value > 0, "no tokens joined");
        credit[caller] += token_value;
        taken += token_value;
        return credit[caller];
    }

    pub payable token_payable fn both() -> u256 {
        require(token_in == wanted, "wrong token");
        return value + token_value;
    }

    pub fn plain() -> u256 { return 7; }
    pub payable fn pay() -> u256 { return value; }
    pub view fn total() -> u256 { return taken; }
    receive { }
}
""")
# A contract that handles unique pieces (rule CONTRACT_NFTS): it takes a piece joined to
# a call, says who owns a piece and gives back the ones it holds (the instructions NFTID,
# NFTNUMBER, NFTOWNER and NFTSEND).
GALERIE = compile_script("""
contract Galerie {
    storage wanted: u256;
    storage count: u256;
    map from: u256 => address;

    init(c: u256) { wanted = c; }

    pub nft_payable fn deposit() -> u256 {
        require(nft_in == wanted, "wrong collection");
        from[nft_number] = caller;
        count += 1;
        return nft_number;
    }

    pub fn take_back(n: u256) {
        require(from[n] == caller, "not yours");
        from[n] = address(0);
        nft_send(wanted, n, caller);
    }

    pub fn try_give(n: u256, to: address) -> bool { return nft_send(wanted, n, to); }
    pub fn plain() -> u256 { return 7; }
    pub view fn who(n: u256) -> address { return nft_owner(wanted, n); }
    pub view fn total() -> u256 { return count; }
    receive { }
}
""")
NO_SIG = bytes(SIG_LEN)
PAYLOADS: dict[bytes, int] = {}        # every payload of the probes, once, by its number


def key(rng):
    return KeyPair(bytes(rng.getrandbits(8) for _ in range(32)))


class Sim:
    """A local network whose keys, clock and actions all come from one seed."""
    bend = 0.08

    def __init__(self, name, rng, params, deposits, users=6, rules=None, fees=None, vesting=True):
        self.name, self.rng, self.p = name, rng, params
        self.cid, self.fee = params.chain_id, params.base_fee * params.max_fee_multiplier
        self.vkeys = [key(rng) for _ in deposits]
        self.users = [key(rng) for _ in range(users)]
        self.frozen = key(rng)                       # a genesis balance under a vesting schedule
        balances = {k.address: 6_000 * UNIT for k in self.users}
        balances.update({k.address: 10 * UNIT for k in self.vkeys})
        schedule = {}
        if vesting:
            balances[self.frozen.address] = 5_000 * UNIT
            schedule[self.frozen.address] = (10, 30)
        self.genesis = Genesis(params, 1_700_000_000_000, balances,
                               [(k.public, d * params.min_deposit) for k, d in zip(self.vkeys, deposits)],
                               schedule)
        nodes = [Node(self.genesis, k, name=f"validateur-{i + 1}") for i, k in enumerate(self.vkeys)]
        self.net = LocalNetwork(nodes)
        self.rules = {r: 0 for r in RULES}
        self.rules.update(rules or {})
        self.fees = tuple(fees or ((0, CREATE_FEE),))
        for n in nodes:
            n.chain.state.activations = dict(self.rules)
            n.chain.state.create_fees = self.fees
        self.chain = nodes[0].chain
        self.blocks, self.probes, self.recoveries = [], [], {}
        self.token = self.collection = self.contract = self.guichet = self.galerie = None
        self.pieces = 0
        self.deposited = []                          # (who, number) of the pieces left at the gallery

    # ------------------------------------------------------------------ helpers
    @property
    def height(self):
        return max(n.chain.height for n in self.net.nodes)

    def ref(self, offline=()):
        return max((n for n in self.net.nodes if n not in offline), key=lambda n: n.chain.height)

    def nonce(self, kp):
        return self.ref().mempool.pending_nonce(kp.address)

    def send(self, make, kp, *args, **kw):
        return self.net.submit(make(kp, *args, self.nonce(kp), self.fee, self.cid, **kw))

    def gas(self, make, kp, *args, gas=300_000, **kw):
        base = self.ref().chain.next_base_fee()
        return self.net.submit(make(kp, *args, self.nonce(kp), base, self.cid, gas, **kw))

    def mine(self, miners, offline=()):
        """`miners`: (key, candidate for the committee). One ticket per identity and epoch."""
        node = self.ref(offline)
        chain = node.chain
        epoch, seed = chain.mining_info()
        for kp, candidate in miners:
            acc = chain.state.committed(kp.address)
            if acc.jailed or acc.stake < self.p.min_deposit or acc.ticket_epoch == epoch:
                continue
            if kp.address in node.mempool.tickets:
                continue
            proof = polw.make_proof(self.p, chain.puzzle_version(), seed, kp, epoch,
                                    chain.onion_of(kp.address))
            self.net.submit(ticket(kp, epoch, proof, self.nonce(kp), self.fee, self.cid,
                                   candidate=candidate), offline)

    def step(self, offline=()):
        tip = self.ref(offline).chain.tip
        now = tip.timestamp_ms + self.p.block_time_ms + self.rng.choice((0, 0, 0, 700))
        block, commit = self.net.step(offline=offline, now_ms=now, max_rounds=60)
        chain = self.ref(offline).chain
        st = chain.state
        assert st.check_supply()
        self.blocks.append({
            "block": base64.b64encode(block.encode()).decode(),
            "commit": base64.b64encode(commit.encode()).decode(),
            "hash": block.hash.hex(), "state_root": block.header.state_root.hex(),
            "total_supply": str(st.total_supply), "burned": str(st.burned), "minted": str(st.minted),
            "ticket_pool": str(st.ticket_pool), "accounts": len(st.accounts), "records": len(st.records),
            "validators": {a.hex(): n for a, n in sorted(chain.validators.items())},
            "txs": len(block.txs), "evidence": len(block.evidence), "base_fee": block.header.base_fee})
        return block

    def output(self):
        return {"name": self.name, "genesis": self.genesis.to_json(),
                "keys": [k.public.hex() for k in self.users + self.vkeys + [self.frozen]],
                "genesis_hash": self.chain.genesis_hash.hex(),
                "rules": {r: self.rules[r] for r in RULES}, "create_fees": [[a, str(b)] for a, b in self.fees],
                "recoveries": [[height, [[a.hex(), n] for a, n in plan]]
                               for height, plan in sorted(self.recoveries.items())],
                "blocks": self.blocks}

    # -------------------------------------------------------- everyday traffic
    def traffic(self, tokens_on=True, contracts_on=True, weight=1.0):
        rng, users = self.rng, self.users
        for _ in range(rng.randrange(1, 4)):
            a, b = rng.sample(users, 2)
            roll = rng.random() * weight
            if roll < 0.30:
                to = b.address if rng.random() < 0.8 else h(b"regam/test", bytes([rng.randrange(256)]))
                self.send(transfer, a, to, rng.choice((1, UNIT, rng.randrange(1, 40) * UNIT)))
            elif roll < 0.40:
                self.send(stake, a, rng.choice((1, self.p.min_deposit)))
            elif roll < 0.52:
                self.send(unstake, a, rng.choice((1, UNIT, self.p.min_deposit // 2)))
            elif roll < 0.57:
                self.send(transfer, self.frozen, b.address, rng.choice((UNIT, 900 * UNIT, 3_000 * UNIT)))
            elif roll < 0.75 and tokens_on and self.token:
                pick = rng.random()
                if pick < 0.5:
                    self.send(lambda k, *x: token_transfer(k, self.token, b.address, rng.randrange(1, 9), *x), a)
                elif pick < 0.75:
                    self.send(lambda k, *x: token_mint(k, self.token, b.address, rng.randrange(1, 500), *x), users[0])
                else:
                    self.send(lambda k, *x: token_burn(k, self.token, rng.randrange(1, 4), *x), a)
            elif roll < 0.90 and tokens_on and self.collection:
                pick = rng.random()
                if pick < 0.5:
                    self.pieces += 1
                    self.send(lambda k, *x: nft_mint(k, self.collection, a.address, *x,
                                                     digest=h(b"regam/test", b"doc"), label=f"pièce {self.pieces}"),
                              users[1])
                elif self.pieces:
                    number = rng.randrange(1, self.pieces + 1)
                    piece = nfts.get_piece(self.chain.state, self.collection, number)
                    owner = next((u for u in users if piece and u.address == piece.owner), None)
                    if owner and pick < 0.85:
                        self.send(lambda k, *x: nft_transfer(k, self.collection, number, b.address, *x), owner)
                    elif owner:
                        self.send(lambda k, *x: nft_burn(k, self.collection, number, *x), owner)
        if contracts_on and self.guichet and rng.random() < 0.7:
            # tokens joined to a call (refused by the nodes before the rule CALL_TOKENS), and
            # plain calls of the same functions: before the rule their two instructions are invalid
            a = users[0] if rng.random() < 0.6 else rng.choice(users)     # the creator holds the most
            fn = rng.choice(("deposit", "deposit", "both", "plain", "total"))
            if rng.random() < 0.7:
                units = rng.choice((1, 2, 5, 40, 10**7))
                self.gas(contract_call_token, a, self.guichet, self.token if rng.random() < 0.9 else bytes(32),
                         units, GUICHET.call_data(fn), gas=rng.choice((150_000, 150_000, 45_000)),
                         amount=rng.choice((0, 0, 3)))
            else:
                self.gas(contract_call, a, self.guichet, GUICHET.call_data(fn), gas=120_000)
        if contracts_on and self.galerie and rng.random() < 0.7:
            # a unique piece joined to a call (refused by the nodes before the rule
            # CONTRACT_NFTS), taken back, given, and plain calls of the same contract:
            # before the rule its four instructions are invalid
            st = self.chain.state
            number = rng.randrange(1, self.pieces + 2) if self.pieces else 1
            piece = nfts.get_piece(st, self.collection, number)
            owner = next((u for u in users if piece and u.address == piece.owner), None)
            a = owner if owner and rng.random() < 0.8 else rng.choice(users)
            pick = rng.random()
            if pick < 0.5:
                fn = rng.choice(("deposit", "deposit", "deposit", "plain", "total"))
                self.gas(contract_call_nft, a, self.galerie,
                         self.collection if rng.random() < 0.9 else bytes(32), number,
                         GALERIE.call_data(fn), gas=rng.choice((200_000, 200_000, 50_000)),
                         amount=rng.choice((0, 0, 0, 3)))
            elif pick < 0.75:
                self.gas(contract_call, rng.choice(users), self.galerie, GALERIE.call_data("take_back", number),
                         gas=150_000)
            elif pick < 0.85:
                self.gas(contract_call, rng.choice(users), self.galerie,
                         GALERIE.call_data("try_give", number, int.from_bytes(a.address, "big")), gas=150_000)
            else:
                self.gas(contract_call, a, self.galerie,
                         GALERIE.call_data(*rng.choice((("who", number), ("total",), ("plain",)))), gas=120_000)
        if contracts_on and self.contract and rng.random() < 0.3:
            self.gas(contract_call, rng.choice(users), self.contract, COMPTEUR.call_data("increment"),
                     gas=rng.choice((100_000, 30_000, 21_100)), amount=0)

    def create_assets(self, tokens_on=True, contracts_on=True):
        u = self.users
        if tokens_on and self.token is None:
            self.token = tokens.token_id(u[0].address, self.nonce(u[0]))
            self.send(lambda k, *x: token_create(k, 1_000_000, 2, "VEC", "Jeton d'essai", *x, is_open=True), u[0])
            self.collection = nfts.collection_id(u[1].address, self.nonce(u[1]))
            self.send(lambda k, *x: collection_create(k, "ART", "Collection d'essai", *x), u[1])
            self.send(lambda k, *x: token_create(k, 77, 0, "FIXE", "Jeton fermé", *x), u[3])
        if contracts_on and self.contract is None:
            self.contract = contract_address(u[2].address, self.nonce(u[2]))
            self.gas(contract_deploy, u[2], COMPTEUR.runtime, gas=600_000, init=COMPTEUR.init)
        if contracts_on and self.token and self.guichet is None:
            self.guichet = contract_address(u[2].address, self.nonce(u[2]))
            self.gas(contract_deploy, u[2], GUICHET.runtime, gas=1_500_000, init=GUICHET.init,
                     args=GUICHET.init_args(int.from_bytes(self.token, "big")))
        if contracts_on and self.collection and self.galerie is None:
            self.galerie = contract_address(u[4].address, self.nonce(u[4]))
            self.gas(contract_deploy, u[4], GALERIE.runtime, gas=1_500_000, init=GALERIE.init,
                     args=GALERIE.init_args(int.from_bytes(self.collection, "big")))

    def miners(self, candidates=True, share=1.0):
        rng = self.rng
        out = [(k, candidates) for k in self.vkeys]
        out += [(k, False) for k in self.users]
        return [m for m in out if rng.random() < share]

    def double_vote(self, cheater):
        height = self.height + 1
        for label in (b"x", b"y"):
            self.net.broadcast_vote(make_vote(cheater, self.cid, 0, height, 0, PREVOTE, h(b"regam/test", label)))

    def gallery_round(self, height):
        """A piece joined to a call by its owner, and two blocks later taken back."""
        if not (self.galerie and self.pieces):
            return
        st = self.chain.state
        if height % 4 == 0:
            for number in range(1, self.pieces + 1):
                piece = nfts.get_piece(st, self.collection, number)
                owner = next((u for u in self.users if piece and u.address == piece.owner), None)
                if owner:
                    self.gas(contract_call_nft, owner, self.galerie, self.collection, number,
                             GALERIE.call_data("deposit"), gas=200_000)
                    self.deposited.append((owner, number))
                    break
        elif height % 4 == 2 and self.deposited:
            owner, number = self.deposited.pop(0)
            self.gas(contract_call, owner, self.galerie, GALERIE.call_data("take_back", number), gas=150_000)

    # ------------------------------------------------------------------ probes
    def probe(self):
        self.probes.append(probes(self))


# ------------------------------------------------------------- the three chains
def chain_vie(rng, blocks):
    """Every rule from the first block, with the version 2 tickets."""
    p = Params(epoch_blocks=5, committee_min=3, max_block_txs=16, puzzle_log_n=4, puzzle_r=1, puzzle_bits=2,
               unbonding_blocks=7, halving_blocks=12, fee_burn_until=30, mining_reserve=150 * UNIT,
               max_missed_votes=3, exclusion_epochs=1, exclusion_epochs_max=3, max_unbonding_entries=3)
    sim = Sim("vie", rng, p, (10, 10, 20, 5, 3))
    absent = {sim.net.nodes[3]}
    for height in range(1, blocks + 1):
        down = absent if 20 <= height <= 27 else ()
        if height == 1:
            for k in sim.users[:5]:
                sim.send(stake, k, 2 * p.min_deposit)
            sim.create_assets()
        else:
            sim.traffic()
        if height % 3 == 0 and sim.guichet:   # tokens joined to a call, all along the chain
            sim.gas(contract_call_token, sim.users[0], sim.guichet, sim.token, height,
                    GUICHET.call_data("deposit" if height % 2 else "both"), gas=150_000)
        sim.gallery_round(height)             # unique pieces joined to a call, all along the chain
        if height == 8:
            sim.double_vote(sim.vkeys[4])
        if height == 14:                      # a block more than half full: the fee rises
            for i in range(14):
                sim.send(transfer, sim.users[i % 6], sim.users[(i + 1) % 6].address, 1 + i)
        if height in (28, 29, 30):            # three withdrawals in progress: no fourth
            sim.send(unstake, sim.users[0], 1)
        if height == 31:
            sim.send(lambda k, *x: token_close(k, sim.token, *x), sim.users[0])
        if height == 36:
            sim.send(lambda k, *x: collection_close(k, sim.collection, *x), sim.users[1])
        sim.mine([m for m in sim.miners() if m[0] is not sim.vkeys[3] or not down], down)
        sim.step(down)
        if height in (5, 13, 25, 30, 38):
            sim.probe()
    assert any(b["evidence"] for b in sim.blocks) and len({b["base_fee"] for b in sim.blocks}) > 1
    assert tokens.balance_of(sim.chain.state, sim.token, sim.guichet) > 0      # tokens came with calls
    assert len({len(b["validators"]) for b in sim.blocks}) > 2      # slashed, put aside, back
    return sim


def chain_mainnet(rng, blocks):
    """Like the mainnet today: version 1 tickets, no contracts, rules that start
    later, a committee drawn among more candidates than seats."""
    while True:
        sim = mainnet_once(rng, blocks)
        if sim is not None:
            return sim


def mainnet_once(rng, blocks):
    """The chain of chain_mainnet with the keys of this try. None when the draw of the
    committee (three votes among sixteen, by the hash of each key) gave all three to one
    member: the chain needs a member that leaves and others that stay. It happens about
    three times in a hundred (4 x C(4,3) / C(16,3)); the keys are new at every try, the
    next one is another draw."""
    p = Params(epoch_blocks=5, committee_min=3, committee_max=3, max_lottery_entries=4, max_block_txs=40,
               puzzle_log_n=4, puzzle_r=1, puzzle_bits=2, unbonding_blocks=6, max_block_tickets=3)
    rules = {MANDATE_LOCK: 11, TOKENS: 16, CONTRACTS: NEVER, CONTRACT_RECEIPTS: NEVER, POLW2: NEVER,
             CALL_TOKENS: NEVER, DEPOSIT_SHARES: NEVER, CONTRACT_NFTS: NEVER}
    sim = Sim("mainnet", rng, p, (4, 4, 4, 4), rules=rules)
    for height in range(1, blocks + 1):
        if height == 1:
            for k in sim.users[:4]:
                sim.send(stake, k, 2 * p.min_deposit)
        elif height == 7:                     # before the rule: a member may still withdraw it all
            st = sim.chain.state
            if len(st.committee) < 2:
                return None
            leaver = min(zip(st.committee_votes, st.committee))[1]
            sim.send(unstake, next(k for k in sim.vkeys if k.address == leaver), 4 * p.min_deposit)
        else:
            sim.traffic(tokens_on=height >= 17, contracts_on=False)
        if height >= 16:
            sim.create_assets(contracts_on=False)
        if 21 <= height <= 25:                # an epoch with a single miner: the whole pool is its
            st = sim.chain.state
            if height == 21:                  # chosen once: the traffic may give another user a deposit meanwhile
                lone = [(k, False) for k in sim.users if st.get(k.address).stake >= p.min_deposit][:1]
            sim.mine(lone)
        elif not 6 <= height <= 10:           # an epoch without any ticket: the committee stays
            sim.mine(sim.miners())
        sim.step()
        st = sim.chain.state
        if height == 6:                       # more candidates than seats: three votes drawn among sixteen
            assert sum(st.committee_votes) == 3
        if height == 11:                      # kept as it was, but no votes without a deposit behind them
            assert st.committee_votes[st.committee.index(leaver)] == 0 and sum(st.committee_votes) > 0
        if height == 25:
            assert len(st.tickets) == 1
        if height in (9, 15, 22):
            sim.probe()
    return sim


def chain_bascule(rng, blocks):
    """Rules that start in the middle of the chain, and a creation fee that changes."""
    # (a validator has six deposits and at most four votes: its six shares of the miners' pool
    # are not capped as its votes are)
    p = Params(epoch_blocks=5, committee_min=3, max_block_txs=50, puzzle_log_n=4, puzzle_r=1, puzzle_bits=2,
               unbonding_blocks=4, max_lottery_entries=4)
    # (the miners' pool: equal shares for the epochs paid before block 16, by deposit from it)
    # (unique pieces in contracts from block 16: before it a call that joins a piece is an
    # unknown transaction, and the four instructions of the rule are invalid)
    rules = {CONTRACTS: 6, CONTRACT_RECEIPTS: 11, POLW2: 16, CALL_TOKENS: 11, DEPOSIT_SHARES: 16,
             CONTRACT_NFTS: 16}
    sim = Sim("bascule", rng, p, (6, 6, 6, 6), rules=rules, fees=((0, CREATE_FEE), (9, CREATE_FEE // 10)),
              vesting=False)
    for height in range(1, blocks + 1):
        if height == 1:
            for k in sim.users[:4]:
                sim.send(stake, k, 2 * p.min_deposit)
        sim.create_assets(contracts_on=height >= 6)
        if height in (8, 9, 10):
            sim.send(lambda k, *x: token_create(k, 5, 0, f"T{height}", "Avant et après", *x), sim.users[4])
        sim.traffic(contracts_on=height >= 7)
        if height in (8, 9):                  # before the rule, its two instructions are invalid
            sim.gas(contract_call, sim.users[0], sim.guichet, GUICHET.call_data("deposit" if height == 8 else "both"),
                    gas=120_000)
        if height >= 11 and sim.guichet:      # from the first block of the rule: tokens joined to a call
            sim.gas(contract_call_token, sim.users[0], sim.guichet, sim.token, height,
                    GUICHET.call_data("deposit" if height % 3 else "both"), gas=150_000, amount=height % 2)
        if height in (12, 13):                # two pieces for the first user, before the rule of the pieces
            sim.pieces += 1
            sim.send(lambda k, *x: nft_mint(k, sim.collection, sim.users[0].address, *x, label=f"pièce {sim.pieces}"),
                     sim.users[1])
        if height in (14, 15) and sim.galerie:   # before the rule: an unknown transaction, invalid instructions
            sim.gas(contract_call_nft, sim.users[0], sim.galerie, sim.collection, 1,
                    GALERIE.call_data("deposit"), gas=200_000)
            sim.gas(contract_call, sim.users[0], sim.galerie, GALERIE.call_data("who", 1), gas=120_000)
        if height >= 16:                      # from the first block of the rule
            sim.gallery_round(height)
        sim.mine(sim.miners())
        sim.step()
        if height in (5, 10, 15, 20):
            sim.probe()
    return sim


def chain_tiers(rng):
    """Never more than a third of the votes put aside in one epoch: the second
    silent member would bring them to exactly a third, and stays."""
    p = Params(epoch_blocks=20, committee_min=3, max_missed_votes=2, puzzle_log_n=4, puzzle_r=1, puzzle_bits=2)
    sim = Sim("tiers", rng, p, (16, 16, 8, 8), users=1, vesting=False)
    first, second = sim.net.nodes[3], sim.net.nodes[2]
    for height in range(1, 11):
        sim.step({first} if height < 6 else {first, second})
    st = sim.chain.state
    assert st.excluded_votes == 8 and st.get(first.address).strikes == 1
    assert st.get(second.address).strikes == 0 and second.address in sim.chain.validators
    return sim


def chain_relance(rng):
    """Half of the committee is gone for good: the chain stops, the operators list the
    gone members with the stuck height, and the others finalize blocks again
    (upgrades.RECOVERIES, docs/RELANCE.md)."""
    p = Params(epoch_blocks=3, committee_min=3, max_missed_votes=4, exclusion_epochs=2,
               exclusion_epochs_max=6, puzzle_log_n=4, puzzle_r=1, puzzle_bits=2)
    # Contracts and the tokens joined to a call without the rule TOKENS: such a call is
    # then an unknown transaction, it needs the three rules.
    sim = Sim("relance", rng, p, (10, 10, 10, 10), vesting=False, rules={TOKENS: NEVER})
    for _ in range(3):
        sim.step()
    gone = set(sim.net.nodes[2:])
    alive = [n for n in sim.net.nodes if n not in gone]
    try:
        sim.net.step(offline=gone, now_ms=sim.chain.tip.timestamp_ms + p.block_time_ms, max_rounds=12)
        raise AssertionError("two validators of four cannot finalize a block")
    except NoQuorum:
        pass
    stuck = sim.height + 1
    # The stuck block opens an epoch: the pause is counted from that epoch, not from
    # the one of the tip. A second restart, one epoch later, pushes it one epoch further.
    assert stuck == 4
    sim.recoveries = {stuck: tuple((g.address, 5) for g in gone), stuck + 3: tuple((g.address, 5) for g in gone)}
    for n in alive:
        n.chain.recoveries = dict(sim.recoveries)
        n.chain._refresh_validators()
    # a node that runs this version from the start counts two voters after that block
    sim.blocks[-1]["validators"] = {a.hex(): v for a, v in sorted(sim.chain.validators.items())}
    for _ in range(9):                         # ... through the end of an epoch
        sim.mine([(n.kp, True) for n in alive], gone)
        sim.step(gone)
    st = sim.chain.state
    assert len(sim.chain.validators) == 2 and all(st.get(g.address).barred_until == 7 for g in gone)
    sim.probe()
    return sim


def certificates(sim, height):
    """One final block of `sim` and its certificate, bent in every way, with what
    Python says of each: refused (the reason) or accepted (None)."""
    store, cid = sim.chain.store, sim.cid
    raws = [store.get(h) for h in range(1, height + 1)]

    def before():
        chain = Blockchain(sim.genesis)
        chain.state.activations, chain.state.create_fees = dict(sim.rules), sim.fees
        for raw_block, raw_commit in raws[:-1]:
            chain.commit_block(Block.decode(raw_block), Commit.decode(raw_commit), persist=False)
        return chain

    block, commit = Block.decode(raws[-1][0]), Commit.decode(raws[-1][1])
    parent = Block.decode(raws[-2][0])
    chain = before()
    voters = [k for k in sim.vkeys if k.address in chain.validators]
    absent = [k for k in voters if k.address not in {v.validator for v in commit.votes}]
    assert block.votes and len(voters) > 2 and absent

    def sign(b, keys=None, round_=0):
        return Commit(height, round_, b.hash, tuple(
            make_vote(k, cid, 0, height, round_, PRECOMMIT, b.hash) for k in (keys or voters)))

    def with_votes(votes):
        return Block(replace(block.header, votes_root=Block.votes_root(votes)), block.txs, block.evidence,
                     block.inbound, tuple(votes))

    def header(**kw):
        return Block(replace(block.header, **kw), block.txs, block.evidence, block.inbound, block.votes)

    def parent_vote(k, round_=0, target=None):
        return make_vote(k, cid, 0, height - 1, round_, PRECOMMIT, target or parent.hash)

    smallest = min(commit.votes, key=lambda v: chain.validators[v.validator])
    forged = replace(smallest, signature=smallest.signature[:-1] + bytes([smallest.signature[-1] ^ 1]))
    v = list(block.votes)
    carried = [k for k in voters if k.address in {x.validator for x in v}]
    turn = v[0].round                      # the round at which the parent was finalized
    key_of = {k.address: k for k in voters}
    first, last = key_of[v[0].validator], key_of[v[-1].validator]
    cases = [
        ("le vrai bloc et son vrai certificat", block, commit),
        ("certificat : une seule voix", block, replace(commit, votes=commit.votes[:1])),
        ("certificat : pour un autre bloc (hauteur)", block, replace(commit, height=height + 1)),
        ("certificat : pour un autre bloc (empreinte)", block, replace(commit, block_hash=parent.hash)),
        ("certificat : des votes d'un autre tour", block, replace(commit, round=commit.round + 1)),
        ("certificat : la même voix répétée", block, replace(commit, votes=commit.votes[:1] * 4)),
        ("certificat : signé par des inconnus", block, sign(block, sim.users + [sim.frozen])),
        ("certificat : une signature fausse, et il manque alors des voix", block,
         replace(commit, votes=tuple(forged if x is smallest else x for x in commit.votes))),
        ("certificat : la signature fausse d'abord, la vraie ensuite", block,
         replace(commit, votes=(forged,) + commit.votes)),
        ("certificat : signé à nouveau par tous, à un autre tour", block, sign(block, round_=3)),
    ]
    for label, votes in (
            ("bloc sans les votes de son parent", []),
            ("bloc : un vote en double", v + v[:1]),
            ("bloc : trop peu de votes", v[:1]),
            ("bloc : un vote pour un autre bloc", v[:-1] + [parent_vote(last, turn, h(b"regam/test", b"autre"))]),
            ("bloc : un vote d'un autre tour parmi les autres", v[:-1] + [parent_vote(last, turn + 1)]),
            ("bloc : le premier vote d'un autre tour, les autres du bon", [parent_vote(first, turn + 1)] + v[1:]),
            ("bloc : un vote à la signature fausse", v[:-1] + [replace(v[-1], signature=bytes(SIG_LEN))]),
            ("bloc : le vote de quelqu'un qui n'est pas du comité", v + [parent_vote(sim.users[0], turn)]),
            ("bloc : les mêmes votants, signés à un autre tour", [parent_vote(k, turn + 2) for k in carried]),
            ("bloc : avec le vote de l'absent (il n'est plus compté absent)",
             sorted(v + [parent_vote(absent[0], turn)], key=lambda x: x.validator))):
        b = with_votes(votes)
        cases.append((label, b, sign(b)))
    for label, kw in (
            ("bloc : un proposeur hors du comité", {"proposer": sim.users[0].address}),
            ("bloc : des frais de bloc faux", {"base_fee": block.header.base_fee + 1}),
            ("bloc : daté trop tôt", {"timestamp_ms": parent.header.timestamp_ms + 1}),
            ("bloc : un compte de transactions faux", {"tx_count": block.header.tx_count + 1}),
            ("bloc : une autre racine d'état", {"state_root": h(b"regam/test", b"racine")}),
            ("bloc : une racine de reçus de contrats en trop ou en moins",
             {"rsvm_root": None if block.header.rsvm_root else h(b"regam/test", b"recus")}),
            ("bloc : pas à la suite", {"height": height + 1})):
        b = header(**kw)
        cases.append((label, b, replace(sign(b), height=b.header.height) if "height" not in kw else
                      Commit(b.header.height, 0, b.hash, tuple(
                          make_vote(k, cid, 0, b.header.height, 0, PRECOMMIT, b.hash) for k in voters))))
    blobs, out = {}, []
    for label, b, c in cases:
        if chain.height != height - 1:
            chain = before()                           # the last case was accepted
        try:
            chain.commit_block(b, c, persist=False)
            said = None
        except BlockError as e:
            said = str(e)
        out.append({"what": label, "block": blobs.setdefault(b.encode(), len(blobs)),
                    "commit": blobs.setdefault(c.encode(), len(blobs)), "refused": said})
    reasons = {x["refused"] for x in out}
    assert out[0]["refused"] is None and len(reasons) >= 11 and sum(x["refused"] is None for x in out) >= 3, reasons
    return {"chain": sim.name, "height": height,
            "blobs": [base64.b64encode(x).decode() for x in blobs], "cases": out}


# ----------------------------------------------------------------------- probes
def raw(kind, kp, nonce, to=ZERO_ADDR, amount=0, fee=1, ptype=0, payload=b"", chain_id=0):
    return Transaction(chain_id, kind, kp.public, nonce, to, amount, fee, ptype, payload, NO_SIG)


def variants(rng, tx, base_fee, spendable):
    """A transaction and the same one bent in every direction."""
    def copy(**kw):
        d = dict(chain_id=tx.chain_id, kind=tx.kind, sender_pub=tx.sender_pub, nonce=tx.nonce, to=tx.to,
                 amount=tx.amount, fee=tx.fee, payload_type=tx.payload_type, payload=tx.payload,
                 signature=NO_SIG)
        d.update(kw)
        return Transaction(**d)
    pl = tx.payload
    out = [tx, copy(nonce=tx.nonce + 1), copy(chain_id=tx.chain_id + 1), copy(fee=base_fee - 1), copy(fee=base_fee),
           copy(fee=(1 << 64) - 1), copy(amount=0), copy(amount=1), copy(amount=(1 << 64) - 1),
           copy(to=ZERO_ADDR), copy(to=h(b"regam/test", b"ailleurs")), copy(payload_type=1),
           copy(payload_type=2), copy(payload=pl[:-1]), copy(payload=pl + b"\0"), copy(payload=b""),
           copy(payload=bytes(rng.getrandbits(8) for _ in pl)), copy(kind=0), copy(kind=17), copy(kind=18),
           copy(kind=19), copy(kind=200)]
    if tx.nonce:
        out.append(copy(nonce=tx.nonce - 1))
    if pl:
        i = rng.randrange(len(pl))
        out.append(copy(payload=pl[:i] + bytes([pl[i] ^ (1 << rng.randrange(8))]) + pl[i + 1:]))
        out.append(copy(payload=pl[:-1] + bytes([(pl[-1] + 1) % 256])))
    for edge in (spendable - base_fee - 1, spendable - base_fee, spendable - base_fee + 1, spendable):
        if 0 < edge < 1 << 64:
            out.append(copy(amount=edge))
    for other in range(1, 19):
        if other != tx.kind and rng.random() < 0.25:
            out.append(copy(kind=other))
    return out


def probes(sim):
    """Transactions tried one by one on the state of the tip, as the next block
    would apply them; nothing is kept between two of them."""
    rng, chain, p = sim.rng, sim.chain, sim.p
    st = chain.state
    assert st._journal is None
    height, base_fee = chain.height + 1, chain.next_base_fee()
    cid, fee = sim.cid, sim.fee
    timestamp = chain.tip.timestamp_ms + p.block_time_ms
    flags = tuple(st.rule(r, height) for r in (TOKENS, CONTRACTS, POLW2, CALL_TOKENS)) + (st.nft_calls(height),)
    epoch, seed = chain.mining_info()
    known = sim.users + sim.vkeys + [sim.frozen]
    sitting = [k for k in sim.vkeys if k.address in st.committee]
    senders = [sim.users[0], sim.users[1], rng.choice(sim.users[2:]), rng.choice(sitting),
               rng.choice(sim.vkeys + [sim.frozen])]
    senders = list(dict.fromkeys(senders)) + [key(rng)]         # and somebody the chain never saw
    other = sim.users[5].address
    some_hash = h(b"regam/test", b"inconnu")
    seeds = []
    for kp in senders:
        acc = st.get(kp.address)
        n, spend = acc.nonce, acc.spendable(height)
        mk = lambda kind, **kw: raw(kind, kp, n, fee=fee, chain_id=cid, **kw)      # noqa: E731
        txs = [mk(1, to=other, amount=UNIT), mk(1, to=kp.address, amount=5),
               mk(2, amount=p.min_deposit), mk(2, amount=1),
               mk(3, amount=1), mk(3, amount=max(1, min(acc.stake, (1 << 64) - 1))),
               mk(3, amount=min(acc.stake + 1, (1 << 64) - 1))]
        # --- mining tickets: the right proof, then wrong epochs and wrong forms
        version = 2 if flags[2] else 1
        if acc.stake >= p.min_deposit and not acc.jailed:
            proof = polw.make_proof(p, version, seed, kp, epoch, chain.onion_of(kp.address))
            for cand in (0, 1, 2):
                txs.append(mk(4, payload=epoch.to_bytes(8, "big") + proof + bytes([cand])))
            txs.append(mk(4, payload=(epoch + 1).to_bytes(8, "big") + proof + b"\1"))
            if version == 2:
                body = epoch.to_bytes(8, "big") + proof
                for mode in (0, 1, 2):
                    txs.append(mk(4, payload=body[:-33] + bytes([mode]) + body[-32:] + b"\0"))
                    txs.append(mk(4, payload=body[:-33] + bytes([mode]) + some_hash + b"\0"))
            wrong = polw.make_proof(p, version, some_hash, kp, epoch, chain.onion_of(kp.address))
            txs.append(mk(4, payload=epoch.to_bytes(8, "big") + wrong + b"\0"))
        txs.append(mk(4, payload=epoch.to_bytes(8, "big") + bytes(8) + b"\0"))
        # --- tokens and pieces
        txs.append(mk(5, amount=1000, payload=tokens.create_payload(3, "ABC", "Un jeton", True)))
        txs.append(mk(5, amount=1, payload=tokens.create_payload(18, "Z9", "é" * 24)))
        for bad in (bytes([19, 0, 1]) + b"A" + b"\1n", bytes([0, 2, 1]) + b"A" + b"\1n",
                    bytes([0, 0, 1]) + b"a" + b"\1n", bytes([0, 0, 1]) + b"A" + b"\2 n",
                    bytes([0, 0, 1]) + b"A" + b"\2n\x7f", bytes([0, 0, 1]) + b"A" + b"\2\xff\xfe",
                    bytes([0, 0, 1]) + b"A" + b"\3n\xe2\x80", bytes([0, 0, 1]) + b"A" + "\4n　".encode(),
                    bytes([0, 0, 13]) + b"A" * 13 + b"\1n", bytes([0, 0, 0]) + b"\1n", bytes([0, 0, 1]) + b"A\0"):
            txs.append(mk(5, amount=9, payload=bad))
        for tid in filter(None, (sim.token, some_hash)):
            held = tokens.balance_of(st, tid, kp.address)
            for amount in {1, max(1, held), held + 1}:
                txs += [mk(6, to=other, amount=amount, payload=tid), mk(6, to=kp.address, amount=amount, payload=tid),
                        mk(7, to=other, amount=amount, payload=tid), mk(8, amount=amount, payload=tid)]
            txs.append(mk(9, payload=tid))
        txs.append(mk(10, payload=nfts.collection_payload("COL", "Une collection")))
        txs.append(mk(10, payload=b"\1A\2 x"))
        for cid_ in filter(None, (sim.collection, some_hash)):
            txs.append(mk(11, to=other, payload=nfts.piece_payload(cid_, some_hash, "une pièce")))
            txs.append(mk(11, to=other, payload=nfts.piece_payload(cid_)))
            txs.append(mk(11, to=other, payload=cid_ + some_hash + b"\2\x01x"))
            for number in (0, 1, 2, sim.pieces, sim.pieces + 1):
                pid = cid_ + number.to_bytes(8, "big")
                txs += [mk(12, to=other, payload=pid), mk(13, payload=pid)]
            txs.append(mk(14, payload=cid_))
        # --- contracts
        deploy = rsvm.deploy_payload(COMPTEUR.init, COMPTEUR.runtime)
        for gas in (0, 1, 100_000, 600_000, 2_000_000, 9_000_000):
            txs.append(raw(15, kp, n, fee=base_fee + gas, payload=deploy, chain_id=cid))
            txs.append(raw(16, kp, n, to=sim.contract or other, fee=base_fee + gas, chain_id=cid,
                           payload=COMPTEUR.call_data("increment")))
        txs.append(raw(15, kp, n, fee=base_fee + 600_000, amount=7, payload=deploy, chain_id=cid))
        txs.append(raw(16, kp, n, to=other, fee=base_fee + 50_000, chain_id=cid, payload=b"\0\1\2"))
        txs.append(raw(16, kp, n, to=sim.contract or other, fee=base_fee + 50_000, amount=3, chain_id=cid))
        txs.append(raw(16, kp, n, to=sim.contract or other, fee=base_fee + 90_000, chain_id=cid,
                       payload=bytes(rng.getrandbits(8) for _ in range(36))))
        # --- calls that join tokens (rule CALL_TOKENS)
        deposit = GUICHET.call_data("deposit")
        for tid in filter(None, (sim.token, some_hash)):
            held = tokens.balance_of(st, tid, kp.address)
            for units in sorted({1, max(1, held), held + 1}):
                payload = tid + units.to_bytes(8, "big") + deposit
                needed = rsvm.intrinsic_gas(payload, False, joins_tokens=True)
                for gas in (0, needed - 10_000, needed - 1, needed, needed + 300, 200_000):
                    txs.append(raw(17, kp, n, to=sim.guichet or other, fee=base_fee + gas, payload=payload, chain_id=cid))
            one = tid + (1).to_bytes(8, "big")
            for to, amount, payload in (
                    (sim.guichet or other, 3, one + GUICHET.call_data("both")),
                    (sim.guichet or other, 0, one + GUICHET.call_data("plain")),     # tokens not accepted
                    (sim.guichet or other, 0, one),                                  # the receive path
                    (sim.contract or other, 0, one + deposit),                       # a contract that ignores them
                    (other, 0, one + deposit), (ZERO_ADDR, 0, one + deposit),
                    (sim.guichet or other, 0, tid + bytes(8) + deposit),             # no units
                    (sim.guichet or other, 0, tid[:31]), (sim.guichet or other, 0, tid + b"\0\0\1"),
                    (sim.guichet or other, 0, one + bytes(4096)), (sim.guichet or other, 0, one + bytes(4097))):
                txs.append(raw(17, kp, n, to=to, amount=amount, fee=base_fee + 2_000_000, payload=payload, chain_id=cid))
        # --- calls that join a unique piece (rule CONTRACT_NFTS)
        gallery = sim.galerie or other
        keep = GALERIE.call_data("deposit")
        for cid_ in filter(None, (sim.collection, some_hash)):
            for number in sorted({0, 1, 2, 3, sim.pieces, sim.pieces + 1}):
                payload = cid_ + number.to_bytes(8, "big") + keep
                needed = rsvm.intrinsic_gas(payload, False, joins_piece=True)
                for gas in (needed - 1, needed, needed + 300, 250_000):
                    txs.append(raw(18, kp, n, to=gallery, fee=base_fee + gas, payload=payload, chain_id=cid))
            held = (k for k in range(1, sim.pieces + 1) for q in (nfts.get_piece(st, cid_, k),)
                    if q is not None and q.owner == kp.address)
            mine = next(held, 1)
            one = cid_ + mine.to_bytes(8, "big")                                     # a piece of this sender, if any
            for to, amount, payload in (
                    (gallery, 3, one + keep),                                        # deposit is not payable
                    (gallery, 0, one + GALERIE.call_data("plain")),                  # piece not accepted
                    (gallery, 0, one + GALERIE.call_data("who", mine)),
                    (gallery, 0, one),                                               # the receive path
                    (sim.contract or other, 0, one + keep),                          # a contract that ignores it
                    (sim.guichet or other, 0, one + GUICHET.call_data("plain")),
                    (other, 0, one + keep), (ZERO_ADDR, 0, one + keep),
                    (gallery, 0, cid_[:31]), (gallery, 0, cid_ + b"\0\0\1"), (gallery, 0, cid_ + b"\1"),
                    (gallery, 0, one + bytes(4096)), (gallery, 0, one + bytes(4097))):
                txs.append(raw(18, kp, n, to=to, amount=amount, fee=base_fee + 2_000_000, payload=payload, chain_id=cid))
        for call in (("deposit",), ("take_back", 1), ("take_back", 2), ("try_give", 1, int.from_bytes(other, "big")),
                     ("who", 1), ("who", 0), ("who", sim.pieces + 1), ("who", 1 << 64), ("plain",), ("total",)):
            txs.append(raw(16, kp, n, to=gallery, fee=base_fee + 150_000, chain_id=cid,   # without a piece
                           payload=GALERIE.call_data(*call)))
        for fn in ("deposit", "both", "plain", "total"):                             # without tokens
            txs.append(raw(16, kp, n, to=sim.guichet or other, fee=base_fee + 150_000, chain_id=cid,
                           payload=GUICHET.call_data(fn)))
        for bad in (b"", rsvm.Writer().var(b"").var(b"").var(b"").done(),
                    rsvm.Writer().var(b"").var(b"\0").var(b"").done() + b"\0",
                    rsvm.Writer().var(b"").var(bytes(24_577)).var(b"").done(),
                    rsvm.Writer().var(b"").var(bytes(12_000)).var(b"").done()):
            txs.append(raw(15, kp, n, fee=base_fee + 2_000_000, payload=bad, chain_id=cid))
        for tx in txs:
            seeds.append((tx, spend))
    tried = []
    for tx, spend in seeds:
        tried += variants(rng, tx, base_fee, spend) if rng.random() < sim.bend else [tx]
    out, seen, payloads, extra = [], set(), PAYLOADS, {}
    for tx in tried:
        data = tx.encode()
        if data in seen:
            continue
        seen.add(data)
        # compact form: the sender by its number, the payload by its number, no signature
        who = next((i for i, k in enumerate(known) if k.public == tx.sender_pub), None)
        if who is None:
            who = len(known) + extra.setdefault(tx.sender_pub, len(extra))
        entry = {"tx": [tx.chain_id, tx.kind, who, tx.nonce, tx.to.hex(), str(tx.amount), str(tx.fee),
                        tx.payload_type, payloads.setdefault(tx.payload, len(payloads))]}
        try:
            tx.check_static(p, *flags)
            entry["static"] = None
        except TxError as e:
            entry["static"] = str(e)
        # A block's transactions always pass the static checks first; the rules of the
        # state are tried all the same on what those checks refuse, as long as Python
        # answers at all (some malformed payloads make it stop on an error of its own).
        st.snapshot()
        try:
            st.begin_block(height, chain.tip_hash, timestamp)
            share = apply_tx(st, tx, base_fee, height)
            entry["apply"] = {"fee": str(share), "root": st.root().hex(), "gas": st.block_gas_used,
                              "receipt": st.receipts_rsvm[0].hash().hex() if st.receipts_rsvm else None,
                              "supply": str(st.total_supply)}
        except TxError as e:
            entry["apply"] = {"refused": str(e)}
        except Exception:                      # noqa: BLE001 (not a verdict: nothing to compare)
            assert entry["static"] is not None, "a transaction that passed the static checks"
            entry["apply"] = None
        finally:
            st.revert()
        out.append(entry)
    assert st.root() == chain.tip.state_root           # nothing was kept
    ok = sum(1 for e in out if e["static"] is None and "fee" in e["apply"])
    assert ok > 5 and len(out) - ok > 100, (ok, len(out))
    return {"chain": sim.name, "height": height, "timestamp_ms": timestamp, "base_fee": base_fee,
            "picture": base64.b64encode(checkpoint.encode(chain)).decode(), "tip": chain.tip.encode().hex(),
            "extra_keys": [k.hex() for k in extra], "probes": out}


def formulas(rng):
    """Small pure functions, on random and edge values."""
    from regam.chain import next_base_fee
    from regam.config import block_reward, fee_burn
    from regam.block import Header
    out = {"base_fee": [], "reward": [], "burn": []}
    for _ in range(300):
        p = Params(max_block_txs=rng.choice((1, 2, 3, 16, 1000)), max_fee_multiplier=rng.choice((1, 2, 10)),
                   halving_blocks=rng.choice((1, 7, 12, 31_536_000)), fee_burn_until=rng.choice((0, 30, 10**8)),
                   mining_reserve=rng.choice((0, 150 * UNIT, 600_000_000 * UNIT)),
                   fee_burn_bps=rng.choice((0, 1, 5000, 10_000)))
        base = rng.choice((p.base_fee, p.base_fee + rng.randrange(900_000), p.base_fee * p.max_fee_multiplier))
        count = rng.randrange(0, p.max_block_txs + 1)
        parent = Header(p.chain_id, 0, 5, *([bytes(32)] * 8), 0, bytes(32), base, count)
        out["base_fee"].append([p.max_block_txs, p.max_fee_multiplier, base, count, next_base_fee(p, parent)])
        height = rng.choice((1, 2, 7, 8, 12, 13, 700, 2_000, 10**9))
        minted = rng.choice((0, 149 * UNIT, 150 * UNIT, rng.randrange(600_000_000 * UNIT)))
        minted = min(minted, p.mining_reserve)
        out["reward"].append([p.halving_blocks, str(p.mining_reserve), height, str(minted),
                              str(block_reward(p, height, minted))])
        fee = rng.randrange(1, 10**7)
        out["burn"].append([p.fee_burn_bps, p.fee_burn_until, height, fee, fee_burn(p, height, fee)])
    # the version 1 puzzle at the size of the mainnet (16 MiB of memory) and at smaller ones
    out["scrypt"] = []
    for p in (Params(), Params(puzzle_log_n=10, puzzle_r=2, puzzle_bits=3), Params(puzzle_log_n=4, puzzle_r=1, puzzle_bits=9)):
        kp, seed = key(rng), bytes(rng.getrandbits(8) for _ in range(32))
        good = polw.solve(p, seed, kp.public)
        for nonce in (good, bytes(8), (int.from_bytes(good, "big") + 1).to_bytes(8, "big")):
            out["scrypt"].append([p.puzzle_log_n, p.puzzle_r, p.puzzle_bits, seed.hex(), kp.public.hex(),
                                  nonce.hex(), polw.verify(p, seed, kp.public, nonce)])
        out["scrypt"].append([p.puzzle_log_n, p.puzzle_r, p.puzzle_bits, bytes(32).hex(), kp.public.hex(),
                              good.hex(), polw.verify(p, bytes(32), kp.public, good)])
    return out


if __name__ == "__main__":
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--sortie", default=os.path.join(here, "regam-core", "tests", "vecteurs-regles.json.gz"))
    ap.add_argument("--blocs", type=int, default=40)
    ap.add_argument("--graine", type=int, default=7342)
    ap.add_argument("--essais", type=float, default=0.02,
                    help="part des transactions d'essai déclinées en une trentaine de variantes")
    args = ap.parse_args()
    rng = random.Random(args.graine)
    Sim.bend = args.essais
    sims = [chain_vie(rng, max(args.blocs, 40)), chain_mainnet(rng, 26), chain_bascule(rng, 22),
            chain_tiers(rng), chain_relance(rng)]
    default = Params()
    data = {"chains": [s.output() for s in sims],
            "probes": [x for s in sims for x in s.probes],
            "payloads": [x.hex() for x in PAYLOADS],
            "certificates": certificates(sims[3], 4),
            "formulas": formulas(rng),
            "mainnet": {"genesis_hash": MAINNET,
                        "rules": activation_heights(bytes.fromhex(MAINNET)), "rule_names": list(RULES),
                        "recoveries": len(recoveries(bytes.fromhex(MAINNET))),
                        "params_hash": h(b"regam/params", default.encode()).hex()}}
    # signatures and keys make the file heavy: it is written compressed
    with (gzip.open if args.sortie.endswith(".gz") else open)(args.sortie, "wt") as f:
        json.dump(data, f, separators=(",", ":"))
    n = sum(len(x["probes"]) for x in data["probes"])
    print(f"{args.sortie} : {os.path.getsize(args.sortie) // 1024} Ko, "
          f"{sum(len(c['blocks']) for c in data['chains'])} blocs sur {len(sims)} chaînes, "
          f"{n} transactions d'essai à {len(data['probes'])} hauteurs, "
          f"{len(data['certificates']['cases'])} blocs et certificats abîmés")
