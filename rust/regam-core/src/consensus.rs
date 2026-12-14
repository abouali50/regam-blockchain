//! The finality certificate of a block (regam/consensus.py): precommits from
//! more than two thirds of the votes of the committee. A block with such a
//! certificate is final: no fork, no probabilistic confirmation.
//!
//! Auteur : Aziz Mernissi

use crate::block::{Commit, Vote, PRECOMMIT};
use crate::crypto::{self, Address, Hash};
use crate::exec::{Refused, Rule};
use std::collections::{BTreeMap, HashMap};

/// The proposer of a round: weighted by voting power, deterministic, and unknown
/// until the previous block is final. None for an empty committee.
pub fn select_proposer(validators: &BTreeMap<Address, u32>, tip_hash: &Hash, height: u64, round: u32) -> Option<Address> {
    let total: u128 = validators.values().map(|n| *n as u128).sum();
    if total == 0 {
        return None;
    }
    let seed = crypto::h(b"regam/proposer", &[tip_hash, &height.to_be_bytes(), &round.to_be_bytes()]);
    // the 256-bit seed, read as a number, modulo the total of the votes
    let mut point = seed.iter().fold(0u128, |acc, byte| (acc * 256 + *byte as u128) % total) as i128;
    for (address, votes) in validators {
        point -= *votes as i128;
        if point < 0 {
            return Some(*address);
        }
    }
    unreachable!("the point is below the total")
}

/// A vote signed with `kp`.
pub fn make_vote(kp: &crypto::KeyPair, chain_id: u32, shard_id: u32, height: u64, round: u32, kind: u8, block_hash: &Hash) -> Vote {
    let signature = kp.sign(&crate::block::vote_hash(chain_id, shard_id, height, round, kind, block_hash));
    Vote { chain_id, shard_id, height, round, kind, block_hash: *block_hash, validator: kp.address, signature }
}

/// Two different votes of one validator for the same height, round and step?
pub fn is_equivocation(ev: &crate::block::Evidence) -> bool {
    let (a, b) = (&ev.vote_a, &ev.vote_b);
    (a.chain_id, a.shard_id, a.height, a.round, a.kind, a.validator) == (b.chain_id, b.shard_id, b.height, b.round, b.kind, b.validator)
        && a.block_hash != b.block_hash
}

/// Smallest voting weight strictly greater than 2/3 of the total.
pub fn quorum(total: u64) -> u64 {
    total * 2 / 3 + 1
}

/// What every vote of one certificate must say.
pub struct Ballot<'a> {
    pub chain_id: u32,
    pub shard_id: u32,
    pub height: u64,
    pub round: u32,
    pub kind: u8,
    pub block_hash: &'a Hash,
}

impl Ballot<'_> {
    pub fn matches(&self, v: &Vote) -> bool {
        (v.chain_id, v.shard_id, v.height, v.round, v.kind) == (self.chain_id, self.shard_id, self.height, self.round, self.kind)
            && &v.block_hash == self.block_hash
    }
}

/// The votes that count: one per validator, for this ballot, correctly signed.
pub fn valid_votes<'v>(
    votes: &'v [Vote],
    ballot: &Ballot,
    validators: &BTreeMap<Address, u32>,
    pubkeys: &HashMap<Address, Vec<u8>>,
) -> BTreeMap<Address, &'v Vote> {
    let mut good = BTreeMap::new();
    for v in votes {
        if !ballot.matches(v) || good.contains_key(&v.validator) || !validators.contains_key(&v.validator) {
            continue;
        }
        let Some(public) = pubkeys.get(&v.validator) else { continue };
        if !crypto::verify(public, &v.sign_hash(), &v.signature) {
            continue;
        }
        good.insert(v.validator, v);
    }
    good
}

/// Total of the votes held by `voters`.
pub fn weight<'a>(voters: impl Iterator<Item = &'a Address>, validators: &BTreeMap<Address, u32>) -> u64 {
    voters.map(|a| validators.get(a).copied().unwrap_or(0) as u64).sum()
}

/// Check a finality certificate; returns its valid votes, by validator.
pub fn verify_commit(
    commit: &Commit,
    block_hash: &Hash,
    height: u64,
    chain_id: u32,
    shard_id: u32,
    validators: &BTreeMap<Address, u32>,
    pubkeys: &HashMap<Address, Vec<u8>>,
) -> Rule<BTreeMap<Address, Vote>> {
    if commit.height != height || &commit.block_hash != block_hash {
        return Err(Refused("commit is for another block".into()));
    }
    let ballot = Ballot { chain_id, shard_id, height, round: commit.round, kind: PRECOMMIT, block_hash };
    let good = valid_votes(&commit.votes, &ballot, validators, pubkeys);
    if weight(good.keys(), validators) < quorum(validators.values().map(|n| *n as u64).sum()) {
        return Err(Refused("commit lacks a 2/3 stake quorum".into()));
    }
    Ok(good.into_iter().map(|(a, v)| (a, v.clone())).collect())
}
