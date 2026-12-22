//! The rules that change the state (regam/state.py, regam/transaction.py):
//! what a transaction must satisfy, what it does, how a block opens and closes,
//! how an epoch ends and the committee is drawn.
//!
//! Auteur : Aziz Mernissi
//!
//! Every check of a transaction happens before anything moves, so a refused
//! transaction leaves the state untouched. The refusal messages are those of the
//! Python code, word for word: the tests compare them, so both implementations
//! refuse the same transaction for the same reason, in the same order.

use crate::assets::{self, Collection, Piece, Token};
use crate::beacon::{self, Onion};
use crate::block::Evidence;
use crate::codec::Reader;
use crate::crypto::{self, h, Address, Hash, PUB_LEN, SIG_LEN, ZERO_ADDR};
use crate::params::Params;
use crate::polw;
use crate::rsvm::host::{code_key, Base, Changes, Env};
use crate::rsvm::receipt::{
    self, ContractTx, BLOCK_GAS_LIMIT, CODE_DEPOSIT_GAS, DEPLOY_GAS, GAS_PRICE, MAX_ARGS, MAX_CODE, MAX_INIT,
    MAX_TX_GAS, TX_DATA_GAS, TX_GAS,
};
use crate::rsvm::receipt::Joined;
use crate::rules::Rules;
use crate::state::{Account, State};
use crate::tx::*;
use std::collections::{BTreeMap, HashSet};

pub const MAX_CALLDATA: usize = 4_096;
pub const MAX_DEPLOY_PAYLOAD: usize = 12 + MAX_INIT + MAX_CODE + MAX_ARGS;
const PUBLIC: u8 = 0;
const HIDDEN: u8 = 1;

/// A transaction or a block that the rules refuse, with the reason.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Refused(pub String);

impl std::fmt::Display for Refused {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.0)
    }
}

impl std::error::Error for Refused {}

pub type Rule<T> = Result<T, Refused>;

fn no<T>(why: impl Into<String>) -> Rule<T> {
    Err(Refused(why.into()))
}

fn because(why: String) -> Refused {
    Refused(why)
}

static EMPTY: Account = Account {
    balance: 0,
    nonce: 0,
    stake: 0,
    jailed: false,
    pubkey: Vec::new(),
    unbonding: Vec::new(),
    vesting: None,
    ticket_epoch: None,
    barred_until: 0,
    strikes: 0,
};

impl Base for State {
    fn record(&self, key: &Hash) -> Option<Vec<u8>> {
        self.records.get(key).cloned()
    }
    fn balance(&self, addr: &Address) -> u128 {
        self.accounts.get(addr).map_or(0, |a| a.balance)
    }
}

// ------------------------------------------------------------------ committee

/// Votes a locked deposit gives in the committee: one per `min_deposit`, capped.
pub fn votes_of(deposit: u128, p: &Params) -> u32 {
    (deposit / p.min_deposit).min(p.max_lottery_entries as u128) as u32
}

/// Committee of an epoch: its members (sorted) and the votes of each.
///
/// While there are at most `committee_max` candidates they all sit with all
/// their votes. Beyond that, `committee_max` votes are drawn among all the votes
/// of the candidates: each vote is hashed with the seed and the smallest hashes
/// win. Integers only, so every node computes the same committee.
pub fn draw_committee(candidates: &BTreeMap<Address, u128>, seed: &Hash, p: &Params) -> (Vec<Address>, Vec<u32>) {
    let mut votes: BTreeMap<Address, u32> =
        candidates.iter().map(|(a, d)| (*a, votes_of(*d, p))).filter(|(_, n)| *n > 0).collect();
    if votes.len() > p.committee_max as usize {
        let mut scored: Vec<(Hash, Address)> = Vec::new();
        for (a, n) in &votes {
            for j in 0..*n {
                scored.push((h(b"regam/lottery", &[seed, a, &j.to_be_bytes()]), *a));
            }
        }
        scored.sort_unstable();
        votes = BTreeMap::new();
        for (_, a) in scored.iter().take(p.committee_max as usize) {
            *votes.entry(*a).or_insert(0) += 1;
        }
    }
    (votes.keys().copied().collect(), votes.values().copied().collect())
}

impl State {
    /// Read-only view of an account; an unknown address is an empty account.
    pub fn view(&self, addr: &Address) -> &Account {
        self.accounts.get(addr).unwrap_or(&EMPTY)
    }

    pub fn eligible(&self, acc: &Account, p: &Params) -> bool {
        acc.stake >= p.min_deposit && !acc.jailed && !acc.pubkey.is_empty() && acc.barred_until <= self.epoch
    }

    /// Part of a deposit that backs the votes of a sitting committee member: it
    /// stays locked until the member leaves the committee (0 for anyone else).
    pub fn mandate_backing(&self, addr: &Address, p: &Params) -> u128 {
        match self.committee.iter().position(|a| a == addr) {
            Some(i) => self.committee_votes[i] as u128 * p.min_deposit,
            None => 0,
        }
    }

    /// Committee members able to vote now, with the votes each one holds.
    pub fn validator_set(&self, p: &Params) -> BTreeMap<Address, u32> {
        self.committee
            .iter()
            .zip(&self.committee_votes)
            .filter(|(a, _)| self.eligible(self.view(a), p))
            .map(|(a, n)| (*a, *n))
            .collect()
    }

    /// Count who signed the previous block: its votes travel in this one.
    ///
    /// A member that misses `max_missed_votes` blocks in a row is put aside. It
    /// pays no fine: it leaves the committee at once and may not sit again for
    /// `exclusion_epochs` (doubled each time it happens again). Never more than
    /// a third of the votes in one epoch.
    pub fn note_votes(&mut self, height: u64, signers: &HashSet<Address>, p: &Params) {
        if height < 2 || p.max_missed_votes == 0 || p.is_epoch_start(height - 1) {
            return; // the first block of an epoch is voted by the committee of the epoch before
        }
        let epoch = p.epoch_of(height);
        let total: u64 = self.committee_votes.iter().map(|n| *n as u64).sum();
        for i in 0..self.committee.len() {
            let addr = self.committee[i];
            if signers.contains(&addr) {
                self.committee_missed[i] = 0;
                continue;
            }
            if !self.eligible(self.view(&addr), p) {
                continue;
            }
            self.committee_missed[i] += 1;
            if self.committee_missed[i] < p.max_missed_votes {
                continue;
            }
            self.committee_missed[i] = 0;
            let votes = self.committee_votes[i];
            if (self.excluded_votes as u64 + votes as u64) * 3 < total {
                let acc = self.account_mut(&addr);
                let pause = if acc.strikes < 64 { (p.exclusion_epochs as u128) << acc.strikes } else { u128::MAX };
                acc.barred_until = epoch + pause.min(p.exclusion_epochs_max as u128) as u64;
                acc.strikes += 1;
                self.excluded_votes += votes;
            }
        }
    }

    /// Fold the values revealed in the epoch that just closed into the beacon.
    fn roll_beacon(&mut self, closed_epoch: u64) -> Hash {
        let (previous, mix) = read_beacon(self.records.get(&beacon::beacon_key()));
        let value = beacon::roll(&previous, closed_epoch, &mix);
        let mut record = value.to_vec();
        record.extend_from_slice(&beacon::ZERO);
        self.set_record(beacon::beacon_key(), Some(record));
        value
    }

    /// Pay the miners of the epoch that just ended, then draw the committee of
    /// the next epoch among those of them who stood as candidates.
    fn close_epoch(&mut self, seed: &Hash, epoch_start: u64, p: &Params, rules: &Rules) {
        let miners = self.tickets.clone();
        let count = miners.len() as u128;
        if epoch_start >= rules.deposit_shares {
            // One share per whole `min_deposit` still locked now, with no cap: an
            // address of 5 000 earns what five addresses of 1 000 earn (rules.rs).
            let shares: Vec<u128> = miners.iter().map(|a| self.view(a).stake / p.min_deposit).collect();
            let total: u128 = shares.iter().sum();
            if total > 0 && self.ticket_pool >= total {
                let unit = self.ticket_pool / total;
                for (addr, n) in miners.iter().zip(&shares) {
                    if *n > 0 {
                        self.account_mut(addr).balance += unit * n;
                    }
                }
                self.ticket_pool -= unit * total; // the remainder stays for the next epoch
            }
        } else if count > 0 && self.ticket_pool >= count {
            let share = self.ticket_pool / count;
            for addr in &miners {
                self.account_mut(addr).balance += share;
            }
            self.ticket_pool -= share * count; // the remainder stays for the next epoch
        }
        let candidates: BTreeMap<Address, u128> = self
            .candidates
            .iter()
            .filter(|a| self.eligible(self.view(a), p))
            .map(|a| (*a, self.view(a).stake))
            .collect();
        if candidates.len() >= p.committee_min as usize {
            (self.committee, self.committee_votes) = draw_committee(&candidates, seed, p);
        } else if epoch_start >= rules.mandate_lock {
            // Too few candidates: the previous committee stays, but no member keeps
            // more votes than its deposit covers now.
            let capped: Vec<u32> = self
                .committee
                .iter()
                .zip(&self.committee_votes)
                .map(|(a, n)| (*n).min(votes_of(self.view(a).stake, p)))
                .collect();
            if capped.iter().any(|n| *n > 0) {
                self.committee_votes = capped;
            }
        }
        self.committee_missed = vec![0; self.committee.len()];
        self.excluded_votes = 0;
    }

    // -------------------------------------------------------- block lifecycle
    pub fn begin_block(&mut self, height: u64, parent_hash: &Hash, timestamp_ms: u64, p: &Params, rules: &Rules) {
        self.receipts_rsvm.clear();
        self.block_gas_used = 0;
        self.block_timestamp_ms = timestamp_ms;
        self.epoch = p.epoch_of(height);
        if let Some(addrs) = self.queue.remove(&height) {
            // deposits whose unbonding period ended
            for addr in addrs {
                let acc = self.account_mut(&addr);
                let released: u128 = acc.unbonding.iter().filter(|(_, r)| *r <= height).map(|(a, _)| a).sum();
                acc.balance += released;
                acc.unbonding.retain(|(_, r)| *r > height);
            }
        }
        if p.is_epoch_start(height) {
            if height > 1 {
                let mut seed = *parent_hash;
                if height >= rules.polw2 {
                    // The draw uses the random beacon, never a block hash.
                    seed = self.roll_beacon(p.epoch_of(height) - 1);
                }
                self.close_epoch(&seed, height, p, rules);
            }
            self.epoch_seed = *parent_hash; // unknown before the previous block is final
            self.tickets.clear();
            self.candidates.clear();
        }
    }

    pub fn end_block(&mut self, proposer: &Address, fees: u128, height: u64, p: &Params) {
        let reward = p.block_reward(height, self.minted);
        let to_miners = reward * p.miner_share_bps as u128 / 10_000;
        let to_proposer = reward - to_miners + fees;
        if to_proposer > 0 {
            self.account_mut(proposer).balance += to_proposer;
        }
        self.ticket_pool += to_miners;
        self.total_supply += reward;
        self.minted += reward;
    }

    pub fn burn(&mut self, amount: u128) {
        self.total_supply -= amount;
        self.burned += amount;
    }

    /// Confiscate (burn) the deposit, locked or unbonding, and bar the identity.
    pub fn slash(&mut self, addr: &Address, p: &Params) -> u128 {
        let bps = p.slash_bps as u128;
        let acc = self.account_mut(addr);
        let mut penalty = acc.stake * bps / 10_000;
        acc.stake -= penalty;
        for (amount, _) in acc.unbonding.iter_mut() {
            let cut = *amount * bps / 10_000;
            penalty += cut;
            *amount -= cut;
        }
        acc.jailed = true;
        self.burn(penalty);
        penalty
    }

    fn apply_changes(&mut self, changes: Changes) {
        for (key, value) in changes.records {
            self.set_record(key, value);
        }
        for (addr, value) in changes.balances {
            self.account_mut(&addr).balance = value;
        }
    }
}

/// (beacon, mix of the current epoch); both zero before the first ticket.
fn read_beacon(raw: Option<&Vec<u8>>) -> (Hash, Hash) {
    match raw {
        Some(r) if r.len() >= 64 => (r[..32].try_into().expect("32"), r[32..64].try_into().expect("32")),
        _ => (beacon::ZERO, beacon::ZERO),
    }
}

fn read_onion(raw: Option<&Vec<u8>>) -> Option<Onion> {
    let r = raw.filter(|r| r.len() >= 48)?;
    Some(Onion {
        anchor_epoch: u64::from_be_bytes(r[..8].try_into().expect("8")),
        last_epoch: u64::from_be_bytes(r[8..16].try_into().expect("8")),
        value: r[16..48].try_into().expect("32"),
    })
}

fn write_onion(anchor_epoch: u64, last_epoch: u64, value: &Hash) -> Vec<u8> {
    let mut out = anchor_epoch.to_be_bytes().to_vec();
    out.extend_from_slice(&last_epoch.to_be_bytes());
    out.extend_from_slice(value);
    out
}

/// A double vote is accepted as evidence only against a validator that can
/// still be punished, and only while its deposit is locked or unbonding.
pub fn check_evidence(st: &State, ev: &Evidence, height: u64, p: &Params, rules: &Rules) -> Rule<()> {
    let (a, b) = (&ev.vote_a, &ev.vote_b);
    if !crate::consensus::is_equivocation(ev) {
        return no("evidence is not a double-sign");
    }
    if a.chain_id != p.chain_id || a.shard_id != st.shard_id {
        return no("evidence from another chain");
    }
    let mut oldest = height as i128 - p.unbonding_blocks as i128;
    if height >= rules.mandate_lock {
        // A deposit withdrawn at the height of the double vote is released at the
        // start of this very block, before its evidence is read: too late.
        oldest += 1;
    }
    if !(oldest <= a.height as i128 && a.height < height) {
        return no("evidence too old or from the future");
    }
    let acc = st.view(&a.validator);
    let unbonding: u128 = acc.unbonding.iter().map(|(x, _)| x).sum();
    if acc.pubkey.is_empty() || acc.jailed || acc.stake + unbonding == 0 {
        return no("evidence targets no slashable validator");
    }
    if !(crypto::verify(&acc.pubkey, &a.sign_hash(), &a.signature) && crypto::verify(&acc.pubkey, &b.sign_hash(), &b.signature)) {
        return no("evidence signature invalid");
    }
    Ok(())
}

// ------------------------------------------------------------- transactions

pub fn is_token_kind(kind: u8) -> bool {
    (TOKEN_CREATE..=TOKEN_CLOSE).contains(&kind)
}

pub fn is_nft_kind(kind: u8) -> bool {
    (COLLECTION_CREATE..=COLLECTION_CLOSE).contains(&kind)
}

/// What runs code. CONTRACT_CALL_TOKEN is one of them only where the rule
/// CALL_TOKENS applies: elsewhere it is refused as an unknown kind.
pub fn is_contract_kind(kind: u8) -> bool {
    kind == CONTRACT_DEPLOY || kind == CONTRACT_CALL || kind == CONTRACT_CALL_TOKEN || kind == CONTRACT_CALL_NFT
}

/// Bytes of a ticket's payload: version 1 before the rule POLW2, version 2 after.
pub fn ticket_len(p: &Params, polw2: bool) -> usize {
    if !polw2 {
        return 17;
    }
    8 + polw::proof_len(polw::eq_c(p.puzzle_log_n)) + beacon::PART_LEN + 1
}

/// (init, runtime, args) of a deployment payload.
pub fn parse_deploy(payload: &[u8]) -> Rule<(&[u8], &[u8], &[u8])> {
    let mut r = Reader::new(payload);
    let mut read = || -> Result<_, crate::codec::CodecError> {
        let parts = (r.var_max(MAX_INIT)?, r.var_max(MAX_CODE)?, r.var_max(MAX_ARGS)?);
        r.end()?;
        Ok(parts)
    };
    let (init, runtime, args) = read().map_err(|e| because(format!("malformed deployment: {e}")))?;
    if runtime.is_empty() {
        return no("a contract needs runtime code");
    }
    Ok((init, runtime, args))
}

/// 1234567 -> "1 234 567", as the Python messages write numbers.
fn spaced(n: u64) -> String {
    let digits = n.to_string();
    let mut out = String::new();
    for (i, c) in digits.chars().enumerate() {
        if i > 0 && (digits.len() - i) % 3 == 0 {
            out.push(' ');
        }
        out.push(c);
    }
    out
}

/// Refuse a deployment no transaction could ever pay for.
fn check_deploy_gas(payload: &[u8], runtime: &[u8]) -> Rule<()> {
    let needed = receipt::intrinsic_gas(payload.len(), true, runtime.len(), Joined::Nothing);
    if needed > MAX_TX_GAS {
        let largest = (MAX_TX_GAS - TX_GAS - DEPLOY_GAS - TX_DATA_GAS * 12) / (TX_DATA_GAS + CODE_DEPOSIT_GAS);
        return no(format!(
            "this deployment needs {} gas before running; a transaction may use at most {} (about {} bytes of code without init or arguments)",
            spaced(needed), spaced(MAX_TX_GAS), spaced(largest)
        ));
    }
    Ok(())
}

/// The gas a transaction may use, given the most its sender accepts to pay.
pub fn gas_limit_of(fee: u64, base_fee: u64) -> u64 {
    if fee > base_fee { ((fee - base_fee) / GAS_PRICE).min(MAX_TX_GAS) } else { 0 }
}

/// Which rules apply at the height a transaction is checked for.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Active {
    pub tokens: bool,
    pub contracts: bool,
    pub polw2: bool,
    pub call_tokens: bool,
    /// The call that joins a unique piece (Rules::nft_calls).
    pub contract_nfts: bool,
}

impl Active {
    pub fn at(rules: &Rules, height: u64) -> Self {
        Self {
            tokens: height >= rules.tokens,
            contracts: height >= rules.contracts,
            polw2: height >= rules.polw2,
            call_tokens: height >= rules.call_tokens,
            contract_nfts: rules.nft_calls(height),
        }
    }
}

/// Checks that need no chain state, under the rules that apply at the height the
/// transaction is checked for.
pub fn check_static(tx: &Transaction, p: &Params, active: Active) -> Rule<()> {
    let Active { tokens, contracts, polw2, call_tokens, contract_nfts } = active;
    let kind = tx.kind;
    let known = (TRANSFER..=TICKET).contains(&kind)
        || (tokens && (is_token_kind(kind) || is_nft_kind(kind)))
        || (contracts && is_contract_kind(kind));
    if !known {
        return no("unknown transaction kind");
    }
    if kind == CONTRACT_CALL_TOKEN && !(call_tokens && tokens) {
        return no("unknown transaction kind");
    }
    if kind == CONTRACT_CALL_NFT && !(contract_nfts && call_tokens && tokens) {
        return no("unknown transaction kind");
    }
    if tx.sender_pub.len() != PUB_LEN {
        return no("malformed key or address");
    }
    if tx.signature.len() != SIG_LEN {
        return no("malformed signature");
    }
    if tx.fee == 0 {
        return no("fee out of range");
    }
    if tx.payload_type != PUBLIC && tx.payload_type != HIDDEN {
        return no("unknown payload type");
    }
    let to_zero = tx.to == ZERO_ADDR;
    if is_contract_kind(kind) {
        if tx.payload_type != PUBLIC {
            return no("a contract transaction is public");
        }
        if tx.amount as u128 > p.max_supply {
            return no("amount out of range");
        }
        if kind == CONTRACT_DEPLOY {
            if !to_zero {
                return no("a deployment takes no recipient");
            }
            if tx.payload.len() > MAX_DEPLOY_PAYLOAD {
                return no("payload too large");
            }
            let (_, runtime, _) = parse_deploy(&tx.payload)?;
            check_deploy_gas(&tx.payload, runtime)?; // could never pay its own gas
        } else {
            if to_zero {
                return no("a call names the contract");
            }
            let mut data = &tx.payload[..];
            if kind == CONTRACT_CALL_TOKEN {
                if tx.payload.len() < receipt::CALL_TOKEN_HEAD {
                    return no("a call that joins tokens names a token and a number of units");
                }
                if receipt::call_token_amount(&tx.payload) == 0 {
                    return no("token amount out of range");
                }
                data = receipt::call_token_data(&tx.payload);
            }
            if kind == CONTRACT_CALL_NFT {
                if tx.payload.len() < receipt::CALL_NFT_HEAD {
                    return no("a call that joins a piece names its collection and its number");
                }
                if receipt::call_piece_number(&tx.payload) == 0 {
                    return no("pieces are numbered from 1");
                }
                data = receipt::call_piece_data(&tx.payload);
            }
            if data.len() > MAX_CALLDATA {
                return no("payload too large");
            }
        }
        return Ok(());
    }
    if tx.payload.len() > p.max_tx_payload as usize {
        return no("payload too large");
    }
    if kind == TICKET {
        if !to_zero || tx.amount != 0 {
            return no("a ticket carries no recipient and no amount");
        }
        if tx.payload_type != PUBLIC || tx.payload.len() != ticket_len(p, polw2) || tx.payload[tx.payload.len() - 1] > 1 {
            return no("malformed ticket");
        }
        return Ok(());
    }
    if is_nft_kind(kind) {
        if tx.amount != 0 || tx.payload_type != PUBLIC {
            return no("a collection or piece transaction is public and carries no amount");
        }
        if to_zero != (kind != NFT_MINT && kind != NFT_TRANSFER) {
            return no("adding or giving a piece names a recipient, and nothing else does");
        }
        match kind {
            COLLECTION_CREATE => assets::parse_collection(&tx.payload).map(|_| ()),
            NFT_MINT => assets::parse_piece(&tx.payload).map(|_| ()),
            COLLECTION_CLOSE if tx.payload.len() != 32 => Err("closing a collection names its id".to_string()),
            COLLECTION_CLOSE => Ok(()),
            _ => assets::split_piece_id(&tx.payload).map(|_| ()),
        }
        .map_err(because)?;
        return Ok(());
    }
    if is_token_kind(kind) {
        if tx.payload_type != PUBLIC {
            return no("a token transaction is public");
        }
        if kind == TOKEN_CLOSE {
            if tx.amount != 0 {
                return no("closing the issue of a token carries no amount");
            }
        } else if tx.amount == 0 {
            return no("token amount out of range");
        }
        if kind == TOKEN_CREATE {
            if !to_zero {
                return no("a token creation takes no recipient");
            }
            assets::parse_create(&tx.payload).map_err(because)?;
            return Ok(());
        }
        if tx.payload.len() != 32 {
            return no("a token transaction names a token id");
        }
        if kind == TOKEN_TRANSFER || kind == TOKEN_MINT {
            if to_zero {
                return no("a token transfer or issue names a recipient");
            }
        } else if !to_zero {
            return no("destroying units or closing an issue takes no recipient");
        }
        return Ok(());
    }
    if tx.amount == 0 || tx.amount as u128 > p.max_supply {
        return no("amount out of range");
    }
    if kind == TRANSFER {
        if to_zero {
            return no("transfer to the zero address");
        }
    } else if !to_zero || !tx.payload.is_empty() {
        return no("deposit transactions take no recipient and no payload");
    }
    Ok(())
}

/// A version 2 ticket's puzzle proof, beacon mode and beacon value.
fn ticket_parts<'a>(p: &Params, tx: &'a Transaction) -> Rule<(&'a [u8], u8, Hash)> {
    let n = polw::proof_len(polw::eq_c(p.puzzle_log_n));
    if tx.payload.len() < 9 || tx.payload.len() - 9 != n + beacon::PART_LEN {
        return no("malformed ticket");
    }
    let proof = &tx.payload[8..tx.payload.len() - 1];
    Ok((&proof[..n], proof[n], proof[n + 1..].try_into().expect("32 bytes")))
}

/// The puzzle and the beacon part of a version 2 ticket (rule POLW2), against the
/// puzzle seed `seed`: the state's own when a block runs, the next block's when a
/// ticket waits in the queue.
pub fn check_ticket2(st: &State, p: &Params, tx: &Transaction, sender: &Address, epoch: u64, seed: &Hash) -> Rule<()> {
    let (proof, mode, value) = ticket_parts(p, tx)?;
    if !polw::verify2(p.puzzle_log_n, seed, sender, proof) {
        return no("the ticket does not solve the puzzle");
    }
    let onion = read_onion(st.records.get(&beacon::onion_key(sender)));
    beacon::check(onion.as_ref(), epoch, mode, &value).map_err(|e| {
        because(match e {
            beacon::BeaconError::UnknownMode => "unknown beacon mode".into(),
            beacon::BeaconError::NothingToReveal => "no chain to reveal from: send a new anchor".into(),
            beacon::BeaconError::NotInTheChain => "the revealed value does not follow the anchored chain".into(),
        })
    })
}

/// A miner's hash onion in the state (beacon.rs), if it has one.
pub fn onion_of(st: &State, address: &Address) -> Option<Onion> {
    read_onion(st.records.get(&beacon::onion_key(address)))
}

pub fn token_units(st: &State, tid: &[u8], holder: &Address) -> u128 {
    assets::units(st.records.get(&assets::balance_key(tid, holder)))
}

fn set_token_units(st: &mut State, tid: &[u8], holder: &Address, amount: u128) {
    // A holder left with nothing keeps no record: the state holds no dust.
    let value = if amount == 0 { None } else { Some(amount.to_be_bytes().to_vec()) };
    st.set_record(assets::balance_key(tid, holder), value);
}

/// What the checks of a transaction found, kept for when it is applied.
enum Plan<'a> {
    Transfer,
    Stake,
    Unstake,
    Ticket { epoch: u64 },
    TokenCreate { tid: Hash, spec: assets::TokenSpec<'a>, created: u128 },
    Token { token: Token },
    CollectionCreate { cid: Hash, symbol: &'a [u8], name: &'a [u8], created: u128 },
    PieceAdd { cid: &'a [u8], collection: Collection, digest: &'a [u8], label: &'a [u8] },
    PieceMove { cid: &'a [u8], number: u64, collection: Collection, piece: Piece },
    CollectionClose { cid: &'a [u8], collection: Collection },
    Contract { gas_limit: u64 },
}

/// Apply one transaction. All checks happen before any change, so a refused
/// transaction leaves the state untouched. Returns the part of the fee owed to
/// the block proposer (the rest is burned).
pub fn apply_tx(st: &mut State, tx: &Transaction, base_fee: u64, height: u64, p: &Params, rules: &Rules) -> Rule<u128> {
    if tx.chain_id != p.chain_id {
        return no("wrong chain id");
    }
    let sender = tx.sender();
    let acc = st.view(&sender);
    if tx.nonce != acc.nonce {
        return no(format!("bad nonce: expected {}, got {}", acc.nonce, tx.nonce));
    }
    if tx.fee < base_fee {
        return no("fee below the block fee");
    }
    let fee = base_fee as i128; // the fixed fee is charged, never the sender's maximum
    let amount = tx.amount as i128;
    let spendable = acc.balance as i128 - acc.locked(height) as i128;
    let kind = tx.kind;
    let with_tokens = height >= rules.tokens;
    let polw2 = height >= rules.polw2;
    let plan = if kind == TRANSFER || kind == STAKE {
        if spendable < fee + amount {
            return no("insufficient balance");
        }
        if kind == TRANSFER { Plan::Transfer } else { Plan::Stake }
    } else if kind == UNSTAKE {
        if acc.stake < tx.amount as u128 {
            return no("insufficient deposit");
        }
        if spendable < fee {
            return no("insufficient balance for fee");
        }
        if acc.unbonding.len() >= p.max_unbonding_entries as usize {
            return no("too many pending withdrawals");
        }
        if height >= rules.mandate_lock && acc.stake - (tx.amount as u128) < st.mandate_backing(&sender, p) {
            return no("this deposit backs the votes of a committee member: it can be withdrawn once the member leaves the committee");
        }
        Plan::Unstake
    } else if kind == TICKET {
        let epoch = p.epoch_of(height);
        if tx.payload.len() < 8 || u64::from_be_bytes(tx.payload[..8].try_into().expect("8")) != epoch {
            return no("ticket for another epoch");
        }
        if acc.jailed || acc.stake < p.min_deposit {
            return no("mining requires the minimum deposit");
        }
        if acc.ticket_epoch == Some(epoch) {
            return no("this identity already has a ticket for the epoch");
        }
        if spendable < fee {
            return no("insufficient balance for fee");
        }
        if polw2 {
            check_ticket2(st, p, tx, &sender, epoch, &st.epoch_seed)?;
        } else if tx.payload.len() < 16 || !polw::verify(p, &st.epoch_seed, &tx.sender_pub, &tx.payload[8..16]) {
            return no("the ticket does not solve the puzzle");
        }
        Plan::Ticket { epoch }
    } else if is_token_kind(kind) && with_tokens {
        if kind == TOKEN_CREATE {
            let created = rules.create_fee(height);
            if spendable < fee + created as i128 {
                return no("insufficient balance for the creation fee");
            }
            let spec = assets::parse_create(&tx.payload).map_err(because)?;
            let tid = assets::token_id(&sender, tx.nonce);
            if st.records.contains_key(&assets::token_key(&tid)) {
                return no("this token already exists");
            }
            Plan::TokenCreate { tid, spec, created }
        } else {
            if spendable < fee {
                return no("insufficient balance for fee");
            }
            let tid = &tx.payload[..];
            let Some(raw) = st.records.get(&assets::token_key(tid)) else {
                return no("unknown token");
            };
            let token = Token::decode(raw).map_err(|e| because(format!("malformed token record: {e}")))?;
            if kind == TOKEN_MINT || kind == TOKEN_CLOSE {
                if token.creator != sender {
                    return no("only the creator of a token may issue it or close its issue");
                }
                if !token.open {
                    return no("the issue of this token is closed");
                }
                if token.supply.checked_add(tx.amount as u128).is_none() {
                    return no("the token would exceed the largest supply");
                }
            } else if token_units(st, tid, &sender) < tx.amount as u128 {
                return no("insufficient token balance");
            }
            Plan::Token { token }
        }
    } else if is_nft_kind(kind) && with_tokens {
        if kind == COLLECTION_CREATE {
            let created = rules.create_fee(height);
            if spendable < fee + created as i128 {
                return no("insufficient balance for the creation fee");
            }
            let (symbol, name) = assets::parse_collection(&tx.payload).map_err(because)?;
            let cid = assets::collection_id(&sender, tx.nonce);
            if st.records.contains_key(&assets::collection_key(&cid)) {
                return no("this collection already exists");
            }
            Plan::CollectionCreate { cid, symbol, name, created }
        } else {
            if spendable < fee {
                return no("insufficient balance for fee");
            }
            let (cid, number, digest, label): (&[u8], u64, &[u8], &[u8]) = match kind {
                NFT_MINT => {
                    let (cid, digest, label) = assets::parse_piece(&tx.payload).map_err(because)?;
                    (cid, 0, digest, label)
                }
                COLLECTION_CLOSE => (&tx.payload[..], 0, &[], &[]),
                _ => {
                    let (cid, number) = assets::split_piece_id(&tx.payload).map_err(because)?;
                    (cid, number, &[], &[])
                }
            };
            let Some(raw) = st.records.get(&assets::collection_key(cid)) else {
                return no("unknown collection");
            };
            let collection = Collection::decode(raw).map_err(|e| because(format!("malformed collection record: {e}")))?;
            if kind == NFT_MINT || kind == COLLECTION_CLOSE {
                if collection.creator != sender {
                    return no("only the creator of a collection may add a piece or close it");
                }
                if !collection.open {
                    return no("this collection is closed");
                }
                if kind == NFT_MINT && collection.minted == u64::MAX {
                    return no("this collection is full");
                }
                if kind == NFT_MINT {
                    Plan::PieceAdd { cid, collection, digest, label }
                } else {
                    Plan::CollectionClose { cid, collection }
                }
            } else {
                let Some(raw) = st.records.get(&assets::piece_key(cid, number)) else {
                    return no("unknown piece");
                };
                let piece = Piece::decode(raw).map_err(|e| because(format!("malformed piece record: {e}")))?;
                if piece.owner != sender {
                    return no("only the owner of a piece may give it or destroy it");
                }
                Plan::PieceMove { cid, number, collection, piece }
            }
        }
    } else if is_contract_kind(kind)
        && height >= rules.contracts
        && (kind != CONTRACT_CALL_TOKEN || (height >= rules.call_tokens && with_tokens))
        && (kind != CONTRACT_CALL_NFT || rules.nft_calls(height))
    {
        // Everything that can be refused is refused here, before anything moves;
        // once the code runs, the transaction is included whatever the code does.
        // A call that joins tokens exists only under the rule CALL_TOKENS: before
        // it, it falls through to "unknown transaction kind", as it always did.
        let gas_limit = gas_limit_of(tx.fee, base_fee);
        let needed = if kind == CONTRACT_DEPLOY {
            let (_, runtime, _) = parse_deploy(&tx.payload)?;
            receipt::intrinsic_gas(tx.payload.len(), true, runtime.len(), Joined::Nothing)
        } else {
            if st.records.get(&code_key(&tx.to)).is_none_or(|code| code.is_empty()) {
                return no("no contract at this address");
            }
            receipt::intrinsic_gas(tx.payload.len(), false, 0, Joined::of(kind))
        };
        if gas_limit < needed {
            return no("the fee does not cover the gas of the transaction");
        }
        if st.block_gas_used + gas_limit > BLOCK_GAS_LIMIT {
            return no("the block has no gas left for this transaction");
        }
        if spendable < fee + (gas_limit * GAS_PRICE) as i128 + amount {
            return no("insufficient balance for the gas and the amount");
        }
        if kind == CONTRACT_CALL_TOKEN {
            // The tokens joined to the call are held before anything runs, like the
            // amount: a call that could not bring them is refused, not included.
            let tid = receipt::call_token(&tx.payload);
            let Some(raw) = st.records.get(&assets::token_key(tid)) else {
                return no("unknown token");
            };
            Token::decode(raw).map_err(|e| because(format!("malformed token record: {e}")))?;
            if token_units(st, tid, &sender) < receipt::call_token_amount(&tx.payload) as u128 {
                return no("insufficient token balance");
            }
        }
        if kind == CONTRACT_CALL_NFT {
            // The same for the piece joined to the call: its sender owns it now.
            let key = assets::piece_key(receipt::call_piece(&tx.payload), receipt::call_piece_number(&tx.payload));
            let Some(raw) = st.records.get(&key) else {
                return no("unknown piece");
            };
            let piece = Piece::decode(raw).map_err(|e| because(format!("malformed piece record: {e}")))?;
            if piece.owner != sender {
                return no("only the owner of a piece may join it to a call");
            }
        }
        Plan::Contract { gas_limit }
    } else {
        return no("unknown transaction kind");
    };

    // ---- nothing can refuse the transaction any more
    let (fee, amount) = (base_fee as u128, tx.amount as u128);
    let mut charged = fee;
    st.account_mut(&sender).nonce += 1;
    match plan {
        Plan::Transfer => {
            st.account_mut(&sender).balance -= fee + amount;
            st.account_mut(&tx.to).balance += amount;
        }
        Plan::Stake => {
            let a = st.account_mut(&sender);
            a.balance -= fee + amount;
            a.stake += amount;
            a.pubkey = tx.sender_pub.clone();
        }
        Plan::Unstake => {
            let release = height + p.unbonding_blocks;
            let a = st.account_mut(&sender);
            a.balance -= fee;
            a.stake -= amount;
            a.unbonding.push((amount, release));
            st.queue.entry(release).or_default().push(sender);
        }
        Plan::Ticket { epoch } => {
            let a = st.account_mut(&sender);
            a.balance -= fee;
            a.ticket_epoch = Some(epoch);
            st.tickets.push(sender);
            if tx.payload[tx.payload.len() - 1] == 1 {
                st.candidates.push(sender);
            }
            if polw2 {
                // The miner's chain moves on; a revealed value is folded into the mix.
                let (_, mode, value) = ticket_parts(p, tx)?;
                let key = beacon::onion_key(&sender);
                if mode == beacon::ANCHOR {
                    st.set_record(key, Some(write_onion(epoch, epoch, &value)));
                } else {
                    let anchor_epoch = read_onion(st.records.get(&key)).map_or(epoch, |o| o.anchor_epoch);
                    st.set_record(key, Some(write_onion(anchor_epoch, epoch, &value)));
                    let (current, mix) = read_beacon(st.records.get(&beacon::beacon_key()));
                    let mix = beacon::xor(&mix, &beacon::contribution(&sender, epoch, &value));
                    let mut record = current.to_vec();
                    record.extend_from_slice(&mix);
                    st.set_record(beacon::beacon_key(), Some(record));
                }
            }
        }
        Plan::TokenCreate { tid, spec, created } => {
            // The creation fee is burned in full; the whole supply goes to the creator.
            st.account_mut(&sender).balance -= fee + created;
            st.burn(created);
            let token = Token {
                creator: sender,
                supply: amount,
                decimals: spec.decimals,
                open: spec.open,
                symbol: spec.symbol.to_vec(),
                name: spec.name.to_vec(),
                created: height,
            };
            st.set_record(assets::token_key(&tid), Some(token.encode()));
            set_token_units(st, &tid, &sender, amount);
        }
        Plan::Token { mut token } => {
            st.account_mut(&sender).balance -= fee;
            let tid = &tx.payload[..];
            match kind {
                TOKEN_TRANSFER => {
                    let held = token_units(st, tid, &sender);
                    set_token_units(st, tid, &sender, held - amount);
                    let to = token_units(st, tid, &tx.to);
                    set_token_units(st, tid, &tx.to, to + amount);
                }
                TOKEN_MINT => {
                    token.supply += amount;
                    st.set_record(assets::token_key(tid), Some(token.encode()));
                    let to = token_units(st, tid, &tx.to);
                    set_token_units(st, tid, &tx.to, to + amount);
                }
                TOKEN_BURN => {
                    token.supply -= amount;
                    st.set_record(assets::token_key(tid), Some(token.encode()));
                    let held = token_units(st, tid, &sender);
                    set_token_units(st, tid, &sender, held - amount);
                }
                _ => {
                    token.open = false;
                    st.set_record(assets::token_key(tid), Some(token.encode()));
                }
            }
        }
        Plan::CollectionCreate { cid, symbol, name, created } => {
            // Same burned fee as a token; the collection starts open and empty.
            st.account_mut(&sender).balance -= fee + created;
            st.burn(created);
            let collection = Collection {
                creator: sender,
                minted: 0,
                live: 0,
                open: true,
                symbol: symbol.to_vec(),
                name: name.to_vec(),
                created: height,
            };
            st.set_record(assets::collection_key(&cid), Some(collection.encode()));
        }
        Plan::PieceAdd { cid, mut collection, digest, label } => {
            st.account_mut(&sender).balance -= fee;
            collection.minted += 1; // the number of the new piece, never given again
            collection.live += 1;
            st.set_record(assets::collection_key(cid), Some(collection.encode()));
            let piece = Piece { owner: tx.to, digest: digest.try_into().expect("32 bytes"), label: label.to_vec() };
            st.set_record(assets::piece_key(cid, collection.minted), Some(piece.encode()));
        }
        Plan::PieceMove { cid, number, mut collection, mut piece } => {
            st.account_mut(&sender).balance -= fee;
            if kind == NFT_TRANSFER {
                piece.owner = tx.to;
                st.set_record(assets::piece_key(cid, number), Some(piece.encode()));
            } else {
                collection.live -= 1;
                st.set_record(assets::collection_key(cid), Some(collection.encode()));
                st.set_record(assets::piece_key(cid, number), None);
            }
        }
        Plan::CollectionClose { cid, mut collection } => {
            st.account_mut(&sender).balance -= fee;
            collection.open = false;
            st.set_record(assets::collection_key(cid), Some(collection.encode()));
        }
        Plan::Contract { gas_limit } => {
            // The machine moves the amount itself and writes the state only if the
            // code ends well; the sender then pays the block fee plus the gas used.
            let env = Env {
                chain_id: p.chain_id as u64,
                height,
                timestamp_ms: st.block_timestamp_ms,
                epoch: st.epoch,
                origin: sender,
                call_tokens: height >= rules.call_tokens,
                contract_nfts: rules.nft_calls(height),
            };
            let ctx = ContractTx {
                tx_hash: tx.hash(),
                sender,
                nonce: tx.nonce,
                to: tx.to,
                amount: tx.amount,
                payload: &tx.payload,
                gas_limit,
                joined: Joined::of(kind),
            };
            let (done, changes) = if kind == CONTRACT_DEPLOY {
                receipt::run_deploy(&*st, env, &ctx).map_err(|e| because(format!("malformed deployment: {e}")))?
            } else {
                receipt::run_call(&*st, env, &ctx)
            };
            if let Some(changes) = changes {
                st.apply_changes(changes);
            }
            charged = fee + (done.gas_used * GAS_PRICE) as u128;
            st.account_mut(&sender).balance -= charged;
            st.block_gas_used += done.gas_used;
            st.receipts_rsvm.push(done);
        }
    }
    let burned = p.fee_burn(height, charged);
    st.burn(burned);
    Ok(charged - burned)
}
