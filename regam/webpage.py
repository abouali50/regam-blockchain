"""Explorer served by a node at GET /. The interface assets remain embedded.

Optional public-site metadata is configured through REGAM_EXPLORER_* settings
at process start. Its public image URLs may use a different HTTPS domain.

Everything shown comes from the node's own read-only JSON API (/status, /h/<n>,
/account/<address>, /validators, /distribution) and is written into the page as
text, never as HTML. Pages are chosen by the part after "#": #/bloc/<n>,
#/adresse/<RG...>, #/repartition (the genesis funds, what is locked, what is left
to mine).
Author: Aziz Mernissi.
"""

from .logo import LOGO_DATA_URI
from .page_text import KEEP_JS

import json
import os
from html import escape
from urllib.parse import urlsplit


def _https_url(value: str, *, origin: bool = False) -> str:
    """Optional public presentation URL; never inferred from request headers."""
    value = value.strip()
    if (not value or any(ord(char) <= 32 for char in value)
            or any(char in value for char in '<>"\\')):
        return ""
    try:
        parts = urlsplit(value)
        parts.port  # validate a supplied port without changing the configured URL
        if (parts.scheme != "https" or not parts.hostname or parts.username
                or parts.password or parts.fragment):
            return ""
        if origin and (parts.path not in ("", "/") or parts.query):
            return ""
        return value.rstrip("/") + "/" if origin else value
    except ValueError:
        return ""


def _public_metadata() -> str:
    """Only the public gateway opts into origin-specific search metadata."""
    origin = _https_url(os.environ.get("REGAM_EXPLORER_ORIGIN", ""), origin=True)
    if not origin:
        return ""
    url = escape(origin, quote=True)
    website = {
        "@context": "https://schema.org",
        "@type": "WebSite",
        "name": "REGAM Blockchain",
        "alternateName": "REGAM",
        "url": origin,
        "inLanguage": "fr",
    }
    # Escape '<' as well as HTML attributes, so a setting cannot close the script.
    schema = json.dumps(website, ensure_ascii=False).replace("<", "\\u003c")
    tags = [
        f'<link rel="canonical" href="{url}">',
        '<meta name="robots" content="index,follow,max-image-preview:large">',
        f'<meta property="og:url" content="{url}">',
        '<script type="application/ld+json">' + schema + '</script>',
    ]
    image = _https_url(os.environ.get("REGAM_EXPLORER_IMAGE_URL", ""))
    if image:
        image = escape(image, quote=True)
        tags += [
            f'<meta property="og:image" content="{image}">',
            '<meta property="og:image:alt" content="REGAM Blockchain, explorateur de blocs">',
            '<meta name="twitter:card" content="summary_large_image">',
            f'<meta name="twitter:image" content="{image}">',
            '<meta name="twitter:image:alt" content="REGAM Blockchain, explorateur de blocs">',
        ]
    else:
        tags.append('<meta name="twitter:card" content="summary">')
    return "\n".join(tags)


_PUBLIC_ICON = (
    _https_url(os.environ.get("REGAM_EXPLORER_ICON_URL", ""))
    if _https_url(os.environ.get("REGAM_EXPLORER_ORIGIN", ""), origin=True)
    else ""
)


STATUS_PAGE = """<!doctype html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>REGAM Blockchain | Explorateur de blocs</title>
<meta name="description" content="Explorez REGAM Blockchain : blocs, transactions, adresses et validateurs. Consultez l’activité du réseau et les données publiques de la monnaie RGC.">
<meta name="theme-color" content="#12151b">
<meta property="og:type" content="website">
<meta property="og:site_name" content="REGAM Blockchain">
<meta property="og:locale" content="fr_FR">
<meta property="og:title" content="REGAM Blockchain | Explorateur de blocs">
<meta property="og:description" content="Explorez les blocs, les transactions et les adresses. Suivez les validateurs et l’activité du réseau REGAM.">
<meta name="twitter:title" content="REGAM Blockchain | Explorateur de blocs">
<meta name="twitter:description" content="Explorez les blocs, les transactions et les adresses. Suivez les validateurs et l’activité du réseau REGAM.">
<link rel="icon" href="__ICON__">
__PUBLIC_METADATA__
<style>
:root {
  color-scheme: light dark;
  --bg:#f6f5f2; --card:#ffffff; --text:#22242b; --muted:#616573; --line:#e0e1e5;
  --ok:#086549; --okbg:#e1f4ec; --bad:#a92319; --badbg:#fff0eb; --link:#76551b;
  --gold:#8a6218; --gold-soft:#f7ecd5; --header:#12151b; --header-text:#fffaf0;
  --shadow:0 12px 36px rgba(18,30,48,.045); --hover:#f8f6f0;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg:#0c0e12; --card:#16191f; --text:#f3f2ef; --muted:#aeb3be; --line:#30343d;
    --ok:#89e1bb; --okbg:#123a2d; --bad:#ffc1b4; --badbg:#402621; --link:#e4bf79;
    --gold:#d9b36f; --gold-soft:#30291b; --header:#12151b; --header-text:#fffaf0;
    --shadow:0 16px 40px rgba(0,0,0,.12); --hover:#21252d;
  }
}
* { box-sizing:border-box; }
html { scroll-padding-top:24px; }
body { margin:0; background:var(--bg); color:var(--text);
  font:16px/1.65 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Arial,sans-serif;
  -webkit-font-smoothing:antialiased; }
main { width:min(100%,1180px); margin:0 auto; padding:32px 28px 56px; }
a { color:var(--link); text-decoration:none; text-underline-offset:.2em; }
a:hover { text-decoration:underline; }
a:focus-visible, button:focus-visible, input:focus-visible {
  outline:3px solid var(--gold); outline-offset:4px;
}
header { display:flex; align-items:center; justify-content:space-between; gap:20px;
  flex-wrap:wrap; padding:20px 24px; border:1px solid #354050;
  border-radius:20px; background:var(--header); color:var(--header-text); }
h1 { font-size:clamp(20px,2.4vw,25px); margin:0; letter-spacing:-.025em; line-height:1.35; }
h1 a { display:inline-flex; align-items:center; color:inherit; }
h1 img { width:42px; height:42px; margin-right:12px; border-radius:50%; flex:none; }
h1 #net { display:block; margin:4px 0 0 54px; font-size:12px; letter-spacing:.025em;
  color:#b5c0d0; font-weight:400; }
.header-actions { display:flex; align-items:center; flex-wrap:wrap; gap:14px; font-size:14px; }
.header-actions a { color:#f1ce88; font-weight:600; }
.pill { display:inline-flex; align-items:center; gap:7px; font-size:14px; line-height:1.5;
  font-weight:650; padding:6px 11px; border-radius:999px; background:var(--okbg); color:var(--ok); }
.pill::before { content:""; width:6px; height:6px; flex:none; border-radius:50%; background:currentColor; }
.pill.bad { background:var(--badbg); color:var(--bad); }
.intro { padding:42px 2px 24px; max-width:790px; }
.eyebrow { margin:0 0 10px; font-size:11px; line-height:1.5; letter-spacing:.16em;
  color:var(--gold); font-weight:750; text-transform:uppercase; }
.intro h2 { font-size:clamp(28px,4.2vw,45px); letter-spacing:-.045em; line-height:1.15;
  margin:0 0 16px; max-width:24ch; font-weight:750; }
.intro p:last-child { margin:0; color:var(--muted); font-size:16px; line-height:1.75; max-width:68ch; }
.search-label { display:block; font-size:14px; font-weight:650; margin:0 0 8px; }
form { display:flex; gap:10px; margin:0; }
input { flex:1; min-width:0; font:inherit; font-size:16px; min-height:50px; padding:12px 16px;
  border:1px solid var(--line); border-radius:12px; background:var(--card); color:var(--text); }
input::placeholder { color:var(--muted); opacity:1; }
button { font:inherit; font-size:14px; font-weight:700; min-height:50px; padding:12px 24px;
  border:1px solid transparent; border-radius:12px; background:var(--text); color:var(--bg); cursor:pointer; }
button:hover { box-shadow:0 0 0 2px var(--gold); }
.search-help { color:var(--muted); font-size:13px; margin:8px 0 22px; }
#view { min-width:0; }
.hero { position:relative; margin:0 0 14px; padding:26px 28px; background:var(--card);
  border:1px solid var(--line); border-left:4px solid var(--gold); border-radius:16px; box-shadow:var(--shadow); }
.label { font-size:14px; line-height:1.55; color:var(--muted); }
.hero > .label:first-child { font-size:14px; font-weight:650; }
.height { font-size:clamp(38px,6.8vw,68px); font-weight:750; letter-spacing:-.045em;
  line-height:1.2; margin:8px 0 4px; font-variant-numeric:tabular-nums; overflow-wrap:anywhere; }
.grid { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:12px; }
.stat { display:flex; flex-direction:column; justify-content:space-between; gap:12px; min-height:112px;
  padding:18px 20px; background:var(--card); border:1px solid var(--line); border-radius:14px; }
.stat b { display:block; font-size:21px; font-weight:650; line-height:1.45;
  letter-spacing:-.02em; font-variant-numeric:tabular-nums; overflow-wrap:anywhere; }
h2 { font-size:20px; font-weight:700; letter-spacing:-.025em; line-height:1.35; margin:34px 0 14px; }
.scroll { overflow-x:auto; background:var(--card); border:1px solid var(--line);
  border-radius:14px; scrollbar-color:var(--muted) var(--card); }
table { width:100%; border-collapse:collapse; font-size:14px; font-variant-numeric:tabular-nums; }
th, td { text-align:left; padding:14px 18px; border-bottom:1px solid var(--line); white-space:nowrap; }
th { font-size:13px; letter-spacing:.04em; color:var(--muted); font-weight:700; background:var(--hover); }
tbody tr:hover { background:var(--hover); }
tr:last-child td { border-bottom:0; }
.mono { font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace; font-size:13px; letter-spacing:0; }
p.mono { overflow-wrap:anywhere; }
.muted { color:var(--muted); }
td.wrap { white-space:normal; min-width:19rem; }
td .rule { margin-top:4px; color:var(--muted); font-size:13px; line-height:1.5; }
p.note { margin:14px 2px 0; color:var(--muted); font-size:14px; max-width:78ch; }
dl { display:grid; grid-template-columns:minmax(120px,max-content) minmax(0,1fr);
  gap:12px 22px; margin:0; padding:22px 24px; background:var(--card); border:1px solid var(--line); border-radius:14px; }
dt { font-size:13px; color:var(--muted); }
dd { margin:0; overflow-wrap:anywhere; font-variant-numeric:tabular-nums; }
.msg { padding:20px 24px; background:var(--card); border:1px solid var(--line); border-radius:14px; }
footer { margin-top:32px; padding-top:20px; border-top:1px solid var(--line);
  font-size:13px; line-height:1.85; color:var(--muted); overflow-wrap:anywhere; }
noscript p { padding:16px; border:1px solid var(--line); border-radius:12px; }
@media (max-width:680px) {
  main { padding:16px 16px 36px; }
  header { gap:16px; padding:17px 18px; border-radius:16px; }
  .header-actions { justify-content:space-between; width:100%; gap:10px; }
  .intro { padding:30px 2px 22px; }
  .intro p:last-child { font-size:16px; }
  .hero { padding:22px 20px; }
  .grid { grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px; }
  .stat { min-height:112px; padding:15px; }
  .stat b { font-size:18px; }
  th, td { padding:12px 14px; }
  td.wrap { min-width:14rem; }
  dl { grid-template-columns:minmax(0,1fr); gap:5px; padding:20px; }
  dd:not(:last-child) { margin-bottom:13px; }
}
@media (max-width:420px) {
  form { flex-direction:column; }
  button { width:100%; }
  h1 #net { margin-left:0; }
}
</style>
</head>
<body>
<main>
  <header>
    <h1><a href="#/" translate="no"><img src="__LOGO__" alt="" width="42" height="42">REGAM Blockchain</a> <span id="net">Explorateur du réseau</span></h1>
    <nav class="header-actions" aria-label="Services REGAM">
      <a href="#/repartition">Répartition</a>
      <a id="pools" href="/pools" hidden>Pools</a>
      <a href="/portefeuille">Portefeuille</a>
      <span id="pill" class="pill bad">connexion…</span>
    </nav>
  </header>
  <section class="intro" aria-labelledby="explorer-intro">
    <p class="eyebrow">Blocs · Transactions · Adresses</p>
    <h2 id="explorer-intro">Explorez les blocs.<br>Suivez le réseau.</h2>
    <p>Consultez les données publiques de REGAM Blockchain, des derniers blocs aux validateurs. Retrouvez l’activité d’une adresse et les transactions qui lui sont associées.</p>
  </section>
  <label for="q" class="search-label">Rechercher dans la blockchain</label>
  <form id="search" role="search">
    <input id="q" placeholder="Numéro de bloc ou adresse RG…" aria-describedby="search-help" autocomplete="off" autocapitalize="off" spellcheck="false">
    <button type="submit">Rechercher</button>
  </form>
  <p id="search-help" class="search-help">Saisissez un numéro de bloc ou une adresse publique commençant par RG.</p>
  <noscript><p>Activez JavaScript pour consulter les données du réseau dans l’explorateur.</p></noscript>
  <div id="view" tabindex="-1"></div>
  <footer id="footer"></footer>
</main>
<script>
const $ = id => document.getElementById(id);
const UNIT = 1000000000n;   // 9 decimals
const KINDS = {1: 'Transfert', 2: 'Dépôt', 3: 'Retrait de dépôt', 4: 'Ticket de minage',
  5: 'Création de jeton', 6: 'Envoi de jeton', 7: 'Émission de jeton', 8: 'Destruction de jeton',
  9: 'Fermeture d\u2019émission', 10: 'Création de collection', 11: 'Nouvelle pièce',
  12: 'Don d\u2019une pièce', 13: 'Destruction d\u2019une pièce', 14: 'Fermeture de collection',
  15: 'Déploiement de contrat', 16: 'Appel de contrat', 17: 'Appel de contrat avec jetons',
  18: 'Appel de contrat avec une pièce'};
// Kinds that name a recipient, kinds whose amount counts REGAM, and the contract kinds:
// their amount is the REGAM sent to the contract, often none.
const TO_KINDS = [1, 6, 7, 11, 12, 16, 17, 18], REGAM_KINDS = [1, 2, 3], CONTRACT_KINDS = [15, 16, 17, 18];
// What a transaction moves, in words: REGAM, units of a token (its own decimals are
// on its record, not here), or a piece of a collection.
function moved(tx) {
  if (REGAM_KINDS.includes(tx.kind)) return rgcText(tx.amount);
  if (CONTRACT_KINDS.includes(tx.kind)) {
    // What goes in with the call. What the contract pays back is in its receipt.
    const parts = [];
    if (BigInt(tx.amount) > 0n) parts.push(rgcText(tx.amount));
    if (tx.joined_collection) parts.push('pièce n° ' + keep(String(tx.joined_piece)) + ' · collection ' + keep(short(tx.joined_collection, 6)));
    if (tx.joined_token) parts.push(keep(BigInt(tx.joined_amount).toLocaleString('fr-FR')) + ' unités · jeton ' + keep(short(tx.joined_token, 6)));
    return parts.join(' + ') || '—';
  }
  if (tx.token) return (tx.kind === 9 ? '' : keep(BigInt(tx.amount).toLocaleString('fr-FR')) + ' unités · ') + 'jeton ' + keep(short(tx.token, 6));
  if (tx.collection) return 'collection ' + keep(short(tx.collection, 6)) + (tx.piece ? ' · n° ' + keep(tx.piece) : '');
  return '—';
}
const KEEP = 10;
const blocks = new Map();
let status = null, lastStamp = 0, route = '', validators = null, validatorsAt = 0;

function amount(v, decimals) {
  const n = BigInt(v);
  let text = (n / UNIT).toLocaleString('fr-FR');
  const frac = (n % UNIT).toString().padStart(9, '0').slice(0, decimals ?? 9).replace(/0+$/, '');
  if (frac) text += ',' + frac;
  return text;
}
// What a browser's automatic translation must never rewrite: the names and symbols of
// tokens, the addresses, the identifiers, the amounts. keep() marks them where a text is
// composed; every text enters the page through put() or write() (regam/page_text.py,
// docs/TRADUCTION.md).
__KEEP_JS__
function rgcText(v, decimals) { return keep(amount(v, decimals) + ' RGC'); }   // an amount with its unit: one piece
function el(tag, text, cls) {
  const e = document.createElement(tag);
  put(e, text);
  if (cls) e.className = cls;
  return e;
}
function link(href, text, cls) { const a = el('a', text, cls); a.href = href; return a; }
function short(s, n) { return s.length > 2 * n + 1 ? s.slice(0, n) + '…' + s.slice(-n) : s; }
function addrLink(a) { return link('#/adresse/' + a, keep(short(a, 10)), 'mono'); }
function td(row, content, cls) {
  const c = el('td', null, cls);
  put(c, content);
  row.appendChild(c);
}
function table(heads) {
  const wrap = el('div', null, 'scroll'), t = el('table'), head = el('thead'), tr = el('tr');
  for (const h of heads) tr.appendChild(el('th', h));
  head.appendChild(tr); t.appendChild(head);
  const body = el('tbody'); t.appendChild(body); wrap.appendChild(t);
  return [wrap, body];
}
function facts(pairs) {
  const dl = el('dl');
  for (const [k, v] of pairs) {
    dl.appendChild(el('dt', k));
    const dd = el('dd');
    put(dd, v);
    dl.appendChild(dd);
  }
  return dl;
}
function setPill(text, ok) {
  write($('pill'), text);
  $('pill').className = ok ? 'pill' : 'pill bad';
}
async function getJSON(path) {
  const r = await fetch(path, {cache: 'no-store'});
  const body = await r.json().catch(() => null);
  if (!r.ok) throw new Error((body && body.error) || ('erreur ' + r.status));
  // An empty answer (204) is not the node's: a filter between the reader and the
  // node answered in its place. It is a failure, never an empty object.
  if (body === null || typeof body !== 'object') throw new Error('réponse vide');
  return body;
}
// Some ad and threat filters block an address by its shape: every address holding
// the word "block", or a letter followed by a number. The node answers the same
// block under three names; the page keeps the first one that gets through.
const BLOCK_PATHS = ['/h/', '/bloc/', '/block/'];
let blockPath = 0;
async function getBlock(h) {
  let last;
  for (let i = 0; i < BLOCK_PATHS.length; i++) {
    const k = (blockPath + i) % BLOCK_PATHS.length;
    try {
      const b = await getJSON(BLOCK_PATHS[k] + h);
      if (typeof b.height !== 'number') throw new Error('réponse vide');
      blockPath = k;
      return b;
    } catch (e) {
      last = e;
      if (/no such block/.test(e.message)) throw e;   // the node did answer
    }
  }
  throw last;
}

// ------------------------------------------------------------------ home page
function homeView() {
  const v = $('view'); v.textContent = '';
  const hero = el('section', null, 'hero');
  hero.append(el('div', 'Hauteur de la chaîne', 'label'), el('div', '—', 'height'),
              el('div', '\\u00a0', 'label'));
  hero.children[1].id = 'height'; hero.children[2].id = 'last';
  v.appendChild(hero);
  const grid = el('section', null, 'grid');
  for (const [id, label] of [['validators', 'Comité de validateurs'], ['peers', 'Nœuds connectés'],
      ['epoch', 'Époque'], ['tickets', 'Tickets de minage (époque)'],
      ['reward', 'Récompense par bloc (RGC)'], ['pool', 'Pool des mineurs (RGC)'],
      ['supply', 'RGC en circulation'], ['minted', 'RGC minés'], ['burned', 'RGC brûlés']]) {
    const s = el('div', null, 'stat');
    s.append(el('span', label, 'label'), el('b', '—'));
    s.lastChild.id = id;
    grid.appendChild(s);
  }
  v.appendChild(grid);
  v.appendChild(el('h2', 'Derniers blocs'));
  const [wrap, body] = table(['Bloc', 'Heure', 'Transactions', 'Tickets', 'Signatures', 'Tour', 'Hash']);
  body.id = 'blocks'; v.appendChild(wrap);
  v.appendChild(el('h2', 'Comité de validateurs'));
  const [vwrap, vbody] = table(['Adresse', 'Dépôt (RGC)', 'Voix']);
  vbody.id = 'committee'; v.appendChild(vwrap);
  drawHome();
}
function drawHome() {
  if (route !== '' || !status) return;
  const st = status;
  write($('height'), keep(st.height.toLocaleString('fr-FR')));
  write($('validators'), keep(st.validators) + ' · ' + keep(st.votes) + ' voix' +
    (st.excluded ? ' · ' + keep(st.excluded) + ' écarté' + (st.excluded > 1 ? 's' : '') : ''));
  write($('peers'), keep(st.peers));
  write($('epoch'), keep(st.epoch) + ' · bloc ' + keep(st.epoch_block + '/' + st.epoch_blocks));
  write($('tickets'), keep(st.tickets));
  write($('reward'), keep(amount(st.block_reward, 4)));
  write($('pool'), keep(amount(st.ticket_pool, 2)));
  write($('supply'), keep(amount(st.total_supply, 0)));
  write($('minted'), keep(amount(st.minted, 2)));
  write($('burned'), keep(amount(st.burned, 4)));
  const age = lastStamp ? Math.max(0, Math.round((Date.now() - lastStamp) / 1000)) : null;
  write($('last'), age === null ? '' : 'Dernier bloc il y a ' + age + ' s');
  const body = $('blocks'); body.textContent = '';
  for (const h of [...blocks.keys()].sort((a, b) => b - a).slice(0, KEEP)) {
    const b = blocks.get(h), row = el('tr');
    td(row, link('#/bloc/' + b.height, keep('#' + b.height.toLocaleString('fr-FR'))));
    td(row, keep(new Date(b.timestamp_ms).toLocaleTimeString('fr-FR')));
    td(row, keep(b.txs.length - b.tickets));
    td(row, keep(b.tickets));
    td(row, keep(b.signers.length));
    td(row, keep(b.commit_round));
    td(row, keep(b.hash.slice(0, 16) + '…'), 'mono muted');
    body.appendChild(row);
  }
  const vb = $('committee'); vb.textContent = '';
  for (const m of (validators ? validators.validators : [])) {
    const row = el('tr');
    td(row, addrLink(m.address)); td(row, keep(amount(m.deposit, 2))); td(row, keep(m.votes));
    vb.appendChild(row);
  }
}

// ------------------------------------------------------------------ block page
async function blockView(h) {
  const v = $('view'); v.textContent = '';
  v.appendChild(el('h2', 'Bloc ' + keep('#' + h.toLocaleString('fr-FR'))));
  let b;
  try { b = await getBlock(h); } catch (e) {
    v.appendChild(el('div', 'Bloc introuvable : ' + e.message, 'msg')); return;
  }
  if (route !== 'bloc/' + h) return;
  const nav = el('p');
  if (b.height > 1) nav.appendChild(link('#/bloc/' + (b.height - 1), '← bloc précédent'));
  if (status && b.height < status.height) {
    nav.append(' · ', link('#/bloc/' + (b.height + 1), 'bloc suivant →'));
  }
  v.appendChild(nav);
  v.appendChild(facts([
    ['Hauteur', keep(b.height.toLocaleString('fr-FR'))],
    ['Heure', keep(new Date(b.timestamp_ms).toLocaleString('fr-FR'))],
    ['Hash', el('span', keep(b.hash), 'mono')],
    ['Bloc parent', b.height > 1 ? link('#/bloc/' + (b.height - 1), keep(b.parent_hash), 'mono')
                                 : el('span', keep(b.parent_hash), 'mono')],
    ['Proposé par', addrLink(b.proposer)],
    ['Racine d\\u2019état', el('span', keep(b.state_root), 'mono')],
    ['Frais de base', rgcText(b.base_fee)],
    ['Tour de vote', keep(b.commit_round)],
    ['Signatures', keep(b.signers.length)],
  ]));
  v.appendChild(el('h2', 'Transactions (' + b.txs.length + ')'));
  if (!b.txs.length) v.appendChild(el('div', 'Aucune transaction dans ce bloc.', 'msg'));
  else {
    const [wrap, body] = table(['Type', 'De', 'Vers', 'Montant', 'Hash']);
    for (const tx of b.txs) {
      const row = el('tr');
      td(row, KINDS[tx.kind] || ('type ' + tx.kind));
      td(row, addrLink(tx.from));
      td(row, TO_KINDS.includes(tx.kind) ? addrLink(tx.to) : '—');
      td(row, moved(tx));
      td(row, keep(short(tx.hash, 8)), 'mono muted');
      body.appendChild(row);
    }
    v.appendChild(wrap);
  }
  v.appendChild(el('h2', 'Validateurs qui ont signé'));
  const [swrap, sbody] = table(['Adresse']);
  for (const s of b.signers) { const row = el('tr'); td(row, addrLink(s)); sbody.appendChild(row); }
  v.appendChild(swrap);
}

// ---------------------------------------------------------------- address page
async function addressView(addr) {
  const v = $('view'); v.textContent = '';
  v.appendChild(el('h2', 'Adresse'));
  v.appendChild(el('p', keep(addr), 'mono'));
  let a;
  try { a = await getJSON('/account/' + encodeURIComponent(addr)); } catch (e) {
    v.appendChild(el('div', 'Adresse invalide : ' + e.message, 'msg')); return;
  }
  if (route !== 'adresse/' + addr) return;
  const pairs = [
    ['Solde', rgcText(a.balance)],
    ['Disponible', rgcText(a.spendable)],
    ['Bloqué (déblocage progressif)', rgcText(a.locked)],
    ['Dépôt (mise en jeu)', rgcText(a.deposit)],
    ['Au comité', a.in_committee ? 'oui · ' + keep(a.votes) + ' voix' : 'non'],
    ['Ticket de minage cette époque', a.has_ticket ? 'oui' : 'non'],
    ['Transactions envoyées', keep(a.nonce)],
  ];
  for (const u of a.unbonding) {
    pairs.push(['Retrait en attente', rgcText(u.amount) + ', rendu au bloc ' +
                keep(Number(u.release_height).toLocaleString('fr-FR'))]);
  }
  if (a.excluded_until_epoch) pairs.push(['Écarté du comité', 'jusqu\\u2019à l\\u2019époque ' + a.excluded_until_epoch]);
  if (a.jailed) pairs.push(['Sanction', 'dépôt confisqué (double vote)']);
  v.appendChild(facts(pairs));
  let hist;
  try { hist = await getJSON('/history/' + encodeURIComponent(addr)); } catch (e) { return; }
  if (route !== 'adresse/' + addr) return;
  v.appendChild(el('h2', 'Dernières transactions'));
  if (!hist.txs.length) { v.appendChild(el('div', 'Aucune transaction.', 'msg')); return; }
  const [wrap, body] = table(['Bloc', 'Heure', 'Type', 'De', 'Vers', 'Montant']);
  for (const t of hist.txs) {
    const row = el('tr');
    td(row, link('#/bloc/' + t.height, keep('#' + t.height.toLocaleString('fr-FR'))));
    td(row, keep(new Date(t.timestamp_ms).toLocaleString('fr-FR')));
    td(row, KINDS[t.kind] || ('type ' + t.kind));
    td(row, t.from === addr ? 'cette adresse' : addrLink(t.from));
    td(row, !t.to ? '—' : t.to === addr ? 'cette adresse' : addrLink(t.to));
    td(row, moved(t));
    body.appendChild(row);
  }
  v.appendChild(wrap);
}

// ----------------------------------------------------------- distribution page
// Who received what in the genesis, what a schedule still freezes, what is left to
// mine (GET /distribution). The figures are those of one block, named on the page:
// the page does not follow the chain, the reader reloads it.
function heightText(h) { return keep('#' + Number(h).toLocaleString('fr-FR')); }
// When a height will be reached: the blocks left, at the block time of the chain.
// An estimate, said as one: a chain that slows down reaches it later.
function heightDate(h, d) {
  if (h <= d.height) return 'déjà atteint';
  const when = new Date(Date.now() + (h - d.height) * d.block_time_ms);
  return 'vers ' + keep(when.toLocaleDateString('fr-FR', {month: 'long', year: 'numeric'}));
}
function vestingText(v, d) {
  if (!v) return 'Aucun blocage';
  const end = 'jusqu’au bloc ' + heightText(v.end) + ' (' + heightDate(v.end, d) + ')';
  if (!v.cliff) return 'Libéré peu à peu depuis le premier bloc, ' + end;
  return 'Tout est bloqué jusqu’au bloc ' + heightText(v.cliff) + ' (' + heightDate(v.cliff, d) +
    '), puis libéré peu à peu ' + end;
}
async function distributionView() {
  const v = $('view'); v.textContent = '';
  v.appendChild(el('h2', 'Répartition des RGC'));
  let d;
  try { d = await getJSON('/distribution'); } catch (e) {
    v.appendChild(el('div', 'Répartition indisponible : ' + e.message, 'msg')); return;
  }
  if (route !== 'repartition') return;
  const live = x => x === null ? '—' : keep(amount(x, 2));
  v.appendChild(el('p', 'Il n’existera jamais plus de ' + rgcText(d.max_supply, 0) + '. ' +
    rgcText(d.genesis_total, 0) + ' ont été créés au premier bloc, la genèse, et répartis entre ' +
    'les fonds ci-dessous. Les ' + rgcText(d.mining_reserve, 0) + ' restants ne peuvent être ' +
    'créés que par le minage, bloc après bloc.', 'note'));
  const grid = el('section', null, 'grid');
  grid.style.marginTop = '18px';
  for (const [id, label, value] of [['d-max', 'Maximum possible (RGC)', d.max_supply],
      ['d-genesis', 'Créés à la genèse (RGC)', d.genesis_total],
      ['d-locked', 'Encore bloqués par un calendrier (RGC)', d.locked],
      ['d-reserve', 'Réservés au minage (RGC)', d.mining_reserve],
      ['d-minted', 'Déjà minés (RGC)', d.minted], ['d-left', 'Reste à miner (RGC)', d.to_mine]]) {
    const s = el('div', null, 'stat');
    s.append(el('span', label, 'label'), el('b', keep(amount(value, 0))));
    s.lastChild.id = id;
    grid.appendChild(s);
  }
  v.appendChild(grid);
  v.appendChild(el('p', 'Chiffres lus au bloc ' + heightText(d.height) + '. Rechargez la page pour les mettre à jour.', 'note'));

  v.appendChild(el('h2', 'Fonds de la genèse'));
  const [wrap, body] = table(['Fonds et déblocage', 'Adresse', 'À la genèse (RGC)', 'Solde actuel (RGC)',
                              'Bloqué (RGC)', 'Disponible (RGC)']);
  body.id = 'funds';
  for (const f of d.funds) {
    // The name the genesis gives the fund, and under it its unlocking schedule in blocks.
    const row = el('tr'), name = el('td', null, 'wrap');
    name.append(el('div', f.label ? f.label.charAt(0).toUpperCase() + f.label.slice(1) : 'Sans nom'),
                el('div', vestingText(f.vesting, d), 'rule'));
    row.appendChild(name);
    td(row, addrLink(f.address));
    td(row, keep(amount(f.genesis_amount, 2)));
    td(row, live(f.balance)); td(row, live(f.locked)); td(row, live(f.spendable));
    body.appendChild(row);
  }
  v.appendChild(wrap);
  v.appendChild(el('p', '« Bloqué » : la chaîne refuse toute dépense de cette part, quelle que soit ' +
    'la clé qui signe. Les dates sont une estimation, au rythme prévu des blocs. Le détail de ' +
    'chaque fonds et ses transactions se lisent en ouvrant son adresse.', 'note'));

  v.appendChild(el('h2', 'Premiers validateurs'));
  const [vwrap, vbody] = table(['Adresse', 'Dépôt à la genèse (RGC)', 'Dépôt actuel (RGC)']);
  vbody.id = 'genesis-validators';
  for (const m of d.validators) {
    const row = el('tr');
    td(row, addrLink(m.address)); td(row, keep(amount(m.genesis_deposit, 2))); td(row, live(m.deposit));
    vbody.appendChild(row);
  }
  v.appendChild(vwrap);
  v.appendChild(el('p', 'Leurs dépôts font partie des RGC créés à la genèse.', 'note'));
}

// --------------------------------------------------------------------- routing
function show() {
  route = location.hash.replace(/^#\\/?/, '');
  let m;
  if ((m = route.match(/^bloc\\/(\\d+)$/))) blockView(Number(m[1]));
  else if ((m = route.match(/^adresse\\/(RG[0-9a-fA-F]+)$/))) addressView(m[1]);
  else if (route === 'repartition') distributionView();
  else { route = ''; homeView(); }
  window.scrollTo(0, 0);
}
$('search').addEventListener('submit', ev => {
  ev.preventDefault();
  const q = $('q').value.trim().replace(/\\s+/g, '').replace(/^#/, '');
  if (/^\\d+$/.test(q)) location.hash = '#/bloc/' + Number(q);
  else if (/^RG[0-9a-fA-F]+$/.test(q)) location.hash = '#/adresse/' + q;
  else { $('q').value = ''; $('q').placeholder = 'Tape un numéro de bloc ou une adresse RG…'; }
});
window.addEventListener('hashchange', show);

async function tick() {
  try {
    status = await getJSON('/status');
    write($('net'), '— Explorateur · réseau ' + keep(status.chain_id));
    $('pools').hidden = !status.contracts;      // pools need contracts: no link where there are none
    write($('footer'), 'Réseau ' + keep(status.chain_id) + ' · shard ' + (status.shard + 1) +
      ' sur ' + status.shards + ' · genèse ' + keep(status.genesis_hash));
    const wanted = [];
    for (let h = status.height; h > Math.max(0, status.height - KEEP); h--) if (!blocks.has(h)) wanted.push(h);
    // A block that fails to load is fetched again at the next second.
    const fresh = await Promise.all(wanted.map(h => getBlock(h).catch(() => null)));
    for (const b of fresh) if (b) blocks.set(b.height, b);
    for (const h of [...blocks.keys()]) if (h <= status.height - KEEP) blocks.delete(h);
    const top = blocks.get(status.height);
    if (top) lastStamp = top.timestamp_ms;
    if (Date.now() - validatorsAt > 30000) {
      validatorsAt = Date.now();
      validators = await getJSON('/validators').catch(() => validators);
    }
    const age = lastStamp ? Math.max(0, Math.round((Date.now() - lastStamp) / 1000)) : null;
    if (status.height > 0 && blocks.size === 0) setPill('blocs arrêtés par un filtre du navigateur', false);
    else if (age !== null && age > 15) setPill('aucun nouveau bloc', false);
    else setPill('en marche', true);
    drawHome();
  } catch (e) {
    setPill('nœud injoignable', false);
  }
}
show();
tick();
setInterval(tick, 1000);
</script>
</body>
</html>
""".replace("__LOGO__", LOGO_DATA_URI).replace("__KEEP_JS__", KEEP_JS.strip())\
    .replace("__ICON__", escape(_PUBLIC_ICON or LOGO_DATA_URI, quote=True))\
    .replace("__PUBLIC_METADATA__", _public_metadata())
