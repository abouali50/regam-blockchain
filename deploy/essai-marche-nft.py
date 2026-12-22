"""REGAM Blockchain - essai du marché de pièces uniques (NFT) sur un TESTNET RSVM.

Auteur : Aziz Mernissi

Joue, sur le testnet de ce serveur, le marché d'exemple docs/exemples-rsvm/marche-nft.rsc
(règle CONTRACT_NFTS) avec de vraies transactions :
  1. une collection et deux pièces pour le vendeur (la clé du fonds d'essai) ;
  2. le marché déployé ;
  3. la pièce 1 mise en vente : elle est jointe à l'appel et passe au contrat ;
  4. un acheteur (une clé créée pour l'essai) la paie : la pièce à lui, les RGC au vendeur ;
  5. la pièce 2 mise en vente puis retirée : elle revient au vendeur ;
  6. un prix de zéro : refusé par le contrat, la pièce revient d'elle-même.

    cd /opt/regam-rsvm && python3 deploy/essai-marche-nft.py
    python3 deploy/essai-marche-nft.py --rpc http://127.0.0.1:27603 --key /var/lib/regam-rsvm/faucet.json

JAMAIS LE MAINNET : le script refuse le réseau 7342 et tout réseau sans la règle. Il ne
touche aucun service : il envoie des transactions, comme un portefeuille.
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else ".", ".."))
sys.path.insert(0, os.getcwd())

from regam import KeyPair, nfts, transfer  # noqa: E402
from regam.crypto import format_address  # noqa: E402
from regam.rsvm import contract_address  # noqa: E402
from regam.rsvm.script import compile_script  # noqa: E402
from regam.transaction import (collection_create, contract_call, contract_call_nft,  # noqa: E402
                               contract_deploy, nft_mint)

UNIT = 10 ** 9
MAINNET = 7342


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--rpc", default="http://127.0.0.1:27603")
    ap.add_argument("--key", default="/var/lib/regam-rsvm/faucet.json")
    ap.add_argument("--source", default="docs/exemples-rsvm/marche-nft.rsc")
    args = ap.parse_args()
    rpc = args.rpc.rstrip("/")

    def api(path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        try:
            with urllib.request.urlopen(urllib.request.Request(rpc + path, data=data), timeout=15) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            raise SystemExit(f"\nÉCHEC : refusé par le nœud ({path}) : {json.loads(e.read()).get('error')}")
        except OSError as e:
            raise SystemExit(f"\nÉCHEC : nœud injoignable ({rpc}) : {e}")

    status = api("/status")
    cid = status["chain_id"]
    if cid == MAINNET:
        raise SystemExit("REFUSÉ : ceci est le mainnet (réseau 7342). Cet essai ne tourne que sur un testnet.")
    if not status.get("contract_nfts"):
        raise SystemExit("REFUSÉ : ce réseau n'a pas les pièces uniques dans les contrats (règle CONTRACT_NFTS).")
    print(f"== Testnet {cid}, hauteur {status['height']}, barème de gas n° {status['gas_schedule']}")
    with open(args.key) as f:
        seller = KeyPair.from_seed(bytes.fromhex(json.load(f)["private_key"]))
    buyer = KeyPair.generate()
    fee = int(status["base_fee"]) * 10

    def account(kp):
        return api("/account/" + format_address(kp.address))

    def base():
        return int(api("/status")["base_fee"])

    def send(tx, what):
        api("/tx", {"tx": tx.encode().hex()})
        sender = format_address(tx.sender)
        for _ in range(60):                                  # until its number is consumed
            if api("/account/" + sender)["nonce"] > tx.nonce:
                print(f"   fait : {what}")
                return
            time.sleep(1)
        raise SystemExit(f"\nÉCHEC : « {what} » n'est entrée dans aucun bloc en 60 secondes")

    def run(tx, what, expect=True):
        """A contract transaction: sent, then its receipt read."""
        h = api("/tx", {"tx": tx.encode().hex()})["hash"]
        for _ in range(60):
            try:
                with urllib.request.urlopen(rpc + "/receipt/" + h, timeout=15) as r:
                    rec = json.loads(r.read())
                break
            except urllib.error.HTTPError:
                time.sleep(1)
        else:
            raise SystemExit(f"\nÉCHEC : pas de reçu pour « {what} » en 60 secondes")
        why = bytes.fromhex(rec.get("output") or "").decode("utf-8", "replace") or rec.get("error") or ""
        if rec["success"] != expect:
            raise SystemExit(f"\nÉCHEC : « {what} » : " + ("refusé par le contrat : " + why if expect else "aurait dû être refusé"))
        print(f"   fait : {what}" + ("" if expect else f" -> refusé par le contrat (« {why} »), comme attendu")
              + f" (gas {rec['gas_used']:,})".replace(",", " "))
        return rec

    def nonce(kp):
        return account(kp)["pending_nonce"]

    def owner(number):
        return api(f"/collection/{coll.hex()}/{number}")["owner"]

    def check(cond, what):
        if not cond:
            raise SystemExit(f"\nÉCHEC : {what}")
        print(f"   vérifié : {what}")

    with open(args.source, encoding="utf-8") as f:
        market_code = compile_script(f.read())
    me, him = format_address(seller.address), format_address(buyer.address)

    print("== 1/6 Une collection, deux pièces, et un acheteur avec 20 RGC d'essai")
    n = nonce(seller)
    coll = nfts.collection_id(seller.address, n)
    send(collection_create(seller, "ESSAI", "Essai du marché", n, fee, cid), "collection ESSAI créée")
    send(nft_mint(seller, coll, seller.address, nonce(seller), fee, cid, label="Pièce 1"), "pièce 1 ajoutée")
    send(nft_mint(seller, coll, seller.address, nonce(seller), fee, cid, label="Pièce 2"), "pièce 2 ajoutée")
    send(transfer(seller, buyer.address, 20 * UNIT, nonce(seller), fee, cid), "20 RGC d'essai à l'acheteur")
    first = api(f"/collection/{coll.hex()}")["minted"] - 1   # the numbers of our two pieces
    one, two = first, first + 1
    check(owner(one) == me and owner(two) == me, "les deux pièces sont au vendeur")

    print("== 2/6 Le marché déployé")
    n = nonce(seller)
    market = contract_address(seller.address, n)
    run(contract_deploy(seller, market_code.runtime, n, base(), cid, 1_500_000, market_code.init), "marché déployé")
    at = format_address(market)
    word = int.from_bytes(coll, "big")
    price = 5 * UNIT

    def call(kp, fn, *a, value=0, piece=0, expect=True, what=""):
        data = market_code.call_data(fn, *a)
        if piece:
            tx = contract_call_nft(kp, market, coll, piece, data, nonce(kp), base(), cid, 300_000)
        else:
            tx = contract_call(kp, market, data, nonce(kp), base(), cid, 300_000, value)
        return run(tx, what or fn, expect)

    print("== 3/6 La pièce 1 mise en vente à 5 RGC : elle est jointe à l'appel")
    call(seller, "sell", price, piece=one, what="sell(5 RGC) avec la pièce jointe")
    check(owner(one) == at, "la pièce est passée au contrat")

    print("== 4/6 L'acheteur paie 5 RGC")
    call(buyer, "buy", word, one, value=price - 1, expect=False, what="buy avec 1 unité de moins")
    before = int(account(seller)["balance"])
    call(buyer, "buy", word, one, value=price, what="buy au prix exact")
    check(owner(one) == him, "la pièce est à l'acheteur")
    check(int(account(seller)["balance"]) == before + price, "le vendeur a reçu exactement 5 RGC")
    check(int(api("/contract/" + at)["balance"]) == 0, "le contrat ne garde aucun RGC")

    print("== 5/6 La pièce 2 mise en vente, puis retirée de la vente")
    call(seller, "sell", price, piece=two, what="sell avec la pièce 2 jointe")
    check(owner(two) == at, "la pièce 2 est passée au contrat")
    call(buyer, "withdraw", word, two, expect=False, what="withdraw par un autre que le vendeur")
    call(seller, "withdraw", word, two, what="withdraw par le vendeur")
    check(owner(two) == me, "la pièce 2 est revenue au vendeur")

    print("== 6/6 Un prix de zéro : refusé, la pièce revient d'elle-même")
    call(seller, "sell", 0, piece=two, expect=False, what="sell(0) avec la pièce 2 jointe")
    check(owner(two) == me, "la pièce 2 est toujours au vendeur")

    print("\n" + "=" * 66)
    print(" RÉUSSI : le marché de pièces uniques fonctionne sur ce testnet")
    print(f" Collection : {coll.hex()}")
    print(f" Marché     : {at}")
    print(f" Acheteur   : {him}  (détient la pièce n° {one})")
    print("=" * 66)
    return 0


if __name__ == "__main__":
    sys.exit(main())
