//! A signature already found valid is not checked again (crypto::verify), and what is
//! remembered is the key, the message and the signature together: a false signature
//! never passes on the back of a true one. This file is a program of its own, so that
//! the counts it reads are only its own.
//!
//! Auteur : Aziz Mernissi

use regam_core::crypto::{verify, verify_counts, verify_now, KeyPair};

#[test]
fn a_signature_is_checked_once_and_a_false_one_never_passes() {
    let key = KeyPair::from_seed(&[7; 32]);
    let other = KeyPair::from_seed(&[8; 32]);
    let msg = b"un vote pour le bloc 54001";
    let sig = key.sign(msg);
    assert_eq!(verify_counts(), (0, 0));

    // the first time it is checked, the second time it is known
    assert!(verify(&key.public, msg, &sig));
    assert_eq!(verify_counts(), (1, 0));
    assert!(verify(&key.public, msg, &sig));
    assert!(verify(&key.public, msg, &sig));
    assert_eq!(verify_counts(), (3, 2));

    // one bit of the signature, another message, another key: each is checked for itself, and refused
    for bit in [0usize, 1000, sig.len() - 1] {
        let mut bent = sig.clone();
        bent[bit] ^= 1;
        assert!(!verify(&key.public, msg, &bent), "octet {bit}");
        assert!(!verify(&key.public, msg, &bent), "octet {bit}, redemandé");
    }
    assert!(!verify(&key.public, b"un vote pour le bloc 54002", &sig));
    assert!(!verify(&key.public, &msg[..msg.len() - 1], &sig));
    assert!(!verify(&key.public, &[msg.as_slice(), b"1"].concat(), &sig));
    assert!(!verify(&other.public, msg, &sig));
    // a refusal is never remembered as known
    assert_eq!(verify_counts(), (13, 2));

    // what does not have the form of a key or of a signature is refused before anything is remembered
    assert!(!verify(&key.public[1..], msg, &sig));
    assert!(!verify(&key.public, msg, &sig[1..]));
    let mut unknown = key.public.clone();
    unknown[0] ^= 0x40;
    assert!(!verify(&unknown, msg, &sig));
    assert_eq!(verify_counts(), (13, 2));

    // the signature of the other key for the same message: its own entry
    let theirs = other.sign(msg);
    assert!(verify(&other.public, msg, &theirs) && verify(&other.public, msg, &theirs));
    assert!(!verify(&key.public, msg, &theirs));
    assert_eq!(verify_counts(), (16, 3));

    // the check itself says the same every time, and counts nothing
    assert!(verify_now(&key.public, msg, &sig) && verify_now(&other.public, msg, &theirs));
    assert!(!verify_now(&key.public, msg, &theirs) && !verify_now(&key.public[1..], msg, &sig));
    assert_eq!(verify_counts(), (16, 3));
}
