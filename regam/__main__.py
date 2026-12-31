"""Command line:  python -m regam <commande>

  demo, bench, shards         essais locaux, sans réseau
  init, node, invite, join    créer un réseau, lancer un nœud, relier une autre machine
  candidate                   clé d'un validateur créée sur son serveur (genèse à plusieurs)
  code, adopt                 répartir les validateurs d'un réseau sur deux serveurs
  keygen, status, balance     clés et consultation
  send, stake, unstake, mine  envoyer des REGAM, déposer, retirer, miner un ticket
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import os
import random
import secrets
import signal
import socket
import ssl
import sqlite3
import sys
import time
import urllib.error
import urllib.request
import zlib
from decimal import Decimal, InvalidOperation

from dataclasses import replace

from . import (DECIMALS, UNIT, SYMBOL, BlockError, Genesis, GenesisFormatError, KeyPair,
               LocalNetwork, Params, format_address, parse_address, transfer)
from . import noise, polw, pqauth
from .block import PREVOTE
from .config import YEAR_BLOCKS, block_reward
from .consensus import make_vote
from .crypto import PUB_LEN, address_from_pub, h, verify
from .driver import Timing
from .executor import parallelism
from .multishard import ShardedNetwork, keys_on_shard, run_load, try_submit
from .service import NodeService, load_or_create_node_key
from .shard import Inbound
from .tokens import TokenError, token_id
from .upgrades import NUMBER_MAX, fresh_number, reserved_number
from .nfts import NftError, collection_id
from .transaction import (collection_close, collection_create, nft_burn, nft_mint, nft_transfer)
from .transaction import (Transaction, stake, ticket, token_burn, token_close, token_create,
                          token_mint, token_transfer, unstake)


DEFAULT_RPC = os.environ.get("REGAM_RPC", "http://127.0.0.1:26601")

# What a node answers, in the operator's language.
_FR = {
    "unknown token": "jeton inconnu",
    "no such token": "jeton inconnu",
    "insufficient token balance": "quantité de jetons insuffisante",
    "insufficient tokens for the call": "celui qui appelle ne détient pas les jetons joints à l'appel",
    "this network does not join tokens to a call":
        "ce réseau ne permet pas de joindre des jetons à un appel (règle CALL_TOKENS)",
    "a call that joins tokens names a token and a number of units":
        "un appel qui joint des jetons nomme un jeton et une quantité",
    "the piece joined to the call is not the caller's":
        "la pièce jointe à l'appel n'appartient pas à celui qui appelle",
    "this network does not join a piece to a call":
        "ce réseau ne permet pas de joindre une pièce à un appel (règle CONTRACT_NFTS)",
    "a call that joins a piece names its collection and its number":
        "un appel qui joint une pièce nomme sa collection et son numéro",
    "only the owner of a piece may join it to a call":
        "seul le propriétaire d'une pièce peut la joindre à un appel",
    "unknown collection": "collection inconnue",
    "no such collection": "collection inconnue",
    "unknown piece": "pièce inconnue (jamais créée, ou détruite)",
    "no such piece": "pièce inconnue (jamais créée, ou détruite)",
    "only the creator of a collection may add a piece or close it":
        "seul le créateur de la collection peut y ajouter une pièce ou la fermer",
    "this collection is closed": "cette collection est fermée : on ne peut plus y ajouter de pièce",
    "only the owner of a piece may give it or destroy it":
        "seul le propriétaire d'une pièce peut la donner ou la détruire",
    "this piece is already being given or destroyed":
        "cette pièce est déjà en cours d'envoi ou de destruction",
    "a label is at most 96 bytes": "le libellé fait 96 octets au plus",
    "only the creator of a token may issue it or close its issue":
        "seul le créateur du jeton peut en émettre ou en fermer l'émission",
    "the issue of this token is closed": "l'émission de ce jeton est fermée : sa quantité est fixe",
    "the token would exceed the largest supply": "le jeton dépasserait la quantité la plus grande permise",
    "insufficient balance for the creation fee": "solde insuffisant : les frais de création (0,1 RGC) ne sont pas couverts",
    "unknown transaction kind": "ce type de transaction n'existe pas (encore) sur ce réseau",
    "a symbol is 1 to 12 capital letters or digits": "le symbole fait 1 à 12 lettres capitales ou chiffres",
    "a name is 1 to 48 bytes": "le nom fait 1 à 48 octets",
    "too many decimals": "18 décimales au plus",
    "insufficient balance": "solde insuffisant",
    "insufficient balance for fee": "solde insuffisant pour payer les frais",
    "insufficient deposit": "dépôt insuffisant",
    "fee below the current fee": "frais inférieurs aux frais en vigueur",
    "nonce already used": "transaction déjà passée (compteur déjà utilisé)",
    "already known": "transaction déjà reçue",
    "mempool full": "file d'attente du nœud pleine",
    "invalid signature": "signature invalide",
    "bad address checksum": "adresse incorrecte : vérifie qu'elle est recopiée en entier",
    "malformed address": "adresse incorrecte : vérifie qu'elle est recopiée en entier",
    "ticket for another epoch": "ticket d'une autre époque",
    "mining requires the minimum deposit": "le minage demande le dépôt minimum",
    "a deposit of at least the minimum is required": "le minage demande le dépôt minimum",
    "this identity already has a ticket for the epoch":
        "cette identité a déjà son ticket pour cette époque",
    "this identity already has its ticket for the epoch":
        "cette identité a déjà son ticket pour cette époque",
    "an invalid ticket was already sent for this epoch":
        "un ticket invalide a déjà été envoyé pour cette époque",
    "the ticket does not solve the puzzle": "le ticket ne résout pas le puzzle",
    "identity barred after a double vote": "identité exclue après un double vote",
    "this node is read-only; submit transactions to another node":
        "ce nœud est en lecture seule ; envoie la transaction à un autre nœud",
    "no such block": "ce bloc n'existe pas",
    "the sender's account lives on another shard":
        "le compte de l'expéditeur vit sur un autre shard",
}

def _other_version(e: GenesisFormatError, what: str) -> str:
    if e.newer:
        return (f"{what} vient d'une version plus récente de REGAM : mets à jour le code de "
                f"cette machine (git pull), puis recommence")
    return (f"{what} vient d'une ancienne version de REGAM, dont les règles diffèrent : "
            f"elle ne peut pas être reprise par cette version")


def _fr(message) -> str:
    return _FR.get(str(message), str(message))


def _amount(v: int) -> str:
    """French notation: spaces between thousands, comma before the decimals,
    and no trailing zeros ("1 040 030 RGC", "12,5 RGC")."""
    whole, frac = divmod(abs(v), UNIT)
    text = f"{whole:,}".replace(",", " ")
    if frac:
        text += "," + f"{frac:0{DECIMALS}d}".rstrip("0")
    return f"{'-' if v < 0 else ''}{text} {SYMBOL}"


def _yes(v) -> str:
    return "oui" if v else "non"


def _count(v: float) -> str:
    """A whole number the French way: 12 000."""
    return f"{round(v):,}".replace(",", " ")


def _parse_amount(text: str) -> int:
    """"12.5", "12,5" or "1 000" -> smallest units. Refuses what cannot be exact."""
    try:
        value = Decimal(text.replace(" ", "").replace(",", ".")) * UNIT
    except InvalidOperation:
        raise SystemExit(f"montant illisible : {text!r} (exemples : 100 ou 12,5)")
    if value <= 0 or value != value.to_integral_value():
        raise SystemExit(f"montant refusé : {text!r} (positif, {DECIMALS} décimales au plus)")
    return int(value)


def _local_ip() -> str | None:
    """Address this machine uses to reach the Internet. No packet is sent."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("1.1.1.1", 80))
            return s.getsockname()[0]
    except OSError:
        return None


# A code shared by two servers: each one derives from it the keys of the validators
# that run on the second one, so that no key ever travels between them.
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"    # no I, L, O, 0, 1: nothing to misread
CODE_LENGTH = 16


def new_code() -> str:
    chars = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
    return "-".join(chars[i:i + 4] for i in range(0, CODE_LENGTH, 4))


def _code_chars(code: str) -> str:
    """The characters that count: case, spaces and dashes are free."""
    chars = "".join(ch for ch in (code or "").upper() if ch not in " -")
    if len(chars) < CODE_LENGTH or any(ch not in CODE_ALPHABET for ch in chars):
        raise SystemExit(f"code refusé : il faut au moins {CODE_LENGTH} caractères pris parmi "
                         f"{CODE_ALPHABET} (les tirets sont libres)")
    return chars


def remote_key(code: str, timestamp_ms: int, index: int) -> KeyPair:
    """Key of the validator number `index` of the second server, for the network born
    at `timestamp_ms`: another network gives other keys, even with the same code."""
    salt = b"regam second server/%d/%d" % (timestamp_ms, index)
    return KeyPair.from_seed(hashlib.scrypt(_code_chars(code).encode(), salt=salt,
                                            n=1 << 14, r=8, p=1, dklen=32))


# ------------------------------------------------------------------ local trials

def demo() -> None:
    alice, bob, carol = KeyPair.generate(), KeyPair.generate(), KeyPair.generate()
    # Small numbers so that an epoch and a halving fit in a few blocks.
    params = Params(epoch_blocks=6, halving_blocks=18, committee_min=4, unbonding_blocks=30,
                    puzzle_log_n=10, puzzle_bits=4)
    net, vkeys, _ = LocalNetwork.create(
        [10_000 * UNIT] * 4,
        {alice.address: 1_000 * UNIT, bob.address: 500 * UNIT, carol.address: 2_000 * UNIT},
        params, observers=1, liquid=10 * UNIT)
    node = net.nodes[0]
    chain, st = node.chain, node.chain.state
    chain_id = params.chain_id
    fee = params.base_fee * params.max_fee_multiplier

    def balances() -> str:
        return "  ".join(f"{n}={_amount(st.get(k.address).balance)}"
                         for n, k in (("alice", alice), ("bob", bob), ("carol", carol)))

    def report(block, commit, seconds) -> None:
        print(f"   bloc #{block.header.height} finalisé en {seconds * 1000:.1f} ms "
              f"({len(block.txs)} tx, {len(commit.votes)} signatures) "
              f"hash={block.hash.hex()[:16]}…")

    print(f"REGAM Blockchain — chain_id {chain_id}, genesis {chain.genesis_hash.hex()[:16]}…")
    print("4 validateurs (dépôt de 10 000 RGC chacun) + 1 nœud observateur")
    print(f"Démo accélérée : époque de {params.epoch_blocks} blocs, division par 2 tous les "
          f"{params.halving_blocks} blocs\n")

    print("1) Transferts — finalité immédiate, frais fixes")
    print("   avant :", balances())
    tx1 = transfer(alice, bob.address, 100 * UNIT, 0, fee, chain_id)
    net.submit(tx1)
    net.submit(transfer(bob, carol.address, 50 * UNIT, 0, fee, chain_id))
    t = time.perf_counter()
    report(*net.step(), time.perf_counter() - t)
    print("   après :", balances())
    print(f"   frais par transaction : {_amount(params.base_fee)}, dont la moitié brûlée "
          f"(brûlé : {_amount(st.burned)})")

    print("\n2) Sécurité des transactions")
    print("   rejeu de la même transaction  :",
          "acceptée" if net.submit(tx1) else "rejetée (compteur déjà utilisé)")
    forged = Transaction(chain_id, tx1.kind, tx1.sender_pub, 1, carol.address, 900 * UNIT, fee,
                         signature=tx1.signature)
    print("   transaction à signature forgée :",
          "acceptée" if net.submit(forged) else "rejetée (signature invalide)")

    print("\n3) Minage léger — un ticket par identité et par époque")
    net.submit(stake(carol, 1_000 * UNIT, 0, fee, chain_id))
    net.step()
    print(f"   carol dépose 1 000 RGC : dépôt {_amount(st.get(carol.address).stake)}")
    t = time.perf_counter()
    sent = net.mine([carol])
    print(f"   {sent} tickets résolus (4 validateurs + carol) en {time.perf_counter() - t:.2f} s")
    net.step()
    before = st.get(carol.address).balance
    while chain.mining_info()[0] == 0:
        net.step()
    net.step()                                  # first block of epoch 1: the pool is shared
    gain = st.get(carol.address).balance - before
    print(f"   fin de l'époque : le pool est partagé selon le dépôt, une part par tranche de "
          f"{_amount(params.min_deposit)} ; carol, avec une tranche, reçoit {_amount(gain)}")
    print(f"   comité de l'époque suivante : {len(chain.validators)} validateurs, "
          f"{sum(chain.validators.values())} voix (une par tranche de {_amount(params.min_deposit)} "
          f"déposée)")
    print(f"   carol mine sans nœud : elle touche sa part mais ne siège pas "
          f"(au comité : {_yes(carol.address in chain.validators)})")

    print("\n4) Récompense divisée par 2")
    first = block_reward(params, 1, 0)
    while chain.height < params.halving_blocks:
        net.step()
    print(f"   blocs 1 à {params.halving_blocks} : {_amount(first)} par bloc")
    print(f"   à partir du bloc {params.halving_blocks + 1} : "
          f"{_amount(block_reward(params, chain.height + 1, st.minted))} par bloc")

    print("\n5) Un validateur tombe en panne")
    down = {net.nodes[3]}
    net.submit(transfer(alice, carol.address, 25 * UNIT, 1, fee, chain_id), offline=down)
    t = time.perf_counter()
    report(*net.step(offline=down), time.perf_counter() - t)
    total = sum(chain.validators.values())
    print(f"   la chaîne continue : {total - chain.validators[net.nodes[3].address]} voix sur "
          f"{total} dépassent le quorum des 2/3")

    print("\n6) Un validateur signe deux votes contradictoires (double vote)")
    cheater = vkeys[3]
    height = chain.height + 1
    before = st.get(cheater.address).stake
    for label in (b"A", b"B"):
        net.broadcast_vote(make_vote(cheater, chain_id, 0, height, 0, PREVOTE,
                                     h(b"regam/demo", label)))
    net.step()
    net.step()   # the proof is included in the block after the offence
    acc = st.get(cheater.address)
    print(f"   dépôt avant : {_amount(before)}  →  après : {_amount(acc.stake)}  "
          f"(confisqué et brûlé, identité exclue : {_yes(acc.jailed)})")
    print(f"   comité : {len(chain.validators)} validateurs, "
          f"{sum(chain.validators.values())} voix")

    print("\n7) État final")
    roots = {n.chain.state.root() for n in net.nodes}
    print(f"   hauteur {chain.height}, en circulation {_amount(st.total_supply)}, "
          f"minés {_amount(st.minted)}, brûlés {_amount(st.burned)}")
    print(f"   comptabilité exacte (comptes + pool des mineurs = offre) : "
          f"{_yes(st.check_supply())}")
    print(f"   les {len(net.nodes)} nœuds ont la même racine d'état : {_yes(len(roots) == 1)}")


def bench(n_txs: int, n_validators: int, block_size: int) -> None:
    per_sender = 10
    rng = random.Random(1)
    users = [KeyPair.generate() for _ in range(max(2, n_txs // per_sender))]
    params = Params(max_block_txs=block_size, committee_min=n_validators)
    net, _, _ = LocalNetwork.create(
        [params.min_deposit] * n_validators,
        {u.address: 1_000 * UNIT for u in users}, params)
    fee = params.base_fee * params.max_fee_multiplier
    print(f"Préparation de {n_txs} transactions signées ({len(users)} comptes)…")
    txs = []
    for nonce in range(per_sender):
        for u in users:
            if len(txs) < n_txs:
                txs.append(transfer(u, rng.choice(users).address, UNIT, nonce, fee, params.chain_id))

    t0 = time.perf_counter()
    net.submit_many(txs)
    t_admit = time.perf_counter() - t0

    blocks, done, par = 0, 0, []
    t0 = time.perf_counter()
    while done < len(txs):
        block, _ = net.step()
        done += len(block.txs)
        blocks += 1
        par.append(parallelism(block.txs))
    t_blocks = time.perf_counter() - t0
    assert len({n.chain.state.root() for n in net.nodes}) == 1
    assert net.nodes[0].chain.state.check_supply()

    total = t_admit + t_blocks
    n = len(net.nodes)
    print(f"\n{n} validateur(s) simulé(s) dans un seul processus Python, {os.cpu_count()} cœur(s)")
    print(f"  admission mempool (vérif. signatures) : {t_admit:6.2f} s")
    print(f"  consensus + exécution ({blocks} blocs)      : {t_blocks:6.2f} s "
          f"({t_blocks / blocks * 1000:.0f} ms/bloc)")
    print(f"  débit mesuré, tout le réseau simulé    : {len(txs) / total:8.0f} tx/s")
    print(f"  équivalent par nœud (temps ÷ {n})        : {len(txs) / (total / n):8.0f} tx/s")
    print(f"  parallélisme disponible (tx par vague) : {sum(par) / len(par):8.1f}")


def shards(n_shards: int, n_validators: int, n_txs: int, cross: float, block_size: int) -> None:
    """Local simulation of a network cut into several shards."""
    if n_shards < 2:
        raise SystemExit("il faut au moins 2 shards (exemple : --shards 4)")
    if n_validators < 1 or n_txs < 1 or not 0 <= cross <= 100:
        raise SystemExit("valeurs refusées : au moins 1 validateur, 1 transaction, "
                         "et --cross entre 0 et 100")
    print(f"REGAM — simulateur multi-shards : {n_shards} shards, "
          f"{n_validators} validateurs par shard, une seule monnaie")
    print("Tout tourne sur cette machine, dans un seul programme.\n")

    alice = keys_on_shard(0, 1, n_shards)[0]
    bob = keys_on_shard(n_shards - 1, 1, n_shards)[0]
    net = ShardedNetwork.create(n_shards, n_validators, {alice.address: 1_000 * UNIT},
                                Params(committee_min=n_validators))
    p = net.params
    fee = p.base_fee * p.max_fee_multiplier

    def situation(label: str) -> None:
        print(f"   {label} : alice {_amount(net.account(alice.address).balance)}   "
              f"bob {_amount(net.account(bob.address).balance)}   "
              f"en route entre les shards {_amount(net.in_flight())}")

    print("1) Un transfert d'un shard à un autre")
    print(f"   alice vit sur le shard 1, bob sur le shard {n_shards} : c'est l'adresse d'un "
          f"compte qui décide de son shard")
    situation("avant ")
    net.submit(transfer(alice, bob.address, 100 * UNIT, 0, fee, p.chain_id))
    sent_at = net.step()[0][0].header.height
    proven = net.chain(0).outgoing_receipts(sent_at)[0]   # the receipt, with its proof
    print(f"   shard 1, bloc #{sent_at} : alice est débitée ; le reçu n° "
          f"{proven.receipt.seq} part vers le shard {n_shards}")
    situation("ensuite")
    block = net.step()[n_shards - 1][0]
    print(f"   shard {n_shards}, bloc #{block.header.height} : le reçu est vérifié "
          f"(il figure bien dans un bloc final du shard 1), puis crédité")
    situation("après ")

    print("\n2) Sécurité des transferts entre shards")
    target = net.shards[n_shards - 1].nodes[0]
    again = target.submit_inbound(proven)
    print("   le même reçu présenté une deuxième fois :",
          "accepté" if again else "refusé (déjà crédité, chaque reçu a son numéro)")
    forged = Inbound(replace(proven.receipt, seq=1, amount=1_000_000 * UNIT),
                     proven.source_height, proven.proof)
    try:
        target.submit_inbound(forged)
        verdict = "accepté"
    except BlockError:
        verdict = "refusé (il ne figure dans aucun bloc final du shard 1)"
    print("   un reçu fabriqué d'un million de REGAM      :", verdict)
    stray = transfer(alice, bob.address, UNIT, 1, fee, p.chain_id)
    reason = try_submit(net.shards[1].nodes[0], stray)      # shard 2 is never alice's
    print("   une transaction d'alice envoyée à un autre shard :",
          f"refusée ({_fr(reason)})" if reason else "acceptée")

    print(f"\n3) Débit : {_count(n_txs)} transactions, dont {cross:g} % vers un autre shard")
    print("   préparation et signature des transactions…", flush=True)
    alone = run_load(1, n_validators, n_txs, 0, block_size)
    res = run_load(n_shards, n_validators, n_txs, cross, block_size)
    print("   shard   comptes   transactions   vers un autre shard   reçus crédités     tx/s")
    for row in res["rows"]:
        print(f"   {row['shard'] + 1:>5}   {_count(row['accounts']):>7}   "
              f"{_count(row['txs']):>12}   {_count(row['outgoing']):>19}   "
              f"{_count(row['credited']):>14}   {_count(row['tps']):>6}")
    ratio = res["tps_sum"] / alone["tps_sum"] if alone["tps_sum"] else 0.0
    print(f"   les mêmes transactions sur un seul shard : {_count(alone['tps_sum']):>7} tx/s")
    print(f"   sur {n_shards} shards (somme des shards)          : {_count(res['tps_sum']):>7} tx/s"
          f"   soit environ ×{ratio:.1f}".replace(".", ","))
    if res["cross"]:
        print(f"   un transfert entre shards est crédité {res['delay_mean']:.1f}".replace(".", ",")
              + f" bloc après son départ en moyenne (au plus {res['delay_max']})")
    print("   Lecture : chaque shard est chronométré à part, par nœud, puis les débits sont")
    print("   additionnés, comme si chaque shard avait ses propres machines. C'est une")
    print("   simulation sur une seule machine : les chiffres varient d'un essai à l'autre")
    print("   et ne remplacent pas une mesure sur un vrai réseau.")

    print("\n4) Vérifications sur tous les shards")
    first, audit = net.audit(), res["audit"]

    def both(key: str) -> bool:
        return bool(first[key] and audit[key])

    print(f"   aucun REGAM créé ni perdu (offre des shards + reçus en route = "
          f"genèse + minés − brûlés) : {_yes(both('supply_conserved'))}")
    print(f"   chaque reçu crédité une seule fois, dans l'ordre : {_yes(both('receipts_exact'))}")
    print(f"   comptabilité exacte dans chaque shard : {_yes(both('shards_balanced'))}")
    print(f"   les nœuds d'un même shard ont la même racine d'état : {_yes(both('nodes_agree'))}")
    if not all(both(k) for k in ("supply_conserved", "receipts_exact", "shards_balanced",
                                 "nodes_agree")):
        raise SystemExit("une vérification a échoué")


def keygen(out: str | None = None) -> None:
    kp = KeyPair.generate()
    if out:
        if os.path.exists(out):
            raise SystemExit(f"{out} existe déjà ; choisis un autre nom")
        _write_key(out, kp)
        print("adresse     :", format_address(kp.address))
        print(f"clé enregistrée dans {out} (lisible par toi seul)")
        return
    print("adresse     :", format_address(kp.address))
    print("clé publique:", kp.public.hex())
    print("clé privée  :", kp.seed().hex(), " <- à garder secrète, jamais sur la chaîne")


# ------------------------------------------------------------------ real network

def _write_key(path: str, kp: KeyPair) -> None:
    data = {"address": format_address(kp.address), "public_key": kp.public.hex(),
            "private_key": kp.seed().hex()}
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)   # owner-only file
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2)


def _load_key(path: str) -> KeyPair:
    try:
        with open(path) as f:
            return KeyPair.from_seed(bytes.fromhex(json.load(f)["private_key"]))
    except FileNotFoundError:
        raise SystemExit(f"fichier de clé introuvable : {path}")


# Where a system keeps its certificate authorities. Python does not always find them by
# itself: a miner built for Mac looks where the computer that built it kept them, finds
# nothing on the miner's Mac, and refuses every HTTPS node (CERTIFICATE_VERIFY_FAILED).
_CA_FILES = ("/etc/ssl/cert.pem",                        # macOS, Alpine, the BSDs
             "/etc/ssl/certs/ca-certificates.crt",       # Debian, Ubuntu
             "/etc/pki/tls/certs/ca-bundle.crt",         # Fedora, Red Hat
             "/etc/ssl/ca-bundle.pem")                   # openSUSE
_TLS: ssl.SSLContext | None = None


def _tls_sources() -> list[str]:
    """The lists of authorities this program adds to those Python finds: the files of
    the system that exist here, and the list a built miner carries (certifi)."""
    found = [path for path in _CA_FILES if os.path.isfile(path)]
    try:
        import certifi
        if os.path.isfile(certifi.where()):
            found.append(certifi.where())
    except ImportError:
        pass
    return found


def _tls(defaults: bool = True) -> ssl.SSLContext:
    """How an HTTPS node is checked: certificate and name, always. Only the lists of
    authorities are widened (_tls_sources). `defaults=False` leaves out those Python finds
    by itself: what a built miner has on a computer that is not the one that built it."""
    global _TLS
    if defaults and _TLS is not None:
        return _TLS
    ctx = ssl.create_default_context() if defaults else ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    for path in _tls_sources():
        try:
            ctx.load_verify_locations(cafile=path)
        except (OSError, ssl.SSLError):
            pass                                         # an unreadable list: the others remain
    if defaults:
        _TLS = ctx
    return ctx


def _rpc(url: str, path: str, body=None):
    data = json.dumps(body).encode() if body is not None else None
    try:
        with urllib.request.urlopen(urllib.request.Request(url.rstrip("/") + path, data=data),
                                    timeout=10, context=_tls()) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        raise SystemExit(f"refusé par le nœud : {_fr(json.loads(e.read()).get('error'))}")
    except OSError as e:
        raise SystemExit(f"nœud injoignable ({url}) : {e}")


def init(directory: str, n: int, host: str, base_port: int, listen: str | None = None,
         public_status: bool = False, block_time_ms: int | None = None,
         epoch_blocks: int | None = None, puzzle_bits: int | None = None,
         remote: int = 0, code: str | None = None,
         candidates_path: str | None = None, chain_id: int | None = None) -> None:
    """Create a network with the distribution of the white paper (chapter 6).

    The network gets a number of its own (`chain_id`, drawn at random unless given):
    it is in every signature, so nothing signed on this network is valid on another.
    The number of a listed network (the mainnet) is refused (upgrades.NETWORK_NUMBERS).

    `host` is the address nodes use to reach each other, `listen` the address
    they accept connections on. With `public_status`, node 1 serves its status
    page and read-only API on every interface.

    With `remote`, the last `remote` validators are left to a second server: their
    keys come from `code`, their nodes are not created here, and the chain starts
    when that server runs them ("regam adopt")."""
    if os.path.exists(os.path.join(directory, "genesis.json")):
        raise SystemExit(f"{directory} contient déjà un réseau ; choisis un autre dossier")
    candidates = read_candidatures(candidates_path) if candidates_path else None
    if candidates is not None:     # every validator runs on its own server, with its own keys
        n, remote = len(candidates), 0
    if n < 1:
        raise SystemExit("il faut au moins un validateur")
    if not 0 <= remote < n:
        raise SystemExit("il faut garder au moins un validateur sur ce serveur")
    if remote:
        _code_chars(code)   # refused before anything is written
    if chain_id is None:
        chain_id = fresh_number()
    elif not 1 <= chain_id <= NUMBER_MAX:
        raise SystemExit(f"numéro de réseau refusé : {chain_id} (un entier de 1 à {NUMBER_MAX})")
    elif reserved_number(chain_id):
        raise SystemExit(f"le numéro {chain_id} est celui du mainnet REGAM : ce qui serait signé sur ce "
                         "nouveau réseau vaudrait aussi sur le mainnet. Choisis un autre numéro, ou "
                         "laisse la commande en tirer un (sans --chain-id). Rien n'a été créé.")
    os.makedirs(os.path.join(directory, "fonds"), exist_ok=True)
    extra = {k: v for k, v in (("block_time_ms", block_time_ms), ("epoch_blocks", epoch_blocks),
                               ("puzzle_bits", puzzle_bits)) if v is not None}
    # The committee never shrinks below the founding validators.
    params = Params(committee_min=min(n, Params.committee_min), chain_id=chain_id, **extra)
    born = int(time.time() * 1000)
    local = n - remote
    if candidates is not None:
        local = 0
        vkeys = [_PublicKeyOnly(c["validator"]) for c in candidates]
    else:
        vkeys = [KeyPair.generate() for _ in range(local)] + \
                [remote_key(code, born, j + 1) for j in range(remote)]
    faucet, eco, team, reserve = (KeyPair.generate() for _ in range(4))
    deposit, liquid = 10 * params.min_deposit, 10 * UNIT
    million = 1_000_000 * UNIT
    balances = {
        faucet.address: 50 * million,                              # 5 %
        eco.address: 150 * million,                                # 15 %
        team.address: 100 * million,                               # 10 %
        reserve.address: 100 * million - n * (deposit + liquid),   # 10 %, minus the deposits
    }
    labels = {
        faucet.address: "communauté et liquidité",
        eco.address: "fonds écosystème et développement (déblocage linéaire sur 4 ans)",
        team.address: "équipe fondatrice (1 an de blocage, puis 4 ans linéaires)",
        reserve.address: "réserve de sécurité réseau",
    }
    vesting = {eco.address: (0, 4 * YEAR_BLOCKS), team.address: (YEAR_BLOCKS, 5 * YEAR_BLOCKS)}
    for i, kp in enumerate(vkeys):
        balances[kp.address] = liquid
        who = f"validateur {i + 1}" + (f" ({candidates[i]['name']})" if candidates else "")
        labels[kp.address] = f"{who} : frais de fonctionnement (pris sur la réserve)"
    genesis = Genesis(params, born, balances,
                      [(k.public, deposit) for k in vkeys], vesting, labels)
    genesis.build_state()   # refuses a distribution that breaks the rules
    with open(os.path.join(directory, "genesis.json"), "w") as f:
        f.write(genesis.to_json())
    _write_key(os.path.join(directory, "faucet.json"), faucet)
    for name, kp in (("ecosysteme", eco), ("equipe", team), ("reserve", reserve)):
        _write_key(os.path.join(directory, "fonds", f"{name}.json"), kp)
    homes = [os.path.join(directory, f"node{i + 1}") for i in range(local)]
    node_ids = []
    for home in homes:   # network identity of each node, so peers can be pinned to it
        os.makedirs(home, exist_ok=True)
        node_key = load_or_create_node_key(os.path.join(home, "node_key.json"))
        node_ids.append(noise.public_bytes(node_key).hex())
    for i, kp in enumerate(vkeys[:local]):
        home = homes[i]
        _write_key(os.path.join(home, "key.json"), kp)
        config = {
            "listen_host": listen or ("127.0.0.1" if host == "127.0.0.1" else "0.0.0.0"),
            "p2p_port": base_port + 2 * i,
            "rpc_host": "0.0.0.0" if public_status and i == 0 else "127.0.0.1",
            "rpc_port": base_port + 2 * i + 1,
            "rpc_allow_tx": not (public_status and i == 0),
            "peers": [f"{node_ids[j]}@{host}:{base_port + 2 * j}" for j in range(local)
                      if j != i],
            "allowed_peers": [],
        }
        if host != "127.0.0.1":   # reachable from outside: announced to the other nodes
            config["public_addr"] = f"{host}:{base_port + 2 * i}"
        with open(os.path.join(home, "config.json"), "w") as f:
            json.dump(config, f, indent=2)
    number = (f"Numéro de ce réseau : {chain_id}. Il est dans chaque signature : ce qui est signé "
              "ici ne vaut sur aucun autre réseau.")
    if candidates is not None:
        _ceremony_done(directory, genesis, candidates)
        print(number)
        return
    print(f"Réseau créé dans {directory}/ : genesis.json, node1 … node{local}")
    print(number)
    if remote:
        print(f"Validateurs {local + 1} à {n} : laissés au second serveur, qui les lance avec "
              "« regam adopt » et le code")
        print(f"La chaîne démarre quand ils tournent : il faut plus des deux tiers des "
              f"{n * 10} voix pour écrire un bloc")
    print("Répartition du milliard de REGAM (white paper, chapitre 6) :")
    print("  600 000 000  minage et validation, créés bloc après bloc")
    print("  150 000 000  fonds écosystème          fonds/ecosysteme.json")
    print("  100 000 000  équipe fondatrice         fonds/equipe.json")
    print(f"  100 000 000  réserve de sécurité       fonds/reserve.json (dont {n} dépôts "
          f"de {_amount(deposit)})")
    print("   50 000 000  communauté et liquidité   faucet.json")
    print(f"Lancer chaque nœud :  python -m regam node --home {directory}/node1")
    if public_status:
        print(f"Page d'état (nœud 1, lecture seule) : port {base_port + 1}")
        print(f"Envoi de transactions (nœud 2)      : http://127.0.0.1:{base_port + 3}")
    else:
        print(f"RPC du nœud 1      :  http://127.0.0.1:{base_port + 1}")



# ------------------------------------------------------------------ genesis ceremony
# Version 0.9: every validator creates its keys on its own server. Only a public
# "candidature" (validator key, network key, address, signed) leaves the server;
# the genesis is built from these, and no private key ever travels.

CANDIDATE_PREFIX = "regam-candidat:"


def _candidate_message(node_id: bytes, addr: str, name: str) -> bytes:
    return h(b"regam/candidat1", node_id, addr.encode(), name.encode())


def candidate(home: str, host: str | None, p2p_port: int, rpc_port: int, name: str) -> None:
    """Create a validator's keys on this server and print its public candidature."""
    home = os.path.abspath(os.path.expanduser(home))
    key_path = os.path.join(home, "key.json")
    if os.path.exists(key_path):     # already created: print the same candidature again
        with open(os.path.join(home, "config.json")) as f:
            cfg = json.load(f)
        with open(os.path.join(home, "candidature.txt")) as f:
            line = f.read().strip()
        print(f"Clés déjà créées dans {home} (adresse annoncée {cfg.get('public_addr')}).")
    else:
        host = host or _local_ip()
        if not host:
            raise SystemExit("adresse publique introuvable : ajoute --host <adresse de ce serveur>")
        if not (0 < len(name) <= 40 and name.isprintable()):
            raise SystemExit("nom de validateur : 1 à 40 caractères imprimables")
        os.makedirs(home, exist_ok=True)
        kp = KeyPair.generate()
        node_key = load_or_create_node_key(os.path.join(home, "node_key.json"))
        node_id = noise.public_bytes(node_key)
        addr = f"{host}:{p2p_port}"
        data = {"v": 1, "name": name, "validator": kp.public.hex(), "node": node_id.hex(),
                "addr": addr, "sig": kp.sign(_candidate_message(node_id, addr, name)).hex()}
        line = CANDIDATE_PREFIX + base64.urlsafe_b64encode(
            json.dumps(data, separators=(",", ":")).encode()).decode()
        config = {"listen_host": "0.0.0.0", "p2p_port": p2p_port, "rpc_host": "127.0.0.1",
                  "rpc_port": rpc_port, "rpc_allow_tx": True, "peers": [],
                  "allowed_peers": [], "public_addr": addr}
        with open(os.path.join(home, "config.json"), "w") as f:
            json.dump(config, f, indent=2)
        with open(os.path.join(home, "candidature.txt"), "w") as f:
            f.write(line + "\n")
        _write_key(key_path, kp)     # last: its presence means the folder is complete
        print(f"Clés du validateur « {name} » créées dans {home}.")
        print(f"  adresse du validateur : {format_address(kp.address)}")
        print(f"  adresse réseau        : {addr}")
        print("  la clé privée reste sur ce serveur (key.json, lisible par regam seul)")
    print("\nCandidature à envoyer au coordinateur (publique, rien de secret) :\n")
    print(line)


def read_candidature(line: str) -> dict:
    """Decode and check one candidature line: the validator key signed its node key,
    its address and its name, so nobody can attach another server to someone's key."""
    line = line.strip()
    if not line.startswith(CANDIDATE_PREFIX):
        raise ValueError("ce n'est pas une candidature REGAM")
    try:
        data = json.loads(base64.urlsafe_b64decode(line[len(CANDIDATE_PREFIX):]))
        validator, node_id = bytes.fromhex(data["validator"]), bytes.fromhex(data["node"])
        addr, name, sig = str(data["addr"]), str(data["name"]), bytes.fromhex(data["sig"])
        host, _, port = addr.rpartition(":")
        if data.get("v") != 1 or len(validator) != PUB_LEN or len(node_id) != 32 \
                or not host or not 1 <= int(port) <= 65535:
            raise ValueError
    except Exception:
        raise ValueError("candidature illisible : recopie la ligne entière")
    if not verify(validator, _candidate_message(node_id, addr, name), sig):
        raise ValueError(f"candidature « {name} » : signature invalide")
    return {"name": name, "validator": validator, "node": node_id, "addr": addr}


def _fetch_text(url: str) -> str:
    """A candidature or an invitation served by "regam share" on another server."""
    try:
        with urllib.request.urlopen(url, timeout=20, context=_tls()) as resp:
            text = resp.read(4 << 20).decode().strip()
    except (OSError, UnicodeError) as e:
        raise SystemExit(f"impossible de lire {url} : {e}. Sur l'autre serveur, la commande "
                         "de partage tourne-t-elle encore, et son port est-il ouvert ?")
    if text.startswith("{"):           # the /invite answer of a running node
        text = json.loads(text).get("invitation", "")
    return text


def _summary(text: str) -> str:
    """What a shared file holds, in one line the other side can compare."""
    if text.startswith(CANDIDATE_PREFIX):
        c = read_candidature(text)
        return (f"candidature « {c['name']} », validateur "
                f"{format_address(address_from_pub(c['validator']))}")
    return f"empreinte {hashlib.sha256(text.encode()).hexdigest()[:16]}"


def share(path: str, port: int, host: str | None) -> None:
    """Serve one file (a candidature or an invitation) over HTTP until Ctrl+C.
    Nothing in it is secret; what proves it is the summary both sides compare."""
    with open(os.path.expanduser(path)) as f:
        text = f.read().strip()
    summary = _summary(text)
    body = (text + "\n").encode()

    async def handle(reader, writer):
        try:
            await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/plain; charset=utf-8\r\n"
                         b"Content-Length: " + str(len(body)).encode() +
                         b"\r\nConnection: close\r\n\r\n" + body)
            await writer.drain()
            print(time.strftime("%H:%M:%S"), "lu par",
                  writer.get_extra_info("peername")[0], flush=True)
        except Exception:
            pass
        finally:
            writer.close()

    async def serve():
        server = await asyncio.start_server(handle, "0.0.0.0", port)
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, stop.set)
        where = host or _local_ip() or "<IP de ce serveur>"
        print(f"Partage de {path} : {summary}")
        print("Adresse à utiliser sur l'autre machine :\n")
        print(f"http://{where}:{port}\n")
        print("Ctrl+C pour arrêter le partage une fois le fichier lu.", flush=True)
        async with server:
            await stop.wait()

    try:
        asyncio.run(serve())
    except OSError as e:
        raise SystemExit(f"port {port} indisponible : {e}")


def read_candidatures(path: str) -> list[dict]:
    with open(path) as f:
        lines = [l for l in f if l.strip() and not l.lstrip().startswith("#")]
    out = []
    for n, line in enumerate(lines, 1):
        line = line.strip()
        if line.startswith(("http://", "https://")):    # served by "regam share"
            line = _fetch_text(line)
        elif not line.startswith(CANDIDATE_PREFIX) and os.path.isfile(line):
            with open(line) as f:                         # a candidature.txt on this machine
                line = f.read().strip()
        try:
            out.append(read_candidature(line))
        except ValueError as e:
            raise SystemExit(f"{path}, candidature {n} : {e}")
    for field in ("validator", "node", "addr"):
        if len({c[field] for c in out}) != len(out):
            raise SystemExit(f"{path} : deux candidatures ont la même valeur pour « {field} »")
    if not out:
        raise SystemExit(f"{path} ne contient aucune candidature")
    return out


class _PublicKeyOnly:
    """A validator known by its public key only (its private key stays on its server)."""

    def __init__(self, public: bytes) -> None:
        self.public = public
        self.address = address_from_pub(public)


def _ceremony_done(directory: str, genesis: Genesis, candidates: list[dict]) -> None:
    peers = [f"{c['node'].hex()}@{c['addr']}" for c in candidates]
    with open(os.path.join(directory, "genesis.json")) as f:
        text = f.read()
    blob = json.dumps({"genesis": text, "peers": peers}, separators=(",", ":")).encode()
    token = base64.urlsafe_b64encode(zlib.compress(blob, 9)).decode()
    with open(os.path.join(directory, "invitation.txt"), "w") as f:
        f.write(token + "\n")
    print(f"Genèse créée dans {directory}/ avec {len(candidates)} validateurs, chacun sur "
          "son serveur :")
    for i, c in enumerate(candidates, 1):
        print(f"  {i}. {c['name']:<20} {c['addr']:<24} "
              f"{format_address(address_from_pub(c['validator']))}")
    print(f"Empreinte de genesis.json (sha256sum) : {hashlib.sha256(text.encode()).hexdigest()}")
    print("Les fonds (faucet.json, fonds/) sont ici : garde-les hors ligne.")
    print(f"La chaîne démarre quand plus des deux tiers des {len(candidates) * 10} voix tournent.")
    inv = os.path.join(os.path.abspath(directory), "invitation.txt")
    print(f"\nL'invitation est dans {inv} ({len(token)} caractères).")
    print("Pour la donner aux serveurs sans la recopier, ici :\n")
    print(f"python3 -m regam share --file {inv}\n")
    print("puis sur chaque serveur validateur, en root, avec l'adresse affichée :\n")
    print("cd /opt/regam && git pull --ff-only && bash deploy/validator.sh demarrer http://<IP>:26600")


def invite(directory: str, host: str | None, save: bool = False) -> None:
    """Print the commands that let another machine join this network. With `save`,
    the invitation is also left in each node's folder, where its API serves it."""
    host = host or _local_ip()
    if not host:
        raise SystemExit("adresse publique introuvable : ajoute --host <adresse de ce serveur>")
    with open(os.path.join(directory, "genesis.json")) as f:
        genesis = f.read()
    peers, homes, public = [], [], None
    for name in sorted(os.listdir(directory)):
        home = os.path.join(directory, name)
        if not os.path.exists(os.path.join(home, "node_key.json")):
            continue
        with open(os.path.join(home, "config.json")) as f:
            config = json.load(f)
        if config.get("rpc_host") == "0.0.0.0" and public is None:
            public = f"http://{host}:{config['rpc_port']}"     # the node open to the Internet
        node_key = load_or_create_node_key(os.path.join(home, "node_key.json"))
        peers.append(f"{noise.public_bytes(node_key).hex()}@{host}:{config['p2p_port']}")
        homes.append(home)
    if not peers:
        raise SystemExit(f"aucun nœud trouvé dans {directory}")
    try:
        Genesis.from_json(genesis)   # refuse to hand out a broken file
    except GenesisFormatError as e:
        raise SystemExit(_other_version(e, "cette chaîne"))
    blob = json.dumps({"genesis": genesis, "peers": peers}, separators=(",", ":")).encode()
    token = base64.urlsafe_b64encode(zlib.compress(blob, 9)).decode()
    if save:
        for home in homes:
            with open(os.path.join(home, "invitation.txt"), "w") as f:
                f.write(token + "\n")
    print(f"Invitation pour rejoindre le réseau par {host} ({len(peers)} nœuds).\n")
    # The other server first brings its code to this version, then joins.
    if save and public:
        print("Sur un autre serveur, en root :\n")
        print(f"cd /opt/regam && git pull --ff-only && bash deploy/join-server.sh {public}\n")
        return
    print("Sur un autre serveur, en root (une seule ligne, à copier en entier) :\n")
    print(f"cd /opt/regam && git pull --ff-only && bash deploy/join-server.sh {token}\n")
    print("Sur un ordinateur, dans le dossier du code :\n")
    print(f"python3 -m regam join --home ~/regam-node --token {token}")
    print("python3 -m regam node --home ~/regam-node")


def _read_invitation(token: str) -> tuple[str, Genesis, list[str]]:
    """The genesis file, the genesis and the pinned peers an invitation holds."""
    if token.strip().startswith(("http://", "https://")):
        token = _fetch_text(token.strip())
    try:
        data = json.loads(zlib.decompress(base64.urlsafe_b64decode(token.strip())))
        genesis = Genesis.from_json(data["genesis"])
    except GenesisFormatError as e:
        if e.newer:
            raise SystemExit(_other_version(e, "cette invitation"))
        raise SystemExit("cette invitation vient d'une ancienne version de REGAM : mets le code "
                         "à jour sur le serveur du réseau, puis refais-y « regam invite »")
    except Exception:
        raise SystemExit("invitation illisible : recopie la ligne entière, sans coupure")
    try:
        peers = [str(p) for p in data["peers"]]
        for entry in peers:
            pinned, _, addr = entry.rpartition("@")
            if len(bytes.fromhex(pinned)) != 32 or not int(addr.rpartition(":")[2]):
                raise ValueError("bad peer")
    except Exception:
        raise SystemExit("invitation illisible : recopie la ligne entière, sans coupure")
    return data["genesis"], genesis, peers


def join(home: str, token: str, p2p_port: int, rpc_port: int, late: bool = False) -> None:
    """Create the home of an observer node from an invitation. In the folder of a
    candidate, start its validator: a founding one, or with `late` one that enters
    a running network by deposit and mining."""
    home = os.path.abspath(os.path.expanduser(home))
    text, genesis, peers = _read_invitation(token)
    if os.path.exists(os.path.join(home, "key.json")) and \
            os.path.exists(os.path.join(home, "candidature.txt")):
        _join_as_validator(home, text, genesis, peers, late)
        return
    if late:
        raise SystemExit("pas de clé de validateur ici : commence par "
                         "'bash deploy/validator.sh candidature'")
    if os.path.exists(os.path.join(home, "config.json")):
        raise SystemExit(f"{home} contient déjà un nœud ; choisis un autre dossier")
    os.makedirs(home, exist_ok=True)
    with open(os.path.join(home, "genesis.json"), "w") as f:
        f.write(text)
    load_or_create_node_key(os.path.join(home, "node_key.json"))
    config = {"listen_host": "127.0.0.1", "p2p_port": p2p_port, "rpc_host": "127.0.0.1",
              "rpc_port": rpc_port, "rpc_allow_tx": True, "peers": peers, "allowed_peers": []}
    with open(os.path.join(home, "config.json"), "w") as f:
        json.dump(config, f, indent=2)
    print(f"Nœud observateur créé dans {home} (réseau {genesis.params.chain_id}, "
          f"{len(peers)} pairs épinglés).")
    print(f"Lancer   : python3 -m regam node --home {home}")
    print(f"Vérifier : python3 -m regam status --rpc http://127.0.0.1:{rpc_port}")


def _join_as_validator(home: str, text: str, genesis: Genesis, peers: list[str],
                       late: bool = False) -> None:
    """A server that sent its candidature receives the genesis: its validator starts
    with the key it created itself. With `late`, the key is not in the genesis: the
    node follows the running chain and enters the committee once its deposit is
    locked and its ticket mined (it mines by itself)."""
    kp = _load_key(os.path.join(home, "key.json"))
    founding = kp.public in [pub for pub, _ in genesis.validators]
    if not founding and not late:
        raise SystemExit("la clé de ce serveur n'est pas dans cette genèse : vérifie que sa "
                         "candidature a bien été ajoutée avant la création du réseau, ou, "
                         "pour entrer dans un réseau déjà lancé : "
                         "bash deploy/validator.sh rejoindre <invitation>")
    genesis_path = os.path.join(home, "genesis.json")
    if os.path.exists(genesis_path):
        with open(genesis_path) as f:
            if json.load(f) != json.loads(text):
                raise SystemExit(f"{home} suit déjà un autre réseau")
    node_id = load_or_create_node_key(os.path.join(home, "node_key.json"))
    mine = noise.public_bytes(node_id).hex()
    with open(os.path.join(home, "config.json")) as f:
        config = json.load(f)
    config["peers"] = [p for p in peers if not p.startswith(mine + "@")]
    with open(genesis_path, "w") as f:
        f.write(text)
    with open(os.path.join(home, "config.json"), "w") as f:
        json.dump(config, f, indent=2)
    if founding:
        print(f"Validateur prêt dans {home} (réseau {genesis.params.chain_id}, "
              f"{len(config['peers'])} autres validateurs épinglés).")
    else:
        p = genesis.params
        print(f"Nouveau validateur prêt dans {home} (réseau {p.chain_id}, "
              f"{len(config['peers'])} pairs épinglés).")
        print(f"  adresse du validateur : {format_address(kp.address)}")
        print(f"  il entre au comité après un dépôt d'au moins {_amount(p.min_deposit)} "
              f"(une voix par tranche de {_amount(p.min_deposit)}), puis le ticket de "
              "minage, qu'il envoie lui-même, et la fin de l'époque en cours")
    print(f"Lancer : python3 -m regam node --home {home}")


def gateway(source: str, home: str, p2p_port: int, rpc_port: int) -> None:
    """Create, next to a node of this server, the public gateway: an observer that
    accepts signed transactions from anyone (behind Caddy) and passes them to the
    network. It holds no key; it follows the chain through the local node first."""
    source, home = (os.path.abspath(os.path.expanduser(d)) for d in (source, home))
    if os.path.exists(os.path.join(home, "config.json")):
        raise SystemExit(f"{home} contient déjà un nœud")
    genesis_path = os.path.join(source, "genesis.json")
    if not os.path.exists(genesis_path):     # a local network keeps it next to the nodes
        genesis_path = os.path.join(os.path.dirname(source), "genesis.json")
    try:
        with open(genesis_path) as f:
            text = f.read()
        with open(os.path.join(source, "config.json")) as f:
            cfg = json.load(f)
    except FileNotFoundError:
        raise SystemExit(f"aucun nœud REGAM dans {source}")
    Genesis.from_json(text)
    local = noise.public_bytes(load_or_create_node_key(os.path.join(source, "node_key.json")))
    peers = [f"{local.hex()}@127.0.0.1:{cfg['p2p_port']}"] + list(cfg.get("peers", []))
    os.makedirs(home, exist_ok=True)
    with open(os.path.join(home, "genesis.json"), "w") as f:
        f.write(text)
    load_or_create_node_key(os.path.join(home, "node_key.json"))
    config = {"listen_host": "127.0.0.1", "p2p_port": p2p_port, "rpc_host": "127.0.0.1",
              "rpc_port": rpc_port, "rpc_allow_tx": True, "public_gateway": True,
              "mine": False, "peers": peers, "allowed_peers": []}
    with open(os.path.join(home, "config.json"), "w") as f:
        json.dump(config, f, indent=2)
    print(f"Passerelle publique créée dans {home} : API sur 127.0.0.1:{rpc_port}, "
          f"{len(peers)} pairs (dont le nœud local).")


def _busy_ports(ports, host: str = "127.0.0.1") -> list[int]:
    busy = []
    for port in ports:
        with socket.socket() as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)   # only a live listener blocks
            try:
                s.bind((host, port))
            except OSError:
                busy.append(port)
    return busy


def adopt(directory: str, token: str, code: str, base_port: int, check: bool = False) -> None:
    """Second server: create the validators the first server left to it.

    Their keys are derived from the code on both sides, so only the invitation,
    which holds nothing secret, crosses the network. The nodes keep the number
    they have in the genesis (node3, node4 …) and connect by themselves to the
    first server: no port has to be opened here."""
    directory = os.path.abspath(os.path.expanduser(directory))
    text, genesis, peers = _read_invitation(token)
    wanted = [pub for pub, _ in genesis.validators]
    mine: dict[int, KeyPair] = {}
    for j in range(1, len(wanted) + 1):
        kp = remote_key(code, genesis.timestamp_ms, j)
        if kp.public not in wanted:
            break
        mine[wanted.index(kp.public) + 1] = kp
    if not mine:
        raise SystemExit("code refusé : il ne correspond à aucun validateur de ce réseau. "
                         "Recopie le code donné à la création du réseau ; si le réseau a été "
                         "recréé depuis, c'est le code de cette dernière création qu'il faut")
    names = " et ".join(str(i) for i in sorted(mine))
    if check:     # the code goes with this network: nothing is written
        print(f"code reconnu : validateurs {names} sur {len(wanted)}")
        return
    genesis_path = os.path.join(directory, "genesis.json")
    if os.path.exists(genesis_path):
        with open(genesis_path) as f:
            if json.load(f) != json.loads(text):
                raise SystemExit(f"{directory} contient un autre réseau")

        def in_place(i: int) -> bool:
            path = os.path.join(directory, f"node{i}", "key.json")
            return os.path.exists(path) and _load_key(path).public == mine[i].public

        if all(in_place(i) for i in mine):
            print(f"Validateurs {names} : déjà en place dans {directory}")
            return
        raise SystemExit("ce serveur fait déjà tourner les autres validateurs de ce réseau : "
                         "cette commande est à lancer sur le second serveur")
    ports = {i: base_port + 2 * (i - 1) for i in mine}
    busy = _busy_ports([p for port in ports.values() for p in (port, port + 1)])
    if busy:
        raise SystemExit("ports occupés : " + " ".join(map(str, busy)) + ". Choisis une autre "
                         "base avec --base-port (avec le script : REGAM_BASE_PORT=27600 devant "
                         "« bash »)")
    homes = {i: os.path.join(directory, f"node{i}") for i in mine}
    node_ids = {}
    for i, home in homes.items():
        os.makedirs(home, exist_ok=True)
        node_key = load_or_create_node_key(os.path.join(home, "node_key.json"))
        node_ids[i] = noise.public_bytes(node_key).hex()
    with open(genesis_path, "w") as f:
        f.write(text)
    for i, kp in mine.items():
        _write_key(os.path.join(homes[i], "key.json"), kp)
        config = {
            "listen_host": "127.0.0.1", "p2p_port": ports[i],
            "rpc_host": "127.0.0.1", "rpc_port": ports[i] + 1, "rpc_allow_tx": True,
            "peers": peers + [f"{node_ids[j]}@127.0.0.1:{ports[j]}" for j in mine if j != i],
            "allowed_peers": [],
        }
        with open(os.path.join(homes[i], "config.json"), "w") as f:
            json.dump(config, f, indent=2)
    print(f"Validateurs {names} créés dans {directory} (réseau {genesis.params.chain_id}, "
          f"{len(wanted)} validateurs en tout, {len(peers)} nœuds du premier serveur épinglés).")


def run_node(home: str, genesis_path: str | None) -> None:
    home = os.path.abspath(home)
    with open(os.path.join(home, "config.json")) as f:
        cfg = json.load(f)
    if genesis_path is None:   # in the node's own folder, else next to it
        genesis_path = os.path.join(home, "genesis.json")
        if not os.path.exists(genesis_path):
            genesis_path = os.path.join(os.path.dirname(home), "genesis.json")
    with open(genesis_path) as f:
        try:
            genesis = Genesis.from_json(f.read())
        except GenesisFormatError as e:
            raise SystemExit(_other_version(e, "cette chaîne"))
    if genesis.params.shard_count != 1:
        raise SystemExit("cette version ne fait tourner plusieurs shards que dans le simulateur "
                         "local (regam shards) : un nœud réel demande une chaîne à un seul shard")
    key_path = os.path.join(home, "key.json")
    key = _load_key(key_path) if os.path.exists(key_path) else None
    peers = []
    for entry in cfg.get("peers", []):   # "nodekey@host:port" (pinned) or "host:port"
        pinned, _, addr = entry.rpartition("@")
        host, _, port = addr.rpartition(":")
        peers.append((host, int(port), bytes.fromhex(pinned) if pinned else None))
    allowed = [bytes.fromhex(k) for k in cfg.get("allowed_peers", [])] or None
    # Post-quantum proof of the peers' identity (pqauth.py): what to do with a peer that
    # shows none, and the fingerprints the operator wrote down himself.
    pq_auth = cfg.get("pq_auth", pqauth.LEARN)
    if pq_auth not in pqauth.MODES:
        raise SystemExit(f"config.json : pq_auth vaut {pq_auth!r} ; valeurs possibles : "
                         + ", ".join(pqauth.MODES))
    try:
        pq_pins = pqauth.parse_pins(cfg.get("pq_pins"))
    except ValueError as e:
        raise SystemExit(f"config.json : {e}")
    public_addr = None
    if cfg.get("public_addr"):      # "host:port" other servers can dial; announced to the network
        pub_host, _, pub_port = cfg["public_addr"].rpartition(":")
        public_addr = (pub_host.strip("[]"), int(pub_port))
    block_time = genesis.params.block_time_ms / 1000
    timing = Timing(block_interval=block_time, propose=max(2.0, 2 * block_time))

    def log(msg: str) -> None:
        print(time.strftime("%H:%M:%S"), msg, flush=True)

    async def serve() -> None:
        started = time.monotonic()
        svc = NodeService(genesis, key, home=home, host=cfg.get("listen_host", "127.0.0.1"),
                          p2p_port=cfg["p2p_port"], rpc_port=cfg["rpc_port"],
                          rpc_host=cfg.get("rpc_host", "127.0.0.1"), peers=peers,
                          timing=timing, log=log, allowed_peers=allowed,
                          rpc_allow_tx=cfg.get("rpc_allow_tx", True),
                          mine=cfg.get("mine", True), public_addr=public_addr,
                          target_peers=int(cfg.get("target_peers", 8)),
                          discover=cfg.get("discover", True),
                          public_gateway=cfg.get("public_gateway", False),
                          faucet=cfg.get("faucet"), pq_auth=pq_auth, pq_pins=pq_pins)
        chain = svc.node.chain
        if chain.resumed_at:
            log(f"reprise rapide : état repris au bloc {chain.resumed_at}, "
                f"{chain.height - chain.resumed_at} bloc(s) relu(s) en {time.monotonic() - started:.1f} s")
        else:
            log((chain.resume_note + " ; " if chain.resume_note else "")
                + f"chaîne relue depuis la genèse : {chain.height} bloc(s) en {time.monotonic() - started:.1f} s")
        await svc.start()
        role = "validateur" if svc.node.is_validator else "observateur"
        log(f"nœud démarré ({role}) hauteur={svc.node.chain.height} "
            f"p2p={svc.p2p.port} (chiffré) rpc=http://{svc.rpc.host}:{svc.rpc.port}")
        log(f"identité réseau : {svc.node_id.hex()}")
        log(f"clé post-quantique du nœud : empreinte {svc.pq_id.hex()} (pq_auth : {pq_auth})")
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, stop.set)
        await stop.wait()
        await svc.stop()
        log("nœud arrêté proprement")

    try:
        asyncio.run(serve())
    except pqauth.FileError as e:      # a damaged file of the folder: one clear line, no start
        raise SystemExit(f"le nœud ne démarre pas : {e}")


def _pq_committee(cfg: dict) -> set[bytes] | None:
    """The addresses of the committee, asked to this server's own node. None when it does
    not answer (stopped): the cards are then checked without that."""
    url = f"http://127.0.0.1:{cfg.get('rpc_port', 0)}/validators"
    try:
        with urllib.request.urlopen(url, timeout=3) as resp:
            return {parse_address(v["address"]) for v in json.loads(resp.read())["validators"]}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _pq_genesis_hash(home: str) -> bytes:
    """The network this folder belongs to: what a signed card is bound to."""
    for folder in (home, os.path.dirname(home)):
        raw = pqauth.read_small(os.path.join(folder, "genesis.json"))
        if raw is not None:
            try:
                genesis = Genesis.from_json(raw.decode())
            except (GenesisFormatError, ValueError) as e:
                raise SystemExit(f"genesis.json illisible : {e}")
            return genesis.header(genesis.build_state(0)).hash
    raise SystemExit(f"genesis.json introuvable dans {home} ni à côté : une fiche signée vaut pour un réseau")


def _pq_origin(pins: "pqauth.Pins", node_key: bytes) -> str:
    return {"config": "écrite dans config.json", "fixed": "fixée par fiche",
            "learned": "apprise à la première connexion"}[pins.origin(node_key)]


def pq_cmd(home: str, mode: str | None = None, forget: str | None = None, card: bool = False,
           short: bool = False, cards: str | None = None, check: bool = False, fix: bool = False,
           rotation: bool = False, new_key: bool = False, unsigned: bool = False) -> None:
    """The post-quantum proof of identity of a node (pqauth.py), for its operator.

    Alone: its own fingerprint, its mode, and what it keeps of its configured peers.
    `card`: prints its identity card, signed by its validator key when it has one.
    `check`, `fix`: compares the cards of a file (`cards`: its text) with what this node
    keeps, or keeps them as fixed; `rotation`: a node of the file changed its key. A card
    counts only when a member of the committee signed it, each member for one node; the
    committee is asked to this server's own node. `unsigned`: the operator takes the
    other cards too, on the word of the channel the file came through.
    `mode`: writes pq_auth in config.json (the node reads it when it starts).
    `forget` (a node key): removes what this node keeps of that node.
    `new_key`: gives this node a new ML-DSA key (the old file is kept aside).

    Launched as root on a folder that belongs to the node's user, it first becomes that
    user (pqauth.drop_privileges): nothing in the folder is read or written as root."""
    home = os.path.abspath(home)
    try:
        pqauth.drop_privileges(home)
        raw = pqauth.read_small(os.path.join(home, "config.json"))
        if raw is None:
            raise SystemExit(f"aucun nœud dans {home} (config.json absent)")
        cfg = json.loads(raw)
        pins = pqauth.Pins(os.path.join(home, "pq_pins.json"), pqauth.parse_pins(cfg.get("pq_pins")), wait=5.0)
        key_raw = pqauth.read_small(os.path.join(home, "node_pq_key.json"))
        node_raw = pqauth.read_small(os.path.join(home, "node_key.json"))
        own_pin = pqauth.fingerprint(bytes.fromhex(json.loads(key_raw)["public_key"])) if key_raw else None
        own_key = bytes.fromhex(json.loads(node_raw)["public_key"]) if node_raw else None
    except (ValueError, KeyError, TypeError, OSError) as e:      # FileError is a ValueError
        raise SystemExit(str(e) if isinstance(e, pqauth.FileError) else f"dossier {home} illisible : {e!r}")
    cfg_path = os.path.join(home, "config.json")
    current = cfg.get("pq_auth", pqauth.LEARN)
    configured = []                                   # (node key or None, address) of the peers of config.json
    for entry in cfg.get("peers", []):
        node_key, _, addr = entry.rpartition("@")
        configured.append((bytes.fromhex(node_key) if node_key else None, addr))

    if new_key:
        path = os.path.join(home, "node_pq_key.json")
        try:
            if own_pin is not None:
                aside = f"{path}.remplacee-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}"
                os.rename(path, aside)
                print(f"ancienne clé mise de côté : {aside}")
            fresh = KeyPair.generate()
            pqauth.write_key(path, fresh)
        except OSError as e:
            raise SystemExit(f"{path} : {e}. La clé n'a pas été changée.")
        print(f"nouvelle clé post-quantique de ce nœud : empreinte {pqauth.fingerprint(fresh.public).hex()}")
        print("1. Relance ce nœud : il prend sa nouvelle clé au démarrage. 2. Sauvegarde node_pq_key.json. "
              "3. Donne sa nouvelle fiche (regam pq --fiche) aux autres nœuds : regam pq --fixer <fichier> "
              "--rotation. Tant que ce n'est pas fait, ils le refusent.")
        return

    if forget is not None:
        try:
            node_key = bytes.fromhex(forget)
        except ValueError:
            node_key = b""
        if len(node_key) != 32:
            raise SystemExit("--oublier attend la clé de nœud du pair : 64 caractères hexadécimaux "
                             "(ce qui précède @ dans « peers »)")
        if node_key in pins.config:
            raise SystemExit("l'empreinte de ce pair est écrite dans config.json (pq_pins) : retire-la là, "
                             "puis relance le nœud. Rien n'a été modifié.")
        try:
            where = pins.forget(node_key)
        except (OSError, ValueError) as e:
            raise SystemExit(f"pq_pins.json : {e}. Rien n'a été modifié.")
        if where is None:
            print(f"aucune clé post-quantique retenue pour le pair {forget[:16]}… : rien n'a été modifié")
        else:
            print(f"pair {forget[:16]}… : sa clé post-quantique est oubliée (elle était "
                  f"{'fixée par fiche' if where == 'fixed' else 'apprise'}). Ce nœud retiendra celle qu'il "
                  "montrera à sa prochaine connexion (pas besoin de le relancer). Pour ne pas dépendre de "
                  "cette première rencontre : regam pq --fixer avec sa fiche.")
        return

    if card:
        if own_pin is None or own_key is None:
            raise SystemExit("ce nœud n'a pas encore de clé post-quantique : elle est créée à son premier "
                             "démarrage avec cette version")
        validator = None
        if not short and os.path.exists(os.path.join(home, "key.json")):
            validator = _load_key(os.path.join(home, "key.json"))
        genesis_hash = _pq_genesis_hash(home) if validator is not None else None
        print(pqauth.make_card(own_key, own_pin, genesis_hash, validator))
        print("fiche " + (f"signée par le validateur {format_address(validator.address)}" if validator is not None
                          else "sans signature (ce nœud n'a pas de clé de validateur, ou --courte)"),
              file=sys.stderr)
        return

    if check or fix:
        genesis_hash = _pq_genesis_hash(home)
        try:
            listed = pqauth.parse_cards(cards or "", genesis_hash)
        except ValueError as e:
            raise SystemExit(f"fichier de fiches refusé : {e}. Rien n'a été modifié.")
        if not listed:
            raise SystemExit("aucune fiche dans ce fichier. Rien n'a été modifié.")
        committee = _pq_committee(cfg)
        outsiders = [c for c in listed if c.signer is not None and committee is not None
                     and c.address not in committee]
        others = [c for c in listed if c.node_key != own_key]
        mine = next((c for c in listed if c.node_key == own_key), None)
        # One validator, one node: a key that signs the cards of two nodes vouches for a
        # node that is not its own.
        by_signer: dict[bytes, list] = {}
        for c in listed:
            if c.signer is not None:
                by_signer.setdefault(c.signer, []).append(c)
        doubles = [c for same in by_signer.values() if len(same) > 1 for c in same]

        def proven(c) -> bool:
            """Signed by a member of the committee, which signs for this node only."""
            return (c.signer is not None and committee is not None and c.address in committee
                    and c not in doubles)

        weak = [c for c in others if not proven(c) and c not in outsiders and c not in doubles]
        bare = [c for c in weak if c.signer is None]
        why_weak = " ; ".join(
            ([f"{len(bare)} fiche(s) sans signature"] if bare else [])
            + (["le nœud de ce serveur ne répond pas : impossible de savoir si les signataires siègent "
                "au comité (démarre-le, puis relance)"] if len(weak) > len(bare) else []))

        def signed_by(c) -> str:
            if c.signer is None:
                return "fiche sans signature"
            seat = ("comité non consulté (nœud arrêté)" if committee is None else
                    "membre du comité" if c.address in committee else "PAS MEMBRE DU COMITÉ")
            return f"fiche signée par {format_address(c.address)} ({seat})"

        def same_signer() -> str:
            return ", ".join(c.node_key.hex()[:16] + "…" for c in doubles)

        if fix:
            if doubles:
                raise SystemExit("refusé : une même clé de validateur signe les fiches de plusieurs nœuds ("
                                 + same_signer() + "). Un validateur ne signe que la fiche de son propre "
                                 "nœud. Rien n'a été modifié.")
            if outsiders:
                raise SystemExit("refusé : fiche signée par une clé qui n'est pas au comité, pour le nœud "
                                 + ", ".join(c.node_key.hex()[:16] + "…" for c in outsiders)
                                 + ". Rien n'a été modifié.")
            if not others:
                raise SystemExit("ce fichier ne contient que la fiche de ce nœud. Rien n'a été modifié.")
            if weak and not unsigned:
                raise SystemExit(f"refusé : {why_weak}. Une empreinte n'est fixée que d'après une fiche signée "
                                 "par un membre du comité. Pour des nœuds qui ne sont pas validateurs, et "
                                 "seulement si ce fichier t'est parvenu par un canal sûr : ajoute "
                                 "--sans-signature. Rien n'a été modifié.")
            try:
                changed = pins.fix({c.node_key: c.pin for c in others}, rotation)
            except pqauth.RotationNeeded as e:
                raise SystemExit(
                    "refusé : ce nœud retient déjà une AUTRE empreinte pour "
                    + ", ".join(k.hex()[:16] + "…" for k in e.node_keys)
                    + ". Si ce nœud a vraiment changé de clé (rotation, clé perdue), relance avec "
                    "--rotation. Sinon, ne fais rien : cette fiche n'est pas la sienne. Rien n'a été modifié.")
            except (OSError, ValueError) as e:
                raise SystemExit(f"pq_pins.json : {e}. Rien n'a été modifié.")
            for c in others:
                state = "fixée" if c.node_key in changed else "déjà fixée, inchangée"
                beaten = c.node_key in pins.config and pins.config[c.node_key] != c.pin
                print(f"nœud {c.node_key.hex()[:16]}… : empreinte {c.pin.hex()} {state} ; {signed_by(c)}"
                      + (" ; ATTENTION : config.json (pq_pins) dit autre chose et l'emporte" if beaten else ""))
            print(f"{len(changed)} empreinte(s) fixée(s) dans pq_pins.json. Le nœud en tient compte à la "
                  "prochaine connexion, sans être relancé.")
            if weak:
                print(f"ATTENTION : {len(weak)} de ces fiches ne sont garanties par aucune signature vérifiée "
                      "d'un membre du comité. Elles valent ce que vaut le canal par lequel ce fichier est arrivé.")
            return

        good = 0
        for c in others:
            kept = pins.get(c.node_key)
            if kept is None:
                verdict = "PAS ENCORE VUE  "
            elif kept == c.pin:
                verdict, good = "IDENTIQUE       ", good + 1
            else:
                verdict = "DIFFÉRENTE      "
            detail = "" if kept is None else f" ; ce nœud retient {kept.hex()[:16]}… ({_pq_origin(pins, c.node_key)})"
            print(f"{verdict}nœud {c.node_key.hex()[:16]}… empreinte {c.pin.hex()[:16]}…{detail} ; {signed_by(c)}")
        absent = [k for k, _ in configured if k is not None and k not in {c.node_key for c in listed}]
        for k in absent:
            print(f"ABSENT DU FICHIER pair configuré {k.hex()[:16]}…")
        own_wrong = False                    # this node's own card: its fingerprint, and who signed it
        if mine is None:
            print("la fiche de ce nœud n'est pas dans le fichier")
        elif mine.pin != own_pin:
            own_wrong = True
            print(f"ERREUR : le fichier donne pour CE nœud l'empreinte {mine.pin.hex()[:16]}…, la sienne est "
                  f"{own_pin.hex()[:16] + '…' if own_pin else 'absente'}")
        else:
            validator_key = pqauth.read_small(os.path.join(home, "key.json"))
            try:
                validator = parse_address(json.loads(validator_key)["address"]) if validator_key else None
            except (ValueError, KeyError, TypeError):
                validator = None
            if mine.signer is not None and validator is not None and mine.address != validator:
                own_wrong = True
                print("ERREUR : la fiche de CE nœud dans le fichier est signée par une autre clé que celle de "
                      f"ce validateur ; {signed_by(mine)}")
            else:
                print(f"la fiche de ce nœud dans le fichier est la bonne ; {signed_by(mine)}")
        for c in outsiders:
            print(f"ERREUR : la fiche du nœud {c.node_key.hex()[:16]}… est signée par une clé qui n'est pas au comité")
        if doubles:
            print("ERREUR : une même clé de validateur signe les fiches de plusieurs nœuds (" + same_signer()
                  + "). Un validateur ne signe que la fiche de son propre nœud")
        sure = sum(1 for c in others if proven(c) and pins.get(c.node_key) == c.pin)
        print(f"associations vérifiées : {good} sur {len(others)}, dont {sure} garantie(s) par la signature "
              "d'un membre du comité")
        if weak:
            print(("ATTENTION" if unsigned else "ERREUR") + f" : {why_weak}. Ces fiches valent ce que vaut le "
                  "canal par lequel ce fichier est arrivé" + ("" if unsigned else
                                                              " (pour les accepter telles quelles : --sans-signature)"))
        if (good != len(others) or absent or outsiders or doubles or own_wrong or (weak and not unsigned)):
            raise SystemExit(1)
        return

    print("clé post-quantique de ce nœud : empreinte "
          + (own_pin.hex() if own_pin is not None else
             "pas encore créée (elle l'est au premier démarrage du nœud avec cette version)"))
    print(f"pq_auth : {current}")
    known = missing = unchecked = 0
    for node_key, addr in configured:
        if node_key is None:
            print(f"pair {addr} : sans clé de nœud dans config.json, rien n'est retenu pour lui")
            continue
        pin = pins.get(node_key)
        known, missing = known + (pin is not None), missing + (pin is None)
        unchecked += pins.origin(node_key) == "learned"
        print(f"pair {node_key.hex()[:16]}… ({addr}) : " + (
            f"clé post-quantique connue, empreinte {pin.hex()} ({_pq_origin(pins, node_key)})"
            if pin is not None else "pas encore de clé post-quantique connue"))
        if node_key in pins.config and pins.fixed.get(node_key, pins.config[node_key]) != pins.config[node_key]:
            print("  attention : config.json (pq_pins) et pq_pins.json ne disent pas la même chose pour ce "
                  "pair ; config.json l'emporte")
    everything = set(pins.config) | set(pins.fixed) | set(pins.learned)
    others = len(everything - {k for k, _ in configured})
    print(f"pairs configurés : {known} connu(s), {missing} pas encore ; autres nœuds retenus : {others}")
    if unchecked:
        print(f"{unchecked} empreinte(s) apprise(s) à la première connexion, pas encore vérifiée(s) par fiche "
              "(regam pq --verifier, puis --fixer)")
    if mode is None:
        return
    if mode != pqauth.LEARN and missing:
        raise SystemExit(f"refusé : {missing} pair(s) configuré(s) n'ont pas encore montré de clé post-quantique. "
                         "Avec pq_auth : " + mode + ", ce nœud "
                         + ("les refuserait" if mode == pqauth.REQUIRED else "ne serait pas protégé pour eux")
                         + ". Mets d'abord ces nœuds à jour, laisse-les se connecter, puis relance. "
                         "Rien n'a été modifié.")
    if mode == current:
        print(f"pq_auth vaut déjà {mode} : rien n'a été modifié")
        return
    cfg["pq_auth"] = mode
    try:
        pqauth.write_atomic(cfg_path, (json.dumps(cfg, indent=2) + "\n").encode())
    except (OSError, ValueError) as e:
        raise SystemExit(f"config.json : {e}. Rien n'a été modifié.")
    print(f"pq_auth : {current} -> {mode}, écrit dans {cfg_path}. Relance le nœud pour qu'il le lise.")


def _submit(rpc: str, tx: Transaction) -> str:
    return _rpc(rpc, "/tx", {"tx": tx.encode().hex()})["hash"]


def _create_fee(rpc: str) -> int:
    """The creation fee the network applies to its next block."""
    return int(_rpc(rpc, "/status")["create_fee"])


def _account_and_fee(rpc: str, kp: KeyPair) -> tuple[dict, int, int]:
    status = _rpc(rpc, "/status")
    account = _rpc(rpc, f"/account/{format_address(kp.address)}")
    # Accept up to twice the fee in force, so a small surcharge does not block the transaction.
    return account, 2 * int(status["base_fee"]), status["chain_id"]


def send(rpc: str, key_path: str, to: str, amount: str) -> None:
    kp = _load_key(key_path)
    value = _parse_amount(amount)
    try:
        dest = parse_address(to)
    except ValueError as e:
        raise SystemExit(f"adresse du destinataire refusée : {_fr(e)}")
    account, fee, chain_id = _account_and_fee(rpc, kp)
    tx = transfer(kp, dest, value, account["pending_nonce"], fee, chain_id)
    print(f"envoyé : {_amount(value)} → {to}\ntransaction {_submit(rpc, tx)}")


def _token_units(text: str, decimals: int) -> int:
    """"1 000" or "12,5" of a token with `decimals` decimals -> its smallest units."""
    try:
        value = Decimal(text.replace(" ", "").replace(",", ".")) * 10 ** decimals
    except InvalidOperation:
        raise SystemExit(f"quantité illisible : {text!r} (exemples : 1000 ou 12,5)")
    if value <= 0 or value != value.to_integral_value() or value >= 1 << 64:
        raise SystemExit(f"quantité refusée : {text!r} (positive, {decimals} décimales au plus)")
    return int(value)


def _token_amount(units: int, decimals: int, symbol: str) -> str:
    whole, frac = divmod(units, 10 ** decimals)
    text = f"{whole:,}".replace(",", " ")
    if frac:
        text += "," + f"{frac:0{decimals}d}".rstrip("0")
    return f"{text} {symbol}"


def token_create_cmd(rpc: str, key_path: str, symbol: str, name: str, supply: str,
                     decimals: int, is_open: bool = False) -> None:
    kp = _load_key(key_path)
    units = _token_units(supply, decimals)
    account, fee, chain_id = _account_and_fee(rpc, kp)
    created = _create_fee(rpc)
    nonce = account["pending_nonce"]
    try:
        tx = token_create(kp, units, decimals, symbol.upper(), name, nonce, fee, chain_id, is_open)
    except (TokenError, ValueError) as e:
        raise SystemExit(f"jeton refusé : {_fr(e)}")
    tx_hash = _submit(rpc, tx)
    print(f"jeton créé : {_token_amount(units, decimals, symbol.upper())} ({name})\n"
          f"émission : {_issue(is_open)}\n"
          f"frais de création : {_amount(created)}, détruits\n"
          f"identifiant du jeton : {token_id(kp.address, nonce).hex()}\ntransaction {tx_hash}")


def token_send_cmd(rpc: str, key_path: str, token: str, to: str, amount: str) -> None:
    kp = _load_key(key_path)
    info = _rpc(rpc, f"/token/{token}")
    try:
        dest = parse_address(to)
    except ValueError as e:
        raise SystemExit(f"adresse du destinataire refusée : {_fr(e)}")
    units = _token_units(amount, info["decimals"])
    account, fee, chain_id = _account_and_fee(rpc, kp)
    tx = token_transfer(kp, bytes.fromhex(info["id"]), dest, units, account["pending_nonce"],
                        fee, chain_id)
    print(f"envoyé : {_token_amount(units, info['decimals'], info['symbol'])} → {to}\n"
          f"transaction {_submit(rpc, tx)}")


def _issue(is_open: bool) -> str:
    return ("ouverte (le créateur peut en émettre, jusqu'à ce qu'il la ferme)" if is_open
            else "fermée (quantité fixe)")


def token_mint_cmd(rpc: str, key_path: str, token: str, to: str | None, amount: str) -> None:
    kp = _load_key(key_path)
    info = _rpc(rpc, f"/token/{token}")
    try:
        dest = parse_address(to) if to else kp.address
    except ValueError as e:
        raise SystemExit(f"adresse du destinataire refusée : {_fr(e)}")
    units = _token_units(amount, info["decimals"])
    account, fee, chain_id = _account_and_fee(rpc, kp)
    tx = token_mint(kp, bytes.fromhex(info["id"]), dest, units, account["pending_nonce"],
                    fee, chain_id)
    tx_hash = _submit(rpc, tx)
    print(f"émis : {_token_amount(units, info['decimals'], info['symbol'])} → "
          f"{to or format_address(kp.address)}\ntransaction {tx_hash}")


def token_burn_cmd(rpc: str, key_path: str, token: str, amount: str) -> None:
    kp = _load_key(key_path)
    info = _rpc(rpc, f"/token/{token}")
    units = _token_units(amount, info["decimals"])
    account, fee, chain_id = _account_and_fee(rpc, kp)
    tx = token_burn(kp, bytes.fromhex(info["id"]), units, account["pending_nonce"], fee, chain_id)
    tx_hash = _submit(rpc, tx)
    print(f"détruit : {_token_amount(units, info['decimals'], info['symbol'])}, pour toujours\n"
          f"transaction {tx_hash}")


def token_close_cmd(rpc: str, key_path: str, token: str) -> None:
    kp = _load_key(key_path)
    info = _rpc(rpc, f"/token/{token}")
    account, fee, chain_id = _account_and_fee(rpc, kp)
    tx = token_close(kp, bytes.fromhex(info["id"]), account["pending_nonce"], fee, chain_id)
    tx_hash = _submit(rpc, tx)
    print(f"émission du jeton {info['symbol']} fermée : sa quantité ne pourra plus augmenter. "
          f"C'est définitif.\ntransaction {tx_hash}")


def _digest(text: str | None, file: str | None) -> bytes:
    """The 32 bytes a piece carries: given in hex, or the SHA-256 of a file."""
    if file:
        sha = hashlib.sha256()
        with open(file, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                sha.update(chunk)
        return sha.digest()
    if not text:
        return bytes(32)
    try:
        raw = bytes.fromhex(text)
    except ValueError:
        raw = b""
    if len(raw) != 32:
        raise SystemExit("empreinte refusée : 64 caractères hexadécimaux attendus")
    return raw


def collection_create_cmd(rpc: str, key_path: str, symbol: str, name: str) -> None:
    kp = _load_key(key_path)
    account, fee, chain_id = _account_and_fee(rpc, kp)
    created = _create_fee(rpc)
    nonce = account["pending_nonce"]
    try:
        tx = collection_create(kp, symbol.upper(), name, nonce, fee, chain_id)
    except (NftError, ValueError) as e:
        raise SystemExit(f"collection refusée : {_fr(e)}")
    tx_hash = _submit(rpc, tx)
    print(f"collection créée : {symbol.upper()} ({name})\n"
          f"frais de création : {_amount(created)}, détruits\n"
          f"identifiant de la collection : {collection_id(kp.address, nonce).hex()}\n"
          f"transaction {tx_hash}")


def nft_mint_cmd(rpc: str, key_path: str, collection: str, to: str | None, label: str,
                 digest: str | None, file: str | None) -> None:
    kp = _load_key(key_path)
    info = _rpc(rpc, f"/collection/{collection}")
    try:
        dest = parse_address(to) if to else kp.address
    except ValueError as e:
        raise SystemExit(f"adresse du destinataire refusée : {_fr(e)}")
    mark = _digest(digest, file)
    account, fee, chain_id = _account_and_fee(rpc, kp)
    try:
        tx = nft_mint(kp, bytes.fromhex(info["id"]), dest, account["pending_nonce"], fee, chain_id,
                      mark, label)
    except (NftError, ValueError) as e:
        raise SystemExit(f"pièce refusée : {_fr(e)}")
    tx_hash = _submit(rpc, tx)
    print(f"pièce ajoutée à la collection {info['symbol']} → {to or format_address(kp.address)}\n"
          f"  numéro attendu : n° {info['minted'] + 1} (le bloc le confirme)\n"
          + (f"  empreinte : {mark.hex()}\n" if any(mark) else "") + f"transaction {tx_hash}")


def nft_send_cmd(rpc: str, key_path: str, collection: str, number: int, to: str) -> None:
    kp = _load_key(key_path)
    info = _rpc(rpc, f"/collection/{collection}/{number}")["collection"]
    try:
        dest = parse_address(to)
    except ValueError as e:
        raise SystemExit(f"adresse du destinataire refusée : {_fr(e)}")
    account, fee, chain_id = _account_and_fee(rpc, kp)
    tx = nft_transfer(kp, bytes.fromhex(info["id"]), number, dest, account["pending_nonce"], fee,
                      chain_id)
    print(f"envoyé : {info['symbol']} n° {number} → {to}\ntransaction {_submit(rpc, tx)}")


def nft_burn_cmd(rpc: str, key_path: str, collection: str, number: int) -> None:
    kp = _load_key(key_path)
    info = _rpc(rpc, f"/collection/{collection}/{number}")["collection"]
    account, fee, chain_id = _account_and_fee(rpc, kp)
    tx = nft_burn(kp, bytes.fromhex(info["id"]), number, account["pending_nonce"], fee, chain_id)
    print(f"détruit : {info['symbol']} n° {number}, pour toujours\ntransaction {_submit(rpc, tx)}")


def collection_close_cmd(rpc: str, key_path: str, collection: str) -> None:
    kp = _load_key(key_path)
    info = _rpc(rpc, f"/collection/{collection}")
    account, fee, chain_id = _account_and_fee(rpc, kp)
    tx = collection_close(kp, bytes.fromhex(info["id"]), account["pending_nonce"], fee, chain_id)
    tx_hash = _submit(rpc, tx)
    print(f"collection {info['symbol']} fermée : plus aucune pièce ne pourra y être ajoutée. "
          f"C'est définitif.\ntransaction {tx_hash}")


def collection_show(rpc: str, collection: str, number: int | None) -> None:
    if number is not None:
        r = _rpc(rpc, f"/collection/{collection}/{number}")
        info = r["collection"]
        print(f"pièce {info['symbol']} n° {r['number']}\n  propriétaire : {r['owner']}"
              + (f"\n  libellé : {r['label']}" if r["label"] else "")
              + (f"\n  empreinte : {r['digest']}" if int(r["digest"], 16) else ""))
    else:
        info = _rpc(rpc, f"/collection/{collection}")
    print(f"collection {info['symbol']} — {info['name']}\n  identifiant : {info['id']}\n"
          f"  pièces existantes : {info['pieces']} (créées en tout : {info['minted']})\n"
          f"  état : {'ouverte' if info['open'] else 'fermée (plus aucune pièce ajoutée)'}\n"
          f"  créée par : {info['creator']} (bloc {info['created_height']})")


def token_show(rpc: str, token: str, address: str | None) -> None:
    if address:
        r = _rpc(rpc, f"/token/{token}/{address}")
        info = r["token"]
        print(f"{address}\n  détient : {_token_amount(int(r['balance']), info['decimals'], info['symbol'])}")
    else:
        info = _rpc(rpc, f"/token/{token}")
    print(f"jeton {info['symbol']} — {info['name']}\n  identifiant : {info['id']}\n"
          f"  quantité totale : {_token_amount(int(info['supply']), info['decimals'], info['symbol'])}\n"
          f"  émission : {_issue(info.get('open', False))}\n"
          f"  décimales : {info['decimals']}\n  créé par : {info['creator']} (bloc {info['created_height']})")


# ----------------------------------------------------------------- RSVM (contrats)

def _n(x: int) -> str:
    """A whole number with French thousands separators: 2 000 000."""
    return f"{x:,}".replace(",", " ")


def _read_code(text: str) -> bytes:
    """`text` is hex bytecode, a .bin file (raw bytes) or a .rasm file (assembly)."""
    from .rsvm import AsmError, assemble
    if os.path.exists(text):
        if text.endswith(".rasm") or text.endswith(".asm"):
            try:
                return assemble(open(text, encoding="utf-8").read())
            except AsmError as e:
                raise SystemExit(f"assemblage refusé : {e}")
        with open(text, "rb") as f:
            raw = f.read()
        try:
            return bytes.fromhex(raw.decode("ascii").strip())
        except (UnicodeDecodeError, ValueError):
            return raw
    try:
        return bytes.fromhex(text.replace("0x", "").strip())
    except ValueError:
        raise SystemExit(f"code illisible : {text!r} (hex, fichier .bin ou .rasm)")


def _load_script(path: str):
    """Compile a REGAM Script file (.rsc); refuses with the line of the mistake."""
    from .rsvm.script import ScriptError, compile_script
    try:
        with open(path, encoding="utf-8") as f:
            return compile_script(f.read())
    except OSError as e:
        raise SystemExit(f"fichier illisible : {path} ({e.strerror})")
    except ScriptError as e:
        raise SystemExit(f"{path} : {e}")


def _script_values(params: list, text: str, what: str) -> list:
    """Values of a call written by hand: "RG…" addresses, true/false, amounts in REGAM
    ending with rgc ("1,5rgc"), or whole numbers. Separated by spaces."""
    words = text.split() if text else []
    if len(words) != len(params):
        names = ", ".join(f"{n}: {t}" for n, t in params) or "aucun"
        raise SystemExit(f"{what} attend {len(params)} valeur(s) ({names}), {len(words)} donnée(s)")
    out = []
    for (name, typ), w in zip(params, words):
        try:
            if typ == "address":
                out.append(parse_address(w))
            elif typ == "bool":
                if w not in ("true", "false"):
                    raise ValueError("true ou false")
                out.append(w == "true")
            elif w.lower().endswith("rgc"):
                out.append(_parse_amount(w[:-3]))
            else:
                out.append(int(w.replace("_", ""), 0))
        except (ValueError, SystemExit) as e:
            raise SystemExit(f"{what}({name}: {typ}) : valeur refusée {w!r}")
    return out


def script_compile(source: str, out: str | None) -> None:
    """Compile a REGAM Script contract and show what it offers."""
    import json
    c = _load_script(source)
    from .rsvm import MAX_DEPLOYABLE_CODE_V0
    print(f"contrat {c.name} : {len(c.runtime)} octets de code"
          + (f", {len(c.init)} octets d'init" if c.init else "")
          + f" (au plus {_n(MAX_DEPLOYABLE_CODE_V0)} en v0)")
    if c.abi["init"]:
        print("  init(" + ", ".join(f"{n}: {t}" for n, t in c.abi["init"]) + ")")
    if c.abi["receive"]:
        print("  receive : accepte des REGAM envoyés sans données")
    for name, f in c.abi["functions"].items():
        tags = " ".join(t for t, on in (("payable", f["payable"]), ("view", f["view"]),
                                        ("token_payable", f.get("token_payable"))) if on)
        print(f"  {f['selector']}  {f['signature']}" + (f" -> {f['returns']}" if f["returns"] else "")
              + (f"  [{tags}]" if tags else ""))
    for name, ev in c.abi["events"].items():
        print(f"  événement {name} : sujet {ev['topic']}")
    if out:
        os.makedirs(out, exist_ok=True)
        base = os.path.join(out, c.name)
        with open(base + ".bin", "w") as f:
            f.write(c.runtime.hex())
        if c.init:
            with open(base + "-init.bin", "w") as f:
                f.write(c.init.hex())
        with open(base + ".abi.json", "w", encoding="utf-8") as f:
            json.dump(c.abi, f, ensure_ascii=False, indent=2)
        with open(base + ".contrat.json", "w", encoding="utf-8") as f:
            json.dump(c.package(), f, ensure_ascii=False)
        print(f"écrit : {base}.bin" + (f", {base}-init.bin" if c.init else "") + f", {base}.abi.json")
        print(f"pour le portefeuille web (onglet Contrats) : {base}.contrat.json")


def recovery_prepare(rpc: str, epochs: int, absents: str) -> None:
    """Help the operators of a stopped chain write its restart (docs/RELANCE.md): the
    stuck height, the committee, and the entry to put in regam/upgrades.py for the
    members they name as gone for good. Reads only; changes nothing."""
    status = _rpc(rpc, "/status")
    height = status["height"]
    members = _rpc(rpc, "/validators")["validators"]
    total = sum(m["votes"] for m in members)
    print(f"réseau {status['chain_id']}, genèse {status['genesis_hash']}")
    print(f"dernier bloc final : {height} ; bloc bloqué : {height + 1}")
    print(f"comité : {len(members)} membre(s), {total} voix")
    for m in members:
        print(f"  {m['address']}  {m['votes']} voix")
    if not absents:
        print("\nIndique les membres perdus pour de bon : --absents RG… RG… (séparés par des espaces).")
        return
    by = {m["address"]: m for m in members}
    gone = []
    for a in absents.split():
        if a not in by:
            raise SystemExit(f"{a} n'est pas dans le comité")
        gone.append(by[a])
    gone_votes = sum(m["votes"] for m in gone)
    if gone_votes >= total:
        raise SystemExit("on ne peut pas écarter tout le comité")
    if gone_votes * 3 < total:
        print(f"\nATTENTION : les absents ont {gone_votes} voix sur {total}, moins d'un tiers : "
              "la chaîne ne devrait pas être bloquée par eux. Cherche d'abord une panne de réseau "
              "ou d'horloge.")
    print("\nAvant tout : essaie de faire revenir ces validateurs (redémarrer le serveur, le service).")
    print("Si leur perte est définitive, l'entrée à ajouter dans regam/upgrades.py, RECOVERIES :\n")
    print(f'    "{status["genesis_hash"]}": (')
    print(f"        ({height + 1}, (")
    for m in gone:
        print(f'            ("{parse_address(m["address"]).hex()}", {epochs}),   # {m["address"][:14]}…')
    print("        )),\n    ),")
    print(f"\n(chaque absent est mis à l'écart {epochs} époques, soit environ {epochs // 24} jour(s) ; "
          f"son dépôt n'est pas touché ; il reste {total - gone_votes} voix sur {total})")


def rsvm_assemble(source: str, out: str | None) -> None:
    from .rsvm import listing
    code = _read_code(source)
    if out:
        with open(out, "wb") as f:
            f.write(code)
        print(f"{len(code)} octets écrits dans {out}")
    else:
        print(code.hex())
    print(listing(code))


def rsvm_run(source: str, data: str, gas: int, amount: str) -> None:
    """Run code in a sandbox, without any chain: the fastest way to try a contract."""
    from .rsvm import MAX_TX_GAS, Machine, MemoryHost, Message, listing, to_word
    code = _read_code(source)
    calldata = bytes.fromhex(data.replace("0x", "")) if data else b""
    value = _parse_amount(amount) if amount else 0
    host = MemoryHost()
    caller, contract = b"\x01" * 32, b"\x02" * 32
    host.fund(caller, value + UNIT)
    host.set_code(contract, code)
    host.flush()
    gas = min(gas, MAX_TX_GAS)
    r = Machine(host).call(Message(caller, contract, value, calldata, gas))
    print(listing(code))
    print(f"\nrésultat : {'succès' if r.success else 'échec'}"
          + (f" ({_fr(r.error)})" if r.error else ""))
    print(f"gas utilisé : {_n(gas - r.gas_left)} sur {_n(gas)}")
    if r.output:
        print(f"retour : 0x{r.output.hex()}" + (f" (= {to_word(r.output)})" if len(r.output) == 32 else ""))
    for lg in host.logs:
        print(f"événement : sujets {[t.hex() for t in lg.topics]} données 0x{lg.data.hex()}")


def _gas_and_fee(rpc: str, gas: int) -> tuple[dict, int, int, int]:
    """The account, the fee that buys `gas` above the block fee, the chain id and
    the gas really allowed once the block fee is taken out."""
    from .rsvm import MAX_TX_GAS, fee_for_gas, gas_limit_of
    status = _rpc(rpc, "/status")
    if not status.get("contracts"):
        raise SystemExit("ce réseau n'a pas activé les contrats (règle CONTRACTS, voir docs/RSVM.md)")
    base_fee = int(status["base_fee"])
    gas = min(gas, MAX_TX_GAS)
    fee = fee_for_gas(base_fee, gas)
    return status, fee, status["chain_id"], gas_limit_of(fee, base_fee)


def contract_deploy_cmd(rpc: str, key_path: str, runtime: str, init: str | None, args: str,
                        amount: str, gas: int) -> None:
    from .rsvm import ContractError, contract_address
    from .transaction import contract_deploy
    kp = _load_key(key_path)
    needs_call_tokens = needs_contract_nfts = False
    if runtime.endswith(".rsc"):
        # A REGAM Script contract: compiled here; its init takes readable values.
        script = _load_script(runtime)
        code, init_code = script.runtime, script.init
        ctor = script.init_args(*_script_values(script.abi["init"], args, "init"))
        needs_call_tokens = bool(script.abi.get("call_tokens"))
        needs_contract_nfts = bool(script.abi.get("contract_nfts"))
    else:
        code = _read_code(runtime)
        init_code = _read_code(init) if init else b""
        ctor = bytes.fromhex(args.replace("0x", "")) if args else b""
    value = _parse_amount(amount) if amount else 0
    status, fee, chain_id, allowed = _gas_and_fee(rpc, gas)
    if needs_call_tokens and not status.get("call_tokens"):
        # It would be recorded, and then every one of its calls would fail.
        raise SystemExit("ce contrat reçoit des jetons joints à un appel (token_payable) et ce "
                         "réseau ne le permet pas (règle CALL_TOKENS, voir docs/RSVM.md) : "
                         "il s'y déploierait, mais aucun de ses appels ne réussirait")
    if needs_contract_nfts and not status.get("contract_nfts"):
        raise SystemExit("ce contrat manie des pièces uniques (nft_payable, nft_owner, nft_send) et "
                         "ce réseau ne le permet pas (règle CONTRACT_NFTS, voir docs/RSVM.md) : "
                         "il s'y déploierait, mais ses appels échoueraient")
    account = _rpc(rpc, f"/account/{format_address(kp.address)}")
    nonce = account["pending_nonce"]
    try:
        tx = contract_deploy(kp, code, nonce, int(status["base_fee"]), chain_id, gas, init_code,
                             ctor, value)
    except (ContractError, ValueError) as e:
        raise SystemExit(f"déploiement refusé : {_fr(e)}")
    tx_hash = _submit(rpc, tx)
    print(f"contrat envoyé : {len(code)} octets de code"
          + (f", {len(init_code)} octets d'init" if init_code else "")
          + (f", dotation {_amount(value)}" if value else "")
          + f"\ngas autorisé : {_n(allowed)} (frais maximum {_amount(fee)})"
          + f"\nadresse du contrat : {format_address(contract_address(kp.address, nonce))}"
          + f"\ntransaction {tx_hash}\nreçu : {rpc.rstrip('/')}/receipt/{tx_hash}")


def _script_call_data(script_path: str, fn: str, params: str) -> bytes:
    script = _load_script(script_path)
    f = script.abi["functions"].get(fn)
    if f is None:
        raise SystemExit(f"{script.name} n'a pas de fonction publique « {fn} » "
                         f"(il a : {', '.join(script.abi['functions']) or 'aucune'})")
    return script.call_data(fn, *_script_values(f["params"], params, fn))


def _joined_tokens(rpc: str, status: dict, token: str | None, token_amount: str,
                   script: str | None, fn: str | None) -> tuple[bytes, int, str]:
    """The native token joined to a contract call (--token, --token-amount): its id,
    the units, and how to say it. (b"", 0, "") when the call joins none."""
    if not token:
        if token_amount:
            raise SystemExit("--token-amount demande --token (l'identifiant du jeton)")
        return b"", 0, ""
    if not status.get("call_tokens"):
        raise SystemExit("ce réseau ne permet pas de joindre des jetons à un appel "
                         "(règle CALL_TOKENS, voir docs/RSVM.md)")
    if not token_amount:
        raise SystemExit("--token demande --token-amount (la quantité à joindre)")
    if script and fn and not _load_script(script).abi["functions"][fn].get("token_payable"):
        raise SystemExit(f"la fonction « {fn} » n'accepte pas de jetons (elle n'est pas "
                         "token_payable) : ils seraient refusés par le contrat")
    info = _rpc(rpc, f"/token/{token}")
    units = _token_units(token_amount, info["decimals"])
    return bytes.fromhex(info["id"]), units, _token_amount(units, info["decimals"], info["symbol"])


def _joined_piece(rpc: str, status: dict, collection: str | None, piece: int | None,
                  script: str | None, fn: str | None, holder: str | None,
                  token: str | None = None) -> tuple[bytes, int, str]:
    """The unique piece (NFT) joined to a contract call (--collection, --piece): the id of
    its collection, its number, and how to say it. (b"", 0, "") when the call joins none.
    `holder` is who must own it now (the signer of the call, or --from for a reading)."""
    if not collection:
        if piece is not None:
            raise SystemExit("--piece demande --collection (l'identifiant de la collection)")
        return b"", 0, ""
    if token:
        raise SystemExit("un appel joint des jetons ou une pièce, pas les deux")
    if not status.get("contract_nfts"):
        raise SystemExit("ce réseau ne permet pas de joindre une pièce à un appel "
                         "(règle CONTRACT_NFTS, voir docs/RSVM.md)")
    if piece is None:
        raise SystemExit("--collection demande --piece (le numéro de la pièce à joindre)")
    if piece < 1:
        raise SystemExit("les pièces sont numérotées à partir de 1")
    if script and fn and not _load_script(script).abi["functions"][fn].get("nft_payable"):
        raise SystemExit(f"la fonction « {fn} » n'accepte pas de pièce (elle n'est pas "
                         "nft_payable) : elle serait refusée par le contrat")
    info = _rpc(rpc, f"/collection/{collection}/{piece}")
    if holder and info["owner"] != holder:
        raise SystemExit(f"la pièce n° {piece} de cette collection n'appartient pas à {holder} : "
                         "seul son propriétaire peut la joindre à un appel. Rien n'a été envoyé.")
    return (bytes.fromhex(info["collection"]["id"]), piece,
            f"la pièce {info['collection']['symbol']} n° {piece}")


def contract_call_cmd(rpc: str, key_path: str, to: str, data: str, amount: str, gas: int,
                      script: str | None = None, fn: str | None = None, params: str = "",
                      token: str | None = None, token_amount: str = "",
                      collection: str | None = None, piece: int | None = None) -> None:
    from .transaction import contract_call, contract_call_nft, contract_call_token
    kp = _load_key(key_path)
    try:
        dest = parse_address(to)
    except ValueError as e:
        raise SystemExit(f"adresse du contrat refusée : {_fr(e)}")
    if script:
        if not fn:
            raise SystemExit("--script demande --fn (la fonction à appeler)")
        calldata = _script_call_data(script, fn, params)
    else:
        calldata = bytes.fromhex(data.replace("0x", "")) if data else b""
    value = _parse_amount(amount) if amount else 0
    status, fee, chain_id, allowed = _gas_and_fee(rpc, gas)
    tid, units, joined = _joined_tokens(rpc, status, token, token_amount, script, fn)
    cid, number, joined_piece = _joined_piece(rpc, status, collection, piece, script, fn,
                                              format_address(kp.address), token)
    _rpc(rpc, f"/contract/{to}")                      # refuses now if nothing lives there
    account = _rpc(rpc, f"/account/{format_address(kp.address)}")
    if number:
        tx = contract_call_nft(kp, dest, cid, number, calldata, account["pending_nonce"],
                               int(status["base_fee"]), chain_id, gas, value)
    elif units:
        tx = contract_call_token(kp, dest, tid, units, calldata, account["pending_nonce"],
                                 int(status["base_fee"]), chain_id, gas, value)
    else:
        tx = contract_call(kp, dest, calldata, account["pending_nonce"], int(status["base_fee"]),
                           chain_id, gas, value)
    tx_hash = _submit(rpc, tx)
    carried = " et ".join(x for x in (_amount(value) if value else "", joined, joined_piece) if x)
    print(f"appel envoyé à {to}" + (f" avec {carried}" if carried else "")
          + ("\nla pièce passe au contrat, et revient si l'appel échoue" if number else "")
          + f"\ngas autorisé : {_n(allowed)} (frais maximum {_amount(fee)})"
          + f"\ntransaction {tx_hash}\nreçu : {rpc.rstrip('/')}/receipt/{tx_hash}")


def contract_show(rpc: str, address: str, call: str | None, sender: str | None,
                  script: str | None = None, fn: str | None = None, params: str = "",
                  token: str | None = None, token_amount: str = "",
                  collection: str | None = None, piece: int | None = None) -> None:
    from .rsvm import to_word
    returns = None
    if script:
        if not fn:
            raise SystemExit("--script demande --fn (la fonction à lire)")
        call = _script_call_data(script, fn, params).hex()
        returns = _load_script(script).abi["functions"][fn]["returns"]
    info = _rpc(rpc, f"/contract/{address}")
    print(f"contrat {address}\n  code : {info['code_size']} octets, empreinte {info['code_hash']}\n"
          f"  solde : {_amount(int(info['balance']))}")
    if call is not None:
        body = {"to": address, "data": call.replace("0x", "")}
        if sender:
            body["from"] = sender
        status = _rpc(rpc, "/status")
        tid, units, _ = _joined_tokens(rpc, status, token, token_amount, script, fn)
        if units:                                     # imagined with the call: --from holds them
            body["token"], body["token_amount"] = tid.hex(), units
        cid, number, _ = _joined_piece(rpc, status, collection, piece, script, fn, sender, token)
        if number:                                    # the same: --from owns it
            if not sender:
                raise SystemExit("--collection demande --from (l'adresse qui détient la pièce)")
            body["collection"], body["piece"] = cid.hex(), number
        r = _rpc(rpc, "/contract/call", body)
        print(f"  appel (lecture seule) : {'succès' if r['success'] else 'échec'}"
              + (f" ({_fr(r['error'])})" if r["error"] else "")
              + f", gas d'exécution {_n(r['gas_used'])}"
              + f" ; en transaction : {_n(r['gas_total'])} au total"
              + f" (dont {_n(r['gas_intrinsic'])} de départ)")
        if r["output"]:
            out = bytes.fromhex(r["output"])
            print(f"  retour : 0x{r['output']}" + (f" (= {to_word(out)})" if len(out) == 32 else ""))
            if returns == "address" and len(out) == 32:
                print(f"  soit l'adresse {format_address(out)}")
            elif returns == "bool" and len(out) == 32:
                print(f"  soit {'true' if to_word(out) else 'false'}")
            elif returns == "u256" and len(out) == 32 and to_word(out) >= UNIT:
                print(f"  soit {_amount(to_word(out))} si c'est un montant")


def rsvm_charge(rpc: str, key_path: str, tx_count: int, mode: str, senders: int, gas: int) -> None:
    """Load test: blocks full of contracts, and the time the node took for each."""
    from .rsvm.charge import ChargeError, run
    try:
        run(rpc, _load_key(key_path), tx_count, mode, senders, gas)
    except ChargeError as e:
        raise SystemExit(f"test de charge interrompu : {e}")


def do_stake(rpc: str, key_path: str, amount: str, withdraw: bool) -> None:
    kp = _load_key(key_path)
    value = _parse_amount(amount)
    account, fee, chain_id = _account_and_fee(rpc, kp)
    make = unstake if withdraw else stake
    tx_hash = _submit(rpc, make(kp, value, account["pending_nonce"], fee, chain_id))
    if withdraw:
        print(f"retrait demandé : {_amount(value)} (rendus après le délai de retrait)")
    else:
        print(f"dépôt envoyé : {_amount(value)} (bloqués pour miner et entrer au comité)")
    print(f"transaction {tx_hash}")


def _puzzle_proof(info: dict, kp: KeyPair) -> bytes:
    """Solve the puzzle that /mining/<address> describes: version 1 (scrypt) or,
    under the rule POLW2, version 2 (Equihash and the beacon part, polw.py)."""
    puzzle, seed = info["puzzle"], bytes.fromhex(info["seed"])
    if puzzle.get("version", 1) >= 2:
        onion = info.get("onion")
        if onion is not None:
            onion = (onion["anchor_epoch"], onion["last_epoch"], bytes.fromhex(onion["value"]))
        return polw.make_proof(Params(puzzle_log_n=puzzle["c"] - 2), 2, seed, kp,
                               info["epoch"], onion)
    params = Params(puzzle_log_n=puzzle["log_n"], puzzle_r=puzzle["r"], puzzle_bits=puzzle["bits"])
    return polw.solve(params, seed, kp.public)


def _puzzle_words(puzzle: dict) -> str:
    if puzzle.get("version", 1) >= 2:
        return "Equihash"
    return f"{128 * puzzle['r'] * (1 << puzzle['log_n']) // (1 << 20)} Mo de mémoire"


def mine(rpc: str, key_path: str, loop: bool) -> None:
    """Light miner: solve this epoch's puzzle and send the ticket."""
    kp = _load_key(key_path)
    address = format_address(kp.address)
    while True:
        info = _rpc(rpc, f"/mining/{address}")
        if info["can_mine"]:
            print(f"époque {info['epoch']} : résolution du puzzle ({_puzzle_words(info['puzzle'])})…",
                  flush=True)
            started = time.perf_counter()
            nonce = _puzzle_proof(info, kp)
            print(f"puzzle résolu en {time.perf_counter() - started:.1f} s")
            tx = ticket(kp, info["epoch"], nonce, info["pending_nonce"], int(info["fee"]),
                        info["chain_id"])
            print(f"ticket envoyé pour l'époque {info['epoch']} : transaction {_submit(rpc, tx)}")
        elif not loop:
            raise SystemExit(f"pas de minage possible : {_fr(info['reason'])}")
        else:
            print(f"époque {info['epoch']} : {_fr(info['reason'])}", flush=True)
        if not loop:
            return
        while _rpc(rpc, f"/mining/{address}")["epoch"] == info["epoch"]:
            time.sleep(2)


PUBLIC_RPC = "https://blockchain.pay212.online"
MINER_KEY = os.path.join("~", ".regam", "mineur.json")


class _Unreachable(Exception):
    pass


def _try_rpc(url: str, path: str, body=None):
    """Like _rpc, but a network failure raises _Unreachable instead of stopping:
    the miner waits and tries again rather than quitting."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url.rstrip("/") + path, data=data,
                                 headers={"Content-Type": "application/json",
                                          "User-Agent": "regam-mineur"})
    try:
        with urllib.request.urlopen(req, timeout=20, context=_tls()) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        try:
            reason = json.loads(e.read()).get("error")
        except Exception:
            reason = f"erreur HTTP {e.code}"
        if e.code == 429:
            raise _Unreachable("trop de demandes, on ralentit")
        raise SystemExit(f"refusé par le nœud : {_fr(reason)}")
    except (OSError, ValueError) as e:
        raise _Unreachable(str(e))


def mineur(rpc: str, key_path: str, auto_deposit: bool = False, once: bool = False,
           ask=input, pause: float = 30.0) -> None:
    """The light miner for everyone: one command, or one double-click.

    It creates the miner's key on this computer the first time (it never leaves
    it), shows the address to receive REGAM on, offers to lock the deposit, then
    solves the puzzle of each epoch and sends the ticket, forever. A network
    failure is waited out, never fatal."""
    from . import __version__
    path = os.path.expanduser(key_path)
    print(f"REGAM — mineur léger (Proof of Light Work), version {__version__}")
    print(f"réseau : {rpc}\n")
    if not os.path.exists(path):
        os.makedirs(os.path.dirname(path) or ".", mode=0o700, exist_ok=True)
        _write_key(path, KeyPair.generate())
        print(f"Nouvelle clé de mineur créée : {path}")
        print("  Elle reste sur cet ordinateur. Fais-en une copie : sans elle, les REGAM")
        print("  de cette adresse sont perdus. Ne la donne jamais à personne.\n")
    kp = _load_key(path)
    address = format_address(kp.address)
    print(f"Adresse du mineur : {address}\n")
    last_epoch, last_note = None, ""

    def note(text: str) -> None:
        nonlocal last_note
        if text != last_note:     # the same waiting message is not repeated every 30 s
            print(time.strftime("%H:%M:%S"), text, flush=True)
            last_note = text

    while True:
        try:
            info = _try_rpc(rpc, f"/mining/{address}")
            minimum, deposit = int(info["min_deposit"]), int(info["deposit"])
            if deposit < minimum:
                acc = _try_rpc(rpc, f"/account/{address}")
                spendable, fee = int(acc["spendable"]), int(info["fee"])
                if int(info["pending_nonce"]) > int(acc["nonce"]):
                    # a transaction of ours (the deposit) waits for a block: never send twice
                    note("dépôt en route : il attend d'entrer dans un bloc")
                    time.sleep(min(pause, 5))
                    continue
                if spendable < minimum - deposit + 2 * fee:
                    note(f"en attente : il faut {_amount(minimum)} en dépôt pour miner. "
                         f"Solde disponible : {_amount(spendable)}. Envoie des REGAM à "
                         f"l'adresse ci-dessus.")
                    if once:
                        raise SystemExit("pas encore de quoi miner")
                    time.sleep(pause)
                    continue
                needed = minimum - deposit
                if not auto_deposit:
                    reply = ask(f"Bloquer {_amount(needed)} en dépôt pour miner ? Ils restent "
                                "à toi et se retirent plus tard (o/n) : ").strip().lower()
                    if reply not in ("o", "oui", "y", "yes"):
                        raise SystemExit("dépôt refusé : le mineur s'arrête")
                tx = stake(kp, needed, info["pending_nonce"], fee, info["chain_id"])
                _try_rpc(rpc, "/tx", {"tx": tx.encode().hex()})
                note(f"dépôt de {_amount(needed)} envoyé ; le minage commence dès qu'il est "
                     "dans un bloc")
                time.sleep(min(pause, 5))
                continue
            if info["can_mine"]:
                note(f"époque {info['epoch']} : résolution du puzzle…")
                started = time.perf_counter()
                nonce = _puzzle_proof(info, kp)
                tx = ticket(kp, info["epoch"], nonce, info["pending_nonce"], int(info["fee"]),
                            info["chain_id"])
                _try_rpc(rpc, "/tx", {"tx": tx.encode().hex()})
                note(f"époque {info['epoch']} : ticket envoyé (puzzle résolu en "
                     f"{time.perf_counter() - started:.1f} s). La part du pool arrive à la fin "
                     "de l'époque.")
                last_epoch = info["epoch"]
                if once:
                    return
            elif info["epoch"] != last_epoch or once:
                note(f"époque {info['epoch']} : {_fr(info['reason'])}")
                last_epoch = info["epoch"]
                if once:
                    return
        except _Unreachable as e:
            note(f"réseau injoignable ({e}) ; nouvel essai dans {int(pause)} s")
            if once:
                raise SystemExit("réseau injoignable")
        time.sleep(pause)


def essai_mineur() -> None:
    """What this miner can do on this computer, with no network and no key kept: it makes
    a ticket of each form at the size of the mainnet (the first form, then the second one
    of the rule POLW2, twice: the anchor of its hash onion, then the value revealed at the
    next epoch), and each ticket is given to the rules a node applies (state.apply_tx).
    Used on the files built for Windows, Mac and Linux before they are published."""
    from . import __version__, beacon
    from .state import State, apply_tx
    from .transaction import TxError, ticket_len
    from .upgrades import NEVER, POLW2
    params = Params()
    fee = params.base_fee * params.max_fee_multiplier
    print(f"REGAM — essai du mineur, version {__version__} (aucun réseau, aucune clé gardée)", flush=True)

    def state(kp: KeyPair, version: int, seed: bytes) -> State:
        st = State(params)
        st.activations = {POLW2: 0 if version == 2 else NEVER}
        st.mut(kp.address).balance = 2 * params.min_deposit
        st.total_supply += 2 * params.min_deposit
        st.begin_block(1, seed)
        apply_tx(st, stake(kp, params.min_deposit, 0, fee, params.chain_id), params.base_fee, 1)
        return st

    def mined(st: State, kp: KeyPair, version: int, epoch: int, seed: bytes, height: int, words: str) -> None:
        started = time.perf_counter()
        onion = beacon.read_onion(st.record(beacon.onion_key(kp.address)))
        proof = polw.make_proof(params, version, seed, kp, epoch, onion)
        took = time.perf_counter() - started
        tx = ticket(kp, epoch, proof, st.get(kp.address).nonce, fee, params.chain_id)
        if len(tx.payload) != ticket_len(params, version == 2):
            raise SystemExit(f"ESSAI ÉCHOUÉ : {words} : le ticket n'a pas la bonne taille")
        try:
            apply_tx(st, tx, params.base_fee, height)
        except TxError as e:
            raise SystemExit(f"ESSAI ÉCHOUÉ : {words} : ticket refusé ({e})")
        if st.get(kp.address).ticket_epoch != epoch:
            raise SystemExit(f"ESSAI ÉCHOUÉ : {words} : le ticket n'a pas été compté")
        print(f"{words} : résolu en {took:.1f} s, accepté", flush=True)

    kp, seed = KeyPair.generate(), secrets.token_bytes(32)
    mined(state(kp, 1, seed), kp, 1, 0, seed, 1, "ticket de la version 1 (scrypt)")
    st = state(kp, 2, seed)
    mined(st, kp, 2, 0, seed, 1, "ticket de la version 2 (Equihash), première fois")
    st.end_block(kp.address, 0, 1)
    seed, height = secrets.token_bytes(32), params.epoch_blocks + 1
    st.begin_block(height, seed)
    mined(st, kp, 2, 1, seed, height, "ticket de la version 2 (Equihash), époque suivante")
    print("ESSAI RÉUSSI : ce mineur sait faire les deux formes de ticket")


def essai_reseau(rpc: str) -> None:
    """Can this miner reach the node? Asked with the authorities it brings itself only (a
    built miner on a computer that is not the one that built it has no others), then, for
    a built file, with the only list it carries inside (certifi: what is left on a system
    that keeps its authorities nowhere this program looks), then the way it runs. Used on
    the files built for Windows, Mac and Linux before they are published: the essai
    without a network (essai_mineur) cannot see this."""
    from . import __version__
    print(f"REGAM — essai réseau du mineur, version {__version__}", flush=True)
    sources = _tls_sources()
    print("certificats apportés par le mineur : " + (", ".join(sources) or "aucun"), flush=True)
    ways = [("avec ses propres certificats", _tls(defaults=False))]
    if getattr(sys, "frozen", False):
        try:
            import certifi
            carried = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            carried.load_verify_locations(cafile=certifi.where())
        except (ImportError, OSError, ssl.SSLError) as e:
            raise SystemExit(f"ESSAI RÉSEAU ÉCHOUÉ : ce fichier n'emporte pas sa liste de certificats ({e})")
        ways.append(("avec la seule liste qu'il emporte", carried))
    ways.append(("comme il tourne", _tls()))
    request = urllib.request.Request(rpc.rstrip("/") + "/status", headers={"User-Agent": "regam-mineur"})
    for words, context in ways:
        try:
            with urllib.request.urlopen(request, timeout=30, context=context) as resp:
                height = json.loads(resp.read())["height"]
        except (OSError, ValueError, KeyError) as e:
            raise SystemExit(f"ESSAI RÉSEAU ÉCHOUÉ ({words}) : {rpc} : {e}")
        print(f"nœud joint {words} : {rpc}, bloc {height}", flush=True)
    print("ESSAI RÉSEAU RÉUSSI : ce mineur sait joindre le nœud")


def show_status(rpc: str) -> None:
    st = _rpc(rpc, "/status")
    print(f"hauteur {st['height']}  validateurs {st['validators']}  pairs {st['peers']}  "
          f"mempool {st['mempool']}")
    print(f"époque {st['epoch']} (bloc {st['epoch_block']}/{st['epoch_blocks']})  "
          f"tickets {st['tickets']}  pool des mineurs {_amount(int(st['ticket_pool']))}")
    print(f"en circulation {_amount(int(st['total_supply']))}  "
          f"minés {_amount(int(st['minted']))}  brûlés {_amount(int(st['burned']))}")
    print(f"récompense {_amount(int(st['block_reward']))} par bloc  "
          f"frais {_amount(int(st['base_fee']))}")
    print(f"dernier bloc {st['tip_hash']}")


def show_balance(rpc: str, address: str) -> None:
    acc = _rpc(rpc, f"/account/{address}")
    print(f"Solde                 : {_amount(int(acc['balance']))}")
    if int(acc["locked"]):
        print(f"  dont encore bloqué  : {_amount(int(acc['locked']))}")
    print(f"Dépôt (mise en jeu)   : {_amount(int(acc['deposit']))}")
    pending = sum(int(u["amount"]) for u in acc.get("unbonding", []))
    if pending:
        print(f"En cours de retrait   : {_amount(pending)}")
    if int(acc["deposit"]):
        print(f"Voix au comité        : {acc['votes']}")
        print(f"Ticket de l'époque    : {'oui' if acc['has_ticket'] else 'non'}")
    print(f"Transactions envoyées : {acc['nonce']}")


def main() -> None:
    parser = argparse.ArgumentParser(prog="regam", description="REGAM Blockchain")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo", help="scénario complet sur 4 validateurs simulés")
    b = sub.add_parser("bench", help="mesure de débit")
    b.add_argument("--txs", type=int, default=20_000)
    b.add_argument("--validators", type=int, default=4)
    b.add_argument("--block-size", type=int, default=5_000)
    sh = sub.add_parser("shards", help="simulateur local : plusieurs shards, transferts entre eux")
    sh.add_argument("--shards", type=int, default=4)
    sh.add_argument("--validators", type=int, default=4, help="validateurs par shard")
    sh.add_argument("--txs", type=int, default=12_000)
    sh.add_argument("--cross", type=float, default=20,
                    help="pourcentage de transferts vers un autre shard")
    sh.add_argument("--block-size", type=int, default=5_000)
    kg = sub.add_parser("keygen", help="génère une paire de clés")
    kg.add_argument("--out", help="enregistre la clé dans ce fichier au lieu de l'afficher")
    i = sub.add_parser("init", help="crée un réseau : genèse, clés et config des nœuds")
    i.add_argument("--dir", default="testnet")
    i.add_argument("--validators", type=int, default=4)
    i.add_argument("--host", default="127.0.0.1", help="adresse où les nœuds se joignent")
    i.add_argument("--base-port", type=int, default=26600)
    i.add_argument("--listen", help="adresse d'écoute (défaut : selon --host)")
    i.add_argument("--public-status", action="store_true",
                   help="le nœud 1 sert sa page d'état en lecture seule sur toutes les interfaces")
    i.add_argument("--block-time-ms", type=int, help="pour les essais : durée d'un bloc")
    i.add_argument("--epoch-blocks", type=int, help="pour les essais : blocs par époque")
    i.add_argument("--puzzle-bits", type=int, help="pour les essais : difficulté du puzzle")
    i.add_argument("--chain-id", type=int,
                   help="numéro du réseau, dans chaque signature (défaut : tiré au hasard, propre à ce "
                        "réseau ; celui du mainnet est refusé)")
    i.add_argument("--remote", type=int, default=0,
                   help="nombre de validateurs laissés à un second serveur (avec --code)")
    i.add_argument("--code", default=os.environ.get("REGAM_CODE"),
                   help="le code partagé avec le second serveur (voir « regam code »)")
    i.add_argument("--candidatures",
                   help="fichier des candidatures : un validateur par serveur, clés créées sur place")
    c = sub.add_parser("candidate", help="crée la clé d'un validateur sur ce serveur et sa candidature")
    c.add_argument("--home", required=True)
    c.add_argument("--host", help="adresse publique de ce serveur (défaut : détectée)")
    c.add_argument("--name", default=socket.gethostname()[:40] or "validateur")
    c.add_argument("--p2p-port", type=int, default=26600)
    c.add_argument("--rpc-port", type=int, default=26601)
    sh2 = sub.add_parser("share", help="partage une candidature ou une invitation par HTTP")
    sh2.add_argument("--file", required=True)
    sh2.add_argument("--port", type=int, default=26600)
    sh2.add_argument("--host", help="adresse publique affichée (défaut : détectée)")
    sub.add_parser("code", help="tire un code à partager entre deux serveurs")
    ad = sub.add_parser("adopt", help="second serveur : crée les validateurs qui lui reviennent")
    ad.add_argument("--dir", default=os.environ.get("REGAM_DIR", "testnet"))
    ad.add_argument("--token", required=True, help="l'invitation du premier serveur")
    ad.add_argument("--code", default=os.environ.get("REGAM_CODE"))
    ad.add_argument("--base-port", type=int, default=26600)
    ad.add_argument("--check", action="store_true",
                    help="vérifie seulement que le code va avec l'invitation")
    inv = sub.add_parser("invite", help="affiche la commande pour qu'une autre machine rejoigne")
    inv.add_argument("--dir", default=os.environ.get("REGAM_DIR", "testnet"))
    inv.add_argument("--host", help="adresse publique de cette machine (défaut : détectée)")
    inv.add_argument("--save", action="store_true",
                     help="laisse aussi l'invitation aux nœuds, qui la servent à l'adresse /invite")
    j = sub.add_parser("join", help="crée un nœud observateur à partir d'une invitation")
    j.add_argument("--home", required=True)
    j.add_argument("--token", required=True)
    j.add_argument("--p2p-port", type=int, default=26700)
    j.add_argument("--rpc-port", type=int, default=26701)
    j.add_argument("--late", action="store_true",
                   help="validateur qui entre dans un réseau déjà lancé (dépôt puis minage)")
    gw = sub.add_parser("passerelle", help="crée la passerelle publique des transactions")
    gw.add_argument("--from", dest="source", default="/var/lib/regam-validator",
                    help="dossier d'un nœud de ce serveur (genèse et pairs)")
    gw.add_argument("--home", default="/var/lib/regam-public")
    gw.add_argument("--p2p-port", type=int, default=26620)
    gw.add_argument("--rpc-port", type=int, default=26621)
    n = sub.add_parser("node", help="lance un nœud")
    n.add_argument("--home", required=True)
    n.add_argument("--genesis")
    pq = sub.add_parser("pq", help="preuve post-quantique de l'identité des nœuds : état, ou réglage")
    pq.add_argument("--home", required=True)
    pq.add_argument("--mode", choices=pqauth.MODES,
                    help="learn : un pair sans preuve est accepté ; pinned : refusé s'il en a déjà "
                         "montré une ; required : refusé")
    pq.add_argument("--oublier", metavar="CLE_DE_NOEUD",
                    help="oublie la clé post-quantique retenue pour ce pair (s'il a perdu la sienne et "
                         "en a une nouvelle)")
    pq.add_argument("--fiche", action="store_true",
                    help="affiche la fiche d'identité de ce nœud (clé de nœud, empreinte), signée par sa "
                         "clé de validateur s'il en a une")
    pq.add_argument("--courte", action="store_true", help="avec --fiche : sans signature (une ligne courte)")
    pq.add_argument("--verifier", metavar="FICHIER",
                    help="compare les fiches du fichier (- : entrée standard) à ce que ce nœud retient")
    pq.add_argument("--fixer", metavar="FICHIER",
                    help="retient comme fixées les empreintes des fiches du fichier (- : entrée standard)")
    pq.add_argument("--rotation", action="store_true",
                    help="avec --fixer : un nœud du fichier a changé de clé, remplace l'empreinte retenue")
    pq.add_argument("--sans-signature", action="store_true",
                    help="avec --verifier ou --fixer : prend aussi les fiches qu'aucune signature vérifiée d'un "
                         "membre du comité ne garantit (des nœuds qui ne sont pas validateurs) ; elles valent "
                         "ce que vaut le canal par lequel le fichier est arrivé")
    pq.add_argument("--nouvelle-cle", action="store_true",
                    help="donne à ce nœud une nouvelle clé post-quantique (l'ancienne est mise de côté)")
    s = sub.add_parser("send", help="envoie des REGAM")
    s.add_argument("--rpc", default=DEFAULT_RPC)
    s.add_argument("--key", required=True, help="fichier de clé (ex. testnet/faucet.json)")
    s.add_argument("--to", required=True)
    s.add_argument("--amount", required=True, help="en RGC, ex. 100 ou 12,5")
    for name, text in (("stake", "bloque un dépôt (pour miner et entrer au comité)"),
                       ("unstake", "retire un dépôt (rendu après le délai de retrait)")):
        d = sub.add_parser(name, help=text)
        d.add_argument("--rpc", default=DEFAULT_RPC)
        d.add_argument("--key", required=True)
        d.add_argument("--amount", required=True, help="en RGC")
    tc = sub.add_parser("token-create", help="crée un jeton natif (0,1 RGC de frais, détruits)")
    tc.add_argument("--rpc", default=DEFAULT_RPC)
    tc.add_argument("--key", required=True)
    tc.add_argument("--symbol", required=True, help="1 à 12 lettres capitales ou chiffres, ex. TEST")
    tc.add_argument("--name", required=True, help="nom du jeton, 48 octets au plus")
    tc.add_argument("--supply", required=True, help="quantité totale, créditée au créateur")
    tc.add_argument("--decimals", type=int, default=2, help="décimales du jeton (0 à 18, défaut 2)")
    tc.add_argument("--open", action="store_true",
                    help="émission ouverte : le créateur pourra en émettre d'autres (sinon quantité fixe)")
    tm = sub.add_parser("token-mint", help="émet de nouvelles unités d'un jeton ouvert (créateur seulement)")
    tm.add_argument("--rpc", default=DEFAULT_RPC)
    tm.add_argument("--key", required=True)
    tm.add_argument("--token", required=True, help="identifiant du jeton (64 caractères)")
    tm.add_argument("--to", help="destinataire (par défaut : le créateur)")
    tm.add_argument("--amount", required=True)
    tb = sub.add_parser("token-burn", help="détruit pour toujours des unités d'un jeton que l'on détient")
    tb.add_argument("--rpc", default=DEFAULT_RPC)
    tb.add_argument("--key", required=True)
    tb.add_argument("--token", required=True, help="identifiant du jeton (64 caractères)")
    tb.add_argument("--amount", required=True)
    tcl = sub.add_parser("token-close", help="ferme pour toujours l'émission d'un jeton (créateur seulement)")
    tcl.add_argument("--rpc", default=DEFAULT_RPC)
    tcl.add_argument("--key", required=True)
    tcl.add_argument("--token", required=True, help="identifiant du jeton (64 caractères)")
    ts = sub.add_parser("token-send", help="envoie des unités d'un jeton natif")
    ts.add_argument("--rpc", default=DEFAULT_RPC)
    ts.add_argument("--key", required=True)
    ts.add_argument("--token", required=True, help="identifiant du jeton (64 caractères)")
    ts.add_argument("--to", required=True)
    ts.add_argument("--amount", required=True)
    cc = sub.add_parser("collection-create", help="crée une collection de pièces uniques (NFT) ; 0,1 RGC détruits")
    cc.add_argument("--rpc", default=DEFAULT_RPC)
    cc.add_argument("--key", required=True)
    cc.add_argument("--symbol", required=True, help="1 à 12 lettres capitales ou chiffres")
    cc.add_argument("--name", required=True, help="nom de la collection, 48 octets au plus")
    nm = sub.add_parser("nft-mint", help="ajoute une pièce à une collection (créateur seulement)")
    nm.add_argument("--rpc", default=DEFAULT_RPC)
    nm.add_argument("--key", required=True)
    nm.add_argument("--collection", required=True, help="identifiant de la collection (64 caractères)")
    nm.add_argument("--to", help="propriétaire de la pièce (par défaut : le créateur)")
    nm.add_argument("--label", default="", help="titre, référence ou lien, 96 octets au plus")
    nm.add_argument("--digest", help="empreinte d'un document, 64 caractères hexadécimaux")
    nm.add_argument("--file", help="fichier dont l'empreinte SHA-256 est inscrite dans la pièce")
    ns = sub.add_parser("nft-send", help="donne une pièce à une autre adresse (propriétaire seulement)")
    nb = sub.add_parser("nft-burn", help="détruit une pièce pour toujours (propriétaire seulement)")
    for q in (ns, nb):
        q.add_argument("--rpc", default=DEFAULT_RPC)
        q.add_argument("--key", required=True)
        q.add_argument("--collection", required=True, help="identifiant de la collection (64 caractères)")
        q.add_argument("--number", type=int, required=True, help="numéro de la pièce")
    ns.add_argument("--to", required=True)
    ccl = sub.add_parser("collection-close", help="ferme pour toujours une collection (créateur seulement)")
    ccl.add_argument("--rpc", default=DEFAULT_RPC)
    ccl.add_argument("--key", required=True)
    ccl.add_argument("--collection", required=True)
    cs = sub.add_parser("collection", help="une collection, ou l'une de ses pièces")
    cs.add_argument("--rpc", default=DEFAULT_RPC)
    cs.add_argument("--collection", required=True)
    cs.add_argument("--number", type=int)
    tk = sub.add_parser("token", help="un jeton natif, ou ce qu'une adresse en détient")
    tk.add_argument("--rpc", default=DEFAULT_RPC)
    tk.add_argument("--token", required=True)
    tk.add_argument("--address")
    ra = sub.add_parser("rsvm-assemble", help="RSVM : assemble un programme (.rasm) en bytecode")
    ra.add_argument("--source", required=True, help="fichier .rasm, fichier .bin ou hex")
    ra.add_argument("--out", help="écrit le bytecode dans ce fichier (sinon l'affiche en hex)")
    rr = sub.add_parser("rsvm-run", help="RSVM : exécute un contrat dans un bac à sable local, sans réseau")
    rr.add_argument("--code", required=True, help="fichier .rasm, fichier .bin ou hex")
    rr.add_argument("--data", default="", help="données d'appel (hex)")
    rr.add_argument("--amount", default="", help="REGAM envoyés avec l'appel, ex. 1,5")
    rr.add_argument("--gas", type=int, default=2_000_000)
    cd = sub.add_parser("contract-deploy", help="déploie un contrat RSVM (réseau avec la règle CONTRACTS)")
    cd.add_argument("--rpc", default=DEFAULT_RPC)
    cd.add_argument("--key", required=True)
    cd.add_argument("--runtime", required=True,
                    help="code du contrat : fichier .rsc (REGAM Script), .rasm, .bin ou hex")
    cd.add_argument("--init", help="code d'initialisation, exécuté une fois au déploiement")
    cd.add_argument("--args", default="",
                    help="arguments du constructeur : hex, ou pour un .rsc les valeurs séparées par des espaces")
    cd.add_argument("--amount", default="", help="dotation en REGAM créditée au contrat")
    cd.add_argument("--gas", type=int, default=500_000, help="gas autorisé (au plus 2 000 000)")
    ccall = sub.add_parser("contract-call", help="appelle un contrat RSVM")
    ccall.add_argument("--rpc", default=DEFAULT_RPC)
    ccall.add_argument("--key", required=True)
    ccall.add_argument("--to", required=True, help="adresse du contrat (RG…)")
    ccall.add_argument("--data", default="", help="données d'appel (hex)")
    ccall.add_argument("--script", help="le contrat en REGAM Script (.rsc), pour appeler par nom")
    ccall.add_argument("--fn", help="avec --script : la fonction publique à appeler")
    ccall.add_argument("--params", default="", help="avec --script : les valeurs, séparées par des espaces")
    ccall.add_argument("--amount", default="", help="REGAM envoyés avec l'appel")
    ccall.add_argument("--token", help="jeton natif joint à l'appel : son identifiant (règle CALL_TOKENS)")
    ccall.add_argument("--token-amount", default="", dest="token_amount",
                       help="avec --token : la quantité jointe, ex. 250 ou 12,5")
    ccall.add_argument("--collection", help="pièce unique (NFT) jointe à l'appel : l'identifiant de sa collection (règle CONTRACT_NFTS)")
    ccall.add_argument("--piece", type=int, help="avec --collection : le numéro de la pièce jointe")
    ccall.add_argument("--gas", type=int, default=200_000, help="gas autorisé (au plus 2 000 000)")
    rl = sub.add_parser("relance-preparer", help="chaîne bloquée : prépare la relance décidée par les opérateurs (docs/RELANCE.md)")
    rl.add_argument("--rpc", default=DEFAULT_RPC)
    rl.add_argument("--epoques", type=int, default=720, help="mise à l'écart des absents, en époques (720 : 30 jours)")
    rl.add_argument("--absents", default="", help="les membres perdus pour de bon : RG… RG…")
    cb = sub.add_parser("base-compacte", help="copie la base des blocs sans les signatures en double (docs/STOCKAGE.md)")
    cb.add_argument("--de", required=True, help="la base du nœud (chain.db) : seulement lue")
    cb.add_argument("--vers", required=True, help="la nouvelle base ; si elle existe déjà, elle est complétée")
    cb.add_argument("--complete", action="store_true", help="le chemin inverse : une base avec tous les certificats")
    es = sub.add_parser("rsvm-essais", help="RSVM : séquestre, multisignature, vente et pool avec cadenas, réels, sur un réseau avec contrats")
    es.add_argument("--rpc", default=DEFAULT_RPC)
    es.add_argument("--key", required=True, help="clé qui finance les essais (ex. faucet.json du testnet)")
    sc = sub.add_parser("script-compile", help="REGAM Script : compile un contrat .rsc en code RSVM")
    sc.add_argument("--source", required=True, help="fichier .rsc")
    sc.add_argument("--out", help="dossier où écrire le code (.bin) et la description (.abi.json)")
    ch = sub.add_parser("rsvm-charge", help="RSVM : test de charge (blocs pleins de contrats, temps d'exécution mesuré)")
    ch.add_argument("--rpc", default=DEFAULT_RPC)
    ch.add_argument("--key", required=True, help="clé qui finance le test (ex. faucet.json du testnet)")
    ch.add_argument("--tx", type=int, default=24, help="nombre de transactions de contrat à envoyer")
    ch.add_argument("--mode", default="boucle", choices=["boucle", "ecriture", "mixte"],
                    help="boucle : instructions bon marché ; ecriture : SSTORE ; mixte : les deux")
    ch.add_argument("--senders", type=int, default=8, help="expéditeurs créés pour le test")
    ch.add_argument("--gas", type=int, default=2_000_000, help="gas par transaction (au plus 2 000 000)")
    cshow = sub.add_parser("contract", help="un contrat RSVM ; --call l'exécute en lecture seule")
    cshow.add_argument("--rpc", default=DEFAULT_RPC)
    cshow.add_argument("--address", required=True)
    cshow.add_argument("--call", help="données d'appel (hex) d'une exécution en lecture seule")
    cshow.add_argument("--from", dest="sender", help="adresse de l'appelant simulé")
    cshow.add_argument("--script", help="le contrat en REGAM Script (.rsc), pour lire par nom")
    cshow.add_argument("--fn", help="avec --script : la fonction à exécuter en lecture seule")
    cshow.add_argument("--params", default="", help="avec --script : les valeurs, séparées par des espaces")
    cshow.add_argument("--token", help="avec --call ou --fn : jeton imaginé joint à l'appel (règle CALL_TOKENS)")
    cshow.add_argument("--token-amount", default="", dest="token_amount",
                       help="avec --token : la quantité imaginée, détenue par --from")
    cshow.add_argument("--collection", help="avec --call ou --fn : pièce unique (NFT) imaginée jointe à l'appel, sa collection (règle CONTRACT_NFTS)")
    cshow.add_argument("--piece", type=int, help="avec --collection : le numéro de la pièce, détenue par --from")
    m = sub.add_parser("mine", help="mineur léger : résout le puzzle de l'époque et envoie le ticket")
    m.add_argument("--rpc", default=DEFAULT_RPC)
    m.add_argument("--key", required=True)
    m.add_argument("--loop", action="store_true", help="recommence à chaque époque")
    mn = sub.add_parser("mineur", help="mineur pour tous : crée la clé, dépose, mine à chaque époque")
    mn.add_argument("--rpc", default=os.environ.get("REGAM_RPC", PUBLIC_RPC))
    mn.add_argument("--key", default=MINER_KEY, help=f"clé du mineur (défaut : {MINER_KEY})")
    mn.add_argument("--depot-auto", action="store_true",
                    help="bloque le dépôt minimum sans poser la question")
    mn.add_argument("--une-fois", action="store_true", help="une seule époque, puis s'arrête")
    mn.add_argument("--essai", action="store_true",
                    help="sans réseau : vérifie que ce mineur sait faire les deux formes de ticket")
    mn.add_argument("--essai-reseau", action="store_true",
                    help="vérifie que ce mineur sait joindre le nœud (HTTPS), puis s'arrête")
    st = sub.add_parser("status", help="état d'un nœud")
    st.add_argument("--rpc", default=DEFAULT_RPC)
    bal = sub.add_parser("balance", help="solde d'une adresse")
    bal.add_argument("address")
    bal.add_argument("--rpc", default=DEFAULT_RPC)
    args = parser.parse_args()
    if args.cmd == "demo":
        demo()
    elif args.cmd == "base-compacte":
        from .compacte import copy_base
        try:
            copy_base(args.de, args.vers, compact=not args.complete, say=print)
        except (ValueError, OSError, sqlite3.Error) as e:
            raise SystemExit(f"ÉCHEC : {e}")
    elif args.cmd == "bench":
        bench(args.txs, args.validators, args.block_size)
    elif args.cmd == "shards":
        shards(args.shards, args.validators, args.txs, args.cross, args.block_size)
    elif args.cmd == "keygen":
        keygen(args.out)
    elif args.cmd == "init":
        init(args.dir, args.validators, args.host, args.base_port, args.listen,
             args.public_status, args.block_time_ms, args.epoch_blocks, args.puzzle_bits,
             args.remote, args.code, args.candidatures, args.chain_id)
    elif args.cmd == "share":
        share(args.file, args.port, args.host)
    elif args.cmd == "candidate":
        candidate(args.home, args.host, args.p2p_port, args.rpc_port, args.name)
    elif args.cmd == "code":
        print(new_code())
    elif args.cmd == "adopt":
        adopt(args.dir, args.token, args.code, args.base_port, args.check)
    elif args.cmd == "invite":
        invite(args.dir, args.host, args.save)
    elif args.cmd == "join":
        join(args.home, args.token, args.p2p_port, args.rpc_port, args.late)
    elif args.cmd == "node":
        run_node(args.home, args.genesis)
    elif args.cmd == "pq":
        asked = [name for name, given in (("--mode", args.mode), ("--oublier", args.oublier),
                                          ("--fiche", args.fiche), ("--verifier", args.verifier),
                                          ("--fixer", args.fixer), ("--nouvelle-cle", args.nouvelle_cle)) if given]
        if len(asked) > 1:
            raise SystemExit(" et ".join(asked) + " : une chose à la fois")
        if (args.courte and not args.fiche) or (args.rotation and not args.fixer):
            raise SystemExit("--courte va avec --fiche, --rotation avec --fixer")
        if args.sans_signature and not (args.verifier or args.fixer):
            raise SystemExit("--sans-signature va avec --verifier ou --fixer")
        cards = None
        source = args.verifier or args.fixer
        if source:       # read before the folder is touched: the file is the operator's, wherever it is
            try:
                raw = sys.stdin.buffer.read(pqauth.MAX_FILE) if source == "-" else pqauth.read_small(source)
            except ValueError as e:
                raise SystemExit(str(e))
            if raw is None:
                raise SystemExit(f"fichier introuvable : {source}")
            cards = raw.decode("utf-8", "replace")
        pq_cmd(args.home, args.mode, args.oublier, card=args.fiche, short=args.courte, cards=cards,
               check=bool(args.verifier), fix=bool(args.fixer), rotation=args.rotation,
               new_key=args.nouvelle_cle, unsigned=args.sans_signature)
    elif args.cmd == "send":
        send(args.rpc, args.key, args.to, args.amount)
    elif args.cmd in ("stake", "unstake"):
        do_stake(args.rpc, args.key, args.amount, args.cmd == "unstake")
    elif args.cmd == "token-create":
        token_create_cmd(args.rpc, args.key, args.symbol, args.name, args.supply, args.decimals,
                         args.open)
    elif args.cmd == "collection-create":
        collection_create_cmd(args.rpc, args.key, args.symbol, args.name)
    elif args.cmd == "nft-mint":
        nft_mint_cmd(args.rpc, args.key, args.collection, args.to, args.label, args.digest, args.file)
    elif args.cmd == "nft-send":
        nft_send_cmd(args.rpc, args.key, args.collection, args.number, args.to)
    elif args.cmd == "nft-burn":
        nft_burn_cmd(args.rpc, args.key, args.collection, args.number)
    elif args.cmd == "collection-close":
        collection_close_cmd(args.rpc, args.key, args.collection)
    elif args.cmd == "collection":
        collection_show(args.rpc, args.collection, args.number)
    elif args.cmd == "token-mint":
        token_mint_cmd(args.rpc, args.key, args.token, args.to, args.amount)
    elif args.cmd == "token-burn":
        token_burn_cmd(args.rpc, args.key, args.token, args.amount)
    elif args.cmd == "token-close":
        token_close_cmd(args.rpc, args.key, args.token)
    elif args.cmd == "token-send":
        token_send_cmd(args.rpc, args.key, args.token, args.to, args.amount)
    elif args.cmd == "token":
        token_show(args.rpc, args.token, args.address)
    elif args.cmd == "rsvm-assemble":
        rsvm_assemble(args.source, args.out)
    elif args.cmd == "rsvm-run":
        rsvm_run(args.code, args.data, args.gas, args.amount)
    elif args.cmd == "contract-deploy":
        contract_deploy_cmd(args.rpc, args.key, args.runtime, args.init, args.args, args.amount,
                            args.gas)
    elif args.cmd == "contract-call":
        contract_call_cmd(args.rpc, args.key, args.to, args.data, args.amount, args.gas,
                          args.script, args.fn, args.params, args.token, args.token_amount,
                          args.collection, args.piece)
    elif args.cmd == "relance-preparer":
        recovery_prepare(args.rpc, args.epoques, args.absents)
    elif args.cmd == "rsvm-essais":
        from .rsvm.essais import ChargeError as _EssaiError, run as _essais
        try:
            result = _essais(args.rpc, _load_key(args.key))
        except _EssaiError as e:
            raise SystemExit(f"essais arrêtés : {e}")
        if result["ko"]:
            raise SystemExit(1)
    elif args.cmd == "script-compile":
        script_compile(args.source, args.out)
    elif args.cmd == "contract":
        contract_show(args.rpc, args.address, args.call, args.sender, args.script, args.fn,
                      args.params, args.token, args.token_amount, args.collection, args.piece)
    elif args.cmd == "rsvm-charge":
        rsvm_charge(args.rpc, args.key, args.tx, args.mode, args.senders, args.gas)
    elif args.cmd == "mine":
        mine(args.rpc, args.key, args.loop)
    elif args.cmd == "passerelle":
        gateway(args.source, args.home, args.p2p_port, args.rpc_port)
    elif args.cmd == "mineur":
        try:
            if args.essai:
                essai_mineur()
                return
            if args.essai_reseau:
                essai_reseau(args.rpc)
                return
            mineur(args.rpc, args.key, args.depot_auto, args.une_fois)
        except KeyboardInterrupt:
            print("\nmineur arrêté")
    elif args.cmd == "status":
        show_status(args.rpc)
    else:
        show_balance(args.rpc, args.address)


if __name__ == "__main__":
    main()
