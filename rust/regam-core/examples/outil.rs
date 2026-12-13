//! Petit outil pour les essais croisés avec Python. Auteur : Aziz Mernissi
//!
//!   outil signe <graine hex> <message hex>   -> clé publique, puis signature (hex)
//!   outil mine <log_n> <graine d'époque hex> <adresse hex>   -> preuve Equihash (hex)
//!   outil part <graine de clé hex> <époque> [<ancre> <dernière époque> <valeur hex>]
//!                                            -> part de la graine du tirage (hex)
//!   outil racine <reprise.ckpt>              -> lit un point de reprise d'un nœud Python et
//!                                               recalcule la racine d'état de son bloc
//!   outil genese <genesis.json>              -> l'empreinte du réseau et ses règles, depuis le
//!                                               même fichier genesis que le nœud Python
//!   outil boucle <gas>                       -> vitesse de la machine RSVM sur une boucle
//!   outil mesure <fichier de vecteurs>       -> vitesses : hachage, signatures, blocs, puzzle

use regam_core::beacon::{self, Onion};
use regam_core::crypto::{self, KeyPair};
use regam_core::polw;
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
        Some("mine") if args.len() == 5 => {
            let seed: [u8; 32] = unhex(&args[3]).try_into().expect("a 32-byte seed");
            let addr: [u8; 32] = unhex(&args[4]).try_into().expect("a 32-byte address");
            println!("{}", hex(&polw::solve2(args[2].parse().expect("log_n"), &seed, &addr, 0)));
        }
        Some("part") if args.len() == 4 || args.len() == 7 => {
            let seed: [u8; 32] = unhex(&args[2]).try_into().expect("a 32-byte seed");
            let onion = (args.len() == 7).then(|| Onion {
                anchor_epoch: args[4].parse().expect("epoch"),
                last_epoch: args[5].parse().expect("epoch"),
                value: unhex(&args[6]).try_into().expect("32 bytes"),
            });
            println!("{}", hex(&beacon::part(&seed, onion.as_ref(), args[3].parse().expect("epoch"))));
        }
        Some("racine") if args.len() == 3 => {
            let data = std::fs::read(&args[2]).expect("checkpoint file");
            let t = Instant::now();
            match regam_core::checkpoint::parse(&data) {
                Ok(mut pic) => {
                    println!("genese {}", hex(&pic.genesis_hash));
                    println!("hauteur {}", pic.height);
                    println!("bloc {}", hex(&pic.tip_hash));
                    println!("comptes {}", pic.state.accounts.len());
                    println!("enregistrements {}", pic.state.records.len());
                    println!("en_circulation {}", pic.state.total_supply);
                    println!("validateurs {}", pic.tip_validators.len());
                    println!("racine_etat {}", hex(&pic.state.root()));
                    println!("duree_ms {:.1}", t.elapsed().as_secs_f64() * 1e3);
                }
                Err(e) => {
                    eprintln!("point de reprise refusé : {e:?}");
                    std::process::exit(1);
                }
            }
        }
        Some("genese") if args.len() == 3 => {
            let text = std::fs::read_to_string(&args[2]).expect("genesis file");
            let made = regam_core::genesis::Genesis::from_json(&text).and_then(|g| regam_core::chain::Chain::new(&g));
            match made {
                Ok(chain) => {
                    let never = |h: u64| if h >= regam_core::rules::NEVER { "jamais".to_string() } else { h.to_string() };
                    let r = &chain.rules;
                    println!("genese {}", hex(&chain.genesis_hash));
                    println!("mainnet {}", if chain.genesis_hash == regam_core::rules::MAINNET_GENESIS { "oui" } else { "non" });
                    println!("comptes {}", chain.state.accounts.len());
                    println!("en_circulation {}", chain.state.total_supply);
                    println!("validateurs {}", chain.validators.len());
                    println!("regle mandate_lock {}", never(r.mandate_lock));
                    println!("regle tokens {}", never(r.tokens));
                    println!("regle contracts {}", never(r.contracts));
                    println!("regle contract_receipts {}", never(r.contract_receipts));
                    println!("regle polw2 {}", never(r.polw2));
                    println!("regle call_tokens {}", never(r.call_tokens));
                }
                Err(e) => {
                    eprintln!("genesis refusé : {e}");
                    std::process::exit(1);
                }
            }
        }
        Some("boucle") if args.len() == 3 => {
            use regam_core::rsvm::{Env, Host, Machine, MemoryBase, Message};
            // PUSH1 0; JUMPDEST; PUSH1 1; ADD; DUP1; POP; PUSH1 2; JUMP : until the gas ends
            let code = vec![0x60, 0, 0x5b, 0x60, 1, 0x01, 0x80, 0x50, 0x60, 2, 0x56];
            let gas: u64 = args[2].parse().expect("gas");
            let base = MemoryBase::default();
            let env = Env { chain_id: 7342, height: 1, timestamp_ms: 0, epoch: 0, origin: [1; 32] };
            let t = Instant::now();
            let mut host = Host::new(&base, env);
            let msg = Message { caller: [1; 32], to: [2; 32], value: Default::default(), data: vec![], gas,
                                code: Some(code), depth: 0 };
            let r = Machine::new(&mut host).call(msg);
            assert!(!r.success && r.gas_left == 0);
            println!("boucle_ms {:.2}", t.elapsed().as_secs_f64() * 1e3);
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
            // the mainnet puzzle: 16 bits per collision
            let (seed, addr) = ([1u8; 32], [2u8; 32]);
            let t = Instant::now();
            let mut proof = Vec::new();
            for start in 0..10u64 {
                proof = polw::solve2(14, &seed, &addr, start * 1000);
            }
            println!("resoudre_equihash_ms {:.1}", t.elapsed().as_secs_f64() * 1e3 / 10.0);
            let start = u64::from_be_bytes(proof[..8].try_into().unwrap()) / 1000 * 1000;
            assert!(start == 9000);
            let t = Instant::now();
            for _ in 0..2000 {
                assert!(polw::verify2(14, &seed, &addr, &proof));
            }
            println!("verifier_equihash_us {:.2}", t.elapsed().as_secs_f64() * 1e6 / 2000.0);
        }
        _ => {
            eprintln!("usage : outil signe|mine|part|racine|genese|boucle|mesure … (voir l'en-tête de rust/regam-core/examples/outil.rs)");
            std::process::exit(2);
        }
    }
}
