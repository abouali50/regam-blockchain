//! Chain parameters (regam/config.py). They are hashed into the genesis block,
//! so two nodes with different parameters never end up on the same chain.
//!
//! Auteur : Aziz Mernissi

use crate::codec::Writer;

pub const DECIMALS: u32 = 9;
pub const UNIT: u128 = 1_000_000_000;
pub const YEAR_BLOCKS: u64 = 15_768_000;
/// Raised whenever blocks, transactions or the genesis change shape.
pub const CHAIN_FORMAT: u64 = 6;

/// The fields, in the order they are hashed. Every value is an integer.
macro_rules! params {
    ($($name:ident : $ty:ty = $default:expr),* $(,)?) => {
        #[derive(Debug, Clone, PartialEq, Eq)]
        pub struct Params { $(pub $name: $ty),* }

        impl Default for Params {
            /// The parameters of the mainnet.
            fn default() -> Self { Self { $($name: $default),* } }
        }

        impl Params {
            pub const FIELDS: &'static [&'static str] = &[$(stringify!($name)),*];

            /// What the genesis block hashes: each field on 16 bytes, in order.
            pub fn encode(&self) -> Vec<u8> {
                let mut w = Writer::new();
                $(w.u128(self.$name as u128);)*
                w.done()
            }

            /// Set a field by its name (reading a genesis file). False if the
            /// name is unknown or the value does not fit.
            pub fn set(&mut self, name: &str, value: u128) -> bool {
                match name {
                    $(stringify!($name) => match <$ty>::try_from(value) {
                        Ok(v) => { self.$name = v; true }
                        Err(_) => false,
                    },)*
                    _ => false,
                }
            }
        }
    };
}

params! {
    chain_id: u32 = 7342,
    // --- money
    max_supply: u128 = 1_000_000_000 * UNIT,
    mining_reserve: u128 = 600_000_000 * UNIT,
    initial_block_reward: u128 = 9_512_937_595,
    halving_blocks: u64 = 2 * YEAR_BLOCKS,
    miner_share_bps: u64 = 5000,
    base_fee: u64 = 100_000,
    max_fee_multiplier: u64 = 10,
    fee_burn_bps: u64 = 5000,
    fee_burn_until: u64 = 10 * YEAR_BLOCKS,
    // --- time
    block_time_ms: u64 = 2000,
    epoch_blocks: u64 = 1800,
    max_clock_drift_ms: u64 = 5000,
    // --- deposits and committee
    min_deposit: u128 = 1_000 * UNIT,
    unbonding_blocks: u64 = 907_200,
    slash_bps: u64 = 10_000,
    committee_min: u32 = 21,
    committee_max: u32 = 201,
    max_lottery_entries: u32 = 100,
    max_missed_votes: u32 = 300,
    exclusion_epochs: u64 = 24,
    exclusion_epochs_max: u64 = 720,
    // --- light mining
    puzzle_log_n: u32 = 14,
    puzzle_r: u32 = 8,
    puzzle_bits: u32 = 6,
    max_block_tickets: u32 = 8,
    // --- shards
    shard_count: u32 = 1,
    max_block_inbound: u32 = 2000,
    // --- limits
    max_block_txs: u32 = 1000,
    max_tx_payload: u32 = 256,
    max_unbonding_entries: u32 = 16,
}

impl Params {
    /// Epoch of a block. Blocks are numbered from 1; epoch 0 is blocks 1..epoch_blocks.
    pub fn epoch_of(&self, height: u64) -> u64 {
        (height - 1) / self.epoch_blocks
    }

    pub fn is_epoch_start(&self, height: u64) -> bool {
        (height - 1) % self.epoch_blocks == 0
    }

    /// New coins created by a block: halved every `halving_blocks`, and never
    /// more than what is left of the mining reserve.
    pub fn block_reward(&self, height: u64, minted: u128) -> u128 {
        let era = (height - 1) / self.halving_blocks;
        let shards = self.shard_count as u128;
        let reward = if era < 64 { (self.initial_block_reward >> era) / shards } else { 0 };
        reward.min((self.mining_reserve / shards).saturating_sub(minted))
    }

    /// Part of a fee that is destroyed; the rest goes to the block proposer.
    pub fn fee_burn(&self, height: u64, fee: u128) -> u128 {
        if height > self.fee_burn_until {
            return 0;
        }
        fee * self.fee_burn_bps as u128 / 10_000
    }
}
