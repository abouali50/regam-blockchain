//! Rust against the Python reference: the vectors of `rust/vecteurs.py`.
//! Auteur : Aziz Mernissi
//!
//! `REGAM_VECTEURS=<file>` reads another (larger, fresh) set instead of the one
//! kept in the repository.

use regam_core::block::{Block, Commit, Evidence, Header, Vote};
use regam_core::codec::Reader;
use regam_core::crypto::{self, format_address, parse_address, KeyPair};
use regam_core::tx::Transaction;
use serde_json::Value;

fn vectors() -> Value {
    let path = std::env::var("REGAM_VECTEURS")
        .unwrap_or_else(|_| concat!(env!("CARGO_MANIFEST_DIR"), "/tests/vecteurs.json").to_string());
    serde_json::from_str(&std::fs::read_to_string(&path).expect("vector file")).expect("json")
}

fn bytes(v: &Value) -> Vec<u8> {
    hex::decode(v.as_str().expect("hex string")).expect("hex")
}

fn list<'a>(v: &'a Value, key: &str) -> &'a Vec<Value> {
    v[key].as_array().unwrap_or_else(|| panic!("missing {key}"))
}

#[test]
fn hashes() {
    let v = vectors();
    for case in list(&v, "hashes") {
        let parts: Vec<Vec<u8>> = list(case, "parts").iter().map(bytes).collect();
        let refs: Vec<&[u8]> = parts.iter().map(|p| p.as_slice()).collect();
        assert_eq!(crypto::h(&bytes(&case["tag"]), &refs).to_vec(), bytes(&case["out"]));
    }
}

#[test]
fn keys_and_addresses() {
    let v = vectors();
    for case in list(&v, "keys") {
        let seed: [u8; 32] = bytes(&case["seed"]).try_into().unwrap();
        let kp = KeyPair::from_seed(&seed);
        assert_eq!(kp.public, bytes(&case["pub"]), "public key from the seed");
        assert_eq!(kp.address.to_vec(), bytes(&case["addr"]));
        assert_eq!(format_address(&kp.address), case["text"].as_str().unwrap());
        // a signature made here is valid (Python checks it too: tests/test_rust.py)
        let sig = kp.sign(b"regam");
        assert!(crypto::verify(&kp.public, b"regam", &sig));
        assert!(!crypto::verify(&kp.public, b"regam!", &sig));
    }
    for case in list(&v, "addresses") {
        let addr: [u8; 32] = bytes(&case["addr"]).try_into().unwrap();
        let text = case["text"].as_str().unwrap();
        assert_eq!(format_address(&addr), text);
        assert_eq!(parse_address(text), Ok(addr));
    }
    for bad in list(&v, "bad_addresses") {
        assert!(parse_address(bad.as_str().unwrap()).is_err(), "accepted {bad}");
    }
}

#[test]
fn merkle_trees() {
    let v = vectors();
    for case in list(&v, "merkle") {
        let leaves: Vec<Vec<u8>> = list(case, "leaves").iter().map(bytes).collect();
        let root: [u8; 32] = bytes(&case["root"]).try_into().unwrap();
        assert_eq!(crypto::merkle_root(&leaves), root, "{} leaves", leaves.len());
        if let Some(index) = case["index"].as_u64() {
            let proof: Vec<([u8; 32], bool)> = list(case, "proof")
                .iter()
                .map(|p| (bytes(&p[0]).try_into().unwrap(), p[1].as_bool().unwrap()))
                .collect();
            let leaf = &leaves[index as usize];
            assert!(crypto::verify_merkle_proof(leaf, &proof, &root));
            let mut other = leaf.clone();
            other[0] ^= 1;
            assert!(!crypto::verify_merkle_proof(&other, &proof, &root));
        }
    }
}

#[test]
fn signatures() {
    let v = vectors();
    let (mut good, mut bad) = (0, 0);
    for case in list(&v, "sigs") {
        let ok = crypto::verify(&bytes(&case["pub"]), &bytes(&case["msg"]), &bytes(&case["sig"]));
        assert_eq!(ok, case["ok"].as_bool().unwrap());
        if ok { good += 1 } else { bad += 1 }
    }
    assert!(good > 0 && bad > 0);
}

#[test]
fn transactions() {
    let v = vectors();
    for case in list(&v, "txs") {
        let raw = bytes(&case["hex"]);
        let tx = Transaction::decode(&raw).expect("decodes");
        assert_eq!(tx.encode(), raw, "same bytes back");
        assert_eq!(tx.signing_bytes(), bytes(&case["signing"]));
        assert_eq!(tx.hash().to_vec(), bytes(&case["hash"]));
        assert_eq!(tx.sender().to_vec(), bytes(&case["sender"]));
        assert_eq!(tx.kind as u64, case["kind"].as_u64().unwrap());
        assert_eq!(tx.nonce, case["nonce"].as_u64().unwrap());
        assert_eq!(tx.amount, case["amount"].as_u64().unwrap());
        assert_eq!(tx.fee, case["fee"].as_u64().unwrap());
        assert_eq!(tx.payload, bytes(&case["payload"]));
        assert_eq!(tx.verify_signature(), case["sig_ok"].as_bool().unwrap());
    }
    for bad in list(&v, "bad_txs") {
        assert!(Transaction::decode(&bytes(bad)).is_err());
    }
}

#[test]
fn headers_votes_evidence_commits() {
    let v = vectors();
    for case in list(&v, "headers") {
        let raw = bytes(&case["hex"]);
        let hdr = Header::decode(&raw).expect("decodes");
        assert_eq!(hdr.encode(), raw);
        assert_eq!(hdr.hash().to_vec(), bytes(&case["hash"]));
        assert_eq!(hdr.rsvm_root.is_some(), case["rsvm_root"].as_bool().unwrap());
    }
    for case in list(&v, "votes") {
        let raw = bytes(&case["hex"]);
        let mut r = Reader::new(&raw);
        let vote = Vote::read(&mut r).expect("decodes");
        r.end().unwrap();
        assert_eq!(vote.encode(), raw);
        assert_eq!(vote.sign_hash().to_vec(), bytes(&case["sign_hash"]));
        let ok = crypto::verify(&bytes(&case["pub"]), &vote.sign_hash(), &vote.signature);
        assert_eq!(ok, case["ok"].as_bool().unwrap());
    }
    for case in list(&v, "evidence") {
        let raw = bytes(&case["hex"]);
        assert_eq!(Evidence::decode(&raw).expect("decodes").encode(), raw);
    }
    for case in list(&v, "commits") {
        let raw = bytes(&case["hex"]);
        let commit = Commit::decode(&raw).expect("decodes");
        assert_eq!(commit.encode(), raw);
        assert_eq!(commit.height, case["height"].as_u64().unwrap());
        assert_eq!(commit.votes.len() as u64, case["votes"].as_u64().unwrap());
    }
}

#[test]
fn blocks() {
    let v = vectors();
    for case in list(&v, "blocks") {
        let raw = bytes(&case["hex"]);
        let block = Block::decode(&raw).expect("decodes");
        assert_eq!(block.encode(), raw, "same bytes back");
        assert_eq!(block.hash().to_vec(), bytes(&case["hash"]));
        assert_eq!(block.header.encode(), bytes(&case["header"]));
        assert_eq!(block.header.height, case["height"].as_u64().unwrap());
        assert_eq!(block.txs.len() as u64, case["txs"].as_u64().unwrap());
        // the roots computed here are those Python computed, and those of the header
        assert_eq!(Block::tx_root(&block.txs).to_vec(), bytes(&case["tx_root"]));
        assert_eq!(Block::ticket_root(&block.txs).to_vec(), bytes(&case["ticket_root"]));
        assert_eq!(Block::evidence_root(&block.evidence).to_vec(), bytes(&case["evidence_root"]));
        assert_eq!(Block::inbound_root(&block.inbound).to_vec(), bytes(&case["inbound_root"]));
        assert_eq!(Block::votes_root(&block.votes).to_vec(), bytes(&case["votes_root"]));
        assert_eq!(Block::tx_root(&block.txs), block.header.tx_root);
        assert_eq!(Block::ticket_root(&block.txs), block.header.ticket_root);
        assert_eq!(Block::evidence_root(&block.evidence), block.header.evidence_root);
        for tx in &block.txs {
            assert!(tx.verify_signature(), "a transaction of a real block");
        }
    }
    for bad in list(&v, "bad_blocks") {
        assert!(Block::decode(&bytes(bad)).is_err());
    }
}

fn hash32(v: &Value) -> [u8; 32] {
    bytes(v).try_into().expect("32 bytes")
}

#[test]
fn equihash() {
    use regam_core::polw;
    let v = vectors();
    let (mut good, mut bad) = (0, 0);
    for case in list(&v, "equihash") {
        let log_n = case["log_n"].as_u64().unwrap() as u32;
        let (seed, addr, proof) = (hash32(&case["seed"]), hash32(&case["addr"]), bytes(&case["proof"]));
        let ok = polw::verify2(log_n, &seed, &addr, &proof);
        assert_eq!(ok, case["ok"].as_bool().unwrap(), "proof {}", case["proof"]);
        if ok {
            good += 1;
            // packing is the same both ways, and Rust solves the same puzzle
            let c = polw::eq_c(log_n);
            let indices = polw::unpack(c, &proof[8..]).unwrap();
            assert_eq!(polw::pack(c, &indices), &proof[8..]);
            let mine = polw::solve2(log_n, &seed, &addr, 0);
            assert!(polw::verify2(log_n, &seed, &addr, &mine));
            assert_eq!(mine.len(), polw::proof_len(c));
        } else {
            bad += 1;
        }
    }
    assert!(good > 0 && bad > good);
}

#[test]
fn beacon() {
    use regam_core::beacon::{self, Onion};
    let v = vectors();
    assert_eq!(beacon::beacon_key().to_vec(), bytes(&v["beacon_key"]));
    for case in list(&v, "onions") {
        let seed = hash32(&case["seed"]);
        let anchor = case["anchor_epoch"].as_u64().unwrap();
        assert_eq!(beacon::anchor_value(&seed, anchor), hash32(&case["anchor"]));
        for reveal in list(case, "reveals") {
            let epoch = reveal[0].as_u64().unwrap();
            let value = beacon::reveal_value(&seed, anchor, epoch);
            assert_eq!(value, hash32(&reveal[1]));
            assert_eq!(beacon::walk(&value, epoch - anchor), hash32(&case["anchor"]));
        }
    }
    for case in list(&v, "beacon_parts") {
        let seed = hash32(&case["seed"]);
        let epoch = case["epoch"].as_u64().unwrap();
        let onion = case["onion"].as_array().map(|o| Onion {
            anchor_epoch: o[0].as_u64().unwrap(),
            last_epoch: o[1].as_u64().unwrap(),
            value: hash32(&o[2]),
        });
        assert_eq!(beacon::part(&seed, onion.as_ref(), epoch), bytes(&case["part"]));
        for check in list(case, "checks") {
            let ok = beacon::check(onion.as_ref(), epoch, check[0].as_u64().unwrap() as u8, &hash32(&check[1])).is_ok();
            assert_eq!(ok, check[2].as_bool().unwrap());
        }
    }
    for case in list(&v, "beacon_mix") {
        let (addr, value) = (hash32(&case["addr"]), hash32(&case["value"]));
        let (prev, mix) = (hash32(&case["beacon"]), hash32(&case["mix"]));
        let epoch = case["epoch"].as_u64().unwrap();
        assert_eq!(beacon::contribution(&addr, epoch, &value), hash32(&case["contribution"]));
        assert_eq!(beacon::xor(&prev, &mix), hash32(&case["xor"]));
        assert_eq!(beacon::roll(&prev, epoch, &mix), hash32(&case["roll"]));
        assert_eq!(beacon::onion_key(&addr), hash32(&case["onion_key"]));
    }
}
