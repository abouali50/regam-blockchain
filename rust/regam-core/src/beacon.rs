//! The seed of the committee draw: hash onions (regam/beacon.py, rule POLW2).
//!
//! Each miner commits once to the end of a hash chain (its anchor); its ticket of
//! each later epoch reveals the value before. The values of an epoch are folded
//! together, and no block hash goes into the seed.

use crate::crypto::{h, Address, Hash};

pub const ONION_LENGTH: u64 = 1 << 16;
pub const MAX_GAP: u64 = 168;
pub const REVEAL: u8 = 0;
pub const ANCHOR: u8 = 1;
pub const PART_LEN: usize = 33;
pub const ZERO: Hash = [0; 32];

/// A miner's chain as the state holds it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Onion {
    pub anchor_epoch: u64,
    pub last_epoch: u64,
    pub value: Hash,
}

#[derive(Debug, PartialEq, Eq)]
pub enum BeaconError {
    UnknownMode,
    NothingToReveal,
    NotInTheChain,
}

pub fn step(value: &Hash) -> Hash {
    h(b"regam/onion", &[value])
}

pub fn walk(value: &Hash, times: u64) -> Hash {
    let mut v = *value;
    for _ in 0..times {
        v = step(&v);
    }
    v
}

/// The start of the chain anchored in `anchor_epoch`: a new chain for every anchor.
pub fn secret(seed: &[u8; 32], anchor_epoch: u64) -> Hash {
    h(b"regam/onion-key", &[seed, &anchor_epoch.to_be_bytes()])
}

pub fn anchor_value(seed: &[u8; 32], anchor_epoch: u64) -> Hash {
    walk(&secret(seed, anchor_epoch), ONION_LENGTH)
}

pub fn reveal_value(seed: &[u8; 32], anchor_epoch: u64, epoch: u64) -> Hash {
    walk(&secret(seed, anchor_epoch), ONION_LENGTH - (epoch - anchor_epoch))
}

pub fn onion_key(address: &Address) -> Hash {
    h(b"regam/onion-rec", &[address])
}

pub fn beacon_key() -> Hash {
    h(b"regam/beacon-key", &[])
}

pub fn can_reveal(onion: Option<&Onion>, epoch: u64) -> bool {
    match onion {
        Some(o) => epoch > o.last_epoch && epoch - o.last_epoch <= MAX_GAP
            && epoch >= o.anchor_epoch && epoch - o.anchor_epoch < ONION_LENGTH,
        None => false,
    }
}

/// Is the beacon part of a ticket of `epoch` accepted?
pub fn check(onion: Option<&Onion>, epoch: u64, mode: u8, value: &Hash) -> Result<(), BeaconError> {
    if mode == ANCHOR {
        return Ok(());
    }
    if mode != REVEAL {
        return Err(BeaconError::UnknownMode);
    }
    if !can_reveal(onion, epoch) {
        return Err(BeaconError::NothingToReveal);
    }
    let o = onion.expect("can_reveal");
    if walk(value, epoch - o.last_epoch) != o.value {
        return Err(BeaconError::NotInTheChain);
    }
    Ok(())
}

pub fn contribution(address: &Address, epoch: u64, value: &Hash) -> Hash {
    h(b"regam/beacon-in", &[address, &epoch.to_be_bytes(), value])
}

pub fn xor(a: &Hash, b: &Hash) -> Hash {
    let mut out = [0u8; 32];
    for i in 0..32 {
        out[i] = a[i] ^ b[i];
    }
    out
}

/// The beacon after `epoch` closed with the values folded into `mix`.
pub fn roll(beacon: &Hash, epoch: u64, mix: &Hash) -> Hash {
    h(b"regam/beacon", &[beacon, &epoch.to_be_bytes(), mix])
}

/// What a miner puts in its ticket of `epoch`: the next value, or a new anchor.
pub fn part(seed: &[u8; 32], onion: Option<&Onion>, epoch: u64) -> Vec<u8> {
    let (mode, value) = match onion {
        Some(o) if can_reveal(onion, epoch) => (REVEAL, reveal_value(seed, o.anchor_epoch, epoch)),
        _ => (ANCHOR, anchor_value(seed, epoch)),
    };
    let mut out = vec![mode];
    out.extend_from_slice(&value);
    out
}
