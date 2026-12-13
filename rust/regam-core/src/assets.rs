//! Native tokens and collections of unique pieces (regam/tokens.py, regam/nfts.py):
//! their payloads, their ids and their records. No contract code runs: the rules
//! are the same for every token and every collection.
//!
//! Auteur : Aziz Mernissi
//!
//! The refusal messages are those of the Python code, word for word: the tests
//! compare them, so both implementations refuse for the same reason.

use crate::codec::{CodecError, Reader, Writer};
use crate::crypto::{h, Address, Hash};

pub const MAX_DECIMALS: u8 = 18;
pub const MAX_SYMBOL: usize = 12;
pub const MAX_NAME: usize = 48;
pub const MAX_LABEL: usize = 96;
pub const PIECE_ID_LEN: usize = 32 + 8;

fn symbol_ok(symbol: &[u8]) -> bool {
    symbol.iter().all(|c| c.is_ascii_uppercase() || c.is_ascii_digit())
}

/// The characters Python's `str.strip()` removes. Written out here: what a node
/// accepts must not depend on the Unicode tables of its language.
fn is_space(c: char) -> bool {
    matches!(c as u32,
        0x09..=0x0d | 0x1c..=0x20 | 0x85 | 0xa0 | 0x1680 | 0x2000..=0x200a
        | 0x2028 | 0x2029 | 0x202f | 0x205f | 0x3000)
}

/// Valid text, no control characters, no space at either end.
fn text(raw: &[u8], what: &str) -> Result<(), String> {
    let s = std::str::from_utf8(raw).map_err(|_| format!("the {what} is not valid text"))?;
    let outer = s.chars().next().is_some_and(is_space) || s.chars().last().is_some_and(is_space);
    if outer || s.chars().any(|c| (c as u32) < 32 || c as u32 == 127) {
        return Err(format!("the {what} has control characters or outer spaces"));
    }
    Ok(())
}

// --------------------------------------------------------------------- tokens

pub fn token_id(creator: &Address, nonce: u64) -> Hash {
    h(b"regam/token-id", &[creator, &nonce.to_be_bytes()])
}

pub fn token_key(tid: &[u8]) -> Hash {
    h(b"regam/token", &[tid])
}

pub fn balance_key(tid: &[u8], holder: &Address) -> Hash {
    h(b"regam/token-bal", &[tid, holder])
}

/// What a creation payload describes: decimals | open | symbol | name.
pub struct TokenSpec<'a> {
    pub decimals: u8,
    pub open: bool,
    pub symbol: &'a [u8],
    pub name: &'a [u8],
}

pub fn parse_create(payload: &[u8]) -> Result<TokenSpec<'_>, String> {
    if payload.len() < 5 {
        return Err("malformed token description".into());
    }
    let (decimals, is_open, n) = (payload[0], payload[1], payload[2] as usize);
    let symbol = &payload[3..payload.len().min(3 + n)];
    let rest = &payload[payload.len().min(3 + n)..];
    if decimals > MAX_DECIMALS {
        return Err("too many decimals".into());
    }
    if is_open > 1 {
        return Err("a token is created closed (0) or open (1)".into());
    }
    if !(1..=MAX_SYMBOL).contains(&n) || symbol.len() != n || !symbol_ok(symbol) {
        return Err("a symbol is 1 to 12 capital letters or digits".into());
    }
    if rest.is_empty() || rest.len() != 1 + rest[0] as usize || !(1..=MAX_NAME).contains(&(rest[0] as usize)) {
        return Err("a name is 1 to 48 bytes".into());
    }
    let name = &rest[1..];
    if std::str::from_utf8(name).is_err() {
        return Err("the name is not valid text".into());
    }
    text(name, "name")?;
    Ok(TokenSpec { decimals, open: is_open == 1, symbol, name })
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Token {
    pub creator: Address,
    pub supply: u128,
    pub decimals: u8,
    /// The creator may still issue more.
    pub open: bool,
    pub symbol: Vec<u8>,
    pub name: Vec<u8>,
    /// Height of the block that created it.
    pub created: u64,
}

impl Token {
    pub fn encode(&self) -> Vec<u8> {
        let mut w = Writer::new();
        w.u8(1).raw(&self.creator).u128(self.supply).u8(self.decimals).u8(self.open as u8);
        w.var(&self.symbol).var(&self.name).u64(self.created);
        w.done()
    }

    pub fn decode(data: &[u8]) -> Result<Self, CodecError> {
        let mut r = Reader::new(data);
        if r.u8()? != 1 {
            return Err(CodecError::Trailing);
        }
        let (creator, supply, decimals, open) = (r.array()?, r.u128()?, r.u8()?, r.u8()?);
        if open > 1 {
            return Err(CodecError::Trailing);
        }
        let t = Self {
            creator,
            supply,
            decimals,
            open: open == 1,
            symbol: r.var_max(MAX_SYMBOL)?.to_vec(),
            name: r.var_max(MAX_NAME)?.to_vec(),
            created: r.u64()?,
        };
        r.end()?;
        Ok(t)
    }
}

/// A balance record: the amount on 16 bytes; nothing when it is zero.
pub fn units(raw: Option<&Vec<u8>>) -> u128 {
    raw.map_or(0, |b| b.iter().fold(0u128, |acc, x| (acc << 8) | *x as u128))
}

// ---------------------------------------------------------------- collections

pub fn collection_id(creator: &Address, nonce: u64) -> Hash {
    h(b"regam/coll-id", &[creator, &nonce.to_be_bytes()])
}

pub fn collection_key(cid: &[u8]) -> Hash {
    h(b"regam/coll", &[cid])
}

pub fn piece_key(cid: &[u8], number: u64) -> Hash {
    h(b"regam/nft", &[cid, &number.to_be_bytes()])
}

/// (collection id, number) of a piece named by a payload.
pub fn split_piece_id(payload: &[u8]) -> Result<(&[u8], u64), String> {
    if payload.len() != PIECE_ID_LEN {
        return Err("a piece is named by its collection and its number".into());
    }
    let number = u64::from_be_bytes(payload[32..].try_into().expect("8 bytes"));
    if number == 0 {
        return Err("pieces are numbered from 1".into());
    }
    Ok((&payload[..32], number))
}

/// (symbol, name) of a collection payload.
pub fn parse_collection(payload: &[u8]) -> Result<(&[u8], &[u8]), String> {
    if payload.len() < 4 {
        return Err("malformed collection description".into());
    }
    let n = payload[0] as usize;
    let symbol = &payload[1..payload.len().min(1 + n)];
    let rest = &payload[payload.len().min(1 + n)..];
    if !(1..=MAX_SYMBOL).contains(&n) || symbol.len() != n || !symbol_ok(symbol) {
        return Err("a symbol is 1 to 12 capital letters or digits".into());
    }
    if rest.is_empty() || rest.len() != 1 + rest[0] as usize || !(1..=MAX_NAME).contains(&(rest[0] as usize)) {
        return Err("a name is 1 to 48 bytes".into());
    }
    text(&rest[1..], "name")?;
    Ok((symbol, &rest[1..]))
}

/// (collection id, digest, label) of a new piece.
pub fn parse_piece(payload: &[u8]) -> Result<(&[u8], &[u8], &[u8]), String> {
    if payload.len() < 65 {
        return Err("malformed piece".into());
    }
    let rest = &payload[64..];
    if rest.len() != 1 + rest[0] as usize || rest[0] as usize > MAX_LABEL {
        return Err("a label is at most 96 bytes".into());
    }
    text(&rest[1..], "label")?;
    Ok((&payload[..32], &payload[32..64], &rest[1..]))
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Collection {
    pub creator: Address,
    /// Pieces ever added: the number of the last one.
    pub minted: u64,
    /// Pieces that still exist.
    pub live: u64,
    pub open: bool,
    pub symbol: Vec<u8>,
    pub name: Vec<u8>,
    pub created: u64,
}

impl Collection {
    pub fn encode(&self) -> Vec<u8> {
        let mut w = Writer::new();
        w.u8(1).raw(&self.creator).u64(self.minted).u64(self.live).u8(self.open as u8);
        w.var(&self.symbol).var(&self.name).u64(self.created);
        w.done()
    }

    pub fn decode(data: &[u8]) -> Result<Self, CodecError> {
        let mut r = Reader::new(data);
        if r.u8()? != 1 {
            return Err(CodecError::Trailing);
        }
        let (creator, minted, live, open) = (r.array()?, r.u64()?, r.u64()?, r.u8()?);
        if open > 1 || live > minted {
            return Err(CodecError::Trailing);
        }
        let c = Self {
            creator,
            minted,
            live,
            open: open == 1,
            symbol: r.var_max(MAX_SYMBOL)?.to_vec(),
            name: r.var_max(MAX_NAME)?.to_vec(),
            created: r.u64()?,
        };
        r.end()?;
        Ok(c)
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Piece {
    pub owner: Address,
    pub digest: Hash,
    pub label: Vec<u8>,
}

impl Piece {
    pub fn encode(&self) -> Vec<u8> {
        let mut w = Writer::new();
        w.u8(1).raw(&self.owner).raw(&self.digest).var(&self.label);
        w.done()
    }

    pub fn decode(data: &[u8]) -> Result<Self, CodecError> {
        let mut r = Reader::new(data);
        if r.u8()? != 1 {
            return Err(CodecError::Trailing);
        }
        let p = Self { owner: r.array()?, digest: r.array()?, label: r.var_max(MAX_LABEL)?.to_vec() };
        r.end()?;
        Ok(p)
    }
}
