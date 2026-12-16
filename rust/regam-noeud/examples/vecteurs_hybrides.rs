//! Vectors of the COMPLETE hybrid handshake, post-quantum proof included, made by the
//! Rust node: Noise_XXhfs_25519+MLKEM768_ChaChaPoly_BLAKE2b with the ML-DSA-65 proof of
//! each side. Auteur : Aziz Mernissi
//!
//!     cargo run --release -p regam-noeud --example vecteurs_hybrides
//!
//! writes rust/regam-noeud/tests/vecteurs-hybrides-rust.json. Everything is derived from
//! the seed below: run twice, the file is the same, byte for byte. A vector gives all the
//! private keys of both sides, the 32 bytes the ML-KEM encapsulation drew (`kem_m`), the
//! three messages and what each proof is bound to. None of these keys is used anywhere
//! else. The Python node replays these handshakes in both roles
//! (tests/test_poignee_hybride.py), as this node replays Python's (tests/hybride.rs),
//! and rust/verifier_poignee_hybride.py checks them with the primitives alone.

use ml_kem::kem::KeyExport;
use ml_kem::{DecapsulationKey768, EncapsulationKey768};
use regam_core::crypto::KeyPair;
use regam_noeud::noise::{public_bytes, Fixed, NoiseXX, PROTOCOL_NAME};
use regam_noeud::pqauth::make_proof;
use serde_json::json;
use x25519_dalek::StaticSecret;

const GRAINE: &[u8] = b"REGAM vecteurs hybrides Rust 1";

/// Bytes anyone can rebuild: BLAKE2b-512 of (seed, handshake number, name), cut.
fn derive<const N: usize>(number: u8, name: &str) -> [u8; N] {
    let mut state = blake2b_simd::Params::new().hash_length(64).to_state();
    state.update(GRAINE).update(&[number]).update(name.as_bytes());
    state.finalize().as_bytes()[..N].try_into().expect("64 bytes at most")
}

fn main() {
    let mut poignees = Vec::new();
    for number in 0..3u8 {
        let (s_i, e_i, s_r, e_r) = (derive::<32>(number, "s_i"), derive::<32>(number, "e_i"), derive::<32>(number, "s_r"), derive::<32>(number, "e_r"));
        let (kem_seed, kem_m) = (derive::<64>(number, "kem_graine"), derive::<32>(number, "kem_m"));
        let (pq_i, pq_r) = (derive::<32>(number, "pq_i"), derive::<32>(number, "pq_r"));
        let mut prologue = b"regam/p2p/1".to_vec();
        prologue.extend_from_slice(&derive::<32>(number, "genese"));
        let (public_i, public_r) = (public_bytes(&StaticSecret::from(s_i)), public_bytes(&StaticSecret::from(s_r)));
        let (key_i, key_r) = (KeyPair::from_seed(&pq_i), KeyPair::from_seed(&pq_r));

        let mut a = NoiseXX::new(true, StaticSecret::from(s_i), &prologue, Some(StaticSecret::from(e_i)), true)
            .with_fixed(Fixed { kem_seed: Some(kem_seed), ..Fixed::default() });
        let mut b = NoiseXX::new(false, StaticSecret::from(s_r), &prologue, Some(StaticSecret::from(e_r)), true)
            .with_fixed(Fixed { kem_m: Some(kem_m), ..Fixed::default() });
        let mut liees = Vec::new();
        let m1 = a.write_with(|t| {
            liees.push(hex::encode(t));
            Vec::new()
        }).expect("message 1");
        b.read(&m1).expect("message 1 lu");
        let m2 = b.write_with(|t| {
            liees.push(hex::encode(t));
            make_proof(&key_r, false, t, &public_r)
        }).expect("message 2");
        let charge_r = a.read(&m2).expect("message 2 lu");
        let m3 = a.write_with(|t| {
            liees.push(hex::encode(t));
            make_proof(&key_i, true, t, &public_i)
        }).expect("message 3");
        let charge_i = b.read(&m3).expect("message 3 lu");
        assert!(a.complete() && b.complete() && a.handshake_hash() == b.handshake_hash());

        // what the encapsulation gave: made again here from the same 32 bytes
        let dk = DecapsulationKey768::from_seed(kem_seed.into());
        let kem_public = dk.encapsulation_key().to_bytes();
        let ek = EncapsulationKey768::new(&kem_public).expect("la clé qu'on vient de faire");
        let (chiffre, secret) = ek.encapsulate_deterministic(&kem_m.into());

        let trafic = |sender: &mut NoiseXX, sizes: [usize; 3], name: &str| -> Vec<serde_json::Value> {
            let cipher = sender.send_cipher.as_mut().expect("poignée de main finie");
            sizes.iter().enumerate().map(|(n, size)| {
                let clair = derive::<64>(number, &format!("{name}{n}")).iter().cycle().take(*size).copied().collect::<Vec<u8>>();
                let chiffre = cipher.encrypt(&[], &clair).expect("chiffrement");
                json!([hex::encode(&clair), hex::encode(chiffre)])
            }).collect()
        };
        let aller = trafic(&mut a, [1, 47, 300], "aller");
        let retour = trafic(&mut b, [0, 16, 1200], "retour");
        poignees.push(json!({
            "produit_par": {"initiateur": "rust", "repondeur": "rust"},
            "protocole": std::str::from_utf8(PROTOCOL_NAME).unwrap(),
            "prologue": hex::encode(&prologue),
            "initiateur": {"s": hex::encode(s_i), "e": hex::encode(e_i), "kem_graine": hex::encode(kem_seed), "pq_graine": hex::encode(pq_i), "publique": hex::encode(public_i)},
            "repondeur": {"s": hex::encode(s_r), "e": hex::encode(e_r), "pq_graine": hex::encode(pq_r), "kem_m": hex::encode(kem_m), "publique": hex::encode(public_r)},
            "kem": {"publique": hex::encode(&kem_public), "chiffre": hex::encode(&chiffre), "secret": hex::encode(&secret)},
            "charges": ["", hex::encode(&charge_r), hex::encode(&charge_i)],
            "messages": [hex::encode(&m1), hex::encode(&m2), hex::encode(&m3)],
            "liees": liees,
            "etapes": null,
            "empreinte": hex::encode(a.handshake_hash()),
            "cles": null,
            "trafic": {"aller": aller, "retour": retour},
        }));
    }
    let path = std::env::args().nth(1).unwrap_or_else(|| format!("{}/tests/vecteurs-hybrides-rust.json", env!("CARGO_MANIFEST_DIR")));
    let text = serde_json::to_string_pretty(&json!({"auteur": "Aziz Mernissi", "poignees": poignees})).expect("du JSON");
    std::fs::write(&path, text + "\n").expect("écriture du fichier de vecteurs");
    println!("{path} : {} poignées de main enregistrées", 3);
}
