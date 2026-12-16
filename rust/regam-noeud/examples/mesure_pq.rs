//! Measure, not test: what the post-quantum proof of a node's identity costs in the Rust
//! node. Auteur : Aziz Mernissi
//!
//!     cargo run --release -p regam-noeud --example mesure_pq
//!
//! In this process, no network: an ML-DSA-65 signature and its verification, and a whole
//! hybrid handshake without and with the proof, the time of each side apart (median of
//! many). The Python node has the same measure: python3 tests/mesure_pq.py --calcul.

use regam_core::crypto::{verify_now, KeyPair};
use regam_noeud::noise::{generate_key, public_bytes, NoiseXX};
use regam_noeud::pqauth::{check_proof, make_proof};
use std::time::Instant;

fn median(mut times: Vec<f64>) -> f64 {
    times.sort_by(|a, b| a.partial_cmp(b).unwrap());
    times[times.len() / 2]
}

fn timed<T>(spent: &mut f64, f: impl FnOnce() -> T) -> T {
    let begun = Instant::now();
    let out = f();
    *spent += begun.elapsed().as_secs_f64() * 1000.0;
    out
}

fn handshake(proof: bool, pq: &KeyPair) -> (f64, f64) {
    let (a_key, b_key) = (generate_key(), generate_key());
    let (a_public, b_public) = (public_bytes(&a_key), public_bytes(&b_key));
    let (mut a, mut b) = (NoiseXX::new(true, a_key, b"regam/p2p/1", None, true), NoiseXX::new(false, b_key, b"regam/p2p/1", None, true));
    let (mut caller, mut answerer) = (0.0, 0.0);
    let m1 = timed(&mut caller, || a.write(&[]).unwrap());
    timed(&mut answerer, || b.read(&m1).unwrap());
    if proof {
        let m2 = timed(&mut answerer, || b.write_with(|t| make_proof(pq, false, t, &b_public)).unwrap());
        timed(&mut caller, || {
            let payload = a.read(&m2).unwrap();
            check_proof(&payload, false, &a.payload_hash.unwrap(), &b_public).unwrap().expect("une preuve");
        });
        let m3 = timed(&mut caller, || a.write_with(|t| make_proof(pq, true, t, &a_public)).unwrap());
        timed(&mut answerer, || {
            let payload = b.read(&m3).unwrap();
            check_proof(&payload, true, &b.payload_hash.unwrap(), &a_public).unwrap().expect("une preuve");
        });
    } else {
        let m2 = timed(&mut answerer, || b.write(&[]).unwrap());
        timed(&mut caller, || a.read(&m2).unwrap());
        let m3 = timed(&mut caller, || a.write(&[]).unwrap());
        timed(&mut answerer, || b.read(&m3).unwrap());
    }
    (caller, answerer)
}

fn main() {
    let key = KeyPair::from_seed(&[7u8; 32]);
    let digest = [0u8; 32];
    let signature = key.sign(&digest);
    let each = |f: &dyn Fn()| {
        median((0..300).map(|_| { let begun = Instant::now(); f(); begun.elapsed().as_secs_f64() * 1000.0 }).collect())
    };
    println!("ML-DSA-65 : signer (ms)                                   {:.3}", each(&|| { key.sign(&digest); }));
    // (verify_now: the check itself; `verify` remembers a signature it has already checked)
    println!("ML-DSA-65 : vérifier (ms)                                 {:.3}", each(&|| { assert!(verify_now(&key.public, &digest, &signature)); }));
    for (proof, name) in [(false, "sans preuve"), (true, "avec preuve")] {
        let runs: Vec<(f64, f64)> = (0..300).map(|_| handshake(proof, &key)).collect();
        println!("poignée de main {name}, côté appelant (ms)            {:.3}", median(runs.iter().map(|r| r.0).collect()));
        println!("poignée de main {name}, côté répondeur (ms)           {:.3}", median(runs.iter().map(|r| r.1).collect()));
    }
}
