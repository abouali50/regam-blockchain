//! The encrypted transport and the frames of the Rust node against the Python
//! reference (vectors written by rust/vecteurs_reseau.py), then what the transport
//! must refuse. Auteur : Aziz Mernissi

use regam_noeud::noise::{self, hkdf, CipherState, NoiseError, NoiseXX};
use regam_noeud::observer::{get_blocks_payload, hello_payload, read_blocks};
use regam_noeud::pqauth::{self, Auth, Mode, Pins, Refusal};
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
        // what the payload of each message is bound to (what a post-quantum proof signs):
        // handed to the one that writes, kept by the one that reads, the same as in Python
        let bound: Vec<Vec<u8>> = hand["liees"].as_array().unwrap().iter().map(bytes).collect();
        let mut seen = Vec::new();
        let m1 = a.write_with(|t| { seen.push(t.to_vec()); payloads[0].clone() }).unwrap();
        assert_eq!(m1, messages[0]);
        assert_eq!(b.read(&m1).unwrap(), payloads[0]);
        assert_eq!(b.payload_hash.unwrap().to_vec(), bound[0]);
        let m2 = b.write_with(|t| { seen.push(t.to_vec()); payloads[1].clone() }).unwrap();
        assert_eq!(m2, messages[1]);
        assert_eq!(a.read(&m2).unwrap(), payloads[1]);
        assert_eq!(a.payload_hash.unwrap().to_vec(), bound[1]);
        assert!(!a.complete() && !b.complete());
        let m3 = a.write_with(|t| { seen.push(t.to_vec()); payloads[2].clone() }).unwrap();
        assert_eq!(m3, messages[2]);
        assert_eq!(b.read(&m3).unwrap(), payloads[2]);
        assert_eq!(b.payload_hash.unwrap().to_vec(), bound[2]);
        assert_eq!(seen, bound);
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
        let mut link = Link::accept(stream, server_key, b"regam/p2p/1", &Auth::fresh()).unwrap();
        loop {
            match link.poll(Duration::from_secs(5)) {
                Ok(Some((mtype, payload))) => link.send(mtype + 1, &payload).unwrap(),
                _ => return link.remote,
            }
        }
    });
    let client_key = noise::generate_key();
    let client_public = noise::public_bytes(&client_key);
    let mut link = Link::connect(&addr, client_key, b"regam/p2p/1", Some(server_public), &Auth::fresh()).unwrap();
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
        let _ = Link::accept(stream, noise::generate_key(), b"regam/p2p/1", &Auth::fresh());
    });
    let other = noise::public_bytes(&noise::generate_key());
    assert!(matches!(Link::connect(&addr, noise::generate_key(), b"regam/p2p/1", Some(other), &Auth::fresh()), Err(NetError::WrongPeer)));
    server.join().unwrap();

    // a node of another network: the handshake itself fails
    let (listener, addr) = listen();
    let server = std::thread::spawn(move || {
        let (stream, _) = listener.accept().unwrap();
        Link::accept(stream, noise::generate_key(), b"regam/p2p/1 autre", &Auth::fresh()).is_err()
    });
    assert!(matches!(Link::connect(&addr, noise::generate_key(), b"regam/p2p/1", None, &Auth::fresh()), Err(NetError::Noise(_))));
    assert!(server.join().unwrap());

    // connected to itself (the same node key on both ends)
    let (listener, addr) = listen();
    let raw = [7u8; 32];
    let server = std::thread::spawn(move || {
        let (stream, _) = listener.accept().unwrap();
        matches!(Link::accept(stream, StaticSecret::from(raw), b"p", &Auth::fresh()), Err(NetError::Myself))
    });
    assert!(matches!(Link::connect(&addr, StaticSecret::from(raw), b"p", None, &Auth::fresh()), Err(NetError::Myself)));
    assert!(server.join().unwrap());

    // nobody listens there
    let (listener, addr) = listen();
    drop(listener);
    assert!(Link::connect(&addr, noise::generate_key(), b"p", None, &Auth::fresh()).is_err());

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

// ------------------------------------- the post-quantum proof of a node's identity

#[test]
fn la_preuve_post_quantique_est_celle_de_python() {
    let v = vectors();
    assert_eq!(v["preuves"]["taille"].as_u64().unwrap() as usize, pqauth::PROOF_LEN);
    let proofs = v["preuves"]["liste"].as_array().unwrap();
    assert!(proofs.len() >= 3);
    for case in proofs {
        let seed: [u8; 32] = bytes(&case["graine"]).try_into().unwrap();
        let key = regam_core::crypto::KeyPair::from_seed(&seed);
        let node_key: [u8; 32] = bytes(&case["cle_noeud"]).try_into().unwrap();
        let (initiator, bound) = (case["initiateur"].as_bool().unwrap(), bytes(&case["liee"]));
        assert_eq!(key.public, bytes(&case["publique"]));
        assert_eq!(pqauth::fingerprint(&key.public).to_vec(), bytes(&case["empreinte"]));
        assert_eq!(pqauth::signed(initiator, &bound, &node_key).to_vec(), bytes(&case["signe"]));
        // a proof made by Python: accepted, and it proves that key
        let proof = bytes(&case["preuve"]);
        assert_eq!(pqauth::check_proof(&proof, initiator, &bound, &node_key), Ok(Some(key.public.clone())));
        // the same proof for another handshake, in the other role, for another node key
        let mut other = bound.clone();
        other[0] ^= 1;
        for (role, bound, node) in [(initiator, &other, node_key), (!initiator, &bound, node_key), (initiator, &bound, [0u8; 32])] {
            assert!(matches!(pqauth::check_proof(&proof, role, bound, &node), Err(Refusal::BadProof(_))));
        }
        // what Python refuses, Rust refuses
        let refused = case["refusees"].as_object().unwrap();
        assert!(refused.len() >= 5);
        for (name, damaged) in refused {
            assert!(matches!(pqauth::check_proof(&bytes(damaged), initiator, &bound, &node_key), Err(Refusal::BadProof(_))), "{name}");
        }
        // a proof made here: the same size, the same key, and it verifies
        let mine = pqauth::make_proof(&key, initiator, &bound, &node_key);
        assert_eq!((mine.len(), mine[0]), (pqauth::PROOF_LEN, 1));
        assert_eq!(pqauth::check_proof(&mine, initiator, &bound, &node_key), Ok(Some(key.public.clone())));
        // no payload at all is a node of the version before, never an error
        assert_eq!(pqauth::check_proof(b"", initiator, &bound, &node_key), Ok(None));
    }
}

/// One connection between a node that answers with `server` and one that calls with
/// `client`: what each side says of the other.
fn meet(server_key: StaticSecret, server: Auth, client_key: StaticSecret, client: &Auth) -> (Result<Option<[u8; 32]>, NetError>, Result<Option<[u8; 32]>, NetError>) {
    let (listener, addr) = listen();
    let expected = noise::public_bytes(&server_key);
    let answering = std::thread::spawn(move || {
        let (stream, _) = listener.accept().unwrap();
        Link::accept(stream, server_key, b"regam/p2p/1", &server).map(|link| link.remote_pq)
    });
    let called = Link::connect(&addr, client_key, b"regam/p2p/1", Some(expected), client).map(|link| link.remote_pq);
    (answering.join().unwrap(), called)
}

fn raw_key(n: u8) -> StaticSecret {
    StaticSecret::from([n; 32])
}

#[test]
fn deux_noeuds_prouvent_leurs_deux_cles_et_celui_qui_appelle_s_en_souvient() {
    let (server, client) = (Auth::fresh(), Auth::fresh());
    let server_node = noise::public_bytes(&raw_key(1));
    let (seen_by_server, seen_by_client) = meet(raw_key(1), server.clone(), raw_key(2), &client);
    assert_eq!(seen_by_client.unwrap(), server.id());
    assert_eq!(seen_by_server.unwrap(), client.id());
    assert!(server.id().is_some() && server.id() != client.id());
    // the one that chose to reach the other remembers its key; the other does not
    assert_eq!(client.pin_of(&server_node), server.id());
    assert_eq!(server.pin_of(&noise::public_bytes(&raw_key(2))), None);
}

#[test]
fn la_cle_x25519_d_un_noeud_ne_suffit_pas_pour_se_faire_passer_pour_lui() {
    // the client knows the node: it reached it once
    for mode in [Mode::Learn, Mode::Pinned, Mode::Required] {
        let mut client = Auth::fresh();
        client.mode = mode;
        let real = Auth::fresh();
        assert!(meet(raw_key(1), real.clone(), raw_key(2), &client).1.is_ok());
        // the same X25519 node key, another post-quantum key: refused, except in `learn`
        // which refuses nobody (it protects nothing: the next lines) and says so in a note
        let other = Auth::fresh();
        let (_, client_side) = meet(raw_key(1), other.clone(), raw_key(2), &client);
        match mode {
            Mode::Learn => {
                assert_eq!(client_side.unwrap(), other.id());
                let notes = client.notes().join("\n");
                assert!(notes.contains("ATTENTION") && notes.contains("une autre clé post-quantique"), "{notes}");
            }
            _ => assert!(matches!(client_side, Err(NetError::Pq(Refusal::OtherKey))), "{mode:?}"),
        }
        // what the client remembers of the node did not move
        assert_eq!(client.pin_of(&noise::public_bytes(&raw_key(1))), real.id());
        // the same X25519 node key and no proof at all
        let (_, client_side) = meet(raw_key(1), Auth::none(), raw_key(2), &client);
        match mode {
            Mode::Learn => assert_eq!(client_side.unwrap(), None),
            Mode::Pinned => assert!(matches!(client_side, Err(NetError::Pq(Refusal::Withdrawn)))),
            Mode::Required => assert!(matches!(client_side, Err(NetError::Pq(Refusal::NoProof)))),
        }
        // the real node again: still itself
        assert_eq!(meet(raw_key(1), real.clone(), raw_key(2), &client).1.unwrap(), real.id());
    }
}

#[test]
fn les_noeuds_d_avant_et_les_nouveaux_se_parlent_sauf_si_la_preuve_est_exigee() {
    // a node of the version before on either side: connected, nothing proven, nothing remembered
    let new = Auth::fresh();
    let (server_side, client_side) = meet(raw_key(1), Auth::none(), raw_key(2), &new);
    assert_eq!((server_side.unwrap(), client_side.unwrap()), (None, None));
    assert_eq!(new.pin_of(&noise::public_bytes(&raw_key(1))), None);
    let (server_side, client_side) = meet(raw_key(1), new.clone(), raw_key(2), &Auth::none());
    assert_eq!((server_side.unwrap(), client_side.unwrap()), (None, None));
    // a node that requires the proof: refused when it answers, refused when it calls
    let mut strict = Auth::fresh();
    strict.mode = Mode::Required;
    let (server_side, _) = meet(raw_key(1), strict.clone(), raw_key(2), &Auth::none());
    assert!(matches!(server_side, Err(NetError::Pq(Refusal::NoProof))));
    let (_, client_side) = meet(raw_key(1), Auth::none(), raw_key(2), &strict);
    assert!(matches!(client_side, Err(NetError::Pq(Refusal::NoProof))));
    // ... and it admits a node that proves its key
    let (server_side, client_side) = meet(raw_key(1), strict.clone(), raw_key(2), &Auth::fresh());
    assert!(server_side.unwrap().is_some() && client_side.unwrap() == strict.id());
}

#[test]
fn ce_que_l_operateur_a_ecrit_l_emporte_et_le_dossier_garde_les_cles() {
    let folder = std::env::temp_dir().join(format!("regam-pq-{}-{:?}", std::process::id(), std::thread::current().id()));
    let _ = std::fs::remove_dir_all(&folder);
    std::fs::create_dir_all(&folder).unwrap();
    let folder = folder.to_str().unwrap().to_string();
    // the key of the node: made once, the same at the next start, readable by its owner only
    let key = pqauth::load_or_create_key(&folder).unwrap();
    assert_eq!(pqauth::load_or_create_key(&folder).unwrap().public, key.public);
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let mode = std::fs::metadata(format!("{folder}/node_pq_key.json")).unwrap().permissions().mode();
        assert_eq!(mode & 0o777, 0o600);
    }
    // what is learned is on the disk, in the file a Python node writes
    let path = format!("{folder}/pq_pins.json");
    let (node, pin) = ([1u8; 32], [2u8; 32]);
    let mut pins = Pins::new(Some(path.clone()), Default::default()).unwrap();
    assert!(pins.learn(&node, &pin) && !pins.learn(&node, &[3u8; 32]));
    assert_eq!(pins.origin(&node), Some("learned"));
    let (fixed, learned) = pqauth::decode_pins(&std::fs::read(&path).unwrap()).unwrap();
    assert!(fixed.is_empty() && learned == std::collections::HashMap::from([(node, pin)]));
    assert_eq!(Pins::new(Some(path.clone()), Default::default()).unwrap().get(&node), Some(pin));
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        assert_eq!(std::fs::metadata(&path).unwrap().permissions().mode() & 0o777, 0o600);
    }
    // a pin given by the operator when the node starts wins over a learned one
    let config = std::collections::HashMap::from([(node, [9u8; 32])]);
    let given = Pins::new(Some(path.clone()), config).unwrap();
    assert_eq!((given.get(&node), given.origin(&node)), (Some([9u8; 32]), Some("config")));
    // a damaged file is not an empty file, and a link is never followed
    std::fs::write(&path, "{not json").unwrap();
    assert!(Pins::new(Some(path.clone()), Default::default()).err().unwrap().contains("illisible"));
    assert_eq!(std::fs::read_to_string(&path).unwrap(), "{not json");
    #[cfg(unix)]
    {
        std::fs::remove_file(&path).unwrap();
        std::fs::write(format!("{folder}/ailleurs.json"), "{}").unwrap();
        std::os::unix::fs::symlink(format!("{folder}/ailleurs.json"), &path).unwrap();
        assert!(Pins::new(Some(path.clone()), Default::default()).is_err());
        std::fs::remove_file(format!("{folder}/node_pq_key.json")).unwrap();
        std::os::unix::fs::symlink(format!("{folder}/ailleurs.json"), format!("{folder}/node_pq_key.json")).unwrap();
        assert!(pqauth::load_or_create_key(&folder).err().unwrap().contains("illisible"));
    }
    let _ = std::fs::remove_dir_all(&folder);

    // a pin fixed for a node key: the node that answers with another key is refused at
    // the first connection, nothing has to be learned first
    let mut client = Auth::fresh();
    client.mode = Mode::Pinned;
    client.fix(std::collections::HashMap::from([(noise::public_bytes(&raw_key(1)), [7u8; 32])]));
    assert!(matches!(meet(raw_key(1), Auth::fresh(), raw_key(2), &client).1, Err(NetError::Pq(Refusal::OtherKey))));
}

fn temp_folder(name: &str) -> String {
    let folder = std::env::temp_dir().join(format!("regam-pq-{name}-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&folder);
    std::fs::create_dir_all(&folder).unwrap();
    folder.to_str().unwrap().to_string()
}

fn table(v: &Value) -> std::collections::HashMap<[u8; 32], [u8; 32]> {
    v.as_object().unwrap().iter().map(|(k, pin)| (hex::decode(k).unwrap().try_into().unwrap(), bytes(pin).try_into().unwrap())).collect()
}

#[test]
fn ce_qu_un_noeud_decide_d_un_pair_est_ce_que_python_decide() {
    let v = vectors();
    let cases = v["admissions"].as_array().unwrap();
    assert_eq!(cases.len(), 18);
    let mut seen = std::collections::HashSet::new();
    for case in cases {
        let mode = Mode::parse(case["mode"].as_str().unwrap()).unwrap();
        let pin = |v: &Value| v.as_str().map(|_| -> [u8; 32] { bytes(v).try_into().unwrap() });
        let (pinned, proved) = (pin(&case["retenue"]), pin(&case["prouvee"]));
        let verdict = pqauth::decide(mode, pinned.as_ref(), proved.as_ref());
        assert_eq!(verdict.name(), case["verdict"].as_str().unwrap(), "{case}");
        seen.insert(verdict.name());
        // `learn` refuses nobody
        assert!(mode != Mode::Learn || verdict.name().starts_with("accept"), "{case}");
    }
    assert_eq!(seen.len(), 6);
}

#[test]
fn le_fichier_des_empreintes_est_lu_refuse_et_ecrit_comme_python() {
    let v = vectors();
    let e = &v["empreintes"];
    assert_eq!(e["version"].as_u64(), Some(pqauth::PINS_VERSION));
    assert_eq!(e["maximum"].as_u64(), Some(pqauth::MAX_LEARNED as u64));
    for entry in e["lus"].as_array().unwrap() {
        let (fixed, learned) = pqauth::decode_pins(entry["octets"].as_str().unwrap().as_bytes()).unwrap_or_else(|why| panic!("{} : {why}", entry["nom"]));
        assert_eq!((fixed, learned), (table(&entry["fixed"]), table(&entry["learned"])), "{}", entry["nom"]);
    }
    assert!(e["refuses"].as_object().unwrap().len() >= 10);
    for (name, text) in e["refuses"].as_object().unwrap() {
        assert!(pqauth::decode_pins(text.as_str().unwrap().as_bytes()).is_err(), "{name}");
    }
    // the same pins, the same bytes: whichever node writes the file, it is the same file
    for entry in &e["lus"].as_array().unwrap()[..2] {
        let written = pqauth::encode_pins(&table(&entry["fixed"]), &table(&entry["learned"]));
        assert_eq!(String::from_utf8(written).unwrap(), entry["octets"].as_str().unwrap(), "{}", entry["nom"]);
    }
}

#[test]
fn ce_que_l_operateur_fixe_ou_retire_compte_tout_de_suite() {
    let folder = temp_folder("vivant");
    let path = format!("{folder}/pq_pins.json");
    let write = |fixed: &[([u8; 32], [u8; 32])], learned: &[([u8; 32], [u8; 32])]| {
        // (as the operator's command does: a new file put in place of the old one)
        let tmp = format!("{path}.essai");
        std::fs::write(&tmp, pqauth::encode_pins(&fixed.iter().copied().collect(), &learned.iter().copied().collect())).unwrap();
        std::fs::rename(&tmp, &path).unwrap();
    };
    let (a, b, c) = ([1u8; 32], [2u8; 32], [3u8; 32]);
    let mut node = Pins::new(Some(path.clone()), Default::default()).unwrap();
    assert!(node.learn(&a, &[10u8; 32]) && node.learn(&b, &[20u8; 32]));
    // the command forgets A and fixes C: the node still has its own view, until it looks
    write(&[(c, [30u8; 32])], &[(b, [20u8; 32])]);
    assert_eq!((node.get(&a), node.get(&c)), (Some([10u8; 32]), None));
    node.refresh();
    assert_eq!((node.get(&a), node.get(&b), node.get(&c)), (None, Some([20u8; 32]), Some([30u8; 32])));
    assert_eq!(node.origin(&c), Some("fixed"));
    // without that look, a change the node makes still starts from the file
    let mut other = Pins::new(Some(path.clone()), Default::default()).unwrap();
    write(&[(c, [30u8; 32])], &[]);
    assert!(other.learn(&a, &[11u8; 32]));
    let (fixed, learned) = pqauth::decode_pins(&std::fs::read(&path).unwrap()).unwrap();
    assert!(fixed == [(c, [30u8; 32])].into_iter().collect() && learned == [(a, [11u8; 32])].into_iter().collect());
    assert_eq!(other.get(&b), None);
    // the operator fixed a pin at the very moment the node was about to learn another one
    write(&[(c, [30u8; 32]), (b, [21u8; 32])], &[(a, [11u8; 32])]);
    assert!(!other.learn(&b, &[22u8; 32]));
    assert_eq!(other.get(&b), Some([21u8; 32]));
    // a file that cannot be read changes nothing
    std::fs::write(&path, "{").unwrap();
    node.refresh();
    assert_eq!(node.get(&c), Some([30u8; 32]));
    // ... and a pin learned meanwhile stays in memory: the damaged file is not replaced
    assert!(node.learn(&[4u8; 32], &[40u8; 32]));
    assert_eq!(std::fs::read_to_string(&path).unwrap(), "{");
    // the file removed by the operator: the node forgets with it, and writes what waited
    std::fs::remove_file(&path).unwrap();
    node.refresh();
    assert_eq!((node.get(&c), node.get(&[4u8; 32])), (None, Some([40u8; 32])));
    let _ = std::fs::remove_dir_all(&folder);

    // in a real connection: a rotation fixed by the operator lets the node in again,
    // and the key it showed before is refused from then on
    let folder = temp_folder("rotation");
    let path = format!("{folder}/pq_pins.json");
    let client = Auth::new(pqauth::load_or_create_key(&folder).unwrap(), Mode::Pinned, Pins::new(Some(path.clone()), Default::default()).unwrap());
    let (before, after) = (Auth::fresh(), Auth::fresh());
    let server = noise::public_bytes(&raw_key(1));
    assert!(meet(raw_key(1), before.clone(), raw_key(2), &client).1.is_ok());
    assert_eq!(client.pin_of(&server), before.id());
    assert!(matches!(meet(raw_key(1), after.clone(), raw_key(2), &client).1, Err(NetError::Pq(Refusal::OtherKey))));
    let tmp = format!("{path}.essai");
    std::fs::write(&tmp, pqauth::encode_pins(&[(server, after.id().unwrap())].into_iter().collect(), &Default::default())).unwrap();
    std::fs::rename(&tmp, &path).unwrap();
    assert!(meet(raw_key(1), after.clone(), raw_key(2), &client).1.is_ok());
    assert_eq!(client.origin_of(&server), Some("fixed"));
    assert!(matches!(meet(raw_key(1), before, raw_key(2), &client).1, Err(NetError::Pq(Refusal::OtherKey))));
    // the operator forgets it: in `pinned`, a node of the version before is let in again
    std::fs::remove_file(&path).unwrap();
    assert!(meet(raw_key(1), Auth::none(), raw_key(2), &client).1.is_ok());
    assert!(!client.notes().is_empty());
    let _ = std::fs::remove_dir_all(&folder);
}

#[test]
fn les_pairs_configures_sont_toujours_retenus() {
    // Strangers filled the list: a configured peer that shows its key later is remembered.
    let folder = temp_folder("priorite");
    let path = format!("{folder}/pq_pins.json");
    let strangers: std::collections::HashMap<[u8; 32], [u8; 32]> = (0..pqauth::MAX_LEARNED as u32)
        .map(|i| {
            let mut key = [0xEEu8; 32];
            key[..4].copy_from_slice(&i.to_be_bytes());
            (key, [9u8; 32])
        })
        .collect();
    std::fs::write(&path, pqauth::encode_pins(&Default::default(), &strangers)).unwrap();
    let mut pins = Pins::new(Some(path.clone()), Default::default()).unwrap();
    let (configured, late) = ([1u8; 32], [2u8; 32]);
    pins.priority.insert(configured);
    assert!(!pins.learn(&late, &[5u8; 32]), "full for a stranger");
    assert!(pins.learn(&configured, &[6u8; 32]), "never full for a configured peer");
    let (_, learned) = pqauth::decode_pins(&std::fs::read(&path).unwrap()).unwrap();
    assert_eq!(learned.len(), pqauth::MAX_LEARNED + 1);
    assert_eq!(learned.get(&configured), Some(&[6u8; 32]));
    assert_eq!(pins.get(&late), None);
    let _ = std::fs::remove_dir_all(&folder);

    // in a real connection: the node that answers does not remember a stranger that
    // calls once, and always remembers a caller that is one of its configured peers
    let (server, caller) = (Auth::fresh(), Auth::fresh());
    let caller_key = noise::public_bytes(&raw_key(2));
    assert!(meet(raw_key(1), server.clone(), raw_key(2), &caller).0.is_ok());
    assert_eq!(server.pin_of(&caller_key), None);
    server.prefer([caller_key]);
    assert!(meet(raw_key(1), server.clone(), raw_key(2), &caller).0.is_ok());
    assert_eq!(server.pin_of(&caller_key), caller.id());
    assert!(server.notes().iter().any(|line| line.contains("retenue")));
}
