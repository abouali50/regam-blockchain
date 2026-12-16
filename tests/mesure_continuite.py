#!/usr/bin/env python3
"""Mesure, pas test : combien de temps les blocs attendent-ils quand on relance un
validateur, avec et sans changement de version ?

    python3 tests/mesure_continuite.py [répétitions]        (3 par défaut, environ 2 min chacune)

Cinq validateurs à voix égales, de vrais processus, un bloc toutes les 0,2 s (comme
tests/test_bascule_pq.py). Chaque validateur est arrêté, les quatre autres font cinq
blocs, il est relancé, et on passe au suivant. Trois cas, l'un après l'autre :

    avant -> avant     relancé avec la version des validateurs du mainnet (mineur-v0.9.2)
    0.9.5 -> 0.9.5     relancé avec cette version
    avant -> 0.9.5     LA MISE À JOUR : arrêté en version d'avant, relancé avec celle-ci

Pour chaque cas : le nombre de blocs, l'attente médiane entre deux blocs, la plus longue,
et le nombre de tours de consensus manqués (un tour manqué dure 3,2 s : c'est le délai
après lequel les validateurs renoncent à une proposition qui ne vient pas, par exemple
parce que c'était le tour du validateur arrêté ; les tours suivants s'allongent d'une
seconde chacun). Les tours manqués sont comptés à part selon qu'ils tombent pendant
l'arrêt d'un validateur ou après son retour.

    python3 tests/mesure_continuite.py --quatre-sur-cinq [répétitions]

Seconde mesure, sans aucune relance : quatre validateurs sur cinq tournent (le cinquième
n'est jamais lancé) et font soixante blocs, tous en version d'avant, tous en 0.9.5, ou deux
et deux. Un tour est manqué chaque fois que c'est celui de l'absent : la question est de
savoir si un réseau où les deux versions sont mêlées en manque davantage.

Ce que cette mesure ne dit pas : rien sur de vrais serveurs éloignés. Tout tourne sur
une seule machine, où lancer un processus Python prend du temps aux quatre autres.

Auteur : Aziz Mernissi
"""
import os
import pathlib
import statistics
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

import test_bascule_pq as T      # noqa: E402

CASES = (("avant -> avant", "avant", "avant"), ("0.9.5 -> 0.9.5", "0.9.5", "0.9.5"),
         ("avant -> 0.9.5 (mise à jour)", "avant", "0.9.5"))


def rounds(gap_ms):
    """How many rounds were missed before a block that came `gap_ms` after the one before."""
    missed, wait = 0, 3_200
    while gap_ms >= wait - 300:
        missed, gap_ms, wait = missed + 1, gap_ms - wait, wait + 1_000
    return missed


def run(before, after):
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="regam-continuite-"))
    old = T.old_code(tmp)
    code = {"avant": old, "0.9.5": ROOT}
    running, n = [], T.VALIDATORS
    net = T.Network(tmp, running, old)
    try:
        for i in range(n):
            net.start(i, code[before])
        net.together()
        net.advance(range(n), 10)
        first, down, back = net.height(0), [], []
        for i in range(n):
            stopped = time.time()
            net.stop(i)
            net.advance([j for j in range(n) if j != i], 5)
            down.append((stopped * 1000, time.time() * 1000))
            net.start(i, code[after])
            back.append(net.together())
        net.advance(range(n), 10)
        tip = net.same_chain()
        stamps = [net.block(0, h)["timestamp_ms"] for h in range(first, tip + 1)]
        gaps = [(b - a, a) for a, b in zip(stamps, stamps[1:])]
        missed_down = sum(rounds(g) for g, at in gaps if any(s - 500 <= at <= e for s, e in down))
        missed_up = sum(rounds(g) for g, at in gaps if not any(s - 500 <= at <= e for s, e in down))
        return {"blocs": len(gaps), "mediane": statistics.median(g for g, _ in gaps), "max": max(g for g, _ in gaps),
                "arret": missed_down, "retour": missed_up, "revenu": max(back)}
    finally:
        for p in running:
            p.terminate()
        for p in running:
            p.wait(timeout=20)


def four_of_five(versions, heights=60):
    """Four validators of five run (the fifth is never started), in the versions given,
    until `heights` more blocks are made. No restart at all: only what a network that
    runs with one validator absent misses, by version. Returns the rounds missed and
    the smallest number of peers any of the four ever had (3: no connection was lost)."""
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="regam-continuite-"))
    old = T.old_code(tmp)
    code = {"avant": old, "0.9.5": ROOT}
    running = []
    net = T.Network(tmp, running, old)
    try:
        for i, version in enumerate(versions):
            net.start(i, code[version])
        T.wait_for(lambda: all(net.peers(i) == 3 for i in range(4)) and net.height(0) >= 5, 90)
        first, fewest = net.height(0), 3
        while net.height(0) < first + heights:
            fewest = min([fewest] + [net.peers(i) for i in range(4)])
            time.sleep(0.5)
        tip = first + heights
        stamps = [net.block(0, h)["timestamp_ms"] for h in range(first, tip + 1)]
        assert len({net.block(i, tip)["hash"] for i in range(4)}) == 1
        gaps = [b - a for a, b in zip(stamps, stamps[1:])]
        return sum(rounds(g) for g in gaps), max(gaps), fewest
    finally:
        for p in running:
            p.terminate()
        for p in running:
            p.wait(timeout=20)


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--quatre-sur-cinq":
        repeats = int(sys.argv[2]) if len(sys.argv) > 2 else 2
        mixes = (("4 avant", ["avant"] * 4), ("4 en 0.9.5", ["0.9.5"] * 4),
                 ("2 avant + 2 en 0.9.5", ["avant", "0.9.5", "avant", "0.9.5"]))
        totals = {name: [] for name, _ in mixes}
        for number in range(1, repeats + 1):
            for name, versions in mixes:
                missed, longest, fewest = four_of_five(versions)
                totals[name].append(missed)
                print(f"essai {number} | {name:22s} | 60 blocs à quatre sur cinq | tours manqués : {missed} | "
                      f"plus longue attente {longest / 1000:.1f} s | pairs : jamais moins de {fewest}", flush=True)
        print()
        for name, missed in totals.items():
            print(f"{name:22s} | tours manqués pour 60 blocs : {missed} (moyenne {statistics.mean(missed):.1f})")
        return
    repeats = int(sys.argv[1]) if len(sys.argv) > 1 else 3
    totals = {name: [] for name, _, _ in CASES}
    for number in range(1, repeats + 1):
        for name, before, after in CASES:
            r = run(before, after)
            totals[name].append(r)
            print(f"essai {number} | {name:28s} | {r['blocs']:3d} blocs | médiane {r['mediane']:.0f} ms | "
                  f"max {r['max'] / 1000:5.1f} s | tours manqués : {r['arret']} pendant un arrêt, "
                  f"{r['retour']} hors arrêt | retour en {r['revenu']:.1f} s au plus", flush=True)
    print()
    for name, runs in totals.items():
        missed = [r["arret"] + r["retour"] for r in runs]
        print(f"{name:28s} | {len(runs)} essais, {5 * len(runs)} relances | tours manqués par essai : "
              f"{missed} (moyenne {statistics.mean(missed):.1f}) dont hors arrêt {sum(r['retour'] for r in runs)} | "
              f"plus longue attente {max(r['max'] for r in runs) / 1000:.1f} s")


if __name__ == "__main__":
    main()
