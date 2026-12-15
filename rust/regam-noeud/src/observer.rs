//! An observer: it follows the chain of a Python node, block after block, and
//! checks every block itself. It does not vote and does not propose.
//!
//! Auteur : Aziz Mernissi
//!
//! What it asks of its peer is what any node asks when it is behind: the peer
//! says how far it is (HELLO, then STATUS after every block), the observer asks
//! for the blocks it lacks (GET_BLOCKS) and receives them with their finality
//! certificates (BLOCKS). Each block then goes through `Chain::commit_block`:
//! certificate, votes, signatures, rules, state root. One block refused and the
//! observer stops: it never follows a chain it cannot verify.

use crate::ledger::Ledger;
use crate::wire::*;
use regam_core::chain::Chain;
use regam_core::checkpoint::Picture;
use regam_core::codec::{CodecError, Reader, Writer};
use regam_core::genesis::Genesis;
use regam_core::rules::Rules;
use regam_core::{Block, Commit};
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

/// Blocks asked for at once (the peer gives at most that many).
pub const SYNC_BATCH: u32 = 50;
/// A request that got no answer is sent again after that long.
const ASK_AGAIN: Duration = Duration::from_secs(3);

#[derive(Debug)]
pub enum Stop {
    Net(NetError),
    /// The peer is on another network.
    OtherNetwork,
    /// A block the peer sent does not pass the checks.
    Refused(u64, String),
    Malformed(&'static str),
    Start(String),
}

impl std::fmt::Display for Stop {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Stop::Net(e) => write!(f, "{e}"),
            Stop::OtherNetwork => f.write_str("le pair est sur un autre réseau"),
            Stop::Refused(height, why) => write!(f, "le bloc {height} reçu du pair est refusé : {why}"),
            Stop::Malformed(what) => write!(f, "message mal formé du pair ({what})"),
            Stop::Start(why) => write!(f, "{why}"),
        }
    }
}

impl From<NetError> for Stop {
    fn from(e: NetError) -> Self {
        Stop::Net(e)
    }
}

impl From<CodecError> for Stop {
    fn from(_: CodecError) -> Self {
        Stop::Malformed("encodage")
    }
}

pub fn hello_payload(chain_id: u32, genesis_hash: &[u8; 32], height: u64) -> Vec<u8> {
    let mut w = Writer::new();
    w.u32(chain_id).raw(genesis_hash).u64(height);
    w.done()
}

pub fn get_blocks_payload(start: u64, count: u32) -> Vec<u8> {
    let mut w = Writer::new();
    w.u64(start).u32(count);
    w.done()
}

/// The blocks of a BLOCKS message, each with its certificate.
pub fn read_blocks(payload: &[u8]) -> Result<Vec<(Block, Commit)>, CodecError> {
    let mut r = Reader::new(payload);
    let mut out = Vec::new();
    for _ in 0..r.u32()?.min(SYNC_BATCH) {
        let (raw_block, raw_commit) = (r.var()?, r.var()?);
        out.push((Block::decode(raw_block)?, Commit::decode(raw_commit)?));
    }
    Ok(out)
}

fn now_ms() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_millis() as u64).unwrap_or(0)
}

/// What happened to one block, for whoever watches.
pub struct Seen<'a> {
    pub block: &'a Block,
    pub signatures: usize,
    /// Received while the observer was level with its peer (not while catching up).
    pub live: bool,
    /// Milliseconds between the time written in the block and its arrival here.
    pub delay_ms: i64,
}

pub struct Observer {
    /// The chain, the queue and the recent blocks, shared with the API.
    pub ledger: Arc<Mutex<Ledger>>,
    link: Link,
    /// The height the peer last announced.
    pub peer_height: u64,
    asked: Option<Instant>,
    caught_up: bool,
    /// Blocks received and verified since the start, and those of them received live.
    pub followed: u64,
    pub live: u64,
    /// Transactions heard from the peer and taken into the queue.
    pub heard: u64,
}

impl Observer {
    /// Connect to `addr`, check that it is a node of this network, and start from
    /// the genesis or, with a picture of the state, from the block of that picture
    /// (the peer is asked for that block: its header and its certificate check the
    /// picture).
    pub fn start(
        genesis: &Genesis,
        rules: Option<Rules>,
        picture: Option<Picture>,
        addr: &str,
        expected: Option<[u8; 32]>,
    ) -> Result<Self, Stop> {
        let base = Chain::with_rules(genesis, rules.clone()).map_err(Stop::Start)?;
        let mut prologue = b"regam/p2p/1".to_vec();
        prologue.extend_from_slice(&base.genesis_hash);
        let key = crate::noise::generate_key();
        let node_id = crate::noise::public_bytes(&key);
        // A node that only follows has no lasting identity: a post-quantum key for this
        // run, and the proof of the node it follows is checked when it sends one.
        let mut link = Link::connect(addr, key, &prologue, expected, &crate::pqauth::Auth::fresh())?;
        let our_height = picture.as_ref().map_or(0, |p| p.height);
        link.send(MSG_HELLO, &hello_payload(base.params.chain_id, &base.genesis_hash, our_height))?;
        let (mtype, payload) = match link.poll(HANDSHAKE_TIMEOUT) {
            // The handshake went through and the peer hung up without a word: it does
            // not take this node (a list of allowed node keys, or no room left).
            Err(NetError::Closed) => {
                return Err(Stop::Start(
                    "le pair a fermé la connexion sans se présenter : il n'accepte pas ce nœud \
                     (liste de pairs autorisés, ou plus de place)"
                        .into(),
                ));
            }
            other => other?.ok_or(NetError::Timeout)?,
        };
        if mtype != MSG_HELLO {
            return Err(Stop::Malformed("le premier message n'est pas HELLO"));
        }
        let mut r = Reader::new(&payload);
        let (chain_id, genesis_hash, peer_height): (u32, [u8; 32], u64) = (r.u32()?, r.array()?, r.u64()?);
        r.end()?;
        if chain_id != base.params.chain_id || genesis_hash != base.genesis_hash {
            return Err(Stop::OtherNetwork);
        }
        let mut ledger = Ledger::new(base, node_id);
        ledger.peer = Some(link.remote);
        let ledger = Arc::new(Mutex::new(ledger));
        let mut me = Self { ledger, link, peer_height, asked: None, caught_up: false, followed: 0, live: 0, heard: 0 };
        if let Some(pic) = picture {
            let height = pic.height;
            if peer_height < height {
                return Err(Stop::Start(format!("le point de reprise est au bloc {height}, le pair n'en est qu'au bloc {peer_height}")));
            }
            me.link.send(MSG_GET_BLOCKS, &get_blocks_payload(height, 1))?;
            let deadline = Instant::now() + Duration::from_secs(20);
            let (block, commit) = loop {
                if Instant::now() > deadline {
                    return Err(NetError::Timeout.into());
                }
                match me.link.poll(Duration::from_millis(500))? {
                    Some((MSG_BLOCKS, payload)) => {
                        match read_blocks(&payload)?.into_iter().find(|(block, _)| block.header.height == height) {
                            Some(found) => break found,
                            None => return Err(Stop::Start(format!("le pair n'a pas donné le bloc {height} du point de reprise"))),
                        }
                    }
                    Some((mtype, payload)) => me.other(mtype, &payload)?,
                    None => {}
                }
            };
            me.lock().chain = Chain::resume(genesis, rules, pic, block.header, Some(&commit)).map_err(Stop::Start)?;
        }
        Ok(me)
    }

    pub fn peer_key(&self) -> &[u8; 32] {
        &self.link.remote
    }

    /// The shared state, for a moment. A thread that died holding it changes
    /// nothing here: what it left is what the chain checked.
    pub fn lock(&self) -> MutexGuard<'_, Ledger> {
        self.ledger.lock().unwrap_or_else(|poisoned| poisoned.into_inner())
    }

    /// Messages that need no block work.
    fn other(&mut self, mtype: u8, payload: &[u8]) -> Result<(), Stop> {
        match mtype {
            MSG_STATUS => {
                let mut r = Reader::new(payload);
                self.peer_height = r.u64()?;
                r.end()?;
            }
            // An observer knows no other address and has no block the peer lacks:
            // it answers with empty lists, as a node that has nothing to give.
            MSG_GET_PEERS => self.link.send(MSG_PEERS, &0u32.to_be_bytes())?,
            MSG_GET_BLOCKS => self.link.send(MSG_BLOCKS, &0u32.to_be_bytes())?,
            // Proposals, votes, addresses: an observer waits for final blocks.
            _ => {}
        }
        Ok(())
    }

    /// Wait at most `wait` for something from the peer and handle it; `seen` is
    /// called for every block that was verified and added to the chain.
    pub fn step(&mut self, wait: Duration, seen: &mut dyn FnMut(Seen)) -> Result<(), Stop> {
        let before = self.lock().chain.height();
        if self.peer_height > before {
            if self.asked.is_none_or(|t| t.elapsed() > ASK_AGAIN) {
                self.link.send(MSG_GET_BLOCKS, &get_blocks_payload(before + 1, SYNC_BATCH))?;
                self.asked = Some(Instant::now());
            }
        } else {
            self.caught_up = true;
        }
        // what the API took in since the last turn goes to the peer
        let waiting = std::mem::take(&mut self.lock().outbox);
        for raw in waiting {
            self.link.send(MSG_TX, &raw)?;
        }
        let Some((mtype, payload)) = self.link.poll(wait)? else { return Ok(()) };
        if mtype == MSG_TX {
            // Taken if the queue accepts it; a refused one is simply not kept.
            let taken = self.lock().hear(&payload);
            self.heard += taken as u64;
            return Ok(());
        }
        if mtype != MSG_BLOCKS {
            return self.other(mtype, &payload);
        }
        for (block, commit) in read_blocks(&payload)? {
            let height = block.header.height;
            let mut ledger = self.ledger.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
            if height != ledger.chain.height() + 1 {
                continue; // already known, or not the next one
            }
            let (signatures, delay_ms) = (commit.votes.len(), now_ms() as i64 - block.header.timestamp_ms as i64);
            ledger.commit(block, commit).map_err(|e| Stop::Refused(height, e.0))?;
            self.peer_height = self.peer_height.max(height);
            self.followed += 1;
            self.live += self.caught_up as u64;
            seen(Seen { block: &ledger.blocks[&height].block, signatures, live: self.caught_up, delay_ms });
        }
        // An answer that brought the next blocks: ask for more at once. An answer that
        // brought nothing: the same question waits its turn, the peer is not hammered.
        if self.lock().chain.height() > before {
            self.asked = None;
        }
        Ok(())
    }
}
