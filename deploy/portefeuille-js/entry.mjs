import { ml_dsa65 } from '@noble/post-quantum/ml-dsa.js';
import { blake2b } from '@noble/hashes/blake2.js';
import { scryptAsync } from '@noble/hashes/scrypt.js';
export function keygen(seed) { return ml_dsa65.keygen(seed); }
export function sign(msg, secretKey) { return ml_dsa65.sign(msg, secretKey); }
export function verify(sig, msg, publicKey) { return ml_dsa65.verify(sig, msg, publicKey); }
export function hash(tag, data) {
  const p = new Uint8Array(16); p.set(new TextEncoder().encode(tag));
  return blake2b(data, { dkLen: 32, personalization: p });
}
// The mining puzzle (regam/polw.py): scrypt, memory-hard, the same on every device.
export function puzzle(input, salt, logN, r) {
  return scryptAsync(input, salt, { N: 2 ** logN, r, p: 1, dkLen: 32, asyncTick: 30 });
}
