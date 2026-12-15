//! Reading a "point de reprise" (regam/checkpoint.py): the picture of the state
//! that a Python node writes at a final block.
//!
//! Auteur : Aziz Mernissi
//!
//! Nothing in a picture is trusted on its own: its digest is checked, the release
//! queue must match the withdrawals in progress, the coins must add up, and the
//! state rebuilt from it must give the root written in the header of its block.

use crate::codec::{CodecError, Reader};
use crate::crypto::{h, Address, Hash, HASH_LEN};
use crate::state::{Account, State};
use std::collections::{BTreeMap, BTreeSet, HashMap};

pub const MAGIC: &[u8] = b"REGAM-CKP";
pub const FORMAT: u32 = 1;

#[derive(Debug, PartialEq, Eq)]
pub enum CheckpointError {
    NotACheckpoint,
    BadDigest,
    Format(u32),
    Unreadable(CodecError),
    Queue,
    Supply,
}

impl From<CodecError> for CheckpointError {
    fn from(e: CodecError) -> Self {
        CheckpointError::Unreadable(e)
    }
}

/// A parsed picture: the state, and what the chain keeps about its tip.
pub struct Picture {
    pub genesis_hash: Hash,
    pub height: u64,
    pub tip_hash: Hash,
    pub state: State,
    /// Who voted the tip: address -> (votes, public key).
    pub tip_validators: HashMap<Address, (u64, Vec<u8>)>,
    pub tip_round: u32,
}

fn addr_list(r: &mut Reader) -> Result<Vec<Address>, CodecError> {
    let mut out = Vec::new();
    for _ in 0..r.u32()? {
        out.push(r.array()?);
    }
    Ok(out)
}

/// Decode and check a picture. The root of the returned state is still to be
/// compared with the header of the block at `height`.
pub fn parse(data: &[u8]) -> Result<Picture, CheckpointError> {
    if data.len() < MAGIC.len() + HASH_LEN || &data[..MAGIC.len()] != MAGIC {
        return Err(CheckpointError::NotACheckpoint);
    }
    let (body, digest) = data.split_at(data.len() - HASH_LEN);
    if h(b"regam/checkpoint", &[body]) != digest {
        return Err(CheckpointError::BadDigest);
    }
    let mut r = Reader::new(body);
    r.raw(MAGIC.len())?;
    let format = r.u32()?;
    if format != FORMAT {
        return Err(CheckpointError::Format(format));
    }
    let (genesis_hash, height, tip_hash, shard_id) = (r.array()?, r.u64()?, r.array()?, r.u32()?);
    let mut accounts = HashMap::new();
    for _ in 0..r.u32()? {
        let addr: Address = r.array()?;
        accounts.insert(addr, Account::read(&mut r)?);
    }
    let mut queue = BTreeMap::new();
    for _ in 0..r.u32()? {
        let release = r.u64()?;
        queue.insert(release, addr_list(&mut r)?);
    }
    let mut records = HashMap::new();
    for _ in 0..r.u32()? {
        let key: Hash = r.array()?;
        records.insert(key, r.var()?.to_vec());
    }
    let mut st = State::new(shard_id, 1);
    st.accounts = accounts.into();
    st.queue = queue;
    st.records = records.into();
    st.total_supply = r.u128()?;
    st.burned = r.u128()?;
    st.minted = r.u128()?;
    st.ticket_pool = r.u128()?;
    st.epoch_seed = r.array()?;
    st.committee = addr_list(&mut r)?;
    st.committee_votes = (0..r.u32()?).map(|_| r.u32()).collect::<Result<_, _>>()?;
    st.committee_missed = (0..r.u32()?).map(|_| r.u32()).collect::<Result<_, _>>()?;
    st.excluded_votes = r.u32()?;
    st.epoch = r.u64()?;
    st.tickets = addr_list(&mut r)?;
    st.candidates = addr_list(&mut r)?;
    st.exported = r.u128()?;
    st.imported = r.u128()?;
    st.outbox = (0..r.u32()?).map(|_| r.u64()).collect::<Result<_, _>>()?;
    st.inbox = (0..r.u32()?).map(|_| r.u64()).collect::<Result<_, _>>()?;
    let mut tip_validators = HashMap::new();
    for _ in 0..r.u32()? {
        let addr: Address = r.array()?;
        let votes = r.u64()?;
        tip_validators.insert(addr, (votes, r.var_max(1 << 16)?.to_vec()));
    }
    let tip_round = r.u32()?;
    // receipts sent to other shards: none on a single shard, the only kind read here
    if r.u32()? != 0 {
        return Err(CheckpointError::Unreadable(CodecError::Trailing));
    }
    r.end()?;
    check_queue(&st, height)?;
    if !st.check_supply() {
        return Err(CheckpointError::Supply);
    }
    st.mark_all_dirty();
    Ok(Picture { genesis_hash, height, tip_hash, state: st, tip_validators, tip_round })
}

/// The release queue is not under the state root: every withdrawal in progress
/// must be queued at its release height, and nothing else may be queued.
fn check_queue(st: &State, height: u64) -> Result<(), CheckpointError> {
    let mut expected: BTreeMap<u64, BTreeSet<Address>> = BTreeMap::new();
    for (addr, acc) in &st.accounts {
        for (_, release) in &acc.unbonding {
            if *release <= height {
                return Err(CheckpointError::Queue);
            }
            expected.entry(*release).or_default().insert(*addr);
        }
    }
    let got: BTreeMap<u64, BTreeSet<Address>> =
        st.queue.iter().map(|(k, v)| (*k, v.iter().copied().collect())).collect();
    if got != expected {
        return Err(CheckpointError::Queue);
    }
    Ok(())
}
