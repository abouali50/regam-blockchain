"""REGAM - committee simulator (white paper chapters 4, 7, 11 and 14).

Checks, by exact calculation AND by Monte Carlo, how often a randomly drawn
validator committee is blocked (attackers can stop the vote) or forged
(attackers alone can finalize a block), and what an attack costs in locked capital.

Run:  python3 simulations/committee_sim.py
      python3 simulations/committee_sim.py --trials 200000 --seed 7
      python3 simulations/committee_sim.py --trials 20000 --whale-trials 300   (quick)
      python3 simulations/committee_sim.py --v02

By default a block needs MORE than 2/3 of the votes: the rule the code applies
(regam/consensus.py) and the one of the white paper since v0.3. These are the
figures of its chapters 11 and 14. With --v02 a block needs "2/3 of the votes
or more", as the white paper v0.2 worded it; its chapter 15 compares the two.
They differ when the committee size is a multiple of 3 (21 and 51 seats): with
the rule of the code, one seat less is enough to block.

Author: Aziz Mernissi
"""
import argparse
import random
from math import ceil, comb

COMMITTEE_SIZES = (21, 51, 101)
ATTACKER_SHARES = (0.10, 0.20, 0.25, 0.30)
SPLITS = (5, 10, 25, 100)


def thresholds(n: int, strict: bool = True):
    # votes needed to finalize a block
    need = 2 * n // 3 + 1 if strict else ceil(2 * n / 3)
    halt_at = n - need + 1         # attackers >= this many seats block the chain
    forge_at = need                # attackers >= this many seats can forge
    return halt_at, forge_at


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
    print(f"{'comité':>7} {'attaquant':>10} {'sièges pour bloquer':>20} {'bloqué (exact)':>15} "
          f"{'bloqué (simulé)':>16} {'falsifié (exact)':>17}")
    for n in COMMITTEE_SIZES:
        halt_at, forge_at = thresholds(n, strict)
        for p in ATTACKER_SHARES:
            exact_h = binom_tail(n, p, halt_at)
            exact_f = binom_tail(n, p, forge_at)
            mc_h, _ = monte_carlo(n, p, args.trials, rng, strict)
            print(f"{n:>7} {_pct(p, 0):>10} {halt_at:>20} {_pct(exact_h, 4):>15} "
                  f"{_pct(mc_h, 4):>16} {_pct(exact_f, 5):>17}")
        print()

    print("=" * 76)
    print("2. L'attaquant détient 25 % des mises, réparties sur k identités")
    print("   (un siège par identité, tirage pondéré par la mise, 2 000 identités)")
    print("=" * 76)
    print(f"{'comité':>7} " + " ".join(f"{'k=' + str(k):>10}" for k in SPLITS))
    for n in COMMITTEE_SIZES:
        cells = [whale_case(n, args.whale_trials, rng, whale_count=k, strict=strict)
                 for k in SPLITS]
        print(f"{n:>7} " + " ".join(f"{_pct(c, 2):>10}" for c in cells))
    print("Lecture : avec un siège par identité, quelques grosses identités ne peuvent pas")
    print("bloquer un comité (k sièges au plus). Répartir les mises sur plus d'identités")
    print("augmente le risque : d'où le dépôt minimum et le puzzle par identité.")
    print()

    print("=" * 76)
    print("3. Coût pour détenir 1/3 du poids des identités (100 000 identités honnêtes)")
    print("=" * 76)
    print(f"{'dépôt':>12} {'identités':>10} {'capital bloqué':>18} {'part du supply':>15} "
          f"{'heures de CPU par époque':>25}")
    for d, a, cap, pct, cpu in attack_cost(100_000, (100, 1_000, 10_000)):
        print(f"{_count(d) + ' RGC':>12} {_count(a):>10} {_count(cap) + ' RGC':>18} "
              f"{_pct(pct / 100, 2):>15} {f'{cpu:.1f}'.replace('.', ','):>25}")
    print()
    print("Lecture : le travail du puzzle est presque gratuit (environ 139 heures de")
    print("processeur par époque). La sécurité contre les fausses identités repose donc sur")
    print("le DÉPÔT BLOQUÉ, et seulement si le RGC a une vraie valeur (white paper, chapitre 10).")


if __name__ == "__main__":
    main()
