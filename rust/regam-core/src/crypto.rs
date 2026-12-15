//! Hashing, addresses, signatures and Merkle trees (regam/crypto.py).
//!
//! - BLAKE2b-256 with a per-purpose tag (the "personalization" of BLAKE2b).
//! - ML-DSA-65 signatures (FIPS 204), with an empty context, as the Python code.
//! - A public key starts with one algorithm byte.

use ml_dsa::signature::{Keypair, Signer, Verifier};
use ml_dsa::{EncodedSignature, EncodedVerifyingKey, MlDsa65, Signature, SigningKey, VerifyingKey};
use std::collections::HashSet;
use std::sync::Mutex;

pub const HASH_LEN: usize = 32;
pub const ADDR_LEN: usize = 32;
pub const SEED_LEN: usize = 32;
pub const ALG_MLDSA65: u8 = 0x01;
pub const RAW_PUB_LEN: usize = 1952;
pub const PUB_LEN: usize = 1 + RAW_PUB_LEN;
pub const SIG_LEN: usize = 3309;

pub type Hash = [u8; HASH_LEN];
pub type Address = [u8; ADDR_LEN];
pub const ZERO_HASH: Hash = [0; HASH_LEN];
pub const ZERO_ADDR: Address = [0; ADDR_LEN];

/// Domain-separated BLAKE2b-256. `tag` is at most 16 bytes.
pub fn h(tag: &[u8], parts: &[&[u8]]) -> Hash {
    let mut state = blake2b_simd::Params::new().hash_length(HASH_LEN).personal(tag).to_state();
    for p in parts {
        state.update(p);
    }
    state.finalize().as_bytes().try_into().expect("32 bytes")
}

pub fn address_from_pub(public: &[u8]) -> Address {
    h(b"regam/addr", &[public])
}

fn hex(bytes: &[u8]) -> String {
    const DIGITS: &[u8; 16] = b"0123456789abcdef";
    let mut out = String::with_capacity(bytes.len() * 2);
    for b in bytes {
        out.push(DIGITS[(b >> 4) as usize] as char);
        out.push(DIGITS[(b & 15) as usize] as char);
    }
    out
}

/// Human form with a 4-byte checksum: a typo is refused instead of burning funds.
pub fn format_address(addr: &Address) -> String {
    format!("RG{}{}", hex(addr), hex(&h(b"regam/cksum", &[addr])[..4]))
}

#[derive(Debug, PartialEq, Eq)]
pub enum AddressError {
    Malformed,
    BadChecksum,
}

impl std::fmt::Display for AddressError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(match self {
            AddressError::Malformed => "malformed address",
            AddressError::BadChecksum => "bad address checksum",
        })
    }
}

pub fn parse_address(text: &str) -> Result<Address, AddressError> {
    let digits = text.strip_prefix("RG").ok_or(AddressError::Malformed)?;
    if digits.len() != 2 * (ADDR_LEN + 4) || !digits.is_ascii() {
        return Err(AddressError::Malformed);
    }
    let mut raw = [0u8; ADDR_LEN + 4];
    for (i, pair) in digits.as_bytes().chunks(2).enumerate() {
        let s = std::str::from_utf8(pair).map_err(|_| AddressError::Malformed)?;
        raw[i] = u8::from_str_radix(s, 16).map_err(|_| AddressError::Malformed)?;
    }
    let addr: Address = raw[..ADDR_LEN].try_into().expect("32 bytes");
    if h(b"regam/cksum", &[&addr])[..4] != raw[ADDR_LEN..] {
        return Err(AddressError::BadChecksum);
    }
    Ok(addr)
}

/// Signatures already found valid, each kept under the hash of the three things that
/// make it valid: the key, the message and the signature itself.
///
/// A node meets the same signature several times: a vote when it arrives, again when
/// the round counts it, again in the certificate of its block and in the next block,
/// which carries it; a transaction when it enters the queue, again in its block.
/// Checking it once is enough: the answer cannot change. On the test network of
/// 15 December 2026 this second check was part of what made a Rust validator answer
/// after the others (rust/README.md, step 6).
///
/// Only valid signatures are kept, and never under less than the three things
/// together: a signature remembered by its message alone would let a false one pass.
struct Verified {
    known: HashSet<Hash>,
    /// Signatures given to `verify`, and those among them that were already known.
    asked: u64,
    found: u64,
}

/// Beyond this many signatures the memory starts again from nothing (6 MB at most).
const VERIFIED_MAX: usize = 200_000;

impl Verified {
    fn keep(&mut self, key: Hash) {
        if self.known.len() >= VERIFIED_MAX {
            self.known.clear();
        }
        self.known.insert(key);
    }
}

static VERIFIED: Mutex<Option<Verified>> = Mutex::new(None);

/// How many signatures were given to `verify` since the program started, and how many
/// of them were known already and not checked again.
pub fn verify_counts() -> (u64, u64) {
    let guard = VERIFIED.lock().unwrap_or_else(|e| e.into_inner());
    guard.as_ref().map_or((0, 0), |v| (v.asked, v.found))
}

/// True only for a valid signature under an accepted algorithm.
pub fn verify(public: &[u8], msg: &[u8], sig: &[u8]) -> bool {
    if public.len() != PUB_LEN || public[0] != ALG_MLDSA65 || sig.len() != SIG_LEN {
        return false;
    }
    // (the key and the signature have a fixed length each, the message is what lies between)
    let key = h(b"regam/verified", &[public, &(msg.len() as u64).to_be_bytes(), msg, sig]);
    {
        let mut guard = VERIFIED.lock().unwrap_or_else(|e| e.into_inner());
        let v = guard.get_or_insert_with(|| Verified { known: HashSet::new(), asked: 0, found: 0 });
        v.asked += 1;
        if v.known.contains(&key) {
            v.found += 1;
            return true;
        }
    }
    if !verify_now(public, msg, sig) {
        return false;
    }
    let mut guard = VERIFIED.lock().unwrap_or_else(|e| e.into_inner());
    if let Some(v) = guard.as_mut() {
        v.keep(key);
    }
    true
}

/// The check itself, every time it is asked.
pub fn verify_now(public: &[u8], msg: &[u8], sig: &[u8]) -> bool {
    if public.len() != PUB_LEN || public[0] != ALG_MLDSA65 || sig.len() != SIG_LEN {
        return false;
    }
    let Ok(enc_key) = EncodedVerifyingKey::<MlDsa65>::try_from(&public[1..]) else {
        return false;
    };
    let Ok(enc_sig) = EncodedSignature::<MlDsa65>::try_from(sig) else {
        return false;
    };
    let Some(signature) = Signature::<MlDsa65>::decode(&enc_sig) else {
        return false;
    };
    VerifyingKey::<MlDsa65>::decode(&enc_key).verify(msg, &signature).is_ok()
}

/// A key made from its 32-byte seed, as `KeyPair(seed)` in Python.
pub struct KeyPair {
    key: SigningKey<MlDsa65>,
    pub public: Vec<u8>,
    pub address: Address,
}

impl KeyPair {
    pub fn from_seed(seed: &[u8; SEED_LEN]) -> Self {
        let key = SigningKey::<MlDsa65>::from_seed(&(*seed).into());
        let mut public = Vec::with_capacity(PUB_LEN);
        public.push(ALG_MLDSA65);
        public.extend_from_slice(&key.verifying_key().encode());
        let address = address_from_pub(&public);
        Self { key, public, address }
    }

    /// Deterministic signature (FIPS 204, empty context). Python signs with fresh
    /// randomness: both are valid, the bytes differ, and a verifier accepts both.
    pub fn sign(&self, msg: &[u8]) -> Vec<u8> {
        let sig: Signature<MlDsa65> = self.key.sign(msg);
        sig.encode().to_vec()
    }
}

// ------------------------------------------------------------------ Merkle tree

pub fn empty_root() -> Hash {
    h(b"regam/empty", &[])
}

pub fn leaf_hash(data: &[u8]) -> Hash {
    h(b"regam/leaf", &[data])
}

pub fn node_hash(left: &Hash, right: &Hash) -> Hash {
    h(b"regam/node", &[left, right])
}

/// Root of the leaves. An odd node is promoted, never duplicated (duplicating it
/// is the Bitcoin flaw CVE-2012-2459, where two lists share one root).
pub fn merkle_root<T: AsRef<[u8]>>(leaves: &[T]) -> Hash {
    if leaves.is_empty() {
        return empty_root();
    }
    let mut level: Vec<Hash> = leaves.iter().map(|x| leaf_hash(x.as_ref())).collect();
    while level.len() > 1 {
        let mut next: Vec<Hash> = level.chunks_exact(2).map(|p| node_hash(&p[0], &p[1])).collect();
        if level.len() % 2 == 1 {
            next.push(level[level.len() - 1]);
        }
        level = next;
    }
    level[0]
}

/// An inclusion proof: (sibling hash, sibling is on the left) from leaf to root.
pub fn verify_merkle_proof(leaf: &[u8], proof: &[(Hash, bool)], root: &Hash) -> bool {
    let mut cur = leaf_hash(leaf);
    for (sibling, is_left) in proof {
        cur = if *is_left { node_hash(sibling, &cur) } else { node_hash(&cur, sibling) };
    }
    &cur == root
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_memory_of_checked_signatures_is_bounded() {
        let mut v = Verified { known: HashSet::new(), asked: 0, found: 0 };
        for i in 0..VERIFIED_MAX as u64 {
            v.keep(h(b"essai", &[&i.to_be_bytes()]));
        }
        assert_eq!(v.known.len(), VERIFIED_MAX);
        let last = h(b"essai", &[b"un de plus"]);
        v.keep(last);
        assert!(v.known.len() == 1 && v.known.contains(&last));
    }
}
