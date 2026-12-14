//! Blocks, votes and commit certificates (regam/block.py).

use crate::codec::{CodecError, Reader, Writer};
use crate::crypto::{self, merkle_root, Address, Hash, ADDR_LEN, HASH_LEN, SIG_LEN};
use crate::tx::{Transaction, TICKET};

pub const PREVOTE: u8 = 1;
pub const PRECOMMIT: u8 = 2;
/// Not a vote: the step under which a proposer's own double-sign guard files its proposal.
pub const PROPOSAL: u8 = 0;
/// A vote for "no block this round".
pub const NIL: Hash = [0u8; HASH_LEN];

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Header {
    pub chain_id: u32,
    pub shard_id: u32,
    pub height: u64,
    pub parent_hash: Hash,
    pub tx_root: Hash,
    pub ticket_root: Hash,
    pub evidence_root: Hash,
    pub receipt_root: Hash,
    pub inbound_root: Hash,
    pub votes_root: Hash,
    pub state_root: Hash,
    pub timestamp_ms: u64,
    pub proposer: Address,
    pub base_fee: u64,
    pub tx_count: u32,
    /// Root of the block's contract receipts, from the rule CONTRACT_RECEIPTS;
    /// absent before it, and the header is then encoded as it always was.
    pub rsvm_root: Option<Hash>,
}

impl Header {
    pub fn encode(&self) -> Vec<u8> {
        let mut w = Writer::new();
        w.u32(self.chain_id).u32(self.shard_id).u64(self.height);
        w.raw(&self.parent_hash).raw(&self.tx_root).raw(&self.ticket_root).raw(&self.evidence_root);
        w.raw(&self.receipt_root).raw(&self.inbound_root).raw(&self.votes_root).raw(&self.state_root);
        w.u64(self.timestamp_ms);
        w.raw(&self.proposer).u64(self.base_fee).u32(self.tx_count);
        if let Some(root) = &self.rsvm_root {
            w.raw(root);
        }
        w.done()
    }

    pub fn decode(data: &[u8]) -> Result<Self, CodecError> {
        let mut r = Reader::new(data);
        let mut hdr = Self {
            chain_id: r.u32()?,
            shard_id: r.u32()?,
            height: r.u64()?,
            parent_hash: r.array()?,
            tx_root: r.array()?,
            ticket_root: r.array()?,
            evidence_root: r.array()?,
            receipt_root: r.array()?,
            inbound_root: r.array()?,
            votes_root: r.array()?,
            state_root: r.array()?,
            timestamp_ms: r.u64()?,
            proposer: r.array::<ADDR_LEN>()?,
            base_fee: r.u64()?,
            tx_count: r.u32()?,
            rsvm_root: None,
        };
        if r.left() > 0 {
            hdr.rsvm_root = Some(r.array::<HASH_LEN>()?);
        }
        r.end()?;
        Ok(hdr)
    }

    pub fn hash(&self) -> Hash {
        crypto::h(b"regam/header", &[&self.encode()])
    }
}

/// What a validator signs when it votes. The shard is signed too: a vote "for no
/// block" would otherwise be valid on every shard where the validator sits.
pub fn vote_hash(chain_id: u32, shard_id: u32, height: u64, round: u32, kind: u8, block_hash: &Hash) -> Hash {
    let mut w = Writer::new();
    w.u32(chain_id).u32(shard_id).u64(height).u32(round).u8(kind).raw(block_hash);
    crypto::h(b"regam/vote", &[&w.done()])
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Vote {
    pub chain_id: u32,
    pub shard_id: u32,
    pub height: u64,
    pub round: u32,
    pub kind: u8,
    pub block_hash: Hash,
    pub validator: Address,
    pub signature: Vec<u8>,
}

impl Vote {
    pub fn sign_hash(&self) -> Hash {
        vote_hash(self.chain_id, self.shard_id, self.height, self.round, self.kind, &self.block_hash)
    }

    fn write(&self, w: &mut Writer) {
        w.u32(self.chain_id).u32(self.shard_id).u64(self.height).u32(self.round);
        w.u8(self.kind).raw(&self.block_hash).raw(&self.validator).raw(&self.signature);
    }

    pub fn encode(&self) -> Vec<u8> {
        let mut w = Writer::new();
        self.write(&mut w);
        w.done()
    }

    pub fn read(r: &mut Reader) -> Result<Self, CodecError> {
        Ok(Self {
            chain_id: r.u32()?,
            shard_id: r.u32()?,
            height: r.u64()?,
            round: r.u32()?,
            kind: r.u8()?,
            block_hash: r.array()?,
            validator: r.array()?,
            signature: r.raw(SIG_LEN)?.to_vec(),
        })
    }
}

/// What a proposer signs: the block of a round, and the round of the prevote quorum
/// that justifies proposing it again (-1: none).
pub fn proposal_hash(chain_id: u32, height: u64, round: u32, block_hash: &Hash, pol_round: i64) -> Hash {
    let mut w = Writer::new();
    w.u32(chain_id).u64(height).u32(round).raw(block_hash).u32((pol_round + 1) as u32);
    crypto::h(b"regam/proposal", &[&w.done()])
}

/// A block proposed for a round, signed by the proposer of that round.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Proposal {
    pub height: u64,
    pub round: u32,
    pub block: Block,
    /// Round of the prevote quorum justifying a re-proposal, or -1.
    pub pol_round: i64,
    /// Those prevotes.
    pub pol: Vec<Vote>,
    pub proposer: Address,
    pub signature: Vec<u8>,
}

impl Proposal {
    pub fn encode(&self) -> Vec<u8> {
        let mut w = Writer::new();
        w.u64(self.height).u32(self.round).var(&self.block.encode());
        w.u32((self.pol_round + 1) as u32).u32(self.pol.len() as u32);
        for v in &self.pol {
            v.write(&mut w);
        }
        w.raw(&self.proposer).raw(&self.signature);
        w.done()
    }

    pub fn decode(data: &[u8]) -> Result<Self, CodecError> {
        let mut r = Reader::new(data);
        let (height, round, block) = (r.u64()?, r.u32()?, Block::decode(r.var()?)?);
        let pol_round = r.u32()? as i64 - 1;
        let n = r.u32()?;
        if n > 10_000 {
            return Err(CodecError::TooLong); // too many votes in proposal
        }
        let mut pol = Vec::with_capacity(n as usize);
        for _ in 0..n {
            pol.push(Vote::read(&mut r)?);
        }
        let proposal = Self { height, round, block, pol_round, pol, proposer: r.array()?, signature: r.raw(SIG_LEN)?.to_vec() };
        r.end()?;
        Ok(proposal)
    }
}

/// Two different votes signed by one validator for the same height, round and step.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Evidence {
    pub vote_a: Vote,
    pub vote_b: Vote,
}

impl Evidence {
    pub fn encode(&self) -> Vec<u8> {
        let mut w = Writer::new();
        self.vote_a.write(&mut w);
        self.vote_b.write(&mut w);
        w.done()
    }

    pub fn decode(data: &[u8]) -> Result<Self, CodecError> {
        let mut r = Reader::new(data);
        let ev = Self { vote_a: Vote::read(&mut r)?, vote_b: Vote::read(&mut r)? };
        r.end()?;
        Ok(ev)
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Block {
    pub header: Header,
    pub txs: Vec<Transaction>,
    pub evidence: Vec<Evidence>,
    /// Receipts from other shards, kept as their bytes: read with the shards (step 4).
    pub inbound: Vec<Vec<u8>>,
    /// Precommits that finalized the parent block.
    pub votes: Vec<Vote>,
}

impl Block {
    pub fn hash(&self) -> Hash {
        self.header.hash()
    }

    pub fn tx_root(txs: &[Transaction]) -> Hash {
        let leaves: Vec<Vec<u8>> = txs
            .iter()
            .map(|tx| {
                let mut leaf = tx.hash().to_vec();
                leaf.extend_from_slice(&tx.signature);
                leaf
            })
            .collect();
        merkle_root(&leaves)
    }

    pub fn ticket_root(txs: &[Transaction]) -> Hash {
        let leaves: Vec<Hash> = txs.iter().filter(|tx| tx.kind == TICKET).map(|tx| tx.hash()).collect();
        merkle_root(&leaves)
    }

    pub fn evidence_root(evidence: &[Evidence]) -> Hash {
        let leaves: Vec<Vec<u8>> = evidence.iter().map(|ev| ev.encode()).collect();
        merkle_root(&leaves)
    }

    pub fn inbound_root(inbound: &[Vec<u8>]) -> Hash {
        merkle_root(inbound)
    }

    pub fn votes_root(votes: &[Vote]) -> Hash {
        let leaves: Vec<Vec<u8>> = votes.iter().map(|v| v.encode()).collect();
        merkle_root(&leaves)
    }

    pub fn encode(&self) -> Vec<u8> {
        let mut w = Writer::new();
        w.var(&self.header.encode()).u32(self.txs.len() as u32);
        for tx in &self.txs {
            w.var(&tx.encode());
        }
        w.u32(self.evidence.len() as u32);
        for ev in &self.evidence {
            w.var(&ev.encode());
        }
        w.u32(self.inbound.len() as u32);
        for inb in &self.inbound {
            w.var(inb);
        }
        w.u32(self.votes.len() as u32);
        for v in &self.votes {
            v.write(&mut w);
        }
        w.done()
    }

    pub fn decode(data: &[u8]) -> Result<Self, CodecError> {
        let mut r = Reader::new(data);
        let header = Header::decode(r.var()?)?;
        let mut txs = Vec::new();
        for _ in 0..r.u32()? {
            txs.push(Transaction::decode(r.var()?)?);
        }
        let mut evidence = Vec::new();
        for _ in 0..r.u32()? {
            evidence.push(Evidence::decode(r.var()?)?);
        }
        let mut inbound = Vec::new();
        for _ in 0..r.u32()? {
            inbound.push(r.var()?.to_vec());
        }
        let mut votes = Vec::new();
        for _ in 0..r.u32()? {
            votes.push(Vote::read(&mut r)?);
        }
        r.end()?;
        Ok(Self { header, txs, evidence, inbound, votes })
    }
}

/// Finality certificate: precommits from more than 2/3 of the votes.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Commit {
    pub height: u64,
    pub round: u32,
    pub block_hash: Hash,
    pub votes: Vec<Vote>,
}

impl Commit {
    pub fn encode(&self) -> Vec<u8> {
        let mut w = Writer::new();
        w.u64(self.height).u32(self.round).raw(&self.block_hash).u32(self.votes.len() as u32);
        for v in &self.votes {
            v.write(&mut w);
        }
        w.done()
    }

    pub fn decode(data: &[u8]) -> Result<Self, CodecError> {
        let mut r = Reader::new(data);
        let (height, round, block_hash) = (r.u64()?, r.u32()?, r.array()?);
        let mut votes = Vec::new();
        for _ in 0..r.u32()? {
            votes.push(Vote::read(&mut r)?);
        }
        r.end()?;
        Ok(Self { height, round, block_hash, votes })
    }
}
