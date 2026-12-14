"""What the pages of a node never let a browser translate (docs/TRADUCTION.md).

A browser can translate a page by itself. It then sends the text of the page to a
translation service and writes another text in its place. On 14 December 2026 one did so
on the wallet page of the test network: the token ESSAI became "TRIAL" on one line and
"TEST" on the next, and an amount changed its decimal mark. A buyer reads a symbol and an
amount before paying: neither may change on the way to the screen. And a key shown on the
screen must never leave for a translation service.

The pages therefore mark what is not prose, where each text is composed: the names and
symbols of tokens, the addresses, the identifiers, the amounts, the key. The piece of
script below is the same in the four pages (explorer, wallet, pools, tap). Every text
enters a page through it, and each marked piece is set in an element the translator
skips (translate="no"), which also keeps its own reading direction (bdi): in a sentence
translated into a language written from right to left, the figures of an amount stay in
their order. The prose around stays translatable.
Author: Aziz Mernissi.
"""

# The marks are two characters nobody types (private use area). keep() marks a piece of
# a text; put() and write() are the only way a text reaches the page; plain() takes the
# marks out for what is not the page: a confirmation box, an attribute, a field.
KEEP_JS = r"""
const KEEP_A = '\uE000', KEEP_Z = '\uE001';
function plain(text) { return String(text).replace(/[\uE000\uE001]/g, ''); }
function keep(text) { const t = plain(text); return t ? KEEP_A + t + KEEP_Z : ''; }
function kept(text) {                      // the element a translator leaves alone
  const b = document.createElement('bdi');
  b.setAttribute('translate', 'no'); b.className = 'notranslate'; b.textContent = text;
  return b;
}
function put(node, ...kids) {              // adds to an element: elements as they are, texts cut at the marks
  for (const kid of kids) {
    if (kid === null || kid === undefined || kid === '') continue;
    if (kid instanceof Node) { node.append(kid); continue; }
    const text = String(kid);
    if (!/[\uE000\uE001]/.test(text)) { node.append(text); continue; }
    // A choice of a list holds text only: with a marked piece, all of it is left alone.
    if (node.nodeName === 'OPTION') { node.setAttribute('translate', 'no'); node.append(plain(text)); continue; }
    const cut = [];
    for (const [i, part] of text.split(KEEP_A).entries()) {
      if (i === 0) { if (part) cut.push(plain(part)); continue; }
      // A mark that is never closed protects the rest of the text: too much, never too little.
      const end = part.indexOf(KEEP_Z), inside = end < 0 ? part : part.slice(0, end);
      const after = end < 0 ? '' : plain(part.slice(end + 1));
      if (inside) cut.push(kept(inside));
      if (after) cut.push(after);
    }
    // One text in, one box out: a sentence cut in pieces stays one box, as the plain text
    // was, where its parent sets its children side by side (a flex row, a grid).
    if (cut.length === 1) node.append(cut[0]);
    else if (cut.length) { const whole = document.createElement('span'); whole.append(...cut); node.append(whole); }
  }
}
function write(node, ...kids) { node.textContent = ''; put(node, ...kids); }
"""
