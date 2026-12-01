"""Command line:  python -m regam demo | bench | keygen | init | invite | join | node | send | status | balance"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import random
import signal
import socket
import time
import urllib.error
import urllib.request
import zlib
from decimal import Decimal, InvalidOperation

from . import (DECIMALS, UNIT, SYMBOL, Genesis, KeyPair, LocalNetwork, Params, format_address,
               parse_address, transfer)
from .block import PREVOTE
from .consensus import make_vote
from .crypto import h
from .driver import Timing
from .executor import parallelism
from . import noise
from .service import NodeService, load_or_create_node_key
from .transaction import Transaction


DEFAULT_RPC = os.environ.get("REGAM_RPC", "http://127.0.0.1:26601")


def _amount(v: int) -> str:
    """French notation: spaces between thousands, comma before the decimals,
    and no trailing zeros ("1 040 030 RGC", "12,5 RGC")."""
    whole, frac = divmod(abs(v), UNIT)
    text = f"{whole:,}".replace(",", " ")
    if frac:
        text += "," + f"{frac:0{DECIMALS}d}".rstrip("0")
    return f"{'-' if v < 0 else ''}{text} {SYMBOL}"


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


def demo() -> None:
    alice, bob, carol = KeyPair.generate(), KeyPair.generate(), KeyPair.generate()
    params = Params(unbonding_blocks=20)
    stakes = [40_000 * UNIT, 30_000 * UNIT, 20_000 * UNIT, 10_000 * UNIT]
    net, vkeys, _ = LocalNetwork.create(
        stakes, {alice.address: 1_000 * UNIT, bob.address: 500 * UNIT}, params, observers=1)
    node = net.nodes[0]
    chain_id = params.chain_id
    fee = 10 * params.min_base_fee

    def balances() -> str:
        st = node.chain.state
        return "  ".join(f"{n}={_amount(st.get(k.address).balance)}"
                         for n, k in (("alice", alice), ("bob", bob), ("carol", carol)))

    def report(block, commit, seconds) -> None:
        print(f"   bloc #{block.header.height} finalisé en {seconds * 1000:.1f} ms "
              f"(round {commit.round}, {len(block.txs)} tx, {len(commit.votes)} signatures) "
              f"hash={block.hash.hex()[:16]}…")

    print(f"REGAM Blockchain — chain_id {chain_id}, genesis {node.chain.genesis_hash.hex()[:16]}…")
    print(f"4 validateurs (mises 40k/30k/20k/10k {SYMBOL}) + 1 nœud observateur")
    print(f"alice: {format_address(alice.address)}\n")

    print("1) Transferts — finalité immédiate")
    print("   avant :", balances())
    tx1 = transfer(alice, bob.address, 100 * UNIT, 0, fee, chain_id, tip=500)
    net.submit(tx1)
    net.submit(transfer(bob, carol.address, 50 * UNIT, 0, fee, chain_id, tip=200))
    t = time.perf_counter()
    report(*net.step(), time.perf_counter() - t)
    print("   après :", balances())

    print("\n2) Sécurité des transactions")
    print("   rejeu de la même transaction  :", "acceptée" if net.submit(tx1) else "rejetée (nonce déjà utilisé)")
    forged = Transaction(chain_id, tx1.kind, tx1.sender_pub, 1, carol.address, 900 * UNIT, fee,
                         signature=tx1.signature)
    print("   transaction à signature forgée :", "acceptée" if net.submit(forged) else "rejetée (signature invalide)")

    print("\n3) Un validateur (10 % de la mise) tombe en panne")
    down = {net.nodes[3]}
    net.submit(transfer(alice, carol.address, 25 * UNIT, 1, fee, chain_id), offline=down)
    t = time.perf_counter()
    report(*net.step(offline=down), time.perf_counter() - t)
    print("   la chaîne continue : 90 % de la mise > quorum des 2/3")

    print("\n4) Un validateur signe deux votes contradictoires (double-signature)")
    cheater = vkeys[3]
    height = node.chain.height + 1
    before = node.chain.state.get(cheater.address).stake
    for label in (b"A", b"B"):
        net.broadcast_vote(make_vote(cheater, chain_id, height, 0, PREVOTE, h(b"regam/demo", label)))
    net.step()
    net.step()   # the proof is included in the block after the offence
    acc = node.chain.state.get(cheater.address)
    print(f"   mise avant : {_amount(before)}  →  après : {_amount(acc.stake)}  "
          f"(brûlé : {_amount(before - acc.stake)}, exclu : {acc.jailed})")
    print(f"   validateurs actifs : {len(node.chain.validators)}")

    print("\n5) État final")
    st = node.chain.state
    roots = {n.chain.state.root() for n in net.nodes}
    print(f"   hauteur {node.chain.height}, offre totale {_amount(st.total_supply)}, "
          f"brûlé {_amount(st.burned)}")
    print(f"   comptabilité exacte (somme des comptes = offre) : {st.check_supply()}")
    print(f"   les {len(net.nodes)} nœuds ont la même racine d'état : {len(roots) == 1}")


def bench(n_txs: int, n_validators: int, block_size: int) -> None:
    per_sender = 10
    rng = random.Random(1)
    users = [KeyPair.generate() for _ in range(max(2, n_txs // per_sender))]
    params = Params(max_block_txs=block_size)
    net, _, _ = LocalNetwork.create(
        [params.min_validator_stake] * n_validators,
        {u.address: 1_000 * UNIT for u in users}, params)
    fee = 100 * params.min_base_fee
    print(f"Préparation de {n_txs} transactions signées ({len(users)} comptes)…")
    txs = []
    for nonce in range(per_sender):
        for u in users:
            if len(txs) < n_txs:
                to = rng.choice(users).address
                txs.append(transfer(u, to, UNIT, nonce, fee, params.chain_id, tip=rng.randint(0, 1000)))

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


def keygen() -> None:
    kp = KeyPair.generate()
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
    with open(path) as f:
        return KeyPair.from_seed(bytes.fromhex(json.load(f)["private_key"]))


def _rpc(url: str, path: str, body=None):
    data = json.dumps(body).encode() if body is not None else None
    try:
        with urllib.request.urlopen(urllib.request.Request(url.rstrip("/") + path, data=data),
                                    timeout=10) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        raise SystemExit(f"refusé par le nœud : {json.loads(e.read()).get('error')}")
    except OSError as e:
        raise SystemExit(f"nœud injoignable ({url}) : {e}")


def init(directory: str, n: int, host: str, base_port: int, listen: str | None = None,
         public_status: bool = False) -> None:
    """Create a network. `host` is the address nodes use to reach each other,
    `listen` the address they accept connections on. With `public_status`, node 1
    serves its status page and read-only API on every interface."""
    if os.path.exists(os.path.join(directory, "genesis.json")):
        raise SystemExit(f"{directory} contient déjà un réseau ; choisis un autre dossier")
    os.makedirs(directory, exist_ok=True)
    params = Params()
    vkeys = [KeyPair.generate() for _ in range(n)]
    faucet = KeyPair.generate()
    genesis = Genesis(params, int(time.time() * 1000), {faucet.address: 1_000_000 * UNIT},
                      [(k.public, params.min_validator_stake) for k in vkeys])
    with open(os.path.join(directory, "genesis.json"), "w") as f:
        f.write(genesis.to_json())
    _write_key(os.path.join(directory, "faucet.json"), faucet)
    homes = [os.path.join(directory, f"node{i + 1}") for i in range(n)]
    node_ids = []
    for home in homes:   # network identity of each node, so peers can be pinned to it
        os.makedirs(home, exist_ok=True)
        node_key = load_or_create_node_key(os.path.join(home, "node_key.json"))
        node_ids.append(noise.public_bytes(node_key).hex())
    for i, kp in enumerate(vkeys):
        home = homes[i]
        _write_key(os.path.join(home, "key.json"), kp)
        config = {
            "listen_host": listen or ("127.0.0.1" if host == "127.0.0.1" else "0.0.0.0"),
            "p2p_port": base_port + 2 * i,
            "rpc_host": "0.0.0.0" if public_status and i == 0 else "127.0.0.1",
            "rpc_port": base_port + 2 * i + 1,
            "rpc_allow_tx": not (public_status and i == 0),
            "peers": [f"{node_ids[j]}@{host}:{base_port + 2 * j}" for j in range(n) if j != i],
            "allowed_peers": [],
            "block_interval": 1.0,
        }
        with open(os.path.join(home, "config.json"), "w") as f:
            json.dump(config, f, indent=2)
    print(f"Réseau créé dans {directory}/ : genesis.json, faucet.json (1 000 000 {SYMBOL}), "
          f"node1 … node{n}")
    print(f"Lancer chaque nœud :  python -m regam node --home {directory}/node1")
    if public_status:
        print(f"Page d'état (nœud 1, lecture seule) : port {base_port + 1}")
        print(f"Envoi de transactions (nœud 2)      : http://127.0.0.1:{base_port + 3}")
    else:
        print(f"RPC du nœud 1      :  http://127.0.0.1:{base_port + 1}")


def invite(directory: str, host: str | None) -> None:
    """Print the commands that let another machine join this network."""
    host = host or _local_ip()
    if not host:
        raise SystemExit("adresse publique introuvable : ajoute --host <adresse de ce serveur>")
    with open(os.path.join(directory, "genesis.json")) as f:
        genesis = f.read()
    peers = []
    for name in sorted(os.listdir(directory)):
        home = os.path.join(directory, name)
        if not os.path.exists(os.path.join(home, "node_key.json")):
            continue
        with open(os.path.join(home, "config.json")) as f:
            port = json.load(f)["p2p_port"]
        node_key = load_or_create_node_key(os.path.join(home, "node_key.json"))
        peers.append(f"{noise.public_bytes(node_key).hex()}@{host}:{port}")
    if not peers:
        raise SystemExit(f"aucun nœud trouvé dans {directory}")
    Genesis.from_json(genesis)   # refuse to hand out a broken file
    blob = json.dumps({"genesis": genesis, "peers": peers}, separators=(",", ":")).encode()
    token = base64.urlsafe_b64encode(zlib.compress(blob, 9)).decode()
    print(f"Invitation pour rejoindre le réseau par {host} ({len(peers)} nœuds).\n")
    print("Sur un autre serveur, en root :\n")
    print(f"bash /opt/regam/deploy/join-server.sh {token}\n")
    print("Sur un ordinateur, dans le dossier du code :\n")
    print(f"python3 -m regam join --home ~/regam-node --token {token}")
    print("python3 -m regam node --home ~/regam-node")


def join(home: str, token: str, p2p_port: int, rpc_port: int) -> None:
    """Create the home of an observer node from an invitation."""
    home = os.path.abspath(os.path.expanduser(home))
    if os.path.exists(os.path.join(home, "config.json")):
        raise SystemExit(f"{home} contient déjà un nœud ; choisis un autre dossier")
    try:
        data = json.loads(zlib.decompress(base64.urlsafe_b64decode(token.strip())))
        genesis = Genesis.from_json(data["genesis"])
        peers = [str(p) for p in data["peers"]]
        for entry in peers:
            pinned, _, addr = entry.rpartition("@")
            if len(bytes.fromhex(pinned)) != 32 or not int(addr.rpartition(":")[2]):
                raise ValueError("bad peer")
    except Exception:
        raise SystemExit("invitation illisible : recopie la ligne entière, sans coupure")
    os.makedirs(home, exist_ok=True)
    with open(os.path.join(home, "genesis.json"), "w") as f:
        f.write(data["genesis"])
    load_or_create_node_key(os.path.join(home, "node_key.json"))
    config = {"listen_host": "127.0.0.1", "p2p_port": p2p_port, "rpc_host": "127.0.0.1",
              "rpc_port": rpc_port, "rpc_allow_tx": True, "peers": peers, "allowed_peers": [],
              "block_interval": 1.0}
    with open(os.path.join(home, "config.json"), "w") as f:
        json.dump(config, f, indent=2)
    print(f"Nœud observateur créé dans {home} (réseau {genesis.params.chain_id}, "
          f"{len(peers)} pairs épinglés).")
    print(f"Lancer   : python3 -m regam node --home {home}")
    print(f"Vérifier : python3 -m regam status --rpc http://127.0.0.1:{rpc_port}")


def run_node(home: str, genesis_path: str | None) -> None:
    home = os.path.abspath(home)
    with open(os.path.join(home, "config.json")) as f:
        cfg = json.load(f)
    if genesis_path is None:   # in the node's own folder, else next to it
        genesis_path = os.path.join(home, "genesis.json")
        if not os.path.exists(genesis_path):
            genesis_path = os.path.join(os.path.dirname(home), "genesis.json")
    with open(genesis_path) as f:
        genesis = Genesis.from_json(f.read())
    key_path = os.path.join(home, "key.json")
    key = _load_key(key_path) if os.path.exists(key_path) else None
    peers = []
    for entry in cfg.get("peers", []):   # "nodekey@host:port" (pinned) or "host:port"
        pinned, _, addr = entry.rpartition("@")
        host, _, port = addr.rpartition(":")
        peers.append((host, int(port), bytes.fromhex(pinned) if pinned else None))
    allowed = [bytes.fromhex(k) for k in cfg.get("allowed_peers", [])] or None

    def log(msg: str) -> None:
        print(time.strftime("%H:%M:%S"), msg, flush=True)

    async def serve() -> None:
        svc = NodeService(genesis, key, home=home, host=cfg.get("listen_host", "127.0.0.1"),
                          p2p_port=cfg["p2p_port"], rpc_port=cfg["rpc_port"],
                          rpc_host=cfg.get("rpc_host", "127.0.0.1"), peers=peers,
                          timing=Timing(block_interval=cfg.get("block_interval", 1.0)), log=log,
                          allowed_peers=allowed, rpc_allow_tx=cfg.get("rpc_allow_tx", True))
        await svc.start()
        role = "validateur" if svc.node.is_validator else "observateur"
        log(f"nœud démarré ({role}) hauteur={svc.node.chain.height} "
            f"p2p={svc.p2p.port} (chiffré) rpc=http://{svc.rpc.host}:{svc.rpc.port}")
        log(f"identité réseau : {svc.node_id.hex()}")
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, stop.set)
        await stop.wait()
        await svc.stop()
        log("nœud arrêté proprement")

    asyncio.run(serve())


def send(rpc: str, key_path: str, to: str, amount: str, tip: int) -> None:
    kp = _load_key(key_path)
    status = _rpc(rpc, "/status")
    account = _rpc(rpc, f"/account/{format_address(kp.address)}")
    value = _parse_amount(amount)
    tx = transfer(kp, parse_address(to), value, account["pending_nonce"],
                  2 * int(status["base_fee"]) + tip, status["chain_id"], tip=tip)
    out = _rpc(rpc, "/tx", {"tx": tx.encode().hex()})
    print(f"envoyé : {_amount(value)} → {to}\ntransaction {out['hash']}")


def show_status(rpc: str) -> None:
    st = _rpc(rpc, "/status")
    print(f"hauteur {st['height']}  validateurs {st['validators']}  pairs {st['peers']}  "
          f"mempool {st['mempool']}")
    print(f"offre {_amount(int(st['total_supply']))}  brûlé {_amount(int(st['burned']))}  "
          f"frais de base {st['base_fee']}")
    print(f"dernier bloc {st['tip_hash']}")


def show_balance(rpc: str, address: str) -> None:
    acc = _rpc(rpc, f"/account/{address}")
    print(f"Solde                 : {_amount(int(acc['balance']))}")
    print(f"Mise en jeu           : {_amount(int(acc['stake']))}")
    pending = sum(int(u["amount"]) for u in acc.get("unbonding", []))
    if pending:
        print(f"En cours de retrait   : {_amount(pending)}")
    print(f"Transactions envoyées : {acc['nonce']}")


def main() -> None:
    parser = argparse.ArgumentParser(prog="regam", description="REGAM Blockchain")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo", help="scénario complet sur 4 validateurs simulés")
    b = sub.add_parser("bench", help="mesure de débit")
    b.add_argument("--txs", type=int, default=20_000)
    b.add_argument("--validators", type=int, default=4)
    b.add_argument("--block-size", type=int, default=5_000)
    sub.add_parser("keygen", help="génère une paire de clés")
    i = sub.add_parser("init", help="crée un réseau : genèse, clés et config des nœuds")
    i.add_argument("--dir", default="testnet")
    i.add_argument("--validators", type=int, default=4)
    i.add_argument("--host", default="127.0.0.1", help="adresse où les nœuds se joignent")
    i.add_argument("--base-port", type=int, default=26600)
    i.add_argument("--listen", help="adresse d'écoute (défaut : selon --host)")
    i.add_argument("--public-status", action="store_true",
                   help="le nœud 1 sert sa page d'état en lecture seule sur toutes les interfaces")
    inv = sub.add_parser("invite", help="affiche la commande pour qu'une autre machine rejoigne")
    inv.add_argument("--dir", default=os.environ.get("REGAM_DIR", "testnet"))
    inv.add_argument("--host", help="adresse publique de cette machine (défaut : détectée)")
    j = sub.add_parser("join", help="crée un nœud observateur à partir d'une invitation")
    j.add_argument("--home", required=True)
    j.add_argument("--token", required=True)
    j.add_argument("--p2p-port", type=int, default=26700)
    j.add_argument("--rpc-port", type=int, default=26701)
    n = sub.add_parser("node", help="lance un nœud")
    n.add_argument("--home", required=True)
    n.add_argument("--genesis")
    s = sub.add_parser("send", help="envoie des RGC")
    s.add_argument("--rpc", default=DEFAULT_RPC)
    s.add_argument("--key", required=True, help="fichier de clé (ex. testnet/faucet.json)")
    s.add_argument("--to", required=True)
    s.add_argument("--amount", required=True, help="en RGC, ex. 100 ou 12,5")
    s.add_argument("--tip", type=int, default=0)
    st = sub.add_parser("status", help="état d'un nœud")
    st.add_argument("--rpc", default=DEFAULT_RPC)
    bal = sub.add_parser("balance", help="solde d'une adresse")
    bal.add_argument("address")
    bal.add_argument("--rpc", default=DEFAULT_RPC)
    args = parser.parse_args()
    if args.cmd == "demo":
        demo()
    elif args.cmd == "bench":
        bench(args.txs, args.validators, args.block_size)
    elif args.cmd == "keygen":
        keygen()
    elif args.cmd == "init":
        init(args.dir, args.validators, args.host, args.base_port, args.listen,
             args.public_status)
    elif args.cmd == "invite":
        invite(args.dir, args.host)
    elif args.cmd == "join":
        join(args.home, args.token, args.p2p_port, args.rpc_port)
    elif args.cmd == "node":
        run_node(args.home, args.genesis)
    elif args.cmd == "send":
        send(args.rpc, args.key, args.to, args.amount, args.tip)
    elif args.cmd == "status":
        show_status(args.rpc)
    else:
        show_balance(args.rpc, args.address)


if __name__ == "__main__":
    main()
