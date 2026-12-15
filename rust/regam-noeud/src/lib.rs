//! REGAM Blockchain v1 : le nœud (étapes 5a à 5c).
//!
//! Auteur : Aziz Mernissi
//!
//! The encrypted transport and the peer-to-peer protocol of the Python node
//! (regam/noise.py, regam/p2p.py), and an observer: a node that connects to a
//! Python node, receives the blocks, checks every one of them with `regam-core`
//! (finality certificate, votes, signatures, rules, state root) and follows the
//! chain. It does not vote and does not propose.
//!
//! `service` is the node that takes part in the consensus (regam/service.py):
//! several peers, the driver of the rounds, and, with a validator key, proposals
//! and votes.

pub mod api;
pub mod json;
pub mod ledger;
pub mod noise;
pub mod observer;
pub mod pqauth;
pub mod service;
pub mod wire;
