//! What a validator does with its key (the consensus part of regam/node.py).
//!
//! Auteur : Aziz Mernissi
//!
//! The voting rules are the Tendermint ones:
//!   - prevote a valid proposal, unless locked on a different block;
//!   - on a prevote quorum ("polka") for a block, lock on it and precommit it;
//!   - a lock is only released by a newer polka for another block;
//!   - never sign two different votes for the same height, round and step.
//!
//! What a validator has signed and what it is locked on is written to disk before
//! the vote leaves the node, so a crash and restart cannot make it contradict
//! itself. The files are the ones the Python node writes, in the same format: a
//! validator that changes program keeps its memory.
//!
//! A restart must not block the network either:
//!   - asked to vote again in a step where it already voted, a validator repeats
//!     its first vote instead of staying silent;
//!   - a proposer that already proposed a block for a round does not propose a
//!     different one for that round;
//!   - the block a validator is locked on is kept on disk with the votes that
//!     justify the lock, so the validator can propose it again after a restart.
//!
//! Nothing here talks to the network or keeps time: the rounds and their delays
//! are the driver's business. This is only what one validator answers when it is
//! shown a proposal, a quorum of prevotes, a certificate or somebody's vote.

use crate::block::{proposal_hash, Block, Commit, Evidence, Proposal, Vote, NIL, PRECOMMIT, PREVOTE, PROPOSAL};
use crate::chain::{Chain, CommitError};
use crate::codec::{Reader, Writer};
use crate::consensus::{quorum, select_proposer, valid_votes, weight, Ballot};
use crate::crypto::{self, Address, Hash, KeyPair};
use crate::mempool::Mempool;
use std::collections::HashMap;
use std::io::Write as _;

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

fn unhex32(text: &str) -> Option<Hash> {
    if text.len() != 64 || !text.is_ascii() {
        return None;
    }
    let mut out = [0u8; 32];
    for (i, byte) in out.iter_mut().enumerate() {
        *byte = u8::from_str_radix(&text[2 * i..2 * i + 2], 16).ok()?;
    }
    Some(out)
}

/// Time spent putting what a validator signs on disk, in nanoseconds since the program
/// started. Only read by whoever measures where a vote spends its time (`regam-noeud
/// valide --mesure`): it decides nothing.
pub static DISK_NANOS: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);

/// Write a file so that it is either the old one or the new one, never half of it.
fn write_whole(path: &str, tmp: &str, data: &[u8]) -> std::io::Result<()> {
    let started = std::time::Instant::now();
    let done = (|| {
        let mut file = std::fs::File::create(tmp)?;
        file.write_all(data)?;
        file.sync_all()?;
        std::fs::rename(tmp, path)
    })();
    DISK_NANOS.fetch_add(started.elapsed().as_nanos() as u64, std::sync::atomic::Ordering::Relaxed);
    done
}

/// What signs for a validator: its key, or anything that holds the key for it.
pub trait Signer: Send {
    fn address(&self) -> Address;
    fn sign(&self, msg: &[u8]) -> Vec<u8>;
}

impl Signer for KeyPair {
    fn address(&self) -> Address {
        self.address
    }

    fn sign(&self, msg: &[u8]) -> Vec<u8> {
        KeyPair::sign(self, msg)
    }
}

/// A step of the consensus: height, round, and proposal, prevote or precommit.
type Step = (u64, u32, u8);

/// The highest block for which the signing file at `path` holds a signature or a
/// lock; None when there is no file. A node that comes back with its chain behind
/// that block must not sign before it is there again: it would sign with part of
/// its memory out of reach. A file that cannot be read is an error, never "nothing".
pub fn signed_up_to(path: &str) -> Result<Option<u64>, String> {
    if !std::path::Path::new(path).exists() {
        return Ok(None);
    }
    let unreadable = |what: &str| format!("signing state {path}: {what}");
    let text = std::fs::read_to_string(path).map_err(|e| unreadable(&e.to_string()))?;
    let data: serde_json::Value = serde_json::from_str(&text).map_err(|e| unreadable(&e.to_string()))?;
    let mut top = 0;
    for entry in data["signed"].as_array().ok_or_else(|| unreadable("no list of signed votes"))? {
        top = top.max(entry[0].as_u64().ok_or_else(|| unreadable("a signed vote that cannot be read"))?);
    }
    let saved_at = data["height"].as_u64().ok_or_else(|| unreadable("no height"))?;
    if data["locked_hash"].as_str().is_some_and(|text| !text.is_empty()) {
        top = top.max(saved_at);
    }
    Ok(Some(top))
}

pub struct Validator {
    /// None: a node that follows without ever signing.
    kp: Option<Box<dyn Signer>>,
    /// The double-sign guard: (height, round, step) -> what was signed there, in
    /// the order it was signed (the order of the file).
    signed: Vec<(Step, Hash)>,
    /// Votes observed, to detect a validator that signs twice.
    seen: HashMap<(Address, u64, u32, u8), Vote>,
    /// Validator -> proof that it signed twice, in the order they were found.
    evidence: Vec<(Address, Evidence)>,
    pub locked_hash: Option<Hash>,
    pub locked_round: i64,
    /// The block that gathered a prevote quorum at this height, with that quorum.
    pub valid_block: Option<Block>,
    /// The bytes of that block, kept beside it: encoded once.
    valid_raw: Vec<u8>,
    pub valid_round: i64,
    pub valid_polka: Vec<Vote>,
    sign_state_path: Option<String>,
    /// The signing state could not be written: nothing is signed until it is.
    unsaved: bool,
    /// Why the last write of the signing state failed, for whoever runs the
    /// node; None once a write succeeds.
    pub storage_error: Option<String>,
}

impl Validator {
    /// `sign_state_path`: where the signing state lives. A file that is there and
    /// cannot be read stops the validator: it must not sign with its memory lost.
    pub fn new(kp: Option<KeyPair>, sign_state_path: Option<String>, chain: &Chain) -> Result<Self, String> {
        Self::with_signer(kp.map(|kp| Box::new(kp) as Box<dyn Signer>), sign_state_path, chain)
    }

    /// The same, with whatever signs in the place of a key held here.
    pub fn with_signer(kp: Option<Box<dyn Signer>>, sign_state_path: Option<String>, chain: &Chain) -> Result<Self, String> {
        let mut me = Self {
            kp,
            signed: Vec::new(),
            seen: HashMap::new(),
            evidence: Vec::new(),
            locked_hash: None,
            locked_round: -1,
            valid_block: None,
            valid_raw: Vec::new(),
            valid_round: -1,
            valid_polka: Vec::new(),
            sign_state_path,
            unsaved: false,
            storage_error: None,
        };
        me.load_sign_state(chain)?;
        Ok(me)
    }

    fn reset_height(&mut self) {
        self.locked_hash = None;
        self.locked_round = -1;
        self.valid_block = None;
        self.valid_raw = Vec::new();
        self.valid_round = -1;
        self.valid_polka = Vec::new();
    }

    pub fn address(&self) -> Option<Address> {
        self.kp.as_ref().map(|kp| kp.address())
    }

    /// The bytes of the block that gathered a prevote quorum at this height, if any.
    pub fn valid_bytes(&self) -> Option<&[u8]> {
        self.valid_block.as_ref().map(|_| &self.valid_raw[..])
    }

    pub fn is_validator(&self, chain: &Chain) -> bool {
        self.kp.as_ref().is_some_and(|kp| chain.validators.contains_key(&kp.address()))
    }

    /// What was signed, as (height, round, step, block hash), in the order it was signed.
    pub fn signed(&self) -> Vec<(u64, u32, u8, Hash)> {
        self.signed.iter().map(|((h, r, k), hash)| (*h, *r, *k, *hash)).collect()
    }

    /// How many votes of others are remembered, to tell a second, different one.
    pub fn seen(&self) -> usize {
        self.seen.len()
    }

    fn signed_at(&self, step: &Step) -> Option<Hash> {
        self.signed.iter().find(|(at, _)| at == step).map(|(_, hash)| *hash)
    }

    fn note_signed(&mut self, step: Step, hash: Hash) {
        match self.signed.iter_mut().find(|(at, _)| *at == step) {
            Some(held) => held.1 = hash,
            None => self.signed.push((step, hash)),
        }
    }

    /// The proofs of double-signing held, in the order they go into a block.
    pub fn evidence(&self) -> Vec<Evidence> {
        self.evidence.iter().map(|(_, e)| e.clone()).collect()
    }

    // ------------------------------------------------- durable signing state
    fn load_sign_state(&mut self, chain: &Chain) -> Result<(), String> {
        let Some(path) = self.sign_state_path.clone() else { return Ok(()) };
        if !std::path::Path::new(&path).exists() {
            return Ok(());
        }
        let unreadable = |what: &str| format!("signing state {path}: {what}");
        let text = std::fs::read_to_string(&path).map_err(|e| unreadable(&e.to_string()))?;
        let data: serde_json::Value = serde_json::from_str(&text).map_err(|e| unreadable(&e.to_string()))?;
        let height = chain.height();
        for entry in data["signed"].as_array().ok_or_else(|| unreadable("no list of signed votes"))? {
            let (h, r, k) = (entry[0].as_u64(), entry[1].as_u64(), entry[2].as_u64());
            let hash = entry[3].as_str().and_then(unhex32);
            let (Some(h), Some(r), Some(k), Some(hash)) = (h, r, k, hash) else {
                return Err(unreadable("a signed vote that cannot be read"));
            };
            let (Ok(r), Ok(k)) = (u32::try_from(r), u8::try_from(k)) else {
                return Err(unreadable("a signed vote that cannot be read"));
            };
            if h > height {
                self.note_signed((h, r, k), hash);
            }
        }
        let saved_at = data["height"].as_u64().ok_or_else(|| unreadable("no height"))?;
        if let Some(locked) = data["locked_hash"].as_str().filter(|text| !text.is_empty()) {
            if saved_at == height + 1 {
                self.locked_hash = Some(unhex32(locked).ok_or_else(|| unreadable("a lock that cannot be read"))?);
                self.locked_round = data["locked_round"].as_i64().ok_or_else(|| unreadable("no round for the lock"))?;
                self.load_locked_block(chain, &path);
            }
        }
        Ok(())
    }

    /// Recover the block this validator is locked on, with the prevotes that
    /// justify the lock. Without them it stays locked (safe) but cannot propose
    /// that block again.
    fn load_locked_block(&mut self, chain: &Chain, path: &str) {
        let Ok(raw) = std::fs::read(format!("{path}.block")) else { return };
        let mut r = Reader::new(&raw);
        let read = (|| {
            let (height, round, kept) = (r.u64().ok()?, r.u32().ok()?, r.var().ok()?);
            let block = Block::decode(kept).ok()?;
            let count = r.u32().ok()?;
            if count > 10_000 {
                return None;
            }
            let mut polka = Vec::with_capacity(count as usize);
            for _ in 0..count {
                polka.push(Vote::read(&mut r).ok()?);
            }
            r.end().ok()?;
            Some((height, round, block, kept.to_vec(), polka))
        })();
        let Some((height, round, block, kept, polka)) = read else { return };
        let hash = block.hash();
        if height != chain.height() + 1 || round as i64 != self.locked_round || Some(hash) != self.locked_hash {
            return;
        }
        if !self.has_quorum(chain, &polka, round, PREVOTE, &hash) {
            return;
        }
        self.valid_block = Some(block);
        self.valid_raw = kept;
        self.valid_round = round as i64;
        self.valid_polka = polka;
    }

    fn save_locked_block(&mut self, chain: &Chain) -> bool {
        let Some(path) = self.sign_state_path.clone() else { return true };
        if self.valid_block.is_none() {
            return true;
        }
        let mut w = Writer::new();
        w.u64(chain.height() + 1).u32(self.valid_round as u32).var(&self.valid_raw).u32(self.valid_polka.len() as u32);
        for vote in &self.valid_polka {
            w.raw(&vote.encode());
        }
        self.stored(write_whole(&format!("{path}.block"), &format!("{path}.block.tmp"), &w.done()))
    }

    fn save_sign_state(&mut self, chain: &Chain) -> bool {
        let Some(path) = self.sign_state_path.clone() else { return true };
        // the very text the Python node writes (json.dump), so that the two files can be compared
        let signed: Vec<String> = self.signed.iter().map(|((h, r, k), hash)| format!("[{h}, {r}, {k}, \"{}\"]", hex(hash))).collect();
        let locked = self.locked_hash.map_or("null".to_string(), |h| format!("\"{}\"", hex(&h)));
        let text = format!(
            "{{\"height\": {}, \"locked_hash\": {locked}, \"locked_round\": {}, \"signed\": [{}]}}",
            chain.height() + 1,
            self.locked_round,
            signed.join(", ")
        );
        self.stored(write_whole(&path, &format!("{path}.tmp"), text.as_bytes()))
    }

    fn stored(&mut self, done: std::io::Result<()>) -> bool {
        self.unsaved = done.is_err();
        self.storage_error = done.as_ref().err().map(|e| e.to_string());
        done.is_ok()
    }

    // ------------------------------------------------------------- consensus
    /// Sign a vote. A validator never signs two different votes for the same
    /// height, round and step: asked again, it repeats the first one. Nothing is
    /// signed that is not on disk first.
    fn sign(&mut self, chain: &Chain, height: u64, round: u32, kind: u8, block_hash: Hash, save: bool) -> Option<Vote> {
        if !self.is_validator(chain) {
            return None;
        }
        let key = (height, round, kind);
        let (block_hash, save) = match self.signed_at(&key) {
            Some(first) => (first, save), // signing anything else here would be a double vote
            None => {
                self.signed.push((key, block_hash));
                (block_hash, true)
            }
        };
        if (save || self.unsaved) && !self.save_sign_state(chain) {
            return None;
        }
        let kp = self.kp.as_ref()?;
        let (chain_id, shard_id) = (chain.params.chain_id, chain.state.shard_id);
        let signature = kp.sign(&crate::block::vote_hash(chain_id, shard_id, height, round, kind, &block_hash));
        Some(Vote { chain_id, shard_id, height, round, kind, block_hash, validator: kp.address(), signature })
    }

    pub fn sign_nil(&mut self, chain: &Chain, round: u32, kind: u8) -> Option<Vote> {
        self.sign(chain, chain.height() + 1, round, kind, NIL, false)
    }

    /// The vote this validator already decided for this step of the block in
    /// progress. It may still owe it: when its disk refused the write, the vote was
    /// decided and did not leave. Asked here, the write is tried again first. None
    /// when it decided nothing for this step, and while the disk still refuses.
    /// Never a new decision.
    pub fn owed(&mut self, chain: &Chain, round: u32, kind: u8) -> Option<Vote> {
        let key = (chain.height() + 1, round, kind);
        let first = self.signed_at(&key)?;
        self.sign(chain, key.0, round, kind, first, false)
    }

    fn has_quorum(&self, chain: &Chain, votes: &[Vote], round: u32, kind: u8, block_hash: &Hash) -> bool {
        let ballot = Ballot { chain_id: chain.params.chain_id, shard_id: chain.state.shard_id, height: chain.height() + 1, round, kind, block_hash };
        let good = valid_votes(votes, &ballot, &chain.validators, &chain.pubkeys);
        weight(good.keys(), &chain.validators) >= quorum(chain.validators.values().map(|n| *n as u64).sum())
    }

    /// The proposal of this validator for the round, or None when it already
    /// proposed another block for this round (before a restart) and may not
    /// propose a second one.
    pub fn propose(&mut self, chain: &mut Chain, mempool: &Mempool, round: u32, now_ms: u64) -> Option<Proposal> {
        let address = self.address()?;
        let height = chain.height() + 1;
        let key = (height, round, PROPOSAL);
        let first = self.signed_at(&key);
        let (block, pol_round, pol) = if let Some(valid) = &self.valid_block {
            // A block already gathered a prevote quorum this height: re-propose it.
            if first.is_some_and(|hash| hash != valid.hash()) {
                return None;
            }
            (valid.clone(), self.valid_round, self.valid_polka.clone())
        } else if first.is_some() {
            return None;
        } else {
            chain.drop_pending();
            let cap = chain.rules.ticket_cap(chain.params.max_block_tickets, height) as usize;
            let candidates = mempool.select(chain, chain.next_base_fee(), chain.params.max_block_txs as usize, Some(cap));
            let evidence = self.evidence();
            (chain.build_block(candidates, &evidence, &address, now_ms), -1, Vec::new())
        };
        let block_hash = block.hash();
        if first.is_none() {
            self.signed.push((key, block_hash));
        }
        if (first.is_none() || self.unsaved) && !self.save_sign_state(chain) {
            return None;
        }
        let signature = self.kp.as_ref()?.sign(&proposal_hash(chain.params.chain_id, height, round, &block_hash, pol_round));
        Some(Proposal { height, round, block, pol_round, pol, proposer: address, signature })
    }

    /// Is this proposal signed by the legitimate proposer of its round?
    pub fn check_proposal(&self, chain: &Chain, p: &Proposal) -> bool {
        let height = chain.height() + 1;
        if p.height != height {
            return false;
        }
        let Some(expected) = select_proposer(&chain.validators, &chain.tip_hash, height, p.round) else { return false };
        let digest = proposal_hash(chain.params.chain_id, height, p.round, &p.block.hash(), p.pol_round);
        p.proposer == expected && chain.pubkeys.get(&expected).is_some_and(|key| crypto::verify(key, &digest, &p.signature))
    }

    /// The prevote of this validator for a proposal: for its block if the block
    /// is valid and the lock allows it, for no block otherwise.
    pub fn on_proposal(&mut self, chain: &mut Chain, p: &Proposal, now_ms: Option<u64>) -> Option<Vote> {
        if !self.is_validator(chain) || !self.check_proposal(chain, p) {
            return None;
        }
        let block_hash = p.block.hash();
        let mut ok = !now_ms.is_some_and(|now| p.block.header.timestamp_ms > now + chain.params.max_clock_drift_ms);
        if ok && self.locked_hash.is_some_and(|locked| locked != block_hash) {
            // locked on another block: only a newer quorum of prevotes for this one releases the lock
            ok = self.locked_round < p.pol_round
                && p.pol_round < p.round as i64
                && self.has_quorum(chain, &p.pol, p.pol_round as u32, PREVOTE, &block_hash);
        }
        if ok {
            ok = chain.execute_pending(&p.block).is_ok();
        }
        self.sign(chain, chain.height() + 1, p.round, PREVOTE, if ok { block_hash } else { NIL }, false)
    }

    /// A quorum of prevotes for a block: lock on it and precommit it.
    pub fn on_polka(&mut self, chain: &mut Chain, block: &Block, round: u32, prevotes: &[Vote]) -> Option<Vote> {
        let block_hash = block.hash();
        if !self.is_validator(chain) || !self.has_quorum(chain, prevotes, round, PREVOTE, &block_hash) {
            return None;
        }
        if chain.execute_pending(block).is_err() {
            return None;
        }
        self.locked_hash = Some(block_hash);
        self.locked_round = round as i64;
        self.valid_block = Some(block.clone());
        self.valid_raw = block.encode();
        self.valid_round = round as i64;
        self.valid_polka = prevotes.to_vec();
        // on disk before the lock itself is recorded
        if !self.save_locked_block(chain) {
            return None;
        }
        self.sign(chain, chain.height() + 1, round, PRECOMMIT, block_hash, true)
    }

    /// A block with its finality certificate: it becomes the tip, and the height
    /// starts afresh (no lock, nothing signed).
    pub fn on_commit(&mut self, chain: &mut Chain, mempool: &mut Mempool, block: &Block, commit: &Commit) -> Result<(), CommitError> {
        chain.finalize(block, commit)?;
        let height = chain.height();
        self.reset_height();
        let senders: Vec<Address> = block.txs.iter().map(|tx| tx.sender()).collect();
        mempool.prune(chain, senders.iter());
        self.signed.retain(|(step, _)| step.0 > height);
        self.seen.retain(|key, _| key.1 > height);
        self.evidence.retain(|(address, _)| !chain.state.view(address).jailed);
        Ok(())
    }

    /// Record a vote seen on the network; keep proof if a validator signed twice.
    /// True when the vote is from a current validator and correctly signed.
    pub fn observe_vote(&mut self, chain: &Chain, vote: &Vote) -> bool {
        let Some(public) = chain.pubkeys.get(&vote.validator) else { return false };
        if vote.chain_id != chain.params.chain_id || vote.shard_id != chain.state.shard_id {
            return false;
        }
        if !crypto::verify(public, &vote.sign_hash(), &vote.signature) {
            return false;
        }
        let key = (vote.validator, vote.height, vote.round, vote.kind);
        match self.seen.get(&key) {
            None => {
                self.seen.insert(key, vote.clone());
            }
            Some(first) if first.block_hash != vote.block_hash => {
                let proof = Evidence { vote_a: first.clone(), vote_b: vote.clone() };
                match self.evidence.iter_mut().find(|(address, _)| *address == vote.validator) {
                    Some(held) => held.1 = proof,
                    None => self.evidence.push((vote.validator, proof)),
                }
            }
            Some(_) => {}
        }
        true
    }
}
