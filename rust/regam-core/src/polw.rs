//! Light mining, version 2: the Equihash puzzle (regam/polw.py, rule POLW2).
//!
//! Solving one instance fills and sorts a list of 2^(c+1) hashes (Wagner's
//! algorithm); checking a solution recomputes 32 hashes.
//!
//! ```text
//! header   = h("regam/eqh-head", seed of the epoch | address | nonce)
//! X(i)     = first n bits of h("regam/equihash", header | i), n = 6c
//! solution = 32 distinct indices whose X XOR to zero, with Equihash's rules
//! ```

use crate::crypto::{h, Address, Hash};
use std::sync::atomic::{AtomicBool, Ordering};

pub const EQ_K: usize = 5;
pub const EQ_NONCE: usize = 8;
const COUNT: usize = 1 << EQ_K;
/// Entries kept per collision bucket while solving.
const CAP: usize = 8;

/// Bits that collide at each step, from the genesis parameter `puzzle_log_n`.
pub fn eq_c(puzzle_log_n: u32) -> u32 {
    puzzle_log_n + 2
}

/// Bytes of a packed solution: 32 indices of c + 1 bits.
pub fn solution_len(c: u32) -> usize {
    COUNT * (c as usize + 1) / 8
}

/// Bytes of the puzzle part of a version 2 ticket: nonce and solution.
pub fn proof_len(c: u32) -> usize {
    EQ_NONCE + solution_len(c)
}

pub fn eq_header(seed: &Hash, address: &Address, nonce: &[u8]) -> Hash {
    h(b"regam/eqh-head", &[seed, address, nonce])
}

fn x_of(c: u32, base: &blake2b_simd::State, index: u32) -> u128 {
    let n = (EQ_K as u32 + 1) * c;
    assert!(n <= 128, "puzzle too large for this implementation");
    let nbytes = ((n + 7) / 8) as usize;
    let mut state = base.clone();
    state.update(&index.to_be_bytes());
    let digest = state.finalize();
    let mut value: u128 = 0;
    for b in &digest.as_bytes()[..nbytes] {
        value = (value << 8) | *b as u128;
    }
    value >> (nbytes as u32 * 8 - n)
}

fn base_state(header: &Hash) -> blake2b_simd::State {
    let mut state = blake2b_simd::Params::new().hash_length(32).personal(b"regam/equihash").to_state();
    state.update(header);
    state
}

pub fn pack(c: u32, indices: &[u32]) -> Vec<u8> {
    let bits = c as usize + 1;
    let mut out = vec![0u8; indices.len() * bits / 8];
    let mut at = 0;
    for index in indices {
        for b in (0..bits).rev() {
            if (index >> b) & 1 == 1 {
                out[at / 8] |= 0x80 >> (at % 8);
            }
            at += 1;
        }
    }
    out
}

pub fn unpack(c: u32, data: &[u8]) -> Option<Vec<u32>> {
    let bits = c as usize + 1;
    if bits > 32 || data.len() * 8 != COUNT * bits {
        return None;
    }
    let mut out = Vec::with_capacity(COUNT);
    let mut at = 0;
    for _ in 0..COUNT {
        let mut index = 0u32;
        for _ in 0..bits {
            index = (index << 1) | ((data[at / 8] >> (7 - at % 8)) & 1) as u32;
            at += 1;
        }
        out.push(index);
    }
    Some(out)
}

/// 32 distinct indices that follow Equihash's rules: in every subtree of 2^r
/// indices the first r*c bits of the XOR are zero (all of them at the top), and
/// the left half starts with the smaller index.
pub fn eq_verify(c: u32, header: &Hash, indices: &[u32]) -> bool {
    if indices.len() != COUNT {
        return false;
    }
    let mut sorted = indices.to_vec();
    sorted.sort_unstable();
    if sorted.windows(2).any(|w| w[0] == w[1]) {
        return false;
    }
    let n = (EQ_K as u32 + 1) * c;
    let base = base_state(header);
    // (xor of the subtree, its first index)
    let mut level: Vec<(u128, u32)> = indices.iter().map(|&i| (x_of(c, &base, i), i)).collect();
    for r in 1..=EQ_K as u32 {
        let mut next = Vec::with_capacity(level.len() / 2);
        for pair in level.chunks_exact(2) {
            let ((xa, ia), (xb, ib)) = (pair[0], pair[1]);
            if ia >= ib {
                return false;
            }
            let x = xa ^ xb;
            let zero = if r == EQ_K as u32 { n } else { r * c };
            if x >> (n - zero) != 0 {
                return false;
            }
            next.push((x, ia));
        }
        level = next;
    }
    true
}

fn disjoint(a: &[u32], b: &[u32]) -> bool {
    a.iter().all(|x| !b.contains(x))
}

/// Every solution found for one instance (Wagner's algorithm), often 1 or 2.
pub fn eq_solve(c: u32, header: &Hash) -> Vec<Vec<u32>> {
    let n = (EQ_K as u32 + 1) * c;
    let base = base_state(header);
    let count = 1u32 << (c + 1);
    // rows of one round: the XOR so far, and the indices (2^(r-1) each) in `idx`
    let mut xs: Vec<u128> = (0..count).map(|i| x_of(c, &base, i)).collect();
    let mut idx: Vec<u32> = (0..count).collect();
    let mut width = 1usize;
    for r in 1..=EQ_K as u32 {
        let last = r == EQ_K as u32;
        let shift = if last { 0 } else { n - r * c };
        let mut order: Vec<u32> = (0..xs.len() as u32).collect();
        order.sort_unstable_by_key(|&i| (xs[i as usize] >> shift, i));
        let (mut nxs, mut nidx) = (Vec::new(), Vec::new());
        let mut start = 0;
        while start < order.len() {
            let key = xs[order[start] as usize] >> shift;
            let mut end = start + 1;
            while end < order.len() && xs[order[end] as usize] >> shift == key {
                end += 1;
            }
            let group = &order[start..end.min(if last { end } else { start + CAP })];
            for (a, &ra) in group.iter().enumerate() {
                for &rb in &group[a + 1..] {
                    let (ra, rb) = (ra as usize, rb as usize);
                    let x = xs[ra] ^ xs[rb];
                    if !last && x == 0 {
                        continue;
                    }
                    let (ia, ib) = (&idx[ra * width..(ra + 1) * width], &idx[rb * width..(rb + 1) * width]);
                    if !disjoint(ia, ib) {
                        continue;
                    }
                    nxs.push(x);
                    if ia[0] < ib[0] {
                        nidx.extend_from_slice(ia);
                        nidx.extend_from_slice(ib);
                    } else {
                        nidx.extend_from_slice(ib);
                        nidx.extend_from_slice(ia);
                    }
                }
            }
            start = end;
        }
        xs = nxs;
        idx = nidx;
        width *= 2;
    }
    idx.chunks_exact(COUNT).map(|s| s.to_vec()).collect()
}

/// A version 2 puzzle proof: nonce, then the packed solution of that instance.
pub fn verify2(puzzle_log_n: u32, seed: &Hash, address: &Address, proof: &[u8]) -> bool {
    let c = eq_c(puzzle_log_n);
    if proof.len() != proof_len(c) {
        return false;
    }
    match unpack(c, &proof[EQ_NONCE..]) {
        Some(indices) => eq_verify(c, &eq_header(seed, address, &proof[..EQ_NONCE]), &indices),
        None => false,
    }
}

/// Nonce and solution of the first instance that has one, from the nonce `start`.
pub fn solve2(puzzle_log_n: u32, seed: &Hash, address: &Address, start: u64) -> Vec<u8> {
    solve2_until(puzzle_log_n, seed, address, start, &AtomicBool::new(false)).expect("never stopped")
}

/// The same search, given up as soon as `stop` is set (the epoch ended): None then.
pub fn solve2_until(puzzle_log_n: u32, seed: &Hash, address: &Address, start: u64, stop: &AtomicBool) -> Option<Vec<u8>> {
    let c = eq_c(puzzle_log_n);
    let mut counter = start;
    loop {
        if stop.load(Ordering::Relaxed) {
            return None;
        }
        let nonce = counter.to_be_bytes();
        let header = eq_header(seed, address, &nonce);
        for indices in eq_solve(c, &header) {
            if eq_verify(c, &header, &indices) {
                let mut proof = nonce.to_vec();
                proof.extend_from_slice(&pack(c, &indices));
                return Some(proof);
            }
        }
        counter += 1;
    }
}

// ------------------------------------------------------------ version 1: scrypt

const SALT: &[u8] = b"regam/polw/1";

/// A version 1 ticket (before the rule POLW2): scrypt of seed | public key | nonce
/// must start with `puzzle_bits` zero bits. Memory-hard, fixed difficulty.
pub fn verify(p: &crate::params::Params, seed: &Hash, public: &[u8], nonce: &[u8]) -> bool {
    if nonce.len() != 8 || p.puzzle_log_n == 0 || p.puzzle_log_n > 30 || p.puzzle_bits > 64 {
        return false;
    }
    let Ok(params) = scrypt::Params::new(p.puzzle_log_n as u8, p.puzzle_r, 1) else {
        return false;
    };
    let mut input = seed.to_vec();
    input.extend_from_slice(public);
    input.extend_from_slice(nonce);
    let mut digest = [0u8; 32];
    if scrypt::scrypt(&input, SALT, &params, &mut digest).is_err() {
        return false;
    }
    if p.puzzle_bits == 0 {
        return true;
    }
    u64::from_be_bytes(digest[..8].try_into().expect("8 bytes")) >> (64 - p.puzzle_bits) == 0
}

/// Search a version 1 nonce from `start`, as polw.solve in Python: the first counter
/// whose digest meets the difficulty. None when `stop` is set before one is found.
pub fn solve(p: &crate::params::Params, seed: &Hash, public: &[u8], start: u64, stop: &AtomicBool) -> Option<[u8; 8]> {
    let mut counter = start;
    loop {
        if stop.load(Ordering::Relaxed) {
            return None;
        }
        let nonce = counter.to_be_bytes();
        if verify(p, seed, public, &nonce) {
            return Some(nonce);
        }
        counter = counter.checked_add(1)?;
    }
}
