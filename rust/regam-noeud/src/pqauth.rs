//! Post-quantum proof of a node's identity, on top of the Noise handshake
//! (regam/pqauth.py).
//!
//! Auteur : Aziz Mernissi
//!
//! The handshake (noise.rs) already keeps the traffic secret from a future quantum
//! computer. What it did not do is prove WHO answers: a node proved its identity
//! with its X25519 key alone. A node now also proves an ML-DSA-65 key bound to that
//! node key, with the signature algorithm the chain uses for transactions and votes.
//! The scheme is hybrid: to pose as a node, both proofs must be forged.
//!
//!   - In the handshake message that carries its X25519 key, a node adds a payload:
//!     version (1 byte, 0x01) | ML-DSA public key (1 + 1952 bytes) | signature (3309 bytes).
//!     The signature covers the hash of everything exchanged so far in THIS
//!     handshake, the signer's role and its X25519 key.
//!   - A node remembers which ML-DSA key each node key came with (its fingerprint),
//!     in pq_pins.json: the pins the operator fixed and the pins the node learned.
//!     The file is the reference: the node looks at it again at every connection.
//!   - An INVALID proof (wrong size, a key that does not decode, a signature that
//!     does not verify) fails the handshake in every mode. A node of an older version
//!     sends NO proof. What a node does with a peer that sends none, or proves ANOTHER
//!     key than the one kept, is its mode (`decide`, the same table as in Python):
//!     learn accepts both with a note, refuses nobody, and so protects nothing; pinned
//!     refuses both when a fingerprint is kept for that node key (nothing kept:
//!     accepted); required refuses a peer without proof, and one with another key.
//!
//! Every byte here is the same as in the Python node: a proof made by one is
//! checked by the other (tests/test_rust_reseau.py).

use std::collections::{HashMap, HashSet};
use std::io::{Read as _, Write as _};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use regam_core::crypto::{h, verify, KeyPair, PUB_LEN, SIG_LEN};

pub const PROOF_VERSION: u8 = 1;
pub const PROOF_LEN: usize = 1 + PUB_LEN + SIG_LEN;
/// Learned pins of ordinary peers; configured peers are not counted.
pub const MAX_LEARNED: usize = 4_096;
/// The format of pq_pins.json.
pub const PINS_VERSION: u64 = 2;
/// No file of a node's folder read here is larger.
const MAX_FILE: u64 = 4 * 1024 * 1024;
/// Seconds between two attempts to write what could not be written.
const RETRY: Duration = Duration::from_secs(30);
const TAG_PROOF: &[u8] = b"regam/p2p/pq1";
const TAG_ID: &[u8] = b"regam/p2p/pqid";

pub type NodeKey = [u8; 32];
pub type Fingerprint = [u8; 32];

/// What to do with a peer that shows no proof.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Mode {
    Learn,
    Pinned,
    Required,
}

impl Mode {
    pub fn parse(text: &str) -> Option<Self> {
        match text {
            "learn" => Some(Mode::Learn),
            "pinned" => Some(Mode::Pinned),
            "required" => Some(Mode::Required),
            _ => None,
        }
    }

    pub fn name(self) -> &'static str {
        match self {
            Mode::Learn => "learn",
            Mode::Pinned => "pinned",
            Mode::Required => "required",
        }
    }
}

/// Why a peer that proved its X25519 node key is still not admitted.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Refusal {
    /// It sent something that is not a valid proof: never taken for "no proof".
    BadProof(&'static str),
    /// It proves no post-quantum key and this node requires one.
    NoProof,
    /// It no longer proves the key it proved before, and this node holds it to it.
    Withdrawn,
    /// It proves another key than the one remembered for it.
    OtherKey,
}

impl std::fmt::Display for Refusal {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Refusal::BadProof(why) => write!(f, "preuve post-quantique refusée : {why}"),
            Refusal::NoProof => f.write_str("le pair ne prouve aucune clé post-quantique (pq : required)"),
            Refusal::Withdrawn => f.write_str("le pair ne prouve plus la clé post-quantique qu'il prouvait avant (pq : pinned)"),
            Refusal::OtherKey => f.write_str("le pair prouve une autre clé post-quantique que celle retenue pour lui"),
        }
    }
}

/// The 32 bytes a node is remembered by.
pub fn fingerprint(public: &[u8]) -> Fingerprint {
    h(TAG_ID, &[public])
}

/// What a proof signs: the signer's role, the hash of the handshake so far, and the
/// X25519 node key the proof vouches for.
pub fn signed(initiator: bool, transcript: &[u8], node_key: &NodeKey) -> [u8; 32] {
    h(TAG_PROOF, &[&[initiator as u8], transcript, node_key])
}

/// `initiator`: the role of the node that signs. `node_key`: its X25519 public key.
pub fn make_proof(key: &KeyPair, initiator: bool, transcript: &[u8], node_key: &NodeKey) -> Vec<u8> {
    let mut out = Vec::with_capacity(PROOF_LEN);
    out.push(PROOF_VERSION);
    out.extend_from_slice(&key.public);
    out.extend_from_slice(&key.sign(&signed(initiator, transcript, node_key)));
    out
}

/// The ML-DSA public key `payload` proves, for the peer whose role is `initiator`
/// and whose X25519 key is `node_key`. None when the peer sent no payload at all (an
/// older node). A payload that is not a valid proof is an error.
pub fn check_proof(payload: &[u8], initiator: bool, transcript: &[u8], node_key: &NodeKey) -> Result<Option<Vec<u8>>, Refusal> {
    if payload.is_empty() {
        return Ok(None);
    }
    if payload.len() != PROOF_LEN || payload[0] != PROOF_VERSION {
        return Err(Refusal::BadProof("malformed post-quantum proof"));
    }
    let (public, signature) = payload[1..].split_at(PUB_LEN);
    if !verify(public, &signed(initiator, transcript, node_key), signature) {
        return Err(Refusal::BadProof("invalid post-quantum proof"));
    }
    Ok(Some(public.to_vec()))
}

fn unhex32(text: &str) -> Option<[u8; 32]> {
    let raw = hex::decode(text).ok()?;
    raw.try_into().ok()
}

/// What a node decides of a peer, once its proof, if any, has been verified.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Verdict {
    Accept,
    /// Accepted, with a line in the log: it no longer proves the key it proved before.
    AcceptWarn,
    /// Accepted in `learn`, with a line in the log: it proves another key than the one
    /// kept, which stays the one kept.
    AcceptOtherKey,
    RefuseNoProof,
    RefuseWithdrawn,
    RefuseOtherKey,
}

impl Verdict {
    /// The names of regam/pqauth.py, for the vectors both implementations read.
    pub fn name(self) -> &'static str {
        match self {
            Verdict::Accept => "accept",
            Verdict::AcceptWarn => "accept-warn",
            Verdict::AcceptOtherKey => "accept-other-key",
            Verdict::RefuseNoProof => "refuse-no-proof",
            Verdict::RefuseWithdrawn => "refuse-withdrawn",
            Verdict::RefuseOtherKey => "refuse-other-key",
        }
    }
}

/// The one rule both implementations apply (regam/pqauth.py: `decide`). `pinned`: the
/// fingerprint kept for that node key, if any; `proved`: the fingerprint of the key it
/// has just proved, None if it sent no proof.
pub fn decide(mode: Mode, pinned: Option<&Fingerprint>, proved: Option<&Fingerprint>) -> Verdict {
    match (proved, pinned, mode) {
        // `learn` refuses nobody: it accepts a peer with no proof at all, so refusing one
        // that proves another key would stop no attacker and could only cut off an honest
        // node that lost its key file.
        (Some(found), Some(pin), Mode::Learn) if found != pin => Verdict::AcceptOtherKey,
        (Some(found), Some(pin), _) if found != pin => Verdict::RefuseOtherKey,
        (Some(_), _, _) => Verdict::Accept,
        (None, _, Mode::Required) => Verdict::RefuseNoProof,
        (None, None, _) => Verdict::Accept,
        (None, Some(_), Mode::Pinned) => Verdict::RefuseWithdrawn,
        (None, Some(_), Mode::Learn) => Verdict::AcceptWarn,
    }
}

type Table = HashMap<NodeKey, Fingerprint>;

fn table_of(value: Option<&serde_json::Value>, what: &str) -> Result<Table, String> {
    let mut table = Table::new();
    let Some(value) = value else { return Ok(table) };
    for (node_key, pin) in value.as_object().ok_or(format!("{what} : une table est attendue"))? {
        let pin = pin.as_str().and_then(unhex32);
        match (unhex32(node_key), pin) {
            (Some(node_key), Some(pin)) => table.insert(node_key, pin),
            _ => return Err(format!("{what} : une clé de nœud et une empreinte font 32 octets chacune, en hexadécimal")),
        };
    }
    Ok(table)
}

/// (fixed, learned) from the bytes of pq_pins.json. Version 2:
/// {"version": 2, "fixed": {node key: fingerprint}, "learned": {node key: fingerprint}}.
/// The file of version 0.9.4, a bare table of learned pins, is still read. Anything
/// else is an error: an entry that cannot be read is never dropped in silence.
pub fn decode_pins(raw: &[u8]) -> Result<(Table, Table), String> {
    let data: serde_json::Value = serde_json::from_slice(raw).map_err(|e| e.to_string())?;
    let object = data.as_object().ok_or("une table est attendue")?;
    let Some(version) = object.get("version") else {
        return Ok((Table::new(), table_of(Some(&data), "empreintes")?));
    };
    if version.as_u64() != Some(PINS_VERSION) {
        return Err(format!("version {version} inconnue de ce programme (il connaît la {PINS_VERSION})"));
    }
    if let Some(unknown) = object.keys().find(|k| !["version", "fixed", "learned"].contains(&k.as_str())) {
        return Err(format!("champ inconnu : {unknown}"));
    }
    let (fixed, learned) = (table_of(object.get("fixed"), "fixed")?, table_of(object.get("learned"), "learned")?);
    if fixed.keys().any(|k| learned.contains_key(k)) {
        return Err("une clé de nœud est à la fois dans fixed et dans learned".into());
    }
    Ok((fixed, learned))
}

/// The bytes Python writes for the same pins (regam/pqauth.py: `encode_pins`).
pub fn encode_pins(fixed: &Table, learned: &Table) -> Vec<u8> {
    let section = |pins: &Table| {
        let mut entries: Vec<_> = pins.iter().collect();
        entries.sort();
        if entries.is_empty() {
            return "{}".to_string();
        }
        let lines: Vec<String> = entries.iter().map(|(k, v)| format!("  \"{}\": \"{}\"", hex::encode(k), hex::encode(v))).collect();
        format!("{{\n{}\n }}", lines.join(",\n"))
    };
    format!("{{\n \"version\": {PINS_VERSION},\n \"fixed\": {},\n \"learned\": {}\n}}\n", section(fixed), section(learned)).into_bytes()
}

/// The bytes of a file of the node's folder; None if there is no such file. A link, a
/// directory or a huge file is refused: never followed, never read.
fn read_small(path: &str) -> Result<Option<Vec<u8>>, String> {
    let mut options = std::fs::OpenOptions::new();
    options.read(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.custom_flags(libc::O_NOFOLLOW);
    }
    let file = match options.open(path) {
        Ok(file) => file,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(e) => return Err(format!("{path} : lecture refusée ({e}) ; un lien n'est jamais suivi")),
    };
    let info = file.metadata().map_err(|e| format!("{path} : {e}"))?;
    if !info.is_file() {
        return Err(format!("{path} n'est pas un fichier ordinaire"));
    }
    if info.len() > MAX_FILE {
        return Err(format!("{path} est trop gros ({} octets)", info.len()));
    }
    let mut raw = Vec::new();
    file.take(MAX_FILE + 1).read_to_end(&mut raw).map_err(|e| format!("{path} : {e}"))?;
    Ok(Some(raw))
}

fn random_name() -> String {
    let mut raw = [0u8; 8];
    getrandom::fill(&mut raw).expect("the system's random source");
    hex::encode(raw)
}

/// Replace `path` by a file holding `data`, entirely or not at all: written under a
/// name nobody can guess, created by this call alone (never an existing file, never
/// through a link), synced to the disk, then renamed over `path`.
fn write_atomic(path: &str, data: &[u8]) -> Result<(), String> {
    let target = std::path::Path::new(path);
    if let Ok(info) = std::fs::symlink_metadata(target) {
        if !info.file_type().is_file() {
            return Err(format!("{path} n'est pas un fichier ordinaire (un lien ?) : rien n'a été écrit"));
        }
    }
    let folder = target.parent().filter(|p| !p.as_os_str().is_empty()).unwrap_or(std::path::Path::new("."));
    let name = target.file_name().and_then(|n| n.to_str()).unwrap_or("fichier");
    let tmp = folder.join(format!(".{name}.{}.{}.tmp", std::process::id(), random_name()));
    let mut options = std::fs::OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600).custom_flags(libc::O_NOFOLLOW);
    }
    let written = (|| -> std::io::Result<()> {
        let mut file = options.open(&tmp)?;
        file.write_all(data)?;
        file.sync_all()?;
        std::fs::rename(&tmp, target)
    })();
    if let Err(e) = written {
        let _ = std::fs::remove_file(&tmp);
        return Err(format!("{path} : {e}"));
    }
    if let Ok(dir) = std::fs::File::open(folder) {
        let _ = dir.sync_all(); // the rename itself reaches the disk
    }
    Ok(())
}

/// One writer of pq_pins.json at a time, between this node, a Python node's command
/// and anything else: an advisory lock on `<path>.lock`, the file regam/pqauth.py locks.
struct Lock(#[allow(dead_code)] std::fs::File);

impl Lock {
    fn take(path: &str, wait: Duration) -> Result<Self, String> {
        let name = format!("{path}.lock");
        let mut options = std::fs::OpenOptions::new();
        options.read(true).write(true).create(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            options.mode(0o600).custom_flags(libc::O_NOFOLLOW);
        }
        let file = options.open(&name).map_err(|e| format!("{name} : {e}"))?;
        #[cfg(unix)]
        {
            use std::os::unix::io::AsRawFd;
            let deadline = Instant::now() + wait;
            // SAFETY: flock on a descriptor this function owns for the life of the lock.
            while unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } != 0 {
                if Instant::now() >= deadline {
                    return Err(format!("{name} est tenu par un autre programme"));
                }
                std::thread::sleep(Duration::from_millis(10));
            }
        }
        #[cfg(not(unix))]
        let _ = wait;
        Ok(Lock(file)) // released when the file is closed
    }
}

/// Which ML-DSA key (its fingerprint) each node key came with. Three origins, the first
/// that speaks wins: `config` (given by the operator when the node starts: --pq-pair),
/// `fixed` (written by the operator's command in pq_pins.json: `regam pq --fixer`),
/// `learned` (kept by the node at the first connection where a node key showed a proof).
///
/// pq_pins.json is the reference: the node looks at it again at every connection
/// (`refresh`), so what the operator fixes or removes counts at once. Every change is
/// made under a lock, on what the file holds at that moment, and replaces the file
/// entirely or not at all. Same rules, same file as regam/pqauth.py.
#[derive(Default)]
pub struct Pins {
    path: Option<String>,
    config: Table,
    fixed: Table,
    learned: Table,
    /// The node keys the limit of MAX_LEARNED does not apply to: the configured peers.
    pub priority: HashSet<NodeKey>,
    /// Learned, kept in memory, not on the disk yet.
    unsaved: Table,
    stamp: Option<(Option<std::time::SystemTime>, u64, u64)>,
    told: HashSet<&'static str>,
    tried: Option<Instant>,
    /// Lines for the node's log (file that cannot be read or written, and back).
    notes: Vec<String>,
    wait: Duration,
}

impl Pins {
    /// A file that cannot be read stops the node: it must not forget who is who in
    /// silence, the operator decides.
    pub fn new(path: Option<String>, config: Table) -> Result<Self, String> {
        let mut pins = Self { path, config, wait: Duration::from_millis(500), ..Self::default() };
        let (fixed, learned) = pins.read()?;
        (pins.fixed, pins.learned) = (fixed, learned);
        Ok(pins)
    }

    /// How long a change waits for another program to release the file (half a
    /// second for a node, which must not stand still).
    pub fn patient(mut self, wait: Duration) -> Self {
        self.wait = wait;
        self
    }

    /// Pins learned that the disk does not hold yet.
    pub fn waiting(&self) -> usize {
        self.unsaved.len()
    }

    fn stat(&self) -> Option<(Option<std::time::SystemTime>, u64, u64)> {
        let info = std::fs::symlink_metadata(self.path.as_ref()?).ok()?;
        #[cfg(unix)]
        let inode = std::os::unix::fs::MetadataExt::ino(&info);
        #[cfg(not(unix))]
        let inode = 0;
        Some((info.modified().ok(), info.len(), inode))
    }

    /// (fixed, learned) as the file holds them now.
    fn read(&mut self) -> Result<(Table, Table), String> {
        let Some(path) = self.path.clone() else { return Ok((Table::new(), Table::new())) };
        let stamp = self.stat();
        let unreadable = |e: String| format!("{path} est illisible ({e}) : répare ce fichier ou retire-le ; sans lui, le nœud réapprend les clés post-quantiques de ses pairs");
        let pins = match read_small(&path).map_err(unreadable)? {
            Some(raw) => decode_pins(&raw).map_err(unreadable)?,
            None => (Table::new(), Table::new()),
        };
        self.stamp = stamp;
        Ok(pins)
    }

    pub fn get(&self, node_key: &NodeKey) -> Option<Fingerprint> {
        [&self.config, &self.fixed, &self.learned].iter().find_map(|pins| pins.get(node_key)).copied()
    }

    /// "config", "fixed" or "learned": where the pin of `node_key` comes from.
    pub fn origin(&self, node_key: &NodeKey) -> Option<&'static str> {
        [("config", &self.config), ("fixed", &self.fixed), ("learned", &self.learned)].iter().find(|(_, pins)| pins.contains_key(node_key)).map(|(name, _)| *name)
    }

    /// Take what the file holds now, if it changed since it was last read. Called
    /// before the node decides anything about a peer. A file that cannot be read
    /// changes nothing: what the node had in memory stays, and a line says so.
    pub fn refresh(&mut self) {
        if self.path.is_none() {
            return;
        }
        if self.stat() != self.stamp {
            match self.read() {
                Ok((fixed, mut learned)) => {
                    let waiting = std::mem::take(&mut self.unsaved);
                    for (node_key, pin) in waiting {
                        if !fixed.contains_key(&node_key) && !learned.contains_key(&node_key) {
                            learned.insert(node_key, pin);
                            self.unsaved.insert(node_key, pin);
                        } // else: the file knows better
                    }
                    (self.fixed, self.learned) = (fixed, learned);
                    self.fine("lecture");
                }
                Err(e) => self.tell("lecture", format!("{e} Le nœud garde ce qu'il avait en mémoire.")),
            }
        } else {
            self.fine("lecture");
        }
        if !self.unsaved.is_empty() && self.tried.is_none_or(|at| at.elapsed() >= RETRY) {
            self.change(|_, _| true); // only writes what was not written
        }
    }

    /// May `node_key` be learned? Always for a configured peer; for any other, while
    /// fewer than MAX_LEARNED ordinary peers are remembered.
    fn room(&self, node_key: &NodeKey, learned: &Table) -> bool {
        self.priority.contains(node_key) || learned.keys().filter(|k| !self.priority.contains(*k)).count() < MAX_LEARNED
    }

    /// Remember `pin` for a node key that has none. False if it has one (in memory or
    /// in the file, where the operator may just have fixed it) or if there is no room.
    /// When the file cannot be written the pin is kept in memory, a line says so, and
    /// it is written at a later attempt: true all the same.
    pub fn learn(&mut self, node_key: &NodeKey, pin: &Fingerprint) -> bool {
        if self.get(node_key).is_some() || !self.room(node_key, &self.learned) {
            return false;
        }
        if self.path.is_none() {
            self.learned.insert(*node_key, *pin);
            return true;
        }
        let (node_key, pin) = (*node_key, *pin);
        let priority = self.priority.clone();
        let done = self.change(move |fixed, learned| {
            let room = priority.contains(&node_key) || learned.keys().filter(|k| !priority.contains(*k)).count() < MAX_LEARNED;
            if fixed.contains_key(&node_key) || learned.contains_key(&node_key) || !room {
                return false;
            }
            learned.insert(node_key, pin);
            true
        });
        match done {
            Some(done) => done,
            None => {
                // not written: in memory until the next attempt
                self.learned.insert(node_key, pin);
                self.unsaved.insert(node_key, pin);
                true
            }
        }
    }

    /// Under the lock: read the file, apply `edit(fixed, learned)`, write the result
    /// with whatever this node could not write before. What `edit` returned; None when
    /// the file could not be read or written (a line says so, the node goes on).
    fn change(&mut self, edit: impl FnOnce(&mut Table, &mut Table) -> bool) -> Option<bool> {
        self.tried = Some(Instant::now());
        let path = self.path.clone()?;
        let result = (|| -> Result<bool, String> {
            let _lock = Lock::take(&path, self.wait)?;
            let (mut fixed, mut learned) = self.read()?;
            let mut late = false;
            for (node_key, pin) in &self.unsaved {
                if !fixed.contains_key(node_key) && !learned.contains_key(node_key) {
                    learned.insert(*node_key, *pin);
                    late = true;
                }
            }
            let done = edit(&mut fixed, &mut learned);
            if done || late {
                write_atomic(&path, &encode_pins(&fixed, &learned))?;
                self.stamp = self.stat();
            }
            (self.fixed, self.learned) = (fixed, learned);
            self.unsaved.clear();
            Ok(done)
        })();
        match result {
            Ok(done) => {
                self.fine("écriture");
                Some(done)
            }
            Err(e) => {
                self.tell("écriture", format!("{path} : écriture impossible ({e}). Les empreintes apprises restent en mémoire ; le nœud réessaiera."));
                None
            }
        }
    }

    /// One line for the log, once until things are fine again.
    fn tell(&mut self, what: &'static str, text: String) {
        if self.told.insert(what) {
            self.notes.push(text);
        }
    }

    fn fine(&mut self, what: &'static str) {
        if self.told.remove(what) {
            self.notes.push(format!("{} : {what} de nouveau possible", self.path.as_deref().unwrap_or("")));
        }
    }
}

/// The node's ML-DSA key for the network, next to node_key.json (the file of a
/// Python node: node_pq_key.json, readable by its owner only). It signs handshakes
/// only: it holds no coins and casts no vote.
pub fn load_or_create_key(folder: &str) -> Result<KeyPair, String> {
    let path = format!("{folder}/node_pq_key.json");
    // Never replaced by a new key in silence: the other nodes remember this one.
    let unreadable = |e: String| format!("{path} est illisible ({e}) : remets ce fichier depuis ta sauvegarde ; ne le retire que si elle est perdue");
    if let Some(raw) = read_small(&path).map_err(unreadable)? {
        let data: serde_json::Value = serde_json::from_slice(&raw).map_err(|e| unreadable(e.to_string()))?;
        let seed = data["private_key"].as_str().and_then(unhex32).ok_or_else(|| unreadable("pas de clé".into()))?;
        return Ok(KeyPair::from_seed(&seed));
    }
    let key = fresh_key();
    let text = format!(
        "{{\n  \"public_key\": \"{}\",\n  \"fingerprint\": \"{}\",\n  \"private_key\": \"{}\"\n}}",
        hex::encode(&key.1.public),
        hex::encode(fingerprint(&key.1.public)),
        hex::encode(key.0)
    );
    let mut options = std::fs::OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600).custom_flags(libc::O_NOFOLLOW);
    }
    let mut file = options.open(&path).map_err(|e| format!("{path} : {e}"))?;
    file.write_all(text.as_bytes()).and_then(|_| file.sync_all()).map_err(|e| format!("{path} : {e}"))?;
    Ok(key.1)
}

fn fresh_key() -> ([u8; 32], KeyPair) {
    let mut seed = [0u8; 32];
    getrandom::fill(&mut seed).expect("the system's random source");
    (seed, KeyPair::from_seed(&seed))
}

/// What a node needs to prove itself and to judge its peers. One clone per connection.
#[derive(Clone)]
pub struct Auth {
    /// None: the node behaves as one of a version that had no such key (it sends no
    /// proof and reads none); kept for the tests that put old and new nodes together.
    key: Option<Arc<KeyPair>>,
    pub mode: Mode,
    pins: Arc<Mutex<Pins>>,
}

impl Auth {
    pub fn new(key: KeyPair, mode: Mode, pins: Pins) -> Self {
        Self { key: Some(Arc::new(key)), mode, pins: Arc::new(Mutex::new(pins)) }
    }

    /// A key of its own for this run, nothing remembered: a node that only follows.
    pub fn fresh() -> Self {
        Self::new(fresh_key().1, Mode::Learn, Pins::default())
    }

    /// As a node of the version before.
    pub fn none() -> Self {
        Self { key: None, mode: Mode::Learn, pins: Arc::new(Mutex::new(Pins::default())) }
    }

    /// Pins given by the operator when the node starts: they win over the file.
    pub fn fix(&mut self, config: HashMap<NodeKey, Fingerprint>) {
        self.pins.lock().unwrap_or_else(|poisoned| poisoned.into_inner()).config.extend(config);
    }

    /// The configured peers: always remembered, whatever strangers filled.
    pub fn prefer(&self, node_keys: impl IntoIterator<Item = NodeKey>) {
        self.pins.lock().unwrap_or_else(|poisoned| poisoned.into_inner()).priority.extend(node_keys);
    }

    /// The lines waiting for the node's log, taken once.
    pub fn notes(&self) -> Vec<String> {
        std::mem::take(&mut self.pins.lock().unwrap_or_else(|poisoned| poisoned.into_inner()).notes)
    }

    /// Where the pin of `node_key` comes from: "config", "fixed" or "learned".
    pub fn origin_of(&self, node_key: &NodeKey) -> Option<&'static str> {
        self.pins.lock().unwrap_or_else(|poisoned| poisoned.into_inner()).origin(node_key)
    }

    /// The fingerprint of this node's own key.
    pub fn id(&self) -> Option<Fingerprint> {
        self.key.as_ref().map(|k| fingerprint(&k.public))
    }

    pub fn pin_of(&self, node_key: &NodeKey) -> Option<Fingerprint> {
        self.pins.lock().unwrap_or_else(|poisoned| poisoned.into_inner()).get(node_key)
    }

    /// The payload this node sends with its X25519 key.
    pub fn proof(&self, initiator: bool, transcript: &[u8], node_key: &NodeKey) -> Vec<u8> {
        self.key.as_ref().map(|k| make_proof(k, initiator, transcript, node_key)).unwrap_or_default()
    }

    /// May the node that proved the node key `remote` be a peer? `payload`: what it
    /// sent with that key; `initiator`: ITS role; `remember`: this node chose to reach
    /// it (a stranger that connects once is checked, not remembered; a configured peer
    /// always is). Returns the fingerprint it proved, if any. The rule is `decide`,
    /// applied to what pq_pins.json holds at this moment.
    pub fn admit(&self, remote: &NodeKey, payload: &[u8], initiator: bool, transcript: &[u8], remember: bool) -> Result<Option<Fingerprint>, Refusal> {
        if self.key.is_none() {
            return Ok(None);
        }
        let found = check_proof(payload, initiator, transcript, remote)?.map(|public| fingerprint(&public));
        let mut pins = self.pins.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
        pins.refresh(); // what the operator fixed or removed counts now
        let mut pinned = pins.get(remote);
        let mut verdict = decide(self.mode, pinned.as_ref(), found.as_ref());
        if let (Verdict::Accept, Some(found), None) = (verdict, found.as_ref(), pinned) {
            if remember || pins.priority.contains(remote) {
                if pins.learn(remote, found) {
                    pins.notes.push(format!("pair {}… : clé post-quantique retenue (empreinte {})", &hex::encode(remote)[..16], hex::encode(found)));
                } else {
                    // Not learned: the operator fixed one at this very moment (then it
                    // decides), or the list of ordinary peers is full.
                    pinned = pins.get(remote);
                    verdict = decide(self.mode, pinned.as_ref(), Some(found));
                    if pinned.is_none() && pins.told.insert("pleine") {
                        pins.notes.push(format!("la liste des pairs ordinaires est pleine ({MAX_LEARNED}) : la clé post-quantique des suivants n'est pas retenue"));
                    }
                }
            }
        }
        match verdict {
            Verdict::Accept => Ok(found),
            Verdict::AcceptWarn => {
                if pins.told.insert("retirée") {
                    pins.notes.push(format!("pair {}… : attention, il ne prouve plus la clé post-quantique qu'il prouvait avant (une version plus ancienne ?). Accepté : pq vaut learn", &hex::encode(remote)[..16]));
                }
                Ok(None)
            }
            Verdict::AcceptOtherKey => {
                if pins.told.insert("autre") {
                    pins.notes.push(format!(
                        "pair {}… : ATTENTION, il prouve une autre clé post-quantique ({}…) que celle retenue pour lui. Accepté : pq vaut learn, qui ne refuse personne ; en pinned il serait refusé",
                        &hex::encode(remote)[..16],
                        found.as_ref().map(|f| hex::encode(f)[..16].to_string()).unwrap_or_default()
                    ));
                }
                Ok(found)
            }
            Verdict::RefuseNoProof => Err(Refusal::NoProof),
            Verdict::RefuseWithdrawn => Err(Refusal::Withdrawn),
            Verdict::RefuseOtherKey => Err(Refusal::OtherKey),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// What `write_atomic` refuses to replace, and what it leaves behind when it refuses.
    #[cfg(unix)]
    #[test]
    fn une_cible_qui_n_est_pas_un_fichier_n_est_jamais_remplacee() {
        let folder = std::env::temp_dir().join(format!("regam-ecriture-{}-{}", std::process::id(), random_name()));
        std::fs::create_dir(&folder).unwrap();
        let elsewhere = folder.join("ailleurs.txt");
        std::fs::write(&elsewhere, b"intact").unwrap();
        let link = folder.join("pq_pins.json");
        std::os::unix::fs::symlink(&elsewhere, &link).unwrap();
        let refused = write_atomic(link.to_str().unwrap(), b"nouveau").unwrap_err();
        assert!(refused.contains("n'est pas un fichier ordinaire"), "{refused}");
        assert!(std::fs::symlink_metadata(&link).unwrap().file_type().is_symlink());
        assert_eq!(std::fs::read(&elsewhere).unwrap(), b"intact");
        // a folder in its place: refused as well
        let dir = folder.join("dossier.json");
        std::fs::create_dir(&dir).unwrap();
        assert!(write_atomic(dir.to_str().unwrap(), b"nouveau").is_err());
        // nothing is left behind, and an ordinary file is replaced entirely
        let names = |folder: &std::path::Path| {
            let mut names: Vec<String> = std::fs::read_dir(folder).unwrap().map(|e| e.unwrap().file_name().into_string().unwrap()).collect();
            names.sort();
            names
        };
        assert_eq!(names(&folder), ["ailleurs.txt", "dossier.json", "pq_pins.json"]);
        let file = folder.join("vrai.json");
        std::fs::write(&file, b"avant, plus long que la suite").unwrap();
        write_atomic(file.to_str().unwrap(), b"apres").unwrap();
        assert_eq!(std::fs::read(&file).unwrap(), b"apres");
        assert_eq!(names(&folder), ["ailleurs.txt", "dossier.json", "pq_pins.json", "vrai.json"]);
        std::fs::remove_dir_all(&folder).unwrap();
    }
}
