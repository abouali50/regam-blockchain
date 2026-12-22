//! Pending transactions (regam/mempool.py).
//!
//! Auteur : Aziz Mernissi
//!
//! The fee is fixed, so there is no auction: transactions leave in arrival order,
//! each sender's in nonce order. Designed against spam: cheap checks run before the
//! signature check, the costly puzzle check of a mining ticket runs last, every
//! sender has a bounded queue and the pool has a bounded size.
//!
//! This queue decides nothing about the chain: a block is checked in full whatever
//! queue it came from. It is still ported check for check, in the same order and
//! with the same words as the Python queue, so that a transaction is accepted or
//! refused by a Rust node exactly as by a Python node.

use crate::assets::{self, Collection, Piece, Token};
use crate::chain::Chain;
use crate::crypto::{Address, Hash};
use crate::exec::{self, check_static, gas_limit_of, is_contract_kind, is_nft_kind, is_token_kind, Active, Refused, Rule};
use crate::polw;
use crate::rsvm::host::code_key;
use crate::rsvm::receipt;
use crate::tx::*;
use std::cmp::Reverse;
use std::collections::{BTreeMap, BinaryHeap, HashMap, HashSet};

/// A transaction whose nonce leaves a gap cannot be included until the gap is
/// filled. A few are accepted (gossip may deliver a burst out of order), but they
/// expire, so that funded accounts cannot fill the pool with transactions that
/// never run and turn honest payments away.
pub const MAX_NONCE_GAP: u64 = 16;
/// Five minutes.
pub const GAP_EXPIRY_BLOCKS: u64 = 150;

fn no<T>(why: &str) -> Rule<T> {
    Err(Refused(why.to_string()))
}

struct Entry {
    /// Order of arrival; a replacement keeps the place of what it replaces.
    seq: u64,
    /// The height of the next block when it arrived.
    born: u64,
    hash: Hash,
    tx: Transaction,
}

pub struct Mempool {
    pub max_size: usize,
    pub max_per_sender: u64,
    /// Blocks after which a transaction stuck behind a missing nonce is dropped.
    pub gap_expiry: u64,
    by_sender: HashMap<Address, BTreeMap<u64, Entry>>,
    size: usize,
    /// Sender -> nonce of its pending ticket.
    tickets: HashMap<Address, u64>,
    /// Senders of a bad ticket this epoch.
    strikes: HashSet<Address>,
    epoch: Option<u64>,
    seq: u64,
}

impl Default for Mempool {
    fn default() -> Self {
        Self::new(20_000, 64)
    }
}

/// The most a transaction can take from the spendable balance; `created` is the
/// creation fee of the next block.
fn cost(tx: &Transaction, created: u128) -> u128 {
    if tx.kind == TOKEN_CREATE || tx.kind == COLLECTION_CREATE {
        return tx.fee as u128 + created;
    }
    // A contract transaction may spend its whole fee (block fee plus all its gas)
    // and sends its amount along.
    let sends = tx.kind == TRANSFER || tx.kind == STAKE || is_contract_kind(tx.kind);
    tx.fee as u128 + if sends { tx.amount as u128 } else { 0 }
}

/// Units of the token `tid` that a pending transaction takes from its sender:
/// sent, destroyed, or joined to a contract call.
fn token_spent(tx: &Transaction, tid: &[u8]) -> u128 {
    if tx.kind == TOKEN_TRANSFER || tx.kind == TOKEN_BURN {
        return if tx.payload == tid { tx.amount as u128 } else { 0 };
    }
    if tx.kind == CONTRACT_CALL_TOKEN && receipt::call_token(&tx.payload) == tid {
        return receipt::call_token_amount(&tx.payload) as u128;
    }
    0
}

/// The piece (collection id | number) a pending transaction takes from its sender:
/// given, destroyed, or joined to a contract call.
fn piece_given(tx: &Transaction) -> Option<&[u8]> {
    if tx.kind == NFT_TRANSFER || tx.kind == NFT_BURN {
        return Some(&tx.payload);
    }
    if tx.kind == CONTRACT_CALL_NFT {
        return tx.payload.get(..receipt::CALL_NFT_HEAD);
    }
    None
}

impl Mempool {
    pub fn new(max_size: usize, max_per_sender: u64) -> Self {
        Self {
            max_size,
            max_per_sender,
            gap_expiry: GAP_EXPIRY_BLOCKS,
            by_sender: HashMap::new(),
            size: 0,
            tickets: HashMap::new(),
            strikes: HashSet::new(),
            epoch: None,
            seq: 0,
        }
    }

    pub fn len(&self) -> usize {
        self.size
    }

    pub fn is_empty(&self) -> bool {
        self.size == 0
    }

    /// Does this identity have a ticket waiting?
    pub fn has_ticket(&self, sender: &Address) -> bool {
        self.tickets.contains_key(sender)
    }

    /// The identities with a ticket waiting.
    pub fn ticket_senders(&self) -> Vec<Address> {
        let mut out: Vec<Address> = self.tickets.keys().copied().collect();
        out.sort();
        out
    }

    /// Is a transaction with this hash waiting?
    pub fn contains(&self, sender: &Address, nonce: u64, hash: &Hash) -> bool {
        self.by_sender.get(sender).and_then(|q| q.get(&nonce)).is_some_and(|e| &e.hash == hash)
    }

    /// Nonce the sender's next transaction should use.
    pub fn pending_nonce(&self, chain: &Chain, sender: &Address) -> u64 {
        let mut nonce = chain.state.view(sender).nonce;
        if let Some(queue) = self.by_sender.get(sender) {
            while queue.contains_key(&nonce) {
                nonce += 1;
            }
        }
        nonce
    }

    fn roll_epoch(&mut self, epoch: u64) {
        if self.epoch == Some(epoch) {
            return;
        }
        self.epoch = Some(epoch);
        self.strikes.clear();
        // tickets of the epoch that ended
        let old: Vec<(Address, u64)> = self.tickets.iter().map(|(a, n)| (*a, *n)).collect();
        for (sender, nonce) in old {
            self.remove(&sender, nonce);
        }
    }

    fn remove(&mut self, sender: &Address, nonce: u64) {
        let Some(queue) = self.by_sender.get_mut(sender) else { return };
        let Some(entry) = queue.remove(&nonce) else { return };
        if entry.tx.kind == TICKET {
            self.tickets.remove(sender);
        }
        self.size -= 1;
        if queue.is_empty() {
            self.by_sender.remove(sender);
        }
    }

    /// Admit a transaction, or say why not, in the words of the Python queue.
    pub fn add(&mut self, chain: &Chain, tx: Transaction) -> Rule<()> {
        let p = &chain.params;
        let height = chain.height() + 1;
        check_static(&tx, p, Active::at(&chain.rules, height))?;
        if tx.chain_id != p.chain_id {
            return no("wrong chain id");
        }
        let sender = tx.sender();
        let st = &chain.state;
        let acc = st.view(&sender);
        if tx.nonce < acc.nonce {
            return no("nonce already used");
        }
        if tx.nonce as u128 >= acc.nonce as u128 + self.max_per_sender as u128
            || tx.nonce as u128 > self.pending_nonce(chain, &sender) as u128 + MAX_NONCE_GAP as u128
        {
            return no("nonce too far ahead");
        }
        let base_fee = chain.next_base_fee();
        if tx.fee < base_fee {
            return no("fee below the current fee");
        }
        let kind = tx.kind;
        {
            // Everything this sender has pending, in any order of arrival, must fit in
            // what it holds: the queue stays executable from the first nonce to the
            // last. A replacement takes its old place.
            let empty = BTreeMap::new();
            let queue = self.by_sender.get(&sender).unwrap_or(&empty);
            let others = || queue.iter().filter(|(n, _)| **n != tx.nonce).map(|(_, e)| &e.tx);
            let created = chain.rules.create_fee(height);
            let spendable = acc.balance as i128 - acc.locked(height) as i128;
            let wanted = cost(&tx, created) + others().map(|t| cost(t, created)).sum::<u128>();
            if spendable < wanted as i128 {
                return no("insufficient balance");
            }
            if is_token_kind(kind) && kind != TOKEN_CREATE {
                let tid = &tx.payload[..];
                let Some(raw) = st.record(&assets::token_key(tid)) else {
                    return no("unknown token");
                };
                let token = Token::decode(raw).map_err(|e| Refused(format!("malformed token record: {e}")))?;
                if kind == TOKEN_MINT || kind == TOKEN_CLOSE {
                    if token.creator != sender {
                        return no("only the creator of a token may issue it or close its issue");
                    }
                    // A closing that waits counts as done, and the issues that wait count
                    // in the supply: what enters the queue can run, first nonce to last.
                    let same = || others().filter(|t| t.payload == tx.payload);
                    if !token.open || same().any(|t| t.kind == TOKEN_CLOSE) {
                        return no("the issue of this token is closed");
                    }
                    let queued: u128 = same().filter(|t| t.kind == TOKEN_MINT).map(|t| t.amount as u128).sum();
                    if token.supply.checked_add(queued).and_then(|s| s.checked_add(tx.amount as u128)).is_none() {
                        return no("the token would exceed the largest supply");
                    }
                } else {
                    // Same rule for a token: all that is pending for it, sent, destroyed
                    // or joined to a contract call, must fit in what is held.
                    let queued: u128 = others().map(|t| token_spent(t, tid)).sum();
                    if exec::token_units(st, tid, &sender) < tx.amount as u128 + queued {
                        return no("insufficient token balance");
                    }
                }
            }
            if is_nft_kind(kind) && kind != COLLECTION_CREATE {
                // What a block would refuse for a collection or a piece, seen from the
                // last final block and from what this sender already has waiting.
                let cid = &tx.payload[..tx.payload.len().min(32)];
                let Some(raw) = st.record(&assets::collection_key(cid)) else {
                    return no("unknown collection");
                };
                let collection = Collection::decode(raw).map_err(|e| Refused(format!("malformed collection record: {e}")))?;
                if kind == NFT_MINT || kind == COLLECTION_CLOSE {
                    if collection.creator != sender {
                        return no("only the creator of a collection may add a piece or close it");
                    }
                    if !collection.open || others().any(|t| t.kind == COLLECTION_CLOSE && t.payload == cid) {
                        return no("this collection is closed");
                    }
                } else {
                    let number = tx.payload[cid.len()..].iter().fold(0u128, |acc, b| (acc << 8) | *b as u128);
                    let found = u64::try_from(number).ok().and_then(|n| st.record(&assets::piece_key(cid, n)));
                    let Some(raw) = found else {
                        return no("unknown piece");
                    };
                    let piece = Piece::decode(raw).map_err(|e| Refused(format!("malformed piece record: {e}")))?;
                    if piece.owner != sender {
                        return no("only the owner of a piece may give it or destroy it");
                    }
                    if others().any(|t| piece_given(t) == Some(&tx.payload[..])) {
                        return no("this piece is already being given or destroyed");
                    }
                }
            }
            if is_contract_kind(kind) {
                // What apply_tx would refuse for sure is refused now, so a transaction
                // that can never run does not sit in the queue: a call to an address
                // without a contract (as of the last final block), or a fee that does
                // not even buy the gas the transaction needs before its first instruction.
                if kind != CONTRACT_DEPLOY && st.record(&code_key(&tx.to)).is_none() {
                    return no("no contract at this address");
                }
                let needed = if kind == CONTRACT_DEPLOY {
                    let (_, runtime, _) = exec::parse_deploy(&tx.payload)?;
                    receipt::intrinsic_gas(tx.payload.len(), true, runtime.len(), receipt::Joined::Nothing)
                } else {
                    receipt::intrinsic_gas(tx.payload.len(), false, 0, receipt::Joined::of(kind))
                };
                if gas_limit_of(tx.fee, base_fee) < needed {
                    return no("the fee does not cover the gas of the transaction");
                }
                if kind == CONTRACT_CALL_TOKEN {
                    // The tokens joined to the call are spent like a transfer: with all
                    // that already waits for this token, they must fit in what is held.
                    let tid = receipt::call_token(&tx.payload);
                    if st.record(&assets::token_key(tid)).is_none() {
                        return no("unknown token");
                    }
                    let queued: u128 = others().map(|t| token_spent(t, tid)).sum();
                    if exec::token_units(st, tid, &sender) < receipt::call_token_amount(&tx.payload) as u128 + queued {
                        return no("insufficient token balance");
                    }
                }
                if kind == CONTRACT_CALL_NFT {
                    // The piece joined to the call is given like any piece: its sender
                    // owns it, and nothing waiting already gives, destroys or joins it.
                    let pid = &tx.payload[..receipt::CALL_NFT_HEAD];
                    let key = assets::piece_key(receipt::call_piece(&tx.payload), receipt::call_piece_number(&tx.payload));
                    let Some(raw) = st.record(&key) else {
                        return no("unknown piece");
                    };
                    let piece = Piece::decode(raw).map_err(|e| Refused(format!("malformed piece record: {e}")))?;
                    if piece.owner != sender {
                        return no("only the owner of a piece may join it to a call");
                    }
                    if others().any(|t| piece_given(t) == Some(pid)) {
                        return no("this piece is already being given or destroyed");
                    }
                }
            }
            if kind == UNSTAKE {
                let queued: u128 = others().filter(|t| t.kind == UNSTAKE).map(|t| t.amount as u128).sum();
                if acc.stake < tx.amount as u128 + queued {
                    return no("insufficient deposit");
                }
                if height >= chain.rules.mandate_lock && acc.stake - tx.amount as u128 - queued < st.mandate_backing(&sender, p) {
                    return no(
                        "this deposit backs the votes of a committee member: it can be withdrawn once the member \
                         leaves the committee",
                    );
                }
            }
        }
        let (epoch, seed) = chain.mining_info();
        if kind == TICKET {
            self.roll_epoch(epoch);
            let ticket_epoch = tx.payload.get(..8).map(|b| u64::from_be_bytes(b.try_into().expect("8 bytes")));
            if ticket_epoch != Some(epoch) {
                return no("ticket for another epoch");
            }
            if acc.jailed || acc.stake < p.min_deposit {
                return no("mining requires the minimum deposit");
            }
            if acc.ticket_epoch == Some(epoch) || self.tickets.contains_key(&sender) {
                return no("this identity already has a ticket for the epoch");
            }
            if self.strikes.contains(&sender) {
                return no("an invalid ticket was already sent for this epoch");
            }
        }
        let hash = tx.hash();
        let old = self.by_sender.get(&sender).and_then(|q| q.get(&tx.nonce)).map(|e| (e.seq, e.hash, e.tx.fee, e.tx.kind));
        if let Some((_, old_hash, old_fee, _)) = old {
            if old_hash == hash {
                return no("already known");
            }
            if tx.fee <= old_fee {
                return no("a transaction with this nonce is already pending; a replacement must accept a higher fee");
            }
        }
        if !tx.verify_signature() {
            return no("invalid signature");
        }
        if kind == TICKET && chain.puzzle_version() == 2 {
            // Equihash and the hash onion: a few microseconds, nothing to strike.
            exec::check_ticket2(st, p, &tx, &sender, epoch, &seed)?;
        } else if kind == TICKET && !polw::verify(p, &seed, &tx.sender_pub, tx.payload.get(8..16).unwrap_or(&[])) {
            self.strikes.insert(sender); // one costly check per identity and per epoch
            return no("the ticket does not solve the puzzle");
        }
        let seq = match old {
            None => {
                if self.size >= self.max_size && !self.evict_stuck(chain) {
                    return no("mempool full");
                }
                self.size += 1;
                self.seq += 1;
                self.seq
            }
            Some((seq, _, _, old_kind)) => {
                // a replacement keeps its place in the queue
                if old_kind == TICKET {
                    self.tickets.remove(&sender);
                }
                seq
            }
        };
        let nonce = tx.nonce;
        // an eviction may have just emptied this sender's queue
        self.by_sender.entry(sender).or_default().insert(nonce, Entry { seq, born: height, hash, tx });
        if kind == TICKET {
            self.tickets.insert(sender, nonce);
        }
        Ok(())
    }

    /// Nonces of `sender` that wait behind a missing one.
    /// Does this pending transaction give, destroy or join a piece that, as of the
    /// last final block, no longer exists or is no longer its sender's?
    fn piece_lost(chain: &Chain, tx: &Transaction, sender: &Address) -> bool {
        let Some(pid) = piece_given(tx) else { return false };
        if pid.len() != receipt::CALL_NFT_HEAD {
            return false;
        }
        let number = u64::from_be_bytes(pid[32..].try_into().expect("8 bytes"));
        match chain.state.record(&assets::piece_key(&pid[..32], number)) {
            Some(raw) => Piece::decode(raw).map_or(true, |piece| &piece.owner != sender),
            None => true,
        }
    }

    fn stuck(chain: &Chain, sender: &Address, queue: &BTreeMap<u64, Entry>) -> Vec<u64> {
        let mut ready = chain.state.view(sender).nonce;
        while queue.contains_key(&ready) {
            ready += 1;
        }
        queue.keys().copied().filter(|n| *n > ready).collect()
    }

    /// Full pool: make room by dropping the newest transaction that cannot run
    /// before a missing nonce arrives. False if every pending one can run.
    fn evict_stuck(&mut self, chain: &Chain) -> bool {
        let mut newest: Option<(u64, Address, u64)> = None;
        for (sender, queue) in &self.by_sender {
            for n in Self::stuck(chain, sender, queue) {
                let seq = queue[&n].seq;
                if newest.is_none_or(|(best, _, _)| seq > best) {
                    newest = Some((seq, *sender, n));
                }
            }
        }
        match newest {
            Some((_, sender, nonce)) => {
                self.remove(&sender, nonce);
                true
            }
            None => false,
        }
    }

    /// First come, first served, keeping each sender's transactions in nonce order.
    pub fn select(&self, chain: &Chain, base_fee: u64, limit: usize, max_tickets: Option<usize>) -> Vec<&Transaction> {
        let mut heap = BinaryHeap::new();
        for (sender, queue) in &self.by_sender {
            if let Some(entry) = queue.get(&chain.state.view(sender).nonce) {
                heap.push(Reverse((entry.seq, entry.hash, *sender, entry.tx.nonce)));
            }
        }
        let mut out = Vec::new();
        let mut tickets = 0;
        while out.len() < limit {
            let Some(Reverse((_, _, sender, nonce))) = heap.pop() else { break };
            let queue = &self.by_sender[&sender];
            let tx = &queue[&nonce].tx;
            if tx.fee < base_fee {
                continue; // waits until the congestion surcharge falls
            }
            if tx.kind == TICKET {
                if max_tickets.is_some_and(|most| tickets >= most) {
                    continue; // next block
                }
                tickets += 1;
            }
            out.push(tx);
            if let Some(entry) = nonce.checked_add(1).and_then(|n| queue.get(&n)) {
                heap.push(Reverse((entry.seq, entry.hash, sender, entry.tx.nonce)));
            }
        }
        out
    }

    /// Drop transactions made obsolete by a committed block, and those stuck
    /// behind a missing nonce for too long.
    pub fn prune<'a>(&mut self, chain: &Chain, senders: impl IntoIterator<Item = &'a Address>) {
        let senders: HashSet<&Address> = senders.into_iter().collect();
        for sender in senders {
            let Some(queue) = self.by_sender.get(sender) else { continue };
            let nonce = chain.state.view(sender).nonce;
            let mut gone: Vec<u64> = queue.range(..nonce).map(|(n, _)| *n).collect();
            // A piece that left its owner with this block (given, destroyed, joined to a
            // call) may still be named by another transaction of the same owner: no
            // block will ever carry it, and it would hold the owner's next nonce for
            // nothing (regam/mempool.py, review of 22 December 2026).
            gone.extend(queue.range(nonce..).filter(|(_, e)| Self::piece_lost(chain, &e.tx, sender)).map(|(n, _)| *n));
            for n in gone {
                self.remove(sender, n);
            }
        }
        if chain.height() > self.gap_expiry && self.size > 0 {
            let horizon = chain.height() - self.gap_expiry;
            let mut late = Vec::new();
            for (sender, queue) in &self.by_sender {
                for n in Self::stuck(chain, sender, queue) {
                    if queue[&n].born < horizon {
                        late.push((*sender, n));
                    }
                }
            }
            for (sender, n) in late {
                self.remove(&sender, n);
            }
        }
        self.roll_epoch(chain.mining_info().0);
    }
}
