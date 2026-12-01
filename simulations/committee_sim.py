"""REGAM - committee simulator (white paper chapters 4, 7, 11, 14 and 15).

Checks, by exact calculation AND by Monte Carlo, how often a randomly drawn
validator committee is blocked (attackers can stop the vote), split (attackers
who vote twice can have two blocks finalized) or forged (attackers alone can
finalize a block), and what an attack costs in locked capital.

Run:  python3 simulations/committee_sim.py
      python3 simulations/committee_sim.py --trials 200000 --seed 7
      python3 simulations/committee_sim.py --trials 20000 --whale-trials 300   (quick)
      python3 simulations/committee_sim.py --v02

By default a block needs MORE than 2/3 of the votes: the rule the code applies
(regam/consensus.py) and the one of the white paper since v0.3. These are the
figures of its chapters 11 and 14. With --v02 a block needs "2/3 of the votes
or more", as the white paper v0.2 worded it; its chapter 15 compares the two.
They differ when the committee size is a multiple of 3 (21 and 51 seats): with
the rule of the code, one seat less is enough to block. --v02 also prints the
table of v0.2 on identities sharing one seat each.

Author: Aziz Mernissi
"""
import argparse
import random
from math import ceil, comb

COMMITTEE_SIZES = (21, 51, 101, 201, 301, 501)
ATTACKER_SHARES = (0.10, 0.20, 0.25, 0.30)
SPLITS = (5, 10, 25, 100)


def thresholds(n: int, strict: bool = True):
    # votes needed to finalize a block
    need = 2 * n // 3 + 1 if strict else ceil(2 * n / 3)
    halt_at = n - need + 1         # attackers >= this many seats block the chain
    forge_at = need                # attackers >= this many seats can forge
    return halt_at, forge_at


def fork_at(n: int, strict: bool = True) -> int:
    """Seats that two finality certificates of one height always share. Members
    holding that many seats, if they vote twice, can have two different blocks
    finalized (and lose their deposit: a double vote is provable)."""
    _, need = thresholds(n, strict)
    return 2 * need - n


def seat_cost(honest_validators: int = 21, honest_deposit: int = 100_000,
              min_deposit: int = 1_000, max_entries: int = 100) -> dict:
    """Deposit (in REGAM) an attacker must lock to block the chain, or to finalize
    a block alone, when every candidate sits (no draw), under two voting rules:
    one seat per identity (white paper v0.2) or one vote per `min_deposit` locked."""
    def smallest(honest: int, alone: bool) -> int:
        k = 1
        while True:
            halt_at, forge_at = thresholds(honest + k)
            if k >= (forge_at if alone else halt_at):
                return k
            k += 1
    votes = honest_validators * min(honest_deposit // min_deposit, max_entries)
    return {
        "honest": honest_validators * honest_deposit,
        "seat_block": smallest(honest_validators, False) * min_deposit,
        "seat_forge": smallest(honest_validators, True) * min_deposit,
        "share_block": smallest(votes, False) * min_deposit,
        "share_forge": smallest(votes, True) * min_deposit,
    }


def binom_tail(n: int, p: float, k: int) -> float:
    return sum(comb(n, i) * p ** i * (1 - p) ** (n - i) for i in range(k, n + 1))


def monte_carlo(n: int, p: float, trials: int, rng: random.Random, strict: bool = True):
    """Stake-weighted draw with replacement: each seat is an attacker with prob p."""
    halt_at, forge_at = thresholds(n, strict)
    halted = forged = 0
    for _ in range(trials):
        bad = sum(1 for _ in range(n) if rng.random() < p)
        halted += bad >= halt_at
        forged += bad >= forge_at
    return halted / trials, forged / trials


def whale_case(n: int, trials: int, rng: random.Random, population=2000,
               whale_count=5, whale_share=0.25, strict: bool = True):
    """Finite population drawn WITHOUT replacement, stake-weighted, where an
    attacker controls a few whales holding `whale_share` of all stake."""
    halt_at, _ = thresholds(n, strict)
    stakes = [whale_share / whale_count] * whale_count + \
             [(1 - whale_share) / (population - whale_count)] * (population - whale_count)
    halted = 0
    for _ in range(trials):
        pool = list(range(population))
        w = stakes[:]
        bad = 0
        for _ in range(n):
            r = rng.random() * sum(w)
            acc = 0.0
            for i, wi in zip(pool, w):
                acc += wi
                if acc >= r:
                    break
            idx = pool.index(i)
            bad += i < whale_count
            pool.pop(idx)
            w.pop(idx)
        halted += bad >= halt_at
    return halted / trials


def attack_cost(honest_identities: int, deposits, supply=1_000_000_000,
                puzzle_seconds=10):
    """Capital and work needed to hold 1/3 of identity weight."""
    attackers = ceil(honest_identities / 2)  # a / (a + h) = 1/3  ->  a = h / 2
    rows = []
    for d in deposits:
        capital = attackers * d
        cpu_hours = attackers * puzzle_seconds / 3600
        rows.append((d, attackers, capital, 100 * capital / supply, cpu_hours))
    return rows


def _pct(value: float, digits: int) -> str:
    return f"{100 * value:.{digits}f} %".replace(".", ",")


def _count(value: float) -> str:
    return f"{value:,.0f}".replace(",", " ")


def main():
    ap = argparse.ArgumentParser(description="Simulateur du comité de validateurs REGAM")
    ap.add_argument("--trials", type=int, default=100_000)
    ap.add_argument("--whale-trials", type=int, default=2_000)
    ap.add_argument("--seed", type=int, default=2026)
    ap.add_argument("--v02", action="store_true",
                    help="ancienne règle du white paper v0.2 : 2/3 des votes ou plus")
    args = ap.parse_args()
    rng = random.Random(args.seed)
    strict = not args.v02
    rule = "plus de 2/3 des votes (code et white paper v0.3, chapitres 11 et 14)" if strict \
        else "2/3 des votes ou plus (white paper v0.2)"

    print("=" * 76)
    print(f"Règle de finalité : {rule}")
    print("=" * 76)
    print("1. Comité bloqué ou falsifié pendant une époque (calcul exact | simulation)")
    print("=" * 76)
    print(f"{'comité':>7} {'attaquant':>10} {'voix pour bloquer':>18} {'bloqué (exact)':>15} "
          f"{'bloqué (simulé)':>16} {'deux blocs (exact)':>19} {'falsifié (exact)':>17}")
    for n in COMMITTEE_SIZES:
        halt_at, forge_at = thresholds(n, strict)
        for p in ATTACKER_SHARES:
            exact_h = binom_tail(n, p, halt_at)
            exact_2 = binom_tail(n, p, fork_at(n, strict))
            exact_f = binom_tail(n, p, forge_at)
            mc_h, _ = monte_carlo(n, p, args.trials, rng, strict)
            print(f"{n:>7} {_pct(p, 0):>10} {halt_at:>18} {_pct(exact_h, 4):>15} "
                  f"{_pct(mc_h, 4):>16} {_pct(exact_2, 4):>19} {_pct(exact_f, 5):>17}")
        print()

    print("=" * 76)
    print("2. Sans tirage : dépôt qu'un attaquant doit bloquer quand tous les candidats")
    print("   siègent, face à 21 validateurs honnêtes de 100 000 REGAM chacun")
    print("=" * 76)
    c = seat_cost()
    print(f"{'règle de vote':>32} {'pour bloquer':>16} {'pour finaliser seul':>21}")
    print(f"{'un siège par identité (v0.2)':>32} {_count(c['seat_block']) + ' REGAM':>16} "
          f"{_count(c['seat_forge']) + ' REGAM':>21}")
    print(f"{'une voix par part de dépôt':>32} {_count(c['share_block']) + ' REGAM':>16} "
          f"{_count(c['share_forge']) + ' REGAM':>21}")
    print(f"Lecture : les validateurs honnêtes ont bloqué {_count(c['honest'])} REGAM. Avec un siège par")
    print("identité, un siège coûte le dépôt minimum. Avec une voix par part de dépôt, il")
    print("faut bloquer la moitié des dépôts honnêtes pour arrêter la chaîne, et plus du")
    print("double pour finaliser seul.")
    print()

    if args.v02:
        print("=" * 76)
        print("2 bis. White paper v0.2 : 25 % des mises réparties sur k identités")
        print("   (un siège par identité, tirage pondéré par la mise, 2 000 identités)")
        print("=" * 76)
        print(f"{'comité':>7} " + " ".join(f"{'k=' + str(k):>10}" for k in SPLITS))
        for n in (21, 51, 101):
            cells = [whale_case(n, args.whale_trials, rng, whale_count=k, strict=strict)
                     for k in SPLITS]
            print(f"{n:>7} " + " ".join(f"{_pct(c, 2):>10}" for c in cells))
        print()

    print("=" * 76)
    print("3. Coût pour détenir 1/3 du poids des identités (100 000 identités honnêtes)")
    print("=" * 76)
    print(f"{'dépôt':>12} {'identités':>10} {'capital bloqué':>18} {'part du supply':>15} "
          f"{'heures de CPU par époque':>25}")
    for d, a, cap, pct, cpu in attack_cost(100_000, (100, 1_000, 10_000)):
        print(f"{_count(d) + ' REGAM':>12} {_count(a):>10} {_count(cap) + ' REGAM':>18} "
              f"{_pct(pct / 100, 2):>15} {f'{cpu:.1f}'.replace('.', ','):>25}")
    print()
    print("Lecture : le travail du puzzle est presque gratuit (environ 139 heures de")
    print("processeur par époque). La sécurité contre les fausses identités repose donc sur")
    print("le DÉPÔT BLOQUÉ, et seulement si le REGAM a une vraie valeur (white paper, chapitre 10).")


if __name__ == "__main__":
    main()
