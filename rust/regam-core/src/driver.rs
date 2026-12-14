//! The rounds of the consensus and their delays (regam/driver.py).
//!
//! Auteur : Aziz Mernissi
//!
//! One height at a time, in rounds. Each round: PROPOSE -> PREVOTE -> PRECOMMIT.
//! Delays move a round forward when the proposer is silent or the votes are
//! split; they grow with the round number, so that a slow network ends up in
//! step. A block is final as soon as precommits from more than 2/3 of the votes
//! are seen, in whatever round they were cast.
//!
//! This is the part that decides *when*: what a validator answers is in
//! validator.rs. Nothing here reads a clock or a socket. Whoever runs the driver
//! gives it the time at every call, hands it the proposals and the votes that
//! arrive, asks it for its next alarm, and sends what it puts in `out`.
//!
//! The block bodies held for a height are bounded, as in the Python node: at most
//! two bodies under one block id, and a budget of bytes for all of them. The two
//! bodies consensus cannot do without (the one this node executed, and the block
//! it holds with its quorum) always stay, over the budget if need be.

use crate::block::{Block, Commit, Proposal, Vote, NIL, PRECOMMIT, PREVOTE};
use crate::chain::{Chain, CommitError};
use crate::consensus::{quorum, select_proposer};
use crate::crypto::{self, Address, Hash};
use crate::mempool::Mempool;
use crate::validator::Validator;
use std::collections::{BTreeMap, HashSet};
use std::sync::Arc;

/// Votes and proposals of a round that far ahead of this node's round are not kept.
pub const MAX_ROUND_AHEAD: u32 = 64;
/// Bodies held under one block id at a height. An honest proposer proposes the
/// very same bytes again: a second body under one id comes from a dishonest one.
pub const MAX_BODIES_PER_ID: usize = 2;
/// Bytes of block bodies held at one height, all ids together.
pub const MAX_HELD_BYTES: usize = 64 << 20;

/// The delays, in seconds.
#[derive(Clone, Copy, Debug)]
pub struct Timing {
    /// Pause between a final block and the next proposal.
    pub block_interval: f64,
    /// Wait for a proposal before voting for no block.
    pub propose: f64,
    /// Wait for a prevote quorum on one value.
    pub prevote: f64,
    /// Wait for a precommit quorum on one value.
    pub precommit: f64,
    /// Period of the status and of the re-sending.
    pub gossip: f64,
}

impl Default for Timing {
    fn default() -> Self {
        Self { block_interval: 1.0, propose: 2.0, prevote: 1.0, precommit: 1.0, gossip: 1.0 }
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Step {
    Propose,
    Prevote,
    Precommit,
}

/// What a delay, once over, asks for.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub enum Alarm {
    /// This node's turn to propose.
    Propose,
    /// No proposal came: vote for no block.
    NoProposal,
    /// The prevotes do not agree: commit to no block.
    NoPrevoteQuorum,
    /// The precommits do not agree: next round.
    NoPrecommitQuorum,
}

#[derive(Clone, Copy, Debug)]
pub struct Timer {
    pub at: f64,
    order: u64,
    pub alarm: Alarm,
    pub height: u64,
    pub round: u32,
}

/// What the driver wants sent or told.
#[derive(Debug)]
pub enum Out {
    /// A proposal to send to every peer (its bytes).
    Proposal(Vec<u8>),
    /// A vote to send to every peer (its bytes).
    Vote(Vec<u8>),
    /// A block this node just made final, with its certificate.
    Final(Block, Commit),
}

/// The node the driver runs, for the time of one call: its chain, its queue, its
/// validator, and what time it is (a clock that never goes back, in seconds, and
/// the time of day in milliseconds).
pub struct Node<'a> {
    pub chain: &'a mut Chain,
    pub mempool: &'a mut Mempool,
    pub me: &'a mut Validator,
    pub now: f64,
    pub wall_ms: u64,
}

/// A body held, with the latest round that brought it.
struct Body {
    hash: Hash,
    raw: Arc<Vec<u8>>,
    block: Arc<Block>,
    round: u32,
}

/// A proposal as it is kept: everything but the block, which is held once among the bodies.
struct Kept {
    height: u64,
    round: u32,
    pol_round: i64,
    pol: Vec<Vote>,
    proposer: Address,
    signature: Vec<u8>,
    raw: Arc<Vec<u8>>,
}

/// The votes of one kind, by round, in the order the rounds and the votes came.
#[derive(Default)]
struct Table(Vec<(u32, Vec<Vote>)>);

impl Table {
    fn round(&self, round: u32) -> &[Vote] {
        self.0.iter().find(|(r, _)| *r == round).map_or(&[], |(_, votes)| &votes[..])
    }

    fn has(&self, round: u32, validator: &Address) -> bool {
        self.round(round).iter().any(|v| &v.validator == validator)
    }

    /// False if this validator already has a vote there.
    fn add(&mut self, vote: Vote) -> bool {
        let at = match self.0.iter().position(|(r, _)| *r == vote.round) {
            Some(at) => at,
            None => {
                self.0.push((vote.round, Vec::new()));
                self.0.len() - 1
            }
        };
        let votes = &mut self.0[at].1;
        if votes.iter().any(|v| v.validator == vote.validator) {
            return false;
        }
        votes.push(vote);
        true
    }
}

/// The votes behind each block id, in the order the ids first appeared.
fn stakes(votes: &[Vote], validators: &BTreeMap<Address, u32>) -> Vec<(Hash, u64)> {
    let mut out: Vec<(Hash, u64)> = Vec::new();
    for v in votes {
        let weight = validators.get(&v.validator).copied().unwrap_or(0) as u64;
        match out.iter_mut().find(|(hash, _)| *hash == v.block_hash) {
            Some(entry) => entry.1 += weight,
            None => out.push((v.block_hash, weight)),
        }
    }
    out
}

fn digest(raw: &[u8]) -> Hash {
    crypto::h(b"regam/body", &[raw])
}

pub struct Driver {
    pub timing: Timing,
    /// The budget of bytes for the bodies of one height (MAX_HELD_BYTES unless a test says otherwise).
    pub max_held_bytes: usize,
    pub height: u64,
    pub round: u32,
    pub step: Step,
    pub last_commit: f64,
    running: bool,
    proposals: BTreeMap<u32, Kept>,
    prevotes: Table,
    precommits: Table,
    /// The block ids that have a body, in the order they got their first one.
    ids: Vec<Hash>,
    /// Every body held, in the order it came.
    bodies: Vec<Body>,
    held: usize,
    /// Fingerprints of the bodies refused at this height: never tried again.
    failed: HashSet<Hash>,
    timers: Vec<Timer>,
    order: u64,
    scheduled: HashSet<(Alarm, u32)>,
    /// The block of this round and its prevotes, when the validator could not
    /// record the lock on it: see `retry`.
    polka: Option<(Arc<Block>, Vec<Vote>)>,
    /// What to send and to tell, in order. Whoever runs the driver empties it.
    pub out: Vec<Out>,
}

impl Driver {
    pub fn new(timing: Timing) -> Self {
        Self {
            timing,
            max_held_bytes: MAX_HELD_BYTES,
            height: 0,
            round: 0,
            step: Step::Propose,
            last_commit: 0.0,
            running: false,
            proposals: BTreeMap::new(),
            prevotes: Table::default(),
            precommits: Table::default(),
            ids: Vec::new(),
            bodies: Vec::new(),
            held: 0,
            failed: HashSet::new(),
            timers: Vec::new(),
            order: 0,
            scheduled: HashSet::new(),
            polka: None,
            out: Vec::new(),
        }
    }

    // ------------------------------------------------------------- lifecycle
    pub fn start(&mut self, n: &mut Node) {
        self.last_commit = n.now;
        self.running = true;
        self.new_height(n);
    }

    pub fn stop(&mut self) {
        self.running = false;
        self.cancel_timers();
    }

    pub fn running(&self) -> bool {
        self.running
    }

    fn cancel_timers(&mut self) {
        self.timers.clear();
        self.scheduled.clear();
    }

    fn later(&mut self, n: &Node, delay: f64, alarm: Alarm, height: u64, round: u32) {
        self.order += 1;
        self.timers.push(Timer { at: n.now + delay, order: self.order, alarm, height, round });
    }

    fn once(&mut self, n: &Node, delay: f64, alarm: Alarm, round: u32) {
        if self.scheduled.insert((alarm, round)) {
            self.later(n, delay, alarm, self.height, self.round);
        }
    }

    /// The alarms set and not rung yet, the next one first.
    pub fn alarms(&self) -> Vec<Timer> {
        let mut out = self.timers.clone();
        out.sort_by(|a, b| a.at.total_cmp(&b.at).then(a.order.cmp(&b.order)));
        out
    }

    /// When the next alarm rings, if one is set.
    pub fn next_alarm(&self) -> Option<f64> {
        self.alarms().first().map(|t| t.at)
    }

    /// Ring the next alarm that is due at the time of `n`, if there is one.
    pub fn ring(&mut self, n: &mut Node) -> Option<Timer> {
        let due = self.alarms().into_iter().find(|t| t.at <= n.now)?;
        self.timers.retain(|t| t.order != due.order);
        match due.alarm {
            Alarm::Propose => self.propose(n, due.height, due.round),
            Alarm::NoProposal => {
                if self.is_current(due.height, due.round) && self.step == Step::Propose {
                    self.do_prevote(n);
                }
            }
            Alarm::NoPrevoteQuorum => {
                if self.is_current(due.height, due.round) && self.step == Step::Prevote {
                    self.precommit_nil(n);
                    if self.is_current(due.height, due.round) {
                        self.check_votes(n, due.round);
                    }
                }
            }
            Alarm::NoPrecommitQuorum => {
                if self.is_current(due.height, due.round) {
                    self.start_round(n, due.round + 1);
                }
            }
        }
        Some(due)
    }

    /// (Re)start consensus on top of the current tip. Always called at the very
    /// moment `last_commit` is set: the pause before the first proposal is whole.
    fn new_height(&mut self, n: &mut Node) {
        if !self.running {
            return;
        }
        self.cancel_timers();
        self.height = n.chain.height() + 1;
        self.proposals.clear();
        self.prevotes = Table::default();
        self.precommits = Table::default();
        self.ids.clear();
        self.bodies.clear();
        self.held = 0;
        self.failed.clear();
        self.start_round(n, 0);
    }

    fn start_round(&mut self, n: &mut Node, round: u32) {
        self.round = round;
        self.step = Step::Propose;
        self.polka = None;
        let Some(proposer) = select_proposer(&n.chain.validators, &n.chain.tip_hash, self.height, round) else {
            return; // no committee: nothing to run
        };
        let mut delay = 0.0;
        if round == 0 {
            delay = (self.last_commit + self.timing.block_interval - n.now).max(0.0);
        }
        if n.me.address() == Some(proposer) {
            self.later(n, delay, Alarm::Propose, self.height, round);
        }
        let wait = delay + self.timing.propose * (1.0 + round as f64 / 2.0);
        self.later(n, wait, Alarm::NoProposal, self.height, round);
        if self.proposals.contains_key(&round) {
            self.do_prevote(n);
        }
        if self.round == round {
            self.check_votes(n, round);
        }
    }

    fn is_current(&self, height: u64, round: u32) -> bool {
        self.running && self.height == height && self.round == round
    }

    // ------------------------------------------------------------------ steps
    fn propose(&mut self, n: &mut Node, height: u64, round: u32) {
        if !self.is_current(height, round) || self.step != Step::Propose {
            return;
        }
        if self.proposals.contains_key(&round) {
            return;
        }
        let proposal = n.me.propose(n.chain, n.mempool, round, n.wall_ms);
        self.enforce(n);
        // None: already proposed for this round before a restart; the round times out
        let Some(proposal) = proposal else { return };
        let payload = proposal.encode();
        let Some(kept) = self.keep(n, proposal) else { return };
        self.proposals.insert(round, kept);
        self.out.push(Out::Proposal(payload));
        self.do_prevote(n);
    }

    fn do_prevote(&mut self, n: &mut Node) {
        if self.step != Step::Propose {
            return;
        }
        let vote = match self.proposal(self.round) {
            Some(proposal) => {
                let vote = n.me.on_proposal(n.chain, &proposal, Some(n.wall_ms));
                self.enforce(n);
                vote
            }
            None => n.me.sign_nil(n.chain, self.round, PREVOTE),
        };
        self.step = Step::Prevote;
        let (height, round) = (self.height, self.round);
        if let Some(vote) = vote {
            self.emit(n, vote);
        }
        if self.is_current(height, round) {
            self.check_votes(n, round);
        }
    }

    fn precommit_nil(&mut self, n: &mut Node) {
        let vote = n.me.sign_nil(n.chain, self.round, PRECOMMIT);
        self.step = Step::Precommit;
        if let Some(vote) = vote {
            self.emit(n, vote);
        }
    }

    // --------------------------------------------------------------- messages
    /// True when the proposal is new and legitimate (worth passing on).
    pub fn on_proposal(&mut self, n: &mut Node, proposal: Proposal) -> bool {
        if !self.running || proposal.height != self.height {
            return false;
        }
        let round = proposal.round;
        if self.proposals.contains_key(&round) || round > self.round.saturating_add(MAX_ROUND_AHEAD) {
            return false;
        }
        if !n.me.check_proposal(n.chain, &proposal) {
            return false;
        }
        let height = proposal.height;
        // None: a third body under one id, or no room for it: dropped, not passed on
        let Some(kept) = self.keep(n, proposal) else { return false };
        self.proposals.insert(round, kept);
        if round == self.round {
            self.do_prevote(n);
        }
        if self.running && height == self.height {
            self.check_votes(n, round); // its block may already have a quorum
        }
        true
    }

    /// True when the vote is new and valid (worth passing on).
    pub fn on_vote(&mut self, n: &mut Node, vote: Vote) -> bool {
        if !self.running {
            return false;
        }
        if vote.height + 1 == self.height {
            // A vote for the block just made final, arriving late: the next block
            // will carry it, so its author is not counted as absent.
            return n.chain.add_tip_vote(&vote);
        }
        if vote.height != self.height {
            return false;
        }
        if !matches!(vote.kind, PREVOTE | PRECOMMIT) || vote.round > self.round.saturating_add(MAX_ROUND_AHEAD) {
            return false;
        }
        let table = if vote.kind == PREVOTE { &self.prevotes } else { &self.precommits };
        if table.has(vote.round, &vote.validator) {
            n.me.observe_vote(n.chain, &vote); // may be a second, different vote: the proof is kept
            return false;
        }
        if !n.me.observe_vote(n.chain, &vote) {
            return false;
        }
        self.add_vote(n, vote);
        true
    }

    fn emit(&mut self, n: &mut Node, vote: Vote) {
        self.out.push(Out::Vote(vote.encode()));
        n.me.observe_vote(n.chain, &vote);
        self.add_vote(n, vote);
    }

    fn add_vote(&mut self, n: &mut Node, vote: Vote) {
        let round = vote.round;
        let table = if vote.kind == PREVOTE { &mut self.prevotes } else { &mut self.precommits };
        if table.add(vote) {
            self.check_votes(n, round);
        }
    }

    /// Ask the validator again for the votes of the round in progress that it
    /// decided and could not give: its disk refused to record them, and nothing
    /// leaves that is not written first. The step is already counted as done, so
    /// nothing else would ask again, and a round that needs this vote would wait
    /// for it forever. To call at every period; nothing happens when nothing is
    /// owed. Only what was decided is asked again, in the round where it was
    /// decided: never a new vote.
    pub fn retry(&mut self, n: &mut Node) {
        if !self.running || self.step == Step::Propose {
            return;
        }
        let me = n.me.address();
        let mine = |table: &Table, round: u32| me.is_some_and(|address| table.has(round, &address));
        if !mine(&self.prevotes, self.round) {
            if let Some(vote) = n.me.owed(n.chain, self.round, PREVOTE) {
                self.emit(n, vote); // may bring the quorum, the lock, even the final block
            }
        }
        if self.step != Step::Precommit || mine(&self.precommits, self.round) {
            return;
        }
        let mut vote = n.me.owed(n.chain, self.round, PRECOMMIT);
        if vote.is_none() {
            if let Some((block, polka)) = self.polka.clone() {
                // the lock itself could not be written: ask for it again, the same way
                vote = n.me.on_polka(n.chain, &block, self.round, &polka);
                self.enforce(n);
            }
        }
        if let Some(vote) = vote {
            self.polka = None;
            self.emit(n, vote);
        }
    }

    /// Is a lock of this round still to be asked again? (see `retry`)
    pub fn owes_lock(&self) -> bool {
        self.polka.is_some()
    }

    /// Send again what is held for the current height: it heals lost messages and
    /// brings a node that just came back up to date.
    pub fn regossip(&mut self) {
        if let Some(proposal) = self.proposal(self.round) {
            self.out.push(Out::Proposal(proposal.encode()));
        }
        for table in [&self.prevotes, &self.precommits] {
            for (_, votes) in &table.0 {
                for vote in votes {
                    self.out.push(Out::Vote(vote.encode()));
                }
            }
        }
    }

    /// Final blocks received from a peer while catching up, each with its
    /// certificate. Returns how many became the tip, and why it stopped if a
    /// block was refused. Consensus starts again on the new tip.
    pub fn on_blocks(&mut self, n: &mut Node, blocks: &[(Block, Commit)]) -> (u64, Option<CommitError>) {
        let start = n.chain.height();
        let mut refused = None;
        for (block, commit) in blocks {
            if block.header.height != n.chain.height() + 1 {
                continue;
            }
            // the finality certificate is verified first
            if let Err(why) = n.me.on_commit(n.chain, n.mempool, block, commit) {
                refused = Some(why);
                break;
            }
        }
        self.enforce(n);
        let applied = n.chain.height() - start;
        if applied > 0 {
            self.last_commit = n.now;
            self.new_height(n);
        }
        (applied, refused)
    }

    // ------------------------------------------------------- the bodies held
    /// The proposal of a round, whole again.
    fn proposal(&self, round: u32) -> Option<Proposal> {
        let kept = self.proposals.get(&round)?;
        let body = self.bodies.iter().find(|b| Arc::ptr_eq(&b.raw, &kept.raw))?;
        Some(Proposal {
            height: kept.height,
            round: kept.round,
            block: (*body.block).clone(),
            pol_round: kept.pol_round,
            pol: kept.pol.clone(),
            proposer: kept.proposer,
            signature: kept.signature.clone(),
        })
    }

    /// The block proposed in a round, and its id.
    fn proposed(&self, round: u32) -> Option<(Hash, Arc<Block>)> {
        let kept = self.proposals.get(&round)?;
        let body = self.bodies.iter().find(|b| Arc::ptr_eq(&b.raw, &kept.raw))?;
        Some((body.hash, body.block.clone()))
    }

    /// Keep a proposal: its block among the bodies, the rest beside. None when
    /// the body cannot be held.
    fn keep(&mut self, n: &Node, proposal: Proposal) -> Option<Kept> {
        let Proposal { height, round, block, pol_round, pol, proposer, signature } = proposal;
        let raw = self.hold(n, block, round)?;
        Some(Kept { height, round, pol_round, pol, proposer, signature, raw })
    }

    /// The bodies consensus cannot do without, as they are now: the one this
    /// node executed, and the block it holds with its quorum.
    fn needed<'n>(&self, n: &'n Node) -> Vec<&'n [u8]> {
        let mut out: Vec<&[u8]> = Vec::new();
        for raw in [n.chain.pending_raw(), n.me.valid_bytes()].into_iter().flatten() {
            if !out.contains(&raw) {
                out.push(raw);
            }
        }
        out
    }

    fn is_held(&self, raw: &[u8]) -> bool {
        self.bodies.iter().any(|b| b.raw[..] == *raw)
    }

    fn allowance(&self, n: &Node) -> usize {
        self.max_held_bytes + self.needed(n).iter().filter(|raw| self.is_held(raw)).map(|raw| raw.len()).sum::<usize>()
    }

    /// Keep `block` among the bodies of its id, within the budget. Returns the
    /// bytes it is known by (those already held if they are the same), or None
    /// if the id has its quota or the budget has no room for it.
    fn hold(&mut self, n: &Node, block: Block, round: u32) -> Option<Arc<Vec<u8>>> {
        self.enforce(n);
        let raw = block.encode();
        if let Some(known) = self.bodies.iter_mut().find(|b| *b.raw == raw) {
            known.round = known.round.max(round);
            return Some(known.raw.clone());
        }
        let hash = block.hash();
        let needed = self.needed(n).contains(&&raw[..]);
        if self.bodies.iter().filter(|b| b.hash == hash).count() >= MAX_BODIES_PER_ID {
            if !needed {
                return None;
            }
            // The body that comes is one of the two needed ones: of the two held
            // under this id, one at least can go. The one of the oldest round.
            let keep = self.needed(n);
            let victim = self
                .bodies
                .iter()
                .filter(|b| b.hash == hash && !keep.contains(&&b.raw[..]))
                .min_by_key(|b| b.round)
                .map(|b| b.raw.clone())?;
            self.drop_body(&victim);
        }
        if !needed && !self.make_room(n, raw.len(), round) {
            return None;
        }
        if !self.ids.contains(&hash) {
            self.ids.push(hash);
        }
        let raw = Arc::new(raw);
        self.held += raw.len();
        self.bodies.push(Body { hash, raw: raw.clone(), block: Arc::new(block), round });
        Some(raw)
    }

    /// Building, executing or rolling back a block can change the two bodies
    /// that are needed: let go of those that no longer are, if over the budget.
    pub fn enforce(&mut self, n: &Node) {
        if self.held <= self.max_held_bytes {
            return;
        }
        if self.make_room(n, 0, self.round) {
            return;
        }
        // Only bodies of the current round that are not needed can still be over
        // the budget here. The proposal being voted goes last.
        let needed = self.needed(n);
        let current = self.proposals.get(&self.round).map(|kept| kept.raw.clone());
        let mut ordinary: Vec<Arc<Vec<u8>>> = Vec::new();
        for id in &self.ids {
            ordinary.extend(self.bodies.iter().filter(|b| b.hash == *id && !needed.contains(&&b.raw[..])).map(|b| b.raw.clone()));
        }
        ordinary.sort_by_key(|raw| current.as_ref().is_some_and(|c| Arc::ptr_eq(c, raw)));
        for raw in ordinary {
            self.drop_body(&raw);
            if self.held <= self.allowance(n) {
                break;
            }
        }
    }

    /// Let bodies go until `size` more bytes fit: rounds older than both `round`
    /// and the current round first, the oldest first; then, when the room is for
    /// the current round, future rounds, the farthest first. The needed bodies
    /// always stay. False if it cannot fit.
    fn make_room(&mut self, n: &Node, size: usize, round: u32) -> bool {
        if self.held + size <= self.allowance(n) {
            return true;
        }
        let needed: Vec<Vec<u8>> = self.needed(n).iter().map(|raw| raw.to_vec()).collect();
        let limit = round.min(self.round);
        let mut by_round: Vec<(Arc<Vec<u8>>, u32)> = self.bodies.iter().map(|b| (b.raw.clone(), b.round)).collect();
        by_round.sort_by_key(|(_, r)| *r);
        for (raw, r) in &by_round {
            if self.held + size <= self.allowance(n) || *r >= limit {
                break;
            }
            if !needed.contains(raw) {
                self.drop_body(raw);
            }
        }
        if self.held + size > self.allowance(n) && round == self.round {
            let mut farthest: Vec<(Arc<Vec<u8>>, u32)> = self.bodies.iter().map(|b| (b.raw.clone(), b.round)).collect();
            farthest.sort_by_key(|(_, r)| std::cmp::Reverse(*r));
            for (raw, r) in &farthest {
                if self.held + size <= self.allowance(n) || *r <= self.round {
                    break;
                }
                if !needed.contains(raw) {
                    self.drop_body(raw);
                }
            }
        }
        self.held + size <= self.allowance(n)
    }

    /// Forget a body held, and the proposals that carried it.
    fn drop_body(&mut self, raw: &Arc<Vec<u8>>) {
        let Some(at) = self.bodies.iter().position(|b| Arc::ptr_eq(&b.raw, raw)) else { return };
        let body = self.bodies.remove(at);
        if !self.bodies.iter().any(|b| b.hash == body.hash) {
            self.ids.retain(|id| *id != body.hash);
        }
        self.proposals.retain(|_, kept| !Arc::ptr_eq(&kept.raw, &body.raw));
        self.held -= body.raw.len();
    }

    /// The bodies held under this block id that were not refused, the one already
    /// executed first, and this node's own block always among them, even when the
    /// id has its quota.
    fn find_block(&self, n: &Node, block_hash: &Hash) -> Vec<(Arc<Vec<u8>>, Arc<Block>)> {
        let mut found: Vec<(Arc<Vec<u8>>, Arc<Block>)> =
            self.bodies.iter().filter(|b| b.hash == *block_hash).map(|b| (b.raw.clone(), b.block.clone())).collect();
        let valid = n.me.valid_bytes();
        if let (Some(block), Some(raw)) = (&n.me.valid_block, valid) {
            if block.hash() == *block_hash && !found.iter().any(|(held, _)| held[..] == *raw) {
                found.push((Arc::new(raw.to_vec()), Arc::new(block.clone())));
            }
        }
        let pending = n.chain.pending_raw();
        found.retain(|(raw, _)| !self.failed.contains(&digest(raw)));
        found.sort_by_key(|(raw, _)| (Some(&raw[..]) != pending, Some(&raw[..]) != valid));
        found
    }

    // ------------------------------------------------------------------ rules
    fn check_votes(&mut self, n: &mut Node, round: u32) {
        if !self.running {
            return;
        }
        let validators = n.chain.validators.clone();
        let total: u64 = validators.values().map(|v| *v as u64).sum();
        let need = quorum(total);
        let height = self.height;

        // 1. A precommit quorum in any round makes the block final.
        let precommits = self.precommits.round(round).to_vec();
        for (block_hash, stake) in stakes(&precommits, &validators) {
            if block_hash != NIL && stake >= need {
                let blocks = self.find_block(n, &block_hash);
                let votes: Vec<Vote> = precommits.iter().filter(|v| v.block_hash == block_hash).cloned().collect();
                if !blocks.is_empty() && self.commit(n, blocks, round, votes) {
                    return;
                }
                // no valid body held yet: the rounds go on, and catching up fetches the block
            }
        }

        // 2. More than 1/3 of the votes are already in a later round: join it.
        if round > self.round {
            let mut voters: Vec<Address> = self.prevotes.round(round).iter().map(|v| v.validator).collect();
            for v in &precommits {
                if !voters.contains(&v.validator) {
                    voters.push(v.validator);
                }
            }
            let weight: u64 = voters.iter().map(|a| validators.get(a).copied().unwrap_or(0) as u64).sum();
            if weight * 3 > total {
                self.start_round(n, round);
            }
            return;
        }
        if round < self.round {
            return;
        }

        // 3. A prevote quorum: lock and precommit.
        if self.step == Step::Prevote {
            let prevotes = self.prevotes.round(round).to_vec();
            let pv_stakes = stakes(&prevotes, &validators);
            let winner = pv_stakes.iter().find(|(_, stake)| *stake >= need).map(|(hash, _)| *hash);
            match (winner, self.proposed(round)) {
                (Some(NIL), _) => self.precommit_nil(n),
                (Some(winner), Some((hash, block))) if hash == winner => {
                    let polka: Vec<Vote> = prevotes.iter().filter(|v| v.block_hash == winner).cloned().collect();
                    let vote = n.me.on_polka(n.chain, &block, round, &polka);
                    self.enforce(n);
                    self.step = Step::Precommit;
                    if let Some(vote) = vote {
                        self.emit(n, vote);
                    } else if n.me.storage_error.is_some() {
                        self.polka = Some((block, polka)); // its disk refused: asked again by retry
                    }
                }
                _ => {
                    if pv_stakes.iter().map(|(_, stake)| stake).sum::<u64>() >= need {
                        self.once(n, self.timing.prevote, Alarm::NoPrevoteQuorum, round);
                    }
                }
            }
            if !self.is_current(height, round) {
                return;
            }
        }

        // 4. Precommits from 2/3 without agreement: give the round a last delay.
        let all: u64 = stakes(self.precommits.round(round), &validators).iter().map(|(_, stake)| stake).sum();
        if all >= need {
            self.once(n, self.timing.precommit, Alarm::NoPrecommitQuorum, round);
        }
    }

    /// Make final the first body that holds. False if none does.
    fn commit(&mut self, n: &mut Node, blocks: Vec<(Arc<Vec<u8>>, Arc<Block>)>, round: u32, votes: Vec<Vote>) -> bool {
        let commit = Commit { height: self.height, round, block_hash: blocks[0].1.hash(), votes };
        let mut done = None;
        for (raw, block) in &blocks {
            let result = n.me.on_commit(n.chain, n.mempool, block, &commit);
            self.enforce(n);
            match result {
                Ok(()) => {
                    done = Some(block.clone());
                    break;
                }
                // the votes, not the body: it is tried again later
                Err(CommitError::Certificate(_)) => return false,
                // the body itself is wrong: never tried again at this height
                Err(CommitError::Block(_)) => {
                    self.failed.insert(digest(raw));
                }
            }
        }
        // none held: cannot happen with an honest 2/3; never stop the node on it
        let Some(block) = done else { return false };
        self.last_commit = n.now;
        self.out.push(Out::Final((*block).clone(), commit));
        self.new_height(n);
        true
    }

    // --------------------------------------------------- for whoever watches
    /// The rounds that have a proposal.
    pub fn proposal_rounds(&self) -> Vec<u32> {
        self.proposals.keys().copied().collect()
    }

    /// The votes of a kind, by round, in the order the rounds and the votes came.
    pub fn votes(&self, kind: u8) -> &[(u32, Vec<Vote>)] {
        if kind == PREVOTE { &self.prevotes.0 } else { &self.precommits.0 }
    }

    /// The bodies held: their bytes and the latest round that brought each, block
    /// ids in the order they came, the bodies of an id in the order they came.
    pub fn bodies(&self) -> Vec<(&[u8], u32)> {
        let mut out = Vec::new();
        for id in &self.ids {
            out.extend(self.bodies.iter().filter(|b| b.hash == *id).map(|b| (&b.raw[..], b.round)));
        }
        out
    }

    /// The same bodies in the order they came, whatever their id.
    pub fn bodies_by_arrival(&self) -> Vec<(&[u8], u32)> {
        self.bodies.iter().map(|b| (&b.raw[..], b.round)).collect()
    }

    /// Bytes of bodies held, and how many bodies were refused at this height.
    pub fn held(&self) -> (usize, usize) {
        (self.held, self.failed.len())
    }
}
