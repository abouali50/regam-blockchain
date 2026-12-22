//! The rules of the vote in Rust against a Python validator.
//! Auteur : Aziz Mernissi
//!
//! Python ran two small networks and wrote down everything one validator, the
//! witness, was asked, with what it answered: a proposal and its vote, a quorum
//! of votes and its commitment, a final block and its certificate, the vote of
//! another validator, a proposal of its own, a block it composes. And after each
//! request, its state and the exact content of its two signing files.
//!
//! Rust is asked the same things in the same order, with the witness's key, and
//! must answer the same every time: the same blocks byte for byte, the same
//! votes, the same state, the same files. The signatures of the witness differ
//! (Python draws randomness, Rust does not): Rust's are verified, not compared.
//!
//! `REGAM_VECTEURS_VOTE=<file>` reads another (fresh) set.

use regam_core::block::{proposal_hash, Block, Commit, Evidence, Header, Proposal, Vote, PRECOMMIT};
use regam_core::chain::{Chain, CommitError};
use regam_core::codec::{Reader, Writer};
use regam_core::consensus::select_proposer;
use regam_core::crypto::{self, KeyPair};
use regam_core::genesis::Genesis;
use regam_core::mempool::Mempool;
use regam_core::rules::Rules;
use regam_core::tx::Transaction;
use regam_core::validator::Validator;
use serde_json::{json, Value};
use std::collections::{BTreeMap, HashMap};

fn vectors() -> Value {
    let path = std::env::var("REGAM_VECTEURS_VOTE")
        .unwrap_or_else(|_| concat!(env!("CARGO_MANIFEST_DIR"), "/tests/vecteurs-vote.json.gz").to_string());
    let file = std::fs::File::open(&path).expect("vector file");
    serde_json::from_reader(std::io::BufReader::new(flate2::read::GzDecoder::new(file))).expect("json")
}

fn hash32(v: &Value) -> [u8; 32] {
    hex::decode(v.as_str().expect("hex string")).expect("hex").try_into().expect("32 bytes")
}

fn base64(v: &Value) -> Vec<u8> {
    const ALPHABET: &[u8] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let text = v.as_str().expect("base64 string");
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

fn digest(data: &[u8]) -> String {
    hex::encode(&crypto::h(b"regam/test", &[data])[..8])
}

fn list(v: &Value) -> &Vec<Value> {
    v.as_array().expect("a list")
}

fn start(chain: &Value) -> Chain {
    let at = |name: &str| chain["rules"][name].as_u64().unwrap();
    let rules = Rules {
        mandate_lock: at("mandate_lock"),
        tokens: at("tokens"),
        contracts: at("contracts"),
        contract_receipts: at("contract_receipts"),
        polw2: at("polw2"),
        call_tokens: at("call_tokens"),
        deposit_shares: at("deposit_shares"),
        contract_nfts: at("contract_nfts"),
        create_fees: list(&chain["create_fees"]).iter().map(|f| (f[0].as_u64().unwrap(), f[1].as_str().unwrap().parse().unwrap())).collect(),
        recoveries: BTreeMap::new(),
    };
    let genesis = Genesis::from_json(chain["genesis"].as_str().unwrap()).expect("genesis");
    let c = Chain::with_rules(&genesis, Some(rules)).expect("chain");
    assert_eq!(c.genesis_hash, hash32(&chain["genesis_hash"]));
    c
}

/// Everything Python wrote once and refers to by its number.
struct Tables {
    txs: Vec<Transaction>,
    votes: Vec<Vote>,
    blocks: Vec<Block>,
    number: HashMap<Vec<u8>, usize>,
}

impl Tables {
    fn read(chain: &Value) -> Self {
        let txs: Vec<Transaction> = list(&chain["txs"]).iter().map(|t| Transaction::decode(&base64(t)).expect("a transaction")).collect();
        let votes: Vec<Vote> = list(&chain["votes"])
            .iter()
            .map(|v| {
                let raw = base64(v);
                let mut r = Reader::new(&raw);
                let vote = Vote::read(&mut r).expect("a vote");
                r.end().expect("nothing after the vote");
                assert_eq!(vote.encode(), raw);
                vote
            })
            .collect();
        let number = votes.iter().enumerate().map(|(i, v)| (v.encode(), i)).collect();
        let mut tables = Self { txs, votes, blocks: Vec::new(), number };
        for b in list(&chain["blocks"]) {
            let block = Block {
                header: Header::decode(&base64(&b[0])).expect("a header"),
                txs: list(&b[1]).iter().map(|i| tables.txs[i.as_u64().unwrap() as usize].clone()).collect(),
                evidence: tables.evidence(&b[2]),
                inbound: Vec::new(),
                votes: tables.votes(&b[3]),
            };
            tables.blocks.push(block);
        }
        tables
    }

    fn vote(&self, v: &Value) -> &Vote {
        &self.votes[v.as_u64().expect("the number of a vote") as usize]
    }

    fn votes(&self, v: &Value) -> Vec<Vote> {
        list(v).iter().map(|i| self.vote(i).clone()).collect()
    }

    fn evidence(&self, v: &Value) -> Vec<Evidence> {
        list(v).iter().map(|pair| Evidence { vote_a: self.vote(&pair[0]).clone(), vote_b: self.vote(&pair[1]).clone() }).collect()
    }

    fn block(&self, v: &Value) -> &Block {
        &self.blocks[v.as_u64().expect("the number of a block") as usize]
    }

    fn proposal(&self, v: &Value) -> Proposal {
        let p = Proposal {
            height: v[0].as_u64().unwrap(),
            round: v[1].as_u64().unwrap() as u32,
            block: self.block(&v[2]).clone(),
            pol_round: v[3].as_i64().unwrap(),
            pol: self.votes(&v[4]),
            proposer: hash32(&v[5]),
            signature: base64(&v[6]),
        };
        // the bytes Python sends on the network for it, and back
        assert_eq!(digest(&p.encode()), v[7].as_str().unwrap(), "the bytes of a proposal");
        assert_eq!(Proposal::decode(&p.encode()).expect("a proposal"), p);
        p
    }

    fn numbers<'v>(&self, votes: impl IntoIterator<Item = &'v Vote>) -> Vec<usize> {
        votes.into_iter().map(|v| *self.number.get(&v.encode()).expect("a vote Python never wrote")).collect()
    }
}

/// The witness, in Rust.
struct Witness<'j> {
    json: &'j Value,
    key: KeyPair,
    path: String,
    chain: Chain,
    queue: Mempool,
    me: Validator,
    finals: Vec<(Block, Commit)>,
}

impl<'j> Witness<'j> {
    fn boot(json: &'j Value, path: &str, finals: Vec<(Block, Commit)>) -> Self {
        let key = KeyPair::from_seed(&hash32(&json["seed"]));
        let mut chain = start(json);
        for (block, commit) in &finals {
            chain.commit_block(block, commit).expect("a block this node made final before it stopped");
        }
        let mut queue = Mempool::new(json["queue"][0].as_u64().unwrap() as usize, json["queue"][1].as_u64().unwrap());
        queue.gap_expiry = json["gap_expiry"].as_u64().unwrap();
        let me = Validator::new(Some(KeyPair::from_seed(&hash32(&json["seed"]))), Some(path.to_string()), &chain).expect("a signing state that can be read");
        Self { json, key, path: path.to_string(), chain, queue, me, finals }
    }

    /// A vote of the witness: its content. Its signature is checked, not compared.
    fn said(&self, vote: Option<Vote>) -> Value {
        let Some(v) = vote else { return Value::Null };
        assert_eq!(v.validator, self.key.address);
        assert_eq!((v.chain_id, v.shard_id), (self.chain.params.chain_id, 0));
        assert!(crypto::verify(&self.key.public, &v.sign_hash(), &v.signature), "a vote badly signed");
        json!([v.height, v.round, v.kind, hex::encode(v.block_hash)])
    }

    fn state(&self, t: &Tables) -> Value {
        let (c, me) = (&self.chain, &self.me);
        let members: Vec<u8> = c.validators.iter().flat_map(|(a, votes)| [&a[..], &votes.to_be_bytes()[..]].concat()).collect();
        let text = std::fs::read_to_string(&self.path).ok();
        let kept = std::fs::read(format!("{}.block", self.path)).ok().map(|raw| digest(&raw));
        let short = |hash: &[u8; 32]| hex::encode(&hash[..8]);
        json!([
            c.height(),
            short(&c.tip_hash),
            c.tip_round,
            t.numbers(c.tip_votes.values()),
            digest(&members),
            me.is_validator(c),
            me.locked_hash.map(hex::encode).unwrap_or_default(),
            me.locked_round,
            me.valid_block.as_ref().map(|b| hex::encode(b.hash())).unwrap_or_default(),
            me.valid_round,
            t.numbers(&me.valid_polka),
            me.signed().iter().map(|(h, r, k, hash)| json!([h, r, k, short(hash)])).collect::<Vec<_>>(),
            me.evidence().iter().map(|e| t.numbers([&e.vote_a, &e.vote_b])).collect::<Vec<_>>(),
            me.seen(),
            self.queue.len(),
            c.pending_raw().map(digest).unwrap_or_default(),
            text,
            kept,
        ])
    }
}

const STATE: [&str; 18] = [
    "bloc", "pointe", "tour de la pointe", "votes de la pointe", "comité", "siège", "bloc tenu", "tour du bloc tenu",
    "bloc gardé", "tour du bloc gardé", "votes du bloc gardé", "signé", "preuves", "votes notés", "file",
    "bloc en attente", "fichier de signature", "fichier du bloc",
];

#[test]
fn le_validateur_repond_comme_celui_de_python() {
    let v = vectors();
    let folder = std::env::temp_dir().join(format!("regam-vote-{}", std::process::id()));
    std::fs::create_dir_all(&folder).expect("a folder for the signing files");
    let mut seen: BTreeMap<String, usize> = BTreeMap::new();
    let mut count = |what: &str| *seen.entry(what.to_string()).or_default() += 1;
    let mut blocked_once = false;
    for json in list(&v["chains"]) {
        let name = json["name"].as_str().unwrap();
        let t = Tables::read(json);
        let path = folder.join(format!("{name}.json")).to_str().unwrap().to_string();
        for stale in [path.clone(), format!("{path}.block")] {
            let _ = std::fs::remove_file(stale);
        }
        let mut w = Witness::boot(json, &path, Vec::new());
        let mut expected = Value::Null;
        for (line, e) in list(&json["events"]).iter().enumerate() {
            let kind = e[0].as_str().unwrap();
            let at = format!("{name}, ligne {line} ({kind}), bloc {}", w.chain.height() + 1);
            count(kind);
            match kind {
                "who" => {
                    for (round, want) in list(&e[1]).iter().enumerate() {
                        let who = select_proposer(&w.chain.validators, &w.chain.tip_hash, w.chain.height() + 1, round as u32);
                        assert_eq!(who.map(hex::encode).as_deref(), want.as_str(), "{at} : tour {round}");
                    }
                }
                "tx" => {
                    let tx = t.txs[e[1].as_u64().unwrap() as usize].clone();
                    let said = w.queue.add(&w.chain, tx).err().map(|refused| refused.0).unwrap_or_default();
                    assert_eq!(said, e[2].as_str().unwrap(), "{at}");
                }
                "propose" => {
                    let (round, now) = (e[1].as_u64().unwrap() as u32, e[2].as_u64().unwrap());
                    let got = w.me.propose(&mut w.chain, &w.queue, round, now);
                    match (&got, &e[3]) {
                        (None, Value::Null) => count("propose: rien"),
                        (Some(p), want) if !want.is_null() => {
                            assert_eq!((p.height, p.round, p.proposer), (w.chain.height() + 1, round, w.key.address), "{at}");
                            assert_eq!(hex::encode(p.block.encode()), hex::encode(t.block(&want[0]).encode()), "{at} : le bloc proposé");
                            assert_eq!(p.pol_round, want[1].as_i64().unwrap(), "{at} : tour de la preuve");
                            assert_eq!(json!(t.numbers(&p.pol)), want[2], "{at} : votes de la preuve");
                            let signed = proposal_hash(w.chain.params.chain_id, p.height, p.round, &p.block.hash(), p.pol_round);
                            assert!(crypto::verify(&w.key.public, &signed, &p.signature), "{at} : proposition mal signée");
                            assert_eq!(w.me.check_proposal(&w.chain, p), want[3].as_bool().unwrap(), "{at}");
                            // written and read again, it is the same proposal
                            assert_eq!(Proposal::decode(&p.encode()).expect("a proposal").encode(), p.encode(), "{at}");
                            count(if p.pol_round >= 0 { "propose: un bloc déjà voté" } else { "propose: un bloc neuf" });
                        }
                        _ => panic!("{at} : Rust propose {}, Python {}", got.is_some(), !e[3].is_null()),
                    }
                }
                "check" => {
                    assert_eq!(w.me.check_proposal(&w.chain, &t.proposal(&e[1])), e[2].as_bool().unwrap(), "{at}");
                }
                "proposal" => {
                    let p = t.proposal(&e[1]);
                    let vote = w.me.on_proposal(&mut w.chain, &p, e[2].as_u64());
                    let said = w.said(vote);
                    assert_eq!(said, e[3], "{at}");
                    count(match said[3].as_str() {
                        None => "proposal: pas de vote",
                        Some(hash) if hash == hex::encode(p.block.hash()) => "proposal: vote pour le bloc",
                        Some(hash) if hash.bytes().all(|c| c == b'0') => "proposal: vote blanc",
                        Some(_) => "proposal: vote pour un autre bloc",
                    });
                }
                "polka" => {
                    if !e[4].is_null() && !blocked_once {
                        // Once: a folder sits where the block must be kept. The signing state can
                        // be written, the block cannot: no commitment leaves. Then the way is clear.
                        blocked_once = true;
                        count("polka: le bloc ne peut pas être gardé");
                        let kept = format!("{path}.block");
                        let before = std::fs::read(&kept).ok();
                        let _ = std::fs::remove_file(&kept);
                        std::fs::create_dir_all(format!("{kept}/plein")).unwrap();
                        let refused = w.me.on_polka(&mut w.chain, t.block(&e[1]), e[2].as_u64().unwrap() as u32, &t.votes(&e[3]));
                        assert!(refused.is_none() && w.me.storage_error.is_some(), "{at} : engagé sans avoir gardé le bloc");
                        let step = (w.chain.height() + 1, e[2].as_u64().unwrap() as u32, PRECOMMIT);
                        assert!(!w.me.signed().iter().any(|(h, r, k, _)| (*h, *r, *k) == step), "{at}");
                        std::fs::remove_dir_all(&kept).unwrap();
                        if let Some(old) = before {
                            std::fs::write(&kept, old).unwrap();
                        }
                    }
                    let vote = w.me.on_polka(&mut w.chain, t.block(&e[1]), e[2].as_u64().unwrap() as u32, &t.votes(&e[3]));
                    let said = w.said(vote);
                    assert_eq!(said, e[4], "{at}");
                    count(if said.is_null() { "polka: rien" } else { "polka: engagement" });
                }
                "commit" => {
                    let (block, c) = (t.block(&e[1]).clone(), &e[2]);
                    let commit = Commit { height: c[0].as_u64().unwrap(), round: c[1].as_u64().unwrap() as u32, block_hash: hash32(&c[2]), votes: t.votes(&c[3]) };
                    let said = match w.me.on_commit(&mut w.chain, &mut w.queue, &block, &commit) {
                        Ok(()) => {
                            w.finals.push((block, commit));
                            // (the block ran on a copy of the state, and that copy is now the state:
                            // nothing is left on top of its tables, the next copy is cheap, layered.rs)
                            assert_eq!(w.chain.state.waiting(), 0, "{at}");
                            String::new()
                        }
                        Err(CommitError::Certificate(why)) => format!("certificate: {why}"),
                        Err(CommitError::Block(why)) => format!("block: {why}"),
                    };
                    assert_eq!(said, e[3].as_str().unwrap(), "{at}");
                    count(if said.is_empty() { "commit: pris" } else if said.starts_with('c') { "commit: certificat refusé" } else { "commit: bloc refusé" });
                }
                "vote" => {
                    assert_eq!(w.me.observe_vote(&w.chain, t.vote(&e[1])), e[2].as_bool().unwrap(), "{at}");
                }
                "nil" => {
                    let vote = w.me.sign_nil(&w.chain, e[1].as_u64().unwrap() as u32, e[2].as_u64().unwrap() as u8);
                    assert_eq!(w.said(vote), e[3], "{at}");
                }
                "tipvote" => {
                    assert_eq!(w.chain.add_tip_vote(t.vote(&e[1])), e[2].as_bool().unwrap(), "{at}");
                }
                "build" => {
                    let candidates: Vec<&Transaction> = list(&e[1]).iter().map(|i| &t.txs[i.as_u64().unwrap() as usize]).collect();
                    let block = w.chain.build_block(candidates, &t.evidence(&e[2]), &w.key.address, e[3].as_u64().unwrap());
                    assert_eq!(hex::encode(block.encode()), hex::encode(t.block(&e[4]).encode()), "{at} : le bloc composé");
                }
                "restart" => {
                    // a new node, from what is on disk: the chain it made final, and its two signing files
                    w = Witness::boot(w.json, &path, std::mem::take(&mut w.finals));
                }
                "damage" => {
                    let kept = format!("{path}.block");
                    match e[1].as_str().unwrap() {
                        "gone" => std::fs::remove_file(&kept).expect("the file was there"),
                        "cut" => {
                            let data = std::fs::read(&kept).expect("the file was there");
                            std::fs::write(&kept, &data[..data.len() - 1]).unwrap();
                        }
                        "more" => {
                            let mut data = std::fs::read(&kept).expect("the file was there");
                            data.push(0);
                            std::fs::write(&kept, data).unwrap();
                        }
                        "write" => {
                            let votes = t.votes(&e[5]);
                            let mut out = Writer::new();
                            out.u64(e[2].as_u64().unwrap()).u32(e[3].as_u64().unwrap() as u32).var(&t.block(&e[4]).encode()).u32(votes.len() as u32);
                            for vote in &votes {
                                out.raw(&vote.encode());
                            }
                            std::fs::write(&kept, out.done()).unwrap();
                        }
                        other => panic!("dégât inconnu : {other}"),
                    }
                }
                other => panic!("événement inconnu : {other}"),
            }
            // the state Python wrote after this request (nothing written: it had not changed)
            let told = &e[e.as_array().unwrap().len() - 1];
            if !told.is_null() {
                expected = told.clone();
            }
            let have = w.state(&t);
            for (i, what) in STATE.iter().enumerate() {
                assert_eq!(have[i], expected[i], "{at} : {what}");
            }
        }
        assert_eq!(w.chain.height(), json["heights"].as_u64().unwrap(), "{name}");
    }
    let _ = std::fs::remove_dir_all(&folder);
    // the set is not hollow: the witness went through every kind of request, and every kind of answer
    for (what, least) in [
        ("commit: pris", 40), ("commit: certificat refusé", 4), ("commit: bloc refusé", 2), ("restart", 10), ("damage", 6),
        ("propose: un bloc neuf", 4), ("propose: un bloc déjà voté", 4), ("propose: rien", 2), ("proposal: vote pour le bloc", 30),
        ("proposal: vote blanc", 8), ("proposal: pas de vote", 6), ("proposal: vote pour un autre bloc", 2), ("polka: engagement", 30),
        ("polka: rien", 6), ("polka: le bloc ne peut pas être gardé", 1), ("vote", 300), ("nil", 8), ("tipvote", 10), ("build", 4), ("who", 30), ("check", 10), ("tx", 60),
    ] {
        assert!(seen.get(what).copied().unwrap_or(0) >= least, "{what} : {:?}", seen.get(what));
    }
}

#[test]
fn un_fichier_de_signature_illisible_arrete_le_validateur() {
    let v = vectors();
    let json = &list(&v["chains"])[0];
    let chain = start(json);
    let folder = std::env::temp_dir().join(format!("regam-vote-illisible-{}", std::process::id()));
    std::fs::create_dir_all(&folder).unwrap();
    let path = folder.join("signature.json").to_str().unwrap().to_string();
    let key = || Some(KeyPair::from_seed(&hash32(&json["seed"])));
    // no file: a validator that never signed
    assert!(Validator::new(key(), Some(path.clone()), &chain).is_ok());
    for text in ["", "{", "[]", "{\"height\": 1, \"locked_hash\": null, \"locked_round\": -1}", "{\"height\": 1, \"signed\": [[1, 0]]}"] {
        std::fs::write(&path, text).unwrap();
        assert!(Validator::new(key(), Some(path.clone()), &chain).is_err(), "pris malgré tout : {text:?}");
    }
    let good = "{\"height\": 1, \"locked_hash\": null, \"locked_round\": -1, \"signed\": []}";
    std::fs::write(&path, good).unwrap();
    assert!(Validator::new(key(), Some(path.clone()), &chain).is_ok());
    let _ = std::fs::remove_dir_all(&folder);
}

#[test]
fn rien_n_est_signe_qui_ne_soit_d_abord_sur_le_disque() {
    use regam_core::block::{NIL, PREVOTE};
    let v = vectors();
    let json = &list(&v["chains"])[0];
    let chain = start(json);
    let key = KeyPair::from_seed(&hash32(&json["seed"]));
    let folder = std::env::temp_dir().join(format!("regam-vote-disque-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&folder);
    // the folder of the signing file does not exist: nothing can be written
    let path = folder.join("signature.json").to_str().unwrap().to_string();
    let mut me = Validator::new(Some(KeyPair::from_seed(&hash32(&json["seed"]))), Some(path.clone()), &chain).unwrap();
    assert!(me.is_validator(&chain));
    assert!(me.sign_nil(&chain, 0, PREVOTE).is_none(), "a vote left without being on disk");
    assert!(me.sign_nil(&chain, 0, PREVOTE).is_none(), "asked again, the vote left without being on disk");
    assert!(me.storage_error.is_some());
    // the disk is back: asked again, the vote is written, then given
    std::fs::create_dir_all(&folder).unwrap();
    let vote = me.sign_nil(&chain, 0, PREVOTE).expect("the vote, once it is on disk");
    assert!(me.storage_error.is_none(), "the disk took the write: nothing to report any more");
    assert_eq!((vote.height, vote.round, vote.kind, vote.block_hash, vote.validator), (1, 0, PREVOTE, NIL, key.address));
    let text = std::fs::read_to_string(&path).expect("the signing file");
    assert_eq!(text, format!("{{\"height\": 1, \"locked_hash\": null, \"locked_round\": -1, \"signed\": [[1, 0, 1, \"{}\"]]}}", "0".repeat(64)));
    // a validator that starts again from this file gives the same vote, and no other for that step
    let mut again = Validator::new(Some(KeyPair::from_seed(&hash32(&json["seed"]))), Some(path), &chain).unwrap();
    assert_eq!(again.signed(), vec![(1, 0, PREVOTE, NIL)]);
    assert_eq!(again.sign_nil(&chain, 0, PREVOTE).map(|v| v.encode()), Some(vote.encode()));
    let _ = std::fs::remove_dir_all(&folder);
}

/// When its disk refused the write, the validator decided a vote that did not
/// leave. Asked what it owes, it gives that vote once the write succeeds, and
/// never decides anything by being asked (the node asks at every period).
#[test]
fn ce_qu_un_validateur_doit_est_ce_qu_il_a_decide_et_rien_d_autre() {
    use regam_core::block::{NIL, PRECOMMIT, PREVOTE};
    let v = vectors();
    let json = &list(&v["chains"])[0];
    let chain = start(json);
    let folder = std::env::temp_dir().join(format!("regam-vote-du-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&folder);
    let path = folder.join("signature.json").to_str().unwrap().to_string();
    let mut me = Validator::new(Some(KeyPair::from_seed(&hash32(&json["seed"]))), Some(path.clone()), &chain).unwrap();
    // it decided nothing: asking decides nothing
    assert!(me.owed(&chain, 0, PREVOTE).is_none() && me.owed(&chain, 0, PRECOMMIT).is_none());
    assert!(me.signed().is_empty() && me.storage_error.is_none());
    // it decides while the disk refuses (the folder of its file is not there)
    assert!(me.sign_nil(&chain, 0, PREVOTE).is_none());
    assert_eq!(me.signed(), vec![(1, 0, PREVOTE, NIL)]);
    assert!(me.owed(&chain, 0, PREVOTE).is_none() && me.storage_error.is_some(), "the disk still refuses");
    assert!(me.owed(&chain, 0, PRECOMMIT).is_none() && me.owed(&chain, 1, PREVOTE).is_none());
    assert_eq!(me.signed(), vec![(1, 0, PREVOTE, NIL)], "asking for another step decided something");
    assert!(!std::path::Path::new(&path).exists());
    // the disk is back: what it had decided is written, then given
    std::fs::create_dir_all(&folder).unwrap();
    let vote = me.owed(&chain, 0, PREVOTE).expect("the vote it owed, once it is on disk");
    assert_eq!((vote.height, vote.round, vote.kind, vote.block_hash), (1, 0, PREVOTE, NIL));
    assert!(me.storage_error.is_none());
    let text = std::fs::read_to_string(&path).expect("the signing file");
    assert_eq!(text, format!("{{\"height\": 1, \"locked_hash\": null, \"locked_round\": -1, \"signed\": [[1, 0, 1, \"{}\"]]}}", "0".repeat(64)));
    // asked again: the very same vote, and still nothing for the steps it did not decide
    assert_eq!(me.owed(&chain, 0, PREVOTE).map(|v| v.encode()), Some(vote.encode()));
    assert!(me.owed(&chain, 0, PRECOMMIT).is_none() && me.owed(&chain, 1, PREVOTE).is_none());
    assert_eq!(me.signed(), vec![(1, 0, PREVOTE, NIL)]);
    let _ = std::fs::remove_dir_all(&folder);
}
