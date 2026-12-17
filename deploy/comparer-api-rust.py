#!/usr/bin/env python3
"""Pose les mêmes questions à un nœud Python et au nœud Rust qui le suit, et compare les réponses.

    python3 deploy/comparer-api-rust.py http://127.0.0.1:26601 http://127.0.0.1:40123
                                        (le nœud Python)       (le nœud Rust)

Les deux nœuds ne font que répondre : rien n'est envoyé à la chaîne. Les questions : l'état
de la chaîne, le comité, le compte et les informations de minage de chaque validateur et des
comptes vus dans les derniers blocs, et les derniers blocs eux-mêmes.

Chaque valeur que les deux nœuds donnent doit être la même, sauf ce qui dépend du nœud
lui-même : s'il est validateur, ses pairs, les durées qu'il mesure. Un champ qu'un seul des
deux donne n'est pas une valeur différente : le nœud Rust répond comme la dernière version
du nœud Python, et un nœud Python d'une version plus ancienne a moins de champs. Ces champs
sont listés à part, sans être comptés comme des écarts.

Deux champs d'un bloc dépendent aussi du nœud qui répond :
- la racine des reçus qu'un nœud a calculée en exécutant le bloc (`receipts_root_rsvm`) : un
  nœud relancé ne l'a pas pour les blocs d'avant sa reprise, il répond « rien ». Elle n'est
  comparée que si les deux nœuds la donnent. (La racine inscrite dans l'en-tête, `rsvm_root`,
  est toujours comparée.)
- les signataires (`signers`) : chaque nœud garde le certificat qu'il a formé lui-même, avec
  les premiers votes qui lui ont fait un quorum, et y ajoute les votes que le bloc suivant
  porte. Deux nœuds peuvent donc relever des signataires différents pour un même bloc, le
  plus souvent quand des nœuds viennent d'être relancés. Ces blocs sont dits à part, sans
  être comptés comme des écarts.
- `counted_signers` du DERNIER bloc seulement (la pointe : les votes que chaque nœud a
  vérifiés un par un en les recevant). Pour tout bloc plus ancien, ce sont les votes que
  porte le bloc suivant, couverts par son empreinte : ils doivent être exactement les
  mêmes, et toute différence est un écart.

La chaîne avance pendant qu'on interroge : une série de questions n'est retenue que si les
deux nœuds étaient au même bloc au début et à la fin ; sinon elle est refaite.

Sortie : 0 si une série complète donne les mêmes valeurs, 1 s'il reste des valeurs
différentes, 2 si aucune série n'a pu être faite sur un bloc stable. N'utilise que la
bibliothèque standard.

Auteur : Aziz Mernissi
"""
import json
import sys
import time
import urllib.error
import urllib.request

OWN = {"is_validator", "peers", "known_addresses", "version"}   # what depends on the node itself
MEASURED = {"exec_ms", "gas_used", "exec_source"}       # timings a node takes for itself
BLOCKS = 30                                             # blocks asked for, from the tip down


def get(base, path):
    try:
        with urllib.request.urlopen(base + path, timeout=10) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def gaps(a, b, where, differ, only_a, only_b):
    """Walk two answers: `differ` gets the fields both have with another value,
    `only_a` and `only_b` the fields a single one has."""
    if isinstance(a, dict) and isinstance(b, dict):
        for key in a:
            if key in b:
                gaps(a[key], b[key], f"{where}.{key}", differ, only_a, only_b)
            else:
                only_a.add(f"{where}.{key}")
        only_b.update(f"{where}.{key}" for key in b if key not in a)
    elif isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        for x, y in zip(a, b):
            gaps(x, y, where + "[]", differ, only_a, only_b)
    elif a != b or type(a) is not type(b):
        differ.append((where, a, b))


class Series:
    """One series of questions to both nodes."""

    def __init__(self, py, rs):
        self.py, self.rs = py, rs
        self.compared = 0
        self.differ = []                       # (question, field, Python's value, Rust's value)
        self.only_python, self.only_rust = set(), set()
        self.certificates = []                 # blocks whose signers the two nodes noted differently
        self.top = 1 << 62                     # the tip of the series (set by run)

    def same(self, path, own=()):
        """Ask both; returns the Rust node's answer when it is a good one."""
        a, b = get(self.py, path), get(self.rs, path)
        self.compared += 1
        if a == b:
            return json.loads(b[1]) if b[0] == 200 else {}
        if a[0] != b[0]:
            self.differ.append((path, "statut HTTP", a[0], b[0]))
            return {}
        try:
            ja, jb = json.loads(a[1]), json.loads(b[1])
        except ValueError:
            self.differ.append((path, "réponse", a[1][:60].decode("utf-8", "replace"),
                                b[1][:60].decode("utf-8", "replace")))
            return {}
        if isinstance(ja, dict) and isinstance(jb, dict):
            for name in own:
                ja.pop(name, None)
                jb.pop(name, None)
            if path.startswith("/block/"):
                # computed by a node that executed the block in this run: one that read it
                # from its base at start has none to give
                if ja.get("receipts_root_rsvm") is None or jb.get("receipts_root_rsvm") is None:
                    ja.pop("receipts_root_rsvm", None)
                    jb.pop("receipts_root_rsvm", None)
                # each node keeps the certificate it formed itself
                if ja.get("signers") and jb.get("signers") and ja["signers"] != jb["signers"]:
                    self.certificates.append(path.rsplit("/", 1)[1])
                    del ja["signers"], jb["signers"]
                # the votes counted for the tip are those each node checked as they came;
                # below it, those the next block carries, covered by its hash: compared
                # strictly (a difference there is a difference)
                tip = int(path.rsplit("/", 1)[1]) >= self.top
                if tip and "counted_signers" in ja and "counted_signers" in jb \
                        and ja["counted_signers"] != jb["counted_signers"]:
                    if path.rsplit("/", 1)[1] not in self.certificates:
                        self.certificates.append(path.rsplit("/", 1)[1])
                    del ja["counted_signers"], jb["counted_signers"]
        differ = []
        gaps(ja, jb, path.split("/")[1], differ, self.only_python, self.only_rust)
        self.differ += [(path, field.split(".", 1)[-1], x, y) for field, x, y in differ]
        return json.loads(b[1]) if b[0] == 200 else {}

    def run(self):
        """None if the chain moved meanwhile, else the height the questions were asked at."""
        start = [json.loads(get(node, "/status")[1]) for node in (self.rs, self.py)]
        if start[0]["height"] != start[1]["height"]:
            return None
        top = start[0]["height"]
        self.top = top
        self.same("/status", OWN)
        committee = self.same("/validators")
        addresses = [v["address"] for v in committee.get("validators", [])]
        addresses += [v["address"] for v in committee.get("excluded", [])]
        for height in range(top - 1, max(top - 1 - BLOCKS, 0), -1):
            if get(self.rs, f"/block/{height}")[0] != 200:
                break                                    # the Rust node holds no older block: it says so
            block = self.same(f"/block/{height}", MEASURED)
            if not block:
                break
            addresses.append(block["proposer"])
            for tx in block["txs"]:
                addresses += [tx["from"], tx["to"]]
        self.same(f"/block/{top + 1000}")                # no such block: the same refusal
        self.same("/account/RG00")                       # not an address: the same refusal
        for address in list(dict.fromkeys(addresses))[:40]:
            self.same(f"/account/{address}")
            self.same(f"/mining/{address}")
        end = [json.loads(get(node, "/status")[1])["height"] for node in (self.rs, self.py)]
        return top if end == [top, top] else None


def short(value):
    text = json.dumps(value, ensure_ascii=False)
    return text if len(text) <= 70 else text[:67] + "..."


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    py, rs = (url.rstrip("/") for url in sys.argv[1:])
    last = None
    for attempt in range(20):
        if attempt:
            time.sleep(0.5)
        series = Series(py, rs)
        try:
            top = series.run()
        except (OSError, ValueError, KeyError) as e:
            print(f"API : un des deux nœuds ne répond pas ({e})")
            return 2
        if top is None:
            continue
        last = (top, series)
        if not series.differ or attempt >= 6:
            break
    if last is None:
        print("API : aucune série de questions n'a pu être faite sur un bloc stable")
        return 2
    top, series = last
    if series.differ:
        print(f"API : {len(series.differ)} valeurs différentes dans {series.compared} réponses au bloc {top}")
        for path, field, a, b in series.differ[:12]:
            print(f"  {path} : {field} : Python {short(a)}, Rust {short(b)}")
        return 1
    if series.certificates:
        blocks = ", ".join(sorted(set(series.certificates), key=int))
        print(f"API : {series.compared} réponses comparées au bloc {top} : les mêmes valeurs ; seuls diffèrent les "
              f"signataires relevés pour {len(set(series.certificates))} bloc(s) ({blocks}) : chaque nœud garde le "
              "certificat qu'il a formé lui-même")
    elif not series.only_rust and not series.only_python:
        print(f"API : {series.compared} réponses comparées au bloc {top}, les mêmes pour le nœud Python et "
              f"le nœud Rust")
        return 0
    if not series.only_rust and not series.only_python:
        return 0
    if not series.certificates:
        print(f"API : {series.compared} réponses comparées au bloc {top} : les mêmes valeurs dans tous les champs "
              f"que les deux nœuds donnent")
    if series.only_rust:
        print("API : champs que le nœud Python de ce serveur ne donne pas (son code est d'une version plus "
              "ancienne) : " + ", ".join(sorted(series.only_rust)))
    if series.only_python:
        print("API : champs que le nœud Rust ne donne pas : " + ", ".join(sorted(series.only_python)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
