"""Live status page served by a node at GET /. Self-contained: no external file.

Everything shown comes from the node's own JSON API (/status and /block/<n>)
and is written into the page as text, never as HTML.
"""

STATUS_PAGE = """<!doctype html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>REGAM Blockchain — testnet</title>
<style>
:root { --bg:#f5f6f8; --card:#ffffff; --text:#14171c; --muted:#5d6878; --line:#e3e6eb;
        --ok:#0a7d5a; --okbg:#e3f5ee; --bad:#b42318; --badbg:#fde8e6; }
@media (prefers-color-scheme: dark) {
  :root { --bg:#0e1116; --card:#161b22; --text:#e7eaef; --muted:#93a0b1; --line:#262d38;
          --ok:#45d6a0; --okbg:#10291f; --bad:#ff8a7c; --badbg:#33161a; } }
* { box-sizing: border-box; }
body { margin:0; background:var(--bg); color:var(--text);
       font:16px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif; }
main { max-width:880px; margin:0 auto; padding:24px 16px 48px; }
header { display:flex; align-items:center; justify-content:space-between; gap:12px; flex-wrap:wrap; }
h1 { font-size:20px; margin:0; letter-spacing:.02em; }
h1 span { color:var(--muted); font-weight:400; }
.pill { font-size:13px; font-weight:600; padding:4px 12px; border-radius:999px;
        background:var(--okbg); color:var(--ok); }
.pill.bad { background:var(--badbg); color:var(--bad); }
.hero { margin:20px 0 12px; padding:20px; background:var(--card); border:1px solid var(--line);
        border-radius:12px; }
.label { font-size:13px; color:var(--muted); }
.height { font-size:56px; font-weight:700; line-height:1.1; font-variant-numeric:tabular-nums; }
.grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(150px,1fr)); gap:12px; }
.stat { padding:14px 16px; background:var(--card); border:1px solid var(--line); border-radius:12px; }
.stat b { display:block; font-size:20px; font-variant-numeric:tabular-nums; overflow-wrap:anywhere; }
h2 { font-size:15px; margin:28px 0 10px; }
.scroll { overflow-x:auto; background:var(--card); border:1px solid var(--line); border-radius:12px; }
table { width:100%; border-collapse:collapse; font-size:14px; font-variant-numeric:tabular-nums; }
th, td { text-align:left; padding:10px 14px; border-bottom:1px solid var(--line); white-space:nowrap; }
th { font-size:12px; color:var(--muted); font-weight:600; }
tr:last-child td { border-bottom:0; }
td.hash { font-family:ui-monospace,SFMono-Regular,Menlo,monospace; font-size:13px; color:var(--muted); }
footer { margin-top:24px; font-size:13px; color:var(--muted); overflow-wrap:anywhere; }
</style>
</head>
<body>
<main>
  <header>
    <h1>REGAM Blockchain <span>— testnet</span></h1>
    <span id="pill" class="pill bad">connexion…</span>
  </header>
  <section class="hero">
    <div class="label">Hauteur de la chaîne</div>
    <div id="height" class="height">—</div>
    <div id="last" class="label">&nbsp;</div>
  </section>
  <section class="grid">
    <div class="stat"><span class="label">Comité de validateurs</span><b id="validators">—</b></div>
    <div class="stat"><span class="label">Nœuds connectés</span><b id="peers">—</b></div>
    <div class="stat"><span class="label">Époque</span><b id="epoch">—</b></div>
    <div class="stat"><span class="label">Tickets de minage (époque)</span><b id="tickets">—</b></div>
    <div class="stat"><span class="label">Récompense par bloc (REGAM)</span><b id="reward">—</b></div>
    <div class="stat"><span class="label">Pool des mineurs (REGAM)</span><b id="pool">—</b></div>
    <div class="stat"><span class="label">REGAM en circulation</span><b id="supply">—</b></div>
    <div class="stat"><span class="label">REGAM minés</span><b id="minted">—</b></div>
    <div class="stat"><span class="label">REGAM brûlés</span><b id="burned">—</b></div>
  </section>
  <h2>Derniers blocs</h2>
  <div class="scroll">
    <table>
      <thead><tr><th>Bloc</th><th>Heure</th><th>Transactions</th><th>Tickets</th><th>Signatures</th><th>Tour</th><th>Hash</th></tr></thead>
      <tbody id="blocks"></tbody>
    </table>
  </div>
  <footer id="footer"></footer>
</main>
<script>
const $ = id => document.getElementById(id);
const KEEP = 10;
const blocks = new Map();
let lastStamp = 0;

const UNIT = 1000000000n;   // 9 decimals
function amount(v, decimals) {
  const n = BigInt(v);
  let text = (n / UNIT).toLocaleString('fr-FR');
  if (decimals) {
    const frac = (n % UNIT).toString().padStart(9, '0').slice(0, decimals).replace(/0+$/, '');
    if (frac) text += ',' + frac;
  }
  return text;
}
function setPill(text, ok) {
  $('pill').textContent = text;
  $('pill').className = ok ? 'pill' : 'pill bad';
}
function cell(row, text, cls) {
  const td = document.createElement('td');
  td.textContent = text;
  if (cls) td.className = cls;
  row.appendChild(td);
}
function draw() {
  const body = $('blocks');
  body.textContent = '';
  const heights = [...blocks.keys()].sort((a, b) => b - a).slice(0, KEEP);
  for (const h of heights) {
    const b = blocks.get(h);
    const row = document.createElement('tr');
    cell(row, '#' + b.height);
    cell(row, new Date(b.timestamp_ms).toLocaleTimeString('fr-FR'));
    cell(row, String(b.txs.length - b.tickets));
    cell(row, String(b.tickets));
    cell(row, String(b.signers.length));
    cell(row, String(b.commit_round));
    cell(row, b.hash.slice(0, 16) + '…', 'hash');
    body.appendChild(row);
  }
  for (const h of [...blocks.keys()]) if (!heights.includes(h)) blocks.delete(h);
}
async function tick() {
  try {
    const st = await (await fetch('/status', {cache: 'no-store'})).json();
    $('height').textContent = st.height.toLocaleString('fr-FR');
    $('validators').textContent = st.validators + ' · ' + st.votes + ' voix' +
      (st.excluded ? ' · ' + st.excluded + ' écarté' + (st.excluded > 1 ? 's' : '') : '');
    $('peers').textContent = st.peers;
    $('epoch').textContent = st.epoch + ' · bloc ' + st.epoch_block + '/' + st.epoch_blocks;
    $('tickets').textContent = st.tickets;
    $('reward').textContent = amount(st.block_reward, 4);
    $('pool').textContent = amount(st.ticket_pool, 2);
    $('supply').textContent = amount(st.total_supply);
    $('minted').textContent = amount(st.minted, 2);
    $('burned').textContent = amount(st.burned, 4);
    $('footer').textContent = 'Réseau ' + st.chain_id + ' · shard ' + (st.shard + 1) + ' sur ' +
      st.shards + ' · genèse ' + st.genesis_hash;
    const wanted = [];
    for (let h = st.height; h > Math.max(0, st.height - KEEP); h--) if (!blocks.has(h)) wanted.push(h);
    // '/h/' and not '/block/': some ad and threat filters block every address holding the
    // word "block", and the page would lose its list of blocks. A block that fails to load
    // is fetched again at the next second; it does not make the node look unreachable.
    const fresh = await Promise.all(wanted.map(h =>
      fetch('/h/' + h).then(r => r.ok ? r.json() : null).catch(() => null)));
    for (const b of fresh) if (b) blocks.set(b.height, b);
    if (fresh.some(Boolean)) draw();
    const top = blocks.get(st.height);
    if (top) lastStamp = top.timestamp_ms;
    const age = lastStamp ? Math.max(0, Math.round((Date.now() - lastStamp) / 1000)) : null;
    $('last').textContent = age === null ? '' : 'Dernier bloc il y a ' + age + ' s';
    if (age !== null && age > 15) setPill('aucun nouveau bloc', false);
    else setPill('en marche', true);
  } catch (e) {
    setPill('nœud injoignable', false);
  }
}
tick();
setInterval(tick, 1000);
</script>
</body>
</html>
"""
