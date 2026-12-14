"""La page du robinet d'essai, servie par un nœud à GET /robinet (docs/ROBINET.md).

Elle n'existe que sur un nœud qui tient un robinet (regam/faucet.py), donc jamais sur
un réseau réel. On y colle une adresse, on reçoit quelques pièces d'essai. La page ne
demande jamais de clé et n'en lit aucune : une adresse est publique. Tout ce qui vient
du réseau est écrit comme du texte, et la politique de sécurité (CSP) interdit à la page
de parler à un autre site que celui qui l'a servie.
Auteur : Aziz Mernissi
"""
from .logo import LOGO_DATA_URI
from .page_text import KEEP_JS

FAUCET_HEADERS = (
    "Content-Security-Policy: default-src 'none'; script-src 'unsafe-inline'; "
    "style-src 'unsafe-inline'; connect-src 'self'; img-src data:; base-uri 'none'; "
    "form-action 'none'; frame-ancestors 'none'\r\n"
    "X-Frame-Options: DENY\r\nReferrer-Policy: no-referrer\r\nCache-Control: no-store\r\n"
)

# What the tap answered, in words. The same text on the page of the tap and in the
# wallet (regam/wallet_page.py), which has its own button: one source, two pages.
TAP_JS = r"""
function tapWait(ms) {
  const min = Math.ceil(ms / 60000);
  if (min < 2) return 'une minute';
  if (min < 60) return min + ' minutes';
  const h = Math.floor(min / 60), m = min % 60;
  return h + ' h' + (m ? ' ' + String(m).padStart(2, '0') : '');
}
function tapSaid(status, data, gift) {
  const d = data || {}, ms = Number(d.retry_ms);
  const back = ms > 0 ? ' Reviens dans ' + tapWait(ms) + '.' : '';
  switch (d.reason) {
    case 'address': return 'Cette adresse a déjà reçu ses RGC d’essai aujourd’hui.' + back;
    case 'client': return 'Tu as déjà reçu plusieurs dons aujourd’hui depuis cette connexion Internet.' + back;
    case 'day': return 'Le robinet a tout donné pour aujourd’hui.' + back;
    case 'busy': return 'Le robinet est très demandé en ce moment. Réessaie dans quelques secondes.';
    case 'enough': return 'Cette adresse a déjà ' + keep(gift + ' RGC') + ' ou plus : le robinet garde ses pièces pour les adresses vides.';
    case 'empty': return 'Le robinet est vide pour l’instant. Reviens plus tard.';
    case 'self': return 'Cette adresse est celle du robinet lui-même.';
    case 'origin': return 'Cette demande vient d’une autre page : le robinet ne répond qu’à sa propre page.';
    case 'format': return 'Ce n’est pas une adresse REGAM. Copie ton adresse en entier depuis ton portefeuille : elle commence par RG.';
    case 'real': return 'Ce réseau est un réseau réel : il n’a pas de robinet.';
  }
  if (status === 404) return 'Ce réseau n’a pas de robinet.';
  if (status === 429) return 'Trop de demandes à la suite. Attends quelques secondes, puis réessaie.';
  return 'Le robinet ne répond pas. Réessaie dans un instant.';
}
// Ask the tap for one gift. Only an address leaves the page: never a key.
async function tapAsk(address) {
  try {
    const r = await fetch('/faucet', {method: 'POST', headers: {'Content-Type': 'application/json'},
                                      body: JSON.stringify({to: address})});
    return {status: r.status, data: await r.json().catch(() => ({}))};
  } catch (e) { return {status: 0, data: {}}; }
}
"""

FAUCET_PAGE = r"""<!doctype html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Robinet d’essai REGAM : des RGC pour essayer</title>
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
h1 { font-size:34px; line-height:1.15; margin:26px 0 0; font-weight:700; letter-spacing:-.01em; }
h2 { font-size:22px; line-height:1.25; margin:0 0 12px; font-weight:650; }
p { margin:0 0 10px; max-width:62ch; }
.lead { margin-top:12px; }
.muted { color:var(--muted); }
.small { font-size:15px; }
section { margin-top:36px; }

/* The one framed thing on the page: where the address goes. */
.ask { margin-top:26px; background:var(--panel); border:1px solid var(--line); border-radius:16px; padding:24px; }
.ask label { display:block; font-weight:650; margin-bottom:8px; }
.ask input { display:block; width:100%; font:14px/1.4 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;
             padding:13px 14px; border-radius:10px; border:1px solid var(--line); background:var(--bg); color:var(--ink); }
.ask button { margin-top:14px; font:inherit; font-size:17px; font-weight:600; padding:13px 22px; border-radius:10px;
              border:0; background:var(--violet); color:var(--bg); cursor:pointer; }
.ask button[disabled] { opacity:.55; cursor:default; }
.ask .hint { margin:10px 0 0; font-size:15px; color:var(--muted); }
.said { margin:16px 0 0; padding:12px 14px; border-radius:10px; font-size:16px; overflow-wrap:anywhere; }
.said.ok { background:var(--ok-soft); color:var(--ok); }
.said.wait { background:var(--info-soft); color:var(--info); }
.said.no { background:var(--warn-soft); color:var(--warn); }
.said a { color:inherit; font-weight:600; }
.next { margin:12px 0 0; display:flex; gap:18px; flex-wrap:wrap; font-size:16px; }

/* What the tap still has for today: a tank that empties, gold while there is some. */
.tank { height:20px; border-radius:10px; overflow:hidden; background:var(--line); margin:10px 0 10px; }
.tank i { display:block; height:100%; background:var(--gold-fill); border-radius:10px; transition:width .4s ease; }
.tank.dry { background:transparent; border:2px dashed var(--line); }
@media (prefers-reduced-motion: reduce) { .tank i { transition:none; } }
.today b { font-variant-numeric:tabular-nums; }

.rules ul { margin:0; padding-left:20px; max-width:62ch; }
.rules li { margin-bottom:6px; }
.key { background:var(--info-soft); border-radius:16px; padding:18px 22px; }
.key p { margin:0; }
@media (max-width:560px) { body { font-size:16px; } h1 { font-size:28px; } .ask { padding:18px 16px; } }
</style>
</head>
<body>
<header class="top">
  <a class="brand" href="/pools"><img src="__LOGO__" alt="">Pools REGAM</a>
  <nav><a href="/pools">Pools</a><a href="/portefeuille">Portefeuille</a><a href="/">Explorateur</a></nav>
</header>
<main>
  <h1>Des RGC d’essai, pour tout essayer</h1>
  <p class="lead">Colle ton adresse : le robinet t’envoie <span id="gift">quelques</span> RGC d’essai. Ils servent à essayer les pools de ce réseau d’essai. Ils ne valent rien et ne s’échangent contre rien.</p>

  <form class="ask" id="ask">
    <label for="to">Ton adresse REGAM</label>
    <input id="to" placeholder="RG…" autocomplete="off" spellcheck="false" autocapitalize="off" maxlength="120">
    <button type="submit" id="go">Recevoir des RGC d’essai</button>
    <p class="hint">Ton adresse commence par RG. Tu la trouves dans ton portefeuille, avec le bouton « Copier mon adresse ».</p>
    <div id="said" aria-live="polite"></div>
  </form>

  <section class="today" id="today" hidden>
    <h2>Ce qu’il reste aujourd’hui</h2>
    <p id="left"></p>
    <div class="tank" id="tank"><i></i></div>
    <p class="small muted" id="reserve"></p>
  </section>

  <section class="rules">
    <h2>Les règles du robinet</h2>
    <ul>
      <li>Une adresse reçoit une fois par jour.</li>
      <li id="rule-client">Quelques dons par jour au plus depuis la même connexion Internet.</li>
      <li id="rule-enough">Rien pour une adresse qui a déjà assez de RGC d’essai.</li>
      <li>Le robinet ne donne jamais plus que sa réserve.</li>
    </ul>
  </section>

  <section class="key">
    <p><strong>Le robinet ne demande que ton adresse.</strong> Ta clé, les 16 groupes, ne se donne à personne : ni ici, ni ailleurs. Pas encore de portefeuille ? <a href="/portefeuille">Crée-le ici</a>, puis reviens avec ton adresse.</p>
  </section>
</main>
<script>
"use strict";
const UNIT = 1000000000n, REFRESH = 30000, ARRIVAL_TRIES = 30, ARRIVAL_EVERY = 2000;
const $ = id => document.getElementById(id);
let gift = 0n, busy = false, watching = 0;

// What a browser's automatic translation must never rewrite: the names and symbols of
// tokens, the addresses, the identifiers, the amounts. keep() marks them where a text is
// composed; every text enters the page through put() or write() (regam/page_text.py,
// docs/TRADUCTION.md).
__KEEP_JS__
// Everything goes into the page as text: `el` never reads HTML.
function el(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) { if (k === 'class') e.className = v; else e.setAttribute(k, typeof v === 'string' ? plain(v) : v); }
  put(e, ...kids);
  return e;
}
// An amount in the smallest unit, as coins: whole when it is whole, at most 4 decimals.
function coins(units) {
  const u = BigInt(units), whole = u / UNIT, rest = (u % UNIT).toString().padStart(9, '0').slice(0, 4).replace(/0+$/, '');
  return whole.toLocaleString('fr-FR') + (rest ? ',' + rest : '');
}
__TAP_JS__
function say(kind, text, ...more) {
  $('said').replaceChildren(el('p', {class: 'said ' + kind, id: 'said-text'}, text), ...more);
}
async function tank() {
  try {
    const r = await fetch('/faucet', {cache: 'no-store'});
    if (!r.ok) throw new Error(String(r.status));
    const t = await r.json();
    gift = BigInt(t.amount);
    const g = coins(gift), left = Math.max(Number(t.left_today), 0), day = Math.max(Number(t.per_day), 1);
    write($('gift'), keep(g));
    if (!busy) write($('go'), 'Recevoir ' + keep(g + ' RGC') + ' d’essai');
    write($('rule-client'), t.per_client > 1
      ? t.per_client + ' dons par jour au plus depuis la même connexion Internet.'
      : 'Un seul don par jour depuis la même connexion Internet.');
    write($('rule-enough'), 'Rien pour une adresse qui a déjà ' + keep(g + ' RGC') + ' ou plus.');
    const dry = left === 0;            // the node counts both the quota of the day and the reserve
    $('left').replaceChildren(dry ? 'Le robinet n’a plus rien à donner pour l’instant.'
      : el('span', {}, 'Il reste ', el('b', {}, left.toLocaleString('fr-FR')), left > 1 ? ' dons sur ' : ' don sur ',
           day.toLocaleString('fr-FR'), ' aujourd’hui.'));
    $('tank').className = 'tank' + (dry ? ' dry' : '');
    $('tank').firstChild.style.width = (dry ? 0 : Math.max(left / day * 100, 3)) + '%';
    // whole coins: what is left of the fees of past gifts is of no use to a reader
    write($('reserve'), 'Réserve du robinet : ' + keep((BigInt(t.balance) / UNIT).toLocaleString('fr-FR') + ' RGC') + ' d’essai.');
    $('today').hidden = false;
  } catch (e) { $('today').hidden = true; }
}
// The gift is a transaction like any other: it arrives with one of the next blocks.
async function arrival(address, turn) {
  for (let i = 0; i < ARRIVAL_TRIES && turn === watching; i++) {
    await new Promise(r => setTimeout(r, ARRIVAL_EVERY));
    try {
      const r = await fetch('/account/' + address, {cache: 'no-store'});
      const a = await r.json();
      if (r.ok && BigInt(a.balance) >= gift && turn === watching) {
        say('ok', 'Arrivés : ton adresse a maintenant ' + keep(coins(a.balance) + ' RGC') + ' d’essai.',
            el('p', {class: 'next'}, el('a', {href: '/portefeuille', id: 'to-wallet'}, 'Ouvrir mon portefeuille'),
               el('a', {href: '/pools', id: 'to-pools'}, 'Voir les pools')));
        tank();
        return;
      }
    } catch (e) { /* the next try will tell */ }
  }
  if (turn === watching) say('wait', 'L’envoi est parti, mais il n’est pas encore arrivé. Regarde ton portefeuille dans une minute.');
}
$('ask').addEventListener('submit', async e => {
  e.preventDefault();
  if (busy) return;
  const address = $('to').value.trim();
  watching++;
  if (!/^RG[0-9a-f]{72}$/.test(address)) return say('no', tapSaid(400, {reason: 'format'}, coins(gift)));
  busy = true; $('go').disabled = true;
  say('wait', 'Le robinet prépare ton envoi…');
  const turn = watching, a = await tapAsk(address);
  busy = false; $('go').disabled = false;
  if (turn !== watching) return;
  if (a.status === 200) {
    say('wait', 'C’est parti : ' + keep(coins(a.data.amount) + ' RGC') + ' d’essai vont vers ton adresse. Ils arrivent en quelques secondes…');
    tank();
    arrival(address, turn);
  } else say('no', tapSaid(a.status, a.data, coins(gift)));
});
// A link of the wallet may bring the address with it (#RG…): an address is public.
let given = '';
try { given = decodeURIComponent(location.hash.slice(1)).trim(); } catch (e) { /* not an address */ }
if (/^RG[0-9a-f]{72}$/.test(given)) $('to').value = given;
tank();
setInterval(() => { if (!document.hidden) tank(); }, REFRESH);
// Back on this tab: the numbers are read again at once.
document.addEventListener('visibilitychange', () => { if (!document.hidden) tank(); });
</script>
</body>
</html>
""".replace("__LOGO__", LOGO_DATA_URI).replace("__KEEP_JS__", KEEP_JS.strip()).replace("__TAP_JS__", TAP_JS.strip())
