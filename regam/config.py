"""Chain parameters, following the REGAM white paper v0.3.

They are hashed into the genesis block, so two nodes with different parameters
can never end up on the same chain by accident.
"""
from __future__ import annotations

from dataclasses import dataclass, fields

from .codec import Writer

SYMBOL = "RGC"     # REGAM Coin : un REGAM, symbole RGC (decide le 11 decembre 2026)
DECIMALS = 9
UNIT = 10 ** DECIMALS          # all amounts are integers in the smallest unit; no floats anywhere
YEAR_BLOCKS = 15_768_000       # one year of 2-second blocks
CHAIN_FORMAT = 6               # raised whenever blocks, transactions or the genesis change shape
MAX_SHARDS = 1024


@dataclass(frozen=True)
class Params:
    chain_id: int = 7342                           # in every signature: no cross-chain replay

    # --- money (white paper, chapter 6)
    max_supply: int = 1_000_000_000 * UNIT         # hard cap
    mining_reserve: int = 600_000_000 * UNIT       # 60 %: only ever created by block rewards
    initial_block_reward: int = 9_512_937_595      # 9.5129 RGC: 300 million over the first 2 years
    halving_blocks: int = 2 * YEAR_BLOCKS          # the reward is halved every 2 years
    miner_share_bps: int = 5000                    # half of each reward goes to the light miners
    base_fee: int = 100_000                        # 0.0001 RGC, fixed
    max_fee_multiplier: int = 10                   # congestion surcharge capped at x10
    fee_burn_bps: int = 5000                       # half of the fees is burned ...
    fee_burn_until: int = 10 * YEAR_BLOCKS         # ... until year 10; then all go to validators

    # --- time
    block_time_ms: int = 2000
    epoch_blocks: int = 1800                       # one hour
    max_clock_drift_ms: int = 5000

    # --- deposits and committee (chapter 4)
    min_deposit: int = 1_000 * UNIT                # to mine and to be drawn into the committee
    unbonding_blocks: int = 907_200                # 21 days; the deposit stays slashable meanwhile
    slash_bps: int = 10_000                        # a double vote confiscates the deposit
    committee_min: int = 21                        # fewer candidates: the committee is not renewed
    committee_max: int = 201                       # up to that many candidates all sit; beyond,
                                                   # that many votes are drawn among theirs
    max_lottery_entries: int = 100                 # votes per identity: one per min_deposit, capped
    max_missed_votes: int = 300                    # blocks in a row a member may miss (10 minutes)
    exclusion_epochs: int = 24                     # then it leaves the committee for a day, no fine
    exclusion_epochs_max: int = 720                # doubled at each repeat, up to 30 days

    # --- light mining (memory-hard puzzle of fixed difficulty)
    puzzle_log_n: int = 14                         # memory = 128 * r * 2^log_n bytes (16 MiB)
    puzzle_r: int = 8
    puzzle_bits: int = 6                           # one try in 2^bits succeeds
    max_block_tickets: int = 8                     # bounds the verification work per block

    # --- shards: several chains sharing one currency (1 = a single chain)
    shard_count: int = 1
    max_block_inbound: int = 2000                  # receipts from other shards credited per block

    # --- limits
    max_block_txs: int = 1000                     # ~5 KB per post-quantum tx: ~5.3 MB blocks at most
    max_tx_payload: int = 256
    max_unbonding_entries: int = 16

    def encode(self) -> bytes:
        w = Writer()
        for f in fields(self):
            w.u128(getattr(self, f.name))
        return w.done()


def epoch_of(params: Params, height: int) -> int:
    """Epoch of a block. Blocks are numbered from 1; epoch 0 is blocks 1..epoch_blocks."""
    return (height - 1) // params.epoch_blocks


def is_epoch_start(params: Params, height: int) -> bool:
    return (height - 1) % params.epoch_blocks == 0


def block_reward(params: Params, height: int, minted: int) -> int:
    """New coins created by a block: halved every `halving_blocks`, and never
    more than what is left of the mining reserve. With several shards, each
    shard creates its equal part, so the whole network follows one schedule."""
    era = (height - 1) // params.halving_blocks
    reward = (params.initial_block_reward >> era) // params.shard_count if era < 64 else 0
    return max(0, min(reward, params.mining_reserve // params.shard_count - minted))


def fee_burn(params: Params, height: int, fee: int) -> int:
    """Part of a fee that is destroyed; the rest goes to the block proposer."""
    if height > params.fee_burn_until:
        return 0
    return fee * params.fee_burn_bps // 10_000
