"""Vecteurs de test pour le code Rust (rust/regam-core), écrits par le code Python.

Auteur : Aziz Mernissi

Le code Python est la référence : ce script lui fait produire des empreintes, des
adresses, des signatures, des transactions et des blocs, avec leurs octets exacts.
Le test `rust/regam-core/tests/vectors.rs` vérifie que Rust donne les mêmes.

    python3 rust/vecteurs.py                      -> rust/regam-core/tests/vecteurs.json
    python3 rust/vecteurs.py --sortie f.json --taille 20   (plus d'exemples, pour un essai)
"""
import argparse
import dataclasses
import json
import os
import random
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from regam import UNIT, KeyPair, LocalNetwork, Params, beacon, polw, stake, ticket, transfer  # noqa: E402
from regam.block import PRECOMMIT, PREVOTE, Block, Commit, Evidence, Header  # noqa: E402
from regam.consensus import make_vote  # noqa: E402
from regam.crypto import (ZERO_ADDR, address_from_pub, format_address, h, merkle_proof,  # noqa: E402
                          merkle_root, verify)
from regam.transaction import (CONTRACT_CALL, CONTRACT_DEPLOY, HIDDEN, NFT_MINT, PUBLIC,  # noqa: E402
                               TOKEN_BURN, Transaction, collection_create, token_create,
                               token_transfer, unstake)

P = Params(epoch_blocks=5, committee_min=4, max_block_txs=100, puzzle_log_n=4, puzzle_r=1,
           puzzle_bits=2)
CID = P.chain_id
FEE = P.base_fee * P.max_fee_multiplier


def hx(b: bytes) -> str:
    return b.hex()


def tx_vector(tx: Transaction) -> dict:
    return {"hex": hx(tx.encode()), "hash": hx(tx.hash), "sender": hx(tx.sender),
            "signing": hx(tx.signing_bytes()), "kind": tx.kind, "nonce": tx.nonce,
            "amount": tx.amount, "fee": tx.fee, "payload": hx(tx.payload),
            "sig_ok": tx.verify_signature()}


def block_vector(block: Block) -> dict:
    return {"hex": hx(block.encode()), "hash": hx(block.hash), "height": block.header.height,
            "tx_root": hx(Block.tx_root(block.txs)), "ticket_root": hx(Block.ticket_root(block.txs)),
            "evidence_root": hx(Block.evidence_root(block.evidence)),
            "inbound_root": hx(Block.inbound_root(block.inbound)),
            "votes_root": hx(Block.votes_root(block.votes)), "txs": len(block.txs),
            "header": hx(block.header.encode()), "rsvm_root": block.header.rsvm_root is not None}


def make(size: int, rng: random.Random) -> dict:
    rb = lambda n: bytes(rng.getrandbits(8) for _ in range(n))
    out: dict = {}

    # --- hashes: every tag length, several parts, empty parts
    tags = [b"regam/tx", b"regam/addr", b"regam/header", b"regam/equihash", b"x", b"regam/beacon-key",
            b"regam/leaf", b"regam/node"]
    out["hashes"] = []
    for i in range(200 * size):
        tag = tags[i % len(tags)]
        parts = [rb(rng.choice((0, 1, 31, 32, 33, 64, 127, 128, 129, 300))) for _ in range(rng.randint(0, 4))]
        out["hashes"].append({"tag": hx(tag), "parts": [hx(p) for p in parts], "out": hx(h(tag, *parts))})

    # --- keys and addresses
    keys = [KeyPair(rb(32)) for _ in range(3 + size)]
    out["keys"] = [{"seed": hx(k.seed()), "pub": hx(k.public), "addr": hx(k.address),
                    "text": format_address(k.address)} for k in keys]
    out["addresses"] = []
    for _ in range(100 * size):
        a = rb(32)
        out["addresses"].append({"addr": hx(a), "text": format_address(a)})
    good = format_address(keys[0].address)
    out["bad_addresses"] = [good[:-1], good + "0", "rg" + good[2:], "RG" + "zz" + good[4:],
                            good[:-1] + ("0" if good[-1] != "0" else "1"), "", "RG",
                            good[:10] + ("1" if good[10] != "1" else "2") + good[11:]]

    # --- Merkle trees: every size around the powers of two, and one proof each
    out["merkle"] = []
    for n in list(range(0, 18)) + [31, 32, 33, 100]:
        leaves = [rb(rng.choice((1, 32, 70))) for _ in range(n)]
        v = {"leaves": [hx(x) for x in leaves], "root": hx(merkle_root(leaves))}
        if n:
            i = rng.randrange(n)
            v["index"] = i
            v["proof"] = [[hx(s), left] for s, left in merkle_proof(leaves, i)]
        out["merkle"].append(v)

    # --- signatures: valid ones, and every way to be wrong
    out["sigs"] = []
    for k in keys[:3]:
        msg = rb(rng.choice((0, 32, 200)))
        sig = k.sign(msg)
        flipped = bytearray(sig)
        flipped[rng.randrange(len(sig))] ^= 1
        for pub, m, s in ((k.public, msg, sig), (k.public, msg + b"x", sig), (k.public, msg, bytes(flipped)),
                          (keys[-1].public, msg, sig), (b"\x02" + k.public[1:], msg, sig),
                          (k.public, msg, sig[:-1]), (k.public[:-1], msg, sig)):
            out["sigs"].append({"pub": hx(pub), "msg": hx(m), "sig": hx(s), "ok": verify(pub, m, s)})

    # --- transactions of every kind
    a, b = keys[0], keys[1]
    txs = [transfer(a, b.address, 5 * UNIT, 0, FEE, CID),
           transfer(a, b.address, 1, 2**40, FEE, CID, payload=rb(40), payload_type=HIDDEN),
           stake(a, 1000 * UNIT, 1, FEE, CID), unstake(a, UNIT, 2, FEE, CID),
           ticket(a, 3, rb(8), 3, FEE, CID, candidate=True),
           ticket(a, 9, rb(polw.proof_len(Params())) + bytes([beacon.ANCHOR]) + rb(32), 4, FEE, CID),
           token_create(a, 10**6, 2, "ESSAI", "Jeton d'essai", 5, FEE, CID, is_open=True),
           token_transfer(a, rb(32), b.address, 77, 6, FEE, CID),
           collection_create(a, "ART", "Collection", 7, FEE, CID),
           Transaction(CID, TOKEN_BURN, a.public, 8, ZERO_ADDR, 5, FEE, PUBLIC, rb(32)).sign(a),
           Transaction(CID, NFT_MINT, a.public, 9, b.address, 0, FEE, PUBLIC, rb(32) + rb(32) + b"\x03abc").sign(a),
           Transaction(CID, CONTRACT_DEPLOY, a.public, 10, ZERO_ADDR, 10 * UNIT, FEE + 300_000, PUBLIC, rb(900)).sign(a),
           Transaction(CID, CONTRACT_CALL, a.public, 11, rb(32), 0, FEE + 100_000, PUBLIC, rb(68)).sign(a),
           Transaction(1, 1, a.public, 2**64 - 1, rb(32), 2**64 - 1, 2**64 - 1, PUBLIC, b"").sign(a)]
    for _ in range(10 * (size - 1)):
        k = rng.choice(keys)
        txs.append(Transaction(rng.getrandbits(32), rng.randint(1, 16), k.public, rng.getrandbits(64), rb(32),
                               rng.getrandbits(64), rng.getrandbits(64), rng.randint(0, 1),
                               rb(rng.choice((0, 1, 32, 500)))).sign(k))
    forged = Transaction.decode(txs[0].encode())
    forged.amount += 1                                   # the signature no longer covers it
    txs.append(forged)
    out["txs"] = [tx_vector(t) for t in txs]
    whole = txs[0].encode()
    out["bad_txs"] = [hx(whole[:-1]), hx(whole + b"\x00"), hx(whole[:100]), ""]

    # --- a small network: real blocks, with deposits, transfers, tokens and tickets
    users = [KeyPair(rb(32)) for _ in range(3)]
    net, vkeys, genesis = LocalNetwork.create([10 * P.min_deposit] * 4, {k.address: 5_000 * UNIT for k in users},
                                              P, liquid=10 * UNIT)
    blocks, commits = [], []
    for i, k in enumerate(users):
        net.submit(stake(k, P.min_deposit, 0, FEE, CID))
        net.submit(transfer(k, users[(i + 1) % 3].address, (i + 1) * UNIT, 1, FEE, CID))
    net.submit(token_create(users[0], 1000, 0, "VEC", "Vecteur", 2, FEE, CID))
    for _ in range(3 * size):
        net.mine(extra_keys=users)
        block, commit = net.step()
        blocks.append(block)
        commits.append(commit)
    out["blocks"] = [block_vector(x) for x in blocks]
    out["commits"] = [{"hex": hx(c.encode()), "height": c.height, "votes": len(c.votes)} for c in commits]

    # --- what the network above does not produce: evidence, an old header, a nil vote
    v1 = make_vote(vkeys[0], CID, 0, 7, 1, PRECOMMIT, rb(32))
    v2 = make_vote(vkeys[0], CID, 0, 7, 1, PRECOMMIT, rb(32))
    nil = make_vote(vkeys[1], CID, 3, 2**40, 2**31, PREVOTE, bytes(32))
    out["votes"] = [{"hex": hx(v.encode()), "sign_hash": hx(v.sign_hash),
                     "pub": hx(k.public), "ok": verify(k.public, v.sign_hash, v.signature)}
                    for v, k in ((v1, vkeys[0]), (v2, vkeys[0]), (nil, vkeys[1]), (nil, vkeys[2]))]
    ev = Evidence(v1, v2)
    out["evidence"] = [{"hex": hx(ev.encode())}]
    last = blocks[-1]
    old_header = dataclasses.replace(last.header, rsvm_root=None)         # before CONTRACT_RECEIPTS
    crafted = Block(dataclasses.replace(old_header, evidence_root=Block.evidence_root((ev,))), last.txs, (ev,),
                    (), last.votes)
    out["blocks"].append(block_vector(crafted))
    out["headers"] = [{"hex": hx(x.encode()), "hash": hx(x.hash), "rsvm_root": x.rsvm_root is not None}
                      for x in (last.header, old_header, blocks[0].header)]
    assert Header.decode(old_header.encode()) == old_header and Commit.decode(commits[0].encode()) == commits[0]
    whole = blocks[0].encode()
    out["bad_blocks"] = [hx(whole[:-1]), hx(whole + b"\x00"), hx(whole[:50]), ""]

    # --- light mining, version 2: Equihash proofs and what must be refused
    out["equihash"] = []
    for log_n, count in ((4, 20 * size), (14, 2)):
        params = Params(puzzle_log_n=log_n)
        for _ in range(count):
            seed, addr = rb(32), rb(32)
            proof = polw.solve2(params, seed, addr)
            cases = [(seed, addr, proof)]
            flipped = bytearray(proof)
            flipped[rng.randrange(len(proof))] ^= 1 << rng.randrange(8)
            c = polw.eq_c(params)
            idx = polw.unpack(c, proof[8:])
            cases += [(seed, addr, bytes(flipped)), (rb(32), addr, proof), (seed, rb(32), proof),
                      (seed, addr, proof[:-1]), (seed, addr, proof[:8] + polw.pack(c, idx[16:] + idx[:16])),
                      (seed, addr, proof[:8] + polw.pack(c, idx[:2] * 16))]
            for s_, a_, p_ in cases:
                out["equihash"].append({"log_n": log_n, "seed": hx(s_), "addr": hx(a_), "proof": hx(p_),
                                        "ok": polw.verify2(params, s_, a_, p_)})

    # --- the seed of the draw: hash onions
    out["onions"] = []
    for _ in range(2 + size):
        seed, anchor = rb(32), rng.randrange(1000)
        epochs = [anchor + 1, anchor + rng.randint(2, 150), anchor + beacon.ONION_LENGTH - 1]
        out["onions"].append({"seed": hx(seed), "anchor_epoch": anchor,
                              "anchor": hx(beacon.anchor_value(seed, anchor)),
                              "reveals": [[e, hx(beacon.reveal_value(seed, anchor, e))] for e in epochs]})
    out["beacon_parts"] = []
    seed = rb(32)
    chain = (40, 42, beacon.reveal_value(seed, 40, 42))
    for onion, epoch in ((None, 5), (chain, 43), (chain, 42 + beacon.MAX_GAP), (chain, 43 + beacon.MAX_GAP),
                         (chain, 42), ((0, beacon.ONION_LENGTH - 1, rb(32)), beacon.ONION_LENGTH)):
        part = beacon.part(seed, onion, epoch)
        checks = []
        for mode, value in ((part[0], part[1:]), (beacon.REVEAL, rb(32)), (2, part[1:]), (beacon.ANCHOR, rb(32))):
            try:
                beacon.check(onion, epoch, mode, value)
                ok = True
            except beacon.BeaconError:
                ok = False
            checks.append([mode, hx(value), ok])
        out["beacon_parts"].append({"seed": hx(seed), "epoch": epoch, "part": hx(part), "checks": checks,
                                    "onion": None if onion is None else [onion[0], onion[1], hx(onion[2])]})
    out["beacon_mix"] = []
    for _ in range(20 * size):
        addr, epoch, value, prev, mix = rb(32), rng.getrandbits(40), rb(32), rb(32), rb(32)
        out["beacon_mix"].append({"addr": hx(addr), "epoch": epoch, "value": hx(value), "beacon": hx(prev),
                                  "mix": hx(mix), "contribution": hx(beacon.contribution(addr, epoch, value)),
                                  "xor": hx(beacon.xor(prev, mix)), "roll": hx(beacon.roll(prev, epoch, mix)),
                                  "onion_key": hx(beacon.onion_key(addr))})
    out["beacon_key"] = hx(beacon.BEACON_KEY)
    return out


if __name__ == "__main__":
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--sortie", default=os.path.join(here, "regam-core", "tests", "vecteurs.json"))
    ap.add_argument("--taille", type=int, default=1, help="1 : le jeu du dépôt ; plus : davantage d'exemples")
    ap.add_argument("--graine", type=int, default=7342)
    args = ap.parse_args()
    data = make(max(1, args.taille), random.Random(args.graine))
    with open(args.sortie, "w") as f:
        json.dump(data, f, separators=(",", ":"))
    print(f"{args.sortie} : {os.path.getsize(args.sortie) // 1024} Ko, "
          + ", ".join(f"{len(v)} {k}" for k, v in data.items() if isinstance(v, list)))
