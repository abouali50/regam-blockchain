#!/usr/bin/env python3
"""Vérification INDÉPENDANTE des vecteurs de la poignée de main hybride de REGAM.

    python3 rust/verifier_poignee_hybride.py [fichier.json ...]

Ce programme n'importe RIEN du dépôt : ni regam/, ni le nœud Rust. Il refait chaque
poignée de main enregistrée en suivant la spécification, opération par opération, avec
les primitives seules :

    BLAKE2b                       hashlib (bibliothèque standard)
    HMAC                          hmac (bibliothèque standard)
    X25519, ChaCha20-Poly1305     bibliothèque `cryptography`
    ML-KEM-768 (FIPS 203)         bibliothèque `cryptography`, version 48 ou plus
    ML-DSA-65 (FIPS 204)          bibliothèque `cryptography`, version 48 ou plus

Sans ML-KEM ni ML-DSA sous la main, lancer avec --sans-pq : le secret ML-KEM est alors
pris dans le vecteur au lieu d'être recalculé par décapsulation, et les signatures des
preuves ne sont pas vérifiées. Tout le reste l'est (hachages, dérivations, X25519,
chiffrement, forme et liaison des preuves). Le programme dit ce qu'il n'a pas vérifié.

LA SPÉCIFICATION SUIVIE

  Nom du protocole : Noise_XXhfs_25519+MLKEM768_ChaChaPoly_BLAKE2b
  Cadre : Noise Protocol Framework, révision 34, motif XX, avec l'extension « hfs »
  (hybrid forward secrecy) : jetons e1 et ekem1.

      -> e, e1
      <- e, ee, ekem1, s, es
      -> s, se

  État : h (64 octets), ck (64 octets), k (clé de chiffrement, absente au début), n.
    h = ck = nom du protocole, complété par des zéros jusqu'à 64 octets
    MixHash(x)  : h = BLAKE2b-512(h || x)
    MixKey(x)   : (ck, t) = HKDF(ck, x) ; k = les 32 premiers octets de t ; n = 0
    HKDF(ck, x) : temp = HMAC-BLAKE2b(ck, x) ; out1 = HMAC(temp, 0x01) ;
                  out2 = HMAC(temp, out1 || 0x02)
    EncryptAndHash(p) : c = p si k est absente, sinon
                  ChaCha20-Poly1305(k, nonce = 4 octets nuls || n sur 8 octets petit-boutiste,
                  données associées = h, p), puis n = n + 1 ; ensuite MixHash(c)
  Début : MixHash(prologue). Le prologue de REGAM est "regam/p2p/1" || empreinte de genèse.

  Jetons :
    e      la clé publique X25519 jetable, en clair ; MixHash(clé)
    e1     la clé publique ML-KEM-768 jetable de celui qui appelle : EncryptAndHash(clé)
    ee     MixKey(X25519(e, e'))
    ekem1  celui qui répond encapsule vers e1 : (chiffré, secret) ; EncryptAndHash(chiffré) ;
           MixKey(secret)
    s      la clé publique X25519 statique : EncryptAndHash(clé)
    es     MixKey(X25519(e de celui qui appelle, s de celui qui répond))
    se     MixKey(X25519(s de celui qui appelle, e de celui qui répond))
  Chaque message finit par sa charge utile : EncryptAndHash(charge).
  Fin : (k1, k2) = HKDF(ck, vide) ; celui qui appelle chiffre avec k1[:32], l'autre avec k2[:32].

  La preuve post-quantique est la charge utile du message 2 (celui qui répond) et du
  message 3 (celui qui appelle) :
      0x01 || clé publique ML-DSA-65 (0x01 || 1952 octets) || signature (3309 octets)
  Elle signe BLAKE2b-256(personnalisation = "regam/p2p/pq1",
      rôle (0x01 : celui qui appelle, 0x00 : celui qui répond)
      || h juste avant EncryptAndHash(charge) de ce message (64 octets)
      || clé publique X25519 statique du signataire).
  L'empreinte d'une clé ML-DSA : BLAKE2b-256(personnalisation = "regam/p2p/pqid", clé publique).

Auteur : Aziz Mernissi
"""
import hashlib
import hmac
import json
import os
import sys

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

NOM = b"Noise_XXhfs_25519+MLKEM768_ChaChaPoly_BLAKE2b"
ICI = os.path.dirname(os.path.abspath(__file__))
FICHIERS = [os.path.join(ICI, "regam-noeud", "tests", nom)
            for nom in ("vecteurs-hybrides-python.json", "vecteurs-hybrides-rust.json")]


class Ecart(Exception):
    """Le vecteur ne suit pas la spécification."""


def exige(condition, quoi):
    if not condition:
        raise Ecart(quoi)


def hkdf(ck, materiel):
    temp = hmac.new(ck, materiel, hashlib.blake2b).digest()
    out1 = hmac.new(temp, b"\x01", hashlib.blake2b).digest()
    out2 = hmac.new(temp, out1 + b"\x02", hashlib.blake2b).digest()
    return out1, out2


def publique_x25519(privee):
    return X25519PrivateKey.from_private_bytes(privee).public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def x25519(privee, publique):
    return X25519PrivateKey.from_private_bytes(privee).exchange(X25519PublicKey.from_public_bytes(publique))


class Etat:
    """L'état symétrique de Noise, et la trace de chaque opération."""

    def __init__(self, prologue):
        self.h = self.ck = NOM.ljust(64, b"\x00")
        self.k, self.n, self.trace = None, 0, []
        self.mix_hash(prologue)

    def mix_hash(self, donnees):
        self.h = hashlib.blake2b(self.h + donnees).digest()
        self.trace.append({"op": "hash", "h": self.h.hex(), "ck": self.ck.hex()})

    def mix_key(self, materiel):
        self.ck, temp = hkdf(self.ck, materiel)
        self.k, self.n = temp[:32], 0
        self.trace.append({"op": "cle", "h": self.h.hex(), "ck": self.ck.hex()})

    def _nonce(self):
        nonce = b"\x00\x00\x00\x00" + self.n.to_bytes(8, "little")
        self.n += 1
        return nonce

    def chiffre(self, clair):
        """EncryptAndHash."""
        c = clair if self.k is None else ChaCha20Poly1305(self.k).encrypt(self._nonce(), clair, self.h)
        self.mix_hash(c)
        return c

    def dechiffre(self, c):
        """DecryptAndHash : lève une exception si l'authentification échoue."""
        clair = c if self.k is None else ChaCha20Poly1305(self.k).decrypt(self._nonce(), c, self.h)
        self.mix_hash(c)
        return clair


def verifier_preuve(charge, appelant, liee, cle_noeud, graine_pq, avec_pq):
    """La preuve `charge` est-elle celle de la clé ML-DSA de graine `graine_pq`, pour le rôle
    `appelant`, liée à l'empreinte `liee` et à la clé de nœud `cle_noeud` ?"""
    exige(len(charge) == 1 + 1953 + 3309, "taille de la preuve")
    exige(charge[0] == 1, "version de la preuve")
    publique, signature = charge[1:1954], charge[1954:]
    exige(publique[0] == 1, "octet d'algorithme de la clé ML-DSA")
    signe = hashlib.blake2b((b"\x01" if appelant else b"\x00") + liee + cle_noeud,
                            digest_size=32, person=b"regam/p2p/pq1").digest()
    empreinte = hashlib.blake2b(publique, digest_size=32, person=b"regam/p2p/pqid").digest()
    if not avec_pq:
        return empreinte, signe
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.mldsa import MLDSA65PrivateKey, MLDSA65PublicKey
    attendue = b"\x01" + MLDSA65PrivateKey.from_seed_bytes(graine_pq).public_key().public_bytes_raw()
    exige(publique == attendue, "la clé ML-DSA de la preuve n'est pas celle de la graine donnée")
    cle = MLDSA65PublicKey.from_public_bytes(publique[1:])
    try:
        cle.verify(signature, signe)
    except InvalidSignature:
        raise Ecart("signature ML-DSA de la preuve")
    # la même signature ne vaut ni pour l'autre rôle, ni pour une autre empreinte
    for autre in (hashlib.blake2b((b"\x00" if appelant else b"\x01") + liee + cle_noeud,
                                  digest_size=32, person=b"regam/p2p/pq1").digest(),
                  hashlib.blake2b((b"\x01" if appelant else b"\x00") + bytes(64) + cle_noeud,
                                  digest_size=32, person=b"regam/p2p/pq1").digest()):
        try:
            cle.verify(signature, autre)
        except InvalidSignature:
            continue
        raise Ecart("la preuve vaut aussi hors de sa place")
    return empreinte, signe


def verifier(v, avec_pq=True):
    """Refait la poignée de main du vecteur `v`. Lève Ecart à la première différence."""
    x = bytes.fromhex
    exige(v["protocole"] == NOM.decode(), "nom du protocole")
    i, r, kem = v["initiateur"], v["repondeur"], v["kem"]
    s_i, e_i, s_r, e_r = x(i["s"]), x(i["e"]), x(r["s"]), x(r["e"])
    charges, messages = [x(c) for c in v["charges"]], [x(m) for m in v["messages"]]
    exige(publique_x25519(s_i) == x(i["publique"]) and publique_x25519(s_r) == x(r["publique"]),
          "clés publiques statiques")
    kem_publique, kem_chiffre, kem_secret = x(kem["publique"]), x(kem["chiffre"]), x(kem["secret"])
    exige(len(kem_publique) == 1184 and len(kem_chiffre) == 1088 and len(kem_secret) == 32, "tailles ML-KEM-768")
    if avec_pq:
        from cryptography.hazmat.primitives.asymmetric.mlkem import MLKEM768PrivateKey
        cle_kem = MLKEM768PrivateKey.from_seed_bytes(x(i["kem_graine"]))
        exige(cle_kem.public_key().public_bytes_raw() == kem_publique, "clé publique ML-KEM de la graine donnée")
        exige(cle_kem.decapsulate(kem_chiffre) == kem_secret, "la décapsulation ne donne pas le secret du vecteur")

    etat, liees = Etat(x(v["prologue"])), []

    # -> e, e1
    m1 = publique_x25519(e_i)
    etat.mix_hash(m1)
    m1 += etat.chiffre(kem_publique)                    # pas encore de clé : en clair
    liees.append(etat.h)
    m1 += etat.chiffre(charges[0])
    exige(m1 == messages[0], "message 1")

    # <- e, ee, ekem1, s, es
    m2 = publique_x25519(e_r)
    etat.mix_hash(m2)
    exige(x25519(e_r, publique_x25519(e_i)) == x25519(e_i, publique_x25519(e_r)), "X25519 ee")
    etat.mix_key(x25519(e_r, publique_x25519(e_i)))
    m2 += etat.chiffre(kem_chiffre)
    etat.mix_key(kem_secret)
    m2 += etat.chiffre(publique_x25519(s_r))
    etat.mix_key(x25519(e_i, publique_x25519(s_r)))     # es
    liees.append(etat.h)
    m2 += etat.chiffre(charges[1])
    exige(m2 == messages[1], "message 2")

    # -> s, se
    m3 = etat.chiffre(publique_x25519(s_i))
    etat.mix_key(x25519(s_i, publique_x25519(e_r)))     # se
    liees.append(etat.h)
    m3 += etat.chiffre(charges[2])
    exige(m3 == messages[2], "message 3")

    exige(etat.h == x(v["empreinte"]), "empreinte finale")
    exige([t.hex() for t in liees] == v["liees"], "empreintes liées aux charges")
    if v.get("etapes") is not None:
        exige(etat.trace == v["etapes"], "états intermédiaires (h, ck) après chaque opération")

    # le chemin de lecture, de zéro : déchiffrer les trois messages donne les mêmes états
    lecteur = Etat(x(v["prologue"]))
    lecteur.mix_hash(messages[0][:32])
    exige(lecteur.dechiffre(messages[0][32:1216]) == kem_publique, "lecture de e1")
    exige(lecteur.dechiffre(messages[0][1216:]) == charges[0], "lecture de la charge 1")
    lecteur.mix_hash(messages[1][:32])
    lecteur.mix_key(x25519(e_i, messages[1][:32]))
    exige(lecteur.dechiffre(messages[1][32:1136]) == kem_chiffre, "lecture de ekem1")
    lecteur.mix_key(kem_secret)
    exige(lecteur.dechiffre(messages[1][1136:1184]) == publique_x25519(s_r), "lecture de s (répondeur)")
    lecteur.mix_key(x25519(e_i, publique_x25519(s_r)))
    exige(lecteur.dechiffre(messages[1][1184:]) == charges[1], "lecture de la charge 2")
    exige(lecteur.dechiffre(messages[2][:48]) == publique_x25519(s_i), "lecture de s (appelant)")
    lecteur.mix_key(x25519(e_r, publique_x25519(s_i)))
    exige(lecteur.dechiffre(messages[2][48:]) == charges[2], "lecture de la charge 3")
    exige(lecteur.h == etat.h and lecteur.ck == etat.ck, "le lecteur et l'écrivain finissent dans le même état")

    # les preuves
    exige(charges[0] == b"", "le message 1 ne porte pas de charge")
    preuve_r = verifier_preuve(charges[1], False, liees[1], x(r["publique"]), x(r["pq_graine"]), avec_pq)
    preuve_i = verifier_preuve(charges[2], True, liees[2], x(i["publique"]), x(i["pq_graine"]), avec_pq)
    exige(preuve_r[0] != preuve_i[0], "deux nœuds, deux empreintes")

    # les clés de trafic
    k1, k2 = hkdf(etat.ck, b"")
    if v.get("cles") is not None:
        exige(k1[:32].hex() == v["cles"]["aller"] and k2[:32].hex() == v["cles"]["retour"], "clés de trafic")
    for sens, cle in (("aller", k1[:32]), ("retour", k2[:32])):
        for n, (clair, chiffre) in enumerate(v["trafic"][sens]):
            nonce = b"\x00\x00\x00\x00" + n.to_bytes(8, "little")
            exige(ChaCha20Poly1305(cle).encrypt(nonce, x(clair), b"") == x(chiffre), f"trafic {sens} {n}")
    return {"operations": len(etat.trace), "empreintes": (preuve_i[0].hex(), preuve_r[0].hex())}


def main():
    arguments = [a for a in sys.argv[1:] if not a.startswith("--")]
    avec_pq = "--sans-pq" not in sys.argv
    echecs = 0
    for chemin in arguments or FICHIERS:
        with open(chemin) as f:
            poignees = json.load(f)["poignees"]
        for numero, v in enumerate(poignees, 1):
            qui = "{initiateur} appelle, {repondeur} répond".format(**v["produit_par"])
            try:
                fait = verifier(v, avec_pq)
                print(f"{os.path.basename(chemin)} n° {numero} ({qui}) : conforme, {fait['operations']} opérations")
            except Exception as e:               # une primitive qui refuse est un écart aussi
                echecs += 1
                print(f"{os.path.basename(chemin)} n° {numero} ({qui}) : ÉCART : {e!r}")
    if not avec_pq:
        print("NON VÉRIFIÉ (--sans-pq) : la décapsulation ML-KEM-768 et les signatures ML-DSA-65.")
    else:
        print("Vérifié : hachages, dérivations, X25519, chiffrement, décapsulation ML-KEM-768, signatures "
              "ML-DSA-65 des preuves et leur liaison.")
    print("NON VÉRIFIÉ ici : que le chiffré ML-KEM sort bien de l'aléa `kem_m` (il faut une "
          "encapsulation déterministe ; le nœud Rust le fait dans tests/hybride.rs).")
    sys.exit(1 if echecs else 0)


if __name__ == "__main__":
    main()
