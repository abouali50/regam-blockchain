//! Contracts as transactions: the gas paid before running, the receipt
//! (regam/rsvm/contracts.py), and the root of a block's receipts.

use super::host::{contract_address, Base, Changes, Env, Host, Log};
use super::machine::{Machine, Message, Outcome};
use crate::codec::{CodecError, Reader, Writer};
use crate::crypto::{h, merkle_root, Address, Hash, ZERO_ADDR};
use ruint::aliases::U256;

pub const GAS_PRICE: u64 = 1;
pub const MAX_TX_GAS: u64 = 2_000_000;
pub const BLOCK_GAS_LIMIT: u64 = 8_000_000;
pub const TX_GAS: u64 = 21_000;
pub const TX_DATA_GAS: u64 = 16;
pub const DEPLOY_GAS: u64 = 32_000;
pub const CODE_DEPOSIT_GAS: u64 = 200;
pub const MAX_CODE: usize = 24_576;
pub const MAX_INIT: usize = 24_576;
pub const MAX_ARGS: usize = 4_096;
pub const MAX_OUTPUT: usize = 4_096;

/// Gas paid before the first instruction runs.
pub fn intrinsic_gas(payload_len: usize, deploy: bool, runtime_len: usize) -> u64 {
    let mut gas = TX_GAS + TX_DATA_GAS * payload_len as u64;
    if deploy {
        gas += DEPLOY_GAS + CODE_DEPOSIT_GAS * runtime_len as u64;
    }
    gas
}

/// (init, runtime, args) of a deployment payload.
pub fn parse_deploy(payload: &[u8]) -> Result<(&[u8], &[u8], &[u8]), CodecError> {
    let mut r = Reader::new(payload);
    let (init, runtime, args) = (r.var_max(MAX_INIT)?, r.var_max(MAX_CODE)?, r.var_max(MAX_ARGS)?);
    r.end()?;
    if runtime.is_empty() {
        return Err(CodecError::Truncated); // a contract needs runtime code
    }
    Ok((init, runtime, args))
}

/// What a contract transaction did. Its bytes are what two implementations must
/// agree on: success, gas, the whole return data (by hash), the contract created
/// and every log.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Receipt {
    pub tx_hash: Hash,
    pub success: bool,
    pub gas_used: u64,
    pub output: Vec<u8>,
    pub output_size: u32,
    pub output_hash: Hash,
    pub logs: Vec<Log>,
    pub contract: Option<Address>,
}

impl Receipt {
    pub fn new(tx_hash: Hash, success: bool, gas_used: u64, output: &[u8], logs: Vec<Log>, contract: Option<Address>) -> Self {
        let digest = blake2b_simd::Params::new().hash_length(32).hash(output);
        Self {
            tx_hash,
            success,
            gas_used,
            output: output[..output.len().min(MAX_OUTPUT)].to_vec(),
            output_size: output.len() as u32,
            output_hash: digest.as_bytes().try_into().expect("32 bytes"),
            logs,
            contract,
        }
    }

    pub fn encode(&self) -> Vec<u8> {
        let mut w = Writer::new();
        w.raw(&self.tx_hash).u8(self.success as u8).u64(self.gas_used);
        w.raw(&self.output_hash).u32(self.output_size).raw(&self.contract.unwrap_or(ZERO_ADDR));
        w.u32(self.logs.len() as u32);
        for log in &self.logs {
            w.raw(&log.address).u8(log.topics.len() as u8);
            for t in &log.topics {
                w.raw(t);
            }
            w.var(&log.data);
        }
        w.done()
    }

    pub fn hash(&self) -> Hash {
        h(b"regam/rsvm-rcpt", &[&self.encode()])
    }
}

/// Merkle root of the receipts of one block, in block order (Header.rsvm_root).
pub fn receipts_root(receipts: &[Receipt]) -> Hash {
    let leaves: Vec<Hash> = receipts.iter().map(|r| r.hash()).collect();
    merkle_root(&leaves)
}

/// The contract part of a transaction, after the checks of the chain.
pub struct ContractTx<'t> {
    pub tx_hash: Hash,
    pub sender: Address,
    pub nonce: u64,
    pub to: Address,
    pub amount: u64,
    pub payload: &'t [u8],
    pub gas_limit: u64,
}

fn finish<B: Base>(host: Host<B>, tx: &ContractTx, r: Outcome, contract: Option<Address>) -> (Receipt, Option<Changes>) {
    let gas_used = tx.gas_limit - r.gas_left;
    if r.success {
        let logs = host.logs.clone();
        (Receipt::new(tx.tx_hash, true, gas_used, &r.output, logs, contract), Some(host.into_changes()))
    } else {
        (Receipt::new(tx.tx_hash, false, gas_used, &r.output, Vec::new(), None), None)
    }
}

/// Deploy the contract of `tx`. The changes are to be written only if Some.
pub fn run_deploy<B: Base>(base: &B, env: Env, tx: &ContractTx) -> Result<(Receipt, Option<Changes>), CodecError> {
    let (init, runtime, args) = parse_deploy(tx.payload)?;
    let gas = tx.gas_limit - intrinsic_gas(tx.payload.len(), true, runtime.len());
    let address = contract_address(&tx.sender, tx.nonce);
    let mut host = Host::new(base, env);
    let r = Machine::new(&mut host).deploy(&tx.sender, &address, init, runtime, args, U256::from(tx.amount), gas);
    let contract = r.success.then_some(address);
    Ok(finish(host, tx, r, contract))
}

pub fn run_call<B: Base>(base: &B, env: Env, tx: &ContractTx) -> (Receipt, Option<Changes>) {
    let gas = tx.gas_limit - intrinsic_gas(tx.payload.len(), false, 0);
    let mut host = Host::new(base, env);
    let msg = Message { caller: tx.sender, to: tx.to, value: U256::from(tx.amount), data: tx.payload.to_vec(), gas, code: None, depth: 0 };
    let r = Machine::new(&mut host).call(msg);
    finish(host, tx, r, None)
}
