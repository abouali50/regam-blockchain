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
//!   regam-noeud valide <genesis.json> --pair <hôte:port> [--pair …] [options]
//!
//! Le nœud qui prend part au consensus, sur un réseau local seulement (étape 5c, deuxième
//! temps) : il suit la chaîne avec plusieurs pairs, fait suivre ce qu'il a vérifié et, avec
//! une clé de validateur d'essai, propose et vote. Il refuse le mainnet et tout réseau qui
//! porte son numéro, et tout pair qui n'est pas sur cette machine.
//!
//!   --pair <hôte:port[@clé]>  un pair à appeler (plusieurs fois) ; @clé : sa clé de nœud attendue
//!   --cle <fichier>           la clé du validateur (le fichier d'un nœud Python) ; sans elle
//!                             le nœud suit sans jamais signer
//!   --dossier <dossier>       où sont gardés ce que le validateur a signé (sign_state.json,
//!                             écrit avant que le vote ne parte) et la clé de nœud ; exigé avec --cle.
//!                             Un seul nœud par dossier : un second, lancé sur le même dossier
//!                             (donc la même clé), refuse de démarrer avant d'avoir rien lu
//!   --ecoute <hôte:port>      accepter aussi les connexions (port 0 : un port libre)
//!   --delais <a,b,c,d,e>      en secondes : pause entre deux blocs, attente d'une proposition,
//!                             des votes, des engagements, période des échos ; sans cela,
//!                             ceux d'un nœud Python lancé par `regam node` sur ce réseau
//!   --minage non              ne pas miner le ticket de chaque époque
//!   --blocs <n>               s'arrêter après n blocs rendus finals par ce nœud
//!   --mesure <fichier>        noter, bloc après bloc, où passent les votes de ce nœud : quand
//!                             arrivent la proposition et les votes des autres, quand partent
//!                             les siens, le temps passé sur le disque, les attentes entre
//!                             ses fils (étape 6 ; lu par deploy/lire-mesure-rust.py). Ne
//!                             change rien à ce que fait le nœud
//!   --duree <secondes>        s'arrêter après cette durée (défaut : 60 ; 0 : sans limite, comme
//!                             un service). Arrêté par SIGTERM (systemctl stop) ou Ctrl+C, il
//!                             finit l'étape en cours et dit où il s'arrête
//!   --pq <mode>               preuve post-quantique de l'identité des pairs (pqauth.rs) : ce que
//!                             fait le nœud d'un pair qui n'en montre pas. learn (défaut) : accepté ;
//!                             pinned : refusé s'il en a déjà montré une ; required : refusé ;
//!                             non : ce nœud lui-même n'en montre pas (comme une version d'avant)
//!   --pq-pair <clé>=<empreinte>  l'empreinte post-quantique attendue d'un pair (plusieurs fois)
//!   --regles, --api, --tx     comme pour `observe`
//!
//!   regam-noeud empreinte < bloc
//!
//! Lit un bloc sur l'entrée standard, écrit sa hauteur et son empreinte.

use regam_core::genesis::Genesis;
use regam_core::rules::Rules;
use regam_core::driver::Timing;
use regam_noeud::observer::{Observer, Stop};
use regam_noeud::pqauth;
use regam_noeud::service::{Options, Service};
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

/// Is every address this name gives on this very machine?
fn local(addr: &str) -> bool {
    use std::net::ToSocketAddrs;
    match addr.to_socket_addrs() {
        Ok(found) => {
            let found: Vec<_> = found.collect();
            !found.is_empty() && found.iter().all(|a| a.ip().is_loopback())
        }
        Err(_) => false,
    }
}

const LOCAL_ONLY: &str = "à cette étape, le nœud Rust qui vote ne parle qu'à des nœuds de cette machine (127.0.0.1)";

/// The seed of a validator key, from the key file of a Python node.
fn read_key(path: &str) -> Result<[u8; 32], String> {
    let text = std::fs::read_to_string(path).map_err(|e| format!("fichier de clé {path} : {e}"))?;
    let data: serde_json::Value = serde_json::from_str(&text).map_err(|_| format!("fichier de clé {path} illisible"))?;
    let seed = data["private_key"].as_str().ok_or(format!("fichier de clé {path} : pas de clé"))?;
    unhex32(seed).map_err(|_| format!("fichier de clé {path} : clé illisible"))
}

/// One node per folder. What a validator has signed lives in its folder (sign_state.json):
/// two programs signing with the same key, each reading the file then going its own way,
/// could vote twice for one step. An advisory lock on <dossier>/noeud.lock, taken before
/// anything else is read and held as long as the program runs; the system releases it
/// when the program ends, however it ends (a kill included), so it is never left behind.
fn hold_folder(folder: &str) -> Result<std::fs::File, String> {
    let name = format!("{folder}/noeud.lock");
    let mut options = std::fs::OpenOptions::new();
    options.read(true).write(true).create(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600).custom_flags(libc::O_NOFOLLOW);
    }
    let file = options.open(&name).map_err(|e| format!("{name} : {e}"))?;
    #[cfg(unix)]
    {
        use std::os::unix::io::AsRawFd;
        // SAFETY: flock on a descriptor this function owns; the lock lives as long as the file.
        if unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } != 0 {
            return Err(format!(
                "le dossier {folder} est déjà tenu par un autre nœud en marche : une clé, un seul programme à la fois. Rien n'a été signé"
            ));
        }
    }
    Ok(file)
}

/// Set by SIGTERM (`systemctl stop`, `kill`) and SIGINT (Ctrl+C).
static STOP_ASKED: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

extern "C" fn on_stop_signal(_: libc::c_int) {
    STOP_ASKED.store(true, std::sync::atomic::Ordering::Relaxed);
}

/// A node asked to stop finishes the step under way, hangs up on its peers and says where
/// it stopped, instead of being cut short. (Cut short it signs nothing twice either: what
/// it signs is on the disk before it leaves.)
fn catch_stop_signals() -> Result<(), String> {
    for sig in [libc::SIGTERM, libc::SIGINT] {
        // SAFETY: the handler only stores into an atomic, which a signal handler may do.
        let done = unsafe {
            let mut action: libc::sigaction = std::mem::zeroed();
            action.sa_sigaction = on_stop_signal as extern "C" fn(libc::c_int) as libc::sighandler_t;
            action.sa_flags = libc::SA_RESTART;
            libc::sigemptyset(&mut action.sa_mask);
            libc::sigaction(sig, &action, std::ptr::null_mut())
        };
        if done != 0 {
            return Err(format!("signal {sig} : {}", std::io::Error::last_os_error()));
        }
    }
    Ok(())
}

/// The node key kept in the folder of the node, made at the first start
/// (the file of a Python node: node_key.json, readable by its owner only).
fn node_key(folder: &str) -> Result<x25519_dalek::StaticSecret, String> {
    let path = format!("{folder}/node_key.json");
    if let Ok(text) = std::fs::read_to_string(&path) {
        let data: serde_json::Value = serde_json::from_str(&text).map_err(|_| format!("{path} illisible"))?;
        let raw = unhex32(data["private_key"].as_str().ok_or(format!("{path} : pas de clé"))?).map_err(|_| format!("{path} : clé illisible"))?;
        return Ok(x25519_dalek::StaticSecret::from(raw));
    }
    let key = regam_noeud::noise::generate_key();
    let text = format!(
        "{{\n  \"public_key\": \"{}\",\n  \"private_key\": \"{}\"\n}}",
        hex(&regam_noeud::noise::public_bytes(&key)),
        hex(&key.to_bytes())
    );
    let mut options = std::fs::OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    let mut file = options.open(&path).map_err(|e| format!("{path} : {e}"))?;
    file.write_all(text.as_bytes()).map_err(|e| format!("{path} : {e}"))?;
    Ok(key)
}

fn valide(args: &[String]) -> Result<(), String> {
    let genesis = Genesis::from_json(&std::fs::read_to_string(&args[0]).map_err(|e| format!("{} : {e}", args[0]))?)?;
    let (mut peers, mut key_file, mut folder, mut listen, mut rules, mut timing) = (Vec::new(), None, None, None, None, None);
    let (mut mine, mut want, mut duration, mut api, mut accept_tx, mut measure) = (true, None, 60u64, None, false, None);
    let (mut pq_mode, mut pq_pins) = (Some(pqauth::Mode::Learn), std::collections::HashMap::new());
    let mut rest = args[1..].iter();
    while let Some(option) = rest.next() {
        let value = rest.next().ok_or(format!("{option} attend une valeur"))?;
        match option.as_str() {
            "--pair" => {
                let (addr, expected) = match value.split_once('@') {
                    Some((addr, key)) => (addr, Some(unhex32(key)?)),
                    None => (value.as_str(), None),
                };
                if !local(addr) {
                    return Err(format!("{addr} : {LOCAL_ONLY}"));
                }
                peers.push((addr.to_string(), expected));
            }
            "--cle" => key_file = Some(value.clone()),
            "--dossier" => folder = Some(value.clone()),
            "--ecoute" => {
                if !local(value) {
                    return Err(format!("{value} : {LOCAL_ONLY}"));
                }
                listen = Some(std::net::TcpListener::bind(value).map_err(|e| format!("écoute sur {value} : {e}"))?);
            }
            "--regles" => rules = Some(Rules::from_json(&std::fs::read_to_string(value).map_err(|e| format!("{value} : {e}"))?)?),
            "--delais" => {
                let parts: Vec<f64> = value.split(',').filter_map(|x| x.parse().ok()).filter(|x: &f64| x.is_finite() && *x > 0.0).collect();
                let [block_interval, propose, prevote, precommit, gossip] = parts[..] else {
                    return Err("--delais attend cinq durées en secondes, séparées par des virgules".into());
                };
                timing = Some(Timing { block_interval, propose, prevote, precommit, gossip });
            }
            "--minage" => mine = value != "non",
            "--blocs" => want = Some(value.parse::<u64>().map_err(|_| "--blocs attend un nombre")?),
            "--duree" => duration = value.parse().map_err(|_| "--duree attend des secondes")?,
            "--api" => api = Some(std::net::TcpListener::bind(value).map_err(|e| format!("API sur {value} : {e}"))?),
            "--tx" => accept_tx = value == "oui",
            "--mesure" => measure = Some(value.clone()),
            // "non": as a node of the version before, which sends no proof and reads none
            "--pq" => {
                pq_mode = match value.as_str() {
                    "non" => None,
                    mode => Some(pqauth::Mode::parse(mode).ok_or("--pq attend learn, pinned, required ou non")?),
                }
            }
            "--pq-pair" => {
                let (node_key, pin) = value.split_once('=').ok_or("--pq-pair attend <clé de nœud>=<empreinte post-quantique>")?;
                pq_pins.insert(unhex32(node_key)?, unhex32(pin)?);
            }
            other => return Err(format!("option inconnue : {other}")),
        }
    }
    if peers.is_empty() && listen.is_none() {
        return Err("aucun pair : donner au moins un --pair ou un --ecoute".into());
    }
    let validator = match (&key_file, &folder) {
        (Some(key), Some(folder)) => Some((read_key(key)?, format!("{folder}/sign_state.json"))),
        // nothing is signed that is not written on disk first: a validator needs the place for it
        (Some(_), None) => return Err("--cle exige --dossier : ce que le validateur signe est écrit sur disque avant de partir".into()),
        (None, _) => None,
    };
    // held until this function returns: before the node key, the signing file, anything
    let _folder_lock = match &folder {
        Some(folder) => {
            std::fs::create_dir_all(folder).map_err(|e| format!("{folder} : {e}"))?;
            Some(hold_folder(folder)?)
        }
        None => None,
    };
    let node_key = match &folder {
        Some(folder) => node_key(folder)?,
        None => regam_noeud::noise::generate_key(),
    };
    println!("noeud {}", hex(&regam_noeud::noise::public_bytes(&node_key)));
    // The post-quantum key of the node and what it remembers of its peers', kept in its
    // folder with its node key (pqauth.rs).
    let pq = match (pq_mode, &folder) {
        (None, _) => pqauth::Auth::none(),
        (Some(mode), Some(folder)) => {
            let pins = pqauth::Pins::new(Some(format!("{folder}/pq_pins.json")), pq_pins)?;
            pqauth::Auth::new(pqauth::load_or_create_key(folder)?, mode, pins)
        }
        (Some(mode), None) => {
            let mut auth = pqauth::Auth::fresh();
            auth.mode = mode;
            auth.fix(pq_pins);
            auth
        }
    };
    // The configured peers are always remembered, whatever strangers filled.
    pq.prefer(peers.iter().filter_map(|(_, expected)| *expected));
    match pq.id() {
        Some(id) => println!("cle_pq {} mode {}", hex(&id), pq.mode.name()),
        None => println!("cle_pq aucune"),
    }
    if let Some(listener) = &listen {
        println!("ecoute {}", listener.local_addr().map_err(|e| e.to_string())?);
    }
    // Without --delais: the delays of a Python node started by `regam node` on this
    // network (regam/__main__.py), so that a Rust validator waits for a proposal as
    // long as the Python validators it sits with.
    let timing = timing.unwrap_or_else(|| {
        let block_time = genesis.params.block_time_ms as f64 / 1000.0;
        Timing { block_interval: block_time, propose: (2.0 * block_time).max(2.0), ..Timing::default() }
    });
    println!("delais {},{},{},{},{}", timing.block_interval, timing.propose, timing.prevote, timing.precommit, timing.gossip);
    let timing = Some(timing);
    let log = Box::new(|line: String| {
        println!("{line}");
        let _ = std::io::stdout().flush();
    });
    if let Some(path) = &measure {
        println!("mesure {path}");
    }
    let mut node = Service::start(Options { genesis, rules, validator, node_key, pq, peers, listener: listen, timing, mine, measure }, log)?;
    {
        let ledger = node.ledger.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
        println!("genese {}", hex(&ledger.chain.genesis_hash));
        println!("numero {}", ledger.chain.params.chain_id);
    }
    match node.address {
        Some(address) => println!("validateur {}", hex(&address)),
        None => println!("suiveur (aucune clé : ce nœud ne signe rien)"),
    }
    if let Some(listener) = api {
        node.ledger.lock().unwrap_or_else(|poisoned| poisoned.into_inner()).accept_tx = accept_tx;
        println!("api {} ({})", listener.local_addr().map_err(|e| e.to_string())?, if accept_tx { "lecture et transactions" } else { "lecture seule" });
        regam_noeud::api::serve(listener, node.ledger.clone());
    }
    catch_stop_signals()?;
    let _ = std::io::stdout().flush();
    let started = Instant::now();
    let mut failure = None;
    // --duree 0: no end of its own, as a service; it stops when it is asked to
    while (duration == 0 || started.elapsed() < Duration::from_secs(duration))
        && want.is_none_or(|n| node.counts.finals < n)
        && !STOP_ASKED.load(std::sync::atomic::Ordering::Relaxed)
    {
        if let Err(e) = node.step(Duration::from_millis(200)) {
            failure = Some(e);
            break;
        }
    }
    if STOP_ASKED.load(std::sync::atomic::Ordering::Relaxed) {
        println!("arrêt demandé : le nœud s'arrête proprement");
    }
    node.stop();
    let ledger = node.ledger.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
    let c = &node.counts;
    println!("pointe {} {}", ledger.chain.height(), hex(&ledger.chain.tip_hash));
    println!("racine_etat {}", hex(&ledger.chain.tip.state_root));
    println!("validateurs {}", ledger.chain.validators.len());
    println!("vote_actif {}", if node.voting { "oui" } else { "non" });
    println!("finals {} (dont {} proposés par ce nœud)", c.finals, c.mine);
    println!("rattrapes {}", c.caught_up);
    println!("propositions {}", c.proposals);
    println!("votes {}", c.votes);
    println!("tickets {}", c.tickets);
    println!("ecartes {}", c.dropped);
    // (a signature met again is not checked again: regam_core::crypto::verify)
    let (asked, found) = regam_core::crypto::verify_counts();
    println!("signatures {asked} (dont {found} déjà vérifiées, pas recalculées)");
    println!("duree_s {:.1}", started.elapsed().as_secs_f64());
    if let Some(e) = failure {
        return Err(e);
    }
    if !ledger.chain.state.check_supply() {
        return Err("masse monétaire incohérente".into());
    }
    println!("RÉUSSI : pointe au bloc {}, {} blocs rendus finals par ce nœud", ledger.chain.height(), c.finals);
    Ok(())
}

/// For the cross tests: accept one connection on a local port, answer the
/// handshake, then send back every message with its type raised by one.
fn essai_reponse(args: &[String]) -> Result<(), String> {
    use regam_noeud::{noise, wire::Link};
    let prologue: Vec<u8> = (0..args[0].len() / 2).map(|i| u8::from_str_radix(&args[0][2 * i..2 * i + 2], 16).unwrap_or(0)).collect();
    let listener = std::net::TcpListener::bind("127.0.0.1:0").map_err(|e| e.to_string())?;
    let key = noise::generate_key();
    // a second word: "non" answers as a node of the version before, which proves no
    // post-quantum key; "required" refuses a peer that proves none
    let auth = match args.get(1).map(String::as_str) {
        Some("non") => pqauth::Auth::none(),
        Some(mode) => {
            let mut auth = pqauth::Auth::fresh();
            auth.mode = pqauth::Mode::parse(mode).ok_or("mode inconnu")?;
            auth
        }
        None => pqauth::Auth::fresh(),
    };
    println!("port {}", listener.local_addr().map_err(|e| e.to_string())?.port());
    println!("cle {}", hex(&noise::public_bytes(&key)));
    println!("cle_pq {}", auth.id().map(|id| hex(&id)).unwrap_or_else(|| "aucune".into()));
    let _ = std::io::stdout().flush();
    let (stream, _) = listener.accept().map_err(|e| e.to_string())?;
    let mut link = Link::accept(stream, key, &prologue, &auth).map_err(|e| e.to_string())?;
    println!("pair {}", hex(&link.remote));
    println!("pair_pq {}", link.remote_pq.map(|id| hex(&id)).unwrap_or_else(|| "aucune".into()));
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

/// For the tests: learns `count` pins, numbered from `first`, in the pq_pins.json of a
/// folder, as a node does one connection after another. Run at the same time as a Python
/// node's command and other writers on the same file, it shows that they take turns
/// (tests/test_pqauth.py).
fn essai_empreintes(args: &[String]) -> Result<(), String> {
    let (folder, first, count) = (&args[0], args[1].parse::<u64>().map_err(|e| e.to_string())?, args[2].parse::<u64>().map_err(|e| e.to_string())?);
    let mut pins = pqauth::Pins::new(Some(format!("{folder}/pq_pins.json")), Default::default())?.patient(std::time::Duration::from_secs(30));
    for i in first..first + count {
        let mut node_key = [0u8; 32];
        node_key[24..].copy_from_slice(&i.to_be_bytes());
        let pin = [(i % 250 + 1) as u8; 32];
        pins.refresh();
        if !pins.learn(&node_key, &pin) {
            return Err(format!("empreinte {i} non retenue"));
        }
    }
    if pins.waiting() != 0 {
        return Err(format!("{} empreinte(s) non écrite(s)", pins.waiting()));
    }
    println!("retenues {count}");
    Ok(())
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let done = match args.get(1).map(String::as_str) {
        Some("observe") if args.len() >= 4 => observe(&args[2..]),
        Some("valide") if args.len() >= 3 => valide(&args[2..]),
        Some("empreinte") if args.len() == 2 => empreinte(),
        Some("essai-reponse") if args.len() == 3 || args.len() == 4 => essai_reponse(&args[2..]),
        Some("essai-empreintes") if args.len() == 5 => essai_empreintes(&args[2..]),
        _ => {
            eprintln!(
                "usage : regam-noeud observe <genesis.json> <hôte:port> [--reprise f] [--pair clé] \
                 [--regles f] [--blocs n] [--duree s] [--api hôte:port] [--tx oui]\n\
                 \x20       regam-noeud valide <genesis.json> --pair <hôte:port> [--pair …] [--cle f --dossier d] \
                 [--ecoute hôte:port] [--delais a,b,c,d,e] [--minage non] [--blocs n] [--duree s] [--mesure f] \
                 [--pq learn|pinned|required|non] [--pq-pair clé=empreinte]"
            );
            std::process::exit(2);
        }
    };
    if let Err(e) = done {
        println!("ÉCHEC : {e}");
        std::process::exit(1);
    }
}
