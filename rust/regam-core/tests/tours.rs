//! The rounds of the consensus in Rust against the round driver of a Python node.
//! Auteur : Aziz Mernissi
//!
//! Python validators ran together on a simulated clock, through a network that
//! was mistreated: a proposer cut off, the witness alone while the others went
//! on, slow messages, lost commitments, a clock ahead, a double vote, restarts
//! in the middle of a round. In three more chains the witness is alone and a
//! hand writes every proposal and every vote it receives: the memory of blocks
//! at its ceiling, unequal votes at the exact bounds of a third and of a quorum,
//! a witness without a seat. Everything that reached the driver of the witness
//! was written down with the time, and everything that left it.
//!
//! Rust is given the same things at the same times and must give out the same,
//! byte for byte, and hold the same state after each line: round, step, votes of
//! every round, blocks held, alarms set (to the last bit of their time), signing
//! files. An alarm must not ring one step of the clock before its time.
//!
//! So that the bytes can be compared, the Rust validator signs here with the
//! signatures Python made (they are in the file, and each is verified): Python
//! draws randomness when it signs. Rust's own signature is tried in vote.rs.
//!
//! `REGAM_VECTEURS_TOURS=<file>` reads another (fresh) set.

use regam_core::block::{Block, Commit, Evidence, Header, Proposal, Vote, PRECOMMIT, PREVOTE};
use regam_core::chain::{Chain, CommitError};
use regam_core::codec::Reader;
use regam_core::crypto::{self, Address, KeyPair};
use regam_core::driver::{Alarm, Driver, Node, Out, Step, Timing};
use regam_core::genesis::Genesis;
use regam_core::mempool::Mempool;
use regam_core::rules::Rules;
use regam_core::tx::Transaction;
use regam_core::validator::{Signer, Validator};
use serde_json::{json, Value};
use std::collections::{BTreeMap, HashMap};
use std::sync::{Arc, Mutex};

fn vectors() -> Value {
    let path = std::env::var("REGAM_VECTEURS_TOURS")
        .unwrap_or_else(|_| concat!(env!("CARGO_MANIFEST_DIR"), "/tests/vecteurs-tours.json.gz").to_string());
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
    block_number: HashMap<Vec<u8>, usize>,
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
                vote
            })
            .collect();
        let number = votes.iter().enumerate().map(|(i, v)| (v.encode(), i)).collect();
        let mut tables = Self { txs, votes, blocks: Vec::new(), number, block_number: HashMap::new() };
        for b in list(&chain["blocks"]) {
            let block = Block {
                header: Header::decode(&base64(&b[0])).expect("a header"),
                txs: list(&b[1]).iter().map(|i| tables.txs[i.as_u64().unwrap() as usize].clone()).collect(),
                evidence: list(&b[2]).iter().map(|pair| Evidence { vote_a: tables.vote(&pair[0]).clone(), vote_b: tables.vote(&pair[1]).clone() }).collect(),
                inbound: Vec::new(),
                votes: tables.votes(&b[3]),
            };
            tables.block_number.insert(block.encode(), tables.blocks.len());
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

    fn block(&self, v: &Value) -> &Block {
        &self.blocks[v.as_u64().expect("the number of a block") as usize]
    }

    fn commit(&self, c: &Value) -> Commit {
        Commit { height: c[0].as_u64().unwrap(), round: c[1].as_u64().unwrap() as u32, block_hash: hash32(&c[2]), votes: self.votes(&c[3]) }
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
        assert_eq!(digest(&p.encode()), v[7].as_str().unwrap(), "the bytes of a proposal");
        p
    }

    fn numbers<'v>(&self, votes: impl IntoIterator<Item = &'v Vote>) -> Vec<usize> {
        votes.into_iter().map(|v| *self.number.get(&v.encode()).expect("a vote Python never wrote")).collect()
    }
}

/// Signs with the signatures the Python witness made, in the place of the key.
struct Replay {
    address: Address,
    made: Arc<Mutex<HashMap<Vec<u8>, Vec<u8>>>>,
}

impl Signer for Replay {
    fn address(&self) -> Address {
        self.address
    }

    fn sign(&self, msg: &[u8]) -> Vec<u8> {
        let made = self.made.lock().unwrap();
        made.get(msg).cloned().unwrap_or_else(|| panic!("Rust signe ce que Python n'a pas signé : {}", hex::encode(msg)))
    }
}

/// The witness, in Rust.
struct Witness {
    key: KeyPair,
    path: String,
    chain: Chain,
    queue: Mempool,
    me: Validator,
    driver: Driver,
    finals: Vec<(Block, Commit)>,
}

impl Witness {
    fn boot(json: &Value, path: &str, made: Arc<Mutex<HashMap<Vec<u8>, Vec<u8>>>>, finals: Vec<(Block, Commit)>) -> Self {
        let key = KeyPair::from_seed(&hash32(&json["seed"]));
        let mut chain = start(json);
        for (block, commit) in &finals {
            chain.commit_block(block, commit).expect("a block this node made final before it stopped");
        }
        let mut queue = Mempool::new(json["queue"][0].as_u64().unwrap() as usize, json["queue"][1].as_u64().unwrap());
        queue.gap_expiry = json["gap_expiry"].as_u64().unwrap();
        let signer = Replay { address: key.address, made };
        let me = Validator::with_signer(Some(Box::new(signer)), Some(path.to_string()), &chain).expect("a signing state that can be read");
        let t = &json["timing"];
        let f = |i: usize| t[i].as_f64().unwrap();
        let driver = Driver::new(Timing { block_interval: f(0), propose: f(1), prevote: f(2), precommit: f(3), gossip: f(4) });
        Self { key, path: path.to_string(), chain, queue, me, driver, finals }
    }

    fn state(&self, t: &Tables) -> Value {
        let (c, me, d) = (&self.chain, &self.me, &self.driver);
        let members: Vec<u8> = c.validators.iter().flat_map(|(a, votes)| [&a[..], &votes.to_be_bytes()[..]].concat()).collect();
        let text = std::fs::read_to_string(&self.path).ok();
        let kept = std::fs::read(format!("{}.block", self.path)).ok().map(|raw| digest(&raw));
        let short = |hash: &[u8; 32]| hex::encode(&hash[..8]);
        let table = |kind: u8| d.votes(kind).iter().map(|(round, votes)| json!([round, t.numbers(votes)])).collect::<Vec<_>>();
        let bodies = |all: Vec<(&[u8], u32)>| all.iter().map(|(raw, round)| json!([digest(raw), round])).collect::<Vec<_>>();
        let alarm = |a: Alarm| match a {
            Alarm::Propose => 0,
            Alarm::NoProposal => 1,
            Alarm::NoPrevoteQuorum => 2,
            Alarm::NoPrecommitQuorum => 3,
        };
        let step = match d.step {
            Step::Propose => 0,
            Step::Prevote => 1,
            Step::Precommit => 2,
        };
        let (held, failed) = d.held();
        json!([
            d.height,
            d.round,
            step,
            d.running(),
            d.proposal_rounds(),
            table(PREVOTE),
            table(PRECOMMIT),
            bodies(d.bodies()),
            bodies(d.bodies_by_arrival()),
            held,
            failed,
            d.alarms().iter().map(|x| json!([x.at.to_bits(), alarm(x.alarm), x.height, x.round])).collect::<Vec<_>>(),
            d.last_commit.to_bits(),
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
            d.owes_lock(),
        ])
    }
}

const STATE: [&str; 32] = [
    "bloc en cours", "tour", "étape", "en marche", "tours avec une proposition", "votes par tour", "engagements par tour",
    "blocs gardés, par identifiant", "blocs gardés, par arrivée", "octets gardés", "blocs refusés", "délais armés", "heure du dernier bloc final",
    "bloc", "pointe", "tour de la pointe", "votes de la pointe", "comité", "siège", "bloc tenu", "tour du bloc tenu",
    "bloc gardé", "tour du bloc gardé", "votes du bloc gardé", "signé", "preuves", "votes notés", "file",
    "bloc en attente", "fichier de signature", "fichier du bloc", "verrou à redemander",
];

#[test]
fn les_tours_se_deroulent_comme_ceux_de_python() {
    let v = vectors();
    let folder = std::env::temp_dir().join(format!("regam-tours-{}", std::process::id()));
    std::fs::create_dir_all(&folder).expect("a folder for the signing files");
    let mut seen: BTreeMap<String, usize> = BTreeMap::new();
    let mut count = |what: &str| *seen.entry(what.to_string()).or_default() += 1;
    for json in list(&v["chains"]) {
        let name = json["name"].as_str().unwrap();
        let t = Tables::read(json);
        let path = folder.join(format!("{name}.json")).to_str().unwrap().to_string();
        for stale in [path.clone(), format!("{path}.block")] {
            let _ = std::fs::remove_file(stale);
        }
        let made = Arc::new(Mutex::new(HashMap::new()));
        let mut w = Witness::boot(json, &path, made.clone(), Vec::new());
        let mut expected = Value::Null;
        let mut ceiling = regam_core::driver::MAX_HELD_BYTES;
        for (line, e) in list(&json["events"]).iter().enumerate() {
            let kind = e[0].as_str().unwrap();
            let (now, wall_ms) = (f64::from_bits(e[1].as_u64().unwrap()), e[2].as_u64().unwrap());
            let at = format!("{name}, ligne {line} ({kind}), heure {now}, bloc {}", w.chain.height() + 1);
            let fields = e.as_array().unwrap();
            let (outs, signed, told) = (&fields[fields.len() - 3], &fields[fields.len() - 2], &fields[fields.len() - 1]);
            // what the Python witness signed while it answered: each signature verified, then lent to Rust
            for pair in list(signed) {
                let (msg, sig) = (hex::decode(pair[0].as_str().unwrap()).unwrap(), base64(&pair[1]));
                assert!(crypto::verify(&w.key.public, &msg, &sig), "{at} : une signature du témoin Python ne tient pas");
                made.lock().unwrap().insert(msg, sig);
            }
            // the ceiling of the bytes of blocks held, lowered where Python lowered it
            if let Some(change) = list(&json["max_held_bytes"]).iter().find(|c| c[0].as_u64() == Some(line as u64)) {
                ceiling = change[1].as_u64().unwrap() as usize;
                count("plafond changé");
            }
            w.driver.max_held_bytes = ceiling;
            count(kind);
            w.driver.out.clear();
            macro_rules! node {
                () => {
                    &mut Node { chain: &mut w.chain, mempool: &mut w.queue, me: &mut w.me, now, wall_ms }
                };
            }
            match kind {
                "start" => w.driver.start(node!()),
                "restart" => {
                    // a new node, from what is on disk: the chain it made final, and its two signing files
                    w = Witness::boot(json, &path, made.clone(), std::mem::take(&mut w.finals));
                    w.driver.max_held_bytes = ceiling;
                    w.driver.start(node!());
                }
                "timer" => {
                    // not a moment before its time: one step of the clock earlier, nothing rings
                    let next = w.driver.next_alarm().unwrap_or_else(|| panic!("{at} : aucun délai n'est armé"));
                    assert!(next > 0.0 && next <= now, "{at} : le prochain délai est pour {next}");
                    let early = f64::from_bits(next.to_bits() - 1);
                    let rung = w.driver.ring(&mut Node { chain: &mut w.chain, mempool: &mut w.queue, me: &mut w.me, now: early, wall_ms });
                    assert!(rung.is_none() && w.driver.out.is_empty(), "{at} : un délai sonne avant son heure");
                    let rung = w.driver.ring(node!()).unwrap_or_else(|| panic!("{at} : aucun délai n'est échu"));
                    let alarm = [Alarm::Propose, Alarm::NoProposal, Alarm::NoPrevoteQuorum, Alarm::NoPrecommitQuorum][e[3].as_u64().unwrap() as usize];
                    assert_eq!((rung.alarm, rung.height, rung.round as u64), (alarm, e[4].as_u64().unwrap(), e[5].as_u64().unwrap()), "{at} : le délai qui sonne");
                }
                "tx" => {
                    let tx = t.txs[e[3].as_u64().unwrap() as usize].clone();
                    let said = w.queue.add(&w.chain, tx).err().map(|refused| refused.0).unwrap_or_default();
                    assert_eq!(said, e[4].as_str().unwrap(), "{at}");
                }
                "vote" => {
                    let pass_on = w.driver.on_vote(node!(), t.vote(&e[3]).clone());
                    assert_eq!(pass_on, e[4].as_bool().unwrap(), "{at} : vote à relayer ou non");
                    count(if pass_on { "vote : pris" } else { "vote : laissé" });
                }
                "proposal" => {
                    let pass_on = w.driver.on_proposal(node!(), t.proposal(&e[3]));
                    assert_eq!(pass_on, e[4].as_bool().unwrap(), "{at} : proposition à relayer ou non");
                    count(if pass_on { "proposition : prise" } else { "proposition : laissée" });
                }
                "blocks" => {
                    let blocks: Vec<(Block, Commit)> = list(&e[3]).iter().map(|pair| (t.block(&pair[0]).clone(), t.commit(&pair[1]))).collect();
                    let before = w.chain.height();
                    let (applied, refused) = w.driver.on_blocks(node!(), &blocks);
                    let said = match refused {
                        None => String::new(),
                        Some(CommitError::Certificate(why)) => format!("certificate: {why}"),
                        Some(CommitError::Block(why)) => format!("block: {why}"),
                    };
                    assert_eq!((applied, said.as_str()), (e[4].as_u64().unwrap(), e[5].as_str().unwrap()), "{at}");
                    for (block, commit) in blocks {
                        if block.header.height > before && block.header.height <= before + applied {
                            w.finals.push((block, commit));
                        }
                    }
                    count("rattrapage : blocs pris");
                }
                "regossip" => w.driver.regossip(),
                // asked again at every period: a vote the disk refused to record
                "retry" => w.driver.retry(node!()),
                "disk" => {
                    // the disk takes or refuses the signing state, and the block the witness attaches
                    // to: a folder sits where the file is written before it takes its place
                    for (takes, tmp) in [(&e[3][0], format!("{path}.tmp")), (&e[3][1], format!("{path}.block.tmp"))] {
                        let there = std::path::Path::new(&tmp).is_dir();
                        match (takes.as_bool().unwrap(), there) {
                            (true, true) => std::fs::remove_dir(&tmp).unwrap(),
                            (false, false) => std::fs::create_dir(&tmp).unwrap(),
                            _ => {}
                        }
                    }
                }
                other => panic!("événement inconnu : {other}"),
            }
            // what left the driver, in order, byte for byte
            let mut gave = Vec::new();
            for out in w.driver.out.drain(..) {
                gave.push(match out {
                    Out::Vote(raw) => {
                        count("sortie : un vote");
                        json!(["V", t.number.get(&raw).unwrap_or_else(|| panic!("{at} : un vote que Python n'a pas émis"))])
                    }
                    Out::Proposal(raw) => {
                        let p = Proposal::decode(&raw).expect("a proposal");
                        count(if p.pol_round >= 0 { "sortie : un bloc déjà voté" } else { "sortie : un bloc neuf" });
                        json!(["P", digest(&raw), p.round, p.pol_round])
                    }
                    Out::Final(block, commit) => {
                        let number = t.block_number.get(&block.encode()).unwrap_or_else(|| panic!("{at} : un bloc final que Python n'a pas"));
                        let told = json!(["F", number, [commit.height, commit.round, hex::encode(commit.block_hash), t.numbers(&commit.votes)]]);
                        w.finals.push((block, commit));
                        count("sortie : un bloc final");
                        told
                    }
                });
            }
            assert_eq!(Value::Array(gave), *outs, "{at} : ce qui sort du pilote");
            // between two lines nothing is due that Python did not ring
            if let (Some(next), Some(after)) = (w.driver.next_alarm(), list(&json["events"]).get(line + 1)) {
                let then = f64::from_bits(after[1].as_u64().unwrap());
                assert!(next >= then || after[0] == "timer", "{at} : un délai échu à {next} que Python n'a pas sonné avant {then}");
            }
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
    // the set is not hollow
    for (what, least) in [
        ("plafond changé", 5), ("start", 5), ("restart", 4), ("timer", 12), ("vote", 80), ("proposal", 30), ("blocks", 3), ("regossip", 12), ("tx", 20), ("retry", 60), ("disk", 12),
        ("sortie : un vote", 90), ("sortie : un bloc neuf", 6), ("sortie : un bloc déjà voté", 1), ("sortie : un bloc final", 8),
        ("vote : pris", 70), ("vote : laissé", 3), ("proposition : prise", 20), ("proposition : laissée", 6),
    ] {
        assert!(seen.get(what).copied().unwrap_or(0) >= least, "{what} : {:?}", seen.get(what));
    }
}
