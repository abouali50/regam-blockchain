//! The state of the chain and its root (regam/state.py), first part of step 4:
//! accounts, records, the scalars, and the Merkle commitment of all of it.
//!
//! Auteur : Aziz Mernissi
//!
//! Accounts and records live in 65 536 buckets (the first two bytes of their
//! key), the leaves of a complete binary tree. The state root commits the tree
//! and the scalars. A state rebuilt here from a picture written by the Python
//! node must give the root written in the block header, byte for byte.
//!
//! The rules that change the state (transactions, epochs, the committee) are in
//! `exec.rs`.
//!
//! A node checks a proposed block on a copy of the state (`Chain::execute_pending`).
//! The accounts, the records, the buckets and the tree are tables that are cheap to
//! copy (`layered.rs`): a copy shares what the block does not touch.

use crate::codec::{CodecError, Reader, Writer};
use crate::crypto::{h, leaf_hash, node_hash, Address, Hash, ZERO_HASH};
use crate::layered::{Layered, LayeredNodes};
use std::collections::{BTreeMap, HashMap, HashSet};

pub const TREE_DEPTH: u32 = 16;
pub const BUCKETS: usize = 1 << TREE_DEPTH;

#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Account {
    pub balance: u128,
    pub nonce: u64,
    /// Locked deposit.
    pub stake: u128,
    pub jailed: bool,
    /// Recorded when the account makes a deposit.
    pub pubkey: Vec<u8>,
    /// (amount, release height) of each withdrawal in progress.
    pub unbonding: Vec<(u128, u64)>,
    /// (amount, cliff height, end height) of a vesting schedule.
    pub vesting: Option<(u128, u64, u64)>,
    /// Last epoch in which this identity mined a ticket; None before the first.
    pub ticket_epoch: Option<u64>,
    /// First epoch it may sit again after it stopped voting.
    pub barred_until: u64,
    /// Times it was put aside for not voting.
    pub strikes: u32,
}

impl Account {
    /// A used account (nonce > 0) is never pruned: dropping its nonce would let
    /// its old transactions be replayed.
    pub fn is_empty(&self) -> bool {
        self.balance == 0 && self.nonce == 0 && self.stake == 0 && !self.jailed
            && self.unbonding.is_empty() && self.vesting.is_none() && self.strikes == 0
    }

    pub fn total(&self) -> u128 {
        self.balance + self.stake + self.unbonding.iter().map(|(a, _)| a).sum::<u128>()
    }

    /// Part of the balance still frozen by a vesting schedule: everything until
    /// the cliff, then released linearly until the end.
    pub fn locked(&self, height: u64) -> u128 {
        match self.vesting {
            None => 0,
            Some((amount, cliff, _)) if height < cliff => amount,
            Some((_, _, end)) if height >= end => 0,
            Some((amount, cliff, end)) => amount * (end - height) as u128 / (end - cliff) as u128,
        }
    }

    pub fn spendable(&self, height: u64) -> u128 {
        self.balance - self.locked(height)
    }

    pub fn write(&self, w: &mut Writer) {
        w.u128(self.balance).u64(self.nonce).u128(self.stake).u8(self.jailed as u8);
        w.var(&self.pubkey).u32(self.unbonding.len() as u32);
        for (amount, release) in &self.unbonding {
            w.u128(*amount).u64(*release);
        }
        match self.vesting {
            Some((amount, cliff, end)) => w.u8(1).u128(amount).u64(cliff).u64(end),
            None => w.u8(0),
        };
        // stored shifted by one: 0 is "never mined"
        w.u64(self.ticket_epoch.map_or(0, |e| e + 1)).u64(self.barred_until).u32(self.strikes);
    }

    pub fn encode(&self) -> Vec<u8> {
        let mut w = Writer::new();
        self.write(&mut w);
        w.done()
    }

    pub fn read(r: &mut Reader) -> Result<Self, CodecError> {
        let (balance, nonce, stake, jailed) = (r.u128()?, r.u64()?, r.u128()?, r.u8()? == 1);
        let pubkey = r.var_max(1 << 16)?.to_vec();
        let mut unbonding = Vec::new();
        for _ in 0..r.u32()? {
            unbonding.push((r.u128()?, r.u64()?));
        }
        let vesting = if r.u8()? == 1 { Some((r.u128()?, r.u64()?, r.u64()?)) } else { None };
        let ticket = r.u64()?;
        Ok(Self {
            balance,
            nonce,
            stake,
            jailed,
            pubkey,
            unbonding,
            vesting,
            ticket_epoch: ticket.checked_sub(1),
            barred_until: r.u64()?,
            strikes: r.u32()?,
        })
    }
}

pub fn bucket_of(key: &[u8; 32]) -> usize {
    (key[0] as usize) << 8 | key[1] as usize
}

fn empty_bucket() -> Hash {
    h(b"regam/bucket", &[])
}

fn bucket_hash(entries: Option<&BTreeMap<[u8; 32], Hash>>) -> Hash {
    match entries {
        Some(e) if !e.is_empty() => {
            let mut state = blake2b_simd::Params::new().hash_length(32).personal(b"regam/bucket").to_state();
            for (key, leaf) in e {
                state.update(key);
                state.update(leaf);
            }
            state.finalize().as_bytes().try_into().expect("32 bytes")
        }
        _ => empty_bucket(),
    }
}

/// Complete binary tree over the bucket hashes, stored as a flat array.
#[derive(Clone)]
struct StateTree {
    nodes: LayeredNodes,
}

impl StateTree {
    fn new() -> Self {
        let mut nodes = vec![ZERO_HASH; 2 * BUCKETS];
        let (mut cur, mut lo, mut hi) = (empty_bucket(), BUCKETS, 2 * BUCKETS);
        while lo >= 1 {
            nodes[lo..hi].fill(cur);
            cur = node_hash(&cur, &cur);
            hi = lo;
            lo /= 2;
        }
        Self { nodes: LayeredNodes::new(nodes) }
    }

    fn root(&self) -> Hash {
        self.nodes.get(1)
    }

    fn update_many(&mut self, changes: &HashMap<usize, Hash>) {
        let mut dirty: HashSet<usize> = HashSet::new();
        for (idx, value) in changes {
            self.nodes.set(BUCKETS + idx, *value);
            dirty.insert((BUCKETS + idx) >> 1);
        }
        while !dirty.is_empty() {
            let mut parents = HashSet::new();
            for p in dirty {
                let both = node_hash(&self.nodes.get(2 * p), &self.nodes.get(2 * p + 1));
                self.nodes.set(p, both);
                if p > 1 {
                    parents.insert(p >> 1);
                }
            }
            dirty = parents;
        }
    }

    fn siblings(&self, idx: usize) -> Vec<Hash> {
        let (mut out, mut i) = (Vec::new(), BUCKETS + idx);
        while i > 1 {
            out.push(self.nodes.get(i ^ 1));
            i >>= 1;
        }
        out
    }
}

#[derive(Clone)]
pub struct State {
    pub shard_id: u32,
    pub accounts: Layered<Address, Account>,
    /// Release height -> addresses with a withdrawal released there.
    pub queue: BTreeMap<u64, Vec<Address>>,
    /// Records other than accounts: tokens, pieces, contract code and storage.
    pub records: Layered<Hash, Vec<u8>>,
    // --- scalars, all committed in the state root
    pub total_supply: u128,
    pub burned: u128,
    pub minted: u128,
    pub ticket_pool: u128,
    pub epoch_seed: Hash,
    pub committee: Vec<Address>,
    pub committee_votes: Vec<u32>,
    pub committee_missed: Vec<u32>,
    pub excluded_votes: u32,
    pub epoch: u64,
    pub tickets: Vec<Address>,
    pub candidates: Vec<Address>,
    pub exported: u128,
    pub imported: u128,
    pub outbox: Vec<u64>,
    pub inbox: Vec<u64>,
    // --- the block being executed, for smart contracts; not in the root
    /// What a contract reads as TIMESTAMP.
    pub block_timestamp_ms: u64,
    /// Gas of the contract transactions of the block so far.
    pub block_gas_used: u64,
    /// What each contract transaction of the block did.
    pub receipts_rsvm: Vec<crate::rsvm::Receipt>,
    // --- machinery
    tree: StateTree,
    buckets: Layered<usize, BTreeMap<[u8; 32], Hash>>,
    dirty: HashSet<Address>,
    dirty_records: HashSet<Hash>,
}

impl State {
    pub fn new(shard_id: u32, shard_count: usize) -> Self {
        Self {
            shard_id,
            accounts: Layered::new(),
            queue: BTreeMap::new(),
            records: Layered::new(),
            total_supply: 0,
            burned: 0,
            minted: 0,
            ticket_pool: 0,
            epoch_seed: ZERO_HASH,
            committee: Vec::new(),
            committee_votes: Vec::new(),
            committee_missed: Vec::new(),
            excluded_votes: 0,
            epoch: 0,
            tickets: Vec::new(),
            candidates: Vec::new(),
            exported: 0,
            imported: 0,
            outbox: vec![0; shard_count],
            inbox: vec![0; shard_count],
            block_timestamp_ms: 0,
            block_gas_used: 0,
            receipts_rsvm: Vec::new(),
            tree: StateTree::new(),
            buckets: Layered::new(),
            dirty: HashSet::new(),
            dirty_records: HashSet::new(),
        }
    }

    // ------------------------------------------------------------------ access
    pub fn get(&self, addr: &Address) -> Option<&Account> {
        self.accounts.get(addr)
    }

    /// The account to change; it is hashed again at the next root.
    pub fn account_mut(&mut self, addr: &Address) -> &mut Account {
        self.dirty.insert(*addr);
        self.accounts.or_default(*addr)
    }

    pub fn record(&self, key: &Hash) -> Option<&Vec<u8>> {
        self.records.get(key)
    }

    /// Write a record, or remove it (None).
    pub fn set_record(&mut self, key: Hash, value: Option<Vec<u8>>) {
        match value {
            Some(v) => self.records.insert(key, v),
            None => self.records.remove(&key),
        };
        self.dirty_records.insert(key);
    }

    /// Before this state is copied: what was written on top of its tables since their
    /// last copy goes into the tables themselves, when this state is alone to hold them
    /// (`layered.rs`). It changes nothing to what the state answers.
    pub fn settle(&mut self) {
        self.accounts.settle();
        self.records.settle();
        self.buckets.settle();
        self.tree.nodes.settle();
    }

    /// How many entries and tree nodes wait on top of the tables (see `settle`).
    pub fn waiting(&self) -> usize {
        self.accounts.waiting() + self.records.waiting() + self.buckets.waiting() + self.tree.nodes.waiting()
    }

    /// After accounts or records were put in place directly (a picture loaded):
    /// everything is hashed at the next root.
    pub fn mark_all_dirty(&mut self) {
        self.dirty.extend(self.accounts.keys());
        self.dirty_records.extend(self.records.keys());
    }

    // -------------------------------------------------------------- commitment
    fn flush(&mut self) {
        if self.dirty.is_empty() && self.dirty_records.is_empty() {
            return;
        }
        let mut touched: HashSet<usize> = HashSet::new();
        for key in std::mem::take(&mut self.dirty_records) {
            let idx = bucket_of(&key);
            match self.records.get(&key) {
                Some(value) => {
                    let mut leaf = b"regam/record".to_vec();
                    leaf.extend_from_slice(value);
                    self.buckets.or_default(idx).insert(key, leaf_hash(&leaf));
                }
                None => {
                    if let Some(bucket) = self.buckets.get_mut(&idx) {
                        bucket.remove(&key);
                    }
                }
            }
            touched.insert(idx);
        }
        for addr in std::mem::take(&mut self.dirty) {
            let idx = bucket_of(&addr);
            match self.accounts.get(&addr) {
                Some(acc) if !acc.is_empty() => {
                    let leaf = leaf_hash(&acc.encode());
                    self.buckets.or_default(idx).insert(addr, leaf);
                }
                _ => {
                    self.accounts.remove(&addr); // no dust accounts bloating the state
                    if let Some(bucket) = self.buckets.get_mut(&idx) {
                        bucket.remove(&addr);
                    }
                }
            }
            touched.insert(idx);
        }
        let mut changes = HashMap::new();
        for idx in touched {
            if self.buckets.get(&idx).is_some_and(|b| b.is_empty()) {
                self.buckets.remove(&idx);
            }
            changes.insert(idx, bucket_hash(self.buckets.get(&idx)));
        }
        self.tree.update_many(&changes);
    }

    /// The scalars as the root commits them.
    pub fn meta(&self) -> Vec<u8> {
        let mut w = Writer::new();
        w.u128(self.total_supply).u128(self.burned).u128(self.minted).u128(self.ticket_pool);
        w.raw(&self.epoch_seed);
        let mut committee = Vec::new();
        for ((a, n), m) in self.committee.iter().zip(&self.committee_votes).zip(&self.committee_missed) {
            committee.extend_from_slice(a);
            committee.extend_from_slice(&n.to_be_bytes());
            committee.extend_from_slice(&m.to_be_bytes());
        }
        w.raw(&h(b"regam/committee", &[&committee]));
        w.u32(self.excluded_votes);
        w.raw(&h(b"regam/tickets", &[&self.tickets.concat()]));
        w.raw(&h(b"regam/candidates", &[&self.candidates.concat()]));
        w.u32(self.shard_id).u128(self.exported).u128(self.imported);
        for count in self.outbox.iter().chain(&self.inbox) {
            w.u64(*count);
        }
        w.done()
    }

    pub fn root(&mut self) -> Hash {
        self.flush();
        h(b"regam/state", &[&self.tree.root(), &self.meta()])
    }

    /// The hashes beside the path of a bucket, for a Merkle proof.
    pub fn siblings(&mut self, addr: &Address) -> Vec<Hash> {
        self.flush();
        self.tree.siblings(bucket_of(addr))
    }

    /// Do the coins add up? Every coin is in an account or in the miners' pool.
    pub fn check_supply(&self) -> bool {
        self.accounts.values().map(|a| a.total()).sum::<u128>() + self.ticket_pool == self.total_supply
    }
}
