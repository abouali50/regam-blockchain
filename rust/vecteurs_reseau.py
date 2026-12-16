#!/usr/bin/env python3
"""Vecteurs du transport chiffré et des trames pair à pair, écrits par le code Python de
référence (regam/noise.py, regam/p2p.py) pour le nœud Rust (rust/regam-noeud).

    python3 rust/vecteurs_reseau.py [--sortie fichier.json] [--graine N]

Ce qui est comparé octet pour octet : la dérivation de clés, le chiffrement d'un sens de
trafic, la poignée de main classique (rien d'aléatoire : les quatre clés sont données), le
découpage d'un message en enregistrements chiffrés, et l'encodage des messages qu'un
observateur envoie. La poignée de main hybride (ML-KEM-768) tire de l'aléa des deux
côtés : elle est vérifiée en direct, Rust contre Python, par tests/test_rust_reseau.py.

La poignée de main hybride COMPLÈTE, preuve comprise, a ses propres vecteurs, rejoués
dans les deux rôles par les deux langages : rust/poignee_hybride.py.

La preuve post-quantique de l'identité d'un nœud (regam/pqauth.py) : l'empreinte d'une
clé, ce qu'une preuve signe, des preuves faites par Python que Rust doit accepter, et les
mêmes abîmées qu'il doit refuser. Dans la poignée de main classique, l'empreinte à
laquelle la charge de chaque message est liée (ce qu'une preuve signe). Ce qu'un nœud
décide d'un pair, cas par cas (`admissions`), et le fichier pq_pins.json : ce que les deux
nœuds doivent lire pareil, refuser pareil, écrire pareil (`empreintes`).

Auteur : Aziz Mernissi
"""
import argparse
import hashlib
import json
import os
import random
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from regam import noise, pqauth                                       # noqa: E402
from regam.crypto import KeyPair                                      # noqa: E402
from regam.codec import Writer                                        # noqa: E402
from regam.noise import CipherState, NoiseXX                          # noqa: E402
from regam.p2p import RECORD, encode_peers                            # noqa: E402

ICI = os.path.dirname(os.path.abspath(__file__))
SORTIE = os.path.join(ICI, "regam-noeud", "tests", "vecteurs-reseau.json")


def seal(cipher, mtype, payload):
    """Exactly what Peer.send writes on the connection."""
    frame = (len(payload) + 1).to_bytes(4, "big") + bytes([mtype]) + payload
    out = b""
    for i in range(0, len(frame), RECORD):
        record = cipher.encrypt(b"", frame[i:i + RECORD])
        out += len(record).to_bytes(2, "big") + record
    return out


def pattern(seed, size):
    """A payload both sides can rebuild: BLAKE2b in counter mode."""
    out, counter = b"", 0
    while len(out) < size:
        out += hashlib.blake2b(seed + counter.to_bytes(8, "big")).digest()
        counter += 1
    return out[:size]


def build(seed, kept=()):
    rng = random.Random(seed)

    def rb(n):
        return bytes(rng.randrange(256) for _ in range(n))

    # key derivation: keys shorter, equal to and longer than a BLAKE2b block
    kdf = []
    for ck_len, mat_len in ((64, 0), (64, 32), (64, 1088), (32, 5), (128, 64), (200, 300), (0, 0)):
        ck, material = rb(ck_len), rb(mat_len)
        out1, out2 = noise._hkdf(ck, material)
        kdf.append({"ck": ck.hex(), "material": material.hex(), "out1": out1.hex(), "out2": out2.hex()})

    # one direction of traffic: the counter moves at every record
    sens_key = rb(32)
    cipher, sens = CipherState(sens_key), []
    for ad_len, size in ((0, 0), (0, 1), (64, 32), (0, 1184), (7, 300), (0, 17)):
        ad, plain = rb(ad_len), rb(size)
        sens.append({"ad": ad.hex(), "clair": plain.hex(), "chiffre": cipher.encrypt(ad, plain).hex()})

    # the classic handshake: nothing random once the four keys are given
    mains = []
    for _ in range(3):
        raw = {name: rb(32) for name in ("s_i", "e_i", "s_r", "e_r")}
        prologue = b"regam/p2p/1" + rb(32)
        payloads = [rb(rng.randrange(0, 40)) for _ in range(3)]
        a = NoiseXX(True, noise.key_from_bytes(raw["s_i"]), prologue,
                    noise.key_from_bytes(raw["e_i"]), hybrid=False)
        b = NoiseXX(False, noise.key_from_bytes(raw["s_r"]), prologue,
                    noise.key_from_bytes(raw["e_r"]), hybrid=False)
        # what the payload of each message is bound to: the writer is handed it, the
        # reader keeps it, and they are the same
        liees = []
        m1 = a.write(lambda t: liees.append(t) or payloads[0])
        assert b.read(m1) == payloads[0] and b.payload_hash == liees[0]
        m2 = b.write(lambda t: liees.append(t) or payloads[1])
        assert a.read(m2) == payloads[1] and a.payload_hash == liees[1]
        m3 = a.write(lambda t: liees.append(t) or payloads[2])
        assert b.read(m3) == payloads[2] and b.payload_hash == liees[2]
        assert a.complete and b.complete and a.handshake_hash == b.handshake_hash
        assert len(set(liees)) == 3
        aller = [rb(rng.randrange(1, 50)) for _ in range(3)]
        retour = [rb(rng.randrange(1, 50)) for _ in range(3)]
        mains.append({
            **{k: v.hex() for k, v in raw.items()},
            "public_i": noise.public_bytes(noise.key_from_bytes(raw["s_i"])).hex(),
            "public_r": noise.public_bytes(noise.key_from_bytes(raw["s_r"])).hex(),
            "prologue": prologue.hex(),
            "charges": [p.hex() for p in payloads],
            "messages": [m1.hex(), m2.hex(), m3.hex()],
            "liees": [t.hex() for t in liees],
            "empreinte": a.handshake_hash.hex(),
            "aller": [[p.hex(), a.send_cipher.encrypt(b"", p).hex()] for p in aller],
            "retour": [[p.hex(), b.send_cipher.encrypt(b"", p).hex()] for p in retour],
        })

    # frames: a message cut into encrypted records, as Peer.send does (sizes around the
    # edge of one record, and a message of several records)
    trame_key = rb(32)
    cipher, trames = CipherState(trame_key), []
    for mtype, size in ((1, 44), (2, 8), (8, 0), (7, RECORD - 5), (7, RECORD - 4), (7, 3 * RECORD + 11),
                        (3, 1000), (9, 4)):
        graine = rb(8)
        sealed = seal(cipher, mtype, pattern(graine, size))
        trames.append({"type": mtype, "graine": graine.hex(), "taille": size, "octets": len(sealed),
                       "empreinte": hashlib.blake2b(sealed, digest_size=32).hexdigest(),
                       "debut": sealed[:48].hex()})

    # what an observer sends
    genesis_hash, chain_id, height = rb(32), rng.randrange(1 << 32), rng.randrange(1 << 40)
    start, count = rng.randrange(1 << 40), rng.randrange(1, 51)
    messages = {
        "hello": {"chain_id": chain_id, "genese": genesis_hash.hex(), "hauteur": height,
                  "octets": Writer().u32(chain_id).raw(genesis_hash).u64(height).done().hex()},
        "get_blocks": {"depart": start, "nombre": count,
                       "octets": Writer().u64(start).u32(count).done().hex()},
        "pairs_vide": encode_peers([]).hex(),
        "blocs_vide": Writer().u32(0).done().hex(),
    }
    # the post-quantum proof of a node's identity (regam/pqauth.py)
    preuves = []
    for initiator in (True, False, True):
        graine_cle, transcript, node_key = rb(32), rb(64), rb(32)
        cle = KeyPair.from_seed(graine_cle)
        # An ML-DSA signature is not the same twice. The proofs already in the file are
        # kept, byte for byte, as long as they are proofs of the same thing: the reference
        # signatures that were verified outside this repository stay the reference.
        same = [e for e in kept if (e["graine"], e["initiateur"], e["liee"], e["cle_noeud"])
                == (graine_cle.hex(), initiator, transcript.hex(), node_key.hex())]
        proof = bytes.fromhex(same[0]["preuve"]) if same else pqauth.make_proof(cle, initiator, transcript, node_key)
        assert pqauth.check_proof(proof, initiator, transcript, node_key) == cle.public
        at = rng.randrange(1, len(proof))
        refusees = {
            "un octet changé": proof[:at] + bytes([proof[at] ^ 1]) + proof[at + 1:],
            "tronquée": proof[:-1],
            "trop longue": proof + b"\x00",
            "autre version": b"\x02" + proof[1:],
            "autre algorithme": proof[:1] + b"\x02" + proof[2:],
        }
        for refusee in refusees.values():
            try:
                pqauth.check_proof(refusee, initiator, transcript, node_key)
            except pqauth.ProofError:
                continue
            raise AssertionError("une preuve abîmée a été acceptée")
        preuves.append({
            "graine": graine_cle.hex(), "publique": cle.public.hex(),
            "empreinte": pqauth.fingerprint(cle.public).hex(),
            "initiateur": initiator, "liee": transcript.hex(), "cle_noeud": node_key.hex(),
            "signe": pqauth._signed(initiator, transcript, node_key).hex(),
            "preuve": proof.hex(),
            "refusees": {name: refusee.hex() for name, refusee in refusees.items()},
        })
    # what a node decides of a peer once its proof is verified (pqauth.decide): every case
    retenue, autre = rb(32), rb(32)
    admissions = [{"mode": mode, "retenue": pinned and pinned.hex(), "prouvee": proved and proved.hex(),
                   "verdict": pqauth.decide(mode, pinned, proved)}
                  for mode in pqauth.MODES for pinned in (None, retenue) for proved in (None, retenue, autre)]
    assert len(admissions) == 18 and {a["verdict"] for a in admissions} == {
        "accept", "accept-warn", "accept-other-key", "refuse-no-proof", "refuse-withdrawn", "refuse-other-key"}

    # pq_pins.json: what both nodes must read the same way, what both must refuse, and
    # the bytes both must write for the same pins
    table = lambda n: {rb(32): rb(32) for _ in range(n)}
    hexa = lambda pins: {k.hex(): v.hex() for k, v in pins.items()}
    fixed, learned, old = table(2), table(3), table(2)
    one = hexa(table(1))
    lus = [
        {"nom": "version 2", "octets": pqauth.encode_pins(fixed, learned).decode(),
         "fixed": hexa(fixed), "learned": hexa(learned)},
        {"nom": "version 2, vide", "octets": pqauth.encode_pins({}, {}).decode(), "fixed": {}, "learned": {}},
        {"nom": "version 2, sans les deux tables", "octets": '{"version": 2}', "fixed": {}, "learned": {}},
        {"nom": "version 0.9.4 : une table nue d'empreintes apprises", "octets": json.dumps(hexa(old)),
         "fixed": {}, "learned": hexa(old)},
    ]
    refuses = {
        "pas du JSON": "{not json",
        "une liste": "[]",
        "une version inconnue": json.dumps({"version": 3, "learned": one}),
        "un champ inconnu": json.dumps({"version": 2, "apprises": one}),
        "une table qui n'en est pas une": json.dumps({"version": 2, "fixed": [], "learned": one}),
        "une empreinte trop courte": json.dumps({"version": 2, "learned": {next(iter(one)): "00"}}),
        "une clé de nœud qui n'est pas de l'hexadécimal": json.dumps({"version": 2, "learned": {"zz": "00" * 32}}),
        "une empreinte qui n'est pas une chaîne": json.dumps({"version": 2, "learned": {next(iter(one)): 7}}),
        "la même clé de nœud fixée et apprise": json.dumps({"version": 2, "fixed": one, "learned": one}),
        "table nue, entrée fausse": json.dumps({next(iter(one)): "00"}),
    }
    for entry in lus:
        assert tuple(map(hexa, pqauth.decode_pins(entry["octets"].encode()))) == (entry["fixed"], entry["learned"])
    for text in refuses.values():
        try:
            pqauth.decode_pins(text.encode())
        except ValueError:
            continue
        raise AssertionError("un fichier d'empreintes faux a été accepté")
    empreintes = {"version": pqauth.PINS_VERSION, "maximum": pqauth.MAX_LEARNED, "lus": lus, "refuses": refuses}

    return {"graine": seed, "enregistrement": RECORD, "kdf": kdf,
            "sens": {"cle": sens_key.hex(), "liste": sens}, "mains": mains,
            "trames": {"cle": trame_key.hex(), "liste": trames}, "messages": messages,
            "preuves": {"taille": pqauth.PROOF_LEN, "liste": preuves},
            "admissions": admissions, "empreintes": empreintes}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sortie", default=SORTIE)
    ap.add_argument("--graine", type=int, default=5)
    args = ap.parse_args()
    try:
        with open(args.sortie) as f:
            kept = json.load(f)["preuves"]["liste"]
    except (OSError, ValueError, KeyError):
        kept = []
    data = build(args.graine, kept)
    os.makedirs(os.path.dirname(args.sortie), exist_ok=True)
    with open(args.sortie, "w") as f:
        json.dump(data, f, indent=1)
        f.write("\n")
    print(f"{args.sortie} : {len(data['kdf'])} dérivations, {len(data['mains'])} poignées de main, "
          f"{len(data['trames']['liste'])} trames")


if __name__ == "__main__":
    main()
