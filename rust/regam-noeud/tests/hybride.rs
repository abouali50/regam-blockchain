//! The COMPLETE hybrid handshake (Noise_XXhfs_25519+MLKEM768_ChaChaPoly_BLAKE2b with the
//! ML-DSA-65 proof of each side) against recorded handshakes: those the Python node made
//! (rust/poignee_hybride.py) and those this node made (examples/vecteurs_hybrides.rs).
//! Each is played again here in BOTH roles from the keys it gives, and must give the
//! same three messages byte for byte, the same hashes the proofs are bound to, the same
//! final hash and the same traffic keys. Auteur : Aziz Mernissi

use regam_core::crypto::KeyPair;
use regam_noeud::noise::{Fixed, NoiseXX};
use regam_noeud::pqauth::{check_proof, fingerprint};
use serde_json::Value;
use x25519_dalek::StaticSecret;

fn vectors(name: &str) -> Vec<Value> {
    let path = format!("{}/tests/{name}", env!("CARGO_MANIFEST_DIR"));
    let data: Value = serde_json::from_str(&std::fs::read_to_string(&path).expect("le fichier de vecteurs")).expect("du JSON");
    data["poignees"].as_array().expect("une liste").clone()
}

fn bytes(v: &Value) -> Vec<u8> {
    hex::decode(v.as_str().expect("une chaîne")).expect("de l'hexadécimal")
}

fn array<const N: usize>(v: &Value) -> [u8; N] {
    bytes(v).try_into().expect("la bonne taille")
}

fn key(v: &Value) -> StaticSecret {
    StaticSecret::from(array::<32>(v))
}

/// The two sides of the handshake of `v`. `given`: the responder takes the recorded
/// encapsulation as it is; else it makes it again from the 32 bytes `kem_m`.
fn sides(v: &Value, given: bool) -> (NoiseXX, NoiseXX) {
    let (i, r, prologue) = (&v["initiateur"], &v["repondeur"], bytes(&v["prologue"]));
    let a = NoiseXX::new(true, key(&i["s"]), &prologue, Some(key(&i["e"])), true)
        .with_fixed(Fixed { kem_seed: Some(array::<64>(&i["kem_graine"])), ..Fixed::default() });
    let fixed = if given {
        Fixed { kem_out: Some((bytes(&v["kem"]["chiffre"]), bytes(&v["kem"]["secret"]))), ..Fixed::default() }
    } else {
        Fixed { kem_m: Some(array::<32>(&r["kem_m"])), ..Fixed::default() }
    };
    let b = NoiseXX::new(false, key(&r["s"]), &prologue, Some(key(&r["e"])), true).with_fixed(fixed);
    (a, b)
}

fn replay(v: &Value, given: bool) {
    let (i, r) = (&v["initiateur"], &v["repondeur"]);
    let charges: Vec<Vec<u8>> = v["charges"].as_array().unwrap().iter().map(bytes).collect();
    let messages: Vec<Vec<u8>> = v["messages"].as_array().unwrap().iter().map(bytes).collect();
    let liees: Vec<Vec<u8>> = v["liees"].as_array().unwrap().iter().map(bytes).collect();
    let (mut a, mut b) = sides(v, given);
    // message 1: the caller writes it, byte for byte; the answerer reads it
    let mut seen = Vec::new();
    assert_eq!(a.write_with(|t| { seen.push(t.to_vec()); charges[0].clone() }).unwrap(), messages[0], "message 1");
    assert_eq!(b.read(&messages[0]).unwrap(), charges[0]);
    assert_eq!(b.payload_hash.unwrap().to_vec(), liees[0]);
    // message 2: the answerer writes it; the caller reads it, and ITS decapsulation must
    // give the same secret (otherwise nothing decrypts)
    assert_eq!(b.write_with(|t| { seen.push(t.to_vec()); charges[1].clone() }).unwrap(), messages[1], "message 2");
    assert_eq!(a.read(&messages[1]).unwrap(), charges[1]);
    assert_eq!(a.payload_hash.unwrap().to_vec(), liees[1]);
    // message 3
    assert_eq!(a.write_with(|t| { seen.push(t.to_vec()); charges[2].clone() }).unwrap(), messages[2], "message 3");
    assert_eq!(b.read(&messages[2]).unwrap(), charges[2]);
    assert_eq!(b.payload_hash.unwrap().to_vec(), liees[2]);
    assert_eq!(seen, liees, "what the writer is handed is what the reader keeps");
    assert!(a.complete() && b.complete());
    assert_eq!(a.handshake_hash().to_vec(), bytes(&v["empreinte"]));
    assert_eq!(b.handshake_hash().to_vec(), bytes(&v["empreinte"]));
    assert_eq!(a.remote_static.unwrap().to_vec(), bytes(&r["publique"]));
    assert_eq!(b.remote_static.unwrap().to_vec(), bytes(&i["publique"]));
    // the two proofs: each is the proof of the key it announces, bound to THIS handshake
    let (public_i, public_r) = (array::<32>(&i["publique"]), array::<32>(&r["publique"]));
    let proved_r = check_proof(&charges[1], false, &liees[1], &public_r).unwrap().expect("une preuve");
    let proved_i = check_proof(&charges[2], true, &liees[2], &public_i).unwrap().expect("une preuve");
    assert_eq!(proved_r, KeyPair::from_seed(&array::<32>(&r["pq_graine"])).public);
    assert_eq!(proved_i, KeyPair::from_seed(&array::<32>(&i["pq_graine"])).public);
    assert_ne!(fingerprint(&proved_i), fingerprint(&proved_r));
    // ... and worth nothing in the other role, at another moment, or for another node key
    assert!(check_proof(&charges[1], true, &liees[1], &public_r).is_err());
    assert!(check_proof(&charges[2], true, &liees[1], &public_i).is_err());
    assert!(check_proof(&charges[2], true, &liees[2], &public_r).is_err());
    // the traffic keys: each way encrypts as in the vector, and the other side decrypts
    let traffic = |way: &str, sender: &mut NoiseXX, receiver: &mut NoiseXX| {
        for pair in v["trafic"][way].as_array().unwrap() {
            let (clair, chiffre) = (bytes(&pair[0]), bytes(&pair[1]));
            assert_eq!(sender.send_cipher.as_mut().unwrap().encrypt(&[], &clair).unwrap(), chiffre, "{way}");
            assert_eq!(receiver.recv_cipher.as_mut().unwrap().decrypt(&[], &chiffre).unwrap(), clair, "{way}");
        }
    };
    traffic("aller", &mut a, &mut b);
    traffic("retour", &mut b, &mut a);
}

#[test]
fn les_poignees_de_main_hybrides_de_python_sont_refaites_dans_les_deux_roles() {
    let all = vectors("vecteurs-hybrides-python.json");
    assert!(all.len() >= 3);
    for v in &all {
        assert_eq!(v["produit_par"]["initiateur"], "python");
        replay(v, true);
    }
}

#[test]
fn les_poignees_de_main_hybrides_de_rust_sont_refaites_dans_les_deux_roles() {
    let all = vectors("vecteurs-hybrides-rust.json");
    assert!(all.len() >= 3);
    for v in &all {
        assert_eq!(v["produit_par"]["repondeur"], "rust");
        replay(v, true); // the recorded encapsulation taken as it is
        replay(v, false); // the encapsulation made again from its 32 bytes: same ciphertext, same secret
    }
}

#[test]
fn un_seul_octet_change_et_la_poignee_de_main_echoue() {
    for name in ["vecteurs-hybrides-python.json", "vecteurs-hybrides-rust.json"] {
        let v = &vectors(name)[0];
        let messages: Vec<Vec<u8>> = v["messages"].as_array().unwrap().iter().map(bytes).collect();
        let charges: Vec<Vec<u8>> = v["charges"].as_array().unwrap().iter().map(bytes).collect();
        // message 2 changed anywhere after the answerer's one-time key: the ML-KEM
        // ciphertext, the node key, the proof
        for at in [40, 32 + 1088 + 16 + 10, messages[1].len() - 1] {
            let (mut a, _) = sides(v, true);
            a.write(&charges[0]).unwrap();
            let mut wrong = messages[1].clone();
            wrong[at] ^= 1;
            assert!(a.read(&wrong).is_err(), "message 2, octet {at}");
        }
        // message 3 changed: the node key of the caller, its proof
        for at in [5, messages[2].len() - 1] {
            let (_, mut b) = sides(v, true);
            b.read(&messages[0]).unwrap();
            b.write(&charges[1]).unwrap();
            let mut wrong = messages[2].clone();
            wrong[at] ^= 1;
            assert!(b.read(&wrong).is_err(), "message 3, octet {at}");
        }
        // message 1 changed (the ML-KEM public key, sent in clear): the two sides no
        // longer agree, and the caller cannot read the answer
        let (mut a, mut b) = sides(v, true);
        a.write(&charges[0]).unwrap();
        let mut wrong = messages[0].clone();
        wrong[100] ^= 1;
        b.read(&wrong).unwrap();
        let answer = b.write(&charges[1]).unwrap();
        assert!(a.read(&answer).is_err(), "message 1 changé");
        // another network: the same keys, another prologue
        let (i, r) = (&v["initiateur"], &v["repondeur"]);
        let mut elsewhere = NoiseXX::new(false, key(&r["s"]), b"regam/p2p/1 un autre reseau", Some(key(&r["e"])), true);
        elsewhere.read(&messages[0]).unwrap();
        let answer = elsewhere.write(&charges[1]).unwrap();
        let mut a = NoiseXX::new(true, key(&i["s"]), &bytes(&v["prologue"]), Some(key(&i["e"])), true)
            .with_fixed(Fixed { kem_seed: Some(array::<64>(&i["kem_graine"])), ..Fixed::default() });
        a.write(&charges[0]).unwrap();
        assert!(a.read(&answer).is_err(), "autre réseau");
    }
}
