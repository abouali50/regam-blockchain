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
//!   - A node remembers which ML-DSA key each node key came with (its fingerprint):
//!     a peer that later shows another one under that node key is refused.
//!   - A node of an older version sends no payload and ignores the one it receives.
//!     What a node does with a peer that sends none is its mode: learn (accepted),
//!     pinned (refused if that node key has already shown a proof), required (refused).
//!
//! Every byte here is the same as in the Python node: a proof made by one is
//! checked by the other (tests/test_rust_reseau.py).

use std::collections::HashMap;
use std::io::Write as _;
use std::sync::{Arc, Mutex};

use regam_core::crypto::{h, verify, KeyPair, PUB_LEN, SIG_LEN};

pub const PROOF_VERSION: u8 = 1;
pub const PROOF_LEN: usize = 1 + PUB_LEN + SIG_LEN;
/// Pins kept in pq_pins.json.
pub const MAX_LEARNED: usize = 4_096;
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

/// Which ML-DSA key (its fingerprint) each node key came with. `fixed`: given by the
/// operator, never changed by the node. The others are learned at the first
/// connection where a node key shows a proof, and kept in `path`.
#[derive(Default)]
pub struct Pins {
    path: Option<String>,
    fixed: HashMap<NodeKey, Fingerprint>,
    learned: HashMap<NodeKey, Fingerprint>,
}

impl Pins {
    pub fn new(path: Option<String>, fixed: HashMap<NodeKey, Fingerprint>) -> Result<Self, String> {
        let mut learned = HashMap::new();
        if let Some(path) = &path {
            if let Ok(text) = std::fs::read_to_string(path) {
                // A damaged file must not silently forget who is who: the operator decides.
                let unreadable = || format!("{path} est illisible : le réparer ou le retirer ; sans lui le nœud réapprend les clés post-quantiques de ses pairs");
                let data: serde_json::Value = serde_json::from_str(&text).map_err(|_| unreadable())?;
                for (node_key, pin) in data.as_object().ok_or_else(unreadable)? {
                    let pin = pin.as_str().ok_or_else(unreadable)?;
                    if let (Some(node_key), Some(pin)) = (unhex32(node_key), unhex32(pin)) {
                        learned.insert(node_key, pin);
                    }
                }
            }
        }
        Ok(Self { path, fixed, learned })
    }

    pub fn get(&self, node_key: &NodeKey) -> Option<Fingerprint> {
        self.fixed.get(node_key).or_else(|| self.learned.get(node_key)).copied()
    }

    /// Remember `pin` for a node key that has none. False if it had one, or if the
    /// file is full.
    pub fn learn(&mut self, node_key: &NodeKey, pin: &Fingerprint) -> bool {
        if self.get(node_key).is_some() || self.learned.len() >= MAX_LEARNED {
            return false;
        }
        self.learned.insert(*node_key, *pin);
        self.save();
        true
    }

    fn save(&self) {
        let Some(path) = &self.path else { return };
        let mut entries: Vec<_> = self.learned.iter().collect();
        entries.sort();
        let body: Vec<String> = entries.iter().map(|(k, v)| format!(" \"{}\": \"{}\"", hex::encode(k), hex::encode(v))).collect();
        let tmp = format!("{path}.tmp");
        // kept in memory if the disk refuses; written again at the next pin
        if std::fs::write(&tmp, format!("{{\n{}\n}}", body.join(",\n"))).is_ok() {
            let _ = std::fs::rename(&tmp, path);
        }
    }
}

/// The node's ML-DSA key for the network, next to node_key.json (the file of a
/// Python node: node_pq_key.json, readable by its owner only). It signs handshakes
/// only: it holds no coins and casts no vote.
pub fn load_or_create_key(folder: &str) -> Result<KeyPair, String> {
    let path = format!("{folder}/node_pq_key.json");
    if let Ok(text) = std::fs::read_to_string(&path) {
        let data: serde_json::Value = serde_json::from_str(&text).map_err(|_| format!("{path} illisible"))?;
        let seed = data["private_key"].as_str().and_then(unhex32).ok_or(format!("{path} : clé illisible"))?;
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
        options.mode(0o600);
    }
    let mut file = options.open(&path).map_err(|e| format!("{path} : {e}"))?;
    file.write_all(text.as_bytes()).map_err(|e| format!("{path} : {e}"))?;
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

    /// Pins given by the operator: they win over what the node learns.
    pub fn fix(&mut self, fixed: HashMap<NodeKey, Fingerprint>) {
        self.pins.lock().unwrap_or_else(|poisoned| poisoned.into_inner()).fixed.extend(fixed);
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
    /// it (a stranger that connects once is checked, not remembered). Returns the
    /// fingerprint it proved, if any.
    pub fn admit(&self, remote: &NodeKey, payload: &[u8], initiator: bool, transcript: &[u8], remember: bool) -> Result<Option<Fingerprint>, Refusal> {
        if self.key.is_none() {
            return Ok(None);
        }
        let public = check_proof(payload, initiator, transcript, remote)?;
        let mut pins = self.pins.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
        let pinned = pins.get(remote);
        let Some(public) = public else {
            return match (self.mode, pinned) {
                (Mode::Required, _) => Err(Refusal::NoProof),
                (Mode::Pinned, Some(_)) => Err(Refusal::Withdrawn),
                _ => Ok(None),
            };
        };
        let found = fingerprint(&public);
        match pinned {
            Some(pin) if pin != found => return Err(Refusal::OtherKey),
            None if remember => {
                pins.learn(remote, &found);
            }
            _ => {}
        }
        Ok(Some(found))
    }
}
