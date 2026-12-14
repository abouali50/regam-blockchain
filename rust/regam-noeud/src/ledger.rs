//! What a node holds, shared between the part that follows the network and the
//! part that answers the API: the chain, the queue of pending transactions, and
//! the recent blocks.
//!
//! Auteur : Aziz Mernissi

use regam_core::chain::Chain;
use regam_core::crypto::Hash;
use regam_core::exec::{Refused, Rule};
use regam_core::mempool::Mempool;
use regam_core::rsvm::receipt::receipts_root;
use regam_core::{Block, Commit, Transaction};
use std::collections::BTreeMap;

/// Blocks kept in memory for the API (this node has no database yet).
pub const BLOCKS_KEPT: usize = 2_000;
/// Transactions taken from the API and not yet handed to the peer.
pub const OUTBOX_MAX: usize = 1_000;

pub struct Kept {
    pub block: Block,
    pub commit: Commit,
    /// Root of the block's contract receipts, computed here when the block ran.
    pub receipts_root: Hash,
}

pub struct Ledger {
    pub chain: Chain,
    pub mempool: Mempool,
    pub blocks: BTreeMap<u64, Kept>,
    /// Node key of this node, and of the peer it follows.
    pub node_id: [u8; 32],
    pub peer: Option<[u8; 32]>,
    /// May the API take transactions? Off unless asked for.
    pub accept_tx: bool,
    /// Transactions the API took, waiting to be handed to the peer.
    pub outbox: Vec<Vec<u8>>,
}

impl Ledger {
    pub fn new(chain: Chain, node_id: [u8; 32]) -> Self {
        Self { chain, mempool: Mempool::default(), blocks: BTreeMap::new(), node_id, peer: None, accept_tx: false, outbox: Vec::new() }
    }

    /// A final block from the network: checked in full (certificate, votes,
    /// signatures, rules, state root), then the queue drops what it made obsolete.
    pub fn commit(&mut self, block: Block, commit: Commit) -> Rule<()> {
        self.chain.commit_block(&block, &commit)?;
        self.mempool.prune(&self.chain, block.txs.iter().map(|tx| tx.sender()).collect::<Vec<_>>().iter());
        let receipts_root = receipts_root(&self.chain.state.receipts_rsvm);
        self.blocks.insert(block.header.height, Kept { block, commit, receipts_root });
        while self.blocks.len() > BLOCKS_KEPT {
            self.blocks.pop_first();
        }
        Ok(())
    }

    /// A block the consensus of this node just made final: the chain and the queue
    /// already have it, it joins the recent blocks.
    pub fn keep(&mut self, block: Block, commit: Commit) {
        let receipts_root = receipts_root(&self.chain.state.receipts_rsvm);
        self.blocks.insert(block.header.height, Kept { block, commit, receipts_root });
        while self.blocks.len() > BLOCKS_KEPT {
            self.blocks.pop_first();
        }
    }

    /// A transaction heard from the network: taken if the queue accepts it.
    pub fn hear(&mut self, raw: &[u8]) -> bool {
        Transaction::decode(raw).is_ok_and(|tx| self.mempool.add(&self.chain, tx).is_ok())
    }

    /// A transaction given to the API: into the queue, then to the peer.
    pub fn submit(&mut self, tx: Transaction) -> Rule<Hash> {
        if self.outbox.len() >= OUTBOX_MAX {
            return Err(Refused("too many transactions waiting to be sent".into()));
        }
        let (hash, raw) = (tx.hash(), tx.encode());
        self.mempool.add(&self.chain, tx)?;
        self.outbox.push(raw);
        Ok(hash)
    }
}
