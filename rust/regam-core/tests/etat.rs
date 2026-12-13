//! The state in Rust against the Python node: pictures written by Python must
//! rebuild the state root of their block, and random writes must give the same
//! root after every round. Auteur : Aziz Mernissi
//!
//! `REGAM_VECTEURS_ETAT=<file>` reads another (larger, fresh) set.

use regam_core::checkpoint::{self, CheckpointError};
use regam_core::codec::Reader;
use regam_core::state::{Account, State};
use serde_json::Value;

fn vectors() -> Value {
    let path = std::env::var("REGAM_VECTEURS_ETAT")
        .unwrap_or_else(|_| concat!(env!("CARGO_MANIFEST_DIR"), "/tests/vecteurs-etat.json").to_string());
    serde_json::from_str(&std::fs::read_to_string(&path).expect("vector file")).expect("json")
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

#[test]
fn pictures_rebuild_the_root_of_their_block() {
    let v = vectors();
    let pictures = v["pictures"].as_array().unwrap();
    assert!(pictures.len() >= 5);
    for case in pictures {
        let mut pic = checkpoint::parse(&bytes(&case["picture"])).expect("a picture written by Python");
        assert_eq!(pic.height, case["height"].as_u64().unwrap());
        assert_eq!(pic.tip_hash, hash32(&case["tip_hash"]));
        assert_eq!(pic.genesis_hash, hash32(&case["genesis_hash"]));
        assert_eq!(pic.state.accounts.len() as u64, case["accounts"].as_u64().unwrap());
        assert_eq!(pic.state.records.len() as u64, case["records"].as_u64().unwrap());
        assert_eq!(pic.state.total_supply, big(&case["total_supply"]));
        assert!(pic.state.check_supply());
        assert_eq!(pic.state.root(), hash32(&case["state_root"]), "state root at block {}", pic.height);
        // one coin moved: another root, and the coins no longer add up
        let addr = *pic.state.accounts.keys().next().unwrap();
        pic.state.account_mut(&addr).balance += 1;
        assert_ne!(pic.state.root(), hash32(&case["state_root"]));
        assert!(!pic.state.check_supply());
    }
    let refused: Vec<_> = v["bad_pictures"].as_array().unwrap().iter().map(|b| checkpoint::parse(&bytes(b)).err()).collect();
    assert_eq!(refused[0], Some(CheckpointError::BadDigest));
    assert!(refused.iter().all(|r| r.is_some()));
}

#[test]
fn random_writes_give_the_same_roots() {
    let v = vectors();
    let mut st = State::new(0, 1);
    let mut roots = 0;
    for op in v["mutations"].as_array().unwrap() {
        match op["op"].as_str().unwrap() {
            "account" => {
                let raw = bytes(&op["data"]);
                let mut r = Reader::new(&raw);
                let acc = Account::read(&mut r).expect("an account");
                r.end().unwrap();
                assert_eq!(acc.encode(), raw, "same bytes back");
                assert_eq!(acc.is_empty(), op["empty"].as_bool().unwrap());
                assert_eq!(acc.locked(5000), big(&op["locked"]));
                assert_eq!(acc.total(), big(&op["total"]));
                *st.account_mut(&hash32(&op["key"])) = acc;
            }
            "record" => {
                let value = if op["data"].is_null() { None } else { Some(bytes(&op["data"])) };
                st.set_record(hash32(&op["key"]), value);
            }
            "scalars" => {
                st.total_supply = big(&op["total_supply"]);
                st.burned = big(&op["burned"]);
                st.minted = big(&op["minted"]);
                st.ticket_pool = big(&op["ticket_pool"]);
                st.epoch_seed = hash32(&op["epoch_seed"]);
                let keys = |name: &str| -> Vec<[u8; 32]> { op[name].as_array().unwrap().iter().map(hash32).collect() };
                let nums = |name: &str| -> Vec<u32> { op[name].as_array().unwrap().iter().map(|n| n.as_u64().unwrap() as u32).collect() };
                st.committee = keys("committee");
                st.committee_votes = nums("committee_votes");
                st.committee_missed = nums("committee_missed");
                st.excluded_votes = op["excluded_votes"].as_u64().unwrap() as u32;
                st.tickets = keys("tickets");
                st.candidates = keys("candidates");
            }
            "root" => {
                assert_eq!(st.root(), hash32(&op["root"]), "root number {roots}");
                if let Some(n) = op["accounts"].as_u64() {
                    assert_eq!(st.accounts.len() as u64, n, "empty accounts are pruned");
                }
                roots += 1;
            }
            other => panic!("unknown op {other}"),
        }
    }
    assert!(roots > 50);
}
