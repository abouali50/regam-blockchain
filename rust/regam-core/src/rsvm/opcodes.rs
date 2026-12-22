//! Instruction set and gas schedule number 1 (regam/rsvm/opcodes.py). Every
//! price here is consensus.

pub const STOP: u8 = 0x00;
pub const ADD: u8 = 0x01;
pub const MUL: u8 = 0x02;
pub const SUB: u8 = 0x03;
pub const DIV: u8 = 0x04;
pub const MOD: u8 = 0x06;
pub const ADDMOD: u8 = 0x08;
pub const MULMOD: u8 = 0x09;
pub const EXP: u8 = 0x0A;
pub const LT: u8 = 0x10;
pub const GT: u8 = 0x11;
pub const EQ: u8 = 0x14;
pub const ISZERO: u8 = 0x15;
pub const AND: u8 = 0x16;
pub const OR: u8 = 0x17;
pub const XOR: u8 = 0x18;
pub const NOT: u8 = 0x19;
pub const BYTE: u8 = 0x1A;
pub const SHL: u8 = 0x1B;
pub const SHR: u8 = 0x1C;
pub const HASH: u8 = 0x20;
pub const ADDRESS: u8 = 0x30;
pub const BALANCE: u8 = 0x31;
pub const ORIGIN: u8 = 0x32;
pub const CALLER: u8 = 0x33;
pub const CALLVALUE: u8 = 0x34;
pub const CALLDATALOAD: u8 = 0x35;
pub const CALLDATASIZE: u8 = 0x36;
pub const CALLDATACOPY: u8 = 0x37;
pub const CODESIZE: u8 = 0x38;
pub const CODECOPY: u8 = 0x39;
pub const RETURNDATASIZE: u8 = 0x3D;
pub const RETURNDATACOPY: u8 = 0x3E;
pub const TIMESTAMP: u8 = 0x42;
pub const HEIGHT: u8 = 0x43;
pub const EPOCH: u8 = 0x44;
pub const CHAINID: u8 = 0x46;
pub const SELFBALANCE: u8 = 0x47;
pub const POP: u8 = 0x50;
pub const MLOAD: u8 = 0x51;
pub const MSTORE: u8 = 0x52;
pub const MSTORE8: u8 = 0x53;
pub const SLOAD: u8 = 0x54;
pub const SSTORE: u8 = 0x55;
pub const JUMP: u8 = 0x56;
pub const JUMPI: u8 = 0x57;
pub const PC: u8 = 0x58;
pub const MSIZE: u8 = 0x59;
pub const GAS: u8 = 0x5A;
pub const JUMPDEST: u8 = 0x5B;
pub const PUSH1: u8 = 0x60;
pub const PUSH32: u8 = 0x7F;
pub const DUP1: u8 = 0x80;
pub const DUP16: u8 = 0x8F;
pub const SWAP1: u8 = 0x90;
pub const SWAP16: u8 = 0x9F;
pub const LOG0: u8 = 0xA0;
pub const LOG4: u8 = 0xA4;
pub const TRANSFER: u8 = 0xB0;
pub const PQVERIFY: u8 = 0xB1;
pub const TOKENBAL: u8 = 0xB2;
pub const TOKENSEND: u8 = 0xB3;
/// The native token joined to this call, 0 if none (rule CALL_TOKENS).
pub const TOKENID: u8 = 0xB4;
/// How many units of it were joined, 0 if none (rule CALL_TOKENS).
pub const TOKENVALUE: u8 = 0xB5;
/// Owner of a unique piece, 0 if none (rule CONTRACT_NFTS).
pub const NFTOWNER: u8 = 0xB6;
/// Give a piece the contract owns (rule CONTRACT_NFTS).
pub const NFTSEND: u8 = 0xB7;
/// The collection of the piece joined to this call, 0 if none (rule CONTRACT_NFTS).
pub const NFTID: u8 = 0xB8;
/// The number of that piece, 0 if none (rule CONTRACT_NFTS).
pub const NFTNUMBER: u8 = 0xB9;
pub const CALL: u8 = 0xF1;
pub const RETURN: u8 = 0xF3;
pub const REVERT: u8 = 0xFD;

pub const GAS_SCHEDULE: u32 = 1;
pub const CHEAP_FACTOR: u64 = 8;
pub const GAS_ZERO: u64 = 0;
pub const GAS_BASE: u64 = 2 * CHEAP_FACTOR;
pub const GAS_VERYLOW: u64 = 3 * CHEAP_FACTOR;
pub const GAS_LOW: u64 = 5 * CHEAP_FACTOR;
pub const GAS_MID: u64 = 8 * CHEAP_FACTOR;
pub const GAS_HIGH: u64 = 10 * CHEAP_FACTOR;
pub const GAS_JUMPDEST: u64 = CHEAP_FACTOR;
pub const GAS_EXP_BYTE: u64 = 50;
pub const GAS_HASH: u64 = 30;
pub const GAS_HASH_WORD: u64 = 6;
pub const GAS_BALANCE: u64 = 400;
pub const GAS_COPY_WORD: u64 = 3;
pub const GAS_SLOAD: u64 = 200;
pub const GAS_SSTORE_SET: u64 = 20_000;
pub const GAS_SSTORE_RESET: u64 = 5_000;
pub const GAS_LOG: u64 = 375;
pub const GAS_LOG_TOPIC: u64 = 375;
pub const GAS_LOG_BYTE: u64 = 8;
pub const GAS_CALL: u64 = 700;
pub const GAS_CALL_VALUE: u64 = 9_000;
pub const GAS_TRANSFER: u64 = 9_000;
pub const GAS_PQVERIFY: u64 = 50_000;
pub const GAS_TOKENBAL: u64 = 400;
pub const GAS_TOKENSEND: u64 = 10_000;
/// Schedule 2 (rule CALL_TOKENS): moving the tokens joined to a call, paid before
/// the first instruction; it writes the same two balances as TOKENSEND and costs
/// the same. Schedule 2 is schedule 1 with no price changed, plus this one and the
/// two instructions TOKENID and TOKENVALUE, which cost what CALLVALUE costs.
pub const GAS_CALL_TOKEN: u64 = 10_000;
/// Schedule 3 (rule CONTRACT_NFTS): schedule 2 with no price changed, plus NFTOWNER
/// (the price of TOKENBAL), NFTSEND (the price of TOKENSEND), NFTID and NFTNUMBER
/// (the price of TOKENID) and the move of the piece joined to a call.
pub const GAS_NFTOWNER: u64 = 400;
pub const GAS_NFTSEND: u64 = 10_000;
pub const GAS_CALL_NFT: u64 = 10_000;
pub const GAS_MEMORY_WORD: u64 = 3;
pub const GAS_MEMORY_QUAD: u64 = 512;

/// What an instruction pops, pushes, and its fixed gas.
#[derive(Clone, Copy)]
pub struct Op {
    pub pops: usize,
    pub pushes: usize,
    pub gas: u64,
}

const fn op(pops: usize, pushes: usize, gas: u64) -> Option<Op> {
    Some(Op { pops, pushes, gas })
}

/// The table of the 256 possible codes; None is an invalid instruction.
pub const OPS: [Option<Op>; 256] = {
    let mut t: [Option<Op>; 256] = [None; 256];
    t[STOP as usize] = op(0, 0, GAS_ZERO);
    t[ADD as usize] = op(2, 1, GAS_VERYLOW);
    t[MUL as usize] = op(2, 1, GAS_LOW);
    t[SUB as usize] = op(2, 1, GAS_VERYLOW);
    t[DIV as usize] = op(2, 1, GAS_LOW);
    t[MOD as usize] = op(2, 1, GAS_LOW);
    t[ADDMOD as usize] = op(3, 1, GAS_MID);
    t[MULMOD as usize] = op(3, 1, GAS_MID);
    t[EXP as usize] = op(2, 1, GAS_HIGH);
    t[LT as usize] = op(2, 1, GAS_VERYLOW);
    t[GT as usize] = op(2, 1, GAS_VERYLOW);
    t[EQ as usize] = op(2, 1, GAS_VERYLOW);
    t[ISZERO as usize] = op(1, 1, GAS_VERYLOW);
    t[AND as usize] = op(2, 1, GAS_VERYLOW);
    t[OR as usize] = op(2, 1, GAS_VERYLOW);
    t[XOR as usize] = op(2, 1, GAS_VERYLOW);
    t[NOT as usize] = op(1, 1, GAS_VERYLOW);
    t[BYTE as usize] = op(2, 1, GAS_VERYLOW);
    t[SHL as usize] = op(2, 1, GAS_VERYLOW);
    t[SHR as usize] = op(2, 1, GAS_VERYLOW);
    t[HASH as usize] = op(2, 1, GAS_HASH);
    t[ADDRESS as usize] = op(0, 1, GAS_BASE);
    t[BALANCE as usize] = op(1, 1, GAS_BALANCE);
    t[ORIGIN as usize] = op(0, 1, GAS_BASE);
    t[CALLER as usize] = op(0, 1, GAS_BASE);
    t[CALLVALUE as usize] = op(0, 1, GAS_BASE);
    t[CALLDATALOAD as usize] = op(1, 1, GAS_VERYLOW);
    t[CALLDATASIZE as usize] = op(0, 1, GAS_BASE);
    t[CALLDATACOPY as usize] = op(3, 0, GAS_VERYLOW);
    t[CODESIZE as usize] = op(0, 1, GAS_BASE);
    t[CODECOPY as usize] = op(3, 0, GAS_VERYLOW);
    t[RETURNDATASIZE as usize] = op(0, 1, GAS_BASE);
    t[RETURNDATACOPY as usize] = op(3, 0, GAS_VERYLOW);
    t[TIMESTAMP as usize] = op(0, 1, GAS_BASE);
    t[HEIGHT as usize] = op(0, 1, GAS_BASE);
    t[EPOCH as usize] = op(0, 1, GAS_BASE);
    t[CHAINID as usize] = op(0, 1, GAS_BASE);
    t[SELFBALANCE as usize] = op(0, 1, GAS_LOW);
    t[POP as usize] = op(1, 0, GAS_BASE);
    t[MLOAD as usize] = op(1, 1, GAS_VERYLOW);
    t[MSTORE as usize] = op(2, 0, GAS_VERYLOW);
    t[MSTORE8 as usize] = op(2, 0, GAS_VERYLOW);
    t[SLOAD as usize] = op(1, 1, GAS_SLOAD);
    t[SSTORE as usize] = op(2, 0, 0);
    t[JUMP as usize] = op(1, 0, GAS_MID);
    t[JUMPI as usize] = op(2, 0, GAS_HIGH);
    t[PC as usize] = op(0, 1, GAS_BASE);
    t[MSIZE as usize] = op(0, 1, GAS_BASE);
    t[GAS as usize] = op(0, 1, GAS_BASE);
    t[JUMPDEST as usize] = op(0, 0, GAS_JUMPDEST);
    t[TRANSFER as usize] = op(2, 1, GAS_TRANSFER);
    t[PQVERIFY as usize] = op(6, 1, GAS_PQVERIFY);
    t[TOKENBAL as usize] = op(2, 1, GAS_TOKENBAL);
    t[TOKENSEND as usize] = op(3, 1, GAS_TOKENSEND);
    t[TOKENID as usize] = op(0, 1, GAS_BASE);
    t[TOKENVALUE as usize] = op(0, 1, GAS_BASE);
    t[NFTOWNER as usize] = op(2, 1, GAS_NFTOWNER);
    t[NFTSEND as usize] = op(3, 1, GAS_NFTSEND);
    t[NFTID as usize] = op(0, 1, GAS_BASE);
    t[NFTNUMBER as usize] = op(0, 1, GAS_BASE);
    t[CALL as usize] = op(7, 1, GAS_CALL);
    t[RETURN as usize] = op(2, 0, GAS_ZERO);
    t[REVERT as usize] = op(2, 0, GAS_ZERO);
    let mut n = 1;
    while n <= 32 {
        t[PUSH1 as usize + n - 1] = op(0, 1, GAS_VERYLOW);
        n += 1;
    }
    n = 1;
    while n <= 16 {
        t[DUP1 as usize + n - 1] = op(n, n + 1, GAS_VERYLOW);
        t[SWAP1 as usize + n - 1] = op(n + 1, n + 1, GAS_VERYLOW);
        n += 1;
    }
    n = 0;
    while n <= 4 {
        t[LOG0 as usize + n] = op(2 + n, 0, GAS_LOG + GAS_LOG_TOPIC * n as u64);
        n += 1;
    }
    t
};

/// The instructions that exist only where the rule CALL_TOKENS applies. Elsewhere
/// the machine treats them as it always did: invalid instructions.
pub fn call_token_op(code: u8) -> bool {
    code == TOKENID || code == TOKENVALUE
}

/// The same for the rule CONTRACT_NFTS: unique pieces in contracts.
pub fn contract_nft_op(code: u8) -> bool {
    (NFTOWNER..=NFTNUMBER).contains(&code)
}

/// Bytes of immediate data after a PUSH, 0 for any other instruction.
pub fn push_size(code: u8) -> usize {
    if (PUSH1..=PUSH32).contains(&code) {
        (code - PUSH1) as usize + 1
    } else {
        0
    }
}

/// For each offset of the code: is it a JUMPDEST outside PUSH data? A jump may
/// only land there, so code is never entered in the middle of an instruction.
pub fn jump_destinations(code: &[u8]) -> Vec<bool> {
    let mut dests = vec![false; code.len()];
    let mut i = 0;
    while i < code.len() {
        let c = code[i];
        if c == JUMPDEST {
            dests[i] = true;
        }
        i += 1 + push_size(c);
    }
    dests
}

/// Total gas of a memory of `words` words (32 bytes each).
pub fn memory_cost(words: u64) -> u64 {
    GAS_MEMORY_WORD * words + words * words / GAS_MEMORY_QUAD
}
