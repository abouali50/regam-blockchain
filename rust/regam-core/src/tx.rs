//! Transactions (regam/transaction.py): their bytes, their id, their signature.
//! The rules of each kind (check_static, apply_tx) come with the state, step 4.

use crate::codec::{CodecError, Reader, Writer};
use crate::crypto::{self, Address, Hash, KeyPair, ADDR_LEN, PUB_LEN, SIG_LEN, ZERO_ADDR};

pub const TRANSFER: u8 = 1;
pub const STAKE: u8 = 2;
pub const UNSTAKE: u8 = 3;
pub const TICKET: u8 = 4;
pub const TOKEN_CREATE: u8 = 5;
pub const TOKEN_TRANSFER: u8 = 6;
pub const TOKEN_MINT: u8 = 7;
pub const TOKEN_BURN: u8 = 8;
pub const TOKEN_CLOSE: u8 = 9;
pub const COLLECTION_CREATE: u8 = 10;
pub const NFT_MINT: u8 = 11;
pub const NFT_TRANSFER: u8 = 12;
pub const NFT_BURN: u8 = 13;
pub const COLLECTION_CLOSE: u8 = 14;
pub const CONTRACT_DEPLOY: u8 = 15;
pub const CONTRACT_CALL: u8 = 16;
/// A call that joins units of one native token (rule CALL_TOKENS): the payload is
/// the token id (32 bytes), the units (8 bytes, not zero), then the call data.
pub const CONTRACT_CALL_TOKEN: u8 = 17;
/// A call that joins one unique piece (rule CONTRACT_NFTS).
pub const CONTRACT_CALL_NFT: u8 = 18;

/// Longest payload a decoded transaction may hold, as in the Python code.
pub const MAX_PAYLOAD: usize = 1 << 16;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Transaction {
    pub chain_id: u32,
    pub kind: u8,
    pub sender_pub: Vec<u8>,
    pub nonce: u64,
    pub to: Address,
    pub amount: u64,
    pub fee: u64,
    pub payload_type: u8,
    pub payload: Vec<u8>,
    pub signature: Vec<u8>,
}

impl Transaction {
    /// A miner's ticket for `epoch` (transaction.ticket in Python). `proof` is the
    /// whole proof: the nonce (version 1), or the Equihash proof followed by the
    /// beacon part (version 2). `candidate`: the miner sits on the committee if drawn.
    pub fn ticket(kp: &KeyPair, epoch: u64, proof: &[u8], nonce: u64, fee: u64, chain_id: u32, candidate: bool) -> Self {
        let mut payload = epoch.to_be_bytes().to_vec();
        payload.extend_from_slice(proof);
        payload.push(candidate as u8);
        let mut tx = Self {
            chain_id,
            kind: TICKET,
            sender_pub: kp.public.clone(),
            nonce,
            to: ZERO_ADDR,
            amount: 0,
            fee,
            payload_type: 0, // public
            payload,
            signature: Vec::new(),
        };
        tx.signature = kp.sign(&tx.hash());
        tx
    }

    /// What is hashed and signed: every field but the signature.
    pub fn signing_bytes(&self) -> Vec<u8> {
        let mut w = Writer::new();
        w.u32(self.chain_id).u8(self.kind).raw(&self.sender_pub).u64(self.nonce);
        w.raw(&self.to).u64(self.amount).u64(self.fee).u8(self.payload_type).var(&self.payload);
        w.done()
    }

    /// The transaction id: the hash of the signed fields only, so nobody changes
    /// it by tweaking the signature.
    pub fn hash(&self) -> Hash {
        crypto::h(b"regam/tx", &[&self.signing_bytes()])
    }

    pub fn sender(&self) -> Address {
        crypto::address_from_pub(&self.sender_pub)
    }

    pub fn verify_signature(&self) -> bool {
        crypto::verify(&self.sender_pub, &self.hash(), &self.signature)
    }

    pub fn encode(&self) -> Vec<u8> {
        let mut out = self.signing_bytes();
        out.extend_from_slice(&self.signature);
        out
    }

    pub fn decode(data: &[u8]) -> Result<Self, CodecError> {
        let mut r = Reader::new(data);
        let tx = Self {
            chain_id: r.u32()?,
            kind: r.u8()?,
            sender_pub: r.raw(PUB_LEN)?.to_vec(),
            nonce: r.u64()?,
            to: r.array::<ADDR_LEN>()?,
            amount: r.u64()?,
            fee: r.u64()?,
            payload_type: r.u8()?,
            payload: r.var_max(MAX_PAYLOAD)?.to_vec(),
            signature: r.raw(SIG_LEN)?.to_vec(),
        };
        r.end()?;
        Ok(tx)
    }
}
