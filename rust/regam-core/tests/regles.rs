//! The rules in Rust against the Python node. Auteur : Aziz Mernissi
//!
//! Whole chains written by Python are applied from their genesis: every block
//! must give the state root of its header. Then hundreds of transactions, good
//! and bad, are tried on the state of a block: Rust must accept the same ones,
//! with the same result, and refuse the others for the same reason.
//!
//! `REGAM_VECTEURS_REGLES=<file>` reads another (larger, fresh) set.

use regam_core::block::{Block, Commit, Header};
use regam_core::chain::{next_base_fee, Chain};
use regam_core::checkpoint;
use regam_core::crypto::h;
use regam_core::exec::{apply_tx, check_static, Active};
use regam_core::genesis::Genesis;
use regam_core::params::Params;
use regam_core::rules::{Rules, MAINNET_GENESIS};
use regam_core::tx::Transaction;
use serde_json::Value;
use std::collections::BTreeMap;

fn vectors() -> Value {
    let path = std::env::var("REGAM_VECTEURS_REGLES")
        .unwrap_or_else(|_| concat!(env!("CARGO_MANIFEST_DIR"), "/tests/vecteurs-regles.json.gz").to_string());
    let file = std::fs::File::open(&path).expect("vector file");
    if path.ends_with(".gz") {
        serde_json::from_reader(std::io::BufReader::new(flate2::read::GzDecoder::new(file))).expect("json")
    } else {
        serde_json::from_reader(std::io::BufReader::new(file)).expect("json")
    }
}

fn bytes(v: &Value) -> Vec<u8> {
    hex::decode(v.as_str().expect("hex string")).expect("hex")
}

fn hash32(v: &Value) -> [u8; 32] {
    bytes(v).try_into().expect("32 bytes")
}

fn big(v: &Value) -> u128 {
    v.as_str().unwrap().parse().unwrap()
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

fn rules(chain: &Value) -> Rules {
    let r = &chain["rules"];
    let at = |name: &str| r[name].as_u64().unwrap();
    Rules {
        mandate_lock: at("mandate_lock"),
        tokens: at("tokens"),
        contracts: at("contracts"),
        contract_receipts: at("contract_receipts"),
        polw2: at("polw2"),
        call_tokens: at("call_tokens"),
        deposit_shares: at("deposit_shares"),
        contract_nfts: at("contract_nfts"),
        create_fees: chain["create_fees"].as_array().unwrap().iter().map(|f| (f[0].as_u64().unwrap(), big(&f[1]))).collect(),
        recoveries: chain["recoveries"]
            .as_array()
            .unwrap()
            .iter()
            .map(|r| (r[0].as_u64().unwrap(), r[1].as_array().unwrap().iter().map(|m| (hash32(&m[0]), m[1].as_u64().unwrap())).collect()))
            .collect(),
    }
}

fn start(chain: &Value) -> (Genesis, Chain) {
    let genesis = Genesis::from_json(chain["genesis"].as_str().unwrap()).expect("genesis");
    let c = Chain::with_rules(&genesis, Some(rules(chain))).expect("chain");
    assert_eq!(c.genesis_hash, hash32(&chain["genesis_hash"]), "genesis hash of {}", chain["name"]);
    (genesis, c)
}

#[test]
fn whole_chains_give_the_same_state_root_at_every_block() {
    let v = vectors();
    let (mut blocks, mut txs) = (0, 0);
    for chain in v["chains"].as_array().unwrap() {
        let (_, mut c) = start(chain);
        for case in chain["blocks"].as_array().unwrap() {
            let block = Block::decode(&base64(case["block"].as_str().unwrap())).expect("a block written by Python");
            let commit = Commit::decode(&base64(case["commit"].as_str().unwrap())).expect("a certificate written by Python");
            let height = block.header.height;
            c.commit_block(&block, &commit).unwrap_or_else(|e| panic!("{} block {height}: {e}", chain["name"]));
            assert_eq!(c.tip_hash, hash32(&case["hash"]));
            assert_eq!(c.tip.state_root, hash32(&case["state_root"]));
            // nothing is left on top of the state's tables once a block is final (layered.rs)
            assert_eq!(c.state.waiting(), 0, "{} block {height}", chain["name"]);
            let st = &c.state;
            assert!(st.check_supply(), "the coins add up at block {height}");
            assert_eq!(st.total_supply, big(&case["total_supply"]));
            assert_eq!(st.burned, big(&case["burned"]));
            assert_eq!(st.minted, big(&case["minted"]));
            assert_eq!(st.ticket_pool, big(&case["ticket_pool"]));
            assert_eq!(st.accounts.len() as u64, case["accounts"].as_u64().unwrap());
            assert_eq!(st.records.len() as u64, case["records"].as_u64().unwrap());
            let expected: BTreeMap<[u8; 32], u32> = case["validators"]
                .as_object()
                .unwrap()
                .iter()
                .map(|(a, n)| (hex::decode(a).unwrap().try_into().unwrap(), n.as_u64().unwrap() as u32))
                .collect();
            assert_eq!(c.validators, expected, "who may vote after block {height}");
            blocks += 1;
            txs += block.txs.len();
        }
    }
    assert!(blocks >= 80 && txs >= 200, "{blocks} blocks, {txs} transactions");
}

#[test]
fn the_same_chains_without_their_certificates() {
    // a block known to be final: the votes it carries are then all checked by their signature
    let v = vectors();
    for chain in v["chains"].as_array().unwrap() {
        let (_, mut c) = start(chain);
        for case in chain["blocks"].as_array().unwrap() {
            let block = Block::decode(&base64(case["block"].as_str().unwrap())).unwrap();
            c.apply(&block).unwrap_or_else(|e| panic!("{} block {}: {e}", chain["name"], block.header.height));
            assert_eq!(c.tip.state_root, hash32(&case["state_root"]));
        }
    }
}

#[test]
fn a_chain_stopped_for_good_starts_again_only_with_the_restart() {
    let v = vectors();
    let chain = v["chains"].as_array().unwrap().iter().find(|c| c["name"] == "relance").expect("the restart chain");
    let (_, mut with) = start(chain);
    let stuck = chain["recoveries"][0][0].as_u64().unwrap();
    // a node that does not list the restart cannot accept the block voted by half of the committee
    let mut silent = rules(chain);
    silent.recoveries.clear();
    let genesis = Genesis::from_json(chain["genesis"].as_str().unwrap()).unwrap();
    let mut without = Chain::with_rules(&genesis, Some(silent)).unwrap();
    for case in chain["blocks"].as_array().unwrap() {
        let block = Block::decode(&base64(case["block"].as_str().unwrap())).unwrap();
        let commit = Commit::decode(&base64(case["commit"].as_str().unwrap())).unwrap();
        with.commit_block(&block, &commit).expect("the version that lists the restart follows the chain");
        if block.header.height < stuck {
            without.commit_block(&block, &commit).unwrap();
        } else if block.header.height == stuck {
            assert_eq!(without.commit_block(&block, &commit).unwrap_err().0, "commit lacks a 2/3 stake quorum");
        }
    }
    // the chain lists a second restart later: the last one applied is that one
    let latest = chain["recoveries"].as_array().unwrap().last().unwrap()[0].as_u64().unwrap();
    assert_eq!(with.recovered_at, Some(latest));
    assert_eq!((without.height(), without.recovered_at), (stuck - 1, None));
    assert!(with.height() > stuck + 5 && with.validators.len() == 2);
}

#[test]
fn damaged_blocks_and_certificates_are_refused_as_python_does() {
    let v = vectors();
    let set = &v["certificates"];
    let chain = v["chains"].as_array().unwrap().iter().find(|c| c["name"] == set["chain"]).unwrap();
    let height = set["height"].as_u64().unwrap();
    let blobs: Vec<Vec<u8>> = set["blobs"].as_array().unwrap().iter().map(|b| base64(b.as_str().unwrap())).collect();
    let before = || {
        let (_, mut c) = start(chain);
        for case in chain["blocks"].as_array().unwrap().iter().take(height as usize - 1) {
            let block = Block::decode(&base64(case["block"].as_str().unwrap())).unwrap();
            c.commit_block(&block, &Commit::decode(&base64(case["commit"].as_str().unwrap())).unwrap()).unwrap();
        }
        c
    };
    let (mut accepted, mut reasons) = (0, std::collections::BTreeSet::new());
    for case in set["cases"].as_array().unwrap() {
        let block = Block::decode(&blobs[case["block"].as_u64().unwrap() as usize]).expect("block");
        let commit = Commit::decode(&blobs[case["commit"].as_u64().unwrap() as usize]).expect("certificate");
        let mut c = before();
        let said = c.commit_block(&block, &commit).err().map(|e| e.0);
        assert_eq!(said.as_deref(), case["refused"].as_str(), "{}", case["what"]);
        match said {
            None => {
                assert_eq!(c.height(), height);
                accepted += 1;
            }
            Some(reason) => {
                assert_eq!(c.height(), height - 1);
                reasons.insert(reason);
            }
        }
    }
    assert!(accepted >= 3 && reasons.len() >= 11, "{accepted} accepted, reasons: {reasons:?}");
}

#[test]
fn a_block_that_does_not_fit_is_refused() {
    let v = vectors();
    let chain = &v["chains"][0];
    let list: Vec<Block> =
        chain["blocks"].as_array().unwrap().iter().take(4).map(|b| Block::decode(&base64(b["block"].as_str().unwrap())).unwrap()).collect();
    let refusal = |c: &mut Chain, b: &Block| c.apply(b).unwrap_err().0;
    // out of turn
    let (_, mut c) = start(chain);
    assert_eq!(refusal(&mut c, &list[1]), "block does not extend the current tip");
    c.apply(&list[0]).unwrap();
    // one field of the header changed, one at a time
    let bent = |f: &dyn Fn(&mut Block)| {
        let mut b = list[1].clone();
        f(&mut b);
        b
    };
    assert_eq!(refusal(&mut c, &bent(&|b| b.header.base_fee += 1)), "wrong base fee");
    assert_eq!(refusal(&mut c, &bent(&|b| b.header.timestamp_ms = 0)), "block comes too early after its parent");
    assert_eq!(refusal(&mut c, &bent(&|b| b.header.tx_count += 1)), "bad transaction count");
    assert_eq!(refusal(&mut c, &bent(&|b| b.header.proposer = [9; 32])), "proposer is not in the committee");
    assert_eq!(refusal(&mut c, &bent(&|b| b.header.tx_root = [9; 32])), "transaction root mismatch");
    assert_eq!(refusal(&mut c, &bent(&|b| b.header.votes_root = [9; 32])), "votes root mismatch");
    assert_eq!(refusal(&mut c, &bent(&|b| b.header.chain_id += 1)), "wrong chain id");
    let with_txs = list.iter().position(|b| !b.txs.is_empty()).expect("a block with transactions");
    // a signature that is not the sender's
    let (_, mut c) = start(chain);
    for b in &list[..with_txs] {
        c.apply(b).unwrap();
    }
    let mut forged = list[with_txs].clone();
    forged.txs[0].signature[100] ^= 1;
    forged.header.tx_root = Block::tx_root(&forged.txs);
    assert_eq!(refusal(&mut c, &forged), "invalid transaction signature");
    // these were refused before anything moved: the chain goes on
    c.apply(&list[with_txs]).unwrap();
    // another state root: found only after the block ran, and the chain stops
    let (_, mut c) = start(chain);
    let mut wrong = list[0].clone();
    wrong.header.state_root[0] ^= 1;
    assert_eq!(refusal(&mut c, &wrong), "state root mismatch");
    assert!(c.apply(&list[0]).is_err());
}

#[test]
fn transactions_are_accepted_or_refused_as_python_does() {
    let v = vectors();
    let chains: BTreeMap<&str, &Value> = v["chains"].as_array().unwrap().iter().map(|c| (c["name"].as_str().unwrap(), c)).collect();
    let (mut accepted, mut refused, mut reasons) = (0, 0, std::collections::BTreeSet::new());
    let payloads: Vec<Vec<u8>> = v["payloads"].as_array().unwrap().iter().map(bytes).collect();
    for point in v["probes"].as_array().unwrap() {
        let chain = chains[point["chain"].as_str().unwrap()];
        let genesis = Genesis::from_json(chain["genesis"].as_str().unwrap()).unwrap();
        let (p, rules) = (genesis.params.clone(), rules(chain));
        let tip = Header::decode(&bytes(&point["tip"])).unwrap();
        let picture = base64(point["picture"].as_str().unwrap());
        let (height, base_fee) = (point["height"].as_u64().unwrap(), point["base_fee"].as_u64().unwrap());
        let timestamp = point["timestamp_ms"].as_u64().unwrap();
        let fresh = || {
            let pic = checkpoint::parse(&picture).expect("picture");
            let mut c = Chain::resume(&genesis, Some(rules.clone()), pic, tip.clone(), None).expect("resume");
            assert_eq!(c.next_base_fee(), base_fee);
            c.state.begin_block(height, &c.tip_hash, timestamp, &p, &rules);
            c.state
        };
        let mut keys: Vec<Vec<u8>> = chain["keys"].as_array().unwrap().iter().map(bytes).collect();
        keys.extend(point["extra_keys"].as_array().unwrap().iter().map(bytes));
        let active = Active::at(&rules, height);
        let mut st = fresh();
        let before = st.root();
        for probe in point["probes"].as_array().unwrap() {
            let t = &probe["tx"];
            let tx = Transaction {
                chain_id: t[0].as_u64().unwrap() as u32,
                kind: t[1].as_u64().unwrap() as u8,
                sender_pub: keys[t[2].as_u64().unwrap() as usize].clone(),
                nonce: t[3].as_u64().unwrap(),
                to: hash32(&t[4]),
                amount: big(&t[5]) as u64,
                fee: big(&t[6]) as u64,
                payload_type: t[7].as_u64().unwrap() as u8,
                payload: payloads[t[8].as_u64().unwrap() as usize].clone(),
                signature: vec![0; 3309],
            };
            // a probe travels as bytes, like any transaction
            let tx = Transaction::decode(&tx.encode()).expect("decodes");
            let what = format!("{} block {height}, transaction {t}", point["chain"]);
            let fixed = check_static(&tx, &p, active).err().map(|e| e.0);
            assert_eq!(fixed.as_deref(), probe["static"].as_str(), "static check, {what}");
            let refused_before = fixed.is_some();
            if let Some(reason) = fixed {
                reasons.insert(reason);
                refused += 1;
            }
            // The rules of the state are tried even on what the static checks refuse,
            // where Python gave a verdict: the same one is expected.
            if probe["apply"].is_null() {
                continue;
            }
            let expected = &probe["apply"];
            match apply_tx(&mut st, &tx, base_fee, height, &p, &rules) {
                Err(e) => {
                    assert_eq!(Some(e.0.as_str()), expected["refused"].as_str(), "{what}");
                    assert_eq!(st.root(), before, "a refused transaction changed the state, {what}");
                    reasons.insert(e.0);
                    refused += !refused_before as u32;
                }
                Ok(share) => {
                    assert!(expected["refused"].is_null(), "Python refuses ({}), Rust accepts: {what}", expected["refused"]);
                    assert_eq!(share, big(&expected["fee"]), "share of the proposer, {what}");
                    assert_eq!(st.root(), hash32(&expected["root"]), "state after {what}");
                    assert_eq!(st.block_gas_used, expected["gas"].as_u64().unwrap(), "{what}");
                    assert_eq!(st.total_supply, big(&expected["supply"]), "{what}");
                    assert_eq!(st.receipts_rsvm.first().map(|r| hex::encode(r.hash())).as_deref(), expected["receipt"].as_str(), "{what}");
                    accepted += !refused_before as u32;
                    st = fresh();
                }
            }
        }
    }
    assert!(accepted >= 300 && refused >= 2000 && reasons.len() >= 60, "{accepted} accepted, {refused} refused, {} reasons", reasons.len());
}

#[test]
fn formulas_and_the_rules_of_the_mainnet() {
    let v = vectors();
    let f = &v["formulas"];
    let n = |x: &Value| x.as_u64().unwrap();
    for case in f["base_fee"].as_array().unwrap() {
        let p = Params { max_block_txs: n(&case[0]) as u32, max_fee_multiplier: n(&case[1]), ..Params::default() };
        let parent = Header {
            chain_id: p.chain_id, shard_id: 0, height: 5, parent_hash: [0; 32], tx_root: [0; 32], ticket_root: [0; 32],
            evidence_root: [0; 32], receipt_root: [0; 32], inbound_root: [0; 32], votes_root: [0; 32], state_root: [0; 32],
            timestamp_ms: 0, proposer: [0; 32], base_fee: n(&case[2]), tx_count: n(&case[3]) as u32, rsvm_root: None,
        };
        assert_eq!(next_base_fee(&p, &parent), n(&case[4]), "{case}");
    }
    for case in f["reward"].as_array().unwrap() {
        let p = Params { halving_blocks: n(&case[0]), mining_reserve: big(&case[1]), ..Params::default() };
        assert_eq!(p.block_reward(n(&case[2]), big(&case[3])), big(&case[4]), "{case}");
    }
    for case in f["burn"].as_array().unwrap() {
        let p = Params { fee_burn_bps: n(&case[0]), fee_burn_until: n(&case[1]), ..Params::default() };
        assert_eq!(p.fee_burn(n(&case[2]), n(&case[3]) as u128), n(&case[4]) as u128, "{case}");
    }
    let mut solved = 0;
    for case in f["scrypt"].as_array().unwrap() {
        let p = Params { puzzle_log_n: n(&case[0]) as u32, puzzle_r: n(&case[1]) as u32, puzzle_bits: n(&case[2]) as u32, ..Params::default() };
        let expected = case[6].as_bool().unwrap();
        assert_eq!(regam_core::polw::verify(&p, &hash32(&case[3]), &bytes(&case[4]), &bytes(&case[5])), expected, "{case}");
        solved += expected as u32;
    }
    assert!(solved >= 3);
    let m = &v["mainnet"];
    assert_eq!(MAINNET_GENESIS, hash32(&m["genesis_hash"]));
    let r = Rules::of(&MAINNET_GENESIS);
    let at = |name: &str| m["rules"][name].as_u64().unwrap();
    assert_eq!(
        (r.mandate_lock, r.tokens, r.contracts, r.contract_receipts, r.polw2, r.call_tokens, r.deposit_shares, r.contract_nfts),
        (at("mandate_lock"), at("tokens"), at("contracts"), at("contract_receipts"), at("polw2"), at("call_tokens"), at("deposit_shares"), at("contract_nfts"))
    );
    assert_eq!(m["rule_names"].as_array().unwrap().len(), 8, "a new rule in upgrades.py: rules.rs must take it");
    assert_eq!(r.recoveries.len() as u64, m["recoveries"].as_u64().unwrap(), "a restart listed in upgrades.py: rules.rs must list it");
    assert_eq!(h(b"regam/params", &[&Params::default().encode()]), hash32(&m["params_hash"]));
    assert_ne!(Rules::of(&[1; 32]), r); // any other network: every rule from the start
}
