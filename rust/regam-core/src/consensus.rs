//! The finality certificate of a block (regam/consensus.py): precommits from
//! more than two thirds of the votes of the committee. A block with such a
//! certificate is final: no fork, no probabilistic confirmation.
//!
//! Auteur : Aziz Mernissi

use crate::block::{Commit, Vote, PRECOMMIT};
use crate::crypto::{self, Address, Hash};
use crate::exec::{Refused, Rule};
use std::collections::{BTreeMap, HashMap};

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
