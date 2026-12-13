//! The chain of blocks: what a block must satisfy, and what it does to the
//! state (regam/chain.py).
//!
//! Auteur : Aziz Mernissi
//!
//! `apply` checks a block against the tip and the rules, executes it and
//! compares the state root with the one in its header. The finality certificate
//! of a block (the votes of more than two thirds of the committee) is checked by
//! the replay, step 4c: here a block is taken as final.
//!
//! There is no journal yet: a block that is refused leaves the state half
//! changed, and the chain refuses to go on. Executing a proposal and taking it
//! back comes with the node, step 5.

use crate::block::{Block, Header};
use crate::checkpoint::Picture;
use crate::crypto::{empty_root, Address, Hash};
use crate::exec::{apply_tx, check_evidence, check_static, Refused, Rule};
use crate::genesis::Genesis;
use crate::params::Params;
use crate::rsvm::receipts_root;
use crate::rules::Rules;
use crate::state::State;
use crate::tx::TICKET;
use std::collections::{BTreeMap, HashSet};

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

pub struct Chain {
    pub params: Params,
    pub rules: Rules,
    pub state: State,
    pub tip: Header,
    pub tip_hash: Hash,
    pub genesis_hash: Hash,
    /// Committee members able to vote the next block, with their votes.
    pub validators: BTreeMap<Address, u32>,
    broken: bool,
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
        if rules.call_tokens < crate::rules::NEVER {
            // Better to stop here than to follow such a network and drift from it.
            return Err("the rule CALL_TOKENS (tokens joined to a contract call) is active on this network: it is not in the Rust code yet".into());
        }
        let validators = state.validator_set(&genesis.params);
        Ok(Self { params: genesis.params.clone(), rules, state, tip_hash: genesis_hash, tip, genesis_hash, validators, broken: false })
    }

    /// A chain resumed from a picture of the state at the block `tip`. The
    /// picture is not trusted: it must be of this network and of this block,
    /// and rebuild the state root written in the block's header.
    pub fn resume(genesis: &Genesis, rules: Option<Rules>, picture: Picture, tip: Header) -> Result<Self, String> {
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
        chain.validators = state.validator_set(&chain.params);
        chain.state = state;
        chain.tip_hash = picture.tip_hash;
        chain.tip = tip;
        Ok(chain)
    }

    pub fn height(&self) -> u64 {
        self.tip.height
    }

    pub fn next_base_fee(&self) -> u64 {
        next_base_fee(&self.params, &self.tip)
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
        if hdr.votes_root != Block::votes_root(&block.votes) {
            return no("votes root mismatch");
        }
        if hdr.height == 1 && !block.votes.is_empty() {
            return no("the first block has no parent votes to carry");
        }
        if !block.inbound.is_empty() {
            return no("receipt for another shard"); // one shard: nothing comes from elsewhere
        }
        let (tokens, contracts, polw2) =
            (hdr.height >= self.rules.tokens, hdr.height >= self.rules.contracts, hdr.height >= self.rules.polw2);
        for tx in &block.txs {
            check_static(tx, p, tokens, contracts, polw2).map_err(|e| Refused(format!("invalid transaction: {e}")))?;
            if !tx.verify_signature() {
                return no("invalid transaction signature");
            }
        }
        Ok(())
    }

    /// Execute a block on the state; returns the state root it gives.
    pub fn execute(&mut self, block: &Block) -> Rule<Hash> {
        let (hdr, p, rules) = (&block.header, &self.params, &self.rules);
        let st = &mut self.state;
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

    /// Check a block, execute it, and make it the tip if its state root is the
    /// one its header announces.
    pub fn apply(&mut self, block: &Block) -> Rule<()> {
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
        self.tip = block.header.clone();
        self.tip_hash = self.tip.hash();
        self.validators = self.state.validator_set(&self.params);
        Ok(())
    }
}
