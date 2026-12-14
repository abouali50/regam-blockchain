"""The page of a pool with a lock, served by a node at GET /pools. Self-contained: no
external file, no key, nothing to sign. It only reads.

What it shows comes from the node: GET /pool/list for the list of the pools, and
GET /pool/<address> for the sheet of one (regam/pools.py). It is written into the page as
text, never as HTML: the name of a token is chosen by whoever created it. The page is
chosen by the part after "#": nothing for the list, #/<RG...> for a sheet.

Buying and selling are not done here: the sheet only writes a link to the wallet page
(/portefeuille), which holds the key, checks the pool again and asks before it signs.

One colour has one meaning here: gold is what is under lock (the time left on the lock,
the tokens held by the pool). Nothing else is gold.
Author: Aziz Mernissi.
"""

from .logo import LOGO_DATA_URI
from .page_text import KEEP_JS

# Same care as for the wallet page: scripts and styles of the page itself only, requests
# to this node only, no framing by another site.
POOL_HEADERS = (
    "Content-Security-Policy: default-src 'none'; script-src 'unsafe-inline'; "
    "style-src 'unsafe-inline'; connect-src 'self'; img-src data:; base-uri 'none'; "
    "form-action 'none'; frame-ancestors 'none'\r\n"
    "X-Frame-Options: DENY\r\nReferrer-Policy: no-referrer\r\nCache-Control: no-store\r\n"
)

POOL_PAGE = r"""<!doctype html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Pools REGAM : le cadenas avant d’acheter</title>
<link rel="icon" href="__LOGO__">
<style>
:root { --bg:#f6f3fa; --panel:#ffffff; --ink:#1b1526; --muted:#655c77; --line:#dcd5e8;
        --violet:#5a2bc2; --violet-soft:#e9e1fa; --gold:#a97700; --gold-fill:#d9a514; --gold-soft:#f6ebc6;
        --ok:#0a7450; --ok-soft:#dff3ea; --warn:#8f5500; --warn-soft:#fbecd0;
        --danger:#b3261e; --danger-soft:#fbe3e1; --info:#4a4460; --info-soft:#ebe7f2; }
@media (prefers-color-scheme: dark) {
  :root { --bg:#120e1a; --panel:#1b1528; --ink:#efeaf8; --muted:#a79dbb; --line:#2f2645;
          --violet:#b094ff; --violet-soft:#2a2046; --gold:#f0c04a; --gold-fill:#e3b341; --gold-soft:#3b2f10;
          --ok:#58d6a6; --ok-soft:#10301f; --warn:#f3b95a; --warn-soft:#3a2a0c;
          --danger:#ff958b; --danger-soft:#3c1513; --info:#c3bbd6; --info-soft:#261f38; } }
* { box-sizing:border-box; }
[hidden] { display:none !important; }
html { -webkit-text-size-adjust:100%; }
body { margin:0; background:var(--bg); color:var(--ink);
       font:17px/1.5 "Avenir Next",Avenir,"Segoe UI Variable Text","Segoe UI",system-ui,sans-serif; }
a { color:var(--violet); }
a:focus-visible, button:focus-visible, input:focus-visible { outline:3px solid var(--violet); outline-offset:2px; }
.top { display:flex; align-items:center; justify-content:space-between; gap:12px; flex-wrap:wrap;
       max-width:760px; margin:0 auto; padding:18px 20px 0; }
.brand { display:flex; align-items:center; gap:10px; color:var(--ink); text-decoration:none;
         font-weight:600; font-size:18px; }
.brand img { width:34px; height:34px; border-radius:50%; }
.top nav { display:flex; gap:18px; font-size:15px; }
main { max-width:760px; margin:0 auto; padding:18px 20px 40px; }
h1 { font-size:34px; line-height:1.15; margin:0; font-weight:700; letter-spacing:-.01em; overflow-wrap:anywhere; }
h2 { font-size:22px; line-height:1.25; margin:0 0 12px; font-weight:650; }
p { margin:0 0 10px; max-width:62ch; }
.muted { color:var(--muted); }
.small { font-size:15px; }
.mono { font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace; font-size:14px; overflow-wrap:anywhere; }

#find label { display:block; font-size:15px; color:var(--muted); margin-bottom:6px; }
.row { display:flex; gap:8px; }
input { flex:1; min-width:0; font:inherit; font-size:16px; padding:11px 14px; border-radius:10px;
        border:1px solid var(--line); background:var(--panel); color:var(--ink); }
button { font:inherit; font-size:16px; font-weight:600; padding:11px 18px; border-radius:10px; border:0;
         background:var(--violet); color:var(--bg); cursor:pointer; white-space:nowrap; }
button.quiet { background:transparent; color:var(--violet); border:1px solid var(--line);
               font-weight:500; font-size:14px; padding:5px 12px; }

section { margin-top:36px; }
.who { margin-top:28px; }
.who .name { display:block; font-size:19px; font-weight:400; color:var(--muted); letter-spacing:0; margin-top:2px; }
.seal { display:inline-block; margin:12px 0 8px; padding:5px 12px; border-radius:999px; font-size:15px; font-weight:600;
        background:var(--ok-soft); color:var(--ok); }
.addr { display:flex; align-items:center; gap:10px; flex-wrap:wrap; color:var(--muted); }

/* The lock: the one framed thing on the page. */
.lock { background:var(--panel); border:1px solid var(--line); border-radius:16px; padding:24px 24px 20px; }
.lock h2 { font-size:28px; }
.lock.over h2, .lock.shut h2 { color:var(--danger); }
.time { position:relative; margin:46px 0 16px; }
.bar { display:flex; height:20px; border-radius:10px; overflow:hidden; background:var(--line); }
.bar i { display:block; height:100%; }
.bar .gone { background:repeating-linear-gradient(135deg, var(--violet-soft) 0 6px, var(--line) 6px 12px); }
.bar .kept { background:var(--gold-fill); }
.bar.empty { background:transparent; border:2px dashed var(--line); }
.now { position:absolute; top:-32px; font-size:14px; font-weight:600; white-space:nowrap; }
.tick { position:absolute; top:-8px; width:2px; height:36px; margin-left:-1px; border-radius:1px; background:var(--ink); }
/* The bar leads to a padlock: closed and gold while the lock holds, open once it is over. */
.padlock { position:absolute; right:-6px; top:50%; transform:translateY(-50%); width:42px; height:42px;
           border-radius:50%; display:grid; place-items:center; background:var(--panel);
           border:3px solid var(--gold-fill); color:var(--gold); }
.padlock svg { width:20px; height:20px; }
.over .padlock { border-color:var(--danger); color:var(--danger); }
.ends { display:flex; justify-content:space-between; gap:16px; font-size:14px; color:var(--muted); }
.ends span:last-child { text-align:right; }
.lock p { margin:14px 0 0; }

/* Signals: a list of facts, each with its mark. Shape and word carry the level, not colour alone. */
.verdict { font-weight:600; }
.signals ul { list-style:none; margin:14px 0 0; padding:0; border-top:1px solid var(--line); }
.signals li { display:flex; gap:14px; padding:14px 0; border-bottom:1px solid var(--line); }
.mark { flex:none; width:28px; height:28px; border-radius:50%; display:grid; place-items:center;
        font-size:15px; font-weight:700; margin-top:1px; }
.ok .mark { background:var(--ok-soft); color:var(--ok); }
.warn .mark { background:var(--warn-soft); color:var(--warn); border-radius:7px; }
.danger .mark { background:var(--danger-soft); color:var(--danger); border-radius:3px; }
.info .mark { background:var(--info-soft); color:var(--info); }
.signals strong { display:block; font-weight:650; }
.warn strong { color:var(--warn); } .danger strong { color:var(--danger); }
.signals li p { margin:2px 0 0; font-size:15px; color:var(--muted); }

dl { display:grid; grid-template-columns:230px 1fr; gap:10px 22px; margin:0; }
dt { color:var(--muted); font-size:15px; padding-top:2px; }
dd { margin:0; overflow-wrap:anywhere; font-variant-numeric:tabular-nums; }
dd b { font-weight:650; }
dd .with { display:inline-flex; align-items:center; gap:10px; flex-wrap:wrap; }

.calc { margin-top:20px; padding-top:18px; border-top:1px solid var(--line); display:grid; gap:14px; }
.calc label { display:block; font-size:15px; color:var(--muted); margin-bottom:6px; }
.calc .row { align-items:center; }
.calc input { max-width:220px; }
.calc output { font-variant-numeric:tabular-nums; font-weight:600; flex:1; }
.calc output.muted { font-weight:400; }
/* The weight of a trade in the pool: said under its quote, only when it matters. */
.weight { display:flex; gap:10px; align-items:flex-start; margin:10px 0 0; padding:10px 12px; border-radius:10px;
          font-size:15px; max-width:620px; }
.weight .mark { width:22px; height:22px; font-size:13px; margin-top:1px; }
.weight.warn { background:var(--warn-soft); color:var(--warn); }
.weight.danger { background:var(--danger-soft); color:var(--danger); }
.weight.warn .mark, .weight.danger .mark { background:transparent; border:1.5px solid currentColor; }
.go { display:inline-block; padding:11px 20px; border-radius:10px; background:var(--violet); color:var(--bg);
      font-weight:600; font-size:16px; text-decoration:none; white-space:nowrap; }

.share { display:flex; height:16px; border-radius:8px; overflow:hidden; background:var(--line); margin:6px 0 12px; }
.share i { display:block; height:100%; min-width:2px; }
.share .pool { background:var(--gold-fill); } .share .makers { background:var(--violet); }
.legend { list-style:none; margin:0 0 18px; padding:0; display:grid; gap:4px; font-size:15px; }
.legend li { display:flex; align-items:baseline; gap:10px; font-variant-numeric:tabular-nums; }
.dot { flex:none; width:12px; height:12px; border-radius:3px; background:var(--line); transform:translateY(1px); }
.dot.pool { background:var(--gold-fill); } .dot.makers { background:var(--violet); }

.alert { background:var(--danger-soft); color:var(--danger); border-radius:16px; padding:22px 24px; }
.alert h1 { font-size:28px; } .alert p { color:var(--ink); margin-top:10px; }
.note { background:var(--info-soft); border-radius:16px; padding:20px 24px; }
.limits { margin-top:36px; padding-top:16px; border-top:1px solid var(--line); font-size:15px; color:var(--muted); }
.limits p { margin:0; }
.intro h1 { margin-top:26px; } .intro p { margin-top:12px; }
.intro ul { margin:10px 0 0; padding-left:20px; max-width:62ch; } .intro li { margin-bottom:6px; }
.intro .list { max-width:none; padding:0; margin-top:14px; } .intro .list li { margin:0; }

/* The list of pools: one line each, the whole line leads to the sheet. */
.list { list-style:none; border-top:1px solid var(--line); }
.item { display:grid; grid-template-columns:minmax(0,1fr) minmax(0,1.7fr) minmax(0,.8fr) minmax(0,1.25fr);
        gap:6px 20px; align-items:center; padding:14px 10px; margin:0 -10px; border-radius:10px;
        color:var(--ink); text-decoration:none; }
.list li { border-bottom:1px solid var(--line); }
.item:hover { background:var(--panel); }
.item b { font-size:19px; font-weight:700; display:block; overflow-wrap:anywhere; }
.item .sub { display:block; font-size:14px; color:var(--muted); overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.item .when { display:block; font-size:15px; margin-top:6px; }
.mini { display:block; height:8px; border-radius:4px; overflow:hidden; background:var(--line); }
.mini i { display:block; height:100%; min-width:4px; border-radius:4px; background:var(--gold-fill); }
.mini.empty { background:transparent; border:1px dashed var(--muted); }
.item .liq { font-variant-numeric:tabular-nums; }
.item .chk { display:flex; align-items:center; gap:8px; font-size:15px; }
.item .chk .mark { width:24px; height:24px; font-size:13px; margin:0; }
.item.danger .when.bad, .item.danger .chk { color:var(--danger); }
.item.warn .chk { color:var(--warn); }
/* The whole line leads to the sheet, and a button says so: under a finger nothing shows
   that a line can be touched. On a wide screen it sits under the verdict, in its column. */
.item > span:nth-child(-n+3) { grid-row:1 / span 2; }
.item .chk { grid-column:4; grid-row:1; }
.item .see { grid-column:4; grid-row:2; justify-self:start; padding:6px 12px; border-radius:9px;
             background:var(--violet-soft); color:var(--violet); font-size:14px; font-weight:600; white-space:nowrap; }
.item:hover .see, .item:focus-visible .see { background:var(--violet); color:var(--bg); }
.more { margin-top:16px; }
.count { font-size:15px; color:var(--muted); margin:0; }
@media (max-width:560px) {
  body { font-size:16px; } h1 { font-size:28px; } .lock { padding:20px 16px 16px; } .lock h2 { font-size:22px; }
  dl { grid-template-columns:1fr; gap:2px 0; } dd { margin-bottom:10px; } .row { flex-wrap:wrap; }
  .item { grid-template-columns:1fr 1fr; }
  .item > span:nth-child(-n+3), .item .chk { grid-row:auto; grid-column:auto; }
  .item .see { grid-column:1 / -1; grid-row:auto; justify-self:stretch; text-align:center; margin-top:8px;
               padding:12px 14px; border-radius:10px; font-size:16px; }
}
</style>
</head>
<body>
<header class="top">
  <a class="brand" href="#/"><img src="__LOGO__" alt="">Pools REGAM</a>
  <nav><a href="/">Explorateur</a><a href="/portefeuille">Portefeuille</a></nav>
</header>
<main>
  <form id="find">
    <label for="q">Adresse d’un pool</label>
    <div class="row">
      <input id="q" placeholder="RG…" autocomplete="off" spellcheck="false" autocapitalize="off">
      <button type="submit">Voir la fiche</button>
    </div>
  </form>
  <div id="view" aria-live="polite"></div>
</main>
<script>
"use strict";
const UNIT = 1000000000n, DAY = 86400000, HOUR = 3600000, REFRESH = 20000;
const $ = id => document.getElementById(id);
const LIST_REFRESH = 30000, YEAR = 365 * 86400000;
let shown = '', timer = null, calc = null, last = null;

// What a browser's automatic translation must never rewrite: the names and symbols of
// tokens, the addresses, the identifiers, the amounts. keep() marks them where a text is
// composed; every text enters the page through put() or write() (regam/page_text.py,
// docs/TRADUCTION.md).
__KEEP_JS__
// Everything goes into the page as text: `el` never reads HTML.
function el(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === 'on') for (const [ev, f] of Object.entries(v)) e.addEventListener(ev, f);
    else if (k === 'class') e.className = v; else e.setAttribute(k, typeof v === 'string' ? plain(v) : v);
  }
  put(e, ...kids);
  return e;
}
async function api(path) {
  const r = await fetch(path, {cache: 'no-store'});
  const data = await r.json().catch(() => ({}));
  if (!r.ok) { const e = new Error(data.error || ('erreur ' + r.status)); e.status = r.status; throw e; }
  return data;
}
// A name chosen by a stranger: no control character, no character that reverses the
// reading direction, and never longer than a line.
function clean(text, most) {
  const t = String(text).replace(/[\u0000-\u001f\u007f-\u009f\u00ad\u061c\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]/g, '').trim();
  return t.length > most ? t.slice(0, most) + '…' : t;
}
function whole(v) { return BigInt(v).toLocaleString('fr-FR'); }
function fixed(v, decimals) {              // units -> "1 234,5"
  const n = BigInt(v), base = 10n ** BigInt(decimals);
  const frac = decimals ? (n % base).toString().padStart(decimals, '0').replace(/0+$/, '') : '';
  return (n / base).toLocaleString('fr-FR') + (frac ? ',' + frac : '');
}
const rgc = v => keep(fixed(v, 9) + ' RGC');   // an amount with its unit: one piece, never translated
function rgcShort(v) {                     // for a list: two decimals are enough, cut, never rounded up
  const n = BigInt(v), cents = (n % UNIT) / 10000000n;
  return (n / UNIT).toLocaleString('fr-FR') + (cents ? ',' + cents.toString().padStart(2, '0').replace(/0$/, '') : '') + ' RGC';
}
function ratio(num, den, digits) {         // num / den as "0,00005", `digits` significant digits
  if (den <= 0n) return null;
  const SCALE = 30, s = (num * 10n ** BigInt(SCALE) / den).toString().padStart(SCALE + 1, '0');
  const int = s.slice(0, -SCALE), frac = s.slice(-SCALE);
  let size;
  if (int !== '0') size = Math.max(digits - int.length, 0);
  else { const first = frac.search(/[1-9]/); if (first < 0) return '0'; size = first + digits; }
  const f = frac.slice(0, size).replace(/0+$/, '');
  return BigInt(int).toLocaleString('fr-FR') + (f ? ',' + f : '');
}
function parseDec(text, decimals) {        // "1,5" -> units, or null
  const t = text.trim().replace(/[\s\u00a0\u202f]/g, '').replace(',', '.');
  if (!/^\d+(\.\d+)?$/.test(t)) return null;
  const [i, f = ''] = t.split('.');
  if (f.length > decimals) return null;
  return BigInt(i) * 10n ** BigInt(decimals) + BigInt(f.padEnd(decimals, '0') || '0');
}
function span(ms) {                        // a duration, in the largest useful unit
  const d = Math.floor(ms / DAY), h = Math.floor(ms / HOUR), m = Math.max(Math.floor(ms / 60000), 1);
  if (d >= 2) return d.toLocaleString('fr-FR') + ' jours';
  if (h >= 2) return h + ' heures';
  return m + (m > 1 ? ' minutes' : ' minute');
}
const day = ms => new Date(ms).toLocaleDateString('fr-FR', {day: 'numeric', month: 'long', year: 'numeric'});
const hour = ms => new Date(ms).toLocaleTimeString('fr-FR', {hour: '2-digit', minute: '2-digit'});
const moment = ms => day(ms) + ' à ' + hour(ms);
const percent = bp => (bp / 100).toLocaleString('fr-FR', {maximumFractionDigits: 2}) + ' %';
const short = a => a.slice(0, 10) + '…' + a.slice(-6);
async function copyText(text) {         // the clipboard of a page served over plain http is closed
  if (navigator.clipboard && window.isSecureContext) return navigator.clipboard.writeText(text);
  const t = el('textarea', {style: 'position:fixed;top:0;opacity:0'});
  t.value = text; document.body.append(t); t.select();
  const done = document.execCommand('copy'); t.remove();
  if (!done) throw new Error('copie refusée');
}
function copyButton(text) {
  const b = el('button', {class: 'quiet', type: 'button', on: {click: async () => {
    try { await copyText(text); write(b, 'Copié'); }
    catch (e) { write(b, 'Copie impossible ici'); }
  }}}, 'Copier');
  return b;
}
function padlock(open) {
  const NS = 'http://www.w3.org/2000/svg', svg = document.createElementNS(NS, 'svg');
  const shape = (tag, attrs) => { const n = document.createElementNS(NS, tag); for (const k in attrs) n.setAttribute(k, attrs[k]); svg.append(n); };
  svg.setAttribute('viewBox', '0 0 24 24'); svg.setAttribute('aria-hidden', 'true');
  shape('path', {d: open ? 'M8 11V7a4 4 0 0 1 7.6-1.8' : 'M8 11V7a4 4 0 0 1 8 0v4', fill: 'none',
                 stroke: 'currentColor', 'stroke-width': '2.4', 'stroke-linecap': 'round'});
  shape('rect', {x: '5', y: '11', width: '14', height: '10', rx: '2.5', fill: 'currentColor'});
  return el('span', {class: 'padlock'}, svg);
}
function address(a) { return el('a', {class: 'mono', href: '/#/adresse/' + a, title: a, translate: 'no'}, short(a)); }
function rows(pairs) {
  const dl = el('dl');
  for (const [k, v] of pairs) if (v !== null) dl.append(el('dt', {}, k), el('dd', {}, v));
  return dl;
}

// ------------------------------------------------------------------ the sheet
function symbolOf(s) { return s.token.known ? keep(s.token.symbol) : 'jetons'; }
function units(s, v) { return s.token.known ? fixed(v, s.token.decimals) : whole(v); }
// A number of tokens with their symbol, as one piece a translator leaves alone.
function tokensOf(s, v) { return s.token.known ? keep(units(s, v) + ' ' + s.token.symbol) : keep(units(s, v)) + ' jetons'; }

function whoPart(s) {
  const t = s.token;
  return el('section', {class: 'who'},
    el('h1', {}, t.known ? keep(t.symbol) : 'Jeton inconnu',
       t.known ? el('span', {class: 'name'}, keep(clean(t.name, 80))) : ''),
    el('p', {class: 'seal'}, '✓ Contrat reconnu : ' + keep(s.version)),
    el('p', {class: 'addr small'}, 'Pool ', el('span', {class: 'mono', title: s.address, translate: 'no'}, short(s.address)),
       copyButton(s.address)));
}

function lockPart(s) {
  const L = s.lock, box = el('section', {class: 'lock'});
  if (s.state === 'created') {
    box.append(el('h2', {}, 'Ce pool n’est pas encore ouvert'),
               el('div', {class: 'time'}, el('div', {class: 'bar empty'})),
               el('p', {}, 'Son créateur n’y a pas encore déposé de liquidité. La fin de cadenas annoncée : le ' + moment(L.until_ms) + '.'));
    return box;
  }
  if (s.state === 'closed') {
    box.classList.add('shut');
    box.append(el('h2', {}, 'Ce pool est fermé'),
               el('p', {}, 'Sa liquidité a été retirée après la fin du cadenas, le ' + day(L.until_ms) + '. On ne peut plus y acheter ni y vendre.'));
    return box;
  }
  const total = Math.max(L.total_ms, 1), gone = Math.min(Math.max(total - L.remaining_ms, 0), total);
  const at = gone / total * 100;
  const time = el('div', {class: 'time'});
  // The tick stands exactly where today is; its word stays inside the frame.
  const now = el('span', {class: 'now'}, 'Aujourd’hui'), tick = el('i', {class: 'tick'});
  tick.style.left = at + '%';
  if (at < 9) now.style.left = '0';
  else if (at > 91) now.style.right = '0';
  else { now.style.left = at + '%'; now.style.transform = 'translateX(-50%)'; }
  const bar = el('div', {class: 'bar', role: 'img',
                         'aria-label': L.locked ? 'Cadenas : ' + Math.round(100 - at) + ' % de la durée reste à courir' : 'Cadenas terminé'},
                 el('i', {class: 'gone'}), el('i', {class: 'kept'}));
  bar.firstChild.style.width = at + '%';
  bar.lastChild.style.width = (100 - at) + '%';
  time.append(now, bar, tick, padlock(!L.locked));
  const ends = el('div', {class: 'ends'}, el('span', {}, 'Ouvert le ' + day(L.opened_ms)),
                  el('span', {}, 'Fin du cadenas le ' + day(L.until_ms)));
  if (L.locked) {
    box.append(el('h2', {}, 'La liquidité est sous cadenas encore ' + span(L.remaining_ms)), time, ends,
               el('p', {}, 'Le créateur du pool ne peut rien retirer avant le ' + moment(L.until_ms) +
                           '. Il peut repousser cette date, jamais l’avancer.'));
  } else {
    box.classList.add('over');
    box.append(el('h2', {}, 'Le cadenas est terminé'), time, ends,
               el('p', {}, 'Depuis le ' + moment(L.until_ms) + ', le créateur du pool peut retirer toute la liquidité à tout moment. ' +
                           'Les achats sont fermés. La vente reste possible tant que le pool n’est pas fermé.'));
  }
  return box;
}

const MARKS = {ok: '✓', warn: '!', danger: '✕', info: 'i'};
function signalText(s, g) {
  const sym = symbolOf(s), until = s.lock ? moment(s.lock.until_ms) : '';
  switch (g.code) {
    case 'lock': return g.level === 'ok'
      ? ['Cadenas : encore ' + span(g.remaining_ms), 'La liquidité ne peut pas être retirée avant le ' + until + '.']
      : [(g.level === 'danger' ? 'Cadenas presque fini : il reste ' : 'Cadenas court : il reste ') + span(g.remaining_ms),
         'Après le ' + until + ', le créateur du pool pourra retirer toute la liquidité.'];
    case 'lock_over': return ['Le cadenas est terminé', 'Le créateur du pool peut retirer toute la liquidité à tout moment.'];
    case 'not_open': return ['Pool pas encore ouvert', 'Rien ne peut y être acheté pour l’instant.'];
    case 'closed': return ['Pool fermé', 'Sa liquidité a été retirée.'];
    case 'token_fixed': return ['Quantité de jetons fixe pour toujours', 'Personne ne peut créer de nouveaux ' + sym + ', pas même leur créateur.'];
    case 'token_open': return ['Le créateur du jeton peut en créer d’autres', 'Ce jeton est « ouvert » : de nouveaux ' + sym + ' peuvent être émis, et chacun vaudrait alors moins.'];
    case 'symbol_like_coin': return ['Ce jeton porte le nom de la monnaie de la chaîne', 'Ce n’est pas le RGC : c’est un jeton créé par quelqu’un, qui a choisi ce nom.'];
    case 'unknown_token': return ['Jeton inconnu', 'Ce pool a été créé pour un jeton qui n’existe pas sur ce réseau.'];
    case 'creator_share': {
      const who = s.holders.length > 1 ? 'Le créateur du pool et celui du jeton gardent ' : 'Le créateur garde ';
      return [who + percent(g.share_bp) + ' des jetons',
              g.level === 'info' ? 'Le pool n’est pas encore ouvert : rien n’y a encore été déposé.'
              : g.share_bp === 0 ? 'Il ne lui reste rien à vendre au pool.'
              : 'Ces jetons ne sont pas sous cadenas. Vendus au pool, ils feraient baisser le prix.'];
    }
    case 'backed': return ['Le pool détient bien ce qu’il annonce',
                           'Vérifié sur la chaîne : ' + rgc(s.held.rgc) + ' et ' + tokensOf(s, s.held.token) + '.'];
    case 'not_backed': return ['Le pool ne détient pas ce qu’il annonce', 'Ce que dit le contrat ne correspond pas à ce que la chaîne lui connaît. N’achète pas.'];
    default: return [g.code, ''];
  }
}
function signalsPart(s) {
  const count = level => s.signals.filter(g => g.level === level).length;
  const alerts = count('danger'), cautions = count('warn');
  const verdict = alerts ? (alerts > 1 ? alerts + ' alertes' : 'Une alerte') + (cautions ? ' et ' + (cautions > 1 ? cautions + ' points à regarder' : 'un point à regarder') : '') + ' avant d’acheter.'
    : cautions ? (cautions > 1 ? cautions + ' points à regarder' : 'Un point à regarder') + ' avant d’acheter.'
    : 'Aucune alerte parmi ces vérifications.';
  const list = el('ul');
  for (const g of s.signals) {
    const [title, why] = signalText(s, g);
    list.append(el('li', {class: g.level, 'data-code': g.code},
      el('span', {class: 'mark', 'aria-hidden': 'true'}, MARKS[g.level] || 'i'),
      el('div', {}, el('strong', {}, title), why ? el('p', {}, why) : '')));
  }
  return el('section', {class: 'signals'}, el('h2', {}, 'Ce que la chaîne permet de vérifier'),
            el('p', {class: 'verdict', id: 'verdict'}, verdict), list);
}

function pricePart(s) {
  const t = s.token, sym = symbolOf(s);
  const R = BigInt(s.reserves.rgc), T = BigInt(s.reserves.token), dec = t.known ? t.decimals : 0;
  const price = s.state === 'open' && T > 0n ? ratio(R * 10n ** BigInt(dec), T * UNIT, 6) : null;
  const one = BigInt(s.quote.tokens);
  return rows([
    ['Dans le pool', s.state === 'open' ? rgc(R) + ' et ' + tokensOf(s, T) : 'Rien'],
    ['Prix du moment', price ? (t.known ? keep('1 ' + t.symbol) : '1 ' + sym) + ' = ' + keep(price + ' RGC') : null],
    ['Un RGC achète', one > 0n ? el('span', {}, el('b', {}, tokensOf(s, one)), ' (frais de 0,3 % compris)') : null],
  ]);
}

// The weight of a trade in its pool, as the node measured it: "impact_bp" is what the
// trade loses against the price of the moment, in hundredths of a percent, "impact" its
// level. Nothing is said below the first threshold. The percentage is cut, never rounded
// up: a line that says 5,0 % is a trade that loses at least that.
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

// The calculator is built once per pool and survives the refreshes: what is typed stays.
function makeCalc(addr) {
  let turn = 0, sheet = null, wait = null;
  const pay = el('input', {id: 'pay', inputmode: 'decimal', placeholder: 'ex. 10', autocomplete: 'off'});
  const sell = el('input', {id: 'sell', inputmode: 'decimal', placeholder: 'ex. 500', autocomplete: 'off'});
  const got = el('output', {id: 'got', for: 'pay'}), back = el('output', {id: 'back', for: 'sell'});
  const sellLabel = el('label', {for: 'sell'}, 'Je vends');
  // The buttons are links to the wallet page, which holds the key: this page never sees
  // it. A link appears with a price, and carries the pool and the amount, nothing else.
  // A wallet only opens on a secure address (https): elsewhere no button is offered.
  const buy = el('a', {class: 'go', id: 'buy', hidden: ''}, 'Acheter'), sold = el('a', {class: 'go', id: 'sell-go', hidden: ''}, 'Vendre');
  const links = {buy, sell: sold};
  const notes = {buy: el('p', {class: 'weight', id: 'weight-buy', hidden: ''}), sell: el('p', {class: 'weight', id: 'weight-sell', hidden: ''})};
  const weigh = (side, q) => {
    const w = q ? weightOf(side, q) : null, note = notes[side];
    note.hidden = !w; note.textContent = '';
    if (!w) return;
    note.className = 'weight ' + w.level;
    note.append(el('span', {class: 'mark', 'aria-hidden': 'true'}, MARKS[w.level]), el('span', {}, w.text));
  };
  const say = (out, text, quiet) => { write(out, text); out.className = quiet ? 'muted' : ''; };
  async function ask(side, input, out) {
    const mine = ++turn, s = sheet;
    links[side].hidden = true; weigh(side, null);
    if (!input.value.trim()) return say(out, '', true);
    const decimals = side === 'buy' ? 9 : (s.token.known ? s.token.decimals : 0);
    const amount = parseDec(input.value, decimals);
    if (amount === null) return say(out, side === 'sell' && decimals === 0 ? 'Un nombre entier, sans virgule.' : 'Écris un nombre, par exemple 10 ou 2,5.', true);
    if (amount <= 0n || amount >= 1n << 64n) return say(out, 'Montant hors limites.', true);
    if (side === 'buy' && !s.buying) return say(out, 'Ce pool ne vend pas en ce moment.', true);
    if (side === 'sell' && !s.selling) return say(out, 'Ce pool ne rachète pas en ce moment.', true);
    try {
      const q = await api('/pool/' + encodeURIComponent(addr) + '/' + side + '/' + amount);
      if (mine !== turn) return;
      if (q.out === '0') return say(out, 'Montant trop petit pour ce pool.', true);
      say(out, 'Tu reçois ' + (side === 'buy' ? tokensOf(s, q.out) : rgc(q.out)));
      weigh(side, q);
      if (window.isSecureContext && s.token.known) {
        links[side].href = '/portefeuille#/pool/' + addr + '/' + (side === 'buy' ? 'acheter' : 'vendre') + '/' + amount;
        links[side].hidden = false;
      }
    } catch (e) { if (mine === turn) say(out, 'Devis indisponible : ' + e.message, true); }
  }
  const later = () => { clearTimeout(wait); wait = setTimeout(refresh, 250); };
  function refresh() { ask('buy', pay, got).then(() => ask('sell', sell, back)); }
  pay.addEventListener('input', later); sell.addEventListener('input', later);
  const node = el('div', {class: 'calc'},
    el('div', {}, el('label', {for: 'pay'}, 'Je paie, en RGC'), el('div', {class: 'row'}, pay, got, buy), notes.buy),
    el('div', {}, sellLabel, el('div', {class: 'row'}, sell, back, sold), notes.sell),
    el('p', {class: 'small muted'}, 'Le prix bouge à chaque achat et à chaque vente. Le nombre exact est fixé au moment où la transaction passe.'));
  return {node, update(s) { sheet = s; write(sellLabel, 'Je vends, en ' + symbolOf(s)); refresh(); }};
}

function tokenPart(s) {
  const t = s.token, box = el('section', {class: 'token'}, el('h2', {}, 'Le jeton'));
  if (!t.known) {
    box.append(el('p', {}, 'Aucun jeton de ce réseau ne porte cet identifiant.'), el('p', {class: 'mono'}, keep(t.id)));
    return box;
  }
  const makers = s.holders.reduce((a, x) => a + x.share_bp, 0), others = Math.max(10000 - s.pool_share_bp - makers, 0);
  const share = el('div', {class: 'share', role: 'img', 'aria-label': 'Répartition des ' + t.symbol, translate: 'no'},
                   el('i', {class: 'pool'}), el('i', {class: 'makers'}));
  share.firstChild.style.width = s.pool_share_bp / 100 + '%';
  share.lastChild.style.width = makers / 100 + '%';
  if (!s.pool_share_bp) share.firstChild.style.minWidth = '0';
  if (!makers) share.lastChild.style.minWidth = '0';
  const legend = el('ul', {class: 'legend'},
    el('li', {}, el('span', {class: 'dot pool'}), 'Dans le pool, sous cadenas : ' + percent(s.pool_share_bp)),
    ...s.holders.map(x => el('li', {}, el('span', {class: 'dot makers'}),
      ({creator: 'Gardés par le créateur', pool_creator: 'Gardés par le créateur du pool', token_creator: 'Gardés par le créateur du jeton'})[x.role] +
      ' : ' + percent(x.share_bp) + ' (' + keep(fixed(x.balance, t.decimals) + ' ' + t.symbol) + ')')),
    el('li', {}, el('span', {class: 'dot'}), 'Chez les autres détenteurs : ' + percent(others)));
  const maker = x => el('span', {}, address(x.address));
  const one = s.holders.length === 1;
  box.append(share, legend, rows([
    ['Quantité totale', keep(fixed(t.supply, t.decimals) + ' ' + t.symbol) + (t.open ? ' (peut augmenter)' : ' (fixe)')],
    ['Identifiant du jeton', el('span', {class: 'with'}, el('span', {class: 'mono', title: t.id, translate: 'no'}, t.id.slice(0, 16) + '…'), copyButton(t.id))],
    [one ? 'Créateur du jeton et du pool' : 'Créateur du jeton', maker({address: t.creator})],
    one ? ['', null] : ['Créateur du pool', maker({address: s.creator})],
  ]), el('p', {class: 'small muted', style: 'margin-top:12px'},
         'Un nom de jeton peut être copié par n’importe qui. Son identifiant, non : vérifie-le auprès du projet.'));
  return box;
}

function activityPart(s) {
  const a = s.activity;
  return el('section', {}, el('h2', {}, 'Activité'), rows([
    ['Achats et ventes', a.trades.toLocaleString('fr-FR')],
    ['Payé par les acheteurs', rgc(a.paid)],
    ['Rendu aux vendeurs', rgc(a.paid_back)],
  ]));
}

function limitsPart(s) {
  return el('div', {class: 'limits'}, el('p', {}, 'Cette fiche lit la chaîne REGAM au bloc ' + s.height.toLocaleString('fr-FR') +
    ', à l’heure de la chaîne (' + moment(s.now_ms) + '). Elle montre ce que le contrat et la chaîne garantissent. ' +
    'Elle ne dit pas si le projet est sérieux, ni si le prix montera.'));
}

function drawSheet(addr, s) {
  const v = $('view');
  if (!s.recognized) {
    calc = null;
    v.replaceChildren(el('div', {class: 'alert', id: 'unknown'},
      el('h1', {}, 'Ce contrat n’est pas un pool reconnu'),
      el('p', {}, 'N’importe qui peut déployer un contrat qui répond comme un pool et qui ment. Cette page ne montre donc rien de ce qu’il prétend.'),
      el('p', {}, 'N’y envoie ni RGC ni jetons.'),
      el('p', {class: 'small'}, 'Empreinte de son code : ', el('span', {class: 'mono'}, keep(s.code_hash)))));
    return;
  }
  if (!calc) calc = makeCalc(addr);
  // A refresh rebuilds the sheet around the calculator: whoever is typing keeps the cursor.
  const typing = ['pay', 'sell'].includes(document.activeElement && document.activeElement.id) ? document.activeElement : null;
  const cursor = typing ? typing.selectionStart : 0;
  const price = el('section', {}, el('h2', {}, 'Liquidité et prix'), pricePart(s), calc.node);
  const how = el('section', {}, el('h2', {}, 'Acheter ou vendre'),
    window.isSecureContext
      ? el('p', {id: 'how'}, 'Tape un montant plus haut : le bouton « Acheter » ou « Vendre » apparaît avec le prix. Tu confirmes ensuite dans ton ',
           el('a', {href: '/portefeuille'}, 'portefeuille'), '. Ta clé n’en sort pas, et cette page ne la voit jamais.')
      : el('p', {class: 'note', id: 'insecure'}, 'Pour acheter ou vendre, il faut ouvrir cette page par une adresse en https : ' +
           'à cette adresse-ci, le portefeuille ne peut pas s’ouvrir. La fiche, elle, se lit normalement.'));
  v.replaceChildren(whoPart(s), lockPart(s), signalsPart(s), price, tokenPart(s), activityPart(s), how, limitsPart(s));
  if (typing) { typing.focus(); try { typing.setSelectionRange(cursor, cursor); } catch (e) { /* not a text field */ } }
  calc.update(s);
}

// ---------------------------------------------------------------- the pages
function message(kind, title, ...lines) {
  $('view').replaceChildren(el('div', {class: kind, id: 'message'}, el('h2', {}, title), ...lines.map(t => el('p', {}, t))));
}
async function showSheet(addr, quiet) {
  try {
    const s = await api('/pool/' + encodeURIComponent(addr));
    if (shown !== addr) return;
    const same = last && JSON.stringify({...s, height: 0, now_ms: 0}) === JSON.stringify({...last, height: 0, now_ms: 0});
    last = s;
    if (!same || !quiet) drawSheet(addr, s);
  } catch (e) {
    if (shown !== addr || quiet) return;
    if (e.status === 404) message('note', 'Aucun contrat à cette adresse', 'Vérifie l’adresse : sur ce réseau, rien n’est déployé ici.');
    else if (e.status === 400) message('note', 'Cette adresse n’est pas valide', 'Une adresse REGAM commence par RG et compte 74 caractères. Une lettre a peut-être été mal copiée.');
    else message('note', 'Le nœud ne répond pas', 'Réessaie dans un instant. (' + e.message + ')');
  }
}
// ------------------------------------------------------------------ the list
function listLine(p) {
  const t = p.token, L = p.lock;
  const mini = el('span', {class: 'mini'});
  let when, bad = false;
  if (p.state === 'created') { mini.classList.add('empty'); when = 'Pas encore ouvert'; }
  else if (p.state === 'closed') { when = 'Fermé'; bad = true; }
  else if (L.locked) {
    // In a list the bars are compared with each other: each one is the time left, on the
    // same scale for all, a full bar for a year or more. A short lock looks short.
    mini.append(el('i'));
    mini.firstChild.style.width = Math.min(L.remaining_ms / YEAR, 1) * 100 + '%';
    mini.title = 'Barre pleine : un an ou plus';
    when = 'Sous cadenas encore ' + span(L.remaining_ms);
  } else { when = 'Cadenas terminé'; bad = true; }
  const level = p.alerts ? 'danger' : p.cautions ? 'warn' : 'ok';
  // A pool that is not open yet has nothing to grade: the line says so in its lock column.
  const said = p.alerts ? (p.alerts > 1 ? p.alerts + ' alertes' : 'Une alerte')
    : p.cautions ? (p.cautions > 1 ? p.cautions + ' points à regarder' : 'Un point à regarder')
    : p.state === 'created' ? '' : 'Aucune alerte';
  return el('li', {}, el('a', {class: 'item ' + level, href: '#/' + p.address, 'data-address': p.address},
    el('span', {}, el('b', {}, t.known ? keep(t.symbol) : 'Jeton inconnu'),
       el('span', {class: 'sub'}, keep(t.known ? clean(t.name, 60) : short(p.address)))),
    el('span', {}, mini, el('span', {class: 'when' + (bad ? ' bad' : '')}, when)),
    el('span', {class: 'liq'}, p.state === 'open' ? keep(rgcShort(p.rgc)) : '',
       p.state === 'open' ? el('span', {class: 'sub'}, 'de liquidité') : ''),
    el('span', {class: 'chk'}, said ? el('span', {class: 'mark', 'aria-hidden': 'true'}, MARKS[level]) : '', said),
    el('span', {class: 'see'}, 'Voir la fiche')));
}
async function home() {
  let contracts = true, creating = false, tap = false;
  try { const s = await api('/status'); contracts = !!s.contracts; creating = contracts && !!s.call_tokens; tap = !!s.faucet; }
  catch (e) { /* said when a sheet is asked */ }
  // A test network that gives test coins says so, and leads to its tap. A real network has none.
  if (tap && !$('tap-nav')) document.querySelector('.top nav').append(el('a', {href: '/robinet', id: 'tap-nav'}, 'Robinet d’essai'));
  if (shown) return;
  const pools = el('section', {id: 'pools'}), list = el('ul', {class: 'list'});
  // The door of the creators. The wallet signs, not this page: the link only leads there,
  // and a wallet only opens on a secure address (https).
  const makers = el('section', {id: 'makers', hidden: ''}, el('h2', {}, 'Tu as un jeton, ou tu veux en créer un ?'),
    el('p', {}, 'Dépose ta liquidité dans un pool et mets-la sous cadenas. Les acheteurs verront la durée du cadenas avant d’acheter.'),
    window.isSecureContext
      ? el('p', {}, el('a', {class: 'go', id: 'create', href: '/portefeuille#/creer-pool'}, 'Créer un pool'), ' ',
           el('a', {id: 'mine', href: '/portefeuille#/mes-pools', style: 'margin-left:14px'}, 'Voir mes pools'))
      : el('p', {class: 'note', id: 'create-insecure'}, 'Pour créer un pool, il faut ouvrir cette page par une adresse en https : à cette adresse-ci, le portefeuille ne peut pas s’ouvrir.'));
  makers.hidden = !creating;
  const v = el('div', {class: 'intro'},
    el('h1', {}, 'Voir le cadenas avant d’acheter'),
    el('p', {}, 'Sur REGAM, le créateur d’un jeton peut déposer sa liquidité dans un pool et la mettre sous cadenas jusqu’à une date. Tant que le cadenas tient, il ne peut pas la retirer.'),
    tap ? el('p', {class: 'note', id: 'tap-link', style: 'margin-top:18px'}, 'Ce réseau est un réseau d’essai : ses RGC ne valent rien. Pour essayer, ',
               el('a', {href: '/robinet'}, 'reçois des RGC d’essai au robinet'), '.') : '',
    pools, makers,
    el('section', {}, el('h2', {}, 'Ce que montre la fiche d’un pool'),
      el('ul', {},
        el('li', {}, 'si le contrat est bien le pool officiel, et pas une imitation ;'),
        el('li', {}, 'jusqu’à quand la liquidité est bloquée, et combien il y en a ;'),
        el('li', {}, 'si de nouveaux jetons peuvent encore être créés ;'),
        el('li', {}, 'ce que le créateur garde pour lui, hors cadenas.'))));
  $('view').replaceChildren(v);
  if (!contracts) {
    pools.append(el('p', {class: 'note', id: 'nocontracts'}, 'Ce réseau n’a pas encore les contrats : aucun pool n’y existe pour l’instant.'));
    return;
  }
  // The first page is read again now and then; once older pages are open, the list stays as it is.
  let pages = 0, next = null;
  const count = el('p', {class: 'count', id: 'count'});
  const more = el('button', {class: 'quiet more', type: 'button', id: 'more', on: {click: () => load(next)}}, 'Voir les plus anciens');
  async function load(cursor) {
    try {
      const r = await api('/pool/list' + (cursor ? '/' + cursor : ''));
      if (shown) return;
      if (!cursor) { list.replaceChildren(); pages = 0; }
      for (const p of r.pools) list.append(listLine(p));
      pages++; next = r.next;
      write(count, r.count === 0 ? 'Aucun pool sur ce réseau pour l’instant.'
        : r.count > 1 ? r.count.toLocaleString('fr-FR') + ' pools, du plus récent au plus ancien.' : 'Un seul pool pour l’instant.');
      more.hidden = !next;
    } catch (e) { if (!shown && !pages) write(count, 'La liste ne répond pas. Réessaie dans un instant. (' + e.message + ')'); }
  }
  pools.append(el('h2', {}, 'Les pools'), count, list, more);
  more.hidden = true;
  await load(null);
  if (shown) return;                       // a sheet was opened meanwhile: its own timer runs
  timer = setInterval(() => { if (!document.hidden && !shown && pages <= 1) load(null); }, LIST_REFRESH);
}
function route() {
  clearInterval(timer);
  const addr = decodeURIComponent(location.hash.replace(/^#\/?/, '')).trim();
  shown = addr; calc = null; last = null;
  if (!addr) { $('q').value = ''; return home(); }
  $('q').value = addr;
  $('view').replaceChildren(el('p', {class: 'muted', style: 'margin-top:28px'}, 'Lecture de la chaîne…'));
  showSheet(addr, false);
  timer = setInterval(() => { if (!document.hidden) showSheet(addr, true); }, REFRESH);
}
$('find').addEventListener('submit', e => {
  e.preventDefault();
  const a = $('q').value.trim();
  if (location.hash === '#/' + a) route(); else location.hash = '#/' + a;
});
window.addEventListener('hashchange', route);
route();
</script>
</body>
</html>
""".replace("__LOGO__", LOGO_DATA_URI).replace("__KEEP_JS__", KEEP_JS.strip())
