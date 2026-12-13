//! REGAM Blockchain v1, étape 1 : les bases.
//!
//! Auteur : Aziz Mernissi
//!
//! The Python code (`regam/`) is the reference. Everything here must give the
//! same bytes and the same hashes: `tests/vectors.rs` checks it against vectors
//! written by `rust/vecteurs.py` from the Python code itself.

pub mod beacon;
pub mod block;
pub mod checkpoint;
pub mod codec;
pub mod crypto;
pub mod polw;
pub mod rsvm;
pub mod state;
pub mod tx;

pub use block::{Block, Commit, Evidence, Header, Vote};
pub use codec::{CodecError, Reader, Writer};
pub use tx::Transaction;
