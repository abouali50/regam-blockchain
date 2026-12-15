//! Tables that are cheap to copy (v1, step 6).
//!
//! The state of the chain keeps its accounts and its records in tables that grow with
//! the chain. To check a proposed block, a node runs it on a copy of the state and
//! keeps that copy until the block is final (`Chain::execute_pending`). Copying whole
//! tables at every block takes a time that grows with the number of accounts: 0.3 ms
//! for an empty state, 20 ms for 20 000 accounts (measured on 15 December 2026).
//!
//! A `Layered` table is a base that is shared, and that nobody changes while it is
//! shared, with on top of it what was written or removed since. A copy shares the base
//! and copies the changes only. A table that is alone to hold its base writes straight
//! into it, as a plain table does, after what waited on top. A block then costs what it
//! touches, not what the state holds.
//!
//! What a table answers is the same as a plain table that had received the same
//! writes: only the time changes. The tests at the end of this file hold it to that.
//!
//! Auteur : Aziz Mernissi

use crate::crypto::Hash;
use std::collections::HashMap;
use std::hash::Hash as Hashed;
use std::sync::Arc;

/// Changes a shared table may carry before its base is copied once to take them in:
/// this many, or a quarter of the base when that is more.
const SHARED_CHANGES_MAX: usize = 1024;

#[derive(Clone)]
pub struct Layered<K, V> {
    base: Arc<HashMap<K, V>>,
    /// What was written since the base was shared (Some) or removed from it (None).
    changed: HashMap<K, Option<V>>,
    len: usize,
}

impl<K: Eq + Hashed + Clone, V: Clone> Default for Layered<K, V> {
    fn default() -> Self {
        Self::new()
    }
}

impl<K: Eq + Hashed + Clone, V: Clone> From<HashMap<K, V>> for Layered<K, V> {
    fn from(table: HashMap<K, V>) -> Self {
        Self { len: table.len(), base: Arc::new(table), changed: HashMap::new() }
    }
}

impl<K: Eq + Hashed + Clone, V: Clone> Layered<K, V> {
    pub fn new() -> Self {
        Self { base: Arc::new(HashMap::new()), changed: HashMap::new(), len: 0 }
    }

    pub fn len(&self) -> usize {
        self.len
    }

    pub fn is_empty(&self) -> bool {
        self.len == 0
    }

    pub fn get(&self, key: &K) -> Option<&V> {
        match self.changed.get(key) {
            Some(written) => written.as_ref(),
            None => self.base.get(key),
        }
    }

    pub fn contains_key(&self, key: &K) -> bool {
        self.get(key).is_some()
    }

    /// Is this table alone to hold its base?
    fn alone(&mut self) -> bool {
        Arc::get_mut(&mut self.base).is_some()
    }

    /// The base itself, for a table that is alone to hold it: what waited on top is
    /// written into it first. Nobody else can see it change.
    fn own(&mut self) -> &mut HashMap<K, V> {
        let base = Arc::get_mut(&mut self.base).expect("this table is alone to hold its base");
        for (key, value) in self.changed.drain() {
            match value {
                Some(value) => base.insert(key, value),
                None => base.remove(&key),
            };
        }
        base
    }

    /// The entry to change, if there is one. While the base is shared, an entry of the
    /// base is copied first: the base itself is never changed while it may be shared.
    pub fn get_mut(&mut self, key: &K) -> Option<&mut V> {
        if self.alone() {
            return self.own().get_mut(key);
        }
        if !self.changed.contains_key(key) {
            let value = self.base.get(key)?.clone();
            self.changed.insert(key.clone(), Some(value));
        }
        self.changed.get_mut(key).and_then(|written| written.as_mut())
    }

    /// The entry to change, made empty first when there is none.
    pub fn or_default(&mut self, key: K) -> &mut V
    where
        V: Default,
    {
        if self.get(&key).is_none() {
            self.len += 1;
            if self.alone() {
                return self.own().entry(key).or_default();
            }
            self.changed.insert(key.clone(), Some(V::default()));
        }
        self.get_mut(&key).expect("the entry is there")
    }

    pub fn insert(&mut self, key: K, value: V) {
        if self.get(&key).is_none() {
            self.len += 1;
        }
        if self.alone() {
            self.own().insert(key, value);
            return;
        }
        self.changed.insert(key, Some(value));
    }

    pub fn remove(&mut self, key: &K) {
        if self.get(key).is_none() {
            return;
        }
        self.len -= 1;
        if self.alone() {
            self.own().remove(key);
            return;
        }
        if self.base.contains_key(key) {
            self.changed.insert(key.clone(), None); // the base still holds it: say it is gone
        } else {
            self.changed.remove(key);
        }
    }

    /// Every entry, once, in no particular order.
    pub fn iter(&self) -> impl Iterator<Item = (&K, &V)> {
        let kept = self.base.iter().filter(move |(key, _)| !self.changed.contains_key(*key));
        let written = self.changed.iter().filter_map(|(key, value)| value.as_ref().map(|v| (key, v)));
        kept.chain(written)
    }

    pub fn keys(&self) -> impl Iterator<Item = &K> {
        self.iter().map(|(key, _)| key)
    }

    pub fn values(&self) -> impl Iterator<Item = &V> {
        self.iter().map(|(_, value)| value)
    }

    /// Before this table is copied: write what waits on top into the base when this
    /// table is alone to hold it. While the base is shared the changes wait, unless they
    /// are many: the base is then copied once, so that a copy of this table stays cheap.
    pub fn settle(&mut self) {
        if self.changed.is_empty() {
            return;
        }
        if !self.alone() && self.changed.len() < SHARED_CHANGES_MAX.max(self.base.len() / 4) {
            return;
        }
        let base = Arc::make_mut(&mut self.base);
        for (key, value) in self.changed.drain() {
            match value {
                Some(value) => base.insert(key, value),
                None => base.remove(&key),
            };
        }
    }

    /// How many changes wait on top of the base (for the tests and the measures).
    pub fn waiting(&self) -> usize {
        self.changed.len()
    }
}

impl<'a, K: Eq + Hashed + Clone, V: Clone> IntoIterator for &'a Layered<K, V> {
    type Item = (&'a K, &'a V);
    type IntoIter = Box<dyn Iterator<Item = (&'a K, &'a V)> + 'a>;

    fn into_iter(self) -> Self::IntoIter {
        Box::new(self.iter())
    }
}

/// The nodes of the state tree, shared the same way: a fixed list of hashes, and on
/// top of it the nodes written since it was shared.
#[derive(Clone)]
pub struct LayeredNodes {
    base: Arc<Vec<Hash>>,
    changed: HashMap<usize, Hash>,
}

/// Nodes a shared tree may carry on top before its base is copied once.
const SHARED_NODES_MAX: usize = 16_384;

impl LayeredNodes {
    pub fn new(nodes: Vec<Hash>) -> Self {
        Self { base: Arc::new(nodes), changed: HashMap::new() }
    }

    pub fn get(&self, index: usize) -> Hash {
        match self.changed.get(&index) {
            Some(written) => *written,
            None => self.base[index],
        }
    }

    pub fn set(&mut self, index: usize, value: Hash) {
        assert!(index < self.base.len(), "no such node");
        if let Some(base) = Arc::get_mut(&mut self.base) {
            for (index, value) in self.changed.drain() {
                base[index] = value; // alone: what waited goes in first, then this node
            }
            base[index] = value;
            return;
        }
        self.changed.insert(index, value);
    }

    pub fn settle(&mut self) {
        if self.changed.is_empty() {
            return;
        }
        let alone = Arc::get_mut(&mut self.base).is_some();
        if !alone && self.changed.len() < SHARED_NODES_MAX {
            return;
        }
        let base = Arc::make_mut(&mut self.base);
        for (index, value) in self.changed.drain() {
            base[index] = value;
        }
    }

    pub fn waiting(&self) -> usize {
        self.changed.len()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A small generator, the same at every run.
    struct Draw(u64);

    impl Draw {
        fn next(&mut self, below: u64) -> u64 {
            self.0 ^= self.0 << 13;
            self.0 ^= self.0 >> 7;
            self.0 ^= self.0 << 17;
            self.0 % below
        }
    }

    fn same(layered: &Layered<u64, Vec<u8>>, plain: &HashMap<u64, Vec<u8>>, keys: u64) {
        assert_eq!(layered.len(), plain.len());
        assert_eq!(layered.is_empty(), plain.is_empty());
        for key in 0..keys {
            assert_eq!(layered.get(&key), plain.get(&key), "clé {key}");
            assert_eq!(layered.contains_key(&key), plain.contains_key(&key));
        }
        let mut listed: Vec<(u64, Vec<u8>)> = layered.iter().map(|(k, v)| (*k, v.clone())).collect();
        let mut expected: Vec<(u64, Vec<u8>)> = plain.iter().map(|(k, v)| (*k, v.clone())).collect();
        listed.sort();
        expected.sort();
        assert_eq!(listed, expected, "each entry once, and no other");
        assert_eq!(layered.keys().count(), plain.len());
        assert_eq!(layered.values().map(|v| v.len()).sum::<usize>(), plain.values().map(|v| v.len()).sum::<usize>());
        assert_eq!((&*layered).into_iter().count(), plain.len());
    }

    /// One write, the same on a layered table and on a plain one.
    fn write(draw: &mut Draw, layered: &mut Layered<u64, Vec<u8>>, plain: &mut HashMap<u64, Vec<u8>>, keys: u64) {
        let key = draw.next(keys);
        match draw.next(6) {
            0 | 1 => {
                let value = vec![draw.next(256) as u8; draw.next(4) as usize];
                layered.insert(key, value.clone());
                plain.insert(key, value);
            }
            2 => {
                layered.remove(&key);
                plain.remove(&key);
            }
            3 => {
                layered.or_default(key).push(7);
                plain.entry(key).or_default().push(7);
            }
            4 => {
                let (a, b) = (layered.get_mut(&key), plain.get_mut(&key));
                assert_eq!(a.is_some(), b.is_some());
                if let (Some(a), Some(b)) = (a, b) {
                    a.push(9);
                    b.push(9);
                }
            }
            _ => layered.settle(),
        }
    }

    #[test]
    fn a_layered_table_answers_as_a_plain_table() {
        let mut draw = Draw(0x9E3779B97F4A7C15);
        for keys in [1u64, 3, 40, 300] {
            let (mut layered, mut plain) = (Layered::new(), HashMap::new());
            // A copy taken now and then, kept for a while: while it lives the base is shared
            // and the writes wait on top; once it is dropped they go straight into the base.
            // The copy itself must not move.
            let mut held: Option<(Layered<u64, Vec<u8>>, HashMap<u64, Vec<u8>>)> = None;
            let (mut on_top, mut straight) = (0, 0);
            for step in 0..6000 {
                if step % 150 == 40 {
                    held = Some((layered.clone(), plain.clone()));
                }
                if step % 150 == 110 {
                    let (copy, as_it_was) = held.take().expect("a copy is held");
                    same(&copy, &as_it_was, keys);
                }
                write(&mut draw, &mut layered, &mut plain, keys);
                if held.is_some() && layered.waiting() > 0 {
                    on_top += 1;
                }
                if held.is_none() && layered.waiting() == 0 {
                    straight += 1;
                }
                if step % 97 == 0 {
                    same(&layered, &plain, keys);
                }
            }
            assert!(on_top > 500 && straight > 500, "both ways of writing were tried: {on_top}, {straight}");
            same(&layered, &plain, keys);
            layered.settle();
            assert_eq!(layered.waiting(), 0, "alone: everything is in the base");
            same(&layered, &plain, keys);
        }
    }

    #[test]
    fn a_copy_and_its_source_go_their_own_ways() {
        let mut draw = Draw(7342);
        let keys = 60;
        let (mut layered, mut plain) = (Layered::new(), HashMap::new());
        for _ in 0..500 {
            write(&mut draw, &mut layered, &mut plain, keys);
        }
        // as a node does at every block: the state settles, a copy runs the block, and
        // one of the two is kept
        for round in 0..200 {
            layered.settle();
            assert_eq!(layered.waiting(), 0);
            let (mut copy, mut plain_copy) = (layered.clone(), plain.clone());
            for _ in 0..draw.next(12) {
                write(&mut draw, &mut copy, &mut plain_copy, keys);
            }
            // (the source may be written too while the copy lives: neither sees the other)
            if round % 5 == 0 {
                for _ in 0..3 {
                    write(&mut draw, &mut layered, &mut plain, keys);
                }
            }
            same(&copy, &plain_copy, keys);
            same(&layered, &plain, keys);
            if draw.next(4) > 0 {
                (layered, plain) = (copy, plain_copy); // the block is final: the copy becomes the state
            } // otherwise another block won: the copy is dropped
            same(&layered, &plain, keys);
        }
    }

    #[test]
    fn a_shared_base_is_never_changed_and_many_changes_do_not_pile_up() {
        let table: HashMap<u64, Vec<u8>> = (0..10).map(|k| (k, vec![k as u8])).collect();
        let source = Layered::from(table.clone());
        let mut copy = source.clone();
        copy.insert(3, vec![99]);
        copy.remove(&4);
        copy.or_default(50).push(1);
        copy.settle(); // the base is shared with `source`: the changes wait
        assert_eq!(copy.waiting(), 3);
        same(&source, &table, 60);
        assert_eq!((copy.get(&3), copy.get(&4), copy.get(&50)), (Some(&vec![99]), None, Some(&vec![1])));
        assert_eq!(copy.len(), 10);
        // many changes on a shared base: it is copied once, and the source still does not move
        for key in 100..100 + SHARED_CHANGES_MAX as u64 {
            copy.insert(key, vec![1]);
        }
        copy.settle();
        assert_eq!(copy.waiting(), 0);
        assert_eq!(copy.len(), 10 + SHARED_CHANGES_MAX);
        same(&source, &table, 60);
        // alone again, its changes go into its own base
        drop(source);
        copy.remove(&3);
        copy.settle();
        assert_eq!((copy.waiting(), copy.get(&3), copy.len()), (0, None, 9 + SHARED_CHANGES_MAX));
    }

    #[test]
    fn layered_nodes_answer_as_a_plain_list() {
        let mut draw = Draw(517750193);
        let size = 64;
        let hash = |n: u64| crate::crypto::h(b"essai", &[&n.to_be_bytes()]);
        let mut plain: Vec<Hash> = (0..size).map(hash).collect();
        let mut nodes = LayeredNodes::new(plain.clone());
        for round in 0..300 {
            if round % 2 == 0 {
                nodes.settle();
            } else {
                // alone, with nodes that may still wait on top: a write puts them in first
                let (index, value) = (draw.next(size) as usize, hash(draw.next(1 << 40)));
                nodes.set(index, value);
                plain[index] = value;
            }
            assert_eq!(nodes.waiting(), 0);
            for index in 0..size as usize {
                assert_eq!(nodes.get(index), plain[index], "tour {round}");
            }
            let (mut copy, mut plain_copy) = (nodes.clone(), plain.clone());
            for _ in 0..draw.next(9) {
                let (index, value) = (draw.next(size) as usize, hash(draw.next(1 << 40)));
                copy.set(index, value);
                plain_copy[index] = value;
            }
            copy.settle(); // shared with `nodes`: nothing moves under it
            for index in 0..size as usize {
                assert_eq!(copy.get(index), plain_copy[index]);
                assert_eq!(nodes.get(index), plain[index]);
            }
            if round % 3 > 0 {
                (nodes, plain) = (copy, plain_copy);
            }
        }
        // many nodes written on a shared base: copied once
        let source = nodes.clone();
        let mut big = LayeredNodes::new(vec![[0u8; 32]; 2 * SHARED_NODES_MAX]);
        let keep = big.clone();
        for index in 0..SHARED_NODES_MAX {
            big.set(index, hash(index as u64));
        }
        big.settle();
        assert_eq!(big.waiting(), 0);
        assert_eq!((big.get(5), keep.get(5), big.get(SHARED_NODES_MAX)), (hash(5), [0u8; 32], [0u8; 32]));
        drop(source);
    }
}
