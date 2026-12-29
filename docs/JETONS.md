# Jetons natifs de REGAM

Auteur : Aziz Mernissi — décisions du 9 décembre 2026.

Un jeton natif est créé et déplacé par des transactions de la chaîne elle-même. Aucun
programme n'est exécuté : les règles sont les mêmes pour tous les jetons, vérifiées par
chaque nœud, et les jetons sont inscrits dans la racine d'état comme les comptes.

## Ce qui est décidé

| Point | Décision |
|---|---|
| Frais de création | 0,1 RGC par jeton, détruits en totalité, en plus des frais du bloc. Montant modifiable plus tard, à partir d'un bloc choisi (voir « Frais de création ») |
| Qui peut créer | tout le monde, sans autorisation |
| Premier jeton | un jeton de test, sur un réseau de test |
| Destruction des NFT | autorisée, par leur propriétaire seulement |

Confirmé par Aziz Mernissi le 10 décembre 2026 :

| Point | Décision |
|---|---|
| Quantité d'un jeton | fixe par défaut ; « ouverte » seulement si le créateur le demande à la création |
| Qui peut émettre | le créateur du jeton, lui seul, et seulement si le jeton est ouvert |
| Fermer l'émission | possible à tout moment par le créateur ; définitif, sans retour |
| Destruction d'un jeton | chaque détenteur peut détruire ce qu'il détient, jamais ce que détient un autre |
| Frais d'une collection | 0,1 RGC détruits à la création, comme pour un jeton ; ajouter une pièce ne coûte que les frais du bloc |
| Qui ajoute des pièces | le créateur de la collection, lui seul, tant qu'il ne l'a pas fermée (fermeture définitive) |
| Contenu d'une pièce | une empreinte de document (32 octets) et un libellé (96 octets), écrits une fois, jamais modifiés |
| Reprise d'une pièce | impossible : une fois donnée, le créateur n'a plus aucun droit sur elle |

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

## Étape 2 (faite, sur la branche `fonction/jetons-natifs`)

Un jeton naît **fermé** (quantité fixe, pour toujours) ou **ouvert**. Sa fiche le dit, et
tout le monde peut la lire : celui qui reçoit un jeton sait si sa quantité peut augmenter.

- `TOKEN_MINT` : le créateur d'un jeton ouvert émet de nouvelles unités vers une adresse.
  Personne d'autre ne le peut, même un gros détenteur. Un jeton fermé ne peut jamais être émis.
- `TOKEN_BURN` : un détenteur détruit des unités qu'il détient ; la quantité totale baisse
  d'autant. On ne peut pas détruire les jetons d'un autre.
- `TOKEN_CLOSE` : le créateur ferme l'émission. C'est définitif : le jeton devient à
  quantité fixe et ne peut plus être rouvert.

La somme des soldes d'un jeton est toujours égale à sa quantité totale (vérifié par les
tests à chaque opération). Ces trois transactions coûtent les frais du bloc, en REGAM.

```
regam token-create --key ma-cle.json --symbol TEST --name "Jeton de test" --supply 1000 --open
regam token-mint   --key ma-cle.json --token <identifiant> --to RG… --amount 500
regam token-burn   --key ma-cle.json --token <identifiant> --amount 120
regam token-close  --key ma-cle.json --token <identifiant>
```

`GET /token/<identifiant>` indique `"open": true` ou `false`.

## Étape 3 (faite, sur la branche `fonction/jetons-natifs`)

Une **collection** est une série numérotée de **pièces uniques** (NFT). Chaque pièce a un
seul propriétaire à la fois.

- `COLLECTION_CREATE` : crée une collection (symbole, nom). 0,1 RGC détruits.
- `NFT_MINT` : le créateur ajoute une pièce et désigne son propriétaire. Les pièces sont
  numérotées 1, 2, 3… dans l'ordre ; le numéro d'une pièce détruite n'est jamais redonné.
- `NFT_TRANSFER` : le propriétaire donne sa pièce à une autre adresse.
- `NFT_BURN` : le propriétaire détruit sa pièce. Personne d'autre ne le peut, pas même le
  créateur de la collection.
- `COLLECTION_CLOSE` : le créateur ferme la collection, pour toujours.

Une pièce peut porter l'**empreinte d'un document** (SHA-256 d'un fichier gardé ailleurs)
et un libellé. Celui qui détient le document peut vérifier qu'il correspond à la pièce :
c'est la base d'une certification de documents (acte, diplôme, titre).

```
regam collection-create --key ma-cle.json --symbol ACTES --name "Actes de test"
regam nft-mint          --key ma-cle.json --collection <identifiant> --to RG… --label "Acte n° 1" --file acte.pdf
regam nft-send          --key ma-cle.json --collection <identifiant> --number 1 --to RG…
regam nft-burn          --key ma-cle.json --collection <identifiant> --number 1
regam collection-close  --key ma-cle.json --collection <identifiant>
regam collection        --collection <identifiant> [--number 1]
```

RPC : `GET /collection/<identifiant>` et `GET /collection/<identifiant>/<numéro>`.


## Étape 4 (faite, sur la branche `fonction/jetons-natifs`)

Le portefeuille et l'explorateur montrent les jetons et les pièces.

- **Portefeuille** (`/portefeuille`) : un onglet « Jetons » apparaît dès que le réseau a les
  jetons (jamais avant l'activation). Il liste les jetons détenus avec leur solde, et les
  pièces avec leur numéro, leur libellé et leur empreinte. On peut y envoyer un jeton et
  donner une pièce ; chaque opération est montrée en entier avant d'être signée.
  Créer un jeton, en émettre, détruire, fermer : par la ligne de commande pour l'instant.
- **Explorateur** : les transactions de jetons et de pièces sont nommées (création, envoi,
  émission, destruction, don…), avec le jeton ou la collection concernés.
- **Historique du portefeuille** : un jeton reçu ou une pièce reçue y figure ; aucun montant
  en REGAM n'est affiché pour une opération qui ne déplace pas de REGAM.

Pour savoir ce qu'une adresse détient, le nœud tient un index de ce qu'elle a reçu
(`GET /assets/<adresse>`). Cet index dit seulement où chercher : les soldes et les
propriétaires sont toujours lus dans l'état du réseau. Il est reconstruit par le rejeu,
comme l'index de l'historique, et la liste est limitée à cent jetons et cent pièces.

`GET /status` indique `"tokens": true` quand la règle est en vigueur.

N'importe qui peut créer un jeton et lui donner n'importe quel nom : le portefeuille affiche
donc toujours l'identifiant du jeton, seul moyen de distinguer un vrai d'une imitation.

## Frais de création (décidé le 10 décembre 2026)

Créer un jeton ou une collection détruit **0,1 RGC**, en plus des frais du bloc.
Le montant de la veille (100 RGC) est abandonné : la chaîne compte en REGAM et ne
connaît pas le prix du REGAM, donc un montant élevé deviendrait un obstacle si la
monnaie prend de la valeur.

Le montant peut être changé plus tard, sans toucher aux blocs déjà produits :

- le changement s'écrit dans `regam/upgrades.py` (`CREATE_FEE_CHANGES`), pour un réseau
  donné, sous la forme « à partir du bloc N, les frais valent X » ;
- tous les validateurs doivent avoir la nouvelle version **avant** le bloc N ;
- les blocs d'avant N se relisent avec les frais de leur époque ;
- `GET /status` donne `create_fee`, les frais appliqués au prochain bloc ; les
  commandes `token-create` et `collection-create` affichent ce montant réel.

Les frais ordinaires d'un bloc (0,0001 RGC au minimum) ne changent pas.

## Activation

Décidé le 10 décembre 2026 : la règle `TOKENS` (`regam/upgrades.py`) commence sur le
mainnet au **bloc 300 601**, premier bloc de l'époque 167. Avant ce bloc, ces
transactions y sont refusées exactement comme avant, et la racine d'état est inchangée :
le rejeu des blocs 1 à 208 251 avec ce code (`deploy/verifier-rejeu.sh`, serveur de
Paris, 10 décembre) retrouve la même pointe et la même racine.

Les quatre validateurs d'alors devaient tourner avec cette version avant le bloc 300 601 ;
la règle est active depuis.
Un réseau neuf (test) a la règle dès le premier bloc.

## Suite

5. Relecture de sécurité, rejeu complet du mainnet, puis choix de la hauteur d'activation.

Relecture du 10 décembre 2026 (code de consensus : `state.py`, `transaction.py`,
`tokens.py`, `nfts.py`, `executor.py`) : un constat mineur corrigé (une collection
pleine restait impossible à fermer). Reste à faire : le rejeu du mainnet sur un
serveur (`deploy/verifier-rejeu.sh`), puis le choix de la hauteur par Aziz Mernissi.
