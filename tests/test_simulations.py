"""The committee simulator recomputes the tables of the white paper (chapters 11 and 14)."""
import os
import random
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "simulations"))

import committee_sim as sim  # noqa: E402

from regam.consensus import quorum  # noqa: E402

# White paper, chapter 11: probability (in %) that an epoch is blocked.
CHAPTER_11 = {
    21: {0.10: 0.06, 0.20: 4.3, 0.25: 13.0, 0.30: 27.7},
    51: {0.10: 0.0001, 0.20: 0.79, 0.25: 6.6, 0.30: 24.7},
    101: {0.20: 0.09, 0.25: 3.2, 0.30: 24.1},
}


def test_exact_calculation_gives_the_table_of_chapter_11():
    for n, row in CHAPTER_11.items():
        halt_at, _ = sim.thresholds(n)
        for share, expected in row.items():
            value = 100 * sim.binom_tail(n, share, halt_at)
            digits = len(str(expected).split(".")[1])
            assert round(value, digits) == expected, (n, share, value)
    assert 100 * sim.binom_tail(101, 0.10, sim.thresholds(101)[0]) < 0.0001
    # forging a block (2/3 of the seats) stays below 0.06 % even with 30 % of the stake
    assert all(100 * sim.binom_tail(n, 0.30, sim.thresholds(n)[1]) < 0.06
               for n in sim.COMMITTEE_SIZES)
    assert sim.thresholds(21) == (8, 14)                 # "il en faut 8" (chapter 14)


def test_strict_rule_is_the_one_the_chain_applies():
    for n in (4, 21, 51, 101):
        halt_at, forge_at = sim.thresholds(n, strict=True)
        assert forge_at == quorum(n) and halt_at == n - quorum(n) + 1
    # one seat less blocks a committee whose size is a multiple of 3; 101 is unchanged
    assert sim.thresholds(21, True)[0] == 7 and sim.thresholds(51, True)[0] == 17
    assert sim.thresholds(101, True) == sim.thresholds(101)
    assert round(100 * sim.binom_tail(21, 0.25, 7), 1) == 25.6


def test_monte_carlo_agrees_with_the_exact_calculation():
    rng = random.Random(7)
    for n, share in ((21, 0.25), (51, 0.30)):
        exact = sim.binom_tail(n, share, sim.thresholds(n)[0])
        simulated, forged = sim.monte_carlo(n, share, 20_000, rng)
        assert abs(simulated - exact) < 0.012 and forged < 0.005


def test_few_big_identities_cannot_block_a_committee():
    rng = random.Random(3)
    # 5 identities hold 25 % of the stake: 5 seats at most, and 8 are needed
    assert sim.whale_case(21, 40, rng, whale_count=5) == 0.0
    # spread over 100 identities, the same stake does block some epochs
    assert sim.whale_case(21, 150, rng, whale_count=100) > 0.0


def test_attack_cost_table_of_chapter_14():
    rows = sim.attack_cost(100_000, (100, 1_000, 10_000))
    assert [(d, a, cap, pct) for d, a, cap, pct, _ in rows] == [
        (100, 50_000, 5_000_000, 0.5), (1_000, 50_000, 50_000_000, 5.0),
        (10_000, 50_000, 500_000_000, 50.0)]
    assert all(round(cpu) == 139 for *_, cpu in rows)
    out = subprocess.run([sys.executable, "simulations/committee_sim.py", "--trials", "2000",
                          "--whale-trials", "3"], cwd=ROOT, capture_output=True, text=True,
                         timeout=120)
    assert out.returncode == 0, out.stderr
    assert "12,9913 %" in out.stdout and "138,9" in out.stdout and "50 000 000 RGC" in out.stdout
