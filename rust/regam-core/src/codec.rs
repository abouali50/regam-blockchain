//! Deterministic binary encoding (regam/codec.py): big-endian integers, raw
//! fields of known length, and variable fields prefixed by a 4-byte length.

use std::fmt;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum CodecError {
    Truncated,
    TooLong,
    Trailing,
}

impl fmt::Display for CodecError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            CodecError::Truncated => "truncated input",
            CodecError::TooLong => "field too long",
            CodecError::Trailing => "trailing bytes",
        })
    }
}

impl std::error::Error for CodecError {}

#[derive(Default)]
pub struct Writer {
    buf: Vec<u8>,
}

impl Writer {
    pub fn new() -> Self {
        Self::default()
    }
    pub fn u8(&mut self, v: u8) -> &mut Self {
        self.buf.push(v);
        self
    }
    pub fn u32(&mut self, v: u32) -> &mut Self {
        self.buf.extend_from_slice(&v.to_be_bytes());
        self
    }
    pub fn u64(&mut self, v: u64) -> &mut Self {
        self.buf.extend_from_slice(&v.to_be_bytes());
        self
    }
    pub fn u128(&mut self, v: u128) -> &mut Self {
        self.buf.extend_from_slice(&v.to_be_bytes());
        self
    }
    pub fn raw(&mut self, b: &[u8]) -> &mut Self {
        self.buf.extend_from_slice(b);
        self
    }
    pub fn var(&mut self, b: &[u8]) -> &mut Self {
        let n = u32::try_from(b.len()).expect("a field longer than 4 GiB");
        self.u32(n).raw(b)
    }
    pub fn done(self) -> Vec<u8> {
        self.buf
    }
}

pub struct Reader<'a> {
    data: &'a [u8],
    at: usize,
}

/// Longest variable field read by default, as in the Python code.
pub const MAX_VAR: usize = 1 << 26;

impl<'a> Reader<'a> {
    pub fn new(data: &'a [u8]) -> Self {
        Self { data, at: 0 }
    }
    pub fn raw(&mut self, n: usize) -> Result<&'a [u8], CodecError> {
        let end = self.at.checked_add(n).ok_or(CodecError::Truncated)?;
        if end > self.data.len() {
            return Err(CodecError::Truncated);
        }
        let out = &self.data[self.at..end];
        self.at = end;
        Ok(out)
    }
    pub fn array<const N: usize>(&mut self) -> Result<[u8; N], CodecError> {
        Ok(self.raw(N)?.try_into().expect("length checked"))
    }
    pub fn u8(&mut self) -> Result<u8, CodecError> {
        Ok(self.raw(1)?[0])
    }
    pub fn u32(&mut self) -> Result<u32, CodecError> {
        Ok(u32::from_be_bytes(self.array()?))
    }
    pub fn u64(&mut self) -> Result<u64, CodecError> {
        Ok(u64::from_be_bytes(self.array()?))
    }
    pub fn u128(&mut self) -> Result<u128, CodecError> {
        Ok(u128::from_be_bytes(self.array()?))
    }
    pub fn var_max(&mut self, max_len: usize) -> Result<&'a [u8], CodecError> {
        let n = self.u32()? as usize;
        if n > max_len {
            return Err(CodecError::TooLong);
        }
        self.raw(n)
    }
    pub fn var(&mut self) -> Result<&'a [u8], CodecError> {
        self.var_max(MAX_VAR)
    }
    /// Bytes not read yet.
    pub fn left(&self) -> usize {
        self.data.len() - self.at
    }
    pub fn end(&self) -> Result<(), CodecError> {
        if self.at != self.data.len() {
            return Err(CodecError::Trailing);
        }
        Ok(())
    }
}
