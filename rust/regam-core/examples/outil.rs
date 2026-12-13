//! Petit outil pour les essais croisés avec Python. Auteur : Aziz Mernissi
//!
//!   outil signe <graine hex> <message hex>   -> clé publique, puis signature (hex)
//!   outil mesure <fichier de vecteurs>       -> vitesses : hachage, signatures, blocs

use regam_core::crypto::{self, KeyPair};
use regam_core::Block;
use std::time::Instant;

fn unhex(s: &str) -> Vec<u8> {
    (0..s.len() / 2).map(|i| u8::from_str_radix(&s[2 * i..2 * i + 2], 16).expect("hex")).collect()
}

fn hex(b: &[u8]) -> String {
    b.iter().map(|x| format!("{x:02x}")).collect()
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    match args.get(1).map(String::as_str) {
        Some("signe") if args.len() == 4 => {
            let seed: [u8; 32] = unhex(&args[2]).try_into().expect("a 32-byte seed");
            let kp = KeyPair::from_seed(&seed);
            println!("{}", hex(&kp.public));
            println!("{}", hex(&kp.sign(&unhex(&args[3]))));
        }
        Some("mesure") if args.len() == 3 => {
            let text = std::fs::read_to_string(&args[2]).expect("vector file");
            // the first block of the file, found without a JSON library
            let at = text.find("\"blocks\":[{\"hex\":\"").expect("blocks") + 18;
            let raw = unhex(&text[at..at + text[at..].find('"').unwrap()]);
            let block = Block::decode(&raw).expect("block");
            let n = 200;
            let t = Instant::now();
            for _ in 0..n {
                Block::decode(&raw).unwrap();
            }
            println!("decoder_bloc_us {:.1}", t.elapsed().as_secs_f64() * 1e6 / n as f64);
            let tx = &block.txs[0];
            let t = Instant::now();
            for _ in 0..n {
                assert!(tx.verify_signature());
            }
            println!("verifier_signature_us {:.1}", t.elapsed().as_secs_f64() * 1e6 / n as f64);
            let data = vec![7u8; 5000];
            let t = Instant::now();
            for _ in 0..20_000 {
                crypto::h(b"regam/tx", &[&data]);
            }
            println!("hacher_5ko_us {:.2}", t.elapsed().as_secs_f64() * 1e6 / 20_000.0);
        }
        _ => {
            eprintln!("usage : outil signe <graine hex> <message hex> | outil mesure <vecteurs.json>");
            std::process::exit(2);
        }
    }
}
