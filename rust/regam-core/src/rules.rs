//! Rule changes of a running network, each with the height from which it
//! applies (regam/upgrades.py). A network that is not listed applies every rule
//! from its first block; a listed network takes a rule only at a height written
//! here, never by default.
//!
//! Auteur : Aziz Mernissi

use crate::crypto::{Address, Hash};
use std::collections::BTreeMap;

pub const NEVER: u64 = 1 << 62;
/// Tickets a block may carry once POLW2 applies.
pub const POLW2_BLOCK_TICKETS: u32 = 64;
/// Burned to create a token or a collection, in the smallest unit: 0.1 RGC.
pub const CREATE_FEE: u128 = 100_000_000;

/// REGAM mainnet (chain 7342), launched on 5 December 2026.
pub const MAINNET_GENESIS: Hash = [
    0x05, 0x68, 0xfe, 0xd9, 0xd5, 0xd2, 0x37, 0x8f, 0x05, 0x60, 0x64, 0xcd, 0x9a, 0x5b, 0xa1, 0xa5,
    0x95, 0x36, 0xf7, 0x75, 0xbf, 0x0b, 0x27, 0x30, 0x16, 0x55, 0x7c, 0x9d, 0x8f, 0xf1, 0x6b, 0xcd,
];

/// The number each real network signs with (`Params.chain_id`), as in
/// regam/upgrades.py (NETWORK_NUMBERS). The number is in every transaction, block
/// and vote, and it is all that tells one network from another in a signature:
/// what is signed for a network is valid on every network that carries its number.
pub const NETWORK_NUMBERS: [(Hash, u32); 1] = [(MAINNET_GENESIS, 7342)];

/// Is this the number of a real network?
pub fn reserved_number(chain_id: u32) -> bool {
    NETWORK_NUMBERS.iter().any(|(_, number)| *number == chain_id)
}

/// First height of each rule (0: from the start; NEVER: not scheduled).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Rules {
    pub mandate_lock: u64,
    pub tokens: u64,
    pub contracts: u64,
    pub contract_receipts: u64,
    pub polw2: u64,
    /// Tokens joined to a contract call: the transaction kind 17 and the two
    /// instructions TOKENID and TOKENVALUE (gas schedule 2). Needs `contracts`
    /// and `tokens`.
    pub call_tokens: u64,
    /// The miners' pool of an epoch shared by deposit: one share per whole
    /// `min_deposit` a miner still has locked when the epoch is paid, with no cap,
    /// instead of one equal share per ticket. The first pool shared this way is the
    /// one of the epoch that ends just before this height.
    pub deposit_shares: u64,
    /// Unique pieces in contracts: the transaction kind 18 (a call that joins a
    /// piece) and the four instructions NFTOWNER, NFTSEND, NFTID and NFTNUMBER
    /// (gas schedule 3). It applies only where `contracts`, `tokens` and
    /// `call_tokens` apply too (nft_calls).
    pub contract_nfts: u64,
    /// The fee burned to create a token or a collection over time:
    /// (first height, fee) in rising heights, starting at height 0.
    pub create_fees: Vec<(u64, u128)>,
    /// Restarts of a stopped chain decided by the operators (docs/RELANCE.md):
    /// height of the block that could not be finalized -> the members put aside
    /// from that height, with how many epochs each. Empty on every network.
    pub recoveries: BTreeMap<u64, Vec<(Address, u64)>>,
}

impl Rules {
    /// A new chain: every rule from the start.
    pub fn all_from_start() -> Self {
        Self { mandate_lock: 0, tokens: 0, contracts: 0, contract_receipts: 0, polw2: 0, call_tokens: 0, deposit_shares: 0, contract_nfts: 0, create_fees: vec![(0, CREATE_FEE)], recoveries: BTreeMap::new() }
    }

    /// The rules of the network of this genesis.
    pub fn of(genesis_hash: &Hash) -> Self {
        if genesis_hash == &MAINNET_GENESIS {
            // Block 205 201 opens epoch 114, block 300 601 opens epoch 167, block
            // 523 801 opens epoch 291 (the version 2 puzzle and the random beacon,
            // decided on 15 December 2026), block 682 201 opens epoch 379 (the pool
            // shared by deposit, decided on 16 December 2026), block 1 247 401 opens
            // epoch 693 (contracts, their receipts root and the tokens joined to a
            // call, decided on 19 December 2026, version 0.9.3.2).
            return Self {
                mandate_lock: 205_201,
                tokens: 300_601,
                contracts: 1_247_401,
                contract_receipts: 1_247_401,
                polw2: 523_801,
                call_tokens: 1_247_401,
                deposit_shares: 682_201,
                contract_nfts: NEVER,
                create_fees: vec![(0, CREATE_FEE)],
                recoveries: BTreeMap::new(), // nothing has ever stopped
            };
        }
        Self::all_from_start()
    }

    /// Rules given apart, for a test network whose rules do not all start at its
    /// first block: `{"mandate_lock": 0, "polw2": 16, ...}`. A rule that is not
    /// named starts at the first block.
    pub fn from_json(text: &str) -> Result<Self, String> {
        let given: serde_json::Value = serde_json::from_str(text).map_err(|e| format!("règles illisibles : {e}"))?;
        let mut rules = Self::all_from_start();
        for (name, height) in given.as_object().ok_or("règles illisibles")? {
            let height = height.as_u64().ok_or(format!("règle {name} : une hauteur est attendue"))?;
            match name.as_str() {
                "mandate_lock" => rules.mandate_lock = height,
                "tokens" => rules.tokens = height,
                "contracts" => rules.contracts = height,
                "contract_receipts" => rules.contract_receipts = height,
                "polw2" => rules.polw2 = height,
                "call_tokens" => rules.call_tokens = height,
                "deposit_shares" => rules.deposit_shares = height,
                "contract_nfts" => rules.contract_nfts = height,
                other => return Err(format!("règle inconnue : {other}")),
            }
        }
        Ok(rules)
    }

    /// May a contract of the block at `height` handle unique pieces (rule
    /// CONTRACT_NFTS)? Only where contracts, pieces and the calls that join tokens
    /// exist too (State.nft_calls in regam/state.py).
    pub fn nft_calls(&self, height: u64) -> bool {
        height >= self.contract_nfts && height >= self.call_tokens && height >= self.contracts && height >= self.tokens
    }

    /// The creation fee that applies to the block at `height`.
    pub fn create_fee(&self, height: u64) -> u128 {
        let mut fee = self.create_fees[0].1;
        for (first, value) in &self.create_fees {
            if height >= *first {
                fee = *value;
            }
        }
        fee
    }

    pub fn ticket_cap(&self, max_block_tickets: u32, height: u64) -> u32 {
        if height >= self.polw2 { POLW2_BLOCK_TICKETS } else { max_block_tickets }
    }
}
