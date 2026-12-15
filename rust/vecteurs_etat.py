"""Vecteurs de l'état pour le code Rust : des points de reprise écrits par un nœud Python.

Auteur : Aziz Mernissi

Un petit réseau vit quelques époques (dépôts, retraits, transferts, jetons, pièces
uniques, contrats, tickets de minage). À plusieurs hauteurs, on note le point de
reprise du nœud (regam/checkpoint.py) et la racine d'état écrite dans l'en-tête du
bloc. Rust doit lire le point de reprise, reconstruire l'état et retrouver la racine.
S'y ajoutent une suite de modifications tirées au hasard, avec la racine après chaque
série, et des points de reprise abîmés qui doivent être refusés.

    python3 rust/vecteurs_etat.py                 -> rust/regam-core/tests/vecteurs-etat.json
"""
import argparse
import json
import os
import random
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from regam import UNIT, KeyPair, LocalNetwork, Params, checkpoint, nfts, stake, tokens, transfer  # noqa: E402
from regam.crypto import h  # noqa: E402
from regam.rsvm.contracts import deploy_payload  # noqa: E402
from regam.rsvm.host import contract_address  # noqa: E402
from regam.rsvm.script import compile_script  # noqa: E402
from regam.state import Account, State  # noqa: E402
from regam.transaction import (collection_create, contract_call, contract_deploy, nft_mint,  # noqa: E402
                               token_create, token_transfer, unstake)

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
P = Params(epoch_blocks=5, committee_min=4, max_block_txs=100, puzzle_log_n=4, puzzle_r=1,
           puzzle_bits=2, unbonding_blocks=7)
CID = P.chain_id
FEE = P.base_fee * P.max_fee_multiplier


def pictures(rng, blocks):
    users = [KeyPair(bytes(rng.getrandbits(8) for _ in range(32))) for _ in range(4)]
    net, vkeys, genesis = LocalNetwork.create([10 * P.min_deposit] * 4, {k.address: 6_000 * UNIT for k in users},
                                              P, liquid=10 * UNIT)
    chain = net.nodes[0].chain
    compteur = compile_script(open(os.path.join(ROOT, "docs", "exemples-rsvm", "compteur.rsc")).read())

    def nonce(k):
        # The next free one, asked from the node: the ticket a user mines at every epoch takes
        # one too. Counted here by hand, the count fell behind at the first ticket, and most of
        # what followed was refused ("nonce already used").
        return net.nodes[0].mempool.pending_nonce(k.address)

    def send(make, k, *args, **kw):
        net.submit(make(k, *args, nonce(k), FEE, CID, **kw))

    out, contract, tid, cid = [], None, None, None
    for height in range(1, blocks + 1):
        a, b = rng.sample(users, 2)
        if height == 1:
            for k in users:
                send(stake, k, 2 * P.min_deposit)
            tid = tokens.token_id(users[0].address, nonce(users[0]))
            send(lambda k, *x: token_create(k, 1000, 0, "VEC", "Vecteur", *x), users[0])
            cid = nfts.collection_id(users[1].address, nonce(users[1]))
            send(lambda k, *x: collection_create(k, "ART", "Collection", *x), users[1])
            contract = contract_address(users[2].address, nonce(users[2]))
            net.submit(contract_deploy(users[2], compteur.runtime, nonce(users[2]), P.base_fee, CID,
                                       400_000, init=compteur.init))
        else:
            if height == 2:                   # in every set, whatever the draws: a deposit on its way out
                send(unstake, users[3], UNIT)
            send(transfer, a, b.address, rng.randrange(1, 50) * UNIT)
            roll = rng.random()
            if roll < 0.25:
                send(unstake, b, rng.choice((1, UNIT, 100 * UNIT)))
            elif roll < 0.45:
                send(lambda k, *x: token_transfer(k, tid, a.address, 3, *x), users[0])
            elif roll < 0.6:
                send(lambda k, *x: nft_mint(k, cid, a.address, *x, label="p"), users[1])
            elif roll < 0.85:
                k = rng.choice(users)
                net.submit(contract_call(k, contract, compteur.call_data("increment"), nonce(k),
                                         P.base_fee, CID, 100_000))
        net.mine(extra_keys=users)
        block, _ = net.step()
        assert block.header.height == height
        out.append({"height": height, "tip_hash": block.hash.hex(), "state_root": block.header.state_root.hex(),
                    "genesis_hash": chain.genesis_hash.hex(), "accounts": len(chain.state.accounts),
                    "records": len(chain.state.records), "queue": len(chain.state.queue),
                    "total_supply": str(chain.state.total_supply),
                    "picture": checkpoint.encode(chain).hex()})
    assert any(x["queue"] for x in out) and out[-1]["records"] > 5
    return out


def random_account(rng):
    big = lambda: rng.choice((0, 0, 1, rng.getrandbits(40), rng.getrandbits(100)))
    unbonding = tuple((rng.getrandbits(60) + 1, rng.getrandbits(40)) for _ in range(rng.choice((0, 0, 1, 3))))
    vesting = (rng.getrandbits(80), 100, 100 + rng.randrange(1, 10**6)) if rng.random() < 0.2 else ()
    return Account(big(), rng.choice((0, 0, 1, rng.getrandbits(50))), big(), rng.random() < 0.1,
                   bytes(rng.getrandbits(8) for _ in range(rng.choice((0, 0, 1953)))), unbonding, vesting,
                   rng.choice((-1, 0, rng.getrandbits(30))), rng.choice((0, rng.getrandbits(20))),
                   rng.choice((0, 0, rng.randrange(5))))


def mutations(rng, rounds):
    """Random writes to a state, with the root after each round. Keys share few
    buckets on purpose: several accounts and records land in the same one."""
    st = State(Params())
    keys = [bytes([rng.randrange(3), rng.randrange(3)]) + bytes(rng.getrandbits(8) for _ in range(30))
            for _ in range(60)]
    ops = [{"op": "root", "root": st.root().hex()}]
    for _ in range(rounds):
        for _ in range(rng.randrange(1, 12)):
            key = rng.choice(keys)
            if rng.random() < 0.5:
                acc = random_account(rng) if rng.random() < 0.8 else Account()
                st.accounts[key] = acc
                st._dirty.add(key)
                ops.append({"op": "account", "key": key.hex(), "data": acc.encode().hex(),
                            "empty": acc.is_empty(), "locked": str(acc.locked(5000)), "total": str(acc.total())})
            else:
                value = bytes(rng.getrandbits(8) for _ in range(rng.choice((1, 16, 32, 400)))) \
                    if rng.random() < 0.75 else None
                st.set_record(key, value)
                ops.append({"op": "record", "key": key.hex(), "data": None if value is None else value.hex()})
        if rng.random() < 0.5:
            st.total_supply, st.burned = rng.getrandbits(90), rng.getrandbits(60)
            st.minted, st.ticket_pool = rng.getrandbits(80), rng.getrandbits(50)
            st.epoch_seed = h(b"regam/test", bytes([rng.randrange(256)]))
            n = rng.randrange(0, 6)
            st.committee = tuple(rng.sample(keys, n))
            st.committee_votes = tuple(rng.randrange(1, 100) for _ in range(n))
            st.committee_missed = tuple(rng.randrange(0, 300) for _ in range(n))
            st.excluded_votes = rng.randrange(50)
            st.tickets = tuple(rng.sample(keys, rng.randrange(0, 8)))
            st.candidates = st.tickets[:rng.randrange(0, len(st.tickets) + 1)]
            ops.append({"op": "scalars", "total_supply": str(st.total_supply), "burned": str(st.burned),
                        "minted": str(st.minted), "ticket_pool": str(st.ticket_pool),
                        "epoch_seed": st.epoch_seed.hex(), "committee": [k.hex() for k in st.committee],
                        "committee_votes": list(st.committee_votes), "committee_missed": list(st.committee_missed),
                        "excluded_votes": st.excluded_votes, "tickets": [k.hex() for k in st.tickets],
                        "candidates": [k.hex() for k in st.candidates]})
        ops.append({"op": "root", "root": st.root().hex(), "accounts": len(st.accounts)})
    return ops


if __name__ == "__main__":
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--sortie", default=os.path.join(here, "regam-core", "tests", "vecteurs-etat.json"))
    ap.add_argument("--blocs", type=int, default=10)
    ap.add_argument("--series", type=int, default=120)
    ap.add_argument("--graine", type=int, default=7342)
    args = ap.parse_args()
    rng = random.Random(args.graine)
    pics = pictures(rng, args.blocs)
    whole = bytes.fromhex(pics[-1]["picture"])
    flipped = bytearray(whole)
    flipped[len(whole) // 2] ^= 1
    data = {"pictures": pics, "mutations": mutations(rng, args.series),
            "bad_pictures": [flipped.hex(), whole[:-1].hex(), (b"X" + whole[1:]).hex(), ""]}
    with open(args.sortie, "w") as f:
        json.dump(data, f, separators=(",", ":"))
    print(f"{args.sortie} : {os.path.getsize(args.sortie) // 1024} Ko, {len(pics)} points de reprise, "
          f"{sum(1 for o in data['mutations'] if o['op'] == 'root')} racines après modifications")
