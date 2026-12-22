//! The Rust machine against the Python machine: the scenarios of
//! `rust/vecteurs_rsvm.py`. For every transaction the receipt must have the same
//! bytes, and the state after it the same digest.
//! Auteur : Aziz Mernissi
//!
//! `REGAM_VECTEURS_RSVM=<file>` reads another (larger, fresh) set.

use regam_core::codec::Writer;
use regam_core::crypto::h;
use regam_core::rsvm::host::code_key;
use regam_core::rsvm::receipt::{run_call, run_deploy, ContractTx, Joined};
use regam_core::rsvm::{receipts_root, Env, MemoryBase};
use serde_json::Value;

fn bytes(v: &Value) -> Vec<u8> {
    hex::decode(v.as_str().expect("hex string")).expect("hex")
}

fn hash32(v: &Value) -> [u8; 32] {
    bytes(v).try_into().expect("32 bytes")
}

fn state_digest(base: &MemoryBase) -> [u8; 32] {
    let mut w = Writer::new();
    let mut keys: Vec<_> = base.records.keys().collect();
    keys.sort();
    for key in keys {
        w.raw(key).var(&base.records[key]);
    }
    w.raw(b"|");
    let mut addrs: Vec<_> = base.balances.keys().collect();
    addrs.sort();
    for addr in addrs {
        if base.balances[addr] != 0 {
            w.raw(addr).u128(base.balances[addr]);
        }
    }
    h(b"regam/test-state", &[&w.done()])
}

#[test]
fn same_receipts_and_same_state_as_python() {
    let path = std::env::var("REGAM_VECTEURS_RSVM")
        .unwrap_or_else(|_| concat!(env!("CARGO_MANIFEST_DIR"), "/tests/vecteurs-rsvm.json").to_string());
    let worlds: Value = serde_json::from_str(&std::fs::read_to_string(&path).expect("vector file")).expect("json");
    let (mut txs, mut good) = (0, 0);
    for world in worlds.as_array().unwrap() {
        let name = world["name"].as_str().unwrap();
        let e = &world["env"];
        let mut base = MemoryBase::default();
        for (k, v) in world["start"]["records"].as_object().unwrap() {
            base.records.insert(hex::decode(k).unwrap().try_into().unwrap(), bytes(v));
        }
        for (k, v) in world["start"]["balances"].as_object().unwrap() {
            base.balances.insert(hex::decode(k).unwrap().try_into().unwrap(), v.as_str().unwrap().parse().unwrap());
        }
        let mut receipts = Vec::new();
        for (i, step) in world["steps"].as_array().unwrap().iter().enumerate() {
            let kind = step["kind"].as_str().unwrap();
            let payload = bytes(&step["payload"]);
            if kind == "code" {
                base.records.insert(code_key(&hash32(&step["to"])), payload);
                continue;
            }
            let sender = hash32(&step["sender"]);
            let env = Env {
                chain_id: e["chain_id"].as_u64().unwrap(),
                height: e["height"].as_u64().unwrap(),
                timestamp_ms: e["timestamp_ms"].as_u64().unwrap(),
                epoch: e["epoch"].as_u64().unwrap(),
                origin: sender,
                call_tokens: e["call_tokens"].as_bool().unwrap_or(false),
                contract_nfts: e["contract_nfts"].as_bool().unwrap_or(false),
            };
            let tx = ContractTx {
                tx_hash: hash32(&step["tx"]),
                sender,
                nonce: step["nonce"].as_u64().unwrap(),
                to: hash32(&step["to"]),
                amount: step["amount"].as_u64().expect("an amount below 2^64"),
                payload: &payload,
                gas_limit: step["gas_limit"].as_u64().unwrap(),
                joined: match kind {
                    "call_token" => Joined::Tokens,
                    "call_nft" => Joined::Piece,
                    _ => Joined::Nothing,
                },
            };
            let (receipt, changes) = if kind == "deploy" {
                run_deploy(&base, env, &tx).expect("a well-formed deployment")
            } else {
                run_call(&base, env, &tx)
            };
            if let Some(changes) = changes {
                base.apply(changes);
            }
            let expected = bytes(&step["receipt"]);
            assert_eq!(
                hex::encode(receipt.encode()),
                hex::encode(&expected),
                "{name}, step {i} ({kind}): receipt (success {}, gas used {})",
                receipt.success,
                receipt.gas_used
            );
            assert_eq!(state_digest(&base), hash32(&step["state"]), "{name}, step {i} ({kind}): state");
            txs += 1;
            good += receipt.success as u32;
            receipts.push(receipt);
        }
        assert_eq!(receipts_root(&receipts), hash32(&world["receipts_root"]), "{name}: receipts root");
    }
    let joined = worlds
        .as_array()
        .unwrap()
        .iter()
        .flat_map(|w| w["steps"].as_array().unwrap().iter())
        .filter(|s| s["kind"] == "call_token")
        .count();
    let pieces = worlds
        .as_array()
        .unwrap()
        .iter()
        .flat_map(|w| w["steps"].as_array().unwrap().iter())
        .filter(|s| s["kind"] == "call_nft")
        .count();
    assert!(
        txs > 100 && good > 20 && joined > 50 && pieces > 50,
        "{txs} transactions, {good} successful, {joined} with tokens joined, {pieces} with a piece joined"
    );
    println!("{txs} transactions, {good} successful");
}
