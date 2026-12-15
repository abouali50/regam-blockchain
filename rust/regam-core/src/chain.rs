//! The chain of blocks: what a block must satisfy, and what it does to the
//! state (regam/chain.py).
//!
//! Auteur : Aziz Mernissi
//!
//! `commit_block` takes a block with its finality certificate: the votes of
//! more than two thirds of the committee are checked first, then the block
//! against the tip and the rules, then it is executed and its state root
//! compared with the one in its header. This is what a replay does for every
//! block since the genesis.
//!
//! `commit_block` works in place, which is what a replay wants: a block that is
//! refused leaves the state half changed, and the chain refuses to go on.
//!
//! A validator needs more (step 5c): to execute a proposed block before voting
//! for it, and to take it back if another block wins. `execute_pending` and
//! `build_block` run on a copy of the state, kept aside with the exact bytes of
//! the block; `finalize` adopts that copy once the block has its certificate,
//! and touches nothing when anything fails.

use crate::block::{Block, Commit, Evidence, Header, Vote, PRECOMMIT};
use crate::checkpoint::Picture;
use crate::consensus::{quorum, verify_commit, weight};
use crate::crypto::{self, empty_root, Address, Hash};
use crate::exec::{apply_tx, check_evidence, check_static, Active, Refused, Rule};
use crate::genesis::Genesis;
use crate::params::Params;
use crate::rsvm::receipts_root;
use crate::rules::Rules;
use crate::state::State;
use crate::tx::{Transaction, TICKET};
use std::collections::{BTreeMap, HashMap, HashSet};

fn no<T>(why: impl Into<String>) -> Rule<T> {
    Err(Refused(why.into()))
}

/// The fee is fixed at `base_fee`. Only when blocks are more than half full does
/// a congestion surcharge build up (12.5 % per block at most), capped at
/// `max_fee_multiplier` times the fixed fee.
pub fn next_base_fee(p: &Params, parent: &Header) -> u64 {
    let target = (p.max_block_txs as i128 / 2).max(1);
    let count = parent.tx_count as i128;
    // floor divisions, as Python's `//` on a negative number
    let mut delta = (parent.base_fee as i128 * (count - target)).div_euclid(target).div_euclid(8);
    if count > target && delta == 0 {
        delta = 1;
    }
    let fee = (p.base_fee as i128).max(parent.base_fee as i128 + delta);
    fee.min(p.base_fee as i128 * p.max_fee_multiplier as i128) as u64
}

/// Why a block with its certificate was not made the tip. The two are told apart
/// because they do not call for the same answer: a certificate that does not hold
/// says nothing against the body of the block, a body that does not hold is never
/// tried again.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum CommitError {
    /// The votes: not for this block, not from this committee, or not enough.
    Certificate(String),
    /// The block itself.
    Block(String),
}

impl std::fmt::Display for CommitError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            CommitError::Certificate(why) | CommitError::Block(why) => f.write_str(why),
        }
    }
}

/// A block executed and not final: the state it gives, kept apart.
struct Pending {
    hash: Hash,
    /// Its exact bytes: the block id is the hash of the header, and another body
    /// may come under the same id.
    raw: Vec<u8>,
    state: State,
}

pub struct Chain {
    pub params: Params,
    pub rules: Rules,
    pub state: State,
    pub tip: Header,
    pub tip_hash: Hash,
    pub genesis_hash: Hash,
    /// Committee members able to vote the next block, with their votes.
    pub validators: BTreeMap<Address, u32>,
    /// Their public keys.
    pub pubkeys: HashMap<Address, Vec<u8>>,
    /// The committee that voted the tip, and its keys: the next block carries
    /// their votes, so that the chain records who voted and who did not.
    pub tip_validators: BTreeMap<Address, u32>,
    pub tip_pubkeys: HashMap<Address, Vec<u8>>,
    /// The votes of the tip's certificate, already checked: a vote carried by the
    /// next block that is one of them is not verified a second time.
    pub tip_votes: BTreeMap<Address, Vote>,
    /// The round of that certificate: a vote for the tip that arrives late must be
    /// of that round to be kept.
    pub tip_round: u32,
    /// The stuck height of the last restart applied (rules.recoveries), if any.
    pub recovered_at: Option<u64>,
    broken: bool,
    pending: Option<Pending>,
}

impl Chain {
    /// A chain at its genesis, with the rules of its network (rules.rs).
    pub fn new(genesis: &Genesis) -> Result<Self, String> {
        Self::with_rules(genesis, None)
    }

    /// `rules`: None for those of the network; a test network may set its own.
    pub fn with_rules(genesis: &Genesis, rules: Option<Rules>) -> Result<Self, String> {
        let mut state = genesis.build_state()?;
        let tip = genesis.header(&mut state);
        let genesis_hash = tip.hash();
        let rules = rules.unwrap_or_else(|| Rules::of(&genesis_hash));
        let mut chain = Self {
            params: genesis.params.clone(),
            rules,
            state,
            tip_hash: genesis_hash,
            tip,
            genesis_hash,
            validators: BTreeMap::new(),
            pubkeys: HashMap::new(),
            tip_validators: BTreeMap::new(),
            tip_pubkeys: HashMap::new(),
            tip_votes: BTreeMap::new(),
            tip_round: 0,
            recovered_at: None,
            broken: false,
            pending: None,
        };
        chain.refresh_validators();
        Ok(chain)
    }

    /// Who may vote the next block, read from the state; a restart listed for the
    /// next height is applied first.
    fn refresh_validators(&mut self) {
        self.apply_recovery();
        self.validators = self.state.validator_set(&self.params);
        self.pubkeys = self.validators.keys().map(|a| (*a, self.state.view(a).pubkey.clone())).collect();
    }

    /// At the tip just before a listed stuck height, put the listed members aside:
    /// their votes leave the quorum, their deposit stays. Done on the state of the
    /// tip, before that block is voted, the same way on every node and on every
    /// replay; applying it twice changes nothing.
    fn apply_recovery(&mut self) {
        let next = self.tip.height + 1;
        let Some(plan) = self.rules.recoveries.get(&next).cloned() else { return };
        let until = self.state.epoch.max(self.params.epoch_of(next));
        let listed: HashSet<Address> = plan.iter().map(|(a, _)| *a).collect();
        if self.state.validator_set(&self.params).keys().all(|a| listed.contains(a)) {
            return; // never empty the committee: the version is wrong, nothing is done
        }
        for (addr, epochs) in &plan {
            if self.state.accounts.contains_key(addr) && self.state.view(addr).barred_until < until + epochs {
                self.state.account_mut(addr).barred_until = until + epochs;
            }
        }
        self.recovered_at = Some(next);
    }

    /// A chain resumed from a picture of the state at the block `tip`. The
    /// picture is not trusted: it must be of this network and of this block,
    /// and rebuild the state root written in the block's header. With the
    /// certificate of that block, its votes are checked against the committee
    /// the picture names.
    pub fn resume(genesis: &Genesis, rules: Option<Rules>, picture: Picture, tip: Header, certificate: Option<&Commit>) -> Result<Self, String> {
        let mut chain = Self::with_rules(genesis, rules)?;
        let mut state = picture.state;
        if picture.genesis_hash != chain.genesis_hash {
            return Err("the picture comes from another network".into());
        }
        if tip.height != picture.height || tip.hash() != picture.tip_hash {
            return Err("the block is not the one the picture describes".into());
        }
        if state.root() != tip.state_root {
            return Err("the state root of the picture is not the one of the block".into());
        }
        if !state.check_supply() {
            return Err("the coins of the picture do not add up".into());
        }
        chain.tip_validators = picture.tip_validators.iter().map(|(a, (n, _))| (*a, *n as u32)).collect();
        chain.tip_pubkeys = picture.tip_validators.into_iter().map(|(a, (_, key))| (a, key)).collect();
        if let Some(commit) = certificate {
            chain.tip_votes = verify_commit(commit, &picture.tip_hash, tip.height, chain.params.chain_id, state.shard_id, &chain.tip_validators, &chain.tip_pubkeys)
                .map_err(|e| format!("the certificate of the block of the picture: {e}"))?;
            chain.tip_round = commit.round;
        }
        chain.state = state;
        chain.tip_hash = picture.tip_hash;
        chain.tip = tip;
        chain.refresh_validators();
        Ok(chain)
    }

    pub fn height(&self) -> u64 {
        self.tip.height
    }

    pub fn next_base_fee(&self) -> u64 {
        next_base_fee(&self.params, &self.tip)
    }

    /// Epoch and puzzle seed that a ticket included in the next block must use.
    pub fn mining_info(&self) -> (u64, Hash) {
        let next = self.height() + 1;
        // a new epoch opens with the next block: its seed is the hash of this one
        let seed = if self.params.is_epoch_start(next) { self.tip_hash } else { self.state.epoch_seed };
        (self.params.epoch_of(next), seed)
    }

    /// The form of a ticket accepted in the next block: 1, or 2 under POLW2.
    pub fn puzzle_version(&self) -> u8 {
        if self.height() + 1 >= self.rules.polw2 { 2 } else { 1 }
    }

    /// What a block must satisfy before it is executed.
    pub fn check_static(&self, block: &Block) -> Rule<()> {
        let (hdr, p) = (&block.header, &self.params);
        if hdr.chain_id != p.chain_id || hdr.shard_id != self.state.shard_id {
            return no("wrong chain id");
        }
        if hdr.height != self.height() + 1 || hdr.parent_hash != self.tip_hash {
            return no("block does not extend the current tip");
        }
        if hdr.timestamp_ms < self.tip.timestamp_ms + p.block_time_ms {
            // Rewards are paid per block: blocks may not come faster than the block time.
            return no("block comes too early after its parent");
        }
        if hdr.tx_count as usize != block.txs.len() || block.txs.len() > p.max_block_txs as usize {
            return no("bad transaction count");
        }
        let tickets = block.txs.iter().filter(|tx| tx.kind == TICKET).count();
        if tickets > self.rules.ticket_cap(p.max_block_tickets, hdr.height) as usize {
            return no("too many mining tickets in the block");
        }
        if hdr.base_fee != self.next_base_fee() {
            return no("wrong base fee");
        }
        if !self.validators.contains_key(&hdr.proposer) {
            return no("proposer is not in the committee");
        }
        if hdr.tx_root != Block::tx_root(&block.txs) {
            return no("transaction root mismatch");
        }
        if hdr.ticket_root != Block::ticket_root(&block.txs) {
            return no("ticket root mismatch");
        }
        if hdr.evidence_root != Block::evidence_root(&block.evidence) {
            return no("evidence root mismatch");
        }
        if block.inbound.len() > p.max_block_inbound as usize {
            return no("too many receipts in the block");
        }
        if hdr.inbound_root != Block::inbound_root(&block.inbound) {
            return no("inbound receipt root mismatch");
        }
        if hdr.rsvm_root.is_some() != (hdr.height >= self.rules.contract_receipts) {
            return no("contract receipts root present before its rule, or missing after it");
        }
        self.check_votes(block)?;
        if !block.inbound.is_empty() {
            return no("receipt for another shard"); // one shard: nothing comes from elsewhere
        }
        let active = Active::at(&self.rules, hdr.height);
        for tx in &block.txs {
            check_static(tx, p, active).map_err(|e| Refused(format!("invalid transaction: {e}")))?;
            if !tx.verify_signature() {
                return no("invalid transaction signature");
            }
        }
        Ok(())
    }

    fn tip_vote_ok(&self, v: &Vote, round: u32) -> bool {
        (v.chain_id, v.shard_id, v.height, v.round, v.kind) == (self.params.chain_id, self.state.shard_id, self.height(), round, PRECOMMIT)
            && v.block_hash == self.tip_hash
            && self.tip_validators.contains_key(&v.validator)
            && self.tip_pubkeys.get(&v.validator).is_some_and(|key| crypto::verify(key, &v.sign_hash(), &v.signature))
    }

    /// A block carries the votes that finalized its parent: nothing else, no vote
    /// twice, all of one round, and enough of them to be a finality certificate.
    /// The round is the one of the votes themselves: two nodes may hold
    /// certificates of different rounds for the same block.
    fn check_votes(&self, block: &Block) -> Rule<()> {
        let hdr = &block.header;
        if hdr.votes_root != Block::votes_root(&block.votes) {
            return no("votes root mismatch");
        }
        if hdr.height == 1 {
            if !block.votes.is_empty() {
                return no("the first block has no parent votes to carry");
            }
            return Ok(());
        }
        let mut seen: HashSet<Address> = HashSet::new();
        let round = block.votes.first().map_or(0, |v| v.round);
        for v in &block.votes {
            let known = self.tip_votes.get(&v.validator) == Some(v);
            if seen.contains(&v.validator) || v.round != round || !(known || self.tip_vote_ok(v, round)) {
                return no("invalid vote among the votes of the parent block");
            }
            seen.insert(v.validator);
        }
        let total: u64 = self.tip_validators.values().map(|n| *n as u64).sum();
        if weight(seen.iter(), &self.tip_validators) < quorum(total) {
            return no("the block does not carry the votes that finalized its parent");
        }
        Ok(())
    }

    /// Execute a block on the state; returns the state root it gives.
    pub fn execute(&mut self, block: &Block) -> Rule<Hash> {
        Self::run(&mut self.state, block, &self.params, &self.rules)
    }

    /// The same on any state: the chain's own, or a copy kept aside.
    fn run(st: &mut State, block: &Block, p: &Params, rules: &Rules) -> Rule<Hash> {
        let hdr = &block.header;
        let signers: HashSet<Address> = block.votes.iter().map(|v| v.validator).collect();
        st.note_votes(hdr.height, &signers, p);
        st.begin_block(hdr.height, &hdr.parent_hash, hdr.timestamp_ms, p, rules);
        for ev in &block.evidence {
            check_evidence(st, ev, hdr.height, p, rules)?;
            st.slash(&ev.vote_a.validator, p);
        }
        let mut fees: u128 = 0;
        for tx in &block.txs {
            fees += apply_tx(st, tx, hdr.base_fee, hdr.height, p, rules)?;
        }
        st.end_block(&hdr.proposer, fees, hdr.height, p);
        if hdr.receipt_root != empty_root() {
            return no("receipt root mismatch");
        }
        let expected = (hdr.height >= rules.contract_receipts).then(|| receipts_root(&st.receipts_rsvm));
        if hdr.rsvm_root != expected {
            return no("contract receipts root mismatch");
        }
        Ok(st.root())
    }

    /// A block with its finality certificate: the certificate is checked against
    /// the committee that may vote it, then the block is checked, executed, and
    /// made the tip if its state root is the one its header announces.
    pub fn commit_block(&mut self, block: &Block, commit: &Commit) -> Rule<()> {
        let height = self.height() + 1;
        if block.header.height != height {
            return no("block does not extend the current tip");
        }
        let votes = verify_commit(commit, &block.hash(), height, self.params.chain_id, self.state.shard_id, &self.validators, &self.pubkeys)?;
        self.advance(block, votes, commit.round)
    }

    /// The same for a block already known to be final, without its certificate.
    pub fn apply(&mut self, block: &Block) -> Rule<()> {
        self.advance(block, BTreeMap::new(), 0)
    }

    // -------------------------------------------- what a validator needs
    /// Forget the block that was executed and is not final.
    pub fn drop_pending(&mut self) {
        self.pending = None;
    }

    /// The exact bytes of the block executed and not final, if there is one.
    pub fn pending_raw(&self) -> Option<&[u8]> {
        self.pending.as_ref().map(|p| &p.raw[..])
    }

    /// Validate a block by executing it, on a copy of the state. The result is
    /// kept (not final) so that committing the same block later costs nothing
    /// more. The block id is the header hash: a body that is not the one executed
    /// may come under the same id, so the result is reused only for the very
    /// same bytes.
    pub fn execute_pending(&mut self, block: &Block) -> Rule<()> {
        let (hash, raw) = (block.hash(), block.encode());
        if self.pending.as_ref().is_some_and(|p| p.hash == hash && p.raw == raw) {
            return Ok(());
        }
        self.pending = None;
        self.check_static(block)?;
        // The copy shares what the block does not touch (layered.rs): what the last
        // final block wrote goes into the tables first, now that nothing else holds them.
        self.state.settle();
        let mut state = self.state.clone();
        if Self::run(&mut state, block, &self.params, &self.rules)? != block.header.state_root {
            return no("state root mismatch");
        }
        self.pending = Some(Pending { hash, raw, state });
        Ok(())
    }

    /// Assemble the next block. Candidates must already be signature-checked (the
    /// queue does it); any that no longer apply are simply left out, and so is
    /// evidence a block would refuse. The block carries every vote this node
    /// holds for the tip. It is executed as it is built, and kept as the block
    /// that is not final yet.
    pub fn build_block<'t>(
        &mut self,
        candidates: impl IntoIterator<Item = &'t Transaction>,
        evidence: &[Evidence],
        proposer: &Address,
        timestamp_ms: u64,
    ) -> Block {
        self.pending = None;
        self.state.settle(); // (as in execute_pending: the copy below shares what the block does not touch)
        let (p, rules) = (&self.params, &self.rules);
        let (height, base_fee) = (self.height() + 1, self.next_base_fee());
        let timestamp_ms = timestamp_ms.max(self.tip.timestamp_ms + p.block_time_ms);
        let votes: Vec<Vote> = self.tip_votes.values().cloned().collect(); // in the order of the addresses
        let mut st = self.state.clone();
        st.note_votes(height, &self.tip_votes.keys().copied().collect(), p);
        st.begin_block(height, &self.tip_hash, timestamp_ms, p, rules);
        let mut included = Vec::new();
        for ev in evidence {
            if check_evidence(&st, ev, height, p, rules).is_err() {
                continue;
            }
            st.slash(&ev.vote_a.validator, p);
            included.push(ev.clone());
        }
        let (mut txs, mut fees, mut tickets) = (Vec::new(), 0u128, 0u32);
        let cap = rules.ticket_cap(p.max_block_tickets, height);
        for tx in candidates {
            if txs.len() >= p.max_block_txs as usize {
                break;
            }
            if tx.kind == TICKET && tickets >= cap {
                continue;
            }
            let Ok(fee) = apply_tx(&mut st, tx, base_fee, height, p, rules) else { continue };
            fees += fee;
            tickets += (tx.kind == TICKET) as u32;
            txs.push(tx.clone());
        }
        st.end_block(proposer, fees, height, p);
        let header = Header {
            chain_id: p.chain_id,
            shard_id: st.shard_id,
            height,
            parent_hash: self.tip_hash,
            tx_root: Block::tx_root(&txs),
            ticket_root: Block::ticket_root(&txs),
            evidence_root: Block::evidence_root(&included),
            receipt_root: empty_root(), // one shard: nothing leaves for another
            inbound_root: Block::inbound_root(&[]),
            votes_root: Block::votes_root(&votes),
            state_root: st.root(),
            timestamp_ms,
            proposer: *proposer,
            base_fee,
            tx_count: txs.len() as u32,
            rsvm_root: (height >= rules.contract_receipts).then(|| receipts_root(&st.receipts_rsvm)),
        };
        let block = Block { header, txs, evidence: included, inbound: Vec::new(), votes };
        self.pending = Some(Pending { hash: block.hash(), raw: block.encode(), state: st });
        block
    }

    /// A block with its finality certificate, as a validator takes it: the block
    /// is executed apart (or already was), and becomes the tip only if the
    /// certificate and the block both hold. Nothing changes otherwise.
    pub fn finalize(&mut self, block: &Block, commit: &Commit) -> Result<(), CommitError> {
        let height = self.height() + 1;
        if block.header.height != height {
            return Err(CommitError::Certificate("block does not extend the current tip".into()));
        }
        let votes = verify_commit(commit, &block.hash(), height, self.params.chain_id, self.state.shard_id, &self.validators, &self.pubkeys)
            .map_err(|e| CommitError::Certificate(e.0))?;
        if self.broken {
            return Err(CommitError::Block("a refused block left the state half changed".into()));
        }
        self.execute_pending(block).map_err(|e| CommitError::Block(e.0))?;
        self.state = self.pending.take().expect("the block was just executed").state;
        self.adopt(block, votes, commit.round);
        Ok(())
    }

    /// A vote for the tip that arrived after it was final: kept for the next
    /// block, so that a slow but honest validator is not counted as absent.
    pub fn add_tip_vote(&mut self, vote: &Vote) -> bool {
        if self.tip_votes.contains_key(&vote.validator) || !self.tip_vote_ok(vote, self.tip_round) {
            return false;
        }
        self.tip_votes.insert(vote.validator, vote.clone());
        true
    }

    fn advance(&mut self, block: &Block, votes: BTreeMap<Address, Vote>, round: u32) -> Rule<()> {
        if self.broken {
            return no("a refused block left the state half changed: start again from a picture or from the genesis");
        }
        self.check_static(block)?;
        let done = self.execute(block).and_then(|root| {
            if root != block.header.state_root {
                return no("state root mismatch");
            }
            Ok(())
        });
        if done.is_err() {
            self.broken = true;
            return done;
        }
        self.adopt(block, votes, round);
        Ok(())
    }

    /// The state is the one after `block`: make the block the tip.
    fn adopt(&mut self, block: &Block, votes: BTreeMap<Address, Vote>, round: u32) {
        self.pending = None;
        // The state is alone to hold its tables again: what the block wrote on top of them
        // goes in, so that the copy made for the next block stays cheap (layered.rs).
        self.state.settle();
        self.tip = block.header.clone();
        self.tip_hash = self.tip.hash();
        // the committee that voted this block, before the block changed it
        self.tip_validators = std::mem::take(&mut self.validators);
        self.tip_pubkeys = std::mem::take(&mut self.pubkeys);
        self.tip_votes = votes;
        self.tip_round = round;
        self.refresh_validators();
    }
}
