//! The encrypted transport and the frames of the Rust node against the Python
//! reference (vectors written by rust/vecteurs_reseau.py), then what the transport
//! must refuse. Auteur : Aziz Mernissi

use regam_noeud::noise::{self, hkdf, CipherState, NoiseError, NoiseXX};
use regam_noeud::observer::{get_blocks_payload, hello_payload, read_blocks};
use regam_noeud::wire::{seal, Inbox, Link, NetError, MSG_BLOCKS, RECORD};
use serde_json::Value;
use std::net::TcpListener;
use std::time::Duration;
use x25519_dalek::StaticSecret;

fn vectors() -> Value {
    let path = std::env::var("REGAM_VECTEURS_RESEAU")
        .unwrap_or_else(|_| format!("{}/tests/vecteurs-reseau.json", env!("CARGO_MANIFEST_DIR")));
    serde_json::from_str(&std::fs::read_to_string(&path).expect("le fichier de vecteurs")).expect("du JSON")
}

fn bytes(v: &Value) -> Vec<u8> {
    hex::decode(v.as_str().expect("une chaîne")).expect("de l'hexadécimal")
}

fn key(v: &Value) -> StaticSecret {
    let raw: [u8; 32] = bytes(v).try_into().expect("32 octets");
    StaticSecret::from(raw)
}

fn pattern(seed: &[u8], size: usize) -> Vec<u8> {
    let mut out = Vec::with_capacity(size + 64);
    let mut counter = 0u64;
    while out.len() < size {
        let mut state = blake2b_simd::Params::new().hash_length(64).to_state();
        state.update(seed).update(&counter.to_be_bytes());
        out.extend_from_slice(state.finalize().as_bytes());
        counter += 1;
    }
    out.truncate(size);
    out
}

fn digest32(data: &[u8]) -> String {
    hex::encode(blake2b_simd::Params::new().hash_length(32).hash(data).as_bytes())
}

#[test]
fn la_derivation_de_cles_est_celle_de_python() {
    let v = vectors();
    let cases = v["kdf"].as_array().unwrap();
    assert!(cases.len() >= 7);
    for case in cases {
        let (out1, out2) = hkdf(&bytes(&case["ck"]), &bytes(&case["material"]));
        assert_eq!(out1.to_vec(), bytes(&case["out1"]));
        assert_eq!(out2.to_vec(), bytes(&case["out2"]));
    }
}

#[test]
fn un_sens_de_trafic_chiffre_comme_python() {
    let v = vectors();
    let key = bytes(&v["sens"]["cle"]);
    let (mut tx, mut rx) = (CipherState::new(Some(&key)), CipherState::new(Some(&key)));
    let list = v["sens"]["liste"].as_array().unwrap();
    assert!(list.len() >= 6);
    for case in list {
        let (ad, plain, sealed) = (bytes(&case["ad"]), bytes(&case["clair"]), bytes(&case["chiffre"]));
        assert_eq!(tx.encrypt(&ad, &plain).unwrap(), sealed);
        assert_eq!(rx.decrypt(&ad, &sealed).unwrap(), plain);
    }
    // without a key, nothing is encrypted (the first handshake bytes)
    let mut none = CipherState::new(None);
    assert!(!none.has_key());
    assert_eq!(none.encrypt(b"x", b"abc").unwrap(), b"abc");
}

#[test]
fn la_poignee_de_main_classique_donne_les_octets_de_python() {
    let v = vectors();
    let hands = v["mains"].as_array().unwrap();
    assert!(hands.len() >= 3);
    for hand in hands {
        let prologue = bytes(&hand["prologue"]);
        let payloads: Vec<Vec<u8>> = hand["charges"].as_array().unwrap().iter().map(bytes).collect();
        let messages: Vec<Vec<u8>> = hand["messages"].as_array().unwrap().iter().map(bytes).collect();
        assert_eq!(noise::public_bytes(&key(&hand["s_i"])).to_vec(), bytes(&hand["public_i"]));

        // Rust on both sides: the same three messages as Python, byte for byte
        let mut a = NoiseXX::new(true, key(&hand["s_i"]), &prologue, Some(key(&hand["e_i"])), false);
        let mut b = NoiseXX::new(false, key(&hand["s_r"]), &prologue, Some(key(&hand["e_r"])), false);
        let m1 = a.write(&payloads[0]).unwrap();
        assert_eq!(m1, messages[0]);
        assert_eq!(b.read(&m1).unwrap(), payloads[0]);
        let m2 = b.write(&payloads[1]).unwrap();
        assert_eq!(m2, messages[1]);
        assert_eq!(a.read(&m2).unwrap(), payloads[1]);
        assert!(!a.complete() && !b.complete());
        let m3 = a.write(&payloads[2]).unwrap();
        assert_eq!(m3, messages[2]);
        assert_eq!(b.read(&m3).unwrap(), payloads[2]);
        assert!(a.complete() && b.complete());
        assert_eq!(a.handshake_hash().to_vec(), bytes(&hand["empreinte"]));
        assert_eq!(b.handshake_hash().to_vec(), bytes(&hand["empreinte"]));
        assert_eq!(a.remote_static.unwrap().to_vec(), bytes(&hand["public_r"]));
        assert_eq!(b.remote_static.unwrap().to_vec(), bytes(&hand["public_i"]));

        // the session keys: each side encrypts what Python encrypted, and reads the other
        let (mut a_tx, mut a_rx) = (a.send_cipher.take().unwrap(), a.recv_cipher.take().unwrap());
        let (mut b_tx, mut b_rx) = (b.send_cipher.take().unwrap(), b.recv_cipher.take().unwrap());
        for pair in hand["aller"].as_array().unwrap() {
            let (plain, sealed) = (bytes(&pair[0]), bytes(&pair[1]));
            assert_eq!(a_tx.encrypt(b"", &plain).unwrap(), sealed);
            assert_eq!(b_rx.decrypt(b"", &sealed).unwrap(), plain);
        }
        for pair in hand["retour"].as_array().unwrap() {
            let (plain, sealed) = (bytes(&pair[0]), bytes(&pair[1]));
            assert_eq!(b_tx.encrypt(b"", &plain).unwrap(), sealed);
            assert_eq!(a_rx.decrypt(b"", &sealed).unwrap(), plain);
        }
    }
}

#[test]
fn un_message_est_decoupe_en_enregistrements_comme_python() {
    let v = vectors();
    assert_eq!(v["enregistrement"].as_u64().unwrap() as usize, RECORD);
    let key = bytes(&v["trames"]["cle"]);
    let mut tx = CipherState::new(Some(&key));
    let mut inbox = Inbox::new(CipherState::new(Some(&key)));
    let list = v["trames"]["liste"].as_array().unwrap();
    assert!(list.iter().any(|t| t["taille"].as_u64().unwrap() as usize > 2 * RECORD));
    let mut stream = Vec::new();
    let mut sent = Vec::new();
    for frame in list {
        let (mtype, size) = (frame["type"].as_u64().unwrap() as u8, frame["taille"].as_u64().unwrap() as usize);
        let payload = pattern(&bytes(&frame["graine"]), size);
        let sealed = seal(&mut tx, mtype, &payload).unwrap();
        assert_eq!(sealed.len() as u64, frame["octets"].as_u64().unwrap());
        assert_eq!(sealed[..48.min(sealed.len())].to_vec(), bytes(&frame["debut"]));
        assert_eq!(digest32(&sealed), frame["empreinte"].as_str().unwrap());
        stream.extend_from_slice(&sealed);
        sent.push((mtype, payload));
    }
    // the stream arrives in pieces of any size: the same messages come out, in order
    let mut got = Vec::new();
    let mut step = 1usize;
    let mut at = 0;
    while at < stream.len() {
        let end = (at + step).min(stream.len());
        inbox.feed(&stream[at..end]).unwrap();
        while let Some(frame) = inbox.next().unwrap() {
            got.push(frame);
        }
        at = end;
        step = step * 7 % 9973 + 1;
    }
    assert!(!inbox.pending());
    assert_eq!(got, sent);
}

#[test]
fn les_messages_de_l_observateur_sont_ceux_de_python() {
    let v = vectors();
    let hello = &v["messages"]["hello"];
    let genesis: [u8; 32] = bytes(&hello["genese"]).try_into().unwrap();
    assert_eq!(
        hello_payload(hello["chain_id"].as_u64().unwrap() as u32, &genesis, hello["hauteur"].as_u64().unwrap()),
        bytes(&hello["octets"])
    );
    let ask = &v["messages"]["get_blocks"];
    assert_eq!(
        get_blocks_payload(ask["depart"].as_u64().unwrap(), ask["nombre"].as_u64().unwrap() as u32),
        bytes(&ask["octets"])
    );
    assert_eq!(bytes(&v["messages"]["pairs_vide"]), 0u32.to_be_bytes());
    assert_eq!(bytes(&v["messages"]["blocs_vide"]), 0u32.to_be_bytes());
    assert!(read_blocks(&0u32.to_be_bytes()).unwrap().is_empty());
    assert!(read_blocks(&[0, 0, 0, 2, 0, 0, 0, 1]).is_err()); // two blocks announced, none whole
    assert!(read_blocks(&[0, 0]).is_err());
}

// ------------------------------------------------------- the hybrid handshake

fn pair(prologue_a: &[u8], prologue_b: &[u8]) -> (NoiseXX, NoiseXX, [u8; 32], [u8; 32]) {
    let (ka, kb) = (noise::generate_key(), noise::generate_key());
    let (pa, pb) = (noise::public_bytes(&ka), noise::public_bytes(&kb));
    (NoiseXX::new(true, ka, prologue_a, None, true), NoiseXX::new(false, kb, prologue_b, None, true), pa, pb)
}

#[test]
fn la_poignee_de_main_hybride_authentifie_les_deux_cotes() {
    let (mut a, mut b, pa, pb) = pair(b"p", b"p");
    let m1 = a.write(b"").unwrap();
    assert_eq!(m1.len(), noise::DH_LEN + noise::KEM_PUB_LEN); // e, e1 in the clear, no payload
    b.read(&m1).unwrap();
    let m2 = b.write(b"").unwrap();
    assert_eq!(m2.len(), noise::DH_LEN + (noise::KEM_CT_LEN + 16) + (noise::DH_LEN + 16) + 16);
    a.read(&m2).unwrap();
    let m3 = a.write(b"").unwrap();
    assert_eq!(m3.len(), noise::DH_LEN + 16 + 16);
    b.read(&m3).unwrap();
    assert!(a.complete() && b.complete());
    assert_eq!(a.handshake_hash(), b.handshake_hash());
    assert_eq!((a.remote_static.unwrap(), b.remote_static.unwrap()), (pb, pa));
    let secret = b"transfer 100 REGAM";
    let record = a.send_cipher.as_mut().unwrap().encrypt(b"", secret).unwrap();
    assert_eq!(record.len(), secret.len() + 16);
    assert!(!record.windows(secret.len()).any(|w| w == secret));
    assert_eq!(b.recv_cipher.as_mut().unwrap().decrypt(b"", &record).unwrap(), secret);
    // the same record a second time: the counter has moved, it is refused
    assert_eq!(b.recv_cipher.as_mut().unwrap().decrypt(b"", &record), Err(NoiseError("authentication failed")));
    let back = b.send_cipher.as_mut().unwrap().encrypt(b"", b"pong").unwrap();
    assert_eq!(a.recv_cipher.as_mut().unwrap().decrypt(b"", &back).unwrap(), b"pong");
    // a finished handshake writes nothing more
    assert!(a.write(b"").is_err() && b.read(&m3).is_err());
}

#[test]
fn la_poignee_de_main_refuse_ce_qui_doit_l_etre() {
    // another network: the prologue (the genesis hash) is not the same
    let (mut a, mut b, _, _) = pair(b"network-A", b"network-B");
    b.read(&a.write(b"").unwrap()).unwrap();
    assert_eq!(a.read(&b.write(b"").unwrap()), Err(NoiseError("authentication failed")));

    // one byte changed in each message, at several places
    for (which, places) in [(1usize, vec![5usize, 40, 31 + 1184]), (2, vec![0, 33, 32 + 1088 + 20, 1199]), (3, vec![0, 47, 63])] {
        for place in places {
            let (mut a, mut b, _, _) = pair(b"p", b"p");
            let mut m1 = a.write(b"").unwrap();
            if which == 1 {
                m1[place] ^= 1;
            }
            // message 1 has no key yet: the change shows at message 2, read by the initiator
            b.read(&m1).unwrap();
            let mut m2 = match b.write(b"") {
                Ok(m) => m,
                Err(_) => continue, // an ML-KEM key that no longer parses: refused already
            };
            if which == 2 {
                m2[place] ^= 1;
            }
            let read = a.read(&m2);
            if which <= 2 {
                assert!(read.is_err(), "message {which}, octet {place}");
                continue;
            }
            read.unwrap();
            let mut m3 = a.write(b"").unwrap();
            m3[place] ^= 1;
            assert!(b.read(&m3).is_err(), "message 3, octet {place}");
        }
    }

    // out of order, truncated, too long
    let fresh = |initiator| NoiseXX::new(initiator, noise::generate_key(), b"", None, true);
    assert_eq!(fresh(false).write(b"").err(), Some(NoiseError("handshake message out of order")));
    assert_eq!(fresh(true).read(&[0; 64]).err(), Some(NoiseError("handshake message out of order")));
    assert_eq!(fresh(false).read(b"short").err(), Some(NoiseError("truncated handshake")));
    assert_eq!(fresh(false).read(&vec![0; 65536]).err(), Some(NoiseError("handshake message too long")));

    // a low-order public key (all zeros) gives no shared secret: refused
    let mut a = NoiseXX::new(true, noise::generate_key(), b"", None, false);
    a.write(b"").unwrap();
    assert_eq!(a.read(&[0u8; 96]), Err(NoiseError("invalid public key")));

    // the hybrid and the classic handshakes never agree
    let mut a = NoiseXX::new(true, noise::generate_key(), b"p", None, false);
    let mut b = NoiseXX::new(false, noise::generate_key(), b"p", None, true);
    assert!(b.read(&a.write(b"").unwrap()).is_err());
}

// ------------------------------------------------------------ over a real socket

fn listen() -> (TcpListener, String) {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let addr = format!("127.0.0.1:{}", listener.local_addr().unwrap().port());
    (listener, addr)
}

#[test]
fn deux_noeuds_rust_se_parlent_sur_une_vraie_connexion() {
    let (listener, addr) = listen();
    let server_key = noise::generate_key();
    let server_public = noise::public_bytes(&server_key);
    let server = std::thread::spawn(move || {
        let (stream, _) = listener.accept().unwrap();
        let mut link = Link::accept(stream, server_key, b"regam/p2p/1").unwrap();
        loop {
            match link.poll(Duration::from_secs(5)) {
                Ok(Some((mtype, payload))) => link.send(mtype + 1, &payload).unwrap(),
                _ => return link.remote,
            }
        }
    });
    let client_key = noise::generate_key();
    let client_public = noise::public_bytes(&client_key);
    let mut link = Link::connect(&addr, client_key, b"regam/p2p/1", Some(server_public)).unwrap();
    assert_eq!(link.remote, server_public);
    assert!(link.poll(Duration::from_millis(50)).unwrap().is_none()); // nothing yet: no error
    for size in [0usize, 1, 5000, RECORD - 5, RECORD - 4, 5 * RECORD + 3] {
        let payload = pattern(&size.to_be_bytes(), size);
        link.send(MSG_BLOCKS, &payload).unwrap();
        let (mtype, back) = link.poll(Duration::from_secs(10)).unwrap().expect("la réponse");
        assert_eq!((mtype, back), (MSG_BLOCKS + 1, payload));
    }
    drop(link);
    assert_eq!(server.join().unwrap(), client_public);
}

#[test]
fn une_connexion_refuse_le_mauvais_pair_et_l_autre_reseau() {
    // the node that answers does not have the key that was expected there
    let (listener, addr) = listen();
    let server = std::thread::spawn(move || {
        let (stream, _) = listener.accept().unwrap();
        let _ = Link::accept(stream, noise::generate_key(), b"regam/p2p/1");
    });
    let other = noise::public_bytes(&noise::generate_key());
    assert!(matches!(Link::connect(&addr, noise::generate_key(), b"regam/p2p/1", Some(other)), Err(NetError::WrongPeer)));
    server.join().unwrap();

    // a node of another network: the handshake itself fails
    let (listener, addr) = listen();
    let server = std::thread::spawn(move || {
        let (stream, _) = listener.accept().unwrap();
        Link::accept(stream, noise::generate_key(), b"regam/p2p/1 autre").is_err()
    });
    assert!(matches!(Link::connect(&addr, noise::generate_key(), b"regam/p2p/1", None), Err(NetError::Noise(_))));
    assert!(server.join().unwrap());

    // connected to itself (the same node key on both ends)
    let (listener, addr) = listen();
    let raw = [7u8; 32];
    let server = std::thread::spawn(move || {
        let (stream, _) = listener.accept().unwrap();
        matches!(Link::accept(stream, StaticSecret::from(raw), b"p"), Err(NetError::Myself))
    });
    assert!(matches!(Link::connect(&addr, StaticSecret::from(raw), b"p", None), Err(NetError::Myself)));
    assert!(server.join().unwrap());

    // nobody listens there
    let (listener, addr) = listen();
    drop(listener);
    assert!(Link::connect(&addr, noise::generate_key(), b"p", None).is_err());

    // a record changed on the way: the connection is dropped, nothing is delivered
    let key = [9u8; 32];
    let mut tx = CipherState::new(Some(&key));
    let mut sealed = seal(&mut tx, 2, &[1, 2, 3, 4, 5, 6, 7, 8]).unwrap();
    sealed[5] ^= 1;
    let mut inbox = Inbox::new(CipherState::new(Some(&key)));
    assert!(matches!(inbox.feed(&sealed), Err(NetError::Noise(_))));
    // a frame that announces no content, or more than the limit
    for size in [0u32, 33 * 1024 * 1024] {
        let mut tx = CipherState::new(Some(&key));
        let mut record = tx.encrypt(b"", &size.to_be_bytes()).unwrap();
        let mut raw = (record.len() as u16).to_be_bytes().to_vec();
        raw.append(&mut record);
        let mut inbox = Inbox::new(CipherState::new(Some(&key)));
        inbox.feed(&raw).unwrap();
        assert!(matches!(inbox.next(), Err(NetError::BadFrame)));
    }
}
