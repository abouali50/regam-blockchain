//! Le nœud REGAM en Rust. Auteur : Aziz Mernissi
//!
//!   regam-noeud observe <genesis.json> <hôte:port> [options]
//!
//! Se connecte à un nœud (Python ou Rust), reçoit les blocs avec leurs certificats de
//! finalité, vérifie chacun (certificat, votes, signatures, règles, racine d'état) et suit
//! la chaîne. Il ne vote pas et ne propose pas : il observe.
//!
//!   --reprise <reprise.ckpt>  partir du point de reprise d'un nœud au lieu du genesis ;
//!                             le pair donne le bloc de ce point, qui le vérifie
//!   --pair <clé hex>          la clé de nœud qui doit répondre à cette adresse
//!   --regles <regles.json>    un réseau d'essai dont les règles ne démarrent pas toutes
//!                             au premier bloc ; sans cela, celles du réseau
//!   --blocs <n>               s'arrêter après n blocs suivis en direct
//!   --duree <secondes>        s'arrêter après cette durée (défaut : 60)
//!   --api <hôte:port>         répondre à l'API HTTP d'un nœud (voir api.rs) ; port 0 : un port libre
//!   --tx oui                  accepter les transactions données à l'API (POST /tx), les garder
//!                             en file et les remettre au pair ; sans cela l'API ne fait que lire
//!
//! Une ligne par bloc reçu en direct ; le nombre entre parenthèses est le temps écoulé entre
//! l'heure écrite dans le bloc par celui qui l'a proposé et son arrivée ici, une fois final.
//!
//!   regam-noeud empreinte < bloc
//!
//! Lit un bloc sur l'entrée standard, écrit sa hauteur et son empreinte.

use regam_core::genesis::Genesis;
use regam_core::rules::Rules;
use regam_noeud::observer::{Observer, Stop};
use std::io::Write;
use std::time::{Duration, Instant};

fn hex(b: &[u8]) -> String {
    b.iter().map(|x| format!("{x:02x}")).collect()
}

fn unhex32(s: &str) -> Result<[u8; 32], String> {
    if s.len() != 64 || !s.is_ascii() {
        return Err("une clé de nœud fait 64 chiffres hexadécimaux".into());
    }
    let mut out = [0u8; 32];
    for (i, byte) in out.iter_mut().enumerate() {
        *byte = u8::from_str_radix(&s[2 * i..2 * i + 2], 16).map_err(|_| "clé de nœud illisible".to_string())?;
    }
    Ok(out)
}

fn observe(args: &[String]) -> Result<(), String> {
    let genesis = Genesis::from_json(&std::fs::read_to_string(&args[0]).map_err(|e| format!("{} : {e}", args[0]))?)?;
    let addr = &args[1];
    let (mut picture, mut rules, mut expected, mut want_live, mut duration) = (None, None, None, None, 60u64);
    let (mut api, mut accept_tx) = (None, false);
    let mut rest = args[2..].iter();
    while let Some(option) = rest.next() {
        let value = rest.next().ok_or(format!("{option} attend une valeur"))?;
        match option.as_str() {
            "--reprise" => {
                let data = std::fs::read(value).map_err(|e| format!("{value} : {e}"))?;
                picture = Some(regam_core::checkpoint::parse(&data).map_err(|e| format!("point de reprise refusé : {e:?}"))?);
            }
            "--pair" => expected = Some(unhex32(value)?),
            "--regles" => rules = Some(Rules::from_json(&std::fs::read_to_string(value).map_err(|e| format!("{value} : {e}"))?)?),
            "--blocs" => want_live = Some(value.parse::<u64>().map_err(|_| "--blocs attend un nombre")?),
            "--duree" => duration = value.parse().map_err(|_| "--duree attend des secondes")?,
            "--api" => api = Some(std::net::TcpListener::bind(value).map_err(|e| format!("API sur {value} : {e}"))?),
            "--tx" => accept_tx = value == "oui",
            other => return Err(format!("option inconnue : {other}")),
        }
    }
    let from_picture = picture.as_ref().map(|p| p.height);
    let mut node = Observer::start(&genesis, rules, picture, addr, expected).map_err(|e| e.to_string())?;
    println!("genese {}", hex(&node.lock().chain.genesis_hash));
    println!("pair {addr} cle {} hauteur {}", hex(node.peer_key()), node.peer_height);
    match from_picture {
        Some(h) => println!("depart {h} (point de reprise vérifié : racine d'état et certificat du bloc {h})"),
        None => println!("depart 0 (genesis)"),
    }
    let (started, start_height) = (Instant::now(), node.lock().chain.height());
    if let Some(listener) = api {
        node.lock().accept_tx = accept_tx;
        let at = listener.local_addr().map_err(|e| e.to_string())?;
        println!("api {at} ({})", if accept_tx { "lecture et transactions" } else { "lecture seule" });
        regam_noeud::api::serve(listener, node.ledger.clone());
    }
    let _ = std::io::stdout().flush();
    let (mut last_progress, mut worst_delay) = (Instant::now(), 0i64);
    let mut failure: Option<Stop> = None;
    while started.elapsed() < Duration::from_secs(duration) && want_live.is_none_or(|n| node.live < n) {
        let mut on_block = |seen: regam_noeud::observer::Seen| {
            let hdr = &seen.block.header;
            if seen.live {
                worst_delay = worst_delay.max(seen.delay_ms);
                println!(
                    "bloc {} {} tx={} signatures={} en direct ({:+.1} s)",
                    hdr.height,
                    &hex(&seen.block.hash())[..16],
                    seen.block.txs.len(),
                    seen.signatures,
                    seen.delay_ms as f64 / 1000.0
                );
            } else if last_progress.elapsed() > Duration::from_secs(5) {
                last_progress = Instant::now();
                println!("  rattrapage : bloc {}", hdr.height);
            }
            let _ = std::io::stdout().flush();
        };
        if let Err(e) = node.step(Duration::from_millis(200), &mut on_block) {
            failure = Some(e);
            break;
        }
    }
    let ledger = node.lock();
    println!("blocs {}", ledger.chain.height() - start_height);
    println!("en_direct {}", node.live);
    println!("pointe {} {}", ledger.chain.height(), hex(&ledger.chain.tip_hash));
    println!("racine_etat {}", hex(&ledger.chain.tip.state_root));
    println!("validateurs {}", ledger.chain.validators.len());
    println!("file {} (transactions entendues du pair et prises : {})", ledger.mempool.len(), node.heard);
    println!("duree_s {:.1}", started.elapsed().as_secs_f64());
    if let Some(e) = failure {
        return Err(e.to_string());
    }
    if !ledger.chain.state.check_supply() {
        return Err("masse monétaire incohérente".into());
    }
    if node.followed == 0 {
        return Err("aucun bloc reçu du pair pendant l'observation".into());
    }
    // The delay of a live block: from the time written in it by its proposer (before the
    // votes) to its arrival here, once final. It includes the time of the vote itself.
    println!(
        "RÉUSSI : {} blocs reçus par le réseau chiffré et vérifiés par Rust, dont {} en direct ; \
         au plus {:.1} s entre l'heure d'un bloc et son arrivée",
        node.followed,
        node.live,
        worst_delay as f64 / 1000.0
    );
    Ok(())
}

/// For the cross tests: accept one connection on a local port, answer the
/// handshake, then send back every message with its type raised by one.
fn essai_reponse(args: &[String]) -> Result<(), String> {
    use regam_noeud::{noise, wire::Link};
    let prologue: Vec<u8> = (0..args[0].len() / 2).map(|i| u8::from_str_radix(&args[0][2 * i..2 * i + 2], 16).unwrap_or(0)).collect();
    let listener = std::net::TcpListener::bind("127.0.0.1:0").map_err(|e| e.to_string())?;
    let key = noise::generate_key();
    println!("port {}", listener.local_addr().map_err(|e| e.to_string())?.port());
    println!("cle {}", hex(&noise::public_bytes(&key)));
    let _ = std::io::stdout().flush();
    let (stream, _) = listener.accept().map_err(|e| e.to_string())?;
    let mut link = Link::accept(stream, key, &prologue).map_err(|e| e.to_string())?;
    println!("pair {}", hex(&link.remote));
    let _ = std::io::stdout().flush();
    loop {
        match link.poll(Duration::from_secs(10)) {
            Ok(Some((mtype, payload))) => link.send(mtype + 1, &payload).map_err(|e| e.to_string())?,
            Ok(None) | Err(_) => return Ok(()),
        }
    }
}

/// A block read on the standard input: its height and its hash, as Rust computes them.
/// The server script hands it the block a node wrote in its database, to compare it
/// with the last block the observer followed.
fn empreinte() -> Result<(), String> {
    use std::io::Read;
    let mut raw = Vec::new();
    std::io::stdin().read_to_end(&mut raw).map_err(|e| e.to_string())?;
    let block = regam_core::Block::decode(&raw).map_err(|_| "bloc illisible".to_string())?;
    println!("{} {}", block.header.height, hex(&block.hash()));
    Ok(())
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let done = match args.get(1).map(String::as_str) {
        Some("observe") if args.len() >= 4 => observe(&args[2..]),
        Some("empreinte") if args.len() == 2 => empreinte(),
        Some("essai-reponse") if args.len() == 3 => essai_reponse(&args[2..]),
        _ => {
            eprintln!(
                "usage : regam-noeud observe <genesis.json> <hôte:port> [--reprise f] [--pair clé] \
                 [--regles f] [--blocs n] [--duree s] [--api hôte:port] [--tx oui]"
            );
            std::process::exit(2);
        }
    };
    if let Err(e) = done {
        println!("ÉCHEC : {e}");
        std::process::exit(1);
    }
}
