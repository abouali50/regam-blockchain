//! What the machine sees of the world (regam/rsvm/host.py): balances, records,
//! code and the block, through an overlay with a journal. A frame that reverts
//! takes back its own writes; only a transaction that ends well is flushed.

use crate::assets::{self, Piece};
use crate::crypto::{self, h, Address, Hash, ZERO_ADDR};
use std::collections::HashMap;

pub fn code_key(contract: &Address) -> Hash {
    h(b"regam/rsvm-code", &[contract])
}

pub fn storage_key(contract: &Address, key: &Hash) -> Hash {
    h(b"regam/rsvm-st", &[contract, key])
}

/// The address of the contract a transaction deploys: nobody can choose it.
pub fn contract_address(deployer: &Address, nonce: u64) -> Address {
    h(b"regam/contract", &[deployer, &nonce.to_be_bytes()])
}

pub fn token_key(tid: &Hash) -> Hash {
    h(b"regam/token", &[tid])
}

pub fn token_balance_key(tid: &Hash, holder: &Address) -> Hash {
    h(b"regam/token-bal", &[tid, holder])
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Log {
    pub address: Address,
    pub topics: Vec<Hash>,
    pub data: Vec<u8>,
}

/// The block the transaction runs in, and who sent it.
#[derive(Debug, Clone)]
pub struct Env {
    pub chain_id: u64,
    pub height: u64,
    pub timestamp_ms: u64,
    pub epoch: u64,
    pub origin: Address,
    /// Does the rule CALL_TOKENS apply to this block? Without it the instructions
    /// TOKENID and TOKENVALUE are invalid, and no call carries tokens.
    pub call_tokens: bool,
    /// The same for the rule CONTRACT_NFTS: without it the instructions NFTOWNER,
    /// NFTSEND, NFTID and NFTNUMBER are invalid, and no call carries a piece.
    pub contract_nfts: bool,
}

/// The store under the overlay: the state of the chain, or plain maps.
pub trait Base {
    fn record(&self, key: &Hash) -> Option<Vec<u8>>;
    fn balance(&self, addr: &Address) -> u128;
}

enum Undo {
    Record(Hash, Option<Option<Vec<u8>>>),
    Balance(Address, Option<u128>),
}

pub struct Host<'a, B: Base> {
    pub env: Env,
    base: &'a B,
    records: HashMap<Hash, Option<Vec<u8>>>,
    balances: HashMap<Address, u128>,
    journal: Vec<Undo>,
    pub logs: Vec<Log>,
}

/// What a transaction that ended well changes: records (None: removed) and balances.
pub struct Changes {
    pub records: Vec<(Hash, Option<Vec<u8>>)>,
    pub balances: Vec<(Address, u128)>,
}

impl<'a, B: Base> Host<'a, B> {
    pub fn new(base: &'a B, env: Env) -> Self {
        Self { env, base, records: HashMap::new(), balances: HashMap::new(), journal: Vec::new(), logs: Vec::new() }
    }

    // ------------------------------------------------------- records (overlay)
    pub fn record(&self, key: &Hash) -> Option<Vec<u8>> {
        match self.records.get(key) {
            Some(v) => v.clone(),
            None => self.base.record(key),
        }
    }

    pub fn set_record(&mut self, key: Hash, value: Option<Vec<u8>>) {
        if self.record(&key) == value {
            return;
        }
        self.journal.push(Undo::Record(key, self.records.get(&key).cloned()));
        self.records.insert(key, value);
    }

    // ------------------------------------------------------------- balances
    pub fn balance(&self, addr: &Address) -> u128 {
        match self.balances.get(addr) {
            Some(v) => *v,
            None => self.base.balance(addr),
        }
    }

    fn set_balance(&mut self, addr: Address, value: u128) {
        self.journal.push(Undo::Balance(addr, self.balances.get(&addr).copied()));
        self.balances.insert(addr, value);
    }

    /// Move REGAM; false (and nothing done) if `src` cannot pay or `dst` is the
    /// zero address. `amount` None: more than any balance can hold.
    pub fn transfer(&mut self, src: &Address, dst: &Address, amount: Option<u128>) -> bool {
        if dst == &ZERO_ADDR {
            return false;
        }
        let Some(amount) = amount else { return false };
        let held = self.balance(src);
        if held < amount {
            return false;
        }
        if amount != 0 && src != dst {
            self.set_balance(*src, held - amount);
            let to = self.balance(dst);
            self.set_balance(*dst, to.checked_add(amount).expect("more REGAM than the supply"));
        }
        true
    }

    // ------------------------------------------------------- code and storage
    pub fn code(&self, contract: &Address) -> Vec<u8> {
        self.record(&code_key(contract)).unwrap_or_default()
    }

    pub fn set_code(&mut self, contract: &Address, code: &[u8]) {
        self.set_record(code_key(contract), Some(code.to_vec()));
    }

    pub fn sload(&self, contract: &Address, key: &Hash) -> Hash {
        match self.record(&storage_key(contract, key)) {
            Some(v) if v.len() == 32 => v.try_into().expect("32 bytes"),
            _ => [0; 32],
        }
    }

    pub fn sstore(&mut self, contract: &Address, key: &Hash, value: &Hash) {
        let v = if value == &[0u8; 32] { None } else { Some(value.to_vec()) };
        self.set_record(storage_key(contract, key), v);
    }

    // ---------------------------------------------------------- native tokens
    fn token_units(&self, tid: &Hash, holder: &Address) -> u128 {
        match self.record(&token_balance_key(tid, holder)) {
            Some(raw) => raw.iter().fold(0u128, |acc, b| (acc << 8) | *b as u128),
            None => 0,
        }
    }

    fn set_token_units(&mut self, tid: &Hash, holder: &Address, amount: u128) {
        // A holder left with nothing keeps no record: the state holds no dust.
        let v = if amount == 0 { None } else { Some(amount.to_be_bytes().to_vec()) };
        self.set_record(token_balance_key(tid, holder), v);
    }

    pub fn token_balance(&self, tid: &Hash, holder: &Address) -> u128 {
        if self.record(&token_key(tid)).is_none() {
            return 0;
        }
        self.token_units(tid, holder)
    }

    pub fn token_send(&mut self, tid: &Hash, src: &Address, dst: &Address, amount: Option<u128>) -> bool {
        let Some(amount) = amount else { return false };
        if amount == 0 || dst == &ZERO_ADDR || self.record(&token_key(tid)).is_none() {
            return false;
        }
        let held = self.token_units(tid, src);
        if held < amount {
            return false;
        }
        if src != dst {
            self.set_token_units(tid, src, held - amount);
            let to = self.token_units(tid, dst);
            self.set_token_units(tid, dst, to.checked_add(amount).expect("more units than a supply"));
        }
        true
    }

    // ---------------------------------------------------------- unique pieces
    fn piece(&self, cid: &Hash, number: Option<u64>) -> Option<(u64, Piece)> {
        let number = number.filter(|n| *n != 0)?;
        let raw = self.record(&assets::piece_key(cid, number))?;
        Piece::decode(&raw).ok().map(|piece| (number, piece))
    }

    /// The owner of the piece `number` of the collection `cid`; the zero address
    /// if there is no such piece. `number` None: a number no piece can carry.
    pub fn nft_owner(&self, cid: &Hash, number: Option<u64>) -> Address {
        self.piece(cid, number).map(|(_, piece)| piece.owner).unwrap_or(ZERO_ADDR)
    }

    /// Give the piece to `dst`; false (and nothing done) unless `src` owns it and
    /// `dst` is a real address. Only its owner moves a piece, here as everywhere.
    pub fn nft_send(&mut self, cid: &Hash, number: Option<u64>, src: &Address, dst: &Address) -> bool {
        if dst == &ZERO_ADDR {
            return false;
        }
        let Some((number, mut piece)) = self.piece(cid, number) else { return false };
        if &piece.owner != src {
            return false;
        }
        if src != dst {
            piece.owner = *dst;
            self.set_record(assets::piece_key(cid, number), Some(piece.encode()));
        }
        true
    }

    pub fn pq_verify(&self, public: &[u8], msg: &[u8], sig: &[u8]) -> bool {
        crypto::verify(public, msg, sig)
    }

    // --------------------------------------------------------------- journal
    pub fn checkpoint(&self) -> (usize, usize) {
        (self.journal.len(), self.logs.len())
    }

    pub fn rollback(&mut self, cp: (usize, usize)) {
        while self.journal.len() > cp.0 {
            match self.journal.pop().expect("journal") {
                Undo::Record(key, Some(old)) => {
                    self.records.insert(key, old);
                }
                Undo::Record(key, None) => {
                    self.records.remove(&key);
                }
                Undo::Balance(addr, Some(old)) => {
                    self.balances.insert(addr, old);
                }
                Undo::Balance(addr, None) => {
                    self.balances.remove(&addr);
                }
            }
        }
        self.logs.truncate(cp.1);
    }

    /// The overlay, to write to the store (the transaction ended well).
    pub fn into_changes(self) -> Changes {
        Changes { records: self.records.into_iter().collect(), balances: self.balances.into_iter().collect() }
    }
}

/// A store over maps: a sandbox to run contracts without a chain.
#[derive(Default, Clone, Debug, PartialEq, Eq)]
pub struct MemoryBase {
    pub records: HashMap<Hash, Vec<u8>>,
    pub balances: HashMap<Address, u128>,
}

impl Base for MemoryBase {
    fn record(&self, key: &Hash) -> Option<Vec<u8>> {
        self.records.get(key).cloned()
    }
    fn balance(&self, addr: &Address) -> u128 {
        self.balances.get(addr).copied().unwrap_or(0)
    }
}

impl MemoryBase {
    pub fn apply(&mut self, changes: Changes) {
        for (key, value) in changes.records {
            match value {
                Some(v) => self.records.insert(key, v),
                None => self.records.remove(&key),
            };
        }
        for (addr, value) in changes.balances {
            if value == 0 {
                self.balances.remove(&addr);
            } else {
                self.balances.insert(addr, value);
            }
        }
    }
}
