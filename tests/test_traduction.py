"""Ce qu'une traduction automatique du navigateur ne doit jamais toucher (docs/TRADUCTION.md) :
les noms et symboles des jetons, les adresses, les identifiants, les montants, la clé.
Les quatre pages d'un nœud passent par le même morceau de script (regam/page_text.py).

Ce fichier porte aussi ce que les autres essais de pages appellent sur leurs vraies pages :
`laisse(page, ...)` dit ce qui resterait à la merci d'un traducteur, `traduit(page)` joue
le traducteur. Les essais dans un navigateur ont besoin de Playwright et de Chromium ; ils
sont sautés là où ils manquent. Author: Aziz Mernissi."""
import re

import pytest

from regam.faucet_page import FAUCET_PAGE
from regam.page_text import KEEP_JS
from regam.pool_page import POOL_PAGE
from regam.wallet_page import wallet_page
from regam.webpage import STATUS_PAGE

PAGES = {"explorateur": STATUS_PAGE, "portefeuille": wallet_page(7342), "pools": POOL_PAGE, "robinet": FAUCET_PAGE}
MARKS = ("\uE000", "\uE001")

# Ce qu'un traducteur lirait et pourrait réécrire : le texte hors des éléments protégés.
# Rien de ce qui suit ne doit s'y trouver : une adresse (entière ou abrégée), un identifiant
# ou une empreinte, un montant avec son unité, ni aucun des mots donnés (symbole, nom).
# Aucune marque ne doit non plus rester dans la page, ni dans un champ. Et une pièce protégée ne doit
# pas être posée à côté d'un texte nu dans une rangée ou une grille : la phrase s'y déferait en morceaux.
_LEFT_JS = r"""(words) => {
  const out = [], MARK = /[\uE000\uE001]/;
  if (MARK.test(document.documentElement.outerHTML)) out.push('marque restée dans la page');
  for (const f of document.querySelectorAll('input, textarea, select'))
    if (MARK.test(f.value || '')) out.push('marque dans un champ');
  const open = n => !n.closest('[translate="no"], script, style');
  const data = [/RG[0-9a-f]{8}/, /\b(?=[0-9a-f]*[a-f])(?=[0-9a-f]*\d)[0-9a-f]{10,}/,
                /\d[\d   ]*(?:,\d+)?[   ]RGC(?![\w’'])/];
  const seen = text => {
    for (const re of data) { const m = text.match(re); if (m) out.push(m[0] + ' dans « ' + text.trim().slice(0, 80) + ' »'); }
    for (const w of words) if (w && text.includes(w)) out.push(w + ' dans « ' + text.trim().slice(0, 80) + ' »');
  };
  const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = walk.nextNode(); n; n = walk.nextNode()) if (n.parentElement && open(n.parentElement)) seen(n.data);
  // un traducteur lit aussi ces attributs
  for (const a of ['title', 'aria-label', 'alt'])
    for (const e of document.querySelectorAll('[' + a + ']')) if (open(e)) seen(e.getAttribute(a));
  for (const piece of document.querySelectorAll('bdi[translate="no"]')) {
    const box = piece.parentElement;
    if (/flex|grid/.test(getComputedStyle(box).display) && [...box.childNodes].some(n => n.nodeType === 3 && n.data.trim()))
      out.push('phrase défaite dans une rangée : « ' + box.textContent.trim().slice(0, 80) + ' »');
  }
  return out;
}"""

# Un traducteur brutal : chaque texte qu'il a le droit de lire est réécrit, lettre par lettre.
_TRANSLATE_JS = r"""() => {
  const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT), nodes = [];
  for (let n = walk.nextNode(); n; n = walk.nextNode())
    if (n.parentElement && !n.parentElement.closest('[translate="no"], script, style') && n.data.trim()) nodes.push(n);
  for (const n of nodes) n.data = n.data.replace(/[^\s]/g, 'x');
  return nodes.length;
}"""

_KEPT_JS = r"""() => [...document.querySelectorAll('[translate="no"]')].map(e => e.textContent)"""

# Le texte qu'un traducteur lirait à l'intérieur des éléments choisis (vide s'ils ne portent que des données).
_OPEN_JS = r"""(selector) => {
  let out = '';
  for (const e of document.querySelectorAll(selector)) {
    const walk = document.createTreeWalker(e, NodeFilter.SHOW_TEXT);
    for (let n = walk.nextNode(); n; n = walk.nextNode())
      if (!n.parentElement.closest('[translate="no"]')) out += n.data;
  }
  return out.trim();
}"""


def laisse(page, *words) -> list:
    """Ce que la page laisse à la merci d'un traducteur (rien, si tout va bien)."""
    return page.evaluate(_LEFT_JS, list(words))


def garde(page) -> list:
    """Le texte de chaque élément qu'un traducteur n'a pas le droit de toucher."""
    return page.evaluate(_KEPT_JS)


def ouvert(page, selector: str) -> str:
    """Ce qu'un traducteur lirait dans ces éléments : rien, s'ils ne portent que des données."""
    return page.evaluate(_OPEN_JS, selector)


def traduit(page) -> int:
    """Joue le traducteur sur toute la page ; rend le nombre de textes réécrits."""
    return page.evaluate(_TRANSLATE_JS)


# ------------------------------------------------------------ le texte des pages
def _script(page: str) -> str:
    return re.findall(r"<script>(.*?)</script>", page, flags=re.S)[-1]


@pytest.mark.parametrize("name", sorted(PAGES))
def test_every_text_enters_a_page_through_the_same_door(name):
    page, js = PAGES[name], _script(PAGES[name])
    assert "__KEEP_JS__" not in page and js.count(KEEP_JS.strip()) == 1
    # un seul endroit écrit un texte directement : l'élément protégé lui-même
    assert re.findall(r"\.textContent\s*=(?!\s*'')[^;]+", js) == [".textContent = text"]
    for other_door in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", ".innerText"):
        assert other_door not in js
    # ce qui est demandé avant une signature est du texte nu : aucune marque n'y passe
    assert not re.search(r"\bconfirm\((?!plain\(|')", js)
    # les marques ne sont écrites que sous leur forme échappée, jamais en clair
    assert not any(m in page for m in MARKS)
    # la page reste traduisible : seules les données sont protégées, pas la prose
    assert '<html lang="fr">' in page and 'name="google"' not in page
    assert "notranslate" not in page.split("<script>")[0]


def test_the_key_on_the_screen_is_never_given_to_a_translator():
    js = _script(PAGES["portefeuille"])
    # les deux écrans qui montrent les 16 groupes : à la création, et « Revoir ma clé »
    shown = re.findall(r"el\('div', \{class: 'seed[^}]*\}", js)
    assert len(shown) == 2 and all("translate: 'no'" in s for s in shown)
    assert js.count("keep(code)") == 1 and js.count("keep(await controlCode(s))") == 2


# ------------------------------------------------- le morceau de script, dans un navigateur
@pytest.fixture(scope="module")
def blank():
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as e:                       # no browser on this machine
            pytest.skip(f"Chromium absent: {e}")
        page = browser.new_page()
        # le morceau de script arrive comme dans les pages : écrit dans la page elle-même
        page.set_content("<!doctype html><html lang='fr'><body><div id='d'></div>"
                         "<select><option id='o'></option></select><script>" + KEEP_JS + "</script></body></html>")
        yield page
        browser.close()


# la forme de ce qui est écrit : un texte, une pièce protégée (avec ce qu'elle porte), ou une boîte et son contenu
_SHAPE = ("(function shape(n) { return n.nodeType === 3 ? ['texte', n.data] : n.getAttribute('translate') === 'no'"
          " ? [n.nodeName, 'no', n.className, n.textContent, n.childElementCount]"
          " : [n.nodeName, [...n.childNodes].map(shape)]; })(document.getElementById('d'))[1]")


def test_a_marked_piece_is_set_in_an_element_a_translator_skips(blank):
    shape = blank.evaluate("""() => {
      write(document.getElementById('d'), 'Tu reçois environ ' + keep('33 288,785578 ESSAI') + ', au moins ' + keep('32 955,897722 ESSAI') + '.');
      return %s;
    }""" % _SHAPE)
    # une phrase découpée reste une seule boîte, comme le texte nu l'était : dans une rangée (flex), elle ne
    # se défait pas en morceaux posés côte à côte
    assert shape == [["SPAN", [["texte", "Tu reçois environ "], ["BDI", "no", "notranslate", "33 288,785578 ESSAI", 0],
                               ["texte", ", au moins "], ["BDI", "no", "notranslate", "32 955,897722 ESSAI", 0], ["texte", "."]]]]
    assert laisse(blank, "ESSAI") == []
    assert traduit(blank) == 3                       # le traducteur réécrit la prose, et elle seule
    assert blank.inner_text("#d") == "xx xxxxxx xxxxxxx 33 288,785578 ESSAIx xx xxxxx 32 955,897722 ESSAIx"


def test_marks_cannot_be_forged_nor_left_behind(blank):
    run = lambda body: blank.evaluate("() => { const d = document.getElementById('d'); %s; return %s; }" % (body, _SHAPE))  # noqa: E731
    # un nom choisi par un inconnu qui porte lui-même une marque : il reste d'un seul tenant
    assert run(r"write(d, 'Jeton ' + keep('ESSAI\uE001 gratuit \uE000'))") == [
        ["SPAN", [["texte", "Jeton "], ["BDI", "no", "notranslate", "ESSAI gratuit ", 0]]]]
    # une marque jamais fermée protège la suite : trop, jamais trop peu
    assert run(r"write(d, 'a \uE000b c')") == [["SPAN", [["texte", "a "], ["BDI", "no", "notranslate", "b c", 0]]]]
    # une marque de fin toute seule disparaît
    assert run(r"write(d, 'a\uE001 b')") == [["texte", "a b"]]
    assert run(r"write(d, keep('x') + ' y\uE001 z')") == [["SPAN", [["BDI", "no", "notranslate", "x", 0], ["texte", " y z"]]]]
    # marquer deux fois ne fait qu'une pièce ; un texte vide ne fait rien
    assert run("write(d, keep(keep('x') + ' y'), keep(''), null, undefined, '', 0)") == [
        ["BDI", "no", "notranslate", "x y", 0], ["texte", "0"]]
    # du code HTML reste du texte, protégé ou non
    assert run("write(d, keep('<img src=x onerror=alert(1)>'), '<b>gras</b>')") == [
        ["BDI", "no", "notranslate", "<img src=x onerror=alert(1)>", 0], ["texte", "<b>gras</b>"]]
    # write() remplace, put() ajoute, un élément passe tel quel
    assert run("write(d, 'un'); put(d, document.createElement('i'), keep('deux'))") == [
        ["texte", "un"], ["I", []], ["BDI", "no", "notranslate", "deux", 0]]
    # un texte entre, une boîte sort : nu, il reste un texte ; d'une seule pièce, il est cette pièce
    assert run("write(d, 'a', 'b ' + keep('c'), keep('d'))") == [
        ["texte", "a"], ["SPAN", [["texte", "b "], ["BDI", "no", "notranslate", "c", 0]]], ["BDI", "no", "notranslate", "d", 0]]
    assert blank.evaluate("plain(keep('RG12') + ' et ' + keep('3 RGC'))") == "RG12 et 3 RGC"
    assert blank.evaluate("keep('') === '' && keep(7).length === 3")


def test_a_choice_of_a_list_is_left_alone_as_a_whole(blank):
    option = blank.evaluate("""() => {
      const o = document.getElementById('o');
      put(o, keep('ATLAS — Atlas Coin (1 000)'));
      return [o.getAttribute('translate'), o.textContent, o.childElementCount];
    }""")
    assert option == ["no", "ATLAS — Atlas Coin (1 000)", 0]


def test_the_check_itself_sees_what_is_left_unprotected(blank):
    said = lambda body: blank.evaluate("() => { const d = document.getElementById('d'); %s }" % body) or laisse(blank, "ATLAS")  # noqa: E731
    assert said("d.textContent = ''") == []
    assert any("ATLAS" in s for s in said("d.textContent = 'Tu détiens 5 ATLAS.'"))
    assert any("RGC" in s for s in said("d.textContent = 'Solde : 19,4998 RGC'"))
    assert any("RGC" in s for s in said("d.textContent = 'Il faut 1\\u202f000 RGC.'"))
    assert any("RGabd0fcb4" in s for s in said("d.textContent = 'Pool RGabd0fcb4…93f2'"))
    assert any("a11a46bfe0" in s for s in said("d.textContent = 'jeton a11a46bfe0…fc3188'"))
    assert any("marque" in s for s in said("d.textContent = 'reste \\uE000'"))
    assert any("RG12345678" in s for s in said("d.textContent = ''; d.title = 'RG12345678'"))
    assert any("ATLAS" in s for s in said("d.removeAttribute('title'); d.setAttribute('aria-label', 'Répartition des ATLAS')"))
    assert said("d.removeAttribute('aria-label'); d.textContent = 'Écart de prix accepté : 1 %, cadenas encore 89 jours.'") == []
    # dans une rangée, une phrase découpée tient en une boîte ; posée en morceaux, elle est signalée
    assert said("d.style.display = 'flex'; write(d, 'Gardés : 14 % (' + keep('5 ATLAS') + ')')") == []
    assert any("défaite" in s for s in said("write(d, 'Gardés : 14 % (', keep('5 ATLAS'), ')')"))
    assert said("d.style.display = ''") == []
    blank.evaluate("write(document.getElementById('d'), 'Hauteur ', keep('365 244'), ' blocs')")
    assert ouvert(blank, "#d") == "Hauteur  blocs" and ouvert(blank, "#d bdi") == "" and "365 244" in garde(blank)
