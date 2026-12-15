//! Encrypted, mutually authenticated channel, hybrid post-quantum
//! (regam/noise.py): Noise_XXhfs_25519+MLKEM768_ChaChaPoly_BLAKE2b.
//!
//! Auteur : Aziz Mernissi
//!
//! This is the Noise Protocol Framework, implemented from its specification with
//! standard primitives only: X25519, ML-KEM-768 (FIPS 203), ChaCha20-Poly1305,
//! BLAKE2b. Nothing cryptographic is invented here.
//!
//! Handshake (three messages); e = one-time key, e1 = one-time ML-KEM key,
//! s = long-term node key:
//!     -> e, e1
//!     <- e, ee, ekem1, s, es
//!     -> s, se
//! Each side proves it owns its node key; node keys travel encrypted; the session
//! keys mix an X25519 secret AND an ML-KEM-768 secret. The classic pattern
//! (`hybrid = false`) is kept only to check this code against the Python one byte
//! for byte: it has nothing random but the keys.
//!
//! A handshake message may carry a payload, encrypted and bound to everything
//! exchanged before it. `payload_hash` is the hash of that "everything" for the last
//! message read, and `write_with` hands it to a function that builds the payload:
//! this is where a node adds its post-quantum proof of identity (pqauth.rs).

use chacha20poly1305::aead::{Aead, KeyInit, Payload};
use chacha20poly1305::ChaCha20Poly1305;
use ml_kem::kem::{Decapsulate, Encapsulate, Kem, KeyExport};
use ml_kem::{DecapsulationKey768, EncapsulationKey768, MlKem768};
use x25519_dalek::{PublicKey, StaticSecret};

pub const PROTOCOL_NAME: &[u8] = b"Noise_XXhfs_25519+MLKEM768_ChaChaPoly_BLAKE2b";
pub const CLASSIC_NAME: &[u8] = b"Noise_XX_25519_ChaChaPoly_BLAKE2b";
pub const KEM_PUB_LEN: usize = 1184;
pub const KEM_CT_LEN: usize = 1088;
pub const HASH_LEN: usize = 64;
pub const DH_LEN: usize = 32;
pub const TAG_LEN: usize = 16;
pub const MAX_MESSAGE: usize = 65535;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Token {
    E,
    E1,
    Ee,
    Ekem1,
    S,
    Es,
    Se,
}

use Token::*;
const PATTERN: [&[Token]; 3] = [&[E, E1], &[E, Ee, Ekem1, S, Es], &[S, Se]];
const CLASSIC: [&[Token]; 3] = [&[E], &[E, Ee, S, Es], &[S, Se]];

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct NoiseError(pub &'static str);

impl std::fmt::Display for NoiseError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(self.0)
    }
}

impl std::error::Error for NoiseError {}

pub type Hash64 = [u8; HASH_LEN];

fn hash(parts: &[&[u8]]) -> Hash64 {
    let mut state = blake2b_simd::Params::new().hash_length(HASH_LEN).to_state();
    for p in parts {
        state.update(p);
    }
    state.finalize().as_bytes().try_into().expect("64 bytes")
}

/// HMAC with BLAKE2b (64-byte output, 128-byte block), as Python's `hmac` module.
fn hmac(key: &[u8], parts: &[&[u8]]) -> Hash64 {
    let mut block = [0u8; 128];
    if key.len() > 128 {
        block[..HASH_LEN].copy_from_slice(&hash(&[key]));
    } else {
        block[..key.len()].copy_from_slice(key);
    }
    let inner_pad: Vec<u8> = block.iter().map(|b| b ^ 0x36).collect();
    let outer_pad: Vec<u8> = block.iter().map(|b| b ^ 0x5c).collect();
    let mut inner = vec![&inner_pad[..]];
    inner.extend_from_slice(parts);
    let digest = hash(&inner);
    hash(&[&outer_pad, &digest])
}

/// The key derivation of Noise: two outputs from a chaining key and some material.
pub fn hkdf(chaining_key: &[u8], material: &[u8]) -> (Hash64, Hash64) {
    let temp = hmac(chaining_key, &[material]);
    let out1 = hmac(&temp, &[&[1]]);
    let out2 = hmac(&temp, &[&out1, &[2]]);
    (out1, out2)
}

/// A new long-term or one-time X25519 key.
pub fn generate_key() -> StaticSecret {
    let mut raw = [0u8; 32];
    getrandom::fill(&mut raw).expect("the system's random source");
    StaticSecret::from(raw)
}

pub fn public_bytes(key: &StaticSecret) -> [u8; 32] {
    PublicKey::from(key).to_bytes()
}

fn dh(private: &StaticSecret, public: &[u8; 32]) -> Result<[u8; 32], NoiseError> {
    let shared = private.diffie_hellman(&PublicKey::from(*public));
    if !shared.was_contributory() {
        return Err(NoiseError("invalid public key")); // a low-order point
    }
    Ok(shared.to_bytes())
}

/// One direction of traffic. The nonce is a counter: a replayed, dropped or
/// reordered record fails authentication.
pub struct CipherState {
    aead: Option<ChaCha20Poly1305>,
    n: u64,
}

impl CipherState {
    pub fn new(key: Option<&[u8]>) -> Self {
        Self { aead: key.map(|k| ChaCha20Poly1305::new_from_slice(k).expect("a 32-byte key")), n: 0 }
    }

    pub fn has_key(&self) -> bool {
        self.aead.is_some()
    }

    fn nonce(&mut self) -> Result<[u8; 12], NoiseError> {
        if self.n == u64::MAX {
            return Err(NoiseError("nonce exhausted"));
        }
        let mut nonce = [0u8; 12];
        nonce[4..].copy_from_slice(&self.n.to_le_bytes());
        self.n += 1;
        Ok(nonce)
    }

    pub fn encrypt(&mut self, ad: &[u8], plaintext: &[u8]) -> Result<Vec<u8>, NoiseError> {
        if self.aead.is_none() {
            return Ok(plaintext.to_vec());
        }
        let nonce = self.nonce()?;
        let aead = self.aead.as_ref().expect("checked");
        aead.encrypt(&nonce.into(), Payload { msg: plaintext, aad: ad }).map_err(|_| NoiseError("message too long"))
    }

    pub fn decrypt(&mut self, ad: &[u8], ciphertext: &[u8]) -> Result<Vec<u8>, NoiseError> {
        if self.aead.is_none() {
            return Ok(ciphertext.to_vec());
        }
        let nonce = self.nonce()?;
        let aead = self.aead.as_ref().expect("checked");
        aead.decrypt(&nonce.into(), Payload { msg: ciphertext, aad: ad }).map_err(|_| NoiseError("authentication failed"))
    }
}

/// The one-time values of a handshake, given instead of drawn from the system's random
/// source. For the vectors of the protocol only (tests/hybride.rs,
/// examples/vecteurs_hybrides.rs): a node never builds one.
#[derive(Default)]
pub struct Fixed {
    /// The 64 bytes an ML-KEM-768 key is made from (d then z, FIPS 203).
    pub kem_seed: Option<[u8; 64]>,
    /// The 32 bytes an encapsulation draws (m, FIPS 203).
    pub kem_m: Option<[u8; 32]>,
    /// An encapsulation made elsewhere, taken as it is: (ciphertext, shared secret).
    pub kem_out: Option<(Vec<u8>, Vec<u8>)>,
}

pub struct NoiseXX {
    pub initiator: bool,
    fixed: Fixed,
    pattern: [&'static [Token]; 3],
    s: Option<StaticSecret>,
    e: Option<StaticSecret>,
    e1: Option<DecapsulationKey768>,
    re: Option<[u8; 32]>,
    re1: Option<Vec<u8>>,
    /// The peer's node key, once it has proven it.
    pub remote_static: Option<[u8; 32]>,
    h: Hash64,
    ck: Hash64,
    cipher: CipherState,
    step: usize,
    pub send_cipher: Option<CipherState>,
    pub recv_cipher: Option<CipherState>,
    /// What the payload of the last message read is bound to.
    pub payload_hash: Option<Hash64>,
}

impl NoiseXX {
    /// `ephemeral` is only ever supplied by tests.
    pub fn new(initiator: bool, static_key: StaticSecret, prologue: &[u8], ephemeral: Option<StaticSecret>, hybrid: bool) -> Self {
        let name = if hybrid { PROTOCOL_NAME } else { CLASSIC_NAME };
        let mut h = [0u8; HASH_LEN];
        h[..name.len()].copy_from_slice(name);
        let mut hs = Self {
            initiator,
            fixed: Fixed::default(),
            pattern: if hybrid { PATTERN } else { CLASSIC },
            s: Some(static_key),
            e: ephemeral,
            e1: None,
            re: None,
            re1: None,
            remote_static: None,
            h,
            ck: h,
            cipher: CipherState::new(None),
            step: 0,
            send_cipher: None,
            recv_cipher: None,
            payload_hash: None,
        };
        hs.mix_hash(prologue);
        hs
    }

    // ------------------------------------------------------ symmetric state
    /// For the vectors of the protocol only: see `Fixed`.
    pub fn with_fixed(mut self, fixed: Fixed) -> Self {
        self.fixed = fixed;
        self
    }

    fn mix_hash(&mut self, data: &[u8]) {
        self.h = hash(&[&self.h, data]);
    }

    fn mix_key(&mut self, material: &[u8]) {
        let (ck, temp) = hkdf(&self.ck, material);
        self.ck = ck;
        self.cipher = CipherState::new(Some(&temp[..32]));
    }

    fn encrypt_and_hash(&mut self, plaintext: &[u8]) -> Result<Vec<u8>, NoiseError> {
        let h = self.h;
        let ciphertext = self.cipher.encrypt(&h, plaintext)?;
        self.mix_hash(&ciphertext);
        Ok(ciphertext)
    }

    fn decrypt_and_hash(&mut self, ciphertext: &[u8]) -> Result<Vec<u8>, NoiseError> {
        let h = self.h;
        let plaintext = self.cipher.decrypt(&h, ciphertext)?;
        self.mix_hash(ciphertext);
        Ok(plaintext)
    }

    fn mix_dh(&mut self, token: Token) -> Result<(), NoiseError> {
        let missing = NoiseError("handshake message out of order");
        let shared = if token == Ee {
            dh(self.e.as_ref().ok_or(missing.clone())?, &self.re.ok_or(missing)?)?
        } else if (token == Es) == self.initiator {
            dh(self.e.as_ref().ok_or(missing.clone())?, &self.remote_static.ok_or(missing)?)?
        } else {
            dh(self.s.as_ref().ok_or(missing.clone())?, &self.re.ok_or(missing)?)?
        };
        self.mix_key(&shared);
        Ok(())
    }

    fn finish(&mut self) {
        self.step += 1;
        if self.step == self.pattern.len() {
            let (k1, k2) = hkdf(&self.ck, b"");
            let (c1, c2) = (CipherState::new(Some(&k1[..32])), CipherState::new(Some(&k2[..32])));
            let (send, recv) = if self.initiator { (c1, c2) } else { (c2, c1) };
            self.send_cipher = Some(send);
            self.recv_cipher = Some(recv);
            self.s = None;
            self.e = None;
            self.e1 = None;
        }
    }

    pub fn complete(&self) -> bool {
        self.send_cipher.is_some()
    }

    pub fn handshake_hash(&self) -> &[u8; HASH_LEN] {
        &self.h
    }

    fn expect(&self, writing: bool) -> Result<&'static [Token], NoiseError> {
        if self.step >= self.pattern.len() || (self.step % 2 == 0) != (writing == self.initiator) {
            return Err(NoiseError("handshake message out of order"));
        }
        Ok(self.pattern[self.step])
    }

    // ------------------------------------------------------------- messages
    pub fn write(&mut self, payload: &[u8]) -> Result<Vec<u8>, NoiseError> {
        self.write_with(|_| payload.to_vec())
    }

    /// `payload` receives the hash of everything exchanged so far, this message's
    /// keys included, and returns the bytes to send with it.
    pub fn write_with(&mut self, payload: impl FnOnce(&Hash64) -> Vec<u8>) -> Result<Vec<u8>, NoiseError> {
        let mut out = Vec::new();
        for token in self.expect(true)? {
            match token {
                E => {
                    if self.e.is_none() {
                        self.e = Some(generate_key());
                    }
                    let public = public_bytes(self.e.as_ref().expect("just set"));
                    out.extend_from_slice(&public);
                    self.mix_hash(&public);
                }
                E1 => {
                    let (dk, ek) = match self.fixed.kem_seed.take() {
                        Some(seed) => {
                            let dk = DecapsulationKey768::from_seed(seed.into());
                            let ek = dk.encapsulation_key().clone();
                            (dk, ek)
                        }
                        None => MlKem768::generate_keypair(),
                    };
                    self.e1 = Some(dk);
                    out.extend(self.encrypt_and_hash(&ek.to_bytes())?);
                }
                Ekem1 => {
                    let raw = self.re1.take().ok_or(NoiseError("handshake message out of order"))?;
                    let key = raw.as_slice().try_into().map_err(|_| NoiseError("invalid ML-KEM public key"))?;
                    let ek = EncapsulationKey768::new(key).map_err(|_| NoiseError("invalid ML-KEM public key"))?;
                    let (ciphertext, secret) = match (self.fixed.kem_out.take(), self.fixed.kem_m.take()) {
                        (Some(given), _) => given,
                        (None, Some(m)) => {
                            let (ciphertext, secret) = ek.encapsulate_deterministic(&m.into());
                            (ciphertext.to_vec(), secret.to_vec())
                        }
                        (None, None) => {
                            let (ciphertext, secret) = ek.encapsulate();
                            (ciphertext.to_vec(), secret.to_vec())
                        }
                    };
                    out.extend(self.encrypt_and_hash(&ciphertext)?);
                    self.mix_key(&secret);
                }
                S => {
                    let public = public_bytes(self.s.as_ref().ok_or(NoiseError("handshake message out of order"))?);
                    out.extend(self.encrypt_and_hash(&public)?);
                }
                dh_token => self.mix_dh(*dh_token)?,
            }
        }
        let payload = payload(&self.h);
        out.extend(self.encrypt_and_hash(&payload)?);
        self.finish();
        Ok(out)
    }

    pub fn read(&mut self, message: &[u8]) -> Result<Vec<u8>, NoiseError> {
        if message.len() > MAX_MESSAGE {
            return Err(NoiseError("handshake message too long"));
        }
        let mut pos = 0;
        let mut take = |size: usize| -> Result<&[u8], NoiseError> {
            let chunk = message.get(pos..pos + size).ok_or(NoiseError("truncated handshake"))?;
            pos += size;
            Ok(chunk)
        };
        for token in self.expect(false)? {
            let tag = if self.cipher.has_key() { TAG_LEN } else { 0 };
            match token {
                E => {
                    let re: [u8; 32] = take(DH_LEN)?.try_into().expect("32 bytes");
                    self.re = Some(re);
                    self.mix_hash(&re);
                }
                E1 => {
                    let chunk = take(KEM_PUB_LEN + tag)?;
                    self.re1 = Some(self.decrypt_and_hash(chunk)?);
                }
                Ekem1 => {
                    let chunk = take(KEM_CT_LEN + tag)?;
                    let ciphertext = self.decrypt_and_hash(chunk)?;
                    let dk = self.e1.as_ref().ok_or(NoiseError("handshake message out of order"))?;
                    let secret = dk.decapsulate_slice(&ciphertext).map_err(|_| NoiseError("invalid ML-KEM ciphertext"))?;
                    self.mix_key(&secret);
                }
                S => {
                    let chunk = take(DH_LEN + tag)?;
                    let key = self.decrypt_and_hash(chunk)?;
                    self.remote_static = Some(key.as_slice().try_into().map_err(|_| NoiseError("truncated handshake"))?);
                }
                dh_token => self.mix_dh(*dh_token)?,
            }
        }
        let rest = &message[pos..];
        self.payload_hash = Some(self.h);
        let payload = self.decrypt_and_hash(rest)?;
        self.finish();
        Ok(payload)
    }
}
