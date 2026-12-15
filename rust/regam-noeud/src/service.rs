//! A node that takes part in the consensus (regam/service.py): the chain, the
//! driver of the rounds, several peers, wired together.
//!
//! Auteur : Aziz Mernissi
//!
//! Without a validator key it follows the chain like the observer, but with
//! several peers, and passes on what it verified. With a key it proposes and
//! votes. The rules of the vote are in regam-core (validator.rs), the rounds and
//! their delays too (driver.rs); here are only the connections, the clock, and
//! what a node does with a message: once to the driver, then to the other peers.
//!
//! Three things this node holds to before it signs anything:
//!
//!   1. It catches up first. While a peer is ahead of it, it follows and signs
//!      nothing.
//!   2. It reads its signing file only then, against the chain it has caught up
//!      to. A file that cannot be read stops the node.
//!   3. If the file says this validator already signed further than the chain it
//!      sees, it keeps following: it does not sign with part of its memory out
//!      of reach.
//!
//! One thread waits for what each peer says, one sends to it; a slow peer holds
//! nobody up, and is dropped when too much is waiting for it.

use crate::ledger::Ledger;
use crate::observer::{get_blocks_payload, hello_payload, read_blocks, SYNC_BATCH};
use crate::wire::*;
use regam_core::block::{proposal_hash, Block, Commit, Proposal, Vote, PRECOMMIT, PREVOTE};
use regam_core::chain::Chain;
use regam_core::codec::{Reader, Writer};
use regam_core::crypto::{self, Address, Hash, KeyPair};
use regam_core::driver::{Driver, Node, Out, Timing};
use regam_core::genesis::Genesis;
use regam_core::rules::{reserved_number, Rules, NETWORK_NUMBERS};
use regam_core::validator::{signed_up_to, Validator, DISK_NANOS};
use regam_core::{beacon, exec, polw, Transaction};
use std::collections::{HashMap, HashSet};
use std::net::{TcpListener, TcpStream};
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::mpsc::{sync_channel, Receiver, RecvTimeoutError, SyncSender, TrySendError};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use x25519_dalek::StaticSecret;

/// Bytes of blocks given in one answer.
const SYNC_BYTES: usize = 8 * 1024 * 1024;
/// A request for blocks that got no answer is sent again after that long (seconds).
const ASK_AGAIN: f64 = 3.0;
/// A peer that is gone is called again after that long.
const REDIAL: Duration = Duration::from_secs(1);
/// Messages that may wait for one peer; beyond, the peer is dropped.
const OUT_QUEUE: usize = 4096;
/// Messages received and not handled yet, all peers together: the threads that
/// read wait when it is full.
const EVENTS: usize = 4096;
/// Messages remembered so as not to handle or send them twice.
const SEEN_MAX: usize = 200_000;
/// Connections accepted at once.
const MAX_INBOUND: usize = 64;

fn wall_ms() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_millis() as u64).unwrap_or(0)
}

fn message_key(mtype: u8, payload: &[u8]) -> Hash {
    crypto::h(b"regam/msg", &[&[mtype], payload])
}

/// What the threads of the connections know of the node.
struct Shared {
    chain_id: u32,
    genesis_hash: Hash,
    height: AtomicU64,
    next_id: AtomicU64,
    inbound: AtomicUsize,
    stop: AtomicBool,
    /// Proposals and votes sent since the last block: the longest and the sum of the
    /// times they waited between the node and the wire (microseconds), and their count.
    /// Only read by `--mesure`.
    out_wait: [AtomicU64; 3],
    /// When the node started, and when each kind of refusal of a caller's post-quantum
    /// proof was last written in the log (seconds since then, plus 600).
    started: Instant,
    refused: [AtomicU64; 4],
}

/// What waits to be sent to a peer: the message, and when the node handed it over.
type Outgoing = (u8, Arc<Vec<u8>>, Instant);

/// What the puzzle of an epoch asks of this miner.
#[derive(Clone, PartialEq, Eq, Debug)]
struct Job {
    epoch: u64,
    seed: Hash,
    version: u8,
    onion: Option<beacon::Onion>,
}

enum Event {
    /// `pq`: the fingerprint of the post-quantum key the peer proved, if it proved one.
    Up { id: u64, remote: [u8; 32], pq: Option<[u8; 32]>, height: u64, out: SyncSender<Outgoing>, hang_up: TcpStream, label: String },
    /// A line for the log, from a thread that is not the node's.
    Note(String),
    /// `at`: when the thread that listens had the whole message.
    Frame { id: u64, mtype: u8, payload: Vec<u8>, at: Instant },
    Down { id: u64, why: String },
    Mined { job: Job, proof: Option<Vec<u8>> },
}

/// One connection, from the handshake on: HELLO both ways, then everything the
/// peer says goes to the node, until one side hangs up.
fn session(mut link: Link, label: String, shared: &Arc<Shared>, events: &SyncSender<Event>) {
    let remote_pq = link.remote_pq;
    let hello = hello_payload(shared.chain_id, &shared.genesis_hash, shared.height.load(Ordering::Relaxed));
    if link.send(MSG_HELLO, &hello).is_err() {
        return;
    }
    let Ok(Some((MSG_HELLO, payload))) = link.poll(HANDSHAKE_TIMEOUT) else { return };
    let mut r = Reader::new(&payload);
    let (Ok(chain_id), Ok(genesis_hash), Ok(height)) = (r.u32(), r.array::<32>(), r.u64()) else { return };
    if r.end().is_err() || chain_id != shared.chain_id || genesis_hash != shared.genesis_hash {
        return; // another network
    }
    let Ok((mut listening, mut sending)) = link.split() else { return };
    let Ok(hang_up) = listening.hang_up() else { return };
    let (out, waiting) = sync_channel::<Outgoing>(OUT_QUEUE);
    let id = shared.next_id.fetch_add(1, Ordering::Relaxed);
    let counted = shared.clone();
    std::thread::spawn(move || {
        for (mtype, payload, handed) in waiting {
            if sending.send(mtype, &payload).is_err() {
                break;
            }
            if mtype == MSG_VOTE || mtype == MSG_PROPOSAL {
                let waited = handed.elapsed().as_micros() as u64;
                counted.out_wait[0].fetch_max(waited, Ordering::Relaxed);
                counted.out_wait[1].fetch_add(waited, Ordering::Relaxed);
                counted.out_wait[2].fetch_add(1, Ordering::Relaxed);
            }
        }
        sending.close();
    });
    if events.send(Event::Up { id, remote: listening.remote, pq: remote_pq, height, out, hang_up, label }).is_err() {
        return;
    }
    let why = loop {
        match listening.poll(Duration::from_secs(1)) {
            Ok(Some((mtype, payload))) => {
                if events.send(Event::Frame { id, mtype, payload, at: Instant::now() }).is_err() {
                    return;
                }
            }
            Ok(None) => {
                if shared.stop.load(Ordering::Relaxed) {
                    break "arrêt du nœud".to_string();
                }
            }
            Err(e) => break e.to_string(),
        }
    };
    let _ = events.send(Event::Down { id, why });
}

struct Conn {
    id: u64,
    remote: [u8; 32],
    /// The height the peer last announced.
    height: u64,
    out: SyncSender<Outgoing>,
    hang_up: TcpStream,
    label: String,
}

struct Miner {
    job: Job,
    stop: Arc<AtomicBool>,
}

pub struct Options {
    pub genesis: Genesis,
    pub rules: Option<Rules>,
    /// The seed of the validator key, with the file where what it signs is
    /// written first. None: this node follows and never signs.
    pub validator: Option<([u8; 32], String)>,
    pub node_key: StaticSecret,
    /// The node's post-quantum key and what it holds its peers to (pqauth.rs).
    pub pq: crate::pqauth::Auth,
    /// Peers to call: address, and the node key that must answer there if known.
    pub peers: Vec<(String, Option<[u8; 32]>)>,
    pub listener: Option<TcpListener>,
    /// None: the pause between blocks of the genesis, the other delays of a Python node.
    pub timing: Option<Timing>,
    /// Mine the ticket of each epoch (a validator keeps its seat with it).
    pub mine: bool,
    /// A file where to note, block after block, where the votes of this node spend
    /// their time. It changes nothing to what the node does.
    pub measure: Option<String>,
}

/// What `--mesure` notes of the block in progress: when the proposal came, when the
/// votes of the others came, when the votes of this node left, and what waited where.
#[derive(Default)]
struct Probe {
    height: u64,
    /// The proposal: when the thread that listens had it, or when this node sent its own.
    start: Option<Instant>,
    mine: bool,
    /// This node's vote, then its commitment: when it was handed to the threads that
    /// send, the time spent on disk since the block started, and how many of the same
    /// votes of the others were already here.
    sent: [Option<(Instant, u64, usize)>; 2],
    /// What its commitment waited for last: its own vote leaving, or the last vote of
    /// the others it had (when that one was read, and how long it then waited for this loop).
    trigger: Option<(Instant, u64)>,
    /// The first copy of each vote of the others: kind, validator, when it was read,
    /// and how long it then waited for this loop (microseconds).
    heard: Vec<(u8, Address, Instant, u64)>,
    /// Proposals and votes of this block: the longest and the sum of the times between
    /// the thread that listens and this loop (microseconds), and their count.
    in_wait: [u64; 3],
    /// That time for the message being handled, and for the proposal of this block.
    picked: u64,
    proposal_wait: Option<u64>,
    disk: u64,
}

impl Probe {
    fn at(height: u64) -> Self {
        Self { height, disk: DISK_NANOS.load(Ordering::Relaxed), ..Self::default() }
    }
}

/// One line of the file of `--mesure`, times in microseconds since the proposal.
pub const MEASURE_COLUMNS: &str = "bloc\ttour\tpropose\tproposition_attente\tvote\tvote_disque\tvotes_recus_avant\tengagement_declencheur\tengagement_attente\tengagement\tengagement_disque\tengagements_recus_avant\tfinal\tattente_reception_max\tattente_reception_somme\tattente_reception_nombre\tattente_envoi_max\tattente_envoi_somme\tattente_envoi_nombre\tvotes_recus\tengagements_recus";

/// What the commitment of this node waited for last, with the time it then waited
/// for the loop: its own vote leaving (`own`, no wait), or the last vote of the
/// others the node had taken, whichever came later. Commitments heard do not count.
fn waited_for(own: Option<Instant>, heard: &[(u8, Address, Instant, u64)]) -> Option<(Instant, u64)> {
    let own = own.map(|at| (at, 0));
    let last = heard.iter().rev().find(|(kind, ..)| *kind == PREVOTE).map(|(_, _, at, waited)| (*at, *waited));
    match (own, last) {
        (Some(own), Some(last)) => Some(if last.0 > own.0 { last } else { own }),
        (own, last) => own.or(last),
    }
}

fn since(start: Instant, t: Instant) -> i64 {
    match t.checked_duration_since(start) {
        Some(d) => d.as_micros() as i64,
        None => -(start.duration_since(t).as_micros() as i64),
    }
}

/// What the node did, for whoever watches.
#[derive(Default, Debug, Clone)]
pub struct Counts {
    /// Blocks made final by the consensus of this node, and those of them it proposed.
    pub finals: u64,
    pub mine: u64,
    /// Blocks received already final, while catching up.
    pub caught_up: u64,
    /// Proposals and votes this node signed and sent (what it sent again is not counted).
    pub proposals: u64,
    pub votes: u64,
    pub tickets: u64,
    /// Peers dropped for a message that could not come from an honest node.
    pub dropped: u64,
}

/// A fault while handling a message: the peer's, or one that stops the node.
enum Fault {
    Peer(String),
    Stop(String),
}

fn peer_fault<T>(why: impl Into<String>) -> Result<T, Fault> {
    Err(Fault::Peer(why.into()))
}

pub struct Service {
    /// The chain, the queue and the recent blocks, shared with the API.
    pub ledger: Arc<Mutex<Ledger>>,
    me: Validator,
    driver: Driver,
    pub timing: Timing,
    validator: Option<([u8; 32], String)>,
    pub address: Option<Address>,
    /// True once this node may sign: caught up, signing file read.
    pub voting: bool,
    waiting_for: Option<u64>,
    conns: Vec<Conn>,
    /// What each node key last showed as post-quantum key: said in the log when it changes.
    pq_seen: HashMap<[u8; 32], Option<[u8; 32]>>,
    seen: HashSet<Hash>,
    events: Receiver<Event>,
    to_events: SyncSender<Event>,
    shared: Arc<Shared>,
    clock: Instant,
    next_tick: f64,
    sync_until: f64,
    sync_at: Option<f64>,
    mine: bool,
    miner: Option<Miner>,
    solution: Option<(Job, Vec<u8>)>,
    signing_blocked: bool,
    pub counts: Counts,
    measure: Option<std::fs::File>,
    probe: Probe,
    log: Box<dyn FnMut(String)>,
}

macro_rules! node {
    ($self:ident, $ledger:ident, $now:expr) => {
        &mut Node { chain: &mut $ledger.chain, mempool: &mut $ledger.mempool, me: &mut $self.me, now: $now, wall_ms: wall_ms() }
    };
}

impl Service {
    pub fn start(options: Options, log: Box<dyn FnMut(String)>) -> Result<Self, String> {
        let chain = Chain::with_rules(&options.genesis, options.rules)?;
        if options.validator.is_some() {
            // Step 5c: a Rust node votes on test networks only. A vote signed for the
            // number of a real network is a vote on that network, whatever the genesis.
            if NETWORK_NUMBERS.iter().any(|(genesis, _)| *genesis == chain.genesis_hash) {
                return Err("ce nœud ne vote pas sur un réseau réel (le mainnet) : il n'y vote à aucune étape de cet essai".into());
            }
            if reserved_number(chain.params.chain_id) {
                return Err(format!(
                    "ce réseau porte le numéro {} d'un réseau réel : ce qui y est signé vaut aussi là-bas, ce nœud n'y vote pas",
                    chain.params.chain_id
                ));
            }
        }
        let timing = options.timing.unwrap_or(Timing { block_interval: chain.params.block_time_ms as f64 / 1000.0, ..Timing::default() });
        let node_id = crate::noise::public_bytes(&options.node_key);
        let mut prologue = b"regam/p2p/1".to_vec();
        prologue.extend_from_slice(&chain.genesis_hash);
        let shared = Arc::new(Shared {
            chain_id: chain.params.chain_id,
            genesis_hash: chain.genesis_hash,
            height: AtomicU64::new(0),
            next_id: AtomicU64::new(1),
            inbound: AtomicUsize::new(0),
            stop: AtomicBool::new(false),
            out_wait: [AtomicU64::new(0), AtomicU64::new(0), AtomicU64::new(0)],
            started: Instant::now(),
            refused: [AtomicU64::new(0), AtomicU64::new(0), AtomicU64::new(0), AtomicU64::new(0)],
        });
        let measure = match &options.measure {
            Some(path) => {
                use std::io::Write as _;
                let mut file = std::fs::OpenOptions::new().create(true).append(true).open(path).map_err(|e| format!("{path} : {e}"))?;
                if file.metadata().map(|m| m.len() == 0).unwrap_or(false) {
                    writeln!(file, "{MEASURE_COLUMNS}").map_err(|e| format!("{path} : {e}"))?;
                }
                Some(file)
            }
            None => None,
        };
        let first = chain.height() + 1;
        let (to_events, events) = sync_channel(EVENTS);
        // until it has caught up, the node follows: no key, no signing file
        let me = Validator::with_signer(None, None, &chain)?;
        let address = options.validator.as_ref().map(|(seed, _)| KeyPair::from_seed(seed).address);
        let mut ledger = Ledger::new(chain, node_id);
        let mut driver = Driver::new(timing);
        let mut me = me;
        driver.start(&mut Node { chain: &mut ledger.chain, mempool: &mut ledger.mempool, me: &mut me, now: 0.0, wall_ms: wall_ms() });
        for (addr, expected) in options.peers {
            let (key, prologue, shared, to_events) = (options.node_key.clone(), prologue.clone(), shared.clone(), to_events.clone());
            let pq = options.pq.clone();
            std::thread::spawn(move || {
                let mut said = None;
                while !shared.stop.load(Ordering::Relaxed) {
                    let link = Link::connect(&addr, key.clone(), &prologue, expected, &pq);
                    for note in pq.notes() {
                        let _ = to_events.send(Event::Note(note));
                    }
                    match link {
                        Ok(link) => session(link, addr.clone(), &shared, &to_events),
                        // A peer refused for its post-quantum key is said once, not at every call.
                        Err(crate::wire::NetError::Pq(why)) if said.as_ref() != Some(&why) => {
                            let _ = to_events.send(Event::Note(format!("pair {addr} refusé : {why}")));
                            said = Some(why);
                        }
                        Err(_) => {}
                    }
                    std::thread::sleep(REDIAL);
                }
            });
        }
        if let Some(listener) = options.listener {
            let (key, prologue, shared, to_events) = (options.node_key.clone(), prologue.clone(), shared.clone(), to_events.clone());
            let pq = options.pq.clone();
            std::thread::spawn(move || {
                for stream in listener.incoming().flatten() {
                    if shared.stop.load(Ordering::Relaxed) {
                        break;
                    }
                    if shared.inbound.load(Ordering::Relaxed) >= MAX_INBOUND {
                        continue; // dropped: closed at once
                    }
                    let label = stream.peer_addr().map(|a| a.to_string()).unwrap_or_default();
                    let (key, prologue, shared, to_events) = (key.clone(), prologue.clone(), shared.clone(), to_events.clone());
                    let pq = pq.clone();
                    shared.inbound.fetch_add(1, Ordering::Relaxed);
                    std::thread::spawn(move || {
                        let link = Link::accept(stream, key, &prologue, &pq);
                        for note in pq.notes() {
                            let _ = to_events.send(Event::Note(note));
                        }
                        match link {
                            Ok(link) => session(link, label, &shared, &to_events),
                            // Said at most once every ten minutes for each reason: a caller
                            // that comes back for ever does not fill the log.
                            Err(crate::wire::NetError::Pq(why)) => {
                                let slot = match why {
                                    crate::pqauth::Refusal::BadProof(_) => 0,
                                    crate::pqauth::Refusal::NoProof => 1,
                                    crate::pqauth::Refusal::Withdrawn => 2,
                                    crate::pqauth::Refusal::OtherKey => 3,
                                };
                                let now = shared.started.elapsed().as_secs() + 600;
                                let last = shared.refused[slot].swap(now, Ordering::Relaxed);
                                if now - last >= 600 {
                                    let _ = to_events.send(Event::Note(format!("pair {label} (entrant) refusé : {why}")));
                                } else {
                                    shared.refused[slot].store(last, Ordering::Relaxed);
                                }
                            }
                            Err(_) => {}
                        }
                        shared.inbound.fetch_sub(1, Ordering::Relaxed);
                    });
                }
            });
        }
        Ok(Self {
            ledger: Arc::new(Mutex::new(ledger)),
            me,
            driver,
            timing,
            validator: options.validator,
            address,
            voting: false,
            waiting_for: None,
            conns: Vec::new(),
            pq_seen: HashMap::new(),
            seen: HashSet::new(),
            events,
            to_events,
            shared,
            clock: Instant::now(),
            next_tick: timing.gossip,
            sync_until: 0.0,
            sync_at: None,
            mine: options.mine,
            miner: None,
            solution: None,
            signing_blocked: false,
            counts: Counts::default(),
            measure,
            probe: Probe::at(first),
            log,
        })
    }

    fn now(&self) -> f64 {
        self.clock.elapsed().as_secs_f64()
    }

    pub fn peers(&self) -> usize {
        let mut remotes: Vec<&[u8; 32]> = self.conns.iter().map(|c| &c.remote).collect();
        remotes.sort();
        remotes.dedup();
        remotes.len()
    }

    /// Tell every thread to stop and hang up on every peer.
    pub fn stop(&mut self) {
        self.shared.stop.store(true, Ordering::Relaxed);
        self.driver.stop();
        if let Some(miner) = &self.miner {
            miner.stop.store(true, Ordering::Relaxed);
        }
        for conn in self.conns.drain(..) {
            let _ = conn.hang_up.shutdown(std::net::Shutdown::Both);
        }
    }

    /// Ring the delays that are over, do what is due, then wait at most
    /// `max_wait` for one thing from the network and handle it. An error stops
    /// the node: its signing file cannot be read.
    pub fn step(&mut self, max_wait: Duration) -> Result<(), String> {
        let shared_ledger = self.ledger.clone();
        let wait = {
            let mut guard = shared_ledger.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
            let ledger = &mut *guard;
            let now = self.now();
            while self.driver.ring(node!(self, ledger, now)).is_some() {
                self.flush(ledger, true);
            }
            // what the API took in since the last turn goes to the peers
            for raw in std::mem::take(&mut ledger.outbox) {
                self.mark(message_key(MSG_TX, &raw));
                self.broadcast(MSG_TX, raw, None);
            }
            if now >= self.next_tick {
                self.tick(ledger, now)?;
            }
            if self.sync_at.is_some_and(|at| now >= at) {
                self.sync_at = None;
                self.sync_if_behind(ledger, now);
            }
            let mut until = self.next_tick;
            for at in [self.driver.next_alarm(), self.sync_at].into_iter().flatten() {
                until = until.min(at);
            }
            Duration::from_secs_f64((until - self.now()).clamp(0.0, max_wait.as_secs_f64()))
        };
        // the API may read the ledger while this node waits
        let event = match self.events.recv_timeout(wait) {
            Ok(event) => event,
            Err(RecvTimeoutError::Timeout) => return Ok(()),
            Err(RecvTimeoutError::Disconnected) => return Err("plus aucun fil d'écoute".into()),
        };
        let mut guard = shared_ledger.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
        self.handle(&mut guard, event)
    }

    fn handle(&mut self, ledger: &mut Ledger, event: Event) -> Result<(), String> {
        let now = self.now();
        match event {
            Event::Note(text) => (self.log)(text),
            Event::Up { id, remote, pq, height, out, hang_up, label } => {
                (self.log)(format!("pair {label} cle {} hauteur {height}", hex::encode(remote)));
                // Said when it is new for that node key, not at every connection.
                if self.pq_seen.len() >= 4_096 {
                    self.pq_seen.clear();
                }
                if self.pq_seen.insert(remote, pq) != Some(pq) {
                    (self.log)(match pq {
                        Some(pq) => format!("pair {label} cle post-quantique prouvee {}", hex::encode(pq)),
                        None => format!("pair {label} sans preuve post-quantique"),
                    });
                }
                self.conns.push(Conn { id, remote, height, out, hang_up, label });
                self.sync_if_behind(ledger, now);
                self.maybe_vote(ledger, now)?;
            }
            Event::Down { id, why } => {
                if let Some(at) = self.conns.iter().position(|c| c.id == id) {
                    let conn = self.conns.remove(at);
                    let _ = conn.hang_up.shutdown(std::net::Shutdown::Both);
                    (self.log)(format!("pair {} perdu : {why}", conn.label));
                }
            }
            Event::Frame { id, mtype, payload, at } => {
                if !self.conns.iter().any(|c| c.id == id) {
                    return Ok(()); // from a peer already dropped
                }
                if self.measure.is_some() && (mtype == MSG_VOTE || mtype == MSG_PROPOSAL) {
                    let waited = at.elapsed().as_micros() as u64;
                    let w = &mut self.probe.in_wait;
                    *w = [w[0].max(waited), w[1] + waited, w[2] + 1];
                    self.probe.picked = waited;
                }
                match self.dispatch(ledger, id, mtype, &payload, now, at) {
                    Ok(()) => {}
                    Err(Fault::Stop(why)) => return Err(why),
                    // An honest node sends only what it verified: this peer is cut off.
                    Err(Fault::Peer(why)) => {
                        self.counts.dropped += 1;
                        self.drop_conn(id, &format!("écarté ({why})"));
                    }
                }
            }
            Event::Mined { job, proof } => {
                self.miner = None;
                if let Some(proof) = proof {
                    (self.log)(format!("ticket de minage résolu pour l'époque {}", job.epoch));
                    self.submit_ticket(ledger, &job, &proof);
                    self.solution = Some((job, proof));
                }
            }
        }
        Ok(())
    }

    fn drop_conn(&mut self, id: u64, why: &str) {
        if let Some(at) = self.conns.iter().position(|c| c.id == id) {
            let conn = self.conns.remove(at);
            let _ = conn.hang_up.shutdown(std::net::Shutdown::Both);
            (self.log)(format!("pair {} {why}", conn.label));
        }
    }

    // ------------------------------------------------------------------ sending
    fn mark(&mut self, key: Hash) {
        if self.seen.len() > SEEN_MAX {
            self.seen.clear();
        }
        self.seen.insert(key);
    }

    fn send_to(&mut self, id: u64, mtype: u8, payload: Vec<u8>) {
        let full = match self.conns.iter().find(|c| c.id == id) {
            Some(conn) => matches!(conn.out.try_send((mtype, Arc::new(payload), Instant::now())), Err(TrySendError::Full(_))),
            None => false,
        };
        if full {
            self.drop_conn(id, "écarté (trop de messages en attente pour lui)");
        }
    }

    /// To every peer, once each, but the one the message came from.
    fn broadcast(&mut self, mtype: u8, payload: Vec<u8>, except: Option<u64>) {
        let skip = except.and_then(|id| self.conns.iter().find(|c| c.id == id)).map(|c| c.remote);
        let (payload, handed) = (Arc::new(payload), Instant::now());
        let (mut told, mut full) = (Vec::new(), Vec::new());
        for conn in &self.conns {
            if Some(conn.remote) == skip || told.contains(&conn.remote) {
                continue;
            }
            told.push(conn.remote);
            if let Err(TrySendError::Full(_)) = conn.out.try_send((mtype, payload.clone(), handed)) {
                full.push(conn.id);
            }
        }
        for id in full {
            self.drop_conn(id, "écarté (trop de messages en attente pour lui)");
        }
    }

    fn broadcast_status(&mut self, ledger: &Ledger) {
        self.broadcast(MSG_STATUS, ledger.chain.height().to_be_bytes().to_vec(), None);
    }

    /// Send what the driver wants sent, and note the blocks it made final.
    /// `fresh`: these are new proposals and votes, not ones sent again.
    fn flush(&mut self, ledger: &mut Ledger, fresh: bool) {
        for out in std::mem::take(&mut self.driver.out) {
            match out {
                Out::Proposal(raw) => {
                    self.counts.proposals += fresh as u64;
                    self.mark(message_key(MSG_PROPOSAL, &raw));
                    self.broadcast(MSG_PROPOSAL, raw, None);
                    if fresh && self.measure.is_some() && self.probe.start.is_none() {
                        (self.probe.start, self.probe.mine) = (Some(Instant::now()), true);
                    }
                }
                Out::Vote(raw) => {
                    self.counts.votes += fresh as u64;
                    self.mark(message_key(MSG_VOTE, &raw));
                    if fresh && self.measure.is_some() {
                        self.note_sent(&raw);
                    }
                    self.broadcast(MSG_VOTE, raw, None);
                }
                Out::Final(block, commit) => {
                    self.note_final(&block, &commit);
                    let (mine, peers) = (self.address == Some(block.header.proposer), self.peers());
                    self.counts.finals += 1;
                    self.counts.mine += mine as u64;
                    (self.log)(format!(
                        "bloc {} {} final tour={} tx={} signatures={} pairs={}{}",
                        block.header.height,
                        &hex::encode(block.hash())[..16],
                        commit.round,
                        block.txs.len(),
                        commit.votes.len(),
                        peers,
                        if mine { " proposé par ce nœud" } else { "" }
                    ));
                    ledger.keep(block, commit);
                    self.shared.height.store(ledger.chain.height(), Ordering::Relaxed);
                    self.broadcast_status(ledger);
                }
            }
        }
    }

    // ------------------------------------------------------------------ measure
    /// A vote of this node is about to leave: when, after how long on disk, and how
    /// many of the same votes of the others were already here.
    fn note_sent(&mut self, raw: &[u8]) {
        let Ok(vote) = Vote::read(&mut Reader::new(raw)) else { return };
        let slot = match vote.kind {
            PREVOTE => 0,
            PRECOMMIT => 1,
            _ => return,
        };
        let probe = &mut self.probe;
        if vote.height != probe.height || probe.sent[slot].is_some() {
            return;
        }
        let disk = DISK_NANOS.load(Ordering::Relaxed).saturating_sub(probe.disk) / 1000;
        let here = probe.heard.iter().filter(|(kind, ..)| *kind == vote.kind).count();
        if slot == 1 {
            probe.trigger = waited_for(probe.sent[0].map(|(at, _, _)| at), &probe.heard);
        }
        probe.sent[slot] = Some((Instant::now(), disk, here));
    }

    /// A block is final: one line for it in the file of `--mesure`, and the next block
    /// starts. A block of which nothing was noted (final before this node saw its
    /// proposal) has its line too, with empty times.
    fn note_final(&mut self, block: &Block, commit: &Commit) {
        let Some(file) = self.measure.as_mut() else { return };
        let mut probe = std::mem::replace(&mut self.probe, Probe::at(block.header.height + 1));
        let out_wait = [0, 1, 2].map(|i| self.shared.out_wait[i].swap(0, Ordering::Relaxed));
        if probe.height != block.header.height {
            probe = Probe::default(); // what was noted of another block says nothing of this one
        }
        let start = probe.start;
        let when = |at: Instant| start.map_or(String::new(), |s| since(s, at).to_string());
        let cell = |sent: Option<(Instant, u64, usize)>, before: u64| match sent {
            Some((at, disk, here)) => format!("{}\t{}\t{}", when(at), disk.saturating_sub(before), here),
            None => "\t\t".into(),
        };
        let heard = |kind: u8| {
            let Some(start) = start else { return String::new() };
            let mut times: Vec<i64> = probe.heard.iter().filter(|(k, ..)| *k == kind).map(|(_, _, at, _)| since(start, *at)).collect();
            times.sort_unstable();
            times.iter().map(|t| t.to_string()).collect::<Vec<_>>().join(",")
        };
        let line = format!(
            "{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\n",
            block.header.height,
            commit.round,
            probe.mine as u8,
            probe.proposal_wait.map_or(String::new(), |w| w.to_string()),
            cell(probe.sent[0], 0),
            probe.trigger.map_or("\t".to_string(), |(at, waited)| format!("{}\t{}", when(at), waited)),
            cell(probe.sent[1], probe.sent[0].map_or(0, |(_, disk, _)| disk)),
            when(Instant::now()),
            probe.in_wait[0],
            probe.in_wait[1],
            probe.in_wait[2],
            out_wait[0],
            out_wait[1],
            out_wait[2],
            heard(PREVOTE),
            heard(PRECOMMIT),
        );
        use std::io::Write as _;
        let _ = file.write_all(line.as_bytes());
    }

    // ----------------------------------------------------------------- messages
    fn dispatch(&mut self, ledger: &mut Ledger, id: u64, mtype: u8, payload: &[u8], now: f64, at: Instant) -> Result<(), Fault> {
        match mtype {
            MSG_TX | MSG_PROPOSAL | MSG_VOTE => {
                let key = message_key(mtype, payload);
                if self.seen.contains(&key) {
                    return Ok(());
                }
                if mtype == MSG_TX {
                    let Ok(tx) = Transaction::decode(payload) else { return peer_fault("transaction illisible") };
                    if let Err(refused) = ledger.mempool.add(&ledger.chain, tx) {
                        if refused.0 == "invalid signature" {
                            return peer_fault("signature de transaction fausse");
                        }
                        return Ok(());
                    }
                } else if mtype == MSG_VOTE {
                    let mut r = Reader::new(payload);
                    let Ok(vote) = Vote::read(&mut r) else { return peer_fault("vote illisible") };
                    if r.end().is_err() {
                        return peer_fault("vote illisible");
                    }
                    if forged_vote(&ledger.chain, &vote) {
                        return peer_fault("signature de vote fausse");
                    }
                    if self.measure.is_some()
                        && vote.height == self.probe.height
                        && Some(vote.validator) != self.address
                        && !self.probe.heard.iter().any(|(kind, who, ..)| *kind == vote.kind && *who == vote.validator)
                    {
                        self.probe.heard.push((vote.kind, vote.validator, at, self.probe.picked));
                    }
                    let pass_on = self.driver.on_vote(node!(self, ledger, now), vote);
                    self.flush(ledger, true);
                    if !pass_on {
                        return Ok(());
                    }
                } else {
                    let Ok(proposal) = Proposal::decode(payload) else { return peer_fault("proposition illisible") };
                    if forged_proposal(&ledger.chain, &proposal) {
                        return peer_fault("signature de proposition fausse");
                    }
                    if self.measure.is_some() && proposal.height == self.probe.height && self.probe.start.is_none() {
                        (self.probe.start, self.probe.proposal_wait) = (Some(at), Some(self.probe.picked));
                    }
                    let pass_on = self.driver.on_proposal(node!(self, ledger, now), proposal);
                    self.flush(ledger, true);
                    if !pass_on {
                        return Ok(());
                    }
                }
                // new and valid: it goes on to the others
                self.mark(key);
                self.broadcast(mtype, payload.to_vec(), Some(id));
            }
            MSG_STATUS => {
                let mut r = Reader::new(payload);
                let (Ok(height), Ok(())) = (r.u64(), r.end()) else { return peer_fault("hauteur illisible") };
                if let Some(conn) = self.conns.iter_mut().find(|c| c.id == id) {
                    conn.height = height;
                }
                if height > ledger.chain.height() {
                    // give this node's own consensus a moment to make the block final
                    let at = now + (self.timing.block_interval + 0.1).min(0.5);
                    self.sync_at = Some(self.sync_at.map_or(at, |t| t.min(at)));
                }
            }
            MSG_GET_BLOCKS => {
                let mut r = Reader::new(payload);
                let (Ok(start), Ok(count), Ok(())) = (r.u64(), r.u32(), r.end()) else { return peer_fault("demande de blocs illisible") };
                let answer = blocks_from(ledger, start, count.min(SYNC_BATCH));
                self.send_to(id, MSG_BLOCKS, answer);
            }
            MSG_BLOCKS => self.on_blocks(ledger, payload, now)?,
            // this node gives no address: it knows only those it was told to call
            MSG_GET_PEERS => self.send_to(id, MSG_PEERS, 0u32.to_be_bytes().to_vec()),
            _ => {}
        }
        Ok(())
    }

    // --------------------------------------------------------------- catching up
    fn sync_if_behind(&mut self, ledger: &Ledger, now: f64) {
        if now < self.sync_until {
            return;
        }
        let height = ledger.chain.height();
        let Some(best) = self.conns.iter().filter(|c| c.height > height).max_by_key(|c| c.height).map(|c| c.id) else { return };
        self.sync_until = now + ASK_AGAIN;
        self.send_to(best, MSG_GET_BLOCKS, get_blocks_payload(height + 1, SYNC_BATCH));
    }

    fn on_blocks(&mut self, ledger: &mut Ledger, payload: &[u8], now: f64) -> Result<(), Fault> {
        let Ok(blocks) = read_blocks(payload) else { return peer_fault("blocs illisibles") };
        let mut applied = 0;
        self.sync_until = 0.0;
        for pair in blocks {
            let height = pair.0.header.height;
            if height != ledger.chain.height() + 1 {
                continue; // already known, or not the next one
            }
            // the finality certificate is verified first (Chain::commit_block)
            let one = [pair];
            let (taken, refused) = self.driver.on_blocks(node!(self, ledger, now), &one);
            self.flush(ledger, true);
            if let Some(why) = refused {
                return peer_fault(format!("bloc {height} refusé : {why}"));
            }
            if taken == 1 {
                let [(block, commit)] = one;
                ledger.keep(block, commit);
                applied += 1;
            }
        }
        if applied > 0 {
            self.probe = Probe::at(ledger.chain.height() + 1);
            self.counts.caught_up += applied;
            self.shared.height.store(ledger.chain.height(), Ordering::Relaxed);
            self.broadcast_status(ledger);
            (self.log)(format!("rattrapage jusqu'au bloc {} (+{applied})", ledger.chain.height()));
            self.sync_if_behind(ledger, now);
            self.maybe_vote(ledger, now).map_err(Fault::Stop)?;
        }
        Ok(())
    }

    // ------------------------------------------------------------- every period
    fn tick(&mut self, ledger: &mut Ledger, now: f64) -> Result<(), String> {
        let t = self.timing;
        self.next_tick = now + t.gossip;
        self.broadcast_status(ledger);
        self.driver.retry(node!(self, ledger, now)); // a vote the disk refused to record: ask for it again
        self.flush(ledger, true);
        if now - self.driver.last_commit > t.block_interval + t.gossip {
            self.driver.regossip(); // no block for a while: heal lost messages
            self.flush(ledger, false);
        }
        self.sync_if_behind(ledger, now);
        self.maybe_vote(ledger, now)?;
        self.maybe_mine(ledger);
        // said once when the signing state cannot be written (the validator signs
        // nothing meanwhile), and once when the disk takes it again
        let blocked = self.me.storage_error.is_some();
        if blocked != self.signing_blocked {
            self.signing_blocked = blocked;
            (self.log)(match &self.me.storage_error {
                Some(error) => format!(
                    "ALERTE : l'état de signature ne s'écrit pas sur le disque ({error}) ; ce validateur ne signe plus rien tant que l'écriture échoue"
                ),
                None => "l'état de signature s'écrit de nouveau sur le disque : ce validateur signe à nouveau".into(),
            });
        }
        Ok(())
    }

    /// Start signing, once this node holds a key, has a peer, is behind none of
    /// its peers, and its chain has reached everything its signing file mentions.
    fn maybe_vote(&mut self, ledger: &mut Ledger, now: f64) -> Result<(), String> {
        let Some((seed, path)) = &self.validator else { return Ok(()) };
        if self.voting || self.conns.is_empty() {
            return Ok(());
        }
        let height = ledger.chain.height();
        if self.conns.iter().any(|c| c.height > height) {
            return Ok(());
        }
        if let Some(top) = signed_up_to(path)? {
            if top > height + 1 {
                if self.waiting_for != Some(top) {
                    self.waiting_for = Some(top);
                    (self.log)(format!(
                        "le fichier de signature va jusqu'au bloc {top} et la chaîne n'en est qu'au bloc {height} : ce validateur ne vote pas tant qu'elle n'y est pas"
                    ));
                }
                return Ok(());
            }
        }
        self.me = Validator::with_signer(Some(Box::new(KeyPair::from_seed(seed))), Some(path.clone()), &ledger.chain)?;
        self.voting = true;
        self.probe = Probe::at(height + 1);
        // the block in progress starts again, with a validator that can sign
        self.driver.stop();
        self.driver.start(node!(self, ledger, now));
        self.flush(ledger, true);
        (self.log)(format!("vote actif à partir du bloc {}", height + 1));
        Ok(())
    }

    // -------------------------------------------------------------- light mining
    fn mining_job(&self, ledger: &Ledger) -> Option<Job> {
        let address = self.address?;
        if !self.mine || !self.voting {
            return None;
        }
        let chain = &ledger.chain;
        let (epoch, seed) = chain.mining_info();
        let account = chain.state.get(&address)?;
        if account.jailed || account.stake < chain.params.min_deposit || account.ticket_epoch == Some(epoch) {
            return None;
        }
        if ledger.mempool.has_ticket(&address) {
            return None;
        }
        Some(Job { epoch, seed, version: chain.puzzle_version(), onion: exec::onion_of(&chain.state, &address) })
    }

    /// Once per epoch, solve the puzzle in another thread and send the ticket.
    fn maybe_mine(&mut self, ledger: &mut Ledger) {
        let job = self.mining_job(ledger);
        if let Some(miner) = &self.miner {
            if job.as_ref() != Some(&miner.job) {
                miner.stop.store(true, Ordering::Relaxed); // the epoch changed, or the ticket is no longer needed
            }
            return;
        }
        let Some(job) = job else { return };
        if let Some((solved, proof)) = self.solution.clone() {
            if solved == job {
                self.submit_ticket(ledger, &job, &proof); // solved, but not accepted yet
                return;
            }
        }
        let Some((seed, _)) = self.validator.clone() else { return };
        let stop = Arc::new(AtomicBool::new(false));
        self.miner = Some(Miner { job: job.clone(), stop: stop.clone() });
        let (params, events) = (ledger.chain.params.clone(), self.to_events.clone());
        std::thread::spawn(move || {
            let key = KeyPair::from_seed(&seed);
            let proof = if job.version < 2 {
                polw::solve(&params, &job.seed, &key.public, 0, &stop).map(|nonce| nonce.to_vec())
            } else {
                polw::solve2_until(params.puzzle_log_n, &job.seed, &key.address, 0, &stop).map(|mut proof| {
                    proof.extend_from_slice(&beacon::part(&seed, job.onion.as_ref(), job.epoch));
                    proof
                })
            };
            let _ = events.send(Event::Mined { job, proof });
        });
    }

    fn submit_ticket(&mut self, ledger: &mut Ledger, job: &Job, proof: &[u8]) {
        if self.mining_job(ledger).as_ref() != Some(job) {
            return;
        }
        let Some((seed, _)) = &self.validator else { return };
        let key = KeyPair::from_seed(seed);
        let p = &ledger.chain.params;
        // a node votes when drawn, so its ticket stands for the committee
        let nonce = ledger.mempool.pending_nonce(&ledger.chain, &key.address);
        let tx = Transaction::ticket(&key, job.epoch, proof, nonce, p.base_fee * p.max_fee_multiplier, p.chain_id, true);
        let raw = tx.encode();
        // refused, for instance no coins yet for the fee: tried again at the next period
        if ledger.mempool.add(&ledger.chain, tx).is_ok() {
            self.counts.tickets += 1;
            self.mark(message_key(MSG_TX, &raw));
            self.broadcast(MSG_TX, raw, None);
        }
    }
}

/// The blocks asked for, each with its certificate, as far as this node has them.
fn blocks_from(ledger: &Ledger, start: u64, count: u32) -> Vec<u8> {
    let top = ledger.chain.height();
    let (mut body, mut n, mut size) = (Writer::new(), 0u32, 0usize);
    for height in start..start.saturating_add(count as u64).min(top.saturating_add(1)) {
        if height < 1 {
            break;
        }
        let Some(kept) = ledger.blocks.get(&height) else { break };
        let (raw_block, raw_commit) = (kept.block.encode(), kept.commit.encode());
        body.var(&raw_block).var(&raw_commit);
        n += 1;
        size += raw_block.len() + raw_commit.len();
        if size > SYNC_BYTES {
            break;
        }
    }
    let mut w = Writer::new();
    w.u32(n).raw(&body.done());
    w.done()
}

// Checking a post-quantum signature costs time: a peer that sends signatures that
// cannot be valid is cut off instead of being allowed to make the node verify them
// for nothing. Votes and proposals that are merely late or for another round are
// never punished: only a signature that fails under the very key of its author.
fn known_pubkey<'c>(chain: &'c Chain, address: &Address) -> Option<&'c Vec<u8>> {
    chain.pubkeys.get(address).or_else(|| chain.tip_pubkeys.get(address))
}

fn forged_vote(chain: &Chain, vote: &Vote) -> bool {
    known_pubkey(chain, &vote.validator).is_some_and(|public| {
        vote.chain_id == chain.params.chain_id && vote.shard_id == chain.state.shard_id && !crypto::verify(public, &vote.sign_hash(), &vote.signature)
    })
}

fn forged_proposal(chain: &Chain, p: &Proposal) -> bool {
    let Some(public) = known_pubkey(chain, &p.proposer) else { return false };
    if p.height != chain.height() + 1 {
        return false;
    }
    let digest = proposal_hash(chain.params.chain_id, p.height, p.round, &p.block.hash(), p.pol_round);
    !crypto::verify(public, &digest, &p.signature)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// `--mesure` : what a commitment waited for last, and the times before the proposal.
    #[test]
    fn what_a_commitment_waited_for() {
        let t0 = Instant::now();
        let at = |ms: u64| t0 + Duration::from_millis(ms);
        let (a, b, c) = ([1u8; 32], [2u8; 32], [3u8; 32]);
        // nothing heard, nothing sent: nothing to say
        assert_eq!(waited_for(None, &[]), None);
        // its own vote alone: it waited for nothing else
        assert_eq!(waited_for(Some(at(5)), &[]), Some((at(5), 0)));
        // the votes of the others came after its own: the last one taken, with its wait
        let heard = [(PREVOTE, a, at(6), 40), (PREVOTE, b, at(8), 70), (PRECOMMIT, a, at(9), 90)];
        assert_eq!(waited_for(Some(at(5)), &heard), Some((at(8), 70)));
        // ... also when it was read before one taken earlier (two threads listen): the last taken counts
        let heard = [(PREVOTE, a, at(8), 40), (PREVOTE, b, at(7), 70)];
        assert_eq!(waited_for(Some(at(5)), &heard), Some((at(7), 70)));
        // the votes of the others were all read before its own left: its own vote, no wait
        let heard = [(PREVOTE, a, at(2), 40), (PREVOTE, b, at(3), 70), (PREVOTE, c, at(4), 10)];
        assert_eq!(waited_for(Some(at(5)), &heard), Some((at(5), 0)));
        // no vote of its own (it follows): the last vote of the others
        assert_eq!(waited_for(None, &heard), Some((at(4), 10)));
        // commitments heard are not votes
        assert_eq!(waited_for(None, &[(PRECOMMIT, a, at(2), 40)]), None);
        assert_eq!(since(at(3), at(5)), 2_000);
        assert_eq!(since(at(5), at(3)), -2_000);
    }
}
