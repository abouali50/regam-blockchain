//! REGAM Blockchain v1 : le nœud (étape 5a).
//!
//! Auteur : Aziz Mernissi
//!
//! The encrypted transport and the peer-to-peer protocol of the Python node
//! (regam/noise.py, regam/p2p.py), and an observer: a node that connects to a
//! Python node, receives the blocks, checks every one of them with `regam-core`
//! (finality certificate, votes, signatures, rules, state root) and follows the
//! chain. It does not vote and does not propose.

pub mod api;
pub mod json;
pub mod ledger;
pub mod noise;
pub mod observer;
pub mod wire;
