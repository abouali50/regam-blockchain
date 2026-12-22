"""REGAM Blockchain - met une pièce unique (NFT) en vente sur le marché d'un TESTNET RSVM.

Auteur : Aziz Mernissi

Le fonds d'essai ajoute une pièce à sa collection et la met en vente sur le marché, pour
qu'un portefeuille puisse essayer le bouton « Acheter » de l'onglet Marché NFT.

    python3 deploy/essai-vente-nft.py --market RG… --collection <64 caractères> --price 4

JAMAIS LE MAINNET : le script refuse le réseau 7342 et tout réseau sans la règle
CONTRACT_NFTS. Il ne touche aucun service : il envoie deux transactions.
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.getcwd())

from regam import KeyPair, nfts  # noqa: E402
from regam.crypto import format_address, parse_address  # noqa: E402
from regam.rsvm.script import selector_of  # noqa: E402
from regam.transaction import contract_call_nft, nft_mint  # noqa: E402

UNIT = 10 ** 9
MAINNET = 7342


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--rpc", default="http://127.0.0.1:27603")
    ap.add_argument("--key", default="/var/lib/regam-rsvm/faucet.json")
    ap.add_argument("--market", required=True)
    ap.add_argument("--collection", required=True)
    ap.add_argument("--price", type=int, default=4, help="prix en RGC entiers")
    ap.add_argument("--label", default="Pièce à acheter")
    args = ap.parse_args()
    rpc = args.rpc.rstrip("/")

    def api(path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        try:
            with urllib.request.urlopen(urllib.request.Request(rpc + path, data=data), timeout=15) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            raise SystemExit(f"ÉCHEC : refusé par le nœud ({path}) : {json.loads(e.read()).get('error')}")
        except OSError as e:
            raise SystemExit(f"ÉCHEC : nœud injoignable ({rpc}) : {e}")

    status = api("/status")
    chain = status["chain_id"]
    if chain == MAINNET:
        raise SystemExit("REFUSÉ : ceci est le mainnet (réseau 7342). Cet essai ne tourne que sur un testnet.")
    if not status.get("contract_nfts"):
        raise SystemExit("REFUSÉ : ce réseau n'a pas les pièces uniques dans les contrats (règle CONTRACT_NFTS).")
    if args.price <= 0:
        raise SystemExit("REFUSÉ : le prix doit être positif.")
    market, coll = parse_address(args.market), bytes.fromhex(args.collection)
    api("/contract/" + args.market)                         # a contract stands there, or the node refuses
    with open(args.key) as f:
        seller = KeyPair.from_seed(bytes.fromhex(json.load(f)["private_key"]))
    me = format_address(seller.address)
    if api("/collection/" + coll.hex())["creator"] != me:
        raise SystemExit("REFUSÉ : cette collection n'a pas été créée par cette clé.")

    def account():
        return api("/account/" + me)

    def wait(nonce, what):
        for _ in range(60):
            if account()["nonce"] > nonce:
                return
            time.sleep(1)
        raise SystemExit(f"ÉCHEC : « {what} » n'est entrée dans aucun bloc en 60 secondes")

    fee = int(status["base_fee"])
    n = account()["pending_nonce"]
    api("/tx", {"tx": nft_mint(seller, coll, seller.address, n, fee * 10, chain, label=args.label).encode().hex()})
    wait(n, "pièce ajoutée")
    number = api("/collection/" + coll.hex())["minted"]
    if api(f"/collection/{coll.hex()}/{number}")["owner"] != me:
        raise SystemExit("ÉCHEC : la pièce ajoutée n'est pas celle attendue")
    print(f"pièce n° {number} ajoutée (« {args.label} »)")

    data = selector_of("sell(u256)").to_bytes(4, "big") + (args.price * UNIT).to_bytes(32, "big")
    n = account()["pending_nonce"]
    tx = contract_call_nft(seller, market, coll, number, data, n, int(api("/status")["base_fee"]), chain, 300_000)
    h = api("/tx", {"tx": tx.encode().hex()})["hash"]
    wait(n, "mise en vente")
    rec = api("/receipt/" + h)
    if not rec["success"] or api(f"/collection/{coll.hex()}/{number}")["owner"] != args.market:
        raise SystemExit("ÉCHEC : la mise en vente a été refusée par le contrat, la pièce est restée au vendeur")
    print(f"RÉUSSI : la pièce n° {number} est en vente au prix de {args.price} RGC, vendue par {me[:12]}…")
    return 0


if __name__ == "__main__":
    sys.exit(main())
