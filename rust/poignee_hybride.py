#!/usr/bin/env python3
"""Vecteurs de la poignée de main hybride COMPLÈTE, preuve post-quantique comprise :
Noise_XXhfs_25519+MLKEM768_ChaChaPoly_BLAKE2b, avec la preuve ML-DSA-65 de chaque côté.

    python3 rust/poignee_hybride.py --ecrire      enregistre trois poignées de main faites
                                                  par le code Python (regam/noise.py)
    python3 rust/poignee_hybride.py               rejoue les deux fichiers de vecteurs
                                                  (Python et Rust) avec le code Python

Un vecteur contient TOUT ce qu'il faut pour refaire la poignée de main sans ce dépôt :
les clés privées des deux côtés (statiques, jetables, graine ML-KEM, graines ML-DSA), ce
que l'encapsulation ML-KEM a donné, les trois messages, et après chaque opération de
hachage ou de dérivation l'état (h, ck) des deux côtés. Aucune de ces clés ne sert
ailleurs.

Deux fichiers, lus par les deux langages (tests/test_poignee_hybride.py,
rust/regam-noeud/tests/hybride.rs) :

    rust/regam-noeud/tests/vecteurs-hybrides-python.json   écrit par ce script
    rust/regam-noeud/tests/vecteurs-hybrides-rust.json     écrit par
                                   cargo run --release -p regam-noeud --example vecteurs_hybrides

Rejouer un vecteur, c'est refaire la poignée de main dans les DEUX rôles à partir des
clés données, et retrouver octet pour octet les trois messages, les empreintes auxquelles
les preuves sont liées, l'empreinte finale et les deux clés de trafic ; puis vérifier les
deux preuves. Un troisième programme, rust/verifier_poignee_hybride.py, fait la même
vérification sans une ligne de regam/ : il suit la spécification
(docs/AUTHENTIFICATION-PQ.md) avec les primitives seules.

Ce qui n'est PAS reproductible d'une exécution à l'autre : l'encapsulation ML-KEM de
Python (la bibliothèque `cryptography` ne permet pas d'en fixer l'aléa) et la signature
ML-DSA de Python (elle tire de l'aléa, FIPS 204 « hedged »). Le vecteur donne donc le
chiffré, le secret et les preuves tels qu'ils sont sortis. Les vecteurs écrits par Rust,
eux, sont entièrement déterministes : ils donnent aussi l'aléa `m` de l'encapsulation.

Auteur : Aziz Mernissi
"""
import argparse
import json
import os
import random
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from cryptography.hazmat.primitives.asymmetric.mlkem import MLKEM768PrivateKey   # noqa: E402

from regam import noise, pqauth                                                 # noqa: E402
from regam.crypto import KeyPair                                                # noqa: E402
from regam.noise import NoiseXX                                                 # noqa: E402

ICI = os.path.dirname(os.path.abspath(__file__))
PYTHON = os.path.join(ICI, "regam-noeud", "tests", "vecteurs-hybrides-python.json")
RUST = os.path.join(ICI, "regam-noeud", "tests", "vecteurs-hybrides-rust.json")


class Rejouee(NoiseXX):
    """Une poignée de main dont les valeurs jetables sont données, et qui note son état
    (h, ck) après chaque opération."""

    def __init__(self, initiator, static, prologue, e, kem_seed=None, kem_out=None):
        self.etapes, self.kem = [], None
        self._given = (e, kem_seed, kem_out)
        super().__init__(initiator, noise.key_from_bytes(static), prologue)

    def _new_ephemeral(self):
        return noise.key_from_bytes(self._given[0])

    def _new_kem_key(self):
        return MLKEM768PrivateKey.from_seed_bytes(self._given[1])

    def _encapsulate(self, kem_public):
        if self._given[2] is not None:
            secret, ciphertext = self._given[2]
        else:
            secret, ciphertext = super()._encapsulate(kem_public)
        self.kem = (kem_public, ciphertext, secret)
        return secret, ciphertext

    def _mix_hash(self, data):
        super()._mix_hash(data)
        self.etapes.append({"op": "hash", "h": self._h.hex(), "ck": self._ck.hex()})

    def _mix_key(self, material):
        super()._mix_key(material)
        self.etapes.append({"op": "cle", "h": self._h.hex(), "ck": self._ck.hex()})


def enregistrer(rb):
    """Une poignée de main Python-Python, avec ses preuves, et tout ce qui l'a faite."""
    s_i, e_i, s_r, e_r, kem_graine = rb(32), rb(32), rb(32), rb(32), rb(64)
    pq_i, pq_r = rb(32), rb(32)
    prologue = b"regam/p2p/1" + rb(32)
    public_i = noise.public_bytes(noise.key_from_bytes(s_i))
    public_r = noise.public_bytes(noise.key_from_bytes(s_r))
    a = Rejouee(True, s_i, prologue, e_i, kem_seed=kem_graine)
    b = Rejouee(False, s_r, prologue, e_r)
    m1 = a.write()
    b.read(m1)
    m2 = b.write(lambda t: pqauth.make_proof(KeyPair.from_seed(pq_r), False, t, public_r))
    charge_r = a.read(m2)
    m3 = a.write(lambda t: pqauth.make_proof(KeyPair.from_seed(pq_i), True, t, public_i))
    charge_i = b.read(m3)
    kem_public, chiffre, secret = b.kem
    k_aller, k_retour = noise._hkdf(a._ck, b"")
    aller, retour = [rb(n) for n in (1, 47, 300)], [rb(n) for n in (0, 16, 1200)]
    return {
        "produit_par": {"initiateur": "python", "repondeur": "python"},
        "protocole": noise.PROTOCOL_NAME.decode(),
        "prologue": prologue.hex(),
        "initiateur": {"s": s_i.hex(), "e": e_i.hex(), "kem_graine": kem_graine.hex(), "pq_graine": pq_i.hex(),
                       "publique": public_i.hex()},
        "repondeur": {"s": s_r.hex(), "e": e_r.hex(), "pq_graine": pq_r.hex(), "kem_m": None,
                      "publique": public_r.hex()},
        "kem": {"publique": kem_public.hex(), "chiffre": chiffre.hex(), "secret": secret.hex()},
        "charges": ["", charge_r.hex(), charge_i.hex()],
        "messages": [m1.hex(), m2.hex(), m3.hex()],
        "etapes": a.etapes,
        "empreinte": a.handshake_hash.hex(),
        "cles": {"aller": k_aller[:32].hex(), "retour": k_retour[:32].hex()},
        "trafic": {"aller": [[p.hex(), a.send_cipher.encrypt(b"", p).hex()] for p in aller],
                   "retour": [[p.hex(), b.send_cipher.encrypt(b"", p).hex()] for p in retour]},
    }


def rejouer(v):
    """Refait la poignée de main du vecteur `v` dans les deux rôles avec regam/noise.py.
    Lève AssertionError à la première différence. Rend les empreintes liées aux charges."""
    x = bytes.fromhex
    assert v["protocole"] == noise.PROTOCOL_NAME.decode()
    i, r, kem = v["initiateur"], v["repondeur"], v["kem"]
    charges, messages = [x(c) for c in v["charges"]], [x(m) for m in v["messages"]]
    a = Rejouee(True, x(i["s"]), x(v["prologue"]), x(i["e"]), kem_seed=x(i["kem_graine"]))
    b = Rejouee(False, x(r["s"]), x(v["prologue"]), x(r["e"]), kem_out=(x(kem["secret"]), x(kem["chiffre"])))
    liees = []
    # message 1 : celui qui appelle l'écrit, octet pour octet ; celui qui répond le lit
    assert a.write(lambda t: liees.append(t) or charges[0]) == messages[0], "message 1"
    assert b.read(messages[0]) == charges[0] and b.payload_hash == liees[0]
    assert b._re1 == x(kem["publique"]), "clé publique ML-KEM"
    # message 2 : celui qui répond l'écrit avec l'encapsulation donnée ; celui qui appelle
    # le lit, et SA décapsulation doit donner le même secret (sinon rien ne se déchiffre)
    assert b.write(lambda t: liees.append(t) or charges[1]) == messages[1], "message 2"
    assert a.read(messages[1]) == charges[1] and a.payload_hash == liees[1]
    # message 3
    assert a.write(lambda t: liees.append(t) or charges[2]) == messages[2], "message 3"
    assert b.read(messages[2]) == charges[2] and b.payload_hash == liees[2]
    assert a.complete and b.complete
    assert a.handshake_hash == b.handshake_hash == x(v["empreinte"]), "empreinte finale"
    assert a.remote_static == x(r["publique"]) and b.remote_static == x(i["publique"])
    assert [t.hex() for t in liees] == v["liees"], "empreintes liées aux charges"
    assert a.etapes == b.etapes, "les deux côtés ne passent pas par les mêmes états"
    if v.get("etapes") is not None:
        assert a.etapes == v["etapes"], "états intermédiaires"
    # les deux preuves : chacune est celle de la clé annoncée, liée à CETTE poignée de main
    for charge, initiateur, liee, cote in ((charges[1], False, liees[1], r), (charges[2], True, liees[2], i)):
        publique = pqauth.check_proof(charge, initiateur, liee, x(cote["publique"]))
        assert publique == KeyPair.from_seed(x(cote["pq_graine"])).public, "clé ML-DSA de la preuve"
    # la preuve de l'un ne vaut pas pour l'autre rôle, ni pour un autre moment de la poignée
    for charge, initiateur, liee, cote in ((charges[1], True, liees[1], r), (charges[2], True, liees[1], i)):
        try:
            pqauth.check_proof(charge, initiateur, liee, x(cote["publique"]))
        except pqauth.ProofError:
            continue
        raise AssertionError("une preuve a été acceptée hors de sa place")
    # les clés de trafic : chaque sens chiffre comme dans le vecteur, et l'autre déchiffre
    for clair, chiffre in v["trafic"]["aller"]:
        assert a.send_cipher.encrypt(b"", x(clair)) == x(chiffre) and b.recv_cipher.decrypt(b"", x(chiffre)) == x(clair)
    for clair, chiffre in v["trafic"]["retour"]:
        assert b.send_cipher.encrypt(b"", x(clair)) == x(chiffre) and a.recv_cipher.decrypt(b"", x(chiffre)) == x(clair)
    return liees


def completer(v):
    """Ajoute à un vecteur tout juste enregistré les empreintes liées aux charges."""
    x = bytes.fromhex
    i, r, kem = v["initiateur"], v["repondeur"], v["kem"]
    a = Rejouee(True, x(i["s"]), x(v["prologue"]), x(i["e"]), kem_seed=x(i["kem_graine"]))
    b = Rejouee(False, x(r["s"]), x(v["prologue"]), x(r["e"]), kem_out=(x(kem["secret"]), x(kem["chiffre"])))
    liees = []
    b.read(a.write(lambda t: liees.append(t) or b""))
    a.read(b.write(lambda t: liees.append(t) or x(v["charges"][1])))
    b.read(a.write(lambda t: liees.append(t) or x(v["charges"][2])))
    v["liees"] = [t.hex() for t in liees]
    return v


def lire(chemin):
    with open(chemin) as f:
        return json.load(f)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ecrire", action="store_true", help="enregistre de nouvelles poignées de main Python")
    ap.add_argument("--graine", type=int, default=7)
    args = ap.parse_args()
    if args.ecrire:
        rng = random.Random(args.graine)
        rb = lambda n: bytes(rng.randrange(256) for _ in range(n))
        vecteurs = []
        for _ in range(3):
            vecteurs.append(completer(enregistrer(rb)))
        with open(PYTHON, "w") as f:
            json.dump({"auteur": "Aziz Mernissi", "poignees": vecteurs}, f, indent=1)
            f.write("\n")
        print(f"{PYTHON} : {len(vecteurs)} poignées de main enregistrées")
    for chemin in (PYTHON, RUST):
        if not os.path.exists(chemin):
            print(f"{chemin} : absent")
            continue
        poignees = lire(chemin)["poignees"]
        for v in poignees:
            rejouer(v)
        print(f"{os.path.basename(chemin)} : {len(poignees)} poignées de main rejouées par Python dans les deux "
              "rôles, messages, empreintes, preuves et clés de trafic identiques")


if __name__ == "__main__":
    main()
