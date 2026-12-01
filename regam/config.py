"""Chain parameters. They are hashed into the genesis block, so two nodes with
different parameters can never end up on the same chain by accident."""
from __future__ import annotations

from dataclasses import dataclass

from .codec import Writer

SYMBOL = "RGC"   # REGAM Coin
DECIMALS = 8
UNIT = 10 ** DECIMALS  # all amounts are integers in the smallest unit; no floats anywhere


@dataclass(frozen=True)
class Params:
    chain_id: int = 7342                       # in every signature: no cross-chain replay
    max_supply: int = 1_000_000_000 * UNIT     # hard cap, enforced at mint time
    block_reward: int = 2 * UNIT               # minted to the proposer until the cap
    min_validator_stake: int = 10_000 * UNIT
    unbonding_blocks: int = 1000               # stake stays slashable while unbonding
    slash_bps: int = 1000                      # 10% burned for double-signing
    max_block_txs: int = 5000
    min_base_fee: int = 1000
    max_tx_data: int = 256
    max_unbonding_entries: int = 16
    max_clock_drift_ms: int = 5000

    def encode(self) -> bytes:
        w = Writer()
        w.u32(self.chain_id).u128(self.max_supply).u128(self.block_reward)
        w.u128(self.min_validator_stake).u64(self.unbonding_blocks).u32(self.slash_bps)
        w.u32(self.max_block_txs).u64(self.min_base_fee).u32(self.max_tx_data)
        w.u32(self.max_unbonding_entries).u64(self.max_clock_drift_ms)
        return w.done()
