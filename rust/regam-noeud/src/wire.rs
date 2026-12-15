//! The wire protocol of a REGAM node (regam/p2p.py), over one TCP connection.
//!
//! Auteur : Aziz Mernissi
//!
//! Layers, bottom to top:
//!   1. TCP.
//!   2. The Noise handshake (noise.rs): both nodes prove their node key and derive
//!      one-time session keys. The genesis hash of the chain is bound into the
//!      handshake, so nodes of another network cannot even complete it.
//!   3. Encrypted records (ChaCha20-Poly1305, at most 64 KiB each), each sent
//!      after its length on 2 bytes.
//!   4. Frames inside the record stream: length on 4 bytes, type on 1 byte, payload.
//!
//! Encryption protects the link. It is not what protects the ledger: every block
//! is still verified on arrival.

use crate::noise::{CipherState, NoiseError, NoiseXX, MAX_MESSAGE, TAG_LEN};
use crate::pqauth::{Auth, Refusal};
use std::io::{ErrorKind, Read, Write};
use std::net::TcpStream;
use std::time::{Duration, Instant};
use x25519_dalek::StaticSecret;

pub const MSG_HELLO: u8 = 1;
pub const MSG_STATUS: u8 = 2;
pub const MSG_TX: u8 = 3;
pub const MSG_PROPOSAL: u8 = 4;
pub const MSG_VOTE: u8 = 5;
pub const MSG_GET_BLOCKS: u8 = 6;
pub const MSG_BLOCKS: u8 = 7;
pub const MSG_GET_PEERS: u8 = 8;
pub const MSG_PEERS: u8 = 9;

pub const MAX_FRAME: usize = 32 * 1024 * 1024;
/// Plaintext bytes per encrypted record.
pub const RECORD: usize = MAX_MESSAGE - TAG_LEN;
pub const HANDSHAKE_TIMEOUT: Duration = Duration::from_secs(5);
/// A message that has started must be complete by then.
pub const FRAME_TIMEOUT: Duration = Duration::from_secs(60);

#[derive(Debug)]
pub enum NetError {
    Io(std::io::Error),
    Noise(NoiseError),
    /// The peer closed the connection.
    Closed,
    /// The peer did not answer in time.
    Timeout,
    /// The server answered with another node key than the one expected.
    WrongPeer,
    /// The peer is this very node.
    Myself,
    /// The peer proved its node key but not the post-quantum key expected with it.
    Pq(Refusal),
    BadFrame,
}

impl std::fmt::Display for NetError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            NetError::Io(e) => write!(f, "erreur de connexion : {e}"),
            NetError::Noise(e) => write!(f, "poignée de main refusée : {e}"),
            NetError::Closed => f.write_str("le pair a fermé la connexion"),
            NetError::Timeout => f.write_str("le pair n'a pas répondu à temps"),
            NetError::WrongPeer => f.write_str("le serveur a répondu avec une autre clé de nœud que celle attendue"),
            NetError::Myself => f.write_str("connexion à soi-même"),
            NetError::Pq(why) => write!(f, "{why}"),
            NetError::BadFrame => f.write_str("message mal formé"),
        }
    }
}

impl std::error::Error for NetError {}

impl From<std::io::Error> for NetError {
    fn from(e: std::io::Error) -> Self {
        match e.kind() {
            ErrorKind::WouldBlock | ErrorKind::TimedOut => NetError::Timeout,
            ErrorKind::UnexpectedEof | ErrorKind::ConnectionReset | ErrorKind::BrokenPipe => NetError::Closed,
            _ => NetError::Io(e),
        }
    }
}

impl From<NoiseError> for NetError {
    fn from(e: NoiseError) -> Self {
        NetError::Noise(e)
    }
}

/// The records that carry one frame, encrypted in order.
pub fn seal(cipher: &mut CipherState, mtype: u8, payload: &[u8]) -> Result<Vec<u8>, NoiseError> {
    let mut frame = Vec::with_capacity(payload.len() + 5);
    frame.extend_from_slice(&(payload.len() as u32 + 1).to_be_bytes());
    frame.push(mtype);
    frame.extend_from_slice(payload);
    let mut out = Vec::with_capacity(frame.len() + (frame.len() / RECORD + 1) * (TAG_LEN + 2));
    for chunk in frame.chunks(RECORD) {
        let record = cipher.encrypt(b"", chunk)?;
        out.extend_from_slice(&(record.len() as u16).to_be_bytes());
        out.extend_from_slice(&record);
    }
    Ok(out)
}

/// The receiving side of the record stream: bytes in, whole frames out.
pub struct Inbox {
    cipher: CipherState,
    raw: Vec<u8>,
    plain: Vec<u8>,
}

impl Inbox {
    pub fn new(cipher: CipherState) -> Self {
        Self { cipher, raw: Vec::new(), plain: Vec::new() }
    }

    /// Bytes read from the connection, in order.
    pub fn feed(&mut self, bytes: &[u8]) -> Result<(), NetError> {
        self.raw.extend_from_slice(bytes);
        let mut at = 0;
        while self.raw.len() - at >= 2 {
            let size = u16::from_be_bytes([self.raw[at], self.raw[at + 1]]) as usize;
            if self.raw.len() - at - 2 < size {
                break;
            }
            let record = &self.raw[at + 2..at + 2 + size];
            self.plain.extend(self.cipher.decrypt(b"", record)?);
            at += 2 + size;
        }
        self.raw.drain(..at);
        Ok(())
    }

    /// The next whole frame, if it has all arrived: (type, payload).
    pub fn next(&mut self) -> Result<Option<(u8, Vec<u8>)>, NetError> {
        if self.plain.len() < 4 {
            return Ok(None);
        }
        let size = u32::from_be_bytes(self.plain[..4].try_into().expect("4 bytes")) as usize;
        if !(1..=MAX_FRAME).contains(&size) {
            return Err(NetError::BadFrame);
        }
        if self.plain.len() < 4 + size {
            return Ok(None);
        }
        let mtype = self.plain[4];
        let payload = self.plain[5..4 + size].to_vec();
        self.plain.drain(..4 + size);
        Ok(Some((mtype, payload)))
    }

    /// Is a message partly received?
    pub fn pending(&self) -> bool {
        !self.raw.is_empty() || !self.plain.is_empty()
    }
}

/// An encrypted connection to one peer.
pub struct Link {
    stream: TcpStream,
    tx: CipherState,
    inbox: Inbox,
    /// The node key the peer has proven.
    pub remote: [u8; 32],
    /// The fingerprint of the post-quantum key it proved with it, if it proved one.
    pub remote_pq: Option<[u8; 32]>,
    partial_since: Option<Instant>,
}

fn write_raw(stream: &mut TcpStream, message: &[u8]) -> Result<(), NetError> {
    stream.write_all(&(message.len() as u16).to_be_bytes())?;
    stream.write_all(message)?;
    Ok(())
}

fn read_raw(stream: &mut TcpStream) -> Result<Vec<u8>, NetError> {
    let mut size = [0u8; 2];
    stream.read_exact(&mut size)?;
    let mut message = vec![0u8; u16::from_be_bytes(size) as usize];
    stream.read_exact(&mut message)?;
    Ok(message)
}

impl Link {
    /// Dial a node and run the handshake. `expected`: the node key that must
    /// answer there; a server that answers with another one is dropped, which
    /// defeats a man in the middle.
    /// `auth`: this node's post-quantum key and what it holds its peers to (pqauth.rs).
    pub fn connect(addr: &str, key: StaticSecret, prologue: &[u8], expected: Option<[u8; 32]>, auth: &Auth) -> Result<Self, NetError> {
        use std::net::ToSocketAddrs;
        let target = addr.to_socket_addrs()?.next().ok_or(NetError::Closed)?;
        let stream = TcpStream::connect_timeout(&target, HANDSHAKE_TIMEOUT)?;
        Self::handshake(stream, true, key, prologue, expected, auth)
    }

    /// The other side: a connection that was accepted.
    pub fn accept(stream: TcpStream, key: StaticSecret, prologue: &[u8], auth: &Auth) -> Result<Self, NetError> {
        Self::handshake(stream, false, key, prologue, None, auth)
    }

    fn handshake(
        mut stream: TcpStream,
        initiator: bool,
        key: StaticSecret,
        prologue: &[u8],
        expected: Option<[u8; 32]>,
        auth: &Auth,
    ) -> Result<Self, NetError> {
        stream.set_nodelay(true)?;
        stream.set_read_timeout(Some(HANDSHAKE_TIMEOUT))?;
        stream.set_write_timeout(Some(FRAME_TIMEOUT))?;
        let mine = crate::noise::public_bytes(&key);
        let mut hs = NoiseXX::new(initiator, key, prologue, None, true);
        // `theirs`: what the peer sent with its node key. The handshake is always played
        // to its end, as before: a peer that is then not admitted sees a connection that
        // closes, not a handshake cut short.
        let theirs = if initiator {
            write_raw(&mut stream, &hs.write(b"")?)?;
            let theirs = hs.read(&read_raw(&mut stream)?)?;
            write_raw(&mut stream, &hs.write_with(|transcript| auth.proof(true, transcript, &mine))?)?;
            theirs
        } else {
            hs.read(&read_raw(&mut stream)?)?;
            write_raw(&mut stream, &hs.write_with(|transcript| auth.proof(false, transcript, &mine))?)?;
            hs.read(&read_raw(&mut stream)?)?
        };
        let remote = hs.remote_static.ok_or(NetError::Closed)?;
        if remote == mine {
            return Err(NetError::Myself);
        }
        if expected.is_some_and(|k| k != remote) {
            return Err(NetError::WrongPeer);
        }
        // The post-quantum key it proved with that node key; remembered for the nodes
        // this one chose to reach.
        let transcript = hs.payload_hash.ok_or(NetError::Closed)?;
        let remote_pq = auth.admit(&remote, &theirs, !initiator, &transcript, initiator).map_err(NetError::Pq)?;
        let (tx, rx) = (hs.send_cipher.take().expect("complete"), hs.recv_cipher.take().expect("complete"));
        Ok(Self { stream, tx, inbox: Inbox::new(rx), remote, remote_pq, partial_since: None })
    }

    pub fn send(&mut self, mtype: u8, payload: &[u8]) -> Result<(), NetError> {
        let bytes = seal(&mut self.tx, mtype, payload)?;
        self.stream.write_all(&bytes)?;
        Ok(())
    }

    /// The next message, waiting for it at most `wait`. None: nothing whole has
    /// arrived yet. A quiet peer may stay quiet as long as it likes; a message
    /// that has started must be complete within FRAME_TIMEOUT.
    pub fn poll(&mut self, wait: Duration) -> Result<Option<(u8, Vec<u8>)>, NetError> {
        poll(&mut self.stream, &mut self.inbox, &mut self.partial_since, wait)
    }

    /// The two sides of the connection, for a node that talks to several peers:
    /// one thread waits for what the peer says, another sends, and neither holds
    /// the other up.
    pub fn split(self) -> Result<(Listening, Sending), NetError> {
        let stream = self.stream.try_clone()?;
        let listening = Listening { stream: self.stream, inbox: self.inbox, partial_since: self.partial_since, remote: self.remote };
        Ok((listening, Sending { stream, tx: self.tx }))
    }
}

fn poll(stream: &mut TcpStream, inbox: &mut Inbox, partial_since: &mut Option<Instant>, wait: Duration) -> Result<Option<(u8, Vec<u8>)>, NetError> {
    let deadline = Instant::now() + wait;
    let mut buf = vec![0u8; 1 << 16];
    loop {
        if let Some(frame) = inbox.next()? {
            *partial_since = if inbox.pending() { Some(Instant::now()) } else { None };
            return Ok(Some(frame));
        }
        if partial_since.is_some_and(|t| t.elapsed() > FRAME_TIMEOUT) {
            return Err(NetError::Timeout);
        }
        let left = deadline.saturating_duration_since(Instant::now());
        if left.is_zero() {
            return Ok(None);
        }
        stream.set_read_timeout(Some(left.max(Duration::from_millis(1))))?;
        match stream.read(&mut buf) {
            Ok(0) => return Err(NetError::Closed),
            Ok(n) => {
                inbox.feed(&buf[..n])?;
                if partial_since.is_none() && inbox.pending() {
                    *partial_since = Some(Instant::now());
                }
            }
            Err(e) if matches!(e.kind(), ErrorKind::WouldBlock | ErrorKind::TimedOut | ErrorKind::Interrupted) => {}
            Err(e) => return Err(e.into()),
        }
    }
}

/// The side of a connection that waits for what the peer says.
pub struct Listening {
    stream: TcpStream,
    inbox: Inbox,
    partial_since: Option<Instant>,
    pub remote: [u8; 32],
}

impl Listening {
    /// As `Link::poll`.
    pub fn poll(&mut self, wait: Duration) -> Result<Option<(u8, Vec<u8>)>, NetError> {
        poll(&mut self.stream, &mut self.inbox, &mut self.partial_since, wait)
    }

    /// A handle to hang up from another thread: both sides then see the end.
    pub fn hang_up(&self) -> Result<TcpStream, NetError> {
        Ok(self.stream.try_clone()?)
    }
}

/// The side of a connection that sends.
pub struct Sending {
    stream: TcpStream,
    tx: CipherState,
}

impl Sending {
    pub fn send(&mut self, mtype: u8, payload: &[u8]) -> Result<(), NetError> {
        let bytes = seal(&mut self.tx, mtype, payload)?;
        self.stream.write_all(&bytes)?;
        Ok(())
    }

    pub fn close(&self) {
        let _ = self.stream.shutdown(std::net::Shutdown::Both);
    }
}
