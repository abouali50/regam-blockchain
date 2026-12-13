//! The REGAM Smart Virtual Machine in Rust (regam/rsvm/ is the reference).
//!
//! Auteur : Aziz Mernissi
//!
//! Same instructions, same gas schedule (number 1), same receipts: for any
//! contract, this machine and the Python one must agree on success, gas, return
//! data, logs and every change of the state. `tests/rsvm.rs` checks it on the
//! example contracts and on thousands of random programs.

pub mod host;
pub mod machine;
pub mod opcodes;
pub mod receipt;

pub use host::{Base, Env, Host, Log, MemoryBase};
pub use machine::{Machine, Message, Outcome};
pub use receipt::{intrinsic_gas, receipts_root, Receipt};
