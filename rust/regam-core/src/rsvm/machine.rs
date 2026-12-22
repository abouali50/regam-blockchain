//! The interpreter (regam/rsvm/machine.py). A frame runs the code of one
//! contract: a stack of at most 1024 words, a memory paid for as it grows, and a
//! gas counter that pays every instruction before it runs.
//!
//! As in the reference: no re-entry (a contract already running cannot be called
//! again), TRANSFER pays without running code, unsigned 256-bit integers only,
//! and a call depth of 64.

use super::host::{Base, Host, Log};
use super::opcodes::{self as op, jump_destinations, memory_cost, OPS};
use crate::crypto::{Address, Hash};
use ruint::aliases::U256;

pub const MAX_STACK: usize = 1024;
pub const MAX_CALL_DEPTH: usize = 64;
pub const MAX_MEMORY: usize = 1 << 24;

/// One call: who calls whom, with what value, data and gas.
pub struct Message {
    pub caller: Address,
    pub to: Address,
    pub value: U256,
    pub data: Vec<u8>,
    pub gas: u64,
    /// None: the code recorded for `to`.
    pub code: Option<Vec<u8>>,
    pub depth: usize,
    /// Under the rule CALL_TOKENS, the native token joined to the call (its id)
    /// and how many units of it; zero units: no token joined. Only a transaction
    /// joins tokens: a contract calling another one cannot.
    pub token: Hash,
    pub token_value: U256,
    /// Under the rule CONTRACT_NFTS, the unique piece joined to the call: the id
    /// of its collection and its number; number zero: no piece joined. Only a
    /// transaction joins a piece, and never together with tokens.
    pub nft: Hash,
    pub nft_number: u64,
}

impl Message {
    /// A call without tokens or a piece joined.
    pub fn plain(caller: Address, to: Address, value: U256, data: Vec<u8>, gas: u64, depth: usize) -> Self {
        Self { caller, to, value, data, gas, code: None, depth, token: [0; 32], token_value: U256::ZERO, nft: [0; 32], nft_number: 0 }
    }
}

/// How a call ended. A failure that is not a revert consumed all its gas.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Outcome {
    pub success: bool,
    pub gas_left: u64,
    pub output: Vec<u8>,
}

/// Why a frame stopped without returning.
enum Halt {
    /// The contract asked to undo its frame: its return data and the gas left.
    Revert(Vec<u8>, u64),
    /// A rule of the machine was broken: all the gas of the frame is consumed.
    Error,
}

fn word(bytes: &[u8]) -> U256 {
    U256::from_be_slice(bytes)
}

fn bytes32(x: U256) -> Hash {
    x.to_be_bytes::<32>()
}

fn small(x: U256) -> Option<usize> {
    let limbs = x.as_limbs();
    if limbs[1] != 0 || limbs[2] != 0 || limbs[3] != 0 || limbs[0] > MAX_MEMORY as u64 * 4 {
        return None;
    }
    Some(limbs[0] as usize)
}

fn amount(x: U256) -> Option<u128> {
    let limbs = x.as_limbs();
    if limbs[2] != 0 || limbs[3] != 0 {
        return None;
    }
    Some(limbs[0] as u128 | (limbs[1] as u128) << 64)
}

/// The number of a piece: None for a value no piece can carry (more than 64 bits).
/// Zero stays zero: the host answers that no piece has it.
fn piece_number(x: U256) -> Option<u64> {
    let limbs = x.as_limbs();
    if limbs[1] != 0 || limbs[2] != 0 || limbs[3] != 0 {
        return None;
    }
    Some(limbs[0])
}

fn flag(b: bool) -> U256 {
    if b { U256::from(1u8) } else { U256::ZERO }
}

struct Frame<'c> {
    code: &'c [u8],
    address: Address,
    caller: Address,
    value: U256,
    data: &'c [u8],
    gas: u64,
    depth: usize,
    token: Hash,
    token_value: U256,
    nft: Hash,
    nft_number: u64,
    stack: Vec<U256>,
    memory: Vec<u8>,
    memory_gas: u64,
    pc: usize,
    returndata: Vec<u8>,
}

impl Frame<'_> {
    fn spend(&mut self, amount: u64) -> Result<(), Halt> {
        if amount > self.gas {
            self.gas = 0;
            return Err(Halt::Error);
        }
        self.gas -= amount;
        Ok(())
    }

    /// Gas counted per word or per byte of a size the contract chose: the size
    /// may be any 256-bit number, and then no gas can pay for it.
    fn spend_per(&mut self, price: u64, count: U256) -> Result<(), Halt> {
        match small(count).and_then(|n| (n as u64).checked_mul(price)) {
            Some(cost) => self.spend(cost),
            None => {
                self.gas = 0;
                Err(Halt::Error)
            }
        }
    }

    /// Make sure memory covers [offset, offset+size) and pay for the growth.
    /// Returns the range, or None for an empty one (any offset is then fine).
    fn grow(&mut self, offset: U256, size: U256) -> Result<Option<(usize, usize)>, Halt> {
        if size.is_zero() {
            return Ok(None);
        }
        let (Some(offset), Some(size)) = (small(offset), small(size)) else { return Err(Halt::Error) };
        let end = offset + size;
        if end > MAX_MEMORY {
            return Err(Halt::Error);
        }
        let need = (end + 31) / 32 * 32;
        if need > self.memory.len() {
            let cost = memory_cost(need as u64 / 32);
            self.spend(cost - self.memory_gas)?;
            self.memory_gas = cost;
            self.memory.resize(need, 0);
        }
        Ok(Some((offset, size)))
    }

    fn read(&mut self, offset: U256, size: U256) -> Result<Vec<u8>, Halt> {
        Ok(match self.grow(offset, size)? {
            Some((off, size)) => self.memory[off..off + size].to_vec(),
            None => Vec::new(),
        })
    }

    fn write(&mut self, offset: U256, data: &[u8]) -> Result<(), Halt> {
        if let Some((off, size)) = self.grow(offset, U256::from(data.len()))? {
            self.memory[off..off + size].copy_from_slice(data);
        }
        Ok(())
    }

    fn pop(&mut self) -> U256 {
        self.stack.pop().expect("checked against the instruction table")
    }

    /// Copy `size` bytes of `source` from `src` into memory at `dst`, zeros past its end.
    fn copy(&mut self, source: &[u8], dst: U256, src: U256, size: U256) -> Result<(), Halt> {
        let words = (size + U256::from(31u8)) >> 5;
        self.spend_per(op::GAS_COPY_WORD, words)?;
        if let Some((off, size)) = self.grow(dst, size)? {
            let from = small(src).filter(|s| *s < source.len());
            let chunk = match from {
                Some(s) => &source[s..source.len().min(s + size)],
                None => &[][..],
            };
            self.memory[off..off + chunk.len()].copy_from_slice(chunk);
            self.memory[off + chunk.len()..off + size].fill(0);
        }
        Ok(())
    }
}

fn words_of(size: U256) -> U256 {
    (size + U256::from(31u8)) >> 5
}

/// Executes calls against a host. One Machine per transaction.
pub struct Machine<'h, 'a, B: Base> {
    pub host: &'h mut Host<'a, B>,
    /// Contracts on the call stack (no re-entry).
    active: Vec<Address>,
}

impl<'h, 'a, B: Base> Machine<'h, 'a, B> {
    pub fn new(host: &'h mut Host<'a, B>) -> Self {
        Self { host, active: Vec::new() }
    }

    fn failed(gas_left: u64) -> Outcome {
        Outcome { success: false, gas_left, output: Vec::new() }
    }

    /// Run a call. Value moves first; everything the frame did is undone if it
    /// fails or reverts, and the logs it emitted are dropped with it.
    pub fn call(&mut self, msg: Message) -> Outcome {
        if msg.depth > MAX_CALL_DEPTH {
            return Self::failed(0);
        }
        let code = match &msg.code {
            Some(c) => c.clone(),
            None => self.host.code(&msg.to),
        };
        let cp = self.host.checkpoint();
        if !msg.value.is_zero() && !self.host.transfer(&msg.caller, &msg.to, amount(msg.value)) {
            return Self::failed(msg.gas);
        }
        // the tokens joined to the call move after the value; both come back if the call fails
        if !msg.token_value.is_zero()
            && !(self.host.env.call_tokens && self.host.token_send(&msg.token, &msg.caller, &msg.to, amount(msg.token_value)))
        {
            self.host.rollback(cp);
            return Self::failed(msg.gas);
        }
        // the piece joined to the call moves last; everything comes back if the call fails
        if msg.nft_number != 0
            && !(self.host.env.contract_nfts && self.host.nft_send(&msg.nft, Some(msg.nft_number), &msg.caller, &msg.to))
        {
            self.host.rollback(cp);
            return Self::failed(msg.gas);
        }
        if code.is_empty() {
            return Outcome { success: true, gas_left: msg.gas, output: Vec::new() };
        }
        if self.active.contains(&msg.to) {
            self.host.rollback(cp);
            return Self::failed(msg.gas);
        }
        self.active.push(msg.to);
        let result = self.run(&msg, &code);
        self.active.pop();
        match result {
            Ok((output, gas_left)) => Outcome { success: true, gas_left, output },
            Err(Halt::Revert(output, gas_left)) => {
                self.host.rollback(cp);
                Outcome { success: false, gas_left, output }
            }
            Err(Halt::Error) => {
                self.host.rollback(cp);
                Self::failed(0)
            }
        }
    }

    /// Create a contract: credit its endowment, run its init code (if any) with
    /// `args` as call data, then record its runtime code. Nothing is kept if the
    /// init code fails or reverts.
    #[allow(clippy::too_many_arguments)]
    pub fn deploy(&mut self, deployer: &Address, address: &Address, init: &[u8], runtime: &[u8], args: &[u8],
                  value: U256, gas: u64) -> Outcome {
        let cp = self.host.checkpoint();
        if !self.host.code(address).is_empty() {
            return Self::failed(0);
        }
        if !value.is_zero() && !self.host.transfer(deployer, address, amount(value)) {
            return Self::failed(gas);
        }
        let mut gas = gas;
        if !init.is_empty() {
            let msg = Message::plain(*deployer, *address, value, args.to_vec(), gas, 0);
            self.active.push(*address);
            let result = self.run(&msg, init);
            self.active.pop();
            match result {
                Ok((_, left)) => gas = left,
                Err(Halt::Revert(output, gas_left)) => {
                    self.host.rollback(cp);
                    return Outcome { success: false, gas_left, output };
                }
                Err(Halt::Error) => {
                    self.host.rollback(cp);
                    return Self::failed(0);
                }
            }
        }
        self.host.set_code(address, runtime);
        Outcome { success: true, gas_left: gas, output: Vec::new() }
    }

    fn run(&mut self, msg: &Message, code: &[u8]) -> Result<(Vec<u8>, u64), Halt> {
        let dests = jump_destinations(code);
        let n = code.len();
        let mut f = Frame {
            code,
            address: msg.to,
            caller: msg.caller,
            value: msg.value,
            data: &msg.data,
            gas: msg.gas,
            depth: msg.depth,
            token: msg.token,
            token_value: msg.token_value,
            nft: msg.nft,
            nft_number: msg.nft_number,
            stack: Vec::with_capacity(64),
            memory: Vec::new(),
            memory_gas: 0,
            pc: 0,
            returndata: Vec::new(),
        };
        let jump = |dest: U256| -> Result<usize, Halt> {
            match small(dest) {
                Some(d) if d < n && dests[d] => Ok(d),
                _ => Err(Halt::Error),
            }
        };
        while f.pc < n {
            let c = f.code[f.pc];
            let Some(o) = OPS[c as usize] else { return Err(Halt::Error) };
            if op::call_token_op(c) && !self.host.env.call_tokens {
                return Err(Halt::Error); // invalid, as before the rule existed
            }
            if op::contract_nft_op(c) && !self.host.env.contract_nfts {
                return Err(Halt::Error); // the same for the rule CONTRACT_NFTS
            }
            if f.stack.len() < o.pops || f.stack.len() - o.pops + o.pushes > MAX_STACK {
                return Err(Halt::Error);
            }
            f.spend(o.gas)?;
            f.pc += 1;
            match c {
                // ------------------------------------------ push / dup / swap
                op::PUSH1..=op::PUSH32 => {
                    let k = (c - op::PUSH1) as usize + 1;
                    let mut buf = [0u8; 32];
                    let have = &f.code[f.pc.min(n)..(f.pc + k).min(n)];
                    // a PUSH cut by the end of the code reads zeros after it
                    buf[32 - k..32 - k + have.len()].copy_from_slice(have);
                    f.stack.push(word(&buf));
                    f.pc += k;
                }
                op::DUP1..=op::DUP16 => {
                    let k = (c - op::DUP1) as usize + 1;
                    f.stack.push(f.stack[f.stack.len() - k]);
                }
                op::SWAP1..=op::SWAP16 => {
                    let k = (c - op::SWAP1) as usize + 2;
                    let top = f.stack.len() - 1;
                    f.stack.swap(top, top + 1 - k);
                }
                // ------------------------------------------------ arithmetic
                op::ADD => {
                    let (a, b) = (f.pop(), f.pop());
                    f.stack.push(a.wrapping_add(b));
                }
                op::MUL => {
                    let (a, b) = (f.pop(), f.pop());
                    f.stack.push(a.wrapping_mul(b));
                }
                op::SUB => {
                    let (a, b) = (f.pop(), f.pop());
                    f.stack.push(a.wrapping_sub(b));
                }
                op::DIV => {
                    let (a, b) = (f.pop(), f.pop());
                    f.stack.push(if b.is_zero() { U256::ZERO } else { a / b });
                }
                op::MOD => {
                    let (a, b) = (f.pop(), f.pop());
                    f.stack.push(if b.is_zero() { U256::ZERO } else { a % b });
                }
                op::ADDMOD => {
                    let (a, b, m) = (f.pop(), f.pop(), f.pop());
                    f.stack.push(if m.is_zero() { U256::ZERO } else { a.add_mod(b, m) });
                }
                op::MULMOD => {
                    let (a, b, m) = (f.pop(), f.pop(), f.pop());
                    f.stack.push(if m.is_zero() { U256::ZERO } else { a.mul_mod(b, m) });
                }
                op::EXP => {
                    let (a, e) = (f.pop(), f.pop());
                    f.spend(op::GAS_EXP_BYTE * ((e.bit_len() as u64 + 7) / 8))?;
                    f.stack.push(a.wrapping_pow(e));
                }
                // ------------------------------------------------ comparison
                op::LT => {
                    let (a, b) = (f.pop(), f.pop());
                    f.stack.push(flag(a < b));
                }
                op::GT => {
                    let (a, b) = (f.pop(), f.pop());
                    f.stack.push(flag(a > b));
                }
                op::EQ => {
                    let (a, b) = (f.pop(), f.pop());
                    f.stack.push(flag(a == b));
                }
                op::ISZERO => {
                    let a = f.pop();
                    f.stack.push(flag(a.is_zero()));
                }
                op::AND => {
                    let (a, b) = (f.pop(), f.pop());
                    f.stack.push(a & b);
                }
                op::OR => {
                    let (a, b) = (f.pop(), f.pop());
                    f.stack.push(a | b);
                }
                op::XOR => {
                    let (a, b) = (f.pop(), f.pop());
                    f.stack.push(a ^ b);
                }
                op::NOT => {
                    let a = f.pop();
                    f.stack.push(!a);
                }
                op::BYTE => {
                    let (i, x) = (f.pop(), f.pop());
                    f.stack.push(match small(i) {
                        Some(i) if i < 32 => U256::from(bytes32(x)[i]),
                        _ => U256::ZERO,
                    });
                }
                op::SHL => {
                    let (s, x) = (f.pop(), f.pop());
                    f.stack.push(match small(s) {
                        Some(s) if s < 256 => x.wrapping_shl(s),
                        _ => U256::ZERO,
                    });
                }
                op::SHR => {
                    let (s, x) = (f.pop(), f.pop());
                    f.stack.push(match small(s) {
                        Some(s) if s < 256 => x.wrapping_shr(s),
                        _ => U256::ZERO,
                    });
                }
                // --------------------------------------------------- hashing
                op::HASH => {
                    let (off, size) = (f.pop(), f.pop());
                    f.spend_per(op::GAS_HASH_WORD, words_of(size))?;
                    let data = f.read(off, size)?;
                    let digest = blake2b_simd::Params::new().hash_length(32).hash(&data);
                    f.stack.push(word(digest.as_bytes()));
                }
                // ----------------------------------------------- environment
                op::ADDRESS => f.stack.push(word(&f.address)),
                op::BALANCE => {
                    let who = bytes32(f.pop());
                    f.stack.push(U256::from(self.host.balance(&who)));
                }
                op::ORIGIN => f.stack.push(word(&self.host.env.origin)),
                op::CALLER => f.stack.push(word(&f.caller)),
                op::CALLVALUE => f.stack.push(f.value),
                op::CALLDATALOAD => {
                    let i = f.pop();
                    let mut buf = [0u8; 32];
                    if let Some(i) = small(i).filter(|i| *i < f.data.len()) {
                        let have = &f.data[i..f.data.len().min(i + 32)];
                        buf[..have.len()].copy_from_slice(have);
                    }
                    f.stack.push(word(&buf));
                }
                op::CALLDATASIZE => f.stack.push(U256::from(f.data.len())),
                op::CALLDATACOPY => {
                    let (dst, src, size) = (f.pop(), f.pop(), f.pop());
                    let data = f.data;
                    f.copy(data, dst, src, size)?;
                }
                op::CODESIZE => f.stack.push(U256::from(n)),
                op::CODECOPY => {
                    let (dst, src, size) = (f.pop(), f.pop(), f.pop());
                    let code = f.code;
                    f.copy(code, dst, src, size)?;
                }
                op::RETURNDATASIZE => f.stack.push(U256::from(f.returndata.len())),
                op::RETURNDATACOPY => {
                    let (dst, src, size) = (f.pop(), f.pop(), f.pop());
                    match src.checked_add(size) {
                        Some(end) if end <= U256::from(f.returndata.len()) => {}
                        _ => return Err(Halt::Error),
                    }
                    let data = std::mem::take(&mut f.returndata);
                    let done = f.copy(&data, dst, src, size);
                    f.returndata = data;
                    done?;
                }
                // ----------------------------------------------------- block
                op::TIMESTAMP => f.stack.push(U256::from(self.host.env.timestamp_ms)),
                op::HEIGHT => f.stack.push(U256::from(self.host.env.height)),
                op::EPOCH => f.stack.push(U256::from(self.host.env.epoch)),
                op::CHAINID => f.stack.push(U256::from(self.host.env.chain_id)),
                op::SELFBALANCE => f.stack.push(U256::from(self.host.balance(&f.address))),
                // ------------------------------------- stack, memory, storage
                op::POP => {
                    f.pop();
                }
                op::MLOAD => {
                    let off = f.pop();
                    let data = f.read(off, U256::from(32u8))?;
                    f.stack.push(word(&data));
                }
                op::MSTORE => {
                    let (off, x) = (f.pop(), f.pop());
                    f.write(off, &bytes32(x))?;
                }
                op::MSTORE8 => {
                    let (off, x) = (f.pop(), f.pop());
                    f.write(off, &[bytes32(x)[31]])?;
                }
                op::SLOAD => {
                    let key = bytes32(f.pop());
                    f.stack.push(word(&self.host.sload(&f.address, &key)));
                }
                op::SSTORE => {
                    let (key, x) = (bytes32(f.pop()), bytes32(f.pop()));
                    let old = self.host.sload(&f.address, &key);
                    f.spend(if old == x {
                        op::GAS_SLOAD
                    } else if old == [0u8; 32] {
                        op::GAS_SSTORE_SET
                    } else {
                        op::GAS_SSTORE_RESET
                    })?;
                    self.host.sstore(&f.address, &key, &x);
                }
                op::JUMP => {
                    let dest = f.pop();
                    f.pc = jump(dest)?;
                }
                op::JUMPI => {
                    let (dest, cond) = (f.pop(), f.pop());
                    if !cond.is_zero() {
                        f.pc = jump(dest)?;
                    }
                }
                op::PC => f.stack.push(U256::from(f.pc - 1)),
                op::MSIZE => f.stack.push(U256::from(f.memory.len())),
                op::GAS => f.stack.push(U256::from(f.gas)),
                op::JUMPDEST => {}
                // ------------------------------------------------------ logs
                op::LOG0..=op::LOG4 => {
                    let (off, size) = (f.pop(), f.pop());
                    let topics: Vec<Hash> = (0..c - op::LOG0).map(|_| bytes32(f.pop())).collect();
                    f.spend_per(op::GAS_LOG_BYTE, size)?;
                    let data = f.read(off, size)?;
                    self.host.logs.push(Log { address: f.address, topics, data });
                }
                // ----------------------------------------------------- REGAM
                op::TRANSFER => {
                    let (to, value) = (bytes32(f.pop()), f.pop());
                    let ok = self.host.transfer(&f.address, &to, amount(value));
                    f.stack.push(flag(ok));
                }
                op::PQVERIFY => {
                    let (pub_off, pub_len) = (f.pop(), f.pop());
                    let (msg_off, msg_len) = (f.pop(), f.pop());
                    let (sig_off, sig_len) = (f.pop(), f.pop());
                    let public = f.read(pub_off, pub_len)?;
                    let message = f.read(msg_off, msg_len)?;
                    let sig = f.read(sig_off, sig_len)?;
                    f.stack.push(flag(self.host.pq_verify(&public, &message, &sig)));
                }
                op::TOKENBAL => {
                    let (tid, holder) = (bytes32(f.pop()), bytes32(f.pop()));
                    f.stack.push(U256::from(self.host.token_balance(&tid, &holder)));
                }
                op::TOKENSEND => {
                    let (tid, to, value) = (bytes32(f.pop()), bytes32(f.pop()), f.pop());
                    let ok = self.host.token_send(&tid, &f.address, &to, amount(value));
                    f.stack.push(flag(ok));
                }
                op::TOKENID => {
                    let id = if f.token_value.is_zero() { U256::ZERO } else { U256::from_be_bytes(f.token) };
                    f.stack.push(id);
                }
                op::TOKENVALUE => f.stack.push(f.token_value),
                op::NFTOWNER => {
                    let (cid, number) = (bytes32(f.pop()), piece_number(f.pop()));
                    f.stack.push(U256::from_be_bytes(self.host.nft_owner(&cid, number)));
                }
                op::NFTSEND => {
                    let (cid, number, to) = (bytes32(f.pop()), piece_number(f.pop()), bytes32(f.pop()));
                    let ok = self.host.nft_send(&cid, number, &f.address, &to);
                    f.stack.push(flag(ok));
                }
                op::NFTID => {
                    let id = if f.nft_number == 0 { U256::ZERO } else { U256::from_be_bytes(f.nft) };
                    f.stack.push(id);
                }
                op::NFTNUMBER => f.stack.push(U256::from(f.nft_number)),
                // ----------------------------------------------------- calls
                op::CALL => {
                    let (gas_asked, to, value) = (f.pop(), bytes32(f.pop()), f.pop());
                    let (in_off, in_len, out_off, out_len) = (f.pop(), f.pop(), f.pop(), f.pop());
                    if !value.is_zero() {
                        f.spend(op::GAS_CALL_VALUE)?;
                    }
                    let data = f.read(in_off, in_len)?;
                    let out = f.grow(out_off, out_len)?;
                    if f.depth >= MAX_CALL_DEPTH {
                        // too deep: the call simply fails
                        f.returndata.clear();
                        f.stack.push(U256::ZERO);
                        continue;
                    }
                    let most = f.gas - f.gas / 64;
                    let asked = gas_asked.as_limbs();
                    let gas = if asked[1] == 0 && asked[2] == 0 && asked[3] == 0 { asked[0].min(most) } else { most };
                    f.gas -= gas;
                    let r = self.call(Message::plain(f.address, to, value, data, gas, f.depth + 1));
                    f.gas += r.gas_left;
                    if let Some((off, size)) = out {
                        let have = r.output.len().min(size);
                        f.memory[off..off + have].copy_from_slice(&r.output[..have]);
                        f.memory[off + have..off + size].fill(0);
                    }
                    f.returndata = r.output;
                    f.stack.push(flag(r.success));
                }
                // ----------------------------------------------------- exits
                op::STOP => return Ok((Vec::new(), f.gas)),
                op::RETURN => {
                    let (off, size) = (f.pop(), f.pop());
                    let out = f.read(off, size)?;
                    return Ok((out, f.gas));
                }
                op::REVERT => {
                    let (off, size) = (f.pop(), f.pop());
                    let out = f.read(off, size)?;
                    return Err(Halt::Revert(out, f.gas));
                }
                _ => return Err(Halt::Error),
            }
        }
        Ok((Vec::new(), f.gas)) // fell off the end of the code: STOP
    }
}
