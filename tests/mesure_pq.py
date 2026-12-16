#!/usr/bin/env python3
"""Mesure, pas test : ce que coûte la preuve post-quantique de l'identité des nœuds.

    python3 tests/mesure_pq.py              tout (environ 4 minutes)
    python3 tests/mesure_pq.py --calcul     les coûts unitaires seulement (quelques secondes)

1. Les coûts unitaires, dans ce processus : signer et vérifier en ML-DSA-65, une poignée
   de main complète avec et sans preuve (Python ; le nœud Rust a sa propre mesure :
   cargo run --release -p regam-noeud --example mesure_pq), les octets sur le fil, ce que
   coûte le fichier des empreintes (le regarder, l'écrire) vide et plein, sa taille.
2. Un validateur sous une pluie de poignées de main, sur un vrai réseau de cinq
   validateurs (de vrais processus, un bloc toutes les 0,2 s). Quatre pluies, chacune
   comparée au calme qui la précède : des inconnus qui prouvent une clé, des inconnus
   sans preuve (comme des nœuds d'avant), des preuves fausses, des poignées de main
   commencées et jamais finies. Pour chacune : les blocs faits par le réseau, la plus
   longue attente entre deux blocs, le temps de calcul et la mémoire du validateur visé,
   ce qu'il a écrit dans son journal.
   La même pluie sans preuve est envoyée à un validateur de la version d'avant
   (mineur-v0.9.2) : la différence est ce que la preuve ajoute.

Ce que cette mesure ne dit pas. Tout tourne sur une seule machine : celui qui envoie la
pluie prend du temps de calcul aux validateurs, ce qui noircit le tableau. Les connexions
viennent de la machine elle-même (127.0.0.1), que le nœud ne limite pas (guard.py,
`Guard.exempt`) : cette pluie mesure donc ce que coûtent les poignées de main, PAS les
limites. D'une adresse ordinaire, un nœud n'accepte que deux connexions par seconde (dix
d'affilée), huit à la fois, et cinquante nouvelles connexions par seconde toutes adresses
inconnues confondues ; ces limites ont leurs propres tests (tests/test_pq_disponibilite.py).
Rien ici ne mesure la latence entre des serveurs éloignés.

Chaque poignée de main de la pluie est comptée selon ce que le nœud a fait : « acceptée
(HELLO reçu) » seulement si son premier message chiffré est arrivé et se lit ;
« refusée » s'il a fermé ; « sans réponse en 2 s » et les autres cas à part.

Auteur : Aziz Mernissi
"""
import asyncio
import json
import os
import pathlib
import statistics
import sys
import tempfile
import time
import tracemalloc

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

from regam import noise, pqauth                    # noqa: E402
from regam.chain import Genesis                    # noqa: E402
from regam.crypto import KeyPair                   # noqa: E402
from regam.noise import NoiseXX                    # noqa: E402
from regam.p2p import MSG_HELLO, Peer              # noqa: E402


def each(fn, repeats):
    """Milliseconds for one call of `fn`, the median of `repeats`."""
    times = []
    for _ in range(repeats):
        begun = time.perf_counter()
        fn()
        times.append((time.perf_counter() - begun) * 1000)
    return statistics.median(times)


def unit_costs():
    out = {}
    key = KeyPair.generate()
    digest = bytes(32)
    signature = key.sign(digest)
    out["ML-DSA-65 : faire une clé (ms)"] = each(KeyPair.generate, 100)
    out["ML-DSA-65 : signer (ms)"] = each(lambda: key.sign(digest), 300)
    out["ML-DSA-65 : vérifier (ms)"] = each(lambda: pqauth.verify(key.public, digest, signature), 300)

    def handshake(proof):
        a_key, b_key, a_pq, b_pq = noise.generate_key(), noise.generate_key(), key, key
        a, b = NoiseXX(True, a_key, b"regam/p2p/1"), NoiseXX(False, b_key, b"regam/p2p/1")
        spent = {"appelant": 0.0, "repondeur": 0.0}

        def timed(side, fn):
            begun = time.perf_counter()
            result = fn()
            spent[side] += time.perf_counter() - begun
            return result
        m1 = timed("appelant", a.write)
        timed("repondeur", lambda: b.read(m1))
        if proof:
            m2 = timed("repondeur", lambda: b.write(lambda t: pqauth.make_proof(b_pq, False, t, noise.public_bytes(b_key))))
            timed("appelant", lambda: pqauth.check_proof(a.read(m2), False, a.payload_hash, a.remote_static))
            m3 = timed("appelant", lambda: a.write(lambda t: pqauth.make_proof(a_pq, True, t, noise.public_bytes(a_key))))
            timed("repondeur", lambda: pqauth.check_proof(b.read(m3), True, b.payload_hash, b.remote_static))
        else:
            m2 = timed("repondeur", b.write)
            timed("appelant", lambda: a.read(m2))
            m3 = timed("appelant", a.write)
            timed("repondeur", lambda: b.read(m3))
        return spent, (len(m1), len(m2), len(m3))

    for proof, name in ((False, "sans preuve"), (True, "avec preuve")):
        runs = [handshake(proof) for _ in range(150)]
        for side in ("appelant", "repondeur"):
            out[f"poignée de main {name}, côté {side} (ms)"] = statistics.median(r[0][side] for r in runs) * 1000
        out[f"poignée de main {name} : octets des trois messages"] = runs[0][1]

    # the file of pins: a look when nothing changed, a pin learned, empty and full
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "pq_pins.json")
        for stored in (0, 500, pqauth.MAX_LEARNED):
            if os.path.exists(path):
                os.remove(path)
            learned = {i.to_bytes(32, "big"): bytes([1]) * 32 for i in range(stored)}
            if stored:
                pqauth.write_atomic(path, pqauth.encode_pins({}, learned))
            pins = pqauth.Pins(path)
            out[f"empreintes, {stored} retenues : un regard sans changement (ms)"] = each(pins.refresh, 2000)
            n = iter(range(10 ** 9, 10 ** 9 + 10 ** 6))
            pins.priority = {i.to_bytes(32, "big") for i in range(10 ** 9, 10 ** 9 + 100)}
            out[f"empreintes, {stored} retenues : en retenir une (lecture, écriture, disque) (ms)"] = each(
                lambda: pins.learn(next(n).to_bytes(32, "big"), bytes([2]) * 32), 30)
            other = pqauth.Pins(path)
            pqauth.write_atomic(path, pqauth.encode_pins({}, learned))             # the operator changed the file
            out[f"empreintes, {stored} retenues : un regard après un changement (ms)"] = each(other.refresh, 1)
        out["empreintes : taille du fichier plein (octets)"] = os.path.getsize(path)
        tracemalloc.start()
        before = tracemalloc.take_snapshot()
        full = pqauth.Pins(path)
        after = tracemalloc.take_snapshot()
        tracemalloc.stop()
        out["empreintes : mémoire d'un nœud qui en retient %d (octets)" % len(full.learned)] = sum(
            s.size_diff for s in after.compare_to(before, "filename"))
    return out


# ------------------------------------------------------------------ the rain of handshakes

KINDS = {"preuve": "inconnus qui prouvent une clé", "sans": "inconnus sans preuve (comme un nœud d'avant)",
         "fausse": "preuves fausses", "inachevee": "poignées de main jamais finies"}


async def one_handshake(port, prologue, kind, host="127.0.0.1"):
    """One caller nobody knows: a new node key, a new ML-DSA key. Returns what happened."""
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), 5)
    except (OSError, asyncio.TimeoutError):
        return "pas de connexion"
    peer, key = Peer(reader, writer, True), noise.generate_key()
    try:
        hs = NoiseXX(True, key, prologue)
        peer.write_raw(hs.write())
        if kind == "inachevee":
            await asyncio.sleep(6)                     # the node gives up after 5 seconds
            return "laissée en plan"
        hs.read(await asyncio.wait_for(peer.read_raw(), 10))
        if kind == "preuve":
            payload = lambda t: pqauth.make_proof(KeyPair.generate(), True, t, noise.public_bytes(key))
        elif kind == "fausse":
            payload = bytes([1]) + os.urandom(pqauth.PROOF_LEN - 1)
        else:
            payload = b""
        peer.write_raw(hs.write(payload))
        await writer.drain()
        # What the node does of it. A node that accepts sends its HELLO at once, encrypted
        # with the keys of this handshake: only that counts as accepted. A node that
        # refuses closes. Anything else (no answer in time, an answer that does not
        # decrypt or is not a HELLO) is counted apart, never as accepted.
        peer._tx, peer._rx = hs.send_cipher, hs.recv_cipher
        try:
            mtype, _ = await asyncio.wait_for(peer.read(), 2)
        except (asyncio.IncompleteReadError, ConnectionError):
            return "refusée"
        except asyncio.TimeoutError:
            return "sans réponse en 2 s"
        except Exception:                              # noqa: BLE001 (a record that does not decrypt)
            return "réponse illisible"
        return "acceptée (HELLO reçu)" if mtype == MSG_HELLO else f"autre réponse ({mtype})"
    except (OSError, ValueError, asyncio.TimeoutError, asyncio.IncompleteReadError) as e:
        return type(e).__name__
    finally:
        writer.close()


async def rain(port, prologue, kind, seconds, per_second, host="127.0.0.1"):
    """Callers at `per_second` for `seconds`, to the node at `host`:`port` (another machine
    of a dedicated load test, never one that carries a mainnet validator). Returns what
    happened to each."""
    tasks, begun, sent = [], time.monotonic(), 0
    while time.monotonic() - begun < seconds:
        due = int((time.monotonic() - begun) * per_second) + 1
        while sent < due:
            tasks.append(asyncio.ensure_future(one_handshake(port, prologue, kind, host)))
            sent += 1
        await asyncio.sleep(0.005)
    done = await asyncio.gather(*tasks)
    return {what: done.count(what) for what in sorted(set(done))}


def process_use(pid):
    """(seconds of computing, kilobytes of memory) of a process."""
    with open(f"/proc/{pid}/stat") as f:
        fields = f.read().rsplit(")", 1)[1].split()
    with open(f"/proc/{pid}/status") as f:
        rss = next(int(line.split()[1]) for line in f if line.startswith("VmRSS"))
    return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK"), rss


def watch(net, target, seconds, during=None):
    """What the network and the node `target` do for `seconds`, while `during` (a coroutine) runs."""
    import test_bascule_pq as T                         # noqa: F401
    pid, journal = net.procs[target].pid, os.path.join(net.homes[target], "journal.txt")
    cpu0, _ = process_use(pid)
    log0, first, begun = os.path.getsize(journal), net.height(0), time.monotonic()
    result = asyncio.run(during) if during is not None else time.sleep(seconds)
    spent = time.monotonic() - begun
    time.sleep(max(0.0, seconds - spent))
    spent = time.monotonic() - begun
    tip = net.height(0)
    stamps = [net.block(0, h)["timestamp_ms"] for h in range(first, tip + 1)]
    gaps = [b - a for a, b in zip(stamps, stamps[1:])] or [0]
    cpu1, rss1 = process_use(pid)
    with open(journal, "rb") as f:
        f.seek(log0)
        written = f.read().decode("utf-8", "replace").splitlines()
    return {"secondes": spent, "blocs": tip - first, "blocs_par_s": (tip - first) / spent, "attente_max_ms": max(gaps),
            "calcul_pct": 100 * (cpu1 - cpu0) / spent, "calcul_s": cpu1 - cpu0, "memoire_ko": rss1,
            "lignes": len([line for line in written if "bloc #" not in line]), "pluie": result}


def flood(seconds=15, per_second=60, versions=("0.9.5", "avant")):
    import test_bascule_pq as T
    rows = []
    for version in versions:
        tmp = pathlib.Path(tempfile.mkdtemp(prefix="regam-pluie-"))
        old = T.old_code(tmp)
        code = {"avant": old, "0.9.5": ROOT}[version]
        running = []
        net = T.Network(tmp, running, old)
        try:
            for i in range(T.VALIDATORS):
                net.start(i, code)
            net.together()
            net.advance(range(T.VALIDATORS), 15)
            genesis = Genesis.from_json(open(os.path.join(net.dir, "genesis.json")).read())
            prologue = b"regam/p2p/1" + genesis.header(genesis.build_state(0)).hash
            target, port = 2, net.base + 2 * 2
            kinds = list(KINDS) if version == "0.9.5" else ["sans", "inachevee"]
            for kind in kinds:
                calm = watch(net, target, seconds)
                wet = watch(net, target, seconds, rain(port, prologue, kind, seconds, per_second))
                net.same_chain()
                rows.append((version, kind, calm, wet))
                done = sum(wet["pluie"].values())
                extra = max(wet["calcul_s"] - calm["calcul_s"] * wet["secondes"] / calm["secondes"], 0.0)
                print(f"{version:6s} | {KINDS[kind]:44s} | {done / wet['secondes']:5.1f}/s {wet['pluie']} | "
                      f"blocs/s : {calm['blocs_par_s']:.2f} au calme, {wet['blocs_par_s']:.2f} sous la pluie | "
                      f"plus longue attente : {calm['attente_max_ms']} ms, {wet['attente_max_ms']} ms | "
                      f"calcul du nœud visé : {calm['calcul_pct']:.0f} %, {wet['calcul_pct']:.0f} % d'un cœur "
                      f"(+{1000 * extra / max(done, 1):.1f} ms par poignée) | mémoire {calm['memoire_ko'] // 1024} Mo, "
                      f"{wet['memoire_ko'] // 1024} Mo | lignes au journal : {calm['lignes']}, {wet['lignes']}", flush=True)
            assert all(net.status(i)["validators"] == T.VALIDATORS for i in range(T.VALIDATORS))
            banned = json.loads(T.get(net.base + 2 * target + 1, "/peers")[2])["banned"]
            print(f"{version:6s} | les cinq validateurs siègent toujours ; adresses bannies par le nœud visé : {banned}")
        finally:
            for p in running:
                p.terminate()
            for p in running:
                p.wait(timeout=20)
    return rows


def main():
    print("machine :", os.cpu_count(), "cœurs ;", sys.version.split()[0], "; cryptography",
          __import__("cryptography").__version__)
    for name, value in unit_costs().items():
        print(f"{name:78s} {value if isinstance(value, (tuple, int)) else round(value, 3)}")
    if "--calcul" not in sys.argv:
        print()
        flood()


if __name__ == "__main__":
    main()
