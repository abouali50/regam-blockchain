"""The committee simulator recomputes the tables of the white paper (chapters 11 and 14)."""
import os
import random
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "simulations"))

import committee_sim as sim  # noqa: E402

from regam.config import UNIT, Params  # noqa: E402
from regam.consensus import quorum  # noqa: E402
from regam.crypto import KeyPair  # noqa: E402
from regam.state import draw_committee  # noqa: E402

# White paper v0.3, chapter 11: probability (in %) that a drawn committee is blocked.
CHAPTER_11 = {
    21: {0.10: 0.33, 0.20: 10.9, 0.25: 25.6, 0.30: 44.9},
    101: {0.20: 0.09, 0.25: 3.2, 0.30: 24.1},
    201: {0.20: 0.0006, 0.25: 0.50, 0.30: 17.0},
    301: {0.25: 0.055, 0.30: 10.1},
    501: {0.25: 0.0018, 0.30: 5.8},
}
BELOW_ONE_IN_A_MILLION = ((101, 0.10), (201, 0.10), (301, 0.10), (501, 0.10),
                          (301, 0.20), (501, 0.20))          # "moins de 0,0001 %"
# Chapter 15, point 5: the rule of the code for the committees v0.2 worked with.
CHAPTER_15 = {
    21: {0.10: 0.33, 0.20: 10.9, 0.25: 25.6, 0.30: 44.9},
    51: {0.20: 1.8, 0.25: 11.5, 0.30: 35.1},
}
# White paper v0.2 counted "2/3 of the votes or more"; chapter 15 keeps its figures to compare.
WHITE_PAPER_V02 = {
    21: {0.10: 0.06, 0.20: 4.3, 0.25: 13.0, 0.30: 27.7},
    51: {0.20: 0.79, 0.25: 6.6, 0.30: 24.7},
}


def check_table(table, strict):
    for n, row in table.items():
        halt_at, _ = sim.thresholds(n, strict)
        for share, expected in row.items():
            value = 100 * sim.binom_tail(n, share, halt_at)
            digits = len(str(expected).split(".")[1])
            assert round(value, digits) == expected, (n, share, value)


def test_exact_calculation_gives_the_table_of_chapter_11():
    check_table(CHAPTER_11, strict=True)
    check_table(CHAPTER_15, strict=True)
    for n, share in BELOW_ONE_IN_A_MILLION:
        assert 100 * sim.binom_tail(n, share, sim.thresholds(n)[0]) < 0.0001
    # forging a block (more than 2/3 of the votes) stays below 0.02 % even with 30 % of the stake
    assert all(100 * sim.binom_tail(n, 0.30, sim.thresholds(n)[1]) < 0.02
               for n in sim.COMMITTEE_SIZES)
    # "il se bloque avec 7 voix malhonnêtes sur 21, 34 sur 101 ou 67 sur 201"
    assert [sim.thresholds(n)[0] for n in (21, 101, 201)] == [7, 34, 67]
    # with 201 votes and 20 % of the deposits: "moins d'un comité sur 150 000"
    assert sim.binom_tail(201, 0.20, 67) < 1 / 150_000
    assert round(1 / sim.binom_tail(201, 0.25, 67), -2) == 200      # "un comité sur 200"


def test_two_final_blocks_need_a_little_more_than_a_third_of_the_votes():
    # two quorums always share these votes: "9 voix sur 21, 69 sur 201" (chapter 15, point 6)
    assert sim.fork_at(21) == 9 and sim.fork_at(201) == 69
    for n in sim.COMMITTEE_SIZES:
        assert sim.fork_at(n) == 2 * quorum(n) - n and 3 * sim.fork_at(n) > n
    assert sim.binom_tail(201, 0.20, 69) < 1 / 600_000
    assert sim.fork_at(21, strict=False) == 7                # v0.2: exactly one third


def test_a_seat_per_identity_made_a_seat_cost_the_minimum_deposit():
    """Chapter 14: what the lottery of the code gives today, against the rule kept."""
    p = Params()
    honest = {KeyPair.generate().address: 100_000 * UNIT for _ in range(21)}

    def seats(k):
        bad = {KeyPair.generate().address: p.min_deposit for _ in range(k)}
        committee = draw_committee({**honest, **bad}, b"\x05" * 32, p)
        return sum(a in bad for a in committee), len(committee)

    for k, blocks, alone in ((10, False, False), (11, True, False), (42, True, False),
                             (43, True, True)):
        held, n = seats(k)
        assert (held >= n - quorum(n) + 1, held >= quorum(n)) == (blocks, alone), k
    assert sim.seat_cost() == {"honest": 2_100_000, "seat_block": 11_000, "seat_forge": 43_000,
                               "share_block": 1_050_000, "share_forge": 4_201_000}


def test_default_rule_is_the_one_the_chain_applies():
    for n in (4, 21, 51, 101):
        halt_at, forge_at = sim.thresholds(n)
        assert forge_at == quorum(n) and halt_at == n - quorum(n) + 1
    assert sim.thresholds(21) == (7, 15)                 # "15 voix sur 21" (chapter 4)


def test_rule_of_white_paper_v02_gives_the_comparison_of_chapter_15():
    check_table(WHITE_PAPER_V02, strict=False)
    # with "2/3 or more", one more seat was needed to block a committee whose size is a
    # multiple of 3; a committee of 101 is the same under both rules
    assert sim.thresholds(21, False) == (8, 14) and sim.thresholds(51, False)[0] == 18
    assert sim.thresholds(101, False) == sim.thresholds(101)


def test_monte_carlo_agrees_with_the_exact_calculation():
    rng = random.Random(7)
    for n, share in ((21, 0.25), (51, 0.30)):
        exact = sim.binom_tail(n, share, sim.thresholds(n)[0])
        simulated, forged = sim.monte_carlo(n, share, 20_000, rng)
        assert abs(simulated - exact) < 0.012 and forged < 0.005


def test_few_big_identities_cannot_block_a_committee():
    rng = random.Random(3)
    # 5 identities hold 25 % of the stake: 5 seats at most, and 7 are needed
    assert sim.whale_case(21, 40, rng, whale_count=5) == 0.0
    # spread over 100 identities, the same stake does block some epochs
    assert sim.whale_case(21, 150, rng, whale_count=100) > 0.0


def test_attack_cost_table_of_chapter_14():
    rows = sim.attack_cost(100_000, (100, 1_000, 10_000))
    assert [(d, a, cap, pct) for d, a, cap, pct, _ in rows] == [
        (100, 50_000, 5_000_000, 0.5), (1_000, 50_000, 50_000_000, 5.0),
        (10_000, 50_000, 500_000_000, 50.0)]
    assert all(round(cpu) == 139 for *_, cpu in rows)
    command = [sys.executable, "simulations/committee_sim.py", "--trials", "2000",
               "--whale-trials", "3"]
    out = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    assert "25,6370 %" in out.stdout and "138,9" in out.stdout and "50 000 000 RGC" in out.stdout
    assert "1 050 000 RGC" in out.stdout and "2 bis" not in out.stdout
    old = subprocess.run(command + ["--v02"], cwd=ROOT, capture_output=True, text=True,
                         timeout=120)
    assert old.returncode == 0, old.stderr
    assert "12,9913 %" in old.stdout and "white paper v0.2" in old.stdout
    assert "2 bis" in old.stdout
