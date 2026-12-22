//! The HTTP API of a node, as the Python node answers it (regam/rpc.py): the same
//! routes, the same fields in the same order, the same text.
//!
//! Auteur : Aziz Mernissi
//!
//!   GET  /status            where the chain is
//!   GET  /account/<addr>    balance, nonce, deposit of an account
//!   GET  /validators        the committee
//!   GET  /mining/<addr>     what a miner needs for its ticket
//!   GET  /block/<height>    a block this node holds (also /h/ and /bloc/)
//!   GET  /peers             who this node is connected to
//!   POST /tx                {"tx": "<hex>"}: a signed transaction (off unless asked for)
//!
//! What a Python node also answers and this one does not yet (tokens, pieces,
//! contracts, pools, history of an address, the wallet and explorer pages) gets
//! a plain "not available" answer, never a made-up one.

use crate::json::J;
use crate::ledger::Ledger;
use regam_core::crypto::{format_address, parse_address, Address};
use regam_core::exec::{is_nft_kind, is_token_kind, onion_of};
use regam_core::rsvm::receipt::{call_piece, call_piece_number, call_token, call_token_amount, CALL_NFT_HEAD, CALL_TOKEN_HEAD};
use regam_core::tx::*;
use regam_core::rules::NEVER;
use regam_core::{assets, polw, Transaction};
use std::collections::BTreeSet;
use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

pub const MAX_BODY: usize = 1 << 20;
pub const MAX_HEAD: usize = 64 * 1024;
pub const MAX_CONNECTIONS: usize = 200;
const CORS: &str = "Access-Control-Allow-Origin: *\r\nAccess-Control-Allow-Methods: GET, POST, OPTIONS\r\n\
                    Access-Control-Allow-Headers: Content-Type\r\nAccess-Control-Max-Age: 600\r\n";

fn error(status: u16, why: impl Into<String>) -> (u16, J) {
    (status, J::Obj(vec![("error", J::s(why))]))
}

fn reason(status: u16) -> &'static str {
    match status {
        200 => "OK",
        400 => "Bad Request",
        403 => "Forbidden",
        404 => "Not Found",
        429 => "Too Many Requests",
        _ => "Not Implemented",
    }
}

/// Id of the native token a transaction creates, moves, issues, destroys or closes.
fn token_of(tx: &Transaction) -> J {
    if tx.kind == TOKEN_CREATE {
        return J::hex(&assets::token_id(&tx.sender(), tx.nonce));
    }
    if is_token_kind(tx.kind) { J::hex(&tx.payload) } else { J::Null }
}

/// Id of the collection a transaction creates, fills, closes, or whose piece it moves.
fn collection_of(tx: &Transaction) -> J {
    if tx.kind == COLLECTION_CREATE {
        return J::hex(&assets::collection_id(&tx.sender(), tx.nonce));
    }
    if is_nft_kind(tx.kind) { J::hex(&tx.payload[..tx.payload.len().min(32)]) } else { J::Null }
}

/// Number of the piece a transaction gives or destroys.
fn piece_of(tx: &Transaction) -> J {
    if tx.kind == NFT_TRANSFER || tx.kind == NFT_BURN {
        return J::Num(tx.payload.get(32..).unwrap_or(&[]).iter().fold(0i128, |acc, b| (acc << 8) | *b as i128));
    }
    J::Null
}

fn address_of(text: &str) -> Result<Address, (u16, J)> {
    parse_address(text).map_err(|e| error(400, e.to_string()))
}

/// The answer to one request: status and body.
pub fn route(l: &mut Ledger, method: &str, path: &str, body: &[u8]) -> (u16, J) {
    let path = path.split('?').next().unwrap_or("");
    let parts: Vec<&str> = path.split('/').filter(|p| !p.is_empty()).collect();
    let (chain, p) = (&l.chain, &l.chain.params);
    let st = &chain.state;
    let next = chain.height() + 1;
    let (epoch, seed) = chain.mining_info();
    let barred = |a: &Address| st.view(a).barred_until > st.epoch;
    match (method, parts.as_slice()) {
        ("GET", ["status"]) => {
            let call_tokens = next >= chain.rules.call_tokens && next >= chain.rules.contracts && next >= chain.rules.tokens;
            let contract_nfts = chain.rules.nft_calls(next);
            let height = chain.height();
            (200, J::Obj(vec![
                ("chain_id", J::n(p.chain_id)),
                // the version of this program (what depends on the node itself, like peers)
                ("version", J::s(env!("CARGO_PKG_VERSION"))),
                ("tokens", J::Bool(next >= chain.rules.tokens)),
                ("contracts", J::Bool(next >= chain.rules.contracts)),
                ("contract_receipts", J::Bool(next >= chain.rules.contract_receipts)),
                ("polw2", J::Bool(next >= chain.rules.polw2)),
                ("call_tokens", J::Bool(call_tokens)),
                ("contract_nfts", J::Bool(contract_nfts)),
                ("deposit_shares", J::Bool(next >= chain.rules.deposit_shares)),
                // the block from which the pool will be shared by deposit, while it is not yet
                ("deposit_shares_from", if next < chain.rules.deposit_shares && chain.rules.deposit_shares < NEVER {
                    J::n(chain.rules.deposit_shares)
                } else {
                    J::Null
                }),
                // the gas schedule: 3 where the rule CONTRACT_NFTS applies, 2 where only
                // CALL_TOKENS does, 1 elsewhere
                ("gas_schedule", J::n(if contract_nfts { 3 } else if call_tokens { 2 } else { 1 })),
                ("create_fee", J::Num(chain.rules.create_fee(next) as i128)),
                ("shard", J::n(st.shard_id)),
                ("shards", J::n(p.shard_count)),
                ("genesis_hash", J::hex(&chain.genesis_hash)),
                ("height", J::n(height)),
                ("tip_hash", J::hex(&chain.tip_hash)),
                ("state_root", J::hex(&chain.tip.state_root)),
                ("base_fee", J::s(chain.next_base_fee().to_string())),
                ("validators", J::Num(chain.validators.len() as i128)),
                ("votes", J::Num(chain.validators.values().map(|v| *v as i128).sum())),
                ("excluded", J::Num(st.committee.iter().filter(|a| barred(a)).count() as i128)),
                ("is_validator", J::Bool(false)),
                ("peers", J::n(l.peer.is_some() as u8)),
                ("known_addresses", J::n(0)),
                ("mempool", J::Num(l.mempool.len() as i128)),
                ("total_supply", J::big(st.total_supply)),
                ("burned", J::big(st.burned)),
                ("minted", J::big(st.minted)),
                ("block_reward", J::big(p.block_reward(next, st.minted))),
                ("ticket_pool", J::big(st.ticket_pool)),
                ("epoch", J::n(p.epoch_of(height.max(1)))),
                ("epoch_block", J::n(if height > 0 { (height - 1) % p.epoch_blocks + 1 } else { 0 })),
                ("epoch_blocks", J::n(p.epoch_blocks)),
                ("tickets", J::Num(st.tickets.len() as i128)),
                ("candidates", J::Num(st.candidates.len() as i128)),
                ("block_time_ms", J::n(p.block_time_ms)),
            ]))
        }
        ("GET", ["account", text]) => {
            let addr = match address_of(text) {
                Ok(addr) => addr,
                Err(refusal) => return refusal,
            };
            let acc = st.view(&addr);
            let shard = if p.shard_count <= 1 { 0 } else { u32::from_be_bytes(addr[28..].try_into().expect("4 bytes")) % p.shard_count as u32 };
            (200, J::Obj(vec![
                ("address", J::s(*text)),
                ("shard", J::n(shard)),
                ("balance", J::big(acc.balance)),
                ("nonce", J::n(acc.nonce)),
                ("pending_nonce", J::n(l.mempool.pending_nonce(chain, &addr))),
                ("spendable", J::s((acc.balance as i128 - acc.locked(next) as i128).to_string())),
                ("locked", J::big(acc.locked(next))),
                ("deposit", J::big(acc.stake)),
                ("jailed", J::Bool(acc.jailed)),
                ("unbonding", J::List(acc.unbonding.iter().map(|(amount, release)| {
                    J::Obj(vec![("amount", J::big(*amount)), ("release_height", J::n(*release))])
                }).collect())),
                ("in_committee", J::Bool(chain.validators.contains_key(&addr))),
                ("votes", J::n(chain.validators.get(&addr).copied().unwrap_or(0))),
                // put aside for not voting: no seat before this epoch (0: not put aside)
                ("excluded_until_epoch", J::n(if barred(&addr) { acc.barred_until } else { 0 })),
                ("exclusions", J::n(acc.strikes)),
                ("has_ticket", J::Bool(acc.ticket_epoch == Some(epoch))),
            ]))
        }
        ("GET", ["validators"]) => {
            let mut committee: Vec<&Address> = st.committee.iter().collect();
            committee.sort();
            (200, J::Obj(vec![
                ("validators", J::List(chain.validators.iter().map(|(a, votes)| {
                    J::Obj(vec![("address", J::s(format_address(a))), ("deposit", J::big(st.view(a).stake)), ("votes", J::n(*votes))])
                }).collect())),
                ("excluded", J::List(committee.into_iter().filter(|a| barred(a)).map(|a| {
                    J::Obj(vec![("address", J::s(format_address(a))), ("until_epoch", J::n(st.view(a).barred_until))])
                }).collect())),
            ]))
        }
        ("GET", ["peers"]) => (200, J::Obj(vec![
            ("node_id", J::hex(&l.node_id)),
            ("public_address", J::Null),
            ("connected", J::List(l.peer.iter().map(|k| J::hex(k)).collect())),
            ("known_addresses", J::n(0)),
            ("target", J::n(1)),
            ("banned", J::n(0)),
        ])),
        ("GET", ["mining", text]) => {
            let addr = match address_of(text) {
                Ok(addr) => addr,
                Err(refusal) => return refusal,
            };
            let acc = st.view(&addr);
            let why = if acc.jailed {
                "identity barred after a double vote"
            } else if acc.stake < p.min_deposit {
                "a deposit of at least the minimum is required"
            } else if acc.ticket_epoch == Some(epoch) || l.mempool.has_ticket(&addr) {
                "this identity already has its ticket for the epoch"
            } else {
                ""
            };
            let puzzle = if chain.puzzle_version() == 2 {
                J::Obj(vec![("version", J::n(2)), ("algorithm", J::s("equihash")), ("c", J::n(polw::eq_c(p.puzzle_log_n))), ("k", J::Num(polw::EQ_K as i128))])
            } else {
                J::Obj(vec![("version", J::n(1)), ("algorithm", J::s("scrypt")), ("log_n", J::n(p.puzzle_log_n)), ("r", J::n(p.puzzle_r)), ("bits", J::n(p.puzzle_bits))])
            };
            let onion = onion_of(st, &addr).map(|o| {
                J::Obj(vec![("anchor_epoch", J::n(o.anchor_epoch)), ("last_epoch", J::n(o.last_epoch)), ("value", J::hex(&o.value))])
            });
            (200, J::Obj(vec![
                ("chain_id", J::n(p.chain_id)),
                ("epoch", J::n(epoch)),
                ("seed", J::hex(&seed)),
                ("puzzle", puzzle),
                // the miner's hash onion (beacon.rs), for a version 2 ticket
                ("onion", J::opt(onion)),
                ("epoch_ends_at", J::Num((epoch as i128 + 1) * p.epoch_blocks as i128)),
                ("height", J::n(chain.height())),
                ("can_mine", J::Bool(why.is_empty())),
                ("reason", J::s(why)),
                ("min_deposit", J::big(p.min_deposit)),
                ("deposit", J::big(acc.stake)),
                ("pending_nonce", J::n(l.mempool.pending_nonce(chain, &addr))),
                ("fee", J::s((p.base_fee as u128 * p.max_fee_multiplier as u128).to_string())),
            ]))
        }
        ("GET", ["block" | "h" | "bloc", text]) => {
            let Ok(height) = text.parse::<u64>() else { return error(400, "bad request") };
            if !(1..=chain.height()).contains(&height) {
                return error(404, "no such block");
            }
            let Some(kept) = l.blocks.get(&height) else {
                // This node keeps no database yet: it holds the blocks it received since it started.
                let first = l.blocks.keys().next().copied().unwrap_or(chain.height() + 1);
                return error(404, format!("this node holds no block before {first}"));
            };
            let (block, hdr) = (&kept.block, &kept.block.header);
            // Votes that came after the block was final are carried by the next block:
            // the chain's own record of who signed is the one to show.
            let mut signers: BTreeSet<Address> = kept.commit.votes.iter().map(|v| v.validator).collect();
            // The votes the chain itself checked and counted: those the next block carries,
            // or, for the last block, those checked one by one (regam/rpc.py says the same).
            let counted: BTreeSet<Address> = match l.blocks.get(&(height + 1)) {
                Some(after) => after.block.votes.iter().map(|v| v.validator).collect(),
                None => chain.tip_votes.keys().copied().collect(),
            };
            signers.extend(counted.iter().copied());
            let txs = block.txs.iter().map(|tx| {
                let mut fields = vec![
                    ("hash", J::hex(&tx.hash())),
                    ("kind", J::n(tx.kind)),
                    ("from", J::s(format_address(&tx.sender()))),
                    ("to", J::s(format_address(&tx.to))),
                    ("amount", J::s(tx.amount.to_string())),
                    ("nonce", J::n(tx.nonce)),
                    ("token", token_of(tx)),
                    ("collection", collection_of(tx)),
                    ("piece", piece_of(tx)),
                ];
                // the native tokens a contract call brings with it (rule CALL_TOKENS)
                if tx.kind == CONTRACT_CALL_TOKEN && tx.payload.len() >= CALL_TOKEN_HEAD {
                    fields.push(("joined_token", J::hex(call_token(&tx.payload))));
                    fields.push(("joined_amount", J::s(call_token_amount(&tx.payload).to_string())));
                }
                // the unique piece a contract call brings with it (rule CONTRACT_NFTS)
                if tx.kind == CONTRACT_CALL_NFT && tx.payload.len() >= CALL_NFT_HEAD {
                    fields.push(("joined_collection", J::hex(call_piece(&tx.payload))));
                    fields.push(("joined_piece", J::n(call_piece_number(&tx.payload))));
                }
                J::Obj(fields)
            }).collect();
            (200, J::Obj(vec![
                ("height", J::n(hdr.height)),
                ("hash", J::hex(&block.hash())),
                ("parent_hash", J::hex(&hdr.parent_hash)),
                ("state_root", J::hex(&hdr.state_root)),
                ("timestamp_ms", J::n(hdr.timestamp_ms)),
                ("proposer", J::s(format_address(&hdr.proposer))),
                ("base_fee", J::s(hdr.base_fee.to_string())),
                ("txs", J::List(txs)),
                ("tickets", J::Num(block.txs.iter().filter(|tx| tx.kind == TICKET).count() as i128)),
                ("evidence", J::Num(block.evidence.len() as i128)),
                // measured by a node when it runs a block: this node does not measure yet
                ("exec_ms", J::Null),
                ("gas_used", J::Null),
                ("exec_source", J::Null),
                ("receipts_root_rsvm", J::hex(&kept.receipts_root)),
                ("rsvm_root", J::opt(hdr.rsvm_root.as_ref().map(|r| J::hex(r)))),
                ("shard", J::n(hdr.shard_id)),
                ("receipts_in", J::Num(block.inbound.len() as i128)),
                ("receipts_out", J::n(0)),
                ("commit_round", J::n(kept.commit.round)),
                ("signers", J::List(signers.iter().map(|a| J::s(format_address(a))).collect())),
                ("counted_signers", J::List(counted.iter().map(|a| J::s(format_address(a))).collect())),
            ]))
        }
        ("POST", ["tx"]) => {
            if !l.accept_tx {
                return error(403, "this node is read-only; submit transactions to another node");
            }
            let given: Option<serde_json::Value> = serde_json::from_slice(body).ok();
            let raw = given.as_ref().and_then(|v| v["tx"].as_str()).and_then(|text| hex::decode(text).ok());
            let Some(raw) = raw else { return error(400, "bad request") };
            let tx = match Transaction::decode(&raw) {
                Ok(tx) => tx,
                Err(e) => return error(400, e.to_string()),
            };
            match l.submit(tx) {
                Ok(hash) => (200, J::Obj(vec![("hash", J::hex(&hash))])),
                Err(refused) => error(400, refused.0),
            }
        }
        // what a Python node answers and this one does not yet
        ("GET", ["token" | "contract" | "pool" | "receipt" | "assets" | "collection" | "history" | "invite", ..])
        | ("POST", ["contract", "call"]) => error(501, "not available on this node yet"),
        _ => error(404, "unknown route"),
    }
}

fn respond(stream: &mut TcpStream, status: u16, body: &str) {
    let head = format!(
        "HTTP/1.1 {status} {}\r\nContent-Type: application/json\r\nContent-Length: {}\r\n\
         X-Content-Type-Options: nosniff\r\n{CORS}Connection: close\r\n\r\n",
        reason(status),
        body.len()
    );
    let _ = stream.write_all(head.as_bytes()).and_then(|_| stream.write_all(body.as_bytes()));
}

fn handle(mut stream: TcpStream, ledger: &Mutex<Ledger>) {
    let _ = stream.set_read_timeout(Some(Duration::from_secs(5)));
    let _ = stream.set_write_timeout(Some(Duration::from_secs(10)));
    // the request line and the headers, then the body they announce
    let (mut data, mut buf) = (Vec::new(), [0u8; 4096]);
    let head_end = loop {
        if let Some(at) = data.windows(4).position(|w| w == b"\r\n\r\n") {
            break at;
        }
        match stream.read(&mut buf) {
            Ok(n) if n > 0 && data.len() + n <= MAX_HEAD => data.extend_from_slice(&buf[..n]),
            _ => return respond(&mut stream, 400, &error(400, "bad request").1.dumps()),
        }
    };
    let head = String::from_utf8_lossy(&data[..head_end]).into_owned();
    let mut lines = head.split("\r\n");
    let mut first = lines.next().unwrap_or("").splitn(3, ' ');
    let (Some(method), Some(path)) = (first.next(), first.next()) else {
        return respond(&mut stream, 400, &error(400, "bad request").1.dumps());
    };
    let length = lines
        .filter_map(|line| line.split_once(':'))
        .find(|(name, _)| name.trim().eq_ignore_ascii_case("content-length"))
        .map(|(_, value)| value.trim().parse::<usize>());
    let length = match length {
        None => 0,
        Some(Ok(n)) if n <= MAX_BODY => n,
        Some(Ok(_)) => return respond(&mut stream, 400, &error(400, "body too large").1.dumps()),
        Some(Err(_)) => return respond(&mut stream, 400, &error(400, "bad request").1.dumps()),
    };
    let mut body = data[head_end + 4..].to_vec();
    while body.len() < length {
        match stream.read(&mut buf) {
            Ok(n) if n > 0 => body.extend_from_slice(&buf[..n]),
            _ => return respond(&mut stream, 400, &error(400, "bad request").1.dumps()),
        }
    }
    body.truncate(length);
    let (status, answer) = if method == "OPTIONS" {
        (200, J::Obj(vec![])) // CORS preflight of a browser wallet
    } else {
        let mut ledger = ledger.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
        route(&mut ledger, method, path, &body)
    };
    respond(&mut stream, status, &answer.dumps());
}

/// Answer requests on `listener` until the process ends, each on its own thread.
pub fn serve(listener: TcpListener, ledger: Arc<Mutex<Ledger>>) -> std::thread::JoinHandle<()> {
    std::thread::spawn(move || {
        let open = Arc::new(AtomicUsize::new(0));
        for stream in listener.incoming().flatten() {
            if open.load(Ordering::Relaxed) >= MAX_CONNECTIONS {
                continue; // dropped: closed at once
            }
            open.fetch_add(1, Ordering::Relaxed);
            let (ledger, open) = (ledger.clone(), open.clone());
            std::thread::spawn(move || {
                handle(stream, &ledger);
                open.fetch_sub(1, Ordering::Relaxed);
            });
        }
    })
}
