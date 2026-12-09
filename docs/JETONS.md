# Jetons natifs de REGAM

Auteur : Aziz Mernissi — décisions du 9 décembre 2026.

Un jeton natif est créé et déplacé par des transactions de la chaîne elle-même. Aucun
programme n'est exécuté : les règles sont les mêmes pour tous les jetons, vérifiées par
chaque nœud, et les jetons sont inscrits dans la racine d'état comme les comptes.

## Ce qui est décidé

| Point | Décision |
|---|---|
| Frais de création | 100 REGAM par jeton, détruits en totalité, en plus des frais du bloc |
| Qui peut créer | tout le monde, sans autorisation |
| Premier jeton | un jeton de test, sur un réseau de test |
| Destruction des NFT | autorisée, par leur propriétaire seulement |

## Étape 1 (faite, sur la branche `fonction/jetons-natifs`)

- `TOKEN_CREATE` : crée un jeton (symbole, nom, décimales) ; toute la quantité est
  créditée au créateur. L'identifiant du jeton est le hachage du créateur et du compteur
  de sa transaction : unique, impossible à choisir ou à reprendre. Deux jetons peuvent
  porter le même symbole : seul l'identifiant fait foi.
- `TOKEN_TRANSFER` : envoie des unités d'un jeton à une adresse. Recevoir un jeton
  n'exige pas d'avoir des REGAM ; en envoyer coûte les frais du bloc, en REGAM.

```
regam token-create --key ma-cle.json --symbol TEST --name "Jeton de test" --supply "1 000 000"
regam token-send   --key ma-cle.json --token <identifiant> --to RG… --amount 250,5
regam token        --token <identifiant> [--address RG…]
```

RPC : `GET /token/<identifiant>` et `GET /token/<identifiant>/<adresse>`.

## Activation

La règle `TOKENS` (`regam/upgrades.py`) n'est **pas** active sur le mainnet : tant qu'une
hauteur n'y est pas écrite, ces transactions y sont refusées exactement comme avant, et la
racine d'état d'une chaîne sans jeton est inchangée. Un réseau neuf (test) l'a dès le
premier bloc.

## Suite

2. Émission et destruction (`TOKEN_MINT`, `TOKEN_BURN`).
3. Collections et NFT (`COLLECTION_CREATE`, `NFT_MINT`, `NFT_TRANSFER`, destruction).
4. Portefeuille et explorateur : voir, envoyer, créer.
5. Relecture de sécurité, rejeu complet du mainnet, puis choix de la hauteur d'activation.
