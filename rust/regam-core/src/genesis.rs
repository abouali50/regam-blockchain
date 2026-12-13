//! The first state of the chain: who holds what before any block
//! (regam/chain.py, class Genesis). Read from the same `genesis.json` as the
//! Python node; the hash of the genesis header names the network.
//!
//! Auteur : Aziz Mernissi

use crate::block::Header;
use crate::crypto::{address_from_pub, empty_root, h, parse_address, Address, ALG_MLDSA65, PUB_LEN, ZERO_ADDR};
use crate::exec::votes_of;
use crate::params::{Params, CHAIN_FORMAT};
use crate::state::State;
use serde_json::Value;
use std::collections::{BTreeMap, HashSet};

pub struct Genesis {
    pub params: Params,
    pub timestamp_ms: u64,
    /// Liquid coins, unless the address has a vesting entry.
    pub balances: BTreeMap<Address, u128>,
    /// Address -> (cliff height, end height): the whole balance is frozen until
    /// the cliff and released linearly until the end.
    pub vesting: BTreeMap<Address, (u64, u64)>,
    /// The first committee: (public key, locked deposit).
    pub validators: Vec<(Vec<u8>, u128)>,
}

fn amount(v: &Value) -> Result<u128, String> {
    match v {
        Value::String(s) => s.parse().map_err(|_| format!("not an amount: {s}")),
        Value::Number(n) => n.as_u64().map(u128::from).ok_or_else(|| format!("not an amount: {n}")),
        _ => Err("not an amount".into()),
    }
}

fn unhex(text: &str) -> Result<Vec<u8>, String> {
    if text.len() % 2 != 0 || !text.is_ascii() {
        return Err("not hexadecimal".into());
    }
    (0..text.len()).step_by(2).map(|i| u8::from_str_radix(&text[i..i + 2], 16).map_err(|_| "not hexadecimal".to_string())).collect()
}

impl Genesis {
    pub fn from_json(text: &str) -> Result<Self, String> {
        let d: Value = serde_json::from_str(text).map_err(|e| format!("unreadable genesis: {e}"))?;
        if d["format"].as_u64() != Some(CHAIN_FORMAT) {
            return Err("this genesis was written by another version of REGAM, whose chain rules differ".into());
        }
        let mut params = Params::default();
        for (name, value) in d["params"].as_object().ok_or("genesis without parameters")? {
            if !params.set(name, amount(value)?) {
                return Err(format!("unknown or oversized parameter: {name}"));
            }
        }
        let (mut balances, mut vesting) = (BTreeMap::new(), BTreeMap::new());
        for entry in d["allocations"].as_array().ok_or("genesis without allocations")? {
            let addr = parse_address(entry["address"].as_str().ok_or("allocation without address")?)
                .map_err(|_| "malformed address in the genesis".to_string())?;
            if balances.insert(addr, amount(&entry["amount"])?).is_some() {
                return Err("an address appears twice in the genesis allocations".into());
            }
            if let Some(v) = entry.get("vesting") {
                let (cliff, end) = (v["cliff"].as_u64().ok_or("vesting cliff")?, v["end"].as_u64().ok_or("vesting end")?);
                vesting.insert(addr, (cliff, end));
            }
        }
        let mut validators = Vec::new();
        for v in d["validators"].as_array().ok_or("genesis without validators")? {
            validators.push((unhex(v["pubkey"].as_str().ok_or("validator without key")?)?, amount(&v["deposit"])?));
        }
        let timestamp_ms = d["timestamp_ms"].as_u64().ok_or("genesis without timestamp")?;
        Ok(Self { params, timestamp_ms, balances, vesting, validators })
    }

    /// The first state. Only a network of one shard is built here.
    pub fn build_state(&self) -> Result<State, String> {
        let p = &self.params;
        if p.shard_count != 1 {
            return Err("this implementation runs a network of one shard".into());
        }
        if p.max_block_inbound < 1 {
            return Err("a block must be able to credit at least one receipt".into());
        }
        let mut st = State::new(0, 1);
        let mut total: u128 = 0;
        for (addr, amount) in &self.balances {
            if *amount == 0 {
                return Err("genesis amounts must be positive".into());
            }
            if let Some((cliff, end)) = self.vesting.get(addr) {
                if cliff >= end {
                    return Err("vesting needs 0 <= cliff < end".into());
                }
            }
            total += amount;
            let acc = st.account_mut(addr);
            acc.balance += amount;
            if let Some((cliff, end)) = self.vesting.get(addr) {
                acc.vesting = Some((*amount, *cliff, *end));
            }
            st.total_supply += amount;
        }
        let mut committee: BTreeMap<Address, u32> = BTreeMap::new();
        let mut seen = HashSet::new();
        for (public, deposit) in &self.validators {
            if public.len() != PUB_LEN || public[0] != ALG_MLDSA65 || *deposit < p.min_deposit {
                return Err("a genesis validator needs a valid key and the minimum deposit".into());
            }
            let addr = address_from_pub(public);
            if !seen.insert(addr) {
                return Err("a validator appears twice in the genesis".into());
            }
            total += deposit;
            let acc = st.account_mut(&addr);
            acc.stake += deposit;
            acc.pubkey = public.clone();
            st.total_supply += deposit;
            committee.insert(addr, votes_of(*deposit, p));
        }
        if total > p.max_supply.saturating_sub(p.mining_reserve) {
            return Err("genesis allocates more than the supply outside the mining reserve".into());
        }
        st.committee = committee.keys().copied().collect();
        st.committee_votes = committee.values().copied().collect();
        st.committee_missed = vec![0; st.committee.len()];
        Ok(st)
    }

    /// The header of block 0; its hash names the network.
    pub fn header(&self, state: &mut State) -> Header {
        Header {
            chain_id: self.params.chain_id,
            shard_id: 0,
            height: 0,
            parent_hash: h(b"regam/params", &[&self.params.encode()]),
            tx_root: empty_root(),
            ticket_root: empty_root(),
            evidence_root: empty_root(),
            receipt_root: empty_root(),
            inbound_root: empty_root(),
            votes_root: empty_root(),
            state_root: state.root(),
            timestamp_ms: self.timestamp_ms,
            proposer: ZERO_ADDR,
            base_fee: self.params.base_fee,
            tx_count: 0,
            rsvm_root: None,
        }
    }
}
