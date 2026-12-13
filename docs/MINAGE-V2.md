# Minage, version 2 : le puzzle définitif et la graine du tirage

Auteur : Aziz Mernissi · 13 décembre 2026 · règle `POLW2` (`regam/upgrades.py`)

Cette version répond aux deux questions que le white paper laissait ouvertes (chapitre 10,
points 1 et 9 du chapitre 15) : un puzzle **rapide à vérifier**, et une **graine du tirage
que personne ne peut choisir**. Les deux passent par le ticket de minage, et entrent donc
ensemble, avec une seule règle.

**État : écrite et testée, pas programmée sur le mainnet.** Comme les contrats, elle doit
d'abord tourner sur un réseau d'essai ; ensuite seulement, un bloc d'activation sera
choisi et écrit dans `upgrades.py`, et les cinq validateurs mis à jour avant ce bloc.

## 1. Le puzzle : Equihash

| | Version 1 (aujourd'hui) | Version 2 (POLW2) |
| --- | --- | --- |
| Fonction | scrypt, 16 Mo | Equihash, n = 96, k = 5 (BLAKE2b) |
| Résoudre | 2 à 6 s | environ 1 s sur un PC (Python et navigateur), un peu plus sur un téléphone |
| Vérifier | environ 45 ms | environ 23 µs (2 000 fois moins) |
| Tickets par bloc | 8 (14 400 par époque) | 64 (115 200 par époque) |

Le mineur remplit une liste de 131 072 empreintes BLAKE2b, puis la trie en cinq passes
(algorithme de Wagner) pour trouver **32 indices dont les empreintes s'annulent** (leur
XOR vaut zéro), avec les règles d'Equihash : dans chaque sous-arbre de 2^r indices, les
r × 16 premiers bits du XOR sont nuls, et la moitié gauche commence par le plus petit
indice. Le nœud qui vérifie ne recalcule que 32 empreintes.

- L'instance dépend de la graine de l'époque, de **l'adresse** du mineur et d'un nonce :
  une solution ne sert qu'à une identité, une seule époque.
- Toute solution est acceptée : une instance est le travail. Une instance sur six
  environ n'a pas de solution ; le mineur passe alors au nonce suivant.
- La taille suit la genèse : 16 bits par collision sur le mainnet (`puzzle_log_n + 2`).
- Un ticket par identité et par époque, comme avant : une machine plus rapide ne gagne
  rien de plus.

Mesures du 13 décembre 2026 : 0,9 s pour résoudre et 23 µs pour vérifier en Python ; 1,1 à
1,4 s pour résoudre dans Chromium (onglet « Miner » du portefeuille), et les solutions du
navigateur sont acceptées par le code Python.

## 2. La graine du tirage : des oignons de hachage

Avant POLW2, le comité de l'époque suivante est tiré avec le hash du dernier bloc de
l'époque. Son proposeur choisit le contenu de ce bloc : il peut en essayer plusieurs et
garder celui dont le tirage l'avantage. Les fonctions aléatoires vérifiables (VRF)
post-quantiques ne sont pas encore mûres ; POLW2 n'utilise donc que des fonctions de
hachage, comme le RANDAO d'Ethereum.

1. **Ancre.** Le premier ticket d'un mineur porte la fin d'une chaîne de 65 536 hachages
   partant d'un secret tiré de sa clé et de l'époque. Rien d'autre à garder : le mineur
   recalcule tout depuis sa clé.
2. **Révélation.** À chaque époque suivante, son ticket montre la valeur d'avant dans la
   chaîne : un hachage de cette valeur doit redonner celle de la fois précédente. Chaque
   valeur est fixée par l'ancre ; le mineur peut seulement la montrer ou la garder.
3. **Mélange.** Les valeurs de l'époque sont combinées par XOR (l'ordre des tickets ne
   compte pas), puis la graine avance : `graine = h(graine précédente, époque, mélange)`.
   Elle tire le comité de l'époque suivante. **Aucun hash de bloc n'y entre.**
4. **Nouvelle ancre** quand la chaîne est usée (plus de sept ans) ou après plus d'une
   semaine sans révélation : ce ticket-là n'ajoute rien, le suivant révèle de nouveau.

Ce qui reste (et que le white paper dit) : un mineur peut **taire** sa valeur, il perd alors
sa part du pool de l'époque ; les proposeurs des derniers blocs d'une époque peuvent
**laisser de côté** un ticket arrivé à la toute fin. Avec k telles possibilités, un attaquant
choisit le meilleur de 2^k tirages, rien de plus. Les mineurs honnêtes envoient leur ticket
dans les premières minutes de l'époque.

Aujourd'hui, le tirage ne joue pas : tous les candidats siègent jusqu'à 201. La graine sera
prête le jour où le réseau dépassera ce nombre, et pour les shards.

## 3. Le ticket

| Champ | Version 1 | Version 2 |
| --- | --- | --- |
| époque | 8 octets | 8 octets |
| preuve du puzzle | nonce, 8 octets | nonce 8 + solution 68 octets |
| part de la graine | — | mode 1 octet (0 révélation, 1 ancre) + valeur 32 octets |
| candidat au comité | 1 octet | 1 octet |
| **total** | **17 octets** | **118 octets** |

À partir du bloc d'activation, seuls les tickets de la version 2 sont acceptés. Tous les
mineurs du code savent déjà produire les deux formes, selon ce que dit le nœud
(`GET /mining/<adresse>` : `puzzle.version`, `onion`) : le logiciel `regam mineur`, la
commande `regam mine`, les validateurs (minage intégré) et l'onglet « Miner » du
portefeuille web. Les mineurs téléchargés avant cette version devront être remplacés par
la nouvelle version avant l'activation.

## 4. Avant d'activer sur le mainnet

1. Fusionner la branche, mettre à jour le testnet RSVM de Paris (`RSVM_RESET=1` : ses tickets
   sont de la version 1) et le laisser miner quelques jours en version 2.
2. Publier une nouvelle version du mineur (exécutables Windows, Mac, Linux).
3. Choisir un bloc d'activation qui ouvre une époque, à plus de 48 heures, l'écrire dans
   `upgrades.py`, puis mettre à jour les cinq validateurs un par un avant ce bloc.

Tests : `tests/test_polw2.py` (puzzle, oignons, graine, refus, réseau complet) et
`tests/test_portefeuille.py` (tickets minés dans le navigateur).
