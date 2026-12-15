//! REGAM Blockchain v1 : le cœur de la chaîne (étapes 1 à 4c).
//!
//! Auteur : Aziz Mernissi
//!
//! The Python code (`regam/`) is the reference. Everything here must give the
//! same bytes and the same hashes: `tests/vectors.rs` checks it against vectors
//! written by `rust/vecteurs.py` from the Python code itself.

pub mod assets;
pub mod beacon;
pub mod block;
pub mod chain;
pub mod checkpoint;
pub mod codec;
pub mod consensus;
pub mod crypto;
pub mod driver;
pub mod exec;
pub mod genesis;
pub mod layered;
pub mod mempool;
pub mod params;
pub mod polw;
pub mod rsvm;
pub mod rules;
pub mod state;
pub mod tx;
pub mod validator;

pub use block::{Block, Commit, Evidence, Header, Vote};
pub use codec::{CodecError, Reader, Writer};
pub use tx::Transaction;
