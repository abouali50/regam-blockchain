#!/usr/bin/env python3
"""Pose les mêmes questions à un nœud Python et au nœud Rust qui le suit, et compare les réponses.

    python3 deploy/comparer-api-rust.py http://127.0.0.1:26601 http://127.0.0.1:40123
                                        (le nœud Python)       (le nœud Rust)

Les deux nœuds ne font que répondre : rien n'est envoyé à la chaîne. Les questions : l'état
de la chaîne, le comité, le compte et les informations de minage de chaque validateur et des
comptes vus dans les derniers blocs, et les derniers blocs eux-mêmes.

La comparaison se fait octet pour octet, sauf pour ce qui dépend du nœud lui-même : s'il est
validateur, ses pairs, les durées qu'il mesure. La chaîne avance pendant qu'on interroge :
une série de questions n'est retenue que si les deux nœuds étaient au même bloc au début et
à la fin ; sinon elle est refaite.

Sortie : 0 si une série complète est identique, 1 s'il reste des différences, 2 si aucune
série n'a pu être faite sur un bloc stable. N'utilise que la bibliothèque standard.

Auteur : Aziz Mernissi
"""
import json
import sys
import time
import urllib.error
import urllib.request

OWN = {"is_validator", "peers", "known_addresses"}      # what depends on the node itself
MEASURED = {"exec_ms", "gas_used", "exec_source"}       # timings a node takes for itself
BLOCKS = 30                                             # blocks asked for, from the tip down


def get(base, path):
    try:
        with urllib.request.urlopen(base + path, timeout=10) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def series(py, rs):
    """One series of questions. None if the chain moved meanwhile; else (height,
    number of answers compared, differences)."""
    start = [json.loads(get(node, "/status")[1]) for node in (rs, py)]
    if start[0]["height"] != start[1]["height"]:
        return None
    top = start[0]["height"]
    differences, compared = [], 0

    def same(path, strip=()):
        nonlocal compared
        a, b = get(py, path), get(rs, path)
        compared += 1
        if strip and a[0] == b[0] == 200:
            ja, jb = json.loads(a[1]), json.loads(b[1])
            ok = list(ja) == list(jb) and all(ja[k] == jb[k] for k in ja if k not in strip)
        else:
            ok = a == b
        if not ok:
            differences.append((path, a[1][:600].decode("utf-8", "replace"), b[1][:600].decode("utf-8", "replace")))
        return json.loads(b[1]) if b[0] == 200 else {}

    same("/status", OWN)
    committee = same("/validators")
    addresses = [v["address"] for v in committee.get("validators", [])]
    addresses += [v["address"] for v in committee.get("excluded", [])]
    for height in range(top - 1, max(top - 1 - BLOCKS, 0), -1):
        if get(rs, f"/block/{height}")[0] != 200:
            break                                        # the Rust node holds no older block: it says so
        block = same(f"/block/{height}", MEASURED)
        if not block:
            break
        addresses.append(block["proposer"])
        for tx in block["txs"]:
            addresses += [tx["from"], tx["to"]]
    same(f"/block/{top + 1000}")                         # no such block: the same refusal
    same("/account/RG00")                                # not an address: the same refusal
    for address in list(dict.fromkeys(addresses))[:40]:
        same(f"/account/{address}")
        same(f"/mining/{address}")
    end = [json.loads(get(node, "/status")[1])["height"] for node in (rs, py)]
    if end != [top, top]:
        return None
    return top, compared, differences


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    py, rs = (url.rstrip("/") for url in sys.argv[1:])
    last = None
    for attempt in range(20):
        if attempt:
            time.sleep(0.5)
        try:
            done = series(py, rs)
        except (OSError, ValueError, KeyError) as e:
            print(f"API : un des deux nœuds ne répond pas ({e})")
            return 2
        if done is None:
            continue
        last = done
        if not done[2]:
            print(f"API : {done[1]} réponses comparées au bloc {done[0]}, les mêmes pour le nœud Python "
                  f"et le nœud Rust")
            return 0
        if attempt >= 6:
            break
    if last is None:
        print("API : aucune série de questions n'a pu être faite sur un bloc stable")
        return 2
    print(f"API : {len(last[2])} réponses différentes sur {last[1]} au bloc {last[0]}")
    for path, a, b in last[2][:8]:
        print(f"  {path}\n    Python : {a}\n    Rust   : {b}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
