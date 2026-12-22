//! The transaction queue in Rust against the queue of a Python node.
//! Auteur : Aziz Mernissi
//!
//! Python ran two small networks and wrote down everything that was offered to the
//! queue of a node, with what the queue said: accepted, or refused and why. Rust
//! is offered the same transactions in the same order, between the same blocks,
//! and must say the same thing every time; after each block it must hold the same
//! transactions and hand them to the next block in the same order.
//!
//! `REGAM_VECTEURS_FILE=<file>` reads another (fresh) set.

use regam_core::block::{Block, Commit};
use regam_core::chain::Chain;
use regam_core::crypto::{KeyPair, SIG_LEN};
use regam_core::genesis::Genesis;
use regam_core::mempool::Mempool;
use regam_core::rules::Rules;
use regam_core::tx::Transaction;
use serde_json::Value;
use std::collections::BTreeMap;

fn vectors() -> Value {
    let path = std::env::var("REGAM_VECTEURS_FILE")
        .unwrap_or_else(|_| concat!(env!("CARGO_MANIFEST_DIR"), "/tests/vecteurs-file.json.gz").to_string());
    let file = std::fs::File::open(&path).expect("vector file");
    serde_json::from_reader(std::io::BufReader::new(flate2::read::GzDecoder::new(file))).expect("json")
}

fn bytes(v: &Value) -> Vec<u8> {
    hex::decode(v.as_str().expect("hex string")).expect("hex")
}

fn hash32(v: &Value) -> [u8; 32] {
    bytes(v).try_into().expect("32 bytes")
}

fn base64(text: &str) -> Vec<u8> {
    const ALPHABET: &[u8] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let (mut out, mut acc, mut bits) = (Vec::with_capacity(text.len() * 3 / 4), 0u32, 0);
    for c in text.bytes().filter(|c| *c != b'=') {
        acc = (acc << 6) | ALPHABET.iter().position(|a| *a == c).expect("base64") as u32;
        bits += 6;
        if bits >= 8 {
            bits -= 8;
            out.push((acc >> bits) as u8);
        }
    }
    out
}

fn start(chain: &Value) -> Chain {
    let r = &chain["rules"];
    let at = |name: &str| r[name].as_u64().unwrap();
    let rules = Rules {
        mandate_lock: at("mandate_lock"),
        tokens: at("tokens"),
        contracts: at("contracts"),
        contract_receipts: at("contract_receipts"),
        polw2: at("polw2"),
        call_tokens: at("call_tokens"),
        deposit_shares: at("deposit_shares"),
        contract_nfts: at("contract_nfts"),
        create_fees: chain["create_fees"]
            .as_array()
            .unwrap()
            .iter()
            .map(|f| (f[0].as_u64().unwrap(), f[1].as_str().unwrap().parse().unwrap()))
            .collect(),
        recoveries: BTreeMap::new(),
    };
    assert!(chain["recoveries"].as_array().unwrap().is_empty());
    let genesis = Genesis::from_json(chain["genesis"].as_str().unwrap()).expect("genesis");
    let c = Chain::with_rules(&genesis, Some(rules)).expect("chain");
    assert_eq!(c.genesis_hash, hash32(&chain["genesis_hash"]));
    c
}

fn short(hash: &[u8; 32]) -> String {
    hex::encode(&hash[..8])
}

#[test]
fn la_file_dit_la_meme_chose_que_celle_de_python() {
    let v = vectors();
    let (mut offered, mut accepted, mut blocks, mut snapshots) = (0, 0, 0, 0);
    let mut reasons = std::collections::BTreeSet::new();
    for chain in v["chains"].as_array().unwrap() {
        let name = chain["name"].as_str().unwrap();
        let mut c = start(chain);
        let keys: Vec<KeyPair> = chain["seeds"].as_array().unwrap().iter().map(|s| KeyPair::from_seed(&hash32(s))).collect();
        let payloads: Vec<Vec<u8>> = chain["payloads"].as_array().unwrap().iter().map(bytes).collect();
        let mut queues: Vec<Mempool> = chain["queues"]
            .as_array()
            .unwrap()
            .iter()
            .map(|q| {
                let mut queue = Mempool::new(q[0].as_u64().unwrap() as usize, q[1].as_u64().unwrap());
                queue.gap_expiry = chain["gap_expiry"].as_u64().unwrap();
                queue
            })
            .collect();
        for (line, e) in chain["events"].as_array().unwrap().iter().enumerate() {
            let at = format!("{name}, ligne {line}, bloc {}", c.height() + 1);
            match e[0].as_str().unwrap() {
                "a" => {
                    let mut tx = Transaction {
                        chain_id: e[9].as_u64().unwrap() as u32,
                        kind: e[2].as_u64().unwrap() as u8,
                        sender_pub: keys[e[1].as_u64().unwrap() as usize].public.clone(),
                        nonce: e[3].as_u64().unwrap(),
                        to: hash32(&e[4]),
                        amount: e[5].as_u64().unwrap(),
                        fee: e[6].as_u64().unwrap(),
                        payload_type: e[7].as_u64().unwrap() as u8,
                        payload: payloads[e[8].as_u64().unwrap() as usize].clone(),
                        signature: vec![0; SIG_LEN],
                    };
                    assert_eq!(short(&tx.hash()), e[11].as_str().unwrap(), "{at}");
                    // the same transaction as Python's: Rust signs it itself, with the same key
                    if let Some(signer) = e[10].as_u64() {
                        tx.signature = keys[signer as usize].sign(&tx.hash());
                    }
                    for (queue, expected) in queues.iter_mut().zip(e[12].as_array().unwrap()) {
                        let said = queue.add(&c, tx.clone()).err().map(|refused| refused.0).unwrap_or_default();
                        assert_eq!(said, expected.as_str().unwrap(), "{at} : transaction {}", e[11]);
                        offered += 1;
                        accepted += said.is_empty() as usize;
                        reasons.insert(said);
                    }
                }
                "b" => {
                    let block = Block::decode(&base64(e[1].as_str().unwrap())).expect("a block written by Python");
                    let commit = Commit::decode(&base64(e[2].as_str().unwrap())).expect("a certificate");
                    c.commit_block(&block, &commit).unwrap_or_else(|why| panic!("{at} : {why}"));
                    let senders: Vec<_> = block.txs.iter().map(|tx| tx.sender()).collect();
                    for queue in &mut queues {
                        queue.prune(&c, senders.iter());
                    }
                    blocks += 1;
                }
                "s" => {
                    let queue = &queues[e[1].as_u64().unwrap() as usize];
                    let want = &e[2];
                    let base = c.next_base_fee();
                    let cap = c.rules.ticket_cap(c.params.max_block_tickets, c.height() + 1) as usize;
                    let picked = |fee: u64, limit: usize, tickets: Option<usize>| -> Vec<Value> {
                        queue.select(&c, fee, limit, tickets).iter().map(|tx| Value::String(short(&tx.hash()))).collect()
                    };
                    assert_eq!(queue.len() as u64, want["taille"].as_u64().unwrap(), "{at} : taille");
                    assert_eq!(&picked(base, c.params.max_block_txs as usize, Some(cap)), want["prochain"].as_array().unwrap(), "{at}");
                    assert_eq!(&picked(base, 3, None), want["trois"].as_array().unwrap(), "{at}");
                    assert_eq!(&picked(base + 1, 1000, Some(0)), want["sans_ticket"].as_array().unwrap(), "{at}");
                    assert_eq!(&picked(1 << 62, 1000, None), want["cher"].as_array().unwrap(), "{at}");
                    let tickets: Vec<u64> = want["tickets"].as_array().unwrap().iter().map(|i| i.as_u64().unwrap()).collect();
                    let mut have: Vec<u64> = (0..keys.len()).filter(|i| queue.has_ticket(&keys[*i].address)).map(|i| i as u64).collect();
                    have.sort();
                    assert_eq!(have, tickets, "{at} : tickets");
                    assert_eq!(queue.ticket_senders().len(), tickets.len(), "{at}");
                    for (key, nonce) in keys.iter().zip(want["numeros"].as_array().unwrap()) {
                        assert_eq!(queue.pending_nonce(&c, &key.address), nonce.as_u64().unwrap(), "{at} : numéro d'ordre");
                    }
                    snapshots += 1;
                }
                other => panic!("événement inconnu : {other}"),
            }
        }
    }
    // the set is not hollow: plenty accepted, plenty refused, for many different reasons
    assert!(accepted > 300 && offered > 3000 && blocks >= 24 && snapshots == 2 * blocks, "{accepted} {offered} {blocks}");
    assert!(reasons.len() > 40, "{} motifs", reasons.len());
    for must in ["mempool full", "already known", "nonce too far ahead", "invalid signature", "insufficient balance"] {
        assert!(reasons.contains(must), "jamais vu : {must}");
    }
}
