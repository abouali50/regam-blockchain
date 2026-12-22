"""Portefeuille REGAM, servi par un nœud à GET /portefeuille. Un seul fichier.

La clé naît et reste dans le navigateur : elle est tirée au hasard par l'appareil
(crypto.getRandomValues), chiffrée par un mot de passe (PBKDF2-SHA256, 600 000 tours,
AES-256-GCM) et gardée dans ce navigateur. Les transactions sont signées sur place
(ML-DSA-65) ; le nœud ne reçoit que la transaction signée (POST /tx), jamais la clé.
La politique de sécurité de la page (CSP) interdit de parler à un autre site que
celui qui l'a servie : même une extension de page piégée ne pourrait pas envoyer la
clé ailleurs.
Auteur : Aziz Mernissi
"""
import functools
import os

from . import pools
from .faucet_page import TAP_JS
from .logo import LOGO_DATA_URI
from .page_text import KEEP_JS
from .pool_code import POOL_INIT, POOL_RUNTIME
from .rsvm.script import selector_of

WALLET_HEADERS = (
    "Content-Security-Policy: default-src 'none'; script-src 'unsafe-inline'; "
    "style-src 'unsafe-inline'; connect-src 'self'; img-src data:; base-uri 'none'; "
    "form-action 'none'; frame-ancestors 'none'\r\n"
    "X-Frame-Options: DENY\r\nReferrer-Policy: no-referrer\r\nCache-Control: no-store\r\n"
)

# The two functions of the pool with a lock the wallet calls by itself (docs/POOL.md):
# their selectors, as REGAM Script computes them from the signatures.
POOL_BUY = selector_of("buy(u256)").to_bytes(4, "big").hex()
POOL_SELL = selector_of("sell(u256)").to_bytes(4, "big").hex()
# The two its creator calls from the page "Créer un pool", which deploys the published
# code of the pool (regam/pool_code.py) and says what its sheet will say, by the
# thresholds of the sheet themselves (regam/pools.py).
POOL_OPEN = selector_of("open(u256)").to_bytes(4, "big").hex()
POOL_CANCEL = selector_of("cancel()").to_bytes(4, "big").hex()
# And the two of "Mes pools": the end of the lock pushed back, the liquidity taken out.
POOL_EXTEND = selector_of("extend(u256)").to_bytes(4, "big").hex()
POOL_WITHDRAW = selector_of("withdraw()").to_bytes(4, "big").hex()
# The market of unique pieces (docs/exemples-rsvm/marche-nft.rsc), tab "Marché NFT": the
# fingerprint of its code, as GET /contract/<address> gives it, and the functions the
# wallet calls by itself. A test compiles the example again and compares
# (tests/test_marche_nft_page.py): a market with another code is not recognised.
MARKET_HASH = "0c53a669b61d16e90460b17508504c532596d5483fae7ba6850157cb5210136d"
MARKET_SELECTORS = {name: selector_of(sig).to_bytes(4, "big").hex() for name, sig in (
    ("SELL", "sell(u256)"), ("BUY", "buy(u256,u256)"), ("WITHDRAW", "withdraw(u256,u256)"),
    ("SELLER", "seller_of(u256,u256)"), ("PRICE", "price_of(u256,u256)"))}

_PAGE = r"""<!doctype html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Portefeuille REGAM</title>
<link rel="icon" href="__LOGO__">
<style>
:root { --bg:#f5f6f8; --card:#fff; --text:#14171c; --muted:#5d6878; --line:#e3e6eb;
        --ok:#0a7d5a; --okbg:#e3f5ee; --bad:#b42318; --badbg:#fde8e6; --warn:#8f5500; --warnbg:#fbecd0;
        --accent:#14171c; }
@media (prefers-color-scheme: dark) {
  :root { --bg:#0e1116; --card:#161b22; --text:#e7eaef; --muted:#93a0b1; --line:#262d38;
          --ok:#45d6a0; --okbg:#10291f; --bad:#ff8a7c; --badbg:#33161a; --warn:#f3b95a; --warnbg:#3a2a0c;
          --accent:#e7eaef; } }
* { box-sizing:border-box; }
body { margin:0; background:var(--bg); color:var(--text);
       font:16px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif; }
main { max-width:560px; margin:0 auto; padding:24px 16px 48px; }
header { display:flex; justify-content:space-between; align-items:center; gap:8px; }
h1 { font-size:20px; margin:0; } h1 span { color:var(--muted); font-weight:400; }
h1 img { width:34px; height:34px; border-radius:50%; vertical-align:middle; margin-right:8px; }
h2 { font-size:16px; margin:0 0 12px; }
a { color:inherit; }
.card { background:var(--card); border:1px solid var(--line); border-radius:14px; padding:18px;
        margin-top:16px; }
.muted { color:var(--muted); font-size:14px; }
.big { font-size:34px; font-weight:700; font-variant-numeric:tabular-nums; overflow-wrap:anywhere; }
.mono { font-family:ui-monospace,SFMono-Regular,Menlo,monospace; font-size:13px; overflow-wrap:anywhere; }
label { display:block; font-size:14px; color:var(--muted); margin:12px 0 4px; }
input, textarea { width:100%; font:inherit; padding:11px 13px; border-radius:10px; border:1px solid var(--line);
        background:var(--bg); color:var(--text); }
button { font:inherit; font-weight:600; padding:11px 16px; border-radius:10px; border:0; cursor:pointer;
         background:var(--accent); color:var(--bg); margin-top:14px; }
button.light { background:transparent; color:var(--text); border:1px solid var(--line); }
button.danger { background:var(--bad); color:#fff; }
button:disabled { opacity:.5; cursor:default; }
.row { display:flex; gap:10px; flex-wrap:wrap; }
.row > button { flex:1; }
.grid { display:grid; grid-template-columns:1fr 1fr; gap:10px 16px; margin-top:12px; }
.grid b { display:block; font-variant-numeric:tabular-nums; }
.msg { margin-top:12px; padding:10px 12px; border-radius:10px; font-size:14px; overflow-wrap:anywhere; }
.msg.ok { background:var(--okbg); color:var(--ok); } .msg.bad { background:var(--badbg); color:var(--bad); }
.msg.warn { background:var(--warnbg); color:var(--warn); }
.mine { border-top:1px solid var(--line); padding:14px 0 6px; }
.mine p { margin:4px 0; } .mine .row button { margin-top:8px; } .mine-extend { margin-top:10px; }
#mine + #create { margin-top:22px; border-top:1px solid var(--line); padding-top:4px; }
[hidden] { display:none !important; }
.seed { display:grid; grid-template-columns:repeat(4,1fr); gap:6px; margin:12px 0; }
.seed span { font-family:ui-monospace,Menlo,monospace; font-size:16px; text-align:center; padding:6px 0;
             border:1px solid var(--line); border-radius:8px; }
.tabs { display:flex; flex-wrap:wrap; gap:6px; margin-top:16px; }
.tabs button { flex:1 0 auto; margin:0; padding-left:10px; padding-right:10px; background:transparent; color:var(--muted); border:1px solid var(--line); }
input[type=checkbox] { width:auto; margin-right:8px; vertical-align:middle; }
.tabs button.on { background:var(--accent); color:var(--bg); }
.hidden { display:none; }
.check { display:flex; gap:10px; align-items:flex-start; margin-top:12px; font-size:14px; }
.check input { width:auto; margin-top:4px; }
.fn { border-top:1px solid var(--line); margin-top:14px; padding-top:10px; }
select { font:inherit; padding:10px 12px; border-radius:10px; border:1px solid var(--line); background:var(--bg); color:var(--text); }
textarea { min-height:90px; font-family:ui-monospace,Menlo,monospace; font-size:12px; }
</style>
</head>
<body>
<main>
<header>
  <h1><img src="__LOGO__" alt="">REGAM <span>— Portefeuille</span></h1>
  <a href="/" class="muted">Explorateur</a>
</header>
<div id="app"></div>
<p class="muted" style="margin-top:28px">Ta clé est créée et gardée dans ce navigateur, chiffrée par ton
mot de passe. Elle n'est jamais envoyée au serveur : seules les transactions signées le sont.
Si tu perds à la fois ce navigateur et ta copie papier de la clé, tes REGAM sont perdus.</p>
</main>
<script>__PQ__</script>
<script>
"use strict";
const UNIT = 1000000000n, ALG = 0x01, STORE = 'regam-portefeuille-v1', ITER = 600000;
const KINDS = {TRANSFER: 1, STAKE: 2, UNSTAKE: 3, TICKET: 4, TOKEN_CREATE: 5, TOKEN_TRANSFER: 6, NFT_TRANSFER: 12,
               CONTRACT_DEPLOY: 15, CONTRACT_CALL: 16, CONTRACT_CALL_TOKEN: 17,
               CONTRACT_CALL_NFT: 18};
const enc = new TextEncoder();
const $ = id => document.getElementById(id);
let wallet = null;        // {seed, pub, sk, address} once unlocked; only in memory
let timer = null;

// ------------------------------------------------------------------ helpers
const hex = b => Array.from(b, x => x.toString(16).padStart(2, '0')).join('');
function unhex(s) {
  if (!/^([0-9a-f]{2})*$/.test(s)) throw new Error('caractères invalides');
  const out = new Uint8Array(s.length / 2);
  for (let i = 0; i < out.length; i++) out[i] = parseInt(s.substr(2 * i, 2), 16);
  return out;
}
function concat(...parts) {
  const out = new Uint8Array(parts.reduce((n, p) => n + p.length, 0));
  let o = 0; for (const p of parts) { out.set(p, o); o += p.length; }
  return out;
}
function be(v, size) {               // big-endian unsigned integer of `size` bytes
  let n = BigInt(v); const out = new Uint8Array(size);
  for (let i = size - 1; i >= 0; i--) { out[i] = Number(n & 255n); n >>= 8n; }
  if (n) throw new Error('nombre trop grand');
  return out;
}
const H = (tag, data) => RegamPQ.hash(tag, data);
function formatAddress(addr) { return 'RG' + hex(addr) + hex(H('regam/cksum', addr).slice(0, 4)); }
function parseAddress(text) {
  text = text.trim();
  if (!/^RG[0-9a-fA-F]{72}$/.test(text)) throw new Error('adresse mal formée (RG suivi de 72 caractères)');
  const raw = unhex(text.slice(2).toLowerCase()), addr = raw.slice(0, 32);
  if (hex(H('regam/cksum', addr).slice(0, 4)) !== hex(raw.slice(32))) throw new Error('adresse avec une faute de frappe (somme de contrôle fausse)');
  return addr;
}
function amount(v, decimals) {
  const n = BigInt(v);
  let t = (n / UNIT).toLocaleString('fr-FR');
  const f = (n % UNIT).toString().padStart(9, '0').slice(0, decimals ?? 9).replace(/0+$/, '');
  return f ? t + ',' + f : t;
}
function parseAmount(text) {
  const t = text.trim().replace(/\s/g, '').replace(',', '.');
  if (!/^\d+(\.\d{1,9})?$/.test(t)) throw new Error('montant invalide (9 décimales au plus)');
  const [i, f = ''] = t.split('.');
  const v = BigInt(i) * UNIT + BigInt(f.padEnd(9, '0'));
  if (v <= 0n) throw new Error('le montant doit être positif');
  return v;
}
// What a browser's automatic translation must never rewrite, nor send away: the key, the
// names and symbols of tokens, the addresses, the identifiers, the amounts. keep() marks
// them where a text is composed; every text enters the page through put() or write()
// (regam/page_text.py, docs/TRADUCTION.md).
__KEEP_JS__
function el(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === 'on') for (const [ev, f] of Object.entries(v)) e.addEventListener(ev, f);
    else if (k === 'class') e.className = v; else e.setAttribute(k, typeof v === 'string' ? plain(v) : v);
  }
  put(e, ...kids);
  return e;
}
function say(box, text, ok) { box.className = 'msg ' + (ok ? 'ok' : 'bad'); write(box, text); }
// An amount with its unit, as one piece a translator leaves alone.
function rgcText(v, decimals) { return keep(amount(v, decimals) + ' RGC'); }
function tokenText(v, t) { return keep(tokenAmount(v, t.decimals) + ' ' + t.symbol); }
// The tap of a test network (regam/faucet_page.py): what it answers, in words. The
// same text as on its own page. A real network has no tap: nothing is shown there.
__TAP_JS__
async function api(path, body) {
  const r = await fetch(path, body ? {method: 'POST', headers: {'Content-Type': 'application/json'},
                                      body: JSON.stringify(body)} : {cache: 'no-store'});
  const data = await r.json().catch(() => ({}));
  // 4xx: the node read the request and said no; 5xx: a gateway or proxy failed in
  // between, and what became of a transaction sent is not known.
  if (!r.ok) { const e = new Error(data.error || ('erreur ' + r.status)); e.refused = r.status < 500; throw e; }
  return data;
}
async function controlCode(seedHex) {   // same code as the paper backup of the fund keys
  const d = new Uint8Array(await crypto.subtle.digest('SHA-256', enc.encode(seedHex)));
  return hex(d).slice(0, 8);
}

// ---------------------------------------------------------------- the key
function openSeed(seed) {
  const kp = RegamPQ.keygen(seed);
  const pub = concat(new Uint8Array([ALG]), kp.publicKey);
  return {seed, pub, sk: kp.secretKey, address: formatAddress(H('regam/addr', pub).slice(0, 32))};
}
async function passwordKey(password, salt) {
  const base = await crypto.subtle.importKey('raw', enc.encode(password), 'PBKDF2', false, ['deriveKey']);
  return crypto.subtle.deriveKey({name: 'PBKDF2', salt, iterations: ITER, hash: 'SHA-256'}, base,
                                 {name: 'AES-GCM', length: 256}, false, ['encrypt', 'decrypt']);
}
async function saveWallet(w, password) {
  const salt = crypto.getRandomValues(new Uint8Array(16)), iv = crypto.getRandomValues(new Uint8Array(12));
  const ct = new Uint8Array(await crypto.subtle.encrypt({name: 'AES-GCM', iv},
                                                        await passwordKey(password, salt), w.seed));
  localStorage.setItem(STORE, JSON.stringify({v: 1, address: w.address, salt: hex(salt), iv: hex(iv),
                                              ct: hex(ct), iter: ITER}));
}
async function unlock(password) {
  const s = JSON.parse(localStorage.getItem(STORE));
  let seed;
  try {
    seed = new Uint8Array(await crypto.subtle.decrypt({name: 'AES-GCM', iv: unhex(s.iv)},
                                                      await passwordKey(password, unhex(s.salt)), unhex(s.ct)));
  } catch (e) { throw new Error('mot de passe incorrect'); }
  const w = openSeed(seed);
  if (w.address !== s.address) throw new Error('portefeuille abîmé');
  return w;
}
function stored() { try { return JSON.parse(localStorage.getItem(STORE)); } catch (e) { return null; } }

// ---------------------------------------------------------- transactions
// The network this page belongs to. A gateway that answers for another one is
// refused before anything is signed (security review, December 2026, point 14).
const CHAIN_ID = __CHAIN_ID__;

// Every unlock opens a new session; an operation prepared in one session is
// never signed in another, nor after the wallet locked (second review, point 15).
let session = 0;

// Amounts of a native token, which has its own number of decimals (0 to 18).
function tokenAmount(v, decimals) {
  const n = BigInt(v), unit = 10n ** BigInt(decimals);
  const t = (n / unit).toLocaleString('fr-FR');
  const f = decimals ? (n % unit).toString().padStart(decimals, '0').replace(/0+$/, '') : '';
  return f ? t + ',' + f : t;
}
function parseTokenAmount(text, decimals) {
  const t = text.trim().replace(/\s/g, '').replace(',', '.');
  if (!/^\d+(\.\d+)?$/.test(t)) throw new Error('montant invalide');
  const [i, f = ''] = t.split('.');
  if (f.length > decimals) throw new Error(decimals ? 'ce jeton a ' + decimals + ' décimales au plus' : 'ce jeton ne se divise pas');
  const v = BigInt(i) * 10n ** BigInt(decimals) + BigInt(f.padEnd(decimals, '0') || '0');
  if (v <= 0n) throw new Error('le montant doit être positif');
  if (v >= 1n << 64n) throw new Error('montant trop grand pour un seul envoi');
  return v;
}

async function prepareTx(kind, to, value, payload, fee) {
  if (!wallet || expired()) { lockNow(); throw new Error('portefeuille verrouillé, rien n’est signé'); }
  const opened = session;
  const info = await api('/mining/' + wallet.address);
  if (info.chain_id !== CHAIN_ID) throw new Error('la passerelle répond pour un autre réseau (' + keep(info.chain_id) + '), rien n’est signé');
  // A contract transaction carries its own fee: the block fee plus the gas it allows.
  const paid = fee === undefined ? BigInt(info.fee) : BigInt(fee);
  const signing = concat(be(CHAIN_ID, 4), be(kind, 1), wallet.pub, be(info.pending_nonce, 8),
                         to, be(value, 8), be(paid, 8), be(0, 1),
                         be(payload ? payload.length : 0, 4), payload || new Uint8Array(0));
  return {signing, fee: paid, nonce: info.pending_nonce, session: opened};
}

async function sendTx(prepared) {
  // Checked again right before signing: a confirmation left open, a laptop that
  // slept, or a lock in between, and nothing is signed.
  if (!wallet || expired() || prepared.session !== session) {
    lockNow(); throw new Error('portefeuille verrouillé pendant la confirmation, rien n’est signé');
  }
  const txHash = H('regam/tx', prepared.signing);
  const sig = RegamPQ.sign(txHash, wallet.sk);
  if (!RegamPQ.verify(sig, txHash, wallet.pub.slice(1))) throw new Error('signature fausse, rien n’est envoyé');
  const local = hex(txHash);
  let r;
  try { r = await api('/tx', {tx: hex(concat(prepared.signing, sig))}); }
  catch (e) {
    // "already known": this very transaction reached the node before (a repeated
    // click, an answer lost the first time). It is pending, not refused.
    if (e.refused && /already known/i.test(e.message)) return {hash: local, fee: prepared.fee, known: true};
    // A refusal by the network is certain; a lost answer is not: the transaction
    // may have left. Its id is given so its fate can be checked.
    if (e.refused) throw e;
    const err = new Error('réponse perdue : statut inconnu. Transaction ' + keep(local) + ' — vérifie l’historique avant de renvoyer.');
    err.unknown = true; throw err;
  }
  if (r.hash !== local) {
    const err = new Error('la passerelle annonce une autre empreinte : statut inconnu. Ta transaction est ' + keep(local) + ' — vérifie l’historique avant de renvoyer.');
    err.unknown = true; throw err;
  }
  return {hash: r.hash, fee: prepared.fee};
}

// ------------------------------------------------------------------ screens
function screen(...kids) { const app = $('app'); app.textContent = ''; app.append(...kids); }

function welcome() {
  screen(el('div', {class: 'card'},
    el('h2', {}, 'Bienvenue'),
    el('p', {class: 'muted'}, 'Crée un portefeuille REGAM, ou ouvre celui dont tu as la clé.'),
    el('div', {class: 'row'},
      el('button', {on: {click: () => createStep(openSeed(crypto.getRandomValues(new Uint8Array(32))))}},
         'Créer un portefeuille'),
      el('button', {class: 'light', on: {click: importStep}}, 'J’ai déjà une clé'))));
}

async function createStep(w) {
  const groups = hex(w.seed).match(/.{4}/g);
  const code = await controlCode(hex(w.seed));
  const ok = el('input', {type: 'checkbox', id: 'copied'});
  const next = el('button', {disabled: 'disabled', on: {click: () => passwordStep(w)}}, 'Continuer');
  ok.addEventListener('change', () => { next.disabled = !ok.checked; });
  screen(el('div', {class: 'card'},
    el('h2', {}, '1. Recopie ta clé sur papier'),
    el('p', {class: 'muted'}, 'Ces 16 groupes sont ta clé. Qui les a peut prendre tes REGAM : ' +
       'pas de photo, pas de capture, ne les envoie à personne.'),
    el('div', {class: 'seed notranslate', translate: 'no'}, ...groups.map(g => el('span', {}, g))),
    el('p', {}, 'Code de contrôle : ', el('b', {class: 'mono'}, keep(code))),
    el('p', {class: 'muted'}, 'Ton adresse (publique, pour recevoir) : '),
    el('p', {class: 'mono'}, keep(w.address)),
    el('label', {class: 'check'}, ok, el('span', {}, 'J’ai recopié les 16 groupes et le code de contrôle, et je les ai relus.')),
    next));
}

function importStep() {
  const input = el('input', {placeholder: 'les 16 groupes de 4, espaces permis', autocomplete: 'off',
                             spellcheck: 'false'});
  const box = el('div');
  screen(el('div', {class: 'card'},
    el('h2', {}, 'Ouvrir avec ta clé'),
    el('label', {}, 'Ta clé (64 caractères)'), input, box,
    el('div', {class: 'row'},
      el('button', {class: 'light', on: {click: welcome}}, 'Retour'),
      el('button', {on: {click: async () => {
        try {
          const s = input.value.toLowerCase().replace(/\s/g, '');
          if (s.length !== 64) throw new Error('une clé fait 64 caractères (16 groupes de 4)');
          const w = openSeed(unhex(s));
          say(box, 'Code de contrôle : ' + keep(await controlCode(s)) + ' — compare-le à ton papier.', true);
          passwordStep(w, 'Adresse retrouvée : ' + keep(w.address));
        } catch (e) { say(box, e.message, false); }
      }}}, 'Ouvrir'))));
}

function passwordStep(w, note) {
  const p1 = el('input', {type: 'password', autocomplete: 'new-password'});
  const p2 = el('input', {type: 'password', autocomplete: 'new-password'});
  const box = el('div');
  screen(el('div', {class: 'card'},
    el('h2', {}, 'Choisis un mot de passe'),
    note ? el('p', {class: 'mono'}, note) : '',
    el('p', {class: 'muted'}, 'Il protège ta clé dans ce navigateur. Il ne remplace pas la copie papier : ' +
       'sans le papier, un navigateur effacé veut dire des REGAM perdus.'),
    el('label', {}, 'Mot de passe (10 caractères au moins)'), p1,
    el('label', {}, 'Encore une fois'), p2, box,
    el('button', {on: {click: async ev => {
      if (p1.value.length < 10) return say(box, 'mot de passe trop court (10 caractères au moins)', false);
      if (p1.value !== p2.value) return say(box, 'les deux mots de passe ne sont pas identiques', false);
      ev.target.disabled = true; say(box, 'chiffrement de la clé…', true);
      await saveWallet(w, p1.value);
      wallet = w; home();
    }}}, 'Enregistrer dans ce navigateur')));
}

function lockScreen() {
  const s = stored();
  const pw = el('input', {type: 'password', autocomplete: 'current-password'});
  const box = el('div');
  const go = async () => {
    say(box, 'ouverture…', true);
    try { wallet = await unlock(pw.value); home(); } catch (e) { say(box, e.message, false); }
  };
  pw.addEventListener('keydown', e => { if (e.key === 'Enter') go(); });
  screen(el('div', {class: 'card'},
    el('h2', {}, 'Portefeuille verrouillé'),
    poolLink() ? el('p', {class: 'muted', id: 'pool-next'}, 'Ouvre ton portefeuille pour continuer vers le pool.') : '',
    createLink() ? el('p', {class: 'muted', id: 'create-next'}, 'Ouvre ton portefeuille pour créer ton pool.') : '',
    mineLink() ? el('p', {class: 'muted', id: 'mine-next'}, 'Ouvre ton portefeuille pour voir tes pools.') : '',
    el('p', {class: 'mono'}, keep(s.address)),
    el('label', {}, 'Mot de passe'), pw, box,
    el('button', {on: {click: go}}, 'Ouvrir'),
    el('p', {class: 'muted', style: 'margin-top:18px'}, 'Mot de passe oublié ? Retire le portefeuille de ce ' +
       'navigateur, puis rouvre-le avec ta clé papier.'),
    el('button', {class: 'light', on: {click: forget}}, 'Retirer ce portefeuille du navigateur')));
  pw.focus();
}

function forget() {
  if (!confirm('Retirer le portefeuille de ce navigateur ? Sans ta clé papier, les REGAM de cette adresse seront perdus.')) return;
  localStorage.removeItem(STORE); wallet = null; welcome();
}

function home() {
  clearInterval(timer);
  mineBox = mineBox || el('div');
  const addr = el('p', {class: 'mono'}, keep(wallet.address));
  const copy = el('button', {class: 'light', on: {click: async () => {
    try { await navigator.clipboard.writeText(wallet.address); write(copy, 'Adresse copiée'); }
    catch (e) { write(copy, 'Sélectionne l’adresse à la main'); }
  }}}, 'Copier mon adresse');
  const bal = el('div', {class: 'big'}, '…');
  const facts = el('div', {class: 'grid'});
  // Test coins for this address, asked from here: only the address leaves the page.
  // Shown once the network says it has a tap (a test network, never a real one).
  const tapBox = el('div', {id: 'tap-said', 'aria-live': 'polite'});
  let tapGift = '';
  const tapGo = el('button', {class: 'light', id: 'tap-go', on: {click: async () => {
    const who = wallet.address;
    tapGo.disabled = true;
    tapBox.className = 'msg warn'; write(tapBox, 'Le robinet prépare ton envoi…');
    const a = await tapAsk(who);
    tapGo.disabled = false;
    if (!wallet || wallet.address !== who || !tapBox.isConnected) return;
    if (a.status === 200) say(tapBox, 'C’est parti : ' + rgcText(a.data.amount, 4) + ' d’essai arrivent sur ton adresse en quelques secondes.', true);
    else say(tapBox, tapSaid(a.status, a.data, tapGift), false);
  }}}, 'Recevoir des RGC d’essai');
  const tap = el('div', {id: 'tap', hidden: ''},
    el('div', {class: 'muted', style: 'margin-top:14px'}, 'Réseau d’essai : ces RGC ne valent rien, ils servent à essayer.'),
    el('div', {class: 'row'}, tapGo), tapBox);
  const panel = el('div');
  const tabs = el('div', {class: 'tabs'});
  // A tab is known by its own mark, not by its text: a translated page changes the text.
  const tab = name => el('button', {'data-tab': name, on: {click: () => show(name)}}, name);
  const views = {'Envoyer': sendView, 'Historique': historyView, 'Dépôt': stakeView, 'Miner': mineView, 'Ma clé': keyView};
  const want = poolLink();               // arrived from the sheet of a pool (/pools)
  // Native tokens and unique pieces: the tab appears once the network has them.
  api('/status').then(s => {
    if (s.faucet) api('/faucet').then(t => {
      tapGift = amount(t.amount, 4);
      write(tapGo, 'Recevoir ' + keep(tapGift + ' RGC') + ' d’essai');
      tap.hidden = false;
    }).catch(() => { /* no tap after all: nothing is shown */ });
    if (s.tokens && !views['Jetons']) {
      views['Jetons'] = assetsView;
      const b = tab('Jetons');
      tabs.insertBefore(b, tabs.children[2]);
    }
    // Smart contracts: only on a network that has them (a test network, not the mainnet).
    if (s.contracts && !views['Contrats']) {
      views['Contrats'] = contractsView;
      const b = tab('Contrats');
      tabs.insertBefore(b, tabs.children[3] || null);
    }
    // The market of unique pieces: only where a piece can be joined to a call.
    if (s.contracts && s.contract_nfts && !views['Marché NFT']) {
      views['Marché NFT'] = marketView;
      tabs.insertBefore(tab('Marché NFT'), tabs.children[4] || null);
      if (marketLink()) show('Marché NFT');
    }
    if (want && s.contracts && !views['Pool']) {
      views['Pool'] = () => poolView(want);
      tabs.append(tab('Pool'));
      show('Pool');
    }
    // "Mes pools": the pools this wallet created, and the creation of one. Asked by a
    // link of the page of the pools, or there by itself once this wallet has a pool.
    if (s.contracts && s.call_tokens && !views['Mes pools']) {
      const who = wallet.address;
      const add = () => {
        if (views['Mes pools'] || !wallet || wallet.address !== who || !tabs.isConnected) return false;
        views['Mes pools'] = minePoolsView;
        tabs.append(tab('Mes pools'));
        return true;
      };
      if (createLink() || mineLink()) { if (add()) show('Mes pools'); }
      else api('/pool/of/' + who).then(r => { if (r.count > 0) add(); }).catch(() => { /* only a shortcut */ });
    }
  }).catch(() => {});
  const show = name => {
    for (const b of tabs.children) b.className = b.getAttribute('data-tab') === name ? 'on' : '';
    panel.textContent = ''; panel.append(views[name]());
  };
  for (const name of Object.keys(views)) tabs.append(tab(name));
  screen(
    el('div', {class: 'card'},
      el('div', {class: 'muted'}, 'Solde'), bal, facts,
      el('div', {class: 'muted', style: 'margin-top:14px'}, 'Mon adresse (pour recevoir des REGAM)'), addr,
      el('div', {class: 'row'}, copy,
         el('button', {class: 'light', on: {click: lockNow}},
            'Verrouiller')),
      tap),
    tabs, el('div', {class: 'card'}, panel));
  show('Envoyer');
  const refresh = async () => {
    try {
      const a = await api('/account/' + wallet.address);
      write(bal, rgcText(a.balance, 4));
      facts.textContent = '';
      for (const [k, v] of [['Disponible', keep(amount(a.spendable, 4))], ['Dépôt', keep(amount(a.deposit, 4))],
                            ['Minage cette époque', a.has_ticket ? 'ticket envoyé' : 'pas de ticket'],
                            ['Comité', a.in_committee ? a.votes + ' voix' : 'non']])
        facts.append(el('div', {}, el('span', {class: 'muted'}, k), el('b', {}, v)));
    } catch (e) { write(bal, 'réseau injoignable'); }
  };
  refresh(); timer = setInterval(refresh, 5000);
  armAutoLock();
  armAutoMine();
}

// A wallet left open locks itself: after 5 minutes without use, or 2 minutes
// in a hidden tab. The key leaves memory, signing needs the password again
// (security review, December 2026, point 15).
const IDLE_MS = 5 * 60 * 1000, HIDDEN_MS = 2 * 60 * 1000;
let lastUse = Date.now(), hiddenSince = 0, lockTimer = null;
function expired() {
  // Automatic mining is the reader's explicit choice to keep this wallet open:
  // while it is on, neither the idle lock nor the hidden-tab lock applies.
  if (autoMine) return false;
  const now = Date.now();
  return now - lastUse > IDLE_MS || (hiddenSince > 0 && now - hiddenSince > HIDDEN_MS);
}
function lockNow() {
  session += 1;                       // whatever was prepared before is void
  clearInterval(lockTimer);
  autoMine = false;                   // a locked wallet mines nothing: the choice is made again
  if (!wallet) return;
  if (wallet.sk && wallet.sk.fill) wallet.sk.fill(0);
  if (wallet.seed && wallet.seed.fill) wallet.seed.fill(0);
  wallet = null; clearInterval(timer); lockScreen();
}
function armAutoLock() {
  session += 1;
  lastUse = Date.now(); hiddenSince = document.hidden ? Date.now() : 0;
  clearInterval(lockTimer);
  lockTimer = setInterval(() => { if (expired()) lockNow(); }, 10000);
}
// The deadline is checked BEFORE a touch renews it: coming back after the limit
// locks, it does not count as use.
for (const ev of ['pointerdown', 'keydown', 'touchstart']) document.addEventListener(ev, () => {
  if (wallet && expired()) { lockNow(); return; }
  lastUse = Date.now();
}, true);
document.addEventListener('visibilitychange', () => {
  if (document.hidden) hiddenSince = Date.now();
  else { if (!autoMine && hiddenSince && Date.now() - hiddenSince > HIDDEN_MS) lockNow(); hiddenSince = 0; }
});

async function confirmAndSend(box, button, text, kind, to, value, payload) {
  button.disabled = true;
  try {
    // Everything that is signed is shown first: network, operation, maximum fee.
    const tx = await prepareTx(kind, to, value, payload);
    if (!confirm(plain(text) + '\n\nRéseau REGAM ' + CHAIN_ID + ' · frais maximum ' + amount(tx.fee) +
                 ' RGC (le réseau prélève le tarif du bloc, souvent moins).')) return;
    say(box, 'signature et envoi…', true);
    const r = await sendTx(tx);
    say(box, (r.known ? 'Déjà connue du réseau (envoyée plus tôt), en attente. Transaction ' : 'Transmise au réseau. Transaction ') +
        keep(r.hash) + ' — visible dans l’historique une fois incluse dans un bloc (quelques secondes).', true);
  } catch (e) { say(box, (e.unknown ? 'Attention : ' : 'Refusé : ') + e.message, false); }
  finally { button.disabled = false; }
}

function sendView() {
  const to = el('input', {placeholder: 'RG…', autocomplete: 'off', spellcheck: 'false'});
  const val = el('input', {placeholder: '0,0', inputmode: 'decimal'});
  const box = el('div');
  const btn = el('button', {on: {click: () => {
    try {
      const dest = parseAddress(to.value), v = parseAmount(val.value);
      if (to.value.trim() === wallet.address) throw new Error('c’est ta propre adresse');
      confirmAndSend(box, btn, 'Envoyer ' + amount(v) + ' RGC à\n' + to.value.trim() + ' ?\n\nUn envoi est définitif.',
                     KINDS.TRANSFER, dest, v);
    } catch (e) { say(box, e.message, false); }
  }}}, 'Envoyer');
  return el('div', {}, el('h2', {}, 'Envoyer des REGAM'),
    el('label', {}, 'Adresse du destinataire'), to, el('label', {}, 'Montant (RGC)'), val, box, btn,
    el('p', {class: 'muted'}, 'Les frais du réseau sont minimes (quelques dix-millièmes de REGAM). ' +
       'Une adresse mal tapée est refusée grâce à sa somme de contrôle.'));
}

function historyView() {
  const list = el('div', {}, el('p', {class: 'muted'}, 'chargement…'));
  const LABELS = {1: 'Envoi', 2: 'Dépôt', 3: 'Retrait de dépôt', 4: 'Ticket de minage',
                  5: 'Création de jeton', 6: 'Envoi de jeton', 7: 'Émission de jeton', 8: 'Destruction de jeton',
                  9: 'Fermeture d’émission', 10: 'Création de collection', 11: 'Nouvelle pièce',
                  12: 'Don d’une pièce', 13: 'Destruction d’une pièce', 14: 'Fermeture de collection',
                  15: 'Déploiement de contrat', 16: 'Appel de contrat', 17: 'Appel de contrat avec jetons'};
  const load = async before => {
    const r = await api('/history/' + wallet.address + (before ? '/' + before : ''));
    if (!before) list.textContent = '';
    if (!r.txs.length && !before) list.append(el('p', {class: 'muted'}, 'Aucune transaction pour l\u2019instant.'));
    for (const t of r.txs) {
      // From kind 5 on, the amount counts units of a token, not REGAM: it is not shown
      // here, where the decimals of that token are not known (see the tab "Jetons").
      // A contract call (15 to 17) counts REGAM again: what was sent with the call. What
      // the contract paid back is not a transaction and is not listed here.
      const contract = t.kind >= 15 && t.kind <= 17;
      const asset = t.kind >= 5 && !(contract && BigInt(t.amount) > 0n);
      const incoming = [1, 6, 7, 11, 12].includes(t.kind) && !t.outgoing;
      const label = !incoming ? LABELS[t.kind] || 'Transaction'
        : t.kind === 1 ? 'Reçu' : t.kind >= 11 ? 'Pièce reçue' : 'Jeton reçu';
      const sign = incoming || t.kind === 3 ? '+' : '−';
      const other = [1, 6, 7, 11, 12].includes(t.kind) ? (incoming ? t.from : t.to)
        : (t.kind === 16 || t.kind === 17) && t.outgoing ? t.to : null;
      list.append(el('div', {style: 'padding:10px 0;border-bottom:1px solid var(--line)'},
        el('div', {class: 'row', style: 'justify-content:space-between'},
          el('b', {}, label), el('b', {}, t.kind === 4 || asset ? '' : keep(sign + ' ' + amount(t.amount, 4) + ' RGC'))),
        el('div', {class: 'muted'}, keep(new Date(t.timestamp_ms).toLocaleString('fr-FR')) + ' · bloc ' +
           keep(t.height.toLocaleString('fr-FR'))),
        other ? el('div', {class: 'mono muted'}, (incoming ? 'de ' : 'à ') + keep(other.slice(0, 14) + '…' + other.slice(-6))) : ''));
    }
    if (r.next) {
      const more = el('button', {class: 'light', on: {click: () => { more.remove(); load(r.next); }}}, 'Plus ancien');
      list.append(more);
    }
  };
  load().catch(e => { write(list, 'Historique indisponible : ' + e.message); });
  return el('div', {}, el('h2', {}, 'Historique'), list,
    el('p', {class: 'muted'}, 'Les parts de minage et les récompenses de bloc arrivent directement sur le solde, sans transaction.'));
}

// Native tokens and unique pieces held by this address. What is shown comes from the
// state of the network; the id of a token or of a collection is what tells two apart,
// never its name or symbol, which anyone may choose.
function assetsView() {
  const list = el('div', {}, el('p', {class: 'muted'}, 'chargement…'));
  const short = id => id.slice(0, 10) + '…' + id.slice(-6);
  const form = (title, withAmount, go) => {
    const to = el('input', {placeholder: 'RG…', autocomplete: 'off', spellcheck: 'false'});
    const val = withAmount ? el('input', {placeholder: '0', inputmode: 'decimal'}) : null;
    const box = el('div');
    const btn = el('button', {on: {click: () => {
      try {
        if (to.value.trim() === wallet.address) throw new Error('c’est ta propre adresse');
        go(parseAddress(to.value), to.value.trim(), val ? val.value : '', box, btn);
      } catch (e) { say(box, e.message, false); }
    }}}, title);
    return el('div', {style: 'margin-top:8px'}, el('label', {}, 'Adresse du destinataire'), to,
              val ? el('label', {}, 'Quantité') : '', val || '', box, btn);
  };
  const load = async () => {
    const r = await api('/assets/' + wallet.address);
    list.textContent = '';
    list.append(el('h3', {}, 'Jetons'));
    if (!r.tokens.length) list.append(el('p', {class: 'muted'}, 'Aucun jeton pour l’instant.'));
    for (const t of r.tokens) {
      const slot = el('div');
      const open = el('button', {class: 'light', on: {click: () => {
        slot.textContent = '';
        slot.append(form('Envoyer ' + keep(t.symbol), true, (dest, text, raw, box, btn) => {
          const v = parseTokenAmount(raw, t.decimals);
          if (v > BigInt(t.balance)) throw new Error('quantité supérieure à ce que tu détiens');
          confirmAndSend(box, btn, 'Envoyer ' + tokenAmount(v, t.decimals) + ' ' + t.symbol + ' (jeton ' + short(t.id) + ') à\n' +
                         text + ' ?\n\nUn envoi est définitif.', KINDS.TOKEN_TRANSFER, dest, v, unhex(t.id));
        }));
      }}}, 'Envoyer');
      list.append(el('div', {class: 'asset', style: 'padding:10px 0;border-bottom:1px solid var(--line)'},
        el('div', {class: 'row', style: 'justify-content:space-between'},
          el('b', {}, keep(t.symbol) + ' — ' + keep(t.name)), el('b', {}, tokenText(t.balance, t))),
        el('div', {class: 'mono muted'}, 'jeton ' + keep(short(t.id)) + (t.open ? ' · émission ouverte' : ' · quantité fixe')),
        open, slot));
    }
    list.append(el('h3', {style: 'margin-top:18px'}, 'Pièces uniques (NFT)'));
    if (!r.pieces.length) list.append(el('p', {class: 'muted'}, 'Aucune pièce pour l’instant.'));
    for (const q of r.pieces) {
      const slot = el('div');
      const title = keep(q.symbol + ' n° ' + q.number);
      const open = el('button', {class: 'light', on: {click: () => {
        slot.textContent = '';
        slot.append(form('Donner ' + title, false, (dest, text, raw, box, btn) => {
          confirmAndSend(box, btn, 'Donner la pièce ' + title + ' (collection ' + short(q.collection) + ') à\n' +
                         text + ' ?\n\nUn don est définitif : la pièce ne t’appartiendra plus.',
                         KINDS.NFT_TRANSFER, dest, 0n, concat(unhex(q.collection), be(q.number, 8)));
        }));
      }}}, 'Donner');
      list.append(el('div', {class: 'asset', style: 'padding:10px 0;border-bottom:1px solid var(--line)'},
        el('b', {}, title + (q.label ? ' — ' + keep(q.label) : '')),
        el('div', {class: 'muted'}, keep(q.name)),
        el('div', {class: 'mono muted'}, 'collection ' + keep(short(q.collection)) +
           (/^0+$/.test(q.digest) ? '' : ' · empreinte ' + keep(short(q.digest)))),
        open, slot));
    }
    if (r.more) list.append(el('p', {class: 'muted'}, 'Liste limitée aux cent premiers.'));
  };
  load().catch(e => { write(list, 'Jetons indisponibles : ' + e.message); });
  return el('div', {}, el('h2', {}, 'Jetons et pièces'), list,
    el('button', {class: 'light', on: {click: () => load().catch(() => {})}}, 'Actualiser'),
    el('p', {class: 'muted'}, 'N’importe qui peut créer un jeton et lui donner le nom qu’il veut. ' +
       'Seul son identifiant le distingue d’un autre : vérifie-le avant d’accepter un jeton en paiement.'));
}

function stakeView() {
  const val = el('input', {placeholder: '1 000', inputmode: 'decimal'});
  const box = el('div');
  const zero = new Uint8Array(32);
  const lock = el('button', {on: {click: () => {
    try { const v = parseAmount(val.value);
      confirmAndSend(box, lock, 'Bloquer ' + amount(v) + ' RGC en dépôt ?', KINDS.STAKE, zero, v);
    } catch (e) { say(box, e.message, false); } }}}, 'Bloquer');
  const free = el('button', {class: 'light', on: {click: () => {
    try { const v = parseAmount(val.value);
      confirmAndSend(box, free, 'Retirer ' + amount(v) + ' RGC du dépôt ? Ils reviennent après le délai de retrait.',
                     KINDS.UNSTAKE, zero, v);
    } catch (e) { say(box, e.message, false); } }}}, 'Retirer');
  return el('div', {}, el('h2', {}, 'Dépôt (mise en jeu)'),
    el('p', {class: 'muted'}, 'Un dépôt d’au moins ' + keep('1 000 RGC') + ' permet de miner (logiciel « regam mineur ») ' +
       'et, pour un validateur, de siéger au comité. Les REGAM restent à toi.'),
    el('label', {}, 'Montant (RGC)'), val, box, el('div', {class: 'row'}, lock, free));
}

// ------------------------------------------------------------------- mining
// The light miner, in the page: the same puzzle as the « regam mineur » program
// (regam/polw.py), one ticket per identity and per epoch. A phone can do it: the
// puzzle is fixed and small, a faster machine earns nothing more.
const MINE_WHY = {
  'a deposit of at least the minimum is required': 'il faut d’abord bloquer ' + keep('1 000 RGC') + ' (onglet « Dépôt »)',
  'this identity already has its ticket for the epoch': 'le ticket de cette heure est déjà envoyé',
  'identity barred after a double vote': 'cette identité est écartée',
};
let mining = false, autoMine = false, mineTimer = null, mineBox = null;
const AUTO_KEY = 'regam-minage-auto';
function autoWanted() { try { return localStorage.getItem(AUTO_KEY) === '1'; } catch (e) { return false; } }
function setAuto(on) {
  autoMine = on;
  try { if (on) localStorage.setItem(AUTO_KEY, '1'); else localStorage.removeItem(AUTO_KEY); } catch (e) {}
}
// Started at each unlock: while automatic mining is on, the ticket of each epoch
// leaves by itself, whichever tab of the wallet is shown, visible or not.
function armAutoMine() {
  mineBox = el('div');
  autoMine = autoWanted();
  clearInterval(mineTimer);
  const turn = async () => {
    if (!wallet) { clearInterval(mineTimer); return; }
    if (!autoMine || mining) return;
    try { const i = await api('/mining/' + wallet.address); if (i.can_mine) await mineOnce(mineBox); } catch (e) {}
  };
  mineTimer = setInterval(turn, 30000);
  setTimeout(turn, 2000);
}
// Version 2 (rule POLW2, regam/polw.py and regam/beacon.py): the Equihash puzzle,
// about a second, and the value of the miner's hash onion for the random beacon.
const EQ_K = 5, ONION_LENGTH = 65536, ONION_MAX_GAP = 168;
function eqXs(c, header, count) {
  const n = (EQ_K + 1) * c, nb = Math.ceil(n / 8), shift = BigInt(nb * 8 - n);
  const out = new Array(count), msg = new Uint8Array(header.length + 4);
  msg.set(header);
  for (let i = 0; i < count; i++) {
    msg[header.length] = i >>> 24; msg[header.length + 1] = (i >>> 16) & 255;
    msg[header.length + 2] = (i >>> 8) & 255; msg[header.length + 3] = i & 255;
    const d = H('regam/equihash', msg);
    let v = 0n;
    for (let j = 0; j < nb; j++) v = (v << 8n) | BigInt(d[j]);
    out[i] = v >> shift;
  }
  return out;
}
function disjoint(a, b) { const s = new Set(a); for (const x of b) if (s.has(x)) return false; return true; }
function eqSolve(c, header) {          // Wagner's algorithm, as regam/polw.py eq_solve
  const n = (EQ_K + 1) * c, count = 2 ** (c + 1);
  let rows = eqXs(c, header, count).map((x, i) => [x, [i]]);
  for (let r = 1; r < EQ_K; r++) {
    const shift = BigInt(n - r * c), buckets = new Map(), next = [];
    for (const row of rows) {
      const key = Number(row[0] >> shift);
      let g = buckets.get(key); if (!g) { g = []; buckets.set(key, g); } g.push(row);
    }
    for (const g of buckets.values()) {
      const size = Math.min(g.length, 8);
      for (let a = 0; a < size; a++) for (let b = a + 1; b < size; b++) {
        const x = g[a][0] ^ g[b][0], ia = g[a][1], ib = g[b][1];
        if (x !== 0n && disjoint(ia, ib)) next.push([x, ia[0] < ib[0] ? ia.concat(ib) : ib.concat(ia)]);
      }
    }
    rows = next;
  }
  const buckets = new Map(), found = [];
  for (const row of rows) {
    const key = Number(row[0]);
    let g = buckets.get(key); if (!g) { g = []; buckets.set(key, g); } g.push(row);
  }
  for (const g of buckets.values()) for (let a = 0; a < g.length; a++) for (let b = a + 1; b < g.length; b++) {
    const ia = g[a][1], ib = g[b][1];
    if (disjoint(ia, ib)) found.push(ia[0] < ib[0] ? ia.concat(ib) : ib.concat(ia));
  }
  return found;
}
function eqPack(c, indices) {
  let v = 0n;
  for (const i of indices) v = (v << BigInt(c + 1)) | BigInt(i);
  return be(v, indices.length * (c + 1) / 8);
}
function onionWalk(v, times) { for (let i = 0; i < times; i++) v = H('regam/onion', v); return v; }
function onionSecret(anchorEpoch) { return H('regam/onion-key', concat(wallet.seed, be(anchorEpoch, 8))); }
function beaconPart(onion, epoch) {   // regam/beacon.py part(): reveal the next value, or anchor
  if (onion && epoch - onion.last_epoch > 0 && epoch - onion.last_epoch <= ONION_MAX_GAP &&
      epoch - onion.anchor_epoch < ONION_LENGTH)
    return concat(new Uint8Array([0]), onionWalk(onionSecret(onion.anchor_epoch), ONION_LENGTH - (epoch - onion.anchor_epoch)));
  return concat(new Uint8Array([1]), onionWalk(onionSecret(epoch), ONION_LENGTH));
}
async function solvePuzzle2(info, progress) {
  const seed = unhex(info.seed), c = info.puzzle.c, address = H('regam/addr', wallet.pub).slice(0, 32);
  for (let n = 0; ; n++) {
    if (!wallet) throw new Error('portefeuille verrouillé, minage arrêté');
    progress(n + 1);
    await new Promise(r => setTimeout(r, 0));          // lets the page show the progress
    const nonce = be(n, 8), found = eqSolve(c, H('regam/eqh-head', concat(seed, address, nonce)));
    if (found.length) return concat(nonce, eqPack(c, found[0]), beaconPart(info.onion, info.epoch));
  }
}
async function solvePuzzle(info, progress) {
  if (info.puzzle.version === 2) return solvePuzzle2(info, progress);
  const seed = unhex(info.seed), salt = new TextEncoder().encode('regam/polw/1');
  const bits = info.puzzle.bits;
  for (let n = 0; ; n++) {
    if (!wallet) throw new Error('portefeuille verrouillé, minage arrêté');
    const nonce = be(n, 8);
    const d = await RegamPQ.puzzle(concat(seed, wallet.pub, nonce), salt, info.puzzle.log_n, info.puzzle.r);
    let zero = 0;                       // leading zero bits of the digest
    for (const byte of d) { if (byte === 0) { zero += 8; continue; } zero += Math.clz32(byte) - 24; break; }
    progress(n + 1);
    if (zero >= bits) return nonce;
  }
}
async function mineOnce(box) {
  if (mining) return false;
  mining = true;
  try {
    if (!wallet || expired()) { lockNow(); throw new Error('portefeuille verrouillé, rien n’est signé'); }
    let info = await api('/mining/' + wallet.address);
    if (info.chain_id !== CHAIN_ID) throw new Error('la passerelle répond pour un autre réseau (' + keep(info.chain_id) + ')');
    if (!info.can_mine) { say(box, MINE_WHY[info.reason] || info.reason, info.reason.indexOf('already') >= 0); return false; }
    const epoch = info.epoch, t0 = Date.now();
    const nonce = await solvePuzzle(info, n => say(box, 'Puzzle de l’époque ' + epoch + ' : essai ' + n + '…', true));
    // Solving took a while: the counter, the fee and the epoch are read again
    // right before signing, and a ticket for a finished epoch is not sent.
    const opened = session;
    info = await api('/mining/' + wallet.address);
    if (info.epoch !== epoch) throw new Error('l’époque a changé pendant le calcul, recommence');
    if (!info.can_mine) { say(box, MINE_WHY[info.reason] || info.reason, true); return false; }
    const payload = concat(be(epoch, 8), nonce, be(0, 1));
    const signing = concat(be(CHAIN_ID, 4), be(KINDS.TICKET, 1), wallet.pub, be(info.pending_nonce, 8),
                           new Uint8Array(32), be(0, 8), be(info.fee, 8), be(0, 1),
                           be(payload.length, 4), payload);
    const r = await sendTx({signing, fee: info.fee, nonce: info.pending_nonce, session: opened});
    say(box, 'Ticket envoyé pour l’époque ' + epoch + ' (puzzle résolu en ' +
        Math.round((Date.now() - t0) / 1000) + ' s). La part du pool arrive à la fin de l’heure. Transaction ' +
        keep(r.hash.slice(0, 16) + '…'), true);
    return true;
  } catch (e) { say(box, e.message, false); return false; }
  finally { mining = false; }
}
// What the node says of the pool's sharing (/status), in words.
function shareText(s) {
  if (s.deposit_shares) {
    return 'Le pool de l’heure est partagé selon le dépôt : une part par tranche de ' +
      keep('1 000 RGC') + ' encore en dépôt quand l’heure est payée. Plusieurs portefeuilles ne rapportent ' +
      'rien de plus qu’un seul avec le même dépôt.';
  }
  let t = 'Le pool de l’heure est partagé à parts égales entre tous les tickets.';
  if (s.deposit_shares_from && s.epoch_blocks) {
    // the pool paid at that block is the one of the epoch that ends just before it
    const paid = Math.floor((s.deposit_shares_from - 1) / s.epoch_blocks) - 1;
    t += ' À partir du bloc ' + keep(String(s.deposit_shares_from)) + ', il sera partagé selon le dépôt (une part ' +
      'par tranche de ' + keep('1 000 RGC') + ' encore en dépôt) : le pool de l’époque ' + keep(String(paid)) +
      ', payé à ce bloc, sera le premier partagé ainsi.';
  }
  return t;
}
function mineView() {
  const box = mineBox, state = el('p', {class: 'muted'}, '…');
  const go = el('button', {on: {click: async () => { go.disabled = true; await mineOnce(box); go.disabled = false; show(); }}},
                'Miner le ticket de cette heure');
  const auto = el('input', {type: 'checkbox'});
  auto.checked = autoMine;
  const show = async () => {
    try {
      const i = await api('/mining/' + wallet.address);
      const left = Math.max(0, i.epoch_ends_at - i.height);
      write(state, 'Époque ' + i.epoch + ' · encore ' + left + ' blocs (environ ' +
        Math.round(left * 2 / 60) + ' min) · ' + (i.can_mine ? 'ticket à miner' : (MINE_WHY[i.reason] || i.reason)));
    } catch (e) { write(state, 'réseau injoignable'); }
  };
  auto.addEventListener('change', () => { setAuto(auto.checked); });
  show();
  // How the pool is shared: one equal share per ticket, or, where the network says so
  // (rule DEPOSIT_SHARES, /status), one share per deposit still locked when the hour is
  // paid. Read again every minute while this view is open, so that a page left open
  // across the switch says the rule in force; nothing is claimed while the network is
  // silent (review of 17 December 2026, point 6).
  const share = el('span', {}, 'Partage du pool : lecture du réseau…');
  const rule = async () => {
    try { write(share, shareText(await api('/status'))); }
    catch (e) { write(share, 'Partage du pool : réseau injoignable, la règle s’affichera dès qu’il répondra.'); }
  };
  rule();
  const every = setInterval(() => {
    if (!share.isConnected) { clearInterval(every); return; }     // the view was left
    rule(); show();
  }, 60000);
  return el('div', {}, el('h2', {}, 'Miner'),
    el('p', {class: 'muted'}, 'Un ticket par heure et par identité : le puzzle prend quelques secondes à une minute, ' +
       'sur un téléphone comme sur un ordinateur. Il faut un dépôt de ' + keep('1 000 RGC') + ' (onglet « Dépôt »). ',
       share),
    state, box, el('div', {class: 'row'}, go),
    el('label', {}, auto, ' Miner tout seul à chaque heure tant que cette page reste ouverte. ' +
       'Le portefeuille reste alors déverrouillé, même caché : ne coche cette case que sur ton propre appareil. ' +
       'Ce choix est retenu : après ton mot de passe, le minage reprend tout seul.'));
}

// ------------------------------------------------------ contracts (RSVM)
// A contract written in REGAM Script is compiled by "regam script-compile", which
// writes a .contrat.json: its functions (the ABI) and its code. That file is all
// the page needs to deploy the contract and to call it by name.
const MAX_GAS = 2000000;
let contractPkg = null, contractAt = '';
function readPackage(text) {
  let p;
  try { p = JSON.parse(text); } catch (e) { throw new Error('fichier illisible : un .contrat.json est attendu'); }
  if (!p || !p.abi || typeof p.abi.functions !== 'object') throw new Error('ce n’est pas la description d’un contrat REGAM Script');
  for (const k of ['runtime', 'init']) if (p[k] && !/^([0-9a-f]{2})*$/.test(p[k])) throw new Error('code abîmé dans le fichier');
  for (const f of Object.values(p.abi.functions)) if (!/^[0-9a-f]{8}$/.test(f.selector)) throw new Error('sélecteur abîmé dans le fichier');
  return p;
}
function wordOf(type, text) {          // one argument, as the 32-byte word the machine reads
  const t = text.trim();
  if (type === 'address') return parseAddress(t);
  if (type === 'bool') {
    if (t !== 'true' && t !== 'false') throw new Error('true ou false attendu');
    return be(t === 'true' ? 1 : 0, 32);
  }
  const c = t.replace(/[\s_]/g, ''), m = c.match(/^(.+)rgc$/i);
  let v;
  if (m) v = parseAmount(m[1]);
  else if (/^(0x[0-9a-fA-F]+|\d+)$/.test(c)) v = BigInt(c);
  else throw new Error('nombre entier attendu (ou un montant suivi de rgc, ex. 1,5 rgc)');
  if (v >= 1n << 256n) throw new Error('nombre trop grand');
  return be(v, 32);
}
function argInputs(params) {
  return params.map(([name, type]) => ({name, type, input: el('input', {
    autocomplete: 'off', spellcheck: 'false',
    placeholder: type === 'address' ? 'RG…' : type === 'bool' ? 'true ou false' : 'nombre, ou 1,5 rgc'})}));
}
function argWords(fields) {
  return fields.map(f => { try { return wordOf(f.type, f.input.value); }
                           catch (e) { throw new Error(keep(f.name) + ' : ' + e.message); } });
}
function shownValue(type, out) {
  if (out.length !== 32) return out.length ? keep('0x' + hex(out)) : '(rien)';
  if (type === 'address') return keep(formatAddress(out));
  const v = BigInt('0x' + hex(out));
  if (type === 'bool') return keep(v ? 'true' : 'false');
  return keep(v.toLocaleString('fr-FR')) + (v >= UNIT ? '  (soit ' + rgcText(v) + ' si c’est un montant)' : '');
}
function refusal(rec) {
  let why = rec.error || 'refusé';
  if (rec.output) { try { why = new TextDecoder('utf-8', {fatal: true}).decode(unhex(rec.output)); } catch (e) {} }
  return why;
}
async function receiptOf(hash) {       // the receipt of a contract transaction, once it is in a block
  for (let i = 0; i < 45; i++) {
    try { return await api('/receipt/' + hash); }
    catch (e) { if (!e.refused) throw e; }
    await new Promise(r => setTimeout(r, 2000));
  }
  throw new Error('pas encore de reçu pour ' + keep(hash) + ' : regarde l’historique dans un moment');
}
async function contractTx(box, button, text, kind, to, value, payload, gas) {
  button.disabled = true;
  try {
    const status = await api('/status');
    if (!status.contracts) throw new Error('ce réseau n’a pas les contrats, rien n’est signé');
    if (kind === KINDS.CONTRACT_CALL_TOKEN && !status.call_tokens)
      throw new Error('ce réseau ne permet pas de joindre des jetons à un appel, rien n’est signé');
    if (kind === KINDS.CONTRACT_CALL_NFT && !status.contract_nfts)
      throw new Error('ce réseau ne permet pas de joindre une pièce à un appel, rien n’est signé');
    const g = Math.min(gas, MAX_GAS), fee = BigInt(status.base_fee) + BigInt(g);
    const tx = await prepareTx(kind, to, value, payload, fee);
    if (!confirm(plain(text) + '\n\nGas autorisé ' + g.toLocaleString('fr-FR') + ' · frais maximum ' + amount(tx.fee) +
                 ' RGC (seul le gas utilisé est payé).\nRéseau REGAM ' + CHAIN_ID)) return null;
    say(box, 'signature et envoi…', true);
    const sent = await sendTx(tx);
    say(box, 'Transmise. En attente du reçu (quelques secondes)… Transaction ' + keep(sent.hash), true);
    const rec = await receiptOf(sent.hash);
    return {rec, nonce: tx.nonce};
  } catch (e) { say(box, (e.unknown ? 'Attention : ' : 'Refusé : ') + e.message, false); return null; }
  finally { button.disabled = false; }
}
function contractsView() {
  const out = el('div');
  const file = el('input', {type: 'file', accept: '.json,application/json'});
  const paste = el('textarea', {placeholder: 'ou colle ici le contenu du fichier .contrat.json', spellcheck: 'false'});
  const box = el('div');
  const draw = () => {
    out.textContent = '';
    if (!contractPkg) return;
    const abi = contractPkg.abi;
    out.append(el('p', {}, 'Contrat ', el('b', {}, keep(abi.contract || '?')), ' — ', keep(abi.language || '')));
    if (contractPkg.runtime) out.append(deployPart());
    out.append(usePart());
  };
  const load = text => {
    try { contractPkg = readPackage(text); say(box, 'Description chargée.', true); draw(); }
    catch (e) { contractPkg = null; draw(); say(box, e.message, false); }
  };
  file.addEventListener('change', () => {
    const f = file.files[0]; if (!f) return;
    const r = new FileReader(); r.onload = () => load(String(r.result)); r.readAsText(f);
  });
  const deployPart = () => {
    const fields = argInputs(contractPkg.abi.init || []);
    const endow = el('input', {placeholder: '0 (facultatif)', inputmode: 'decimal'});
    const gas = el('input', {value: '1000000', inputmode: 'numeric'});
    const res = el('div');
    const btn = el('button', {on: {click: async () => {
      try {
        const args = concat(...argWords(fields));
        const init = unhex(contractPkg.init || ''), code = unhex(contractPkg.runtime);
        const payload = concat(be(init.length, 4), init, be(code.length, 4), code, be(args.length, 4), args);
        const v = endow.value.trim() ? parseAmount(endow.value) : 0n;
        const r = await contractTx(res, btn, 'Déployer le contrat ' + (contractPkg.abi.contract || '') +
                                   (v ? ' avec ' + amount(v) + ' RGC' : '') + ' ?', KINDS.CONTRACT_DEPLOY,
                                   new Uint8Array(32), v, payload, parseInt(gas.value, 10) || 0);
        if (!r) return;
        if (!r.rec.success) { say(res, 'Déploiement refusé par le contrat : ' + refusal(r.rec), false); return; }
        contractAt = r.rec.contract;
        draw();                              // the address goes into "Utiliser un contrat déployé"
        say(box, 'Contrat déployé à l’adresse ' + keep(contractAt) + ' (gas utilisé ' + r.rec.gas_used.toLocaleString('fr-FR') + ').', true);
      } catch (e) { say(res, e.message, false); }
    }}}, 'Déployer');
    return el('div', {class: 'fn'}, el('h2', {}, 'Déployer ce contrat'),
      ...fields.flatMap(f => [el('label', {}, keep(f.name + ' (' + f.type + ')')), f.input]),
      el('label', {}, 'REGAM confiés au contrat (RGC)'), endow, el('label', {}, 'Gas autorisé'), gas, res, btn);
  };
  const usePart = () => {
    const at = el('input', {placeholder: 'RG… (adresse du contrat)', value: contractAt, autocomplete: 'off', spellcheck: 'false'});
    at.addEventListener('change', () => { contractAt = at.value.trim(); });
    const parts = Object.entries(contractPkg.abi.functions).map(([name, f]) => {
      const fields = argInputs(f.params || []);
      const val = f.payable ? el('input', {placeholder: 'REGAM envoyés (RGC)', inputmode: 'decimal'}) : null;
      // A function that takes native tokens joined to the call (rule CALL_TOKENS): which
      // token, and how many. They leave the wallet with the call and come back if it fails.
      const tok = f.token_payable ? el('input', {placeholder: 'identifiant du jeton (64 caractères)', autocomplete: 'off', spellcheck: 'false'}) : null;
      const qty = f.token_payable ? el('input', {placeholder: 'quantité jointe, ex. 250', inputmode: 'decimal'}) : null;
      // A function that takes one unique piece (NFT) joined to the call (rule
      // CONTRACT_NFTS): chosen among the pieces of this wallet. It leaves the wallet
      // with the call and comes back if the call fails.
      const pc = f.nft_payable ? el('select', {class: 'piece-jointe'}, el('option', {value: ''}, 'Aucune pièce jointe')) : null;
      if (pc) api('/assets/' + wallet.address).then(a => {
        for (const q of a.pieces || [])
          pc.append(el('option', {value: q.collection + ':' + q.number},
                       keep((q.symbol || '?') + ' n° ' + q.number + (q.label ? ' — ' + cleanName(q.label, 40) : ''))));
        if (!(a.pieces || []).length) pc.replaceChildren(el('option', {value: ''}, 'Ce portefeuille n’a aucune pièce à joindre'));
      }).catch(() => {});
      const gas = f.view ? null : el('input', {value: '300000', inputmode: 'numeric'});
      const res = el('div');
      const calldata = () => concat(unhex(f.selector), ...argWords(fields));
      const btn = el('button', {class: f.view ? 'light' : '', on: {click: async () => {
        try {
          const to = parseAddress(at.value);
          if (f.view) {                      // a read: nothing is signed, nothing is paid
            const r = await api('/contract/call', {to: at.value.trim(), data: hex(calldata()), from: wallet.address});
            if (r.success) say(res, f.returns ? keep(name) + ' = ' + shownValue(f.returns, unhex(r.output)) : 'Exécuté sans erreur.', true);
            else say(res, 'Refusé : ' + refusal(r), false);
            return;
          }
          const v = val && val.value.trim() ? parseAmount(val.value) : 0n;
          let joined = null;
          if (tok && (tok.value.trim() || qty.value.trim())) {
            const id = tok.value.trim().toLowerCase();
            if (!/^[0-9a-f]{64}$/.test(id)) throw new Error('identifiant du jeton : 64 caractères (chiffres et lettres a à f) attendus');
            const info = await api('/token/' + id);
            const units = parseTokenAmount(qty.value, info.decimals);
            joined = {id, units, text: tokenAmount(units, info.decimals) + ' ' + info.symbol};
          }
          let piece = null;
          if (pc && pc.value) {
            if (joined) throw new Error('un appel joint des jetons ou une pièce, pas les deux');
            const [cid, n] = pc.value.split(':');
            const info = await api('/collection/' + cid + '/' + n);      // still there, still mine
            if (info.owner !== wallet.address) throw new Error('cette pièce n’est plus dans ce portefeuille');
            piece = {cid, number: BigInt(n), text: (info.collection.symbol || '?') + ' n° ' + n};
          }
          const r = await contractTx(res, btn, 'Appeler ' + name + ' sur\n' + at.value.trim() +
                                     (v ? '\navec ' + amount(v) + ' RGC' : '') +
                                     (joined ? '\navec ' + joined.text + ' joints à l’appel (jeton ' + joined.id.slice(0, 10) + '…' + joined.id.slice(-6) + ')' : '') +
                                     (piece ? '\navec la pièce ' + piece.text + ' jointe à l’appel (collection ' + piece.cid.slice(0, 10) + '…' + piece.cid.slice(-6) +
                                              ') : elle passe au contrat, et revient si l’appel échoue' : '') + ' ?',
                                     piece ? KINDS.CONTRACT_CALL_NFT : joined ? KINDS.CONTRACT_CALL_TOKEN : KINDS.CONTRACT_CALL, to, v,
                                     piece ? concat(unhex(piece.cid), be(piece.number, 8), calldata())
                                           : joined ? concat(unhex(joined.id), be(joined.units, 8), calldata()) : calldata(),
                                     parseInt(gas.value, 10) || 0);
          if (!r) return;
          if (!r.rec.success) { say(res, 'Refusé par le contrat : ' + refusal(r.rec) + ' (le gas utilisé est payé, rien d’autre n’a changé).', false); return; }
          const back = f.returns && r.rec.output ? ' — résultat : ' + shownValue(f.returns, unhex(r.rec.output)) : '';
          say(res, 'Fait (gas utilisé ' + r.rec.gas_used.toLocaleString('fr-FR') + ')' + back +
              (r.rec.logs.length ? ' — ' + r.rec.logs.length + ' événement(s)' : '') + '.', true);
        } catch (e) { say(res, e.message, false); }
      }}}, f.view ? 'Lire' : 'Envoyer');
      const tags = [f.view ? 'lecture seule, gratuit' : '', f.payable ? 'accepte des REGAM' : '',
                    f.token_payable ? 'accepte des jetons joints à l’appel' : '',
                    f.nft_payable ? 'accepte une pièce unique (NFT) jointe à l’appel' : ''].filter(Boolean).join(', ');
      return el('div', {class: 'fn fnc'}, el('b', {class: 'mono'}, keep(f.signature + (f.returns ? ' → ' + f.returns : ''))),
        tags ? el('div', {class: 'muted'}, tags) : '',
        ...fields.flatMap(x => [el('label', {}, keep(x.name + ' (' + x.type + ')')), x.input]),
        ...(val ? [el('label', {}, 'REGAM envoyés (RGC)'), val] : []),
        ...(tok ? [el('label', {}, 'Jeton joint à l’appel'), tok, el('label', {}, 'Quantité jointe'), qty] : []),
        ...(pc ? [el('label', {}, 'Pièce (NFT) jointe à l’appel'), pc] : []),
        ...(gas ? [el('label', {}, 'Gas autorisé'), gas] : []), res, btn);
    });
    return el('div', {class: 'fn'}, el('h2', {}, 'Utiliser un contrat déployé'),
      el('label', {}, 'Adresse du contrat'), at, ...parts);
  };
  draw();
  return el('div', {}, el('h2', {}, 'Contrats'),
    el('p', {class: 'muted'}, 'Charge la description d’un contrat écrit en REGAM Script (le fichier .contrat.json ' +
       'fait par « regam script-compile »), puis déploie-le ou appelle ses fonctions. Les lectures sont gratuites ; ' +
       'un appel qui change quelque chose est signé ici, comme un envoi, et ne coûte que le gas utilisé.'),
    file, paste, el('button', {class: 'light', on: {click: () => load(paste.value)}}, 'Charger le texte collé'), box, out);
}

// ------------------------------------------ the market of unique pieces (NFT)
// The example market (docs/exemples-rsvm/marche-nft.rsc) as buttons: sell a piece of
// this wallet, buy one, take one back. The market is a contract anybody may deploy, and
// a link (#/marche/<address>) or a field only chooses it: it is checked with the node
// (the code of the market this page knows, or nothing is offered). What is for sale is
// read from the chain: the pieces the contract holds, each with the seller and the price
// the contract answers. Seller and price are asked again when a button is pressed, and
// nothing is signed before the same question as for any transaction. The contract takes
// the exact price or refuses: a buyer never pays more than the price shown.
const MARKET_HASH = '__MARKET_HASH__', MARKET_SELL = '__MARKET_SELL__', MARKET_BUY = '__MARKET_BUY__',
      MARKET_WITHDRAW = '__MARKET_WITHDRAW__', MARKET_SELLER = '__MARKET_SELLER__', MARKET_PRICE = '__MARKET_PRICE__',
      MARKET_GAS = 150000, MARKET_MOST = 40;
const MARKET_WHY = {
  'join the piece to sell': 'Aucune pièce n’a été jointe à la mise en vente.',
  'price must not be zero': 'Le prix ne peut pas être zéro.',
  'not for sale': 'Cette pièce n’est plus en vente.',
  'pay the exact price': 'Le prix a changé : il faut payer le prix exact.',
  'only the seller': 'Seul le vendeur peut retirer cette pièce de la vente.',
};
const marketKey = () => 'regam-marche-' + CHAIN_ID;
function marketLink() { const m = location.hash.match(/^#\/marche\/(RG[0-9a-f]{72})$/); return m ? m[1] : null; }
function marketKnown() {
  try { const a = localStorage.getItem(marketKey()); return /^RG[0-9a-f]{72}$/.test(a || '') ? a : null; }
  catch (e) { return null; }
}
async function marketRead(at, selector, cid, number) {   // one free reading of the contract
  const r = await api('/contract/call', {to: at, data: hex(concat(unhex(selector), unhex(cid), be(BigInt(number), 32))), from: wallet.address});
  if (!r.success || r.output.length !== 64) throw new Error('le marché ne répond pas');
  return r.output;
}
async function marketOffer(at, cid, number) {            // who sells this piece, and for how much: null if nobody
  const seller = await marketRead(at, MARKET_SELLER, cid, number);
  if (/^0+$/.test(seller)) return null;
  return {seller: formatAddress(unhex(seller)), price: BigInt('0x' + await marketRead(at, MARKET_PRICE, cid, number))};
}
function marketView() {
  const title = () => el('h2', {}, 'Marché NFT');
  const root = el('div', {id: 'marche'}), note = el('div', {id: 'marche-note'});
  const who = wallet.address;
  let at = null;
  const ask = why => {
    const field = el('input', {id: 'marche-adresse', placeholder: 'RG… (adresse du marché)', autocomplete: 'off', spellcheck: 'false'});
    root.replaceChildren(title(),
      el('p', {class: 'muted'}, 'Un marché est un contrat. Colle ici son adresse une fois : ce navigateur la retient pour ce réseau.'),
      why ? el('div', {class: 'msg bad', id: 'marche-refuse'}, why) : '',
      el('label', {for: 'marche-adresse'}, 'Adresse du marché'), field,
      el('button', {id: 'marche-ouvrir', on: {click: () => open(field.value.trim())}}, 'Ouvrir ce marché'));
  };
  const open = async address => {
    root.replaceChildren(title(), el('p', {class: 'muted'}, 'lecture de la chaîne…'));
    try {
      parseAddress(address);
      if ((await api('/contract/' + address)).code_hash !== MARKET_HASH)
        return ask('Ce contrat n’est pas un marché reconnu. Rien ne sera signé pour lui.');
    } catch (e) { return ask(e.refused ? 'Aucun marché à cette adresse sur ce réseau.' : e.message); }
    at = address;
    try { localStorage.setItem(marketKey(), address); } catch (e) { /* comfort only */ }
    draw();
  };
  const name = q => keep(q.symbol + ' n° ' + q.number) + (q.label ? ' — ' + keep(q.label) : '');
  const short = id => id.slice(0, 10) + '…' + id.slice(-6);
  const row = (q, ...kids) => el('div', {class: 'asset', style: 'padding:10px 0;border-bottom:1px solid var(--line)'},
    el('b', {}, name(q)), el('div', {class: 'muted'}, keep(q.name)),
    el('div', {class: 'mono muted'}, 'collection ' + keep(short(q.collection))), ...kids);
  // A piece of the market: its offer asked again, then one transaction, then the page again.
  async function act(q, btn, box, what) {
    try {
      if (!wallet || wallet.address !== who) return;
      if ((await api('/contract/' + at)).code_hash !== MARKET_HASH) throw new Error('ce contrat n’est pas un marché reconnu, rien n’est signé');
      const r = await what();
      if (!r) return;
      if (!r.rec.success) { const why = refusal(r.rec); say(box, (MARKET_WHY[why] || 'Refusé par le contrat : ' + why) + ' Le gas utilisé est payé, rien d’autre n’a changé.', false); return; }
      say(note, r.done, true);
      draw();
    } catch (e) { say(box, e.message, false); }
  }
  const buy = (q, shown, btn, box) => act(q, btn, box, async () => {
    const now = await marketOffer(at, q.collection, q.number);
    if (!now) throw new Error('cette pièce n’est plus en vente, rien n’est signé');
    if (now.price !== shown) {             // the page is drawn again with the price of now
      say(note, 'Le prix a changé : il est maintenant de ' + rgcText(now.price) + '. Rien n’a été signé.', false);
      draw(); return null;
    }
    const acc = await api('/account/' + who);
    if (BigInt(acc.spendable) < now.price) throw new Error('solde insuffisant : ' + amount(acc.spendable, 4) + ' RGC disponibles, rien n’est signé');
    const r = await contractTx(box, btn, 'Acheter la pièce ' + plain(name(q)) + ' (collection ' + short(q.collection) + ')\npour ' + amount(now.price) + ' RGC ?\n\n' +
      'Le prix va au vendeur ' + short(now.seller) + ', la pièce vient dans ce portefeuille.\nSi l’achat échoue, tes RGC reviennent.',
      KINDS.CONTRACT_CALL, parseAddress(at), now.price, concat(unhex(MARKET_BUY), unhex(q.collection), be(BigInt(q.number), 32)), MARKET_GAS);
    return r && {rec: r.rec, done: 'Achat fait : la pièce ' + name(q) + ' est dans ton portefeuille, pour ' + rgcText(now.price) + '.'};
  });
  const takeBack = (q, btn, box) => act(q, btn, box, async () => {
    const now = await marketOffer(at, q.collection, q.number);
    if (!now || now.seller !== who) throw new Error('cette pièce n’est plus en vente par ce portefeuille, rien n’est signé');
    const r = await contractTx(box, btn, 'Retirer de la vente la pièce ' + plain(name(q)) + ' (collection ' + short(q.collection) + ') ?\n\nElle revient dans ce portefeuille.',
      KINDS.CONTRACT_CALL, parseAddress(at), 0n, concat(unhex(MARKET_WITHDRAW), unhex(q.collection), be(BigInt(q.number), 32)), MARKET_GAS);
    return r && {rec: r.rec, done: 'La pièce ' + name(q) + ' est retirée de la vente : elle est revenue dans ton portefeuille.'};
  });
  const sell = (q, field, btn, box) => act(q, btn, box, async () => {
    let price;
    try { price = parseAmount(field.value); } catch (e) { throw new Error('prix : ' + e.message); }
    const info = await api('/collection/' + q.collection + '/' + q.number);      // still there, still mine
    if (info.owner !== who) throw new Error('cette pièce n’est plus dans ce portefeuille, rien n’est signé');
    const r = await contractTx(box, btn, 'Mettre en vente la pièce ' + plain(name(q)) + ' (collection ' + short(q.collection) + ')\nau prix de ' + amount(price) + ' RGC ?\n\n' +
      'La pièce passe au contrat du marché ' + short(at) + ' jusqu’à la vente.\nTu peux la retirer de la vente quand tu veux. Elle revient si l’appel échoue.',
      KINDS.CONTRACT_CALL_NFT, parseAddress(at), 0n,
      concat(unhex(q.collection), be(BigInt(q.number), 8), unhex(MARKET_SELL), be(price, 32)), MARKET_GAS);
    return r && {rec: r.rec, done: 'La pièce ' + name(q) + ' est en vente au prix de ' + rgcText(price) + '.'};
  });
  let turn = 0;
  async function draw() {
    const mine = ++turn;
    const forSale = el('div', {id: 'marche-ventes'}, el('p', {class: 'muted'}, 'lecture de la chaîne…'));
    const own = el('div', {id: 'marche-miennes'});
    root.replaceChildren(title(),
      el('p', {class: 'muted'}, 'Marché ', el('span', {class: 'mono'}, keep(short(at))), ' · le prix va au vendeur, le marché ne garde rien.'),
      el('div', {class: 'row'},
        el('button', {class: 'light', id: 'marche-actualiser', on: {click: () => { note.textContent = ''; note.className = ''; draw(); }}}, 'Actualiser'),
        el('button', {class: 'light', on: {click: () => { try { localStorage.removeItem(marketKey()); } catch (e) {} at = null; ask(''); }}}, 'Changer de marché')),
      note, el('h3', {style: 'margin-top:18px'}, 'En vente'), forSale, el('h3', {style: 'margin-top:18px'}, 'Mes pièces à vendre'), own);
    try {
      const [there, here] = await Promise.all([api('/assets/' + at), api('/assets/' + who)]);
      const offers = [];
      for (const q of there.pieces.slice(0, MARKET_MOST)) {
        const o = await marketOffer(at, q.collection, q.number);
        if (o) offers.push([q, o]);                    // a piece given to the contract without a sale is not for sale
      }
      if (mine !== turn || !root.isConnected) return;
      forSale.textContent = '';
      if (!offers.length) forSale.append(el('p', {class: 'muted'}, 'Aucune pièce en vente pour l’instant.'));
      for (const [q, o] of offers) {
        const box = el('div'), isMine = o.seller === who;
        const btn = el('button', {class: isMine ? 'light' : '', on: {click: () => isMine ? takeBack(q, btn, box) : buy(q, o.price, btn, box)}},
                       isMine ? 'Retirer de la vente' : 'Acheter');
        forSale.append(row(q,
          el('div', {class: 'row', style: 'justify-content:space-between'},
            el('span', {class: 'muted'}, isMine ? 'vendue par toi' : 'vendeur ' + keep(short(o.seller))), el('b', {}, rgcText(o.price))),
          btn, box));
      }
      if (there.more || there.pieces.length > MARKET_MOST) forSale.append(el('p', {class: 'muted'}, 'Liste limitée aux premières pièces.'));
      if (!here.pieces.length) own.append(el('p', {class: 'muted'}, 'Ce portefeuille n’a aucune pièce à vendre.'));
      for (const q of here.pieces) {
        const box = el('div'), field = el('input', {inputmode: 'decimal', autocomplete: 'off', placeholder: 'prix en RGC, ex. 5'});
        const btn = el('button', {on: {click: () => sell(q, field, btn, box)}}, 'Mettre en vente');
        own.append(row(q, el('label', {}, 'Prix (RGC)'), field, btn, box));
      }
    } catch (e) { if (mine === turn) write(forSale, 'Marché indisponible : ' + e.message); }
  }
  const first = marketLink() || marketKnown();
  if (first) open(first); else ask('');
  return root;
}

// ------------------------------------------ a pool with a lock: buy from it, sell to it
// Reached from the sheet of a pool (/pools): #/pool/<address>/acheter|vendre[/<amount>].
// The link only chooses the pool and fills the form: anybody can write such a link. The
// pool is therefore checked with the node (code recognised, or nothing is offered), the
// price is asked again when the button is pressed, and nothing is signed before the same
// question as for any transaction. The least accepted in return is written in the
// transaction itself: if the price moved further, the contract refuses and gives back.
const POOL_BUY = '__POOL_BUY__', POOL_SELL = '__POOL_SELL__', POOL_GAS = 150000;
const POOL_WHY = {
  'price moved: less than the minimum asked': 'Le prix a bougé de plus que l’écart accepté.',
  'lock ended: buying is closed': 'Le cadenas est terminé : ce pool ne vend plus.',
  'pool not open': 'Ce pool n’est pas ouvert.', 'pool closed': 'Ce pool est fermé.',
  'amount too small': 'Montant trop petit pour ce pool.', 'wrong token': 'Ce n’est pas le jeton de ce pool.',
  // what the contract answers to its creator (the page "Créer un pool")
  'the lock must end in the future': 'La fin du cadenas doit être dans le futur.',
  'the lock date has passed': 'La date du cadenas est déjà passée.',
  'send the tokens to the pool first': 'Le pool ne détient pas encore ces jetons.',
  'not enough tokens': 'Il faut déposer plus de jetons.', 'not enough RGC': 'Il faut déposer plus de RGC.',
  'only the creator': 'Seul le créateur du pool peut faire cela.', 'already opened': 'Ce pool est déjà ouvert.',
  'the lock can only be extended': 'Le cadenas ne peut être que repoussé.', 'still locked': 'Ce pool est encore sous cadenas.',
};
const whyNot = rec => { const why = refusal(rec); return POOL_WHY[why] || why; };
function cleanName(text, most) {       // a name chosen by a stranger: no hidden or reversing character
  const t = String(text).replace(/[\u0000-\u001f\u007f-\u009f\u00ad\u061c\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]/g, '').trim();
  return t.length > most ? t.slice(0, most) + '…' : t;
}
function lasting(ms) {
  const d = Math.floor(ms / 86400000), h = Math.floor(ms / 3600000), m = Math.max(Math.floor(ms / 60000), 1);
  return d >= 2 ? d.toLocaleString('fr-FR') + ' jours' : h >= 2 ? h + ' heures' : m + (m > 1 ? ' minutes' : ' minute');
}
// The weight of a trade in its pool, as the node measured it: "impact_bp" is what the
// trade loses against the price of the moment, in hundredths of a percent, "impact" its
// level. Nothing is said below the first threshold. The percentage is cut, never rounded up.
function weightOf(side, q) {
  const bp = q.impact_bp;
  if ((q.impact !== 'warn' && q.impact !== 'danger') || !Number.isInteger(bp) || bp < 0 || bp > 10000) return null;
  const lost = bp >= 1000 ? Math.floor(bp / 100) + ' %'
    : (Math.floor(bp / 10) / 10).toLocaleString('fr-FR', {minimumFractionDigits: 1}) + ' %';
  const heavy = q.impact === 'danger';
  return {level: q.impact, text: (side === 'buy' ? 'Ton achat' : 'Ta vente') + (heavy ? ' pèse lourd dans ce pool' : ' pèse dans ce pool') +
    ' : tu reçois ' + lost + ' de moins qu’au prix du moment.' +
    (heavy ? (side === 'buy' ? ' Acheter moins coûte moins cher par jeton.' : ' Vendre moins rapporte plus par jeton.') : '')};
}
function poolLink() {
  const m = location.hash.match(/^#\/pool\/(RG[0-9a-f]{72})\/(acheter|vendre)(?:\/(\d{1,20}))?$/);
  return m ? {address: m[1], side: m[2] === 'acheter' ? 'buy' : 'sell', amount: m[3] || ''} : null;
}
function poolView(want) {
  const title = () => el('h2', {}, 'Pool avec cadenas');
  const root = el('div', {id: 'pool'}, title(), el('p', {class: 'muted'}, 'lecture de la chaîne…'));
  const refuse = text => root.replaceChildren(title(), el('div', {class: 'msg bad', id: 'pool-refused'}, text));
  api('/pool/' + want.address).then(s => {
    if (!s.recognized || !s.token || !s.token.known)
      return refuse('Ce contrat n’est pas un pool reconnu. Rien ne sera signé pour lui.');
    poolForm(root, title(), want, s);
  }).catch(e => refuse(e.refused ? 'Aucun pool à cette adresse sur ce réseau.' : 'Le nœud ne répond pas : ' + e.message));
  return root;
}
function poolForm(root, title, want, s) {
  const t = s.token, sym = t.symbol, to = parseAddress(want.address);
  const where = want.address.slice(0, 10) + '…' + want.address.slice(-6), ident = t.id.slice(0, 10) + '…' + t.id.slice(-6);
  const alerts = s.signals.filter(g => g.level === 'danger').length;
  const lock = s.state !== 'open' ? (s.state === 'created' ? 'Ce pool n’est pas encore ouvert.' : 'Ce pool est fermé.')
    : s.lock.locked ? 'Liquidité sous cadenas encore ' + lasting(s.lock.remaining_ms) + '.' : 'Le cadenas est terminé : ce pool ne vend plus, il rachète encore.';
  let side = want.side, turn = 0, wait = null;
  const field = el('input', {id: 'pool-amount', inputmode: 'decimal', autocomplete: 'off'});
  const label = el('label', {for: 'pool-amount'}), held = el('p', {class: 'muted', id: 'pool-held'});
  const quote = el('p', {id: 'pool-quote'}), box = el('div'), go = el('button', {id: 'pool-go'});
  const weight = el('div', {id: 'pool-weight', hidden: ''});
  const weigh = q => {                   // said under the quote, orange then red
    const w = q ? weightOf(side, q) : null;
    weight.hidden = !w; write(weight, w ? w.text : ''); weight.className = w ? 'msg ' + (w.level === 'danger' ? 'bad' : 'warn') : '';
  };
  const tol = el('select', {id: 'pool-tol'}, ...[[50, '0,5 %'], [100, '1 %'], [300, '3 %'], [500, '5 %']].map(
    ([bp, text]) => { const o = el('option', {value: String(bp)}, text); if (bp === 100) o.selected = true; return o; }));
  const tabBuy = el('button', {id: 'pool-buy', on: {click: () => mode('buy')}}, 'J’achète');
  const tabSell = el('button', {id: 'pool-sell', on: {click: () => mode('sell')}}, 'Je vends');
  const least = q => { const v = q * BigInt(10000 - parseInt(tol.value, 10)) / 10000n; return v > 0n ? v : 1n; };
  const read = () => side === 'buy' ? parseAmount(field.value) : parseTokenAmount(field.value, t.decimals);
  const shown = (v, s2) => s2 === 'buy' ? tokenText(v, t) : rgcText(v);
  async function price() {               // what the pool would give now, shown as it is typed
    const mine = ++turn;
    quote.textContent = ''; weigh(null);
    if (!field.value.trim()) return;
    let v; try { v = read(); } catch (e) { write(quote, e.message); return; }
    try {
      const said = await api('/pool/' + want.address + '/' + side + '/' + v), q = BigInt(said.out);
      if (mine !== turn) return;
      if (q > 0n) weigh(said);
      write(quote, q > 0n ? 'Tu reçois environ ' + shown(q, side) + ', au moins ' + shown(least(q), side) + '.'
        : (side === 'buy' ? 'Ce pool ne vend pas en ce moment, ou le montant est trop petit.' : 'Ce pool ne rachète pas en ce moment, ou le montant est trop petit.'));
    } catch (e) { if (mine === turn) write(quote, 'Devis indisponible : ' + e.message); }
  }
  async function holding() {
    try { write(held, 'Tu détiens ' + tokenText((await api('/token/' + t.id + '/' + wallet.address)).balance, t) + '.'); }
    catch (e) { held.textContent = ''; }
  }
  function mode(next) {
    side = next;
    tabBuy.className = side === 'buy' ? '' : 'light'; tabSell.className = side === 'sell' ? '' : 'light';
    write(label, side === 'buy' ? 'Je paie, en RGC' : 'Je vends, en ' + keep(sym));
    write(go, side === 'buy' ? 'Acheter' : 'Vendre');
    box.textContent = ''; box.className = '';
    price(); holding();
  }
  async function trade() {
    try {
      const v = read();
      if (v >= 1n << 64n) throw new Error('montant trop grand');
      // Asked again now: the pool may have changed since the page was drawn.
      const now = await api('/pool/' + want.address);
      if (!now.recognized) throw new Error('ce contrat n’est pas un pool reconnu, rien n’est signé');
      if (side === 'buy' ? !now.buying : !now.selling)
        throw new Error((side === 'buy' ? 'ce pool ne vend pas' : 'ce pool ne rachète pas') + ' en ce moment, rien n’est signé');
      const said = await api('/pool/' + want.address + '/' + side + '/' + v), q = BigInt(said.out);
      if (q <= 0n) throw new Error('montant trop petit pour ce pool, rien n’est signé');
      const min = least(q), heavy = weightOf(side, said);
      weigh(said);                       // the line under the quote says what the question will say
      if (side === 'buy') {
        const acc = await api('/account/' + wallet.address);
        if (BigInt(acc.spendable) < v) throw new Error('solde insuffisant : ' + rgcText(acc.spendable, 4) + ' disponibles, rien n’est signé');
      } else {
        const mine = BigInt((await api('/token/' + t.id + '/' + wallet.address)).balance);
        if (mine < v) throw new Error('tu ne détiens que ' + tokenText(mine, t) + ', rien n’est signé');
      }
      const text = (side === 'buy' ? 'Acheter au pool ' : 'Vendre au pool ') + where + '\n\n' +
        (side === 'buy' ? 'Je paie ' + amount(v) + ' RGC' : 'Je vends ' + tokenAmount(v, t.decimals) + ' ' + sym) +
        '\nJe reçois environ ' + shown(q, side) + ', au moins ' + shown(min, side) +
        '\n(jeton ' + sym + ' ' + ident + ')' +
        (heavy ? '\n\n' + heavy.text : '') +
        (alerts ? '\n\nAttention : la fiche de ce pool signale ' + (alerts > 1 ? alerts + ' alertes.' : 'une alerte.') : '') + '\n\nConfirmer ?';
      const r = side === 'buy'
        ? await contractTx(box, go, text, KINDS.CONTRACT_CALL, to, v, concat(unhex(POOL_BUY), be(min, 32)), POOL_GAS)
        : await contractTx(box, go, text, KINDS.CONTRACT_CALL_TOKEN, to, 0n,
                           concat(unhex(t.id), be(v, 8), unhex(POOL_SELL), be(min, 32)), POOL_GAS);
      if (!r) return;
      if (!r.rec.success) {
        const why = refusal(r.rec);
        say(box, 'Rien n’a été échangé. ' + (POOL_WHY[why] || why) + ' ' +
            (side === 'buy' ? 'Tes RGC te restent' : 'Tes jetons te restent') + ', seuls les frais sont payés.', false);
      } else {
        const got = r.rec.output ? BigInt('0x' + r.rec.output) : 0n;
        say(box, side === 'buy' ? 'Acheté : ' + shown(got, 'buy') + ' reçus pour ' + rgcText(v) + '.'
                                : 'Vendu : ' + tokenText(v, t) + ' contre ' + rgcText(got) + '.', true);
      }
      price(); holding();
    } catch (e) { say(box, e.message, false); }
  }
  go.addEventListener('click', trade);
  field.addEventListener('input', () => { clearTimeout(wait); wait = setTimeout(price, 250); });
  tol.addEventListener('change', price);
  if (want.amount) {
    try { field.value = want.side === 'buy' ? amount(want.amount) : tokenAmount(want.amount, t.decimals); } catch (e) { /* the form stays empty */ }
  }
  root.replaceChildren(title,
    el('p', {id: 'pool-token'}, el('b', {}, keep(sym)), ' ', el('span', {class: 'muted'}, keep(cleanName(t.name, 60)))),
    el('p', {class: 'muted'}, 'Contrat reconnu : ' + keep(s.version) + '. ' + lock),
    alerts ? el('div', {class: 'msg bad', id: 'pool-alerts'}, 'La fiche de ce pool signale ' + (alerts > 1 ? alerts + ' alertes' : 'une alerte') + '. Relis-la avant d’acheter.') : '',
    el('p', {}, el('a', {href: '/pools#/' + want.address}, 'Voir la fiche du pool')),
    el('div', {class: 'row'}, tabBuy, tabSell),
    label, field, held,
    el('label', {for: 'pool-tol'}, 'Écart de prix accepté'), tol,
    quote, weight, box, go,
    el('p', {class: 'muted', style: 'margin-top:14px'}, 'Si le prix bouge de plus que cet écart avant que ta transaction passe, ' +
       'rien n’est échangé : tout te reste, seuls les frais sont payés.'));
  mode(side);
}

// ------------------------------------------------------ creating a pool with a lock
// What a creator does without a command line: the token (if it does not exist yet), the
// contract of the pool, the tokens sent to it, its opening. Each is one transaction,
// asked and signed on its own. Where the creator stands is read on the chain, never
// remembered: a page closed half-way resumes at the right step.
const POOL_INIT = '__POOL_INIT__', POOL_RUNTIME = '__POOL_RUNTIME__';
const POOL_OPEN = '__POOL_OPEN__', POOL_CANCEL = '__POOL_CANCEL__';
const POOL_EXTEND = '__POOL_EXTEND__', POOL_WITHDRAW = '__POOL_WITHDRAW__';
const POOL_DEPLOY_GAS = 1500000, POOL_OPEN_GAS = 250000, POOL_CANCEL_GAS = 200000;
const POOL_EXTEND_GAS = 150000, POOL_WITHDRAW_GAS = 300000;
const POOL_MIN = 1000n;                // MIN_LIQUIDITY of the contract, in smallest units
const SHARE_WARN_BP = BigInt('__SHARE_WARN_BP__'), SHARE_DANGER_BP = BigInt('__SHARE_DANGER_BP__');
const LOCK_SHORT_DAYS = Number('__LOCK_SHORT_DAYS__'), LOCK_VERY_SHORT_DAYS = Number('__LOCK_VERY_SHORT_DAYS__');
const LOCK_MAX_DAYS = 3650, DAY_MS = 86400000, COIN_SYMBOLS = ['RGC', 'REGAM'];
function createLink() { return location.hash === '#/creer-pool'; }
let createPick = '';                   // the token just created here: chosen when the form comes back
let createResume = '';                 // a pool not yet open its creator chose to take up again
let createRestart = null, mineRefresh = null;   // the creation and the list of "Mes pools" tell each other
const dayOf = ms => new Date(ms).toLocaleDateString('fr-FR', {day: 'numeric', month: 'long', year: 'numeric'});
const shortOf = id => id.slice(0, 10) + '…' + id.slice(-6);
const maybe = async path => { try { return await api(path); } catch (e) { if (e.refused) return null; throw e; } };
const draftKey = () => 'regam-pool-brouillon-' + CHAIN_ID + '-' + wallet.address;
// The amounts typed for a pool not yet open, kept for comfort only: they fill the form
// again after a reload, and are read like anything typed (checked before any signature).
function draft() { try { const d = JSON.parse(localStorage.getItem(draftKey())); return d && typeof d === 'object' ? d : {}; } catch (e) { return {}; } }
function keepDraft(d) { try { d ? localStorage.setItem(draftKey(), JSON.stringify(d)) : localStorage.removeItem(draftKey()); } catch (e) { /* comfort only */ } }

async function chainNow() {            // the clock of the chain, not the one of this computer
  const s = await api('/status');
  return s.height > 0 ? (await api('/block/' + s.height)).timestamp_ms : Date.now();
}
// A plain transaction (no contract), then its effect awaited on the chain.
async function stepTx(box, button, text, kind, to, value, payload, seen) {
  button.disabled = true;
  try {
    const tx = await prepareTx(kind, to, value, payload);
    if (!confirm(plain(text) + '\n\nRéseau REGAM ' + CHAIN_ID + ' · frais maximum ' + amount(tx.fee) +
                 ' RGC (le réseau prélève le tarif du bloc, souvent moins).')) return false;
    say(box, 'signature et envoi…', true);
    const sent = await sendTx(tx);
    say(box, 'Transmise. En attente d’un bloc (quelques secondes)… Transaction ' + keep(sent.hash), true);
    for (let i = 0; i < 45; i++) {
      if (await seen(tx.nonce)) return true;
      await new Promise(f => setTimeout(f, 2000));
    }
    throw new Error('pas encore visible sur la chaîne : regarde l’historique dans un moment, puis rouvre cette page');
  } catch (e) { say(box, (e.unknown ? 'Attention : ' : 'Refusé : ') + e.message, false); return false; }
  finally { button.disabled = false; }
}
// The pool this wallet created that is not open yet: the latest one, or the one chosen
// in "Mes pools". The node lists the pools of a creator (/pool/of); its sheet is then read.
async function pendingPool() {
  const waiting = (await api('/pool/of/' + wallet.address)).pools.filter(p => p.state === 'created').map(p => p.address);
  const first = waiting.includes(createResume) ? createResume : waiting[0];
  if (!first) return null;
  const s = await maybe('/pool/' + first);
  return s && s.recognized && s.creator === wallet.address && s.state === 'created' && s.token && s.token.known ? s : null;
}
// What the sheet of the pool will say about the share its creators keep (same thresholds,
// compared exactly): `kept` units out of `supply`.
function shareSaid(kept, supply) {
  const pct = (Number(kept * 10000n / supply) / 100).toLocaleString('fr-FR', {maximumFractionDigits: 2}) + ' %';
  const over = bp => kept * 10000n > bp * supply;
  if (over(SHARE_DANGER_BP)) return {level: 'bad', text: 'Tu gardes ' + pct + ' des jetons : la fiche affichera une alerte (plus de la moitié).'};
  if (over(SHARE_WARN_BP)) return {level: 'warn', text: 'Tu gardes ' + pct + ' des jetons : la fiche le signalera (plus de ' + Number(SHARE_WARN_BP) / 100 + ' %).'};
  return {level: 'ok', text: 'Tu gardes ' + pct + ' des jetons : rien à signaler sur la fiche.'};
}
function lockSaid(days) {
  if (days < LOCK_VERY_SHORT_DAYS) return {level: 'bad', text: 'Moins de ' + LOCK_VERY_SHORT_DAYS + ' jours : la fiche affichera une alerte.'};
  if (days < LOCK_SHORT_DAYS) return {level: 'warn', text: 'Moins de ' + LOCK_SHORT_DAYS + ' jours : la fiche dira « cadenas court ».'};
  return {level: 'ok', text: 'Rien à signaler sur la fiche pour cette durée.'};
}
function firstPrice(rgc, tokens, t) {  // both ways, cut: RGC for one token, whole tokens for one RGC
  const one = 10n ** BigInt(t.decimals);
  return rgcText(rgc * one / tokens) + ' (' + keep((tokens * UNIT / rgc / one).toLocaleString('fr-FR') + ' ' + t.symbol) + ' pour ' + keep('1 RGC') + ')';
}

function createView() {
  const title = () => el('h2', {}, 'Créer un pool avec cadenas');
  const root = el('div', {id: 'create'}, title(), el('p', {class: 'muted'}, 'lecture de la chaîne…'));
  const fail = text => root.replaceChildren(title(), el('div', {class: 'msg bad', id: 'create-refused'}, text));
  const start = async () => {
    const status = await api('/status');
    if (!status.contracts || !status.call_tokens) return fail('Ce réseau n’a pas les pools.');
    const pending = await pendingPool();
    if (pending) await createSteps(root, title(), pending, restart); else await createForm(root, title(), status, restart);
  };
  const restart = () => { if (mineRefresh) mineRefresh(); return start().catch(e => fail('Le nœud ne répond pas : ' + e.message)); };
  createRestart = restart;
  restart();
  return root;
}

// Step 1: the token, the lock, and the contract of the pool.
async function createForm(root, title, status, restart) {
  const mine = (await api('/assets/' + wallet.address)).tokens.filter(t => BigInt(t.balance) > 0n);
  const d = draft();
  const pick = el('select', {id: 'create-token'},
    ...mine.map(t => el('option', {value: t.id}, keep(t.symbol + ' — ' + cleanName(t.name, 30) + ' (' + tokenAmount(t.balance, t.decimals) + ')'))),
    el('option', {value: ''}, 'Créer un nouveau jeton…'));
  const fresh = el('div', {id: 'create-new'}), box = el('div'), said = el('div', {id: 'create-lock-said'});
  const sym = el('input', {id: 'new-symbol', placeholder: 'ex. ATLAS', autocomplete: 'off', spellcheck: 'false', maxlength: '12'});
  const name = el('input', {id: 'new-name', placeholder: 'ex. Atlas Coin', autocomplete: 'off', maxlength: '48'});
  const supply = el('input', {id: 'new-supply', placeholder: 'ex. 1 000 000 000', inputmode: 'decimal', autocomplete: 'off'});
  const decimals = el('select', {id: 'new-decimals'}, el('option', {value: '6'}, 'en millionièmes (conseillé)'),
    el('option', {value: '2'}, 'en centièmes'), el('option', {value: '0'}, 'il ne se divise pas'));
  const newBox = el('div');
  const make = el('button', {id: 'new-go', on: {click: async () => {
    try {
      const s = sym.value.trim(), n = name.value.trim(), dec = parseInt(decimals.value, 10);
      if (!/^[A-Z0-9]{1,12}$/.test(s)) throw new Error('le symbole : 1 à 12 lettres majuscules ou chiffres');
      if (COIN_SYMBOLS.includes(s)) throw new Error('RGC et REGAM désignent la monnaie : choisis un autre symbole');
      const nb = enc.encode(n);
      if (!nb.length || nb.length > 48 || /[\x00-\x1f\x7f]/.test(n)) throw new Error('le nom : 1 à 48 caractères, sans retour à la ligne');
      const units = parseTokenAmount(supply.value, dec);
      if (BigInt((await api('/account/' + wallet.address)).spendable) <= BigInt(status.create_fee))
        throw new Error('solde insuffisant : créer un jeton coûte ' + rgcText(BigInt(status.create_fee)) + ', rien n’est signé');
      const payload = concat(be(dec, 1), be(0, 1), be(s.length, 1), enc.encode(s), be(nb.length, 1), nb);
      const id = nonce => hex(H('regam/token-id', concat(parseAddress(wallet.address), be(nonce, 8))));
      const done = await stepTx(newBox, make, 'Créer le jeton ' + s + ' (' + n + ')\n\nQuantité totale : ' + tokenAmount(units, dec) + ' ' + s +
        ', fixe pour toujours. Tu les reçois tous.\nCréer un jeton coûte ' + amount(BigInt(status.create_fee)) + ' RGC, en plus des frais.',
        KINDS.TOKEN_CREATE, new Uint8Array(32), units, payload,
        async nonce => { if (!(await maybe('/token/' + id(nonce)))) return false; createPick = id(nonce); return true; });
      if (done) restart();
    } catch (e) { say(newBox, e.message, false); }
  }}}, 'Créer le jeton');
  fresh.append(el('label', {for: 'new-symbol'}, 'Symbole (majuscules et chiffres, 12 au plus)'), sym,
    el('label', {for: 'new-name'}, 'Nom'), name,
    el('label', {for: 'new-supply'}, 'Quantité totale, fixe pour toujours'), supply,
    el('label', {for: 'new-decimals'}, 'Le jeton se divise'), decimals, newBox, make,
    el('p', {class: 'muted'}, 'Une fois le jeton créé, la suite s’affiche ici : le cadenas, puis la liquidité.'));
  const days = el('input', {id: 'create-days', inputmode: 'numeric', autocomplete: 'off', value: /^\d{1,4}$/.test(d.days) ? d.days : '180'});
  const quick = el('div', {class: 'row'}, ...[30, 90, 180, 365].map(n =>
    el('button', {class: 'light', on: {click: () => { days.value = String(n); lock(); }}}, n + ' jours')));
  const readDays = () => {
    const n = /^\d{1,4}$/.test(days.value.trim()) ? parseInt(days.value, 10) : 0;
    if (n < 1 || n > LOCK_MAX_DAYS) throw new Error('la durée du cadenas : de 1 à ' + LOCK_MAX_DAYS + ' jours');
    return n;
  };
  const lock = () => {
    try {
      const n = readDays(), v = lockSaid(n);
      said.className = 'msg ' + v.level;
      write(said, 'Fin du cadenas : vers le ' + dayOf(Date.now() + n * DAY_MS) + '. ' + v.text);
    } catch (e) { said.className = 'msg bad'; write(said, e.message); }
  };
  const go = el('button', {id: 'create-go', on: {click: async () => {
    try {
      const t = mine.find(x => x.id === pick.value);
      if (!t) throw new Error('choisis d’abord un jeton, ou crée-le');
      const n = readDays(), until = await chainNow() + n * DAY_MS;
      const r = await contractTx(box, go, 'Créer le contrat du pool pour le jeton ' + t.symbol + ' (' + shortOf(t.id) + ')\n\n' +
        'Cadenas jusqu’au ' + dayOf(until) + ' (' + n + ' jours).\nAvant cette date, personne ne pourra retirer la liquidité, pas même toi. ' +
        'La date pourra être repoussée, jamais avancée.\n\nÀ cette étape, rien n’est encore bloqué.',
        KINDS.CONTRACT_DEPLOY, new Uint8Array(32), 0n,
        concat(be(POOL_INIT.length / 2, 4), unhex(POOL_INIT), be(POOL_RUNTIME.length / 2, 4), unhex(POOL_RUNTIME),
               be(64, 4), unhex(t.id), be(until, 32)), POOL_DEPLOY_GAS);
      if (!r) return;
      if (!r.rec.success) return say(box, 'Le pool n’a pas été créé. ' + whyNot(r.rec), false);
      keepDraft({days: String(n)});
      restart();
    } catch (e) { say(box, e.message, false); }
  }}}, '1. Créer le contrat du pool');
  if (mine.some(t => t.id === createPick)) pick.value = createPick;
  const locking = el('div', {id: 'create-locking'}, el('label', {for: 'create-days'}, 'Durée du cadenas, en jours'), days, quick, said);
  const show = () => { fresh.hidden = pick.value !== ''; go.hidden = locking.hidden = pick.value === ''; };
  pick.addEventListener('change', show);
  days.addEventListener('input', lock);
  root.replaceChildren(title,
    el('p', {class: 'muted'}, 'Tu déposes des jetons et des RGC dans un pool, et tu les mets sous cadenas jusqu’à une date. ' +
       'Les acheteurs voient le cadenas avant d’acheter. Quatre étapes au plus, chacune signée à part.'),
    el('label', {for: 'create-token'}, 'Le jeton du pool'), pick, fresh, locking, box, go);
  show(); lock();
}

// Steps 2 and 3: the tokens sent to the pool, then its opening. Or giving it up.
async function createSteps(root, title, s, restart) {
  const t = s.token, sym = t.symbol, to = parseAddress(s.address), d = draft();
  const held = BigInt(s.held.token);
  const own = BigInt((await api('/token/' + t.id + '/' + wallet.address)).balance);
  const other = t.creator === wallet.address ? 0n : BigInt((await api('/token/' + t.id + '/' + t.creator)).balance);
  const supply = BigInt(t.supply), until = s.lock.until_ms, left = Math.max(Math.floor((until - s.now_ms) / DAY_MS), 0);
  const tokens = el('input', {id: 'create-tokens', inputmode: 'decimal', autocomplete: 'off',
                              value: held > 0n ? tokenAmount(held, t.decimals) : (typeof d.tokens === 'string' ? d.tokens : '')});
  const rgc = el('input', {id: 'create-rgc', inputmode: 'decimal', autocomplete: 'off', placeholder: 'ex. 100',
                           value: typeof d.rgc === 'string' ? d.rgc : ''});
  const said = el('div', {id: 'create-said'}), box = el('div');
  const send = el('button', {id: 'create-send'}, '2. Envoyer les jetons au pool');
  const open = el('button', {id: 'create-open'}, '3. Ouvrir le pool');
  const quit = el('button', {class: 'light', id: 'create-quit'}, 'Renoncer et reprendre mes jetons');
  const readTokens = () => {
    const v = parseTokenAmount(tokens.value, t.decimals);
    if (v < POOL_MIN) throw new Error('il faut déposer au moins ' + tokenText(POOL_MIN, t));
    if (v < held) throw new Error('le pool détient déjà ' + tokenText(held, t) + ' : dépose au moins autant');
    if (v - held > own) throw new Error('tu ne détiens que ' + tokenText(own, t));
    return v;
  };
  const readRgc = () => {
    const v = parseAmount(rgc.value);
    if (v < POOL_MIN) throw new Error('il faut déposer un peu plus de RGC');
    return v;
  };
  const late = until <= s.now_ms;
  const draw = () => {
    keepDraft({...d, tokens: tokens.value, rgc: rgc.value});
    if (late) {
      send.hidden = open.hidden = true; said.className = 'msg bad';
      write(said, 'La date du cadenas est passée : ce pool ne peut plus être ouvert. Renonce à ce pool pour reprendre ce qu’il contient, puis crées-en un autre.');
      return;
    }
    let v = null;
    try { v = readTokens(); } catch (e) { if (tokens.value.trim()) { said.className = 'msg bad'; write(said, e.message); } else { said.className = ''; said.textContent = ''; } }
    send.hidden = v === null || v <= held; open.hidden = v === null || v > held;
    if (v === null) return;
    const share = shareSaid(own - (v - held) + other, supply);
    let price = '';
    try { price = 'Premier prix : ' + keep('1 ' + sym) + ' = ' + firstPrice(readRgc(), v, t) + '. '; } catch (e) { /* no RGC typed yet */ }
    said.className = 'msg ' + share.level; write(said, price + share.text);
  };
  send.addEventListener('click', async () => {
    try {
      const v = readTokens(), more = v - held;
      const done = await stepTx(box, send, 'Envoyer ' + tokenAmount(more, t.decimals) + ' ' + sym + ' (jeton ' + shortOf(t.id) + ') au pool\n' + s.address +
        '\n\nTant que le pool n’est pas ouvert, tu peux renoncer et les reprendre.', KINDS.TOKEN_TRANSFER, to, more, unhex(t.id),
        async () => BigInt((await api('/token/' + t.id + '/' + s.address)).balance) >= v);
      if (done) restart();
    } catch (e) { say(box, e.message, false); }
  });
  open.addEventListener('click', async () => {
    try {
      const v = readTokens(), r = readRgc();
      const now = await api('/pool/' + s.address);
      if (!now.recognized || now.state !== 'created' || now.creator !== wallet.address) throw new Error('ce pool n’est plus à ouvrir, rien n’est signé');
      if (BigInt(now.held.token) < v) throw new Error('le pool ne détient pas encore ces jetons, rien n’est signé');
      const acc = await api('/account/' + wallet.address);
      if (BigInt(acc.spendable) <= r) throw new Error('solde insuffisant : ' + rgcText(acc.spendable, 4) + ' disponibles, rien n’est signé');
      const res = await contractTx(box, open, 'Ouvrir le pool ' + shortOf(s.address) + '\n\nJe dépose ' + tokenAmount(v, t.decimals) + ' ' + sym + ' et ' + amount(r) + ' RGC' +
        '\nPremier prix : 1 ' + sym + ' = ' + firstPrice(r, v, t) + '\n\nCadenas jusqu’au ' + dayOf(until) + '.\nÀ partir de maintenant, cette liquidité est bloquée ' +
        'jusqu’à cette date : personne ne peut la retirer, pas même toi.', KINDS.CONTRACT_CALL, to, r, concat(unhex(POOL_OPEN), be(v, 32)), POOL_OPEN_GAS);
      if (!res) return;
      if (!res.rec.success) return say(box, 'Le pool n’a pas été ouvert. ' + whyNot(res.rec) + ' Tes RGC te restent, seuls les frais sont payés.', false);
      keepDraft(null);
      if (mineRefresh) mineRefresh();
      root.replaceChildren(title, el('div', {class: 'msg ok', id: 'create-done'}, 'Ton pool est ouvert : ' + tokenText(v, t) +
        ' et ' + rgcText(r) + ' sous cadenas jusqu’au ' + dayOf(until) + '.'),
        el('p', {}, el('a', {href: '/pools#/' + s.address, id: 'create-sheet'}, 'Voir la fiche de mon pool')),
        el('p', {class: 'muted'}, 'Son adresse, à donner aux acheteurs :'), el('p', {class: 'mono'}, keep(s.address)));
    } catch (e) { say(box, e.message, false); }
  });
  quit.addEventListener('click', async () => {
    const res = await contractTx(box, quit, 'Renoncer au pool ' + shortOf(s.address) + ' ?\n\nLes jetons et les RGC qu’il contient te reviennent. ' +
      'Ce contrat est alors fermé pour toujours : pour un nouveau pool, il faudra en créer un autre.', KINDS.CONTRACT_CALL, to, 0n, unhex(POOL_CANCEL), POOL_CANCEL_GAS);
    if (!res) return;
    if (!res.rec.success) return say(box, 'Refusé par le contrat. ' + whyNot(res.rec), false);
    keepDraft(null);
    restart();
  });
  tokens.addEventListener('input', draw); rgc.addEventListener('input', draw);
  root.replaceChildren(title,
    el('div', {class: 'msg ok', id: 'create-made'}, 'Le contrat de ton pool est créé. Il n’est pas encore ouvert : rien n’est bloqué.'),
    el('p', {id: 'create-token-said'}, el('b', {}, keep(sym)), ' ', el('span', {class: 'muted'}, keep(cleanName(t.name, 60))),
       t.open ? el('span', {class: 'muted'}, ' · émission ouverte : la fiche le signalera') : ''),
    el('p', {class: 'muted', id: 'create-lock'}, 'Cadenas jusqu’au ' + dayOf(until) + ' (' + left + ' jours). ' + lockSaid(left).text),
    el('p', {class: 'mono'}, keep(s.address)),
    el('label', {for: 'create-tokens'}, 'Jetons déposés dans le pool (tu détiens ' + tokenText(own, t) +
       (held > 0n ? ', le pool en détient déjà ' + keep(tokenAmount(held, t.decimals)) : '') + ')'), tokens,
    el('label', {for: 'create-rgc'}, 'RGC déposés dans le pool'), rgc, said, box, send, open,
    el('p', {class: 'muted', style: 'margin-top:14px'}, 'Le premier prix est le rapport entre les RGC et les jetons déposés. ' +
       'Plus le pool est petit, plus un achat fait bouger le prix.'), quit);
  draw();
}

// ----------------------------------------------------------------------- my pools
// The pools this wallet created, as the node lists them by creator (/pool/of): the
// way back to each sheet, the lock, and what only a creator can do afterwards: push the
// end of the lock back, and take the liquidity out once the lock has ended. Below the
// list, the creation of a pool (above). Everything is read on the chain at each opening.
function mineLink() { return location.hash === '#/mes-pools'; }
function minePoolsView() {
  const list = el('div', {id: 'mine'}, el('p', {class: 'muted'}, 'lecture de la chaîne…'));
  const draw = async note => {
    try {
      const r = await api('/pool/of/' + wallet.address);
      list.replaceChildren(
        note ? el('div', {class: 'msg ok', id: 'mine-said'}, note) : '',
        ...(r.pools.length ? r.pools.map(p => mineRow(p, draw))
            : [el('p', {class: 'muted', id: 'mine-none'}, 'Tu n’as pas encore de pool. Crée le premier ci-dessous.')]),
        r.count > r.pools.length ? el('p', {class: 'muted', id: 'mine-more'},
          'Tes ' + r.pools.length + ' pools les plus récents, sur ' + r.count + '.') : '');
    } catch (e) { list.replaceChildren(el('div', {class: 'msg bad', id: 'mine-refused'}, 'Le nœud ne répond pas : ' + e.message)); }
  };
  mineRefresh = null;                    // (the creation below draws once; the list is drawn here)
  const making = createView();
  mineRefresh = () => draw();
  draw();
  return el('div', {}, el('h2', {}, 'Mes pools'), list, making);
}
// The same checks before each signature of a creator: the pool read again, still
// recognised, still this wallet's, still open.
async function ownPool(address) {
  const now = await api('/pool/' + address);
  if (!now.recognized || now.creator !== wallet.address || now.state !== 'open')
    throw new Error('ce pool n’est plus ouvert, ou n’est pas à toi : rien n’est signé');
  return now;
}
function mineRow(p, redraw) {
  const t = p.token, sym = t.known ? keep(t.symbol) : 'jeton inconnu', to = parseAddress(p.address), until = p.lock.until_ms;
  const box = el('div'), acts = el('div', {class: 'row'});
  const said = p.state === 'created' ? 'Pas encore ouvert : rien n’est bloqué.'
    : p.state === 'closed' ? 'Fermé.'
    : p.lock.locked ? 'Ouvert, sous cadenas encore ' + lasting(p.lock.remaining_ms) + ' (jusqu’au ' + dayOf(until) + ').'
    : 'Ouvert. Le cadenas est terminé depuis le ' + dayOf(until) + ' : tu peux retirer la liquidité.';
  const row = el('div', {class: 'mine', 'data-pool': p.address},
    el('p', {}, el('b', {}, sym), ' ', el('span', {class: 'muted'}, t.known ? keep(cleanName(t.name, 40)) : '')),
    el('p', {class: 'muted mine-state'}, said + (p.state === 'open' ? ' Liquidité : ' + rgcText(p.rgc, 4) + '.' : '')),
    el('p', {}, el('a', {href: '/pools#/' + p.address}, 'Voir la fiche'), ' ', el('span', {class: 'muted'}, keep(shortOf(p.address)))));
  if (p.state === 'created' && t.known)
    acts.append(el('button', {class: 'light mine-resume', on: {click: () => {
      createResume = p.address;
      if (createRestart) createRestart();
      const at = document.getElementById('create');
      if (at) at.scrollIntoView();
    }}}, 'Reprendre'));
  if (p.state === 'open') {
    const days = el('input', {class: 'mine-days', inputmode: 'numeric', autocomplete: 'off', value: '30', 'aria-label': 'Jours à ajouter au cadenas'});
    const next = el('p', {class: 'muted mine-next'});
    const read = () => {
      const n = /^\d{1,4}$/.test(days.value.trim()) ? parseInt(days.value, 10) : 0;
      if (n < 1 || n > LOCK_MAX_DAYS) throw new Error('les jours à ajouter : de 1 à ' + LOCK_MAX_DAYS);
      return n;
    };
    const preview = () => {
      try { write(next, 'Nouvelle fin du cadenas : vers le ' + dayOf(Math.max(until, Date.now()) + read() * DAY_MS) + '.'); }
      catch (e) { write(next, e.message); }
    };
    const go = el('button', {class: 'mine-extend-go'}, 'Repousser');
    go.addEventListener('click', async () => {
      try {
        const n = read(), now = await ownPool(p.address);
        const end = Math.max(now.lock.until_ms, now.now_ms) + n * DAY_MS;
        if (end - now.now_ms > LOCK_MAX_DAYS * DAY_MS)
          throw new Error('le cadenas ne peut pas dépasser ' + LOCK_MAX_DAYS + ' jours à partir d’aujourd’hui, rien n’est signé');
        const res = await contractTx(box, go, 'Repousser le cadenas du pool ' + sym + ' (' + shortOf(p.address) + ')\n\nNouvelle fin du cadenas : ' +
          dayOf(end) + ', au lieu du ' + dayOf(now.lock.until_ms) + '.\nJusqu’à cette date, personne ne pourra retirer la liquidité, pas même toi. ' +
          'On ne peut pas revenir en arrière.', KINDS.CONTRACT_CALL, to, 0n, concat(unhex(POOL_EXTEND), be(end, 32)), POOL_EXTEND_GAS);
        if (!res) return;
        if (!res.rec.success) return say(box, 'Refusé par le contrat. ' + whyNot(res.rec), false);
        redraw('Le cadenas de ' + sym + ' est repoussé jusqu’au ' + dayOf(end) + '.');
      } catch (e) { say(box, e.message, false); }
    });
    const form = el('div', {class: 'mine-extend', hidden: ''}, el('label', {}, 'Jours à ajouter au cadenas'), days, next, go);
    days.addEventListener('input', preview);
    acts.append(el('button', {class: 'light mine-extend-open', on: {click: () => { form.hidden = !form.hidden; preview(); }}}, 'Repousser le cadenas'));
    if (!p.lock.locked) {
      const out = el('button', {class: 'light mine-withdraw'}, 'Retirer la liquidité');
      out.addEventListener('click', async () => {
        try {
          const now = await ownPool(p.address);
          if (now.now_ms < now.lock.until_ms)
            throw new Error('ce pool est encore sous cadenas jusqu’au ' + dayOf(now.lock.until_ms) + ', rien n’est signé');
          const res = await contractTx(box, out, 'Retirer la liquidité du pool ' + sym + ' (' + shortOf(p.address) + ') ?\n\nTout ce que le pool contient te revient : ' +
            amount(now.held.rgc, 4) + ' RGC et ' + tokenAmount(now.held.token, t.decimals) + ' ' + sym + '.\nLe pool est alors fermé pour toujours : ' +
            'plus personne ne pourra y acheter ni y vendre.', KINDS.CONTRACT_CALL, to, 0n, unhex(POOL_WITHDRAW), POOL_WITHDRAW_GAS);
          if (!res) return;
          if (!res.rec.success) return say(box, 'Refusé par le contrat. ' + whyNot(res.rec), false);
          redraw('La liquidité de ' + sym + ' t’est revenue. Ce pool est fermé.');
        } catch (e) { say(box, e.message, false); }
      });
      acts.append(out);
    }
    row.append(acts, form, box);
  } else row.append(acts, box);
  return row;
}

function keyView() {
  const pw = el('input', {type: 'password', autocomplete: 'current-password'});
  const out = el('div'), box = el('div');
  return el('div', {}, el('h2', {}, 'Revoir ma clé'),
    el('p', {class: 'muted'}, 'Pour refaire ta copie papier. Vérifie que personne ne regarde ton écran.'),
    el('label', {}, 'Mot de passe'), pw, box,
    el('button', {class: 'light', on: {click: async () => {
      try {
        const w = await unlock(pw.value); pw.value = '';
        const s = hex(w.seed);
        out.textContent = '';
        out.append(el('div', {class: 'seed notranslate', translate: 'no'}, ...s.match(/.{4}/g).map(g => el('span', {}, g))),
                   el('p', {}, 'Code de contrôle : ', el('b', {class: 'mono'}, keep(await controlCode(s)))));
        setTimeout(() => { out.textContent = ''; }, 60000);
        box.textContent = ''; box.className = '';
      } catch (e) { say(box, e.message, false); }
    }}}, 'Afficher pendant une minute'), out,
    el('button', {class: 'danger', on: {click: forget}}, 'Retirer ce portefeuille du navigateur'));
}

// A link followed while the wallet is open: the page is drawn again for it. A link this
// page does not know may be one a newer version of the page knows (a tab left open
// through an update of the node): the page is then loaded again, once, to find out.
window.addEventListener('hashchange', () => {
  if (location.hash.length > 1 && !poolLink() && !createLink() && !mineLink()) return location.reload();
  if (wallet && !expired()) home();
});
if (!window.crypto || !crypto.subtle) screen(el('div', {class: 'card'}, 'Ce navigateur ne permet pas un portefeuille sûr (il faut une page en HTTPS).'));
else if (stored()) lockScreen(); else welcome();
</script>
</body>
</html>
"""

@functools.lru_cache(maxsize=4)
def wallet_page(chain_id: int = 7342) -> str:
    """The page, with the signature library inlined and the network it signs for.
    Read on first request, so the miner (which never serves it) does not need the
    library file."""
    with open(os.path.join(os.path.dirname(__file__), "vendor", "regam_pq.js"),
              encoding="utf-8") as f:
        return (_PAGE.replace("__LOGO__", LOGO_DATA_URI)
                .replace("__CHAIN_ID__", str(int(chain_id)))
                .replace("__POOL_BUY__", POOL_BUY).replace("__POOL_SELL__", POOL_SELL)
                .replace("__POOL_OPEN__", POOL_OPEN).replace("__POOL_CANCEL__", POOL_CANCEL)
                .replace("__POOL_EXTEND__", POOL_EXTEND).replace("__POOL_WITHDRAW__", POOL_WITHDRAW)
                .replace("__MARKET_HASH__", MARKET_HASH)
                .replace("__MARKET_SELL__", MARKET_SELECTORS["SELL"]).replace("__MARKET_BUY__", MARKET_SELECTORS["BUY"])
                .replace("__MARKET_WITHDRAW__", MARKET_SELECTORS["WITHDRAW"])
                .replace("__MARKET_SELLER__", MARKET_SELECTORS["SELLER"]).replace("__MARKET_PRICE__", MARKET_SELECTORS["PRICE"])
                .replace("__POOL_INIT__", POOL_INIT.hex()).replace("__POOL_RUNTIME__", POOL_RUNTIME.hex())
                .replace("__SHARE_WARN_BP__", str(pools.CREATOR_SHARE_WARN_BP))
                .replace("__SHARE_DANGER_BP__", str(pools.CREATOR_SHARE_DANGER_BP))
                .replace("__LOCK_SHORT_DAYS__", str(pools.LOCK_SHORT_MS // pools.DAY_MS))
                .replace("__LOCK_VERY_SHORT_DAYS__", str(pools.LOCK_VERY_SHORT_MS // pools.DAY_MS))
                .replace("__KEEP_JS__", KEEP_JS.strip())
                .replace("__TAP_JS__", TAP_JS.strip())
                .replace("__PQ__", f.read()))
