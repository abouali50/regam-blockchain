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
portefeuille web. Le mineur téléchargé le 8 décembre 2026 (`mineur-v0.9.0`) ne connaît que
la version 1 : après le bloc d'activation il s'arrête sur une erreur et n'envoie plus rien.
Il doit être remplacé par la version 0.9.3 ou une suivante, qui mine avant et après ce bloc
(la 0.9.2 aussi, sauf son fichier pour Mac, qui ne joignait pas le réseau).

## 4. Sur le mainnet : bloc 523 801

Décision d'Aziz Mernissi, le 15 décembre 2026 : sur le mainnet, la règle `POLW2` s'applique à
partir du **bloc 523 801**, premier bloc de l'époque 291. Il est écrit dans
`regam/upgrades.py` et dans `rust/regam-core/src/rules.rs`. Au rythme mesuré de la chaîne
(2,16 secondes par bloc entre les blocs 350 400 et 393 600), il arrive le **vendredi
18 décembre 2026 vers 15 h 40 UTC**.

### Ce qui se passe à ce bloc

- Jusqu'au bloc 523 800, rien ne change : tickets de la version 1, tirage par le hash du
  dernier bloc de l'époque.
- Le bloc 523 801 et les suivants n'acceptent que des tickets de la version 2, et portent
  jusqu'à 64 tickets.
- Le comité de l'époque 291 est celui des candidats de l'époque 290, comme avant. Les deux
  premiers tirages (époques 291 et 292) utilisent une graine que tout le monde peut calculer
  d'avance, parce qu'aucune valeur n'a encore été révélée : personne ne peut l'orienter, et
  tant qu'il y a moins de 201 candidats ils siègent tous, quelle que soit la graine. À
  partir de l'époque 293, la graine contient les valeurs révélées par les tickets.

### Avant ce bloc

1. **Vérifier la version sur une copie du mainnet**, sur un serveur validateur, sans
   toucher au nœud qui tourne (`deploy/verifier-rejeu.sh`) : chaque bloc déjà final doit
   être accepté par la nouvelle version.
2. **Mettre à jour les cinq validateurs, un par un**, plus de 48 heures avant le bloc
   (`docs/MISE-A-JOUR.md`). La passerelle publique et le mineur de Boston sont relancés
   par la même commande. La version installée est la 0.9.2.
3. **Publier le mineur** (Windows, Mac, Linux) et prévenir les mineurs. Il se télécharge
   au même endroit qu'avant (`docs/GUIDE-MINEUR.md`). La version 0.9.2, publiée le
   15 décembre, minait dans les deux versions, mais son fichier pour Mac ne joignait pas
   le réseau (il ne trouvait pas les autorités de certification du Mac) : la 0.9.3 le
   corrige. Les validateurs restent en 0.9.2, leurs règles sont les mêmes.

### Si un validateur n'est pas à jour au bloc 523 801

- **Un seul sur cinq** : la chaîne continue avec les quatre autres (40 voix sur 50, il en
  faut 34). Le validateur en retard reste au bloc 523 800. Après 300 blocs sans vote (dix
  minutes) il est mis à l'écart pour 24 époques (un jour), sans amende, dépôt intact,
  comme un serveur éteint. Mis à jour, il rattrape la chaîne, mine son ticket de la
  version 2 et siège de nouveau à la fin de sa mise à l'écart.
- **Deux sur cinq ou plus** : il reste 30 voix, pas de quorum. La chaîne s'arrête au bloc
  523 800 pour tout le monde, sans rien perdre, et repart toute seule dès qu'un quatrième
  validateur est mis à jour.

Pour repousser le bloc, il faut publier une version qui en écrit un autre et l'installer
sur les cinq validateurs avant le bloc 523 801.

### La répétition de la bascule

Avant d'écrire le bloc, la bascule a été répétée sur des réseaux d'essai qui tournent sous
les règles du mainnet d'aujourd'hui puis passent à la version 2 au premier bloc d'une
époque, pendant qu'ils tournent :

| Essai | Résultat |
| --- | --- |
| Cinq validateurs à dix voix, un mineur qui n'est pas validateur | Aucun arrêt ; les cinq siègent à chaque époque autour du bloc ; tickets de la version 1 avant, de la version 2 après, jamais mélangés ; le mineur 0.9.2 mine des deux côtés |
| Les cinq validateurs mis à jour un par un pendant que la chaîne tourne | La chaîne n'attend jamais ; chacun revote avant le suivant ; la bascule se fait seule au bloc |
| Un validateur sur cinq pas à jour | Voir ci-dessus : il s'arrête au bloc d'avant, est mis à l'écart sans amende, revient après sa mise à jour, sans double vote |
| Deux validateurs sur cinq pas à jour | La chaîne s'arrête au bloc d'avant et repart dès que l'un des deux est à jour |
| Le mineur du 8 décembre (`mineur-v0.9.0`) | Il mine avant le bloc ; après, il s'arrête sur une erreur et n'envoie rien. Son dépôt et ses RGC ne bougent pas |
| Un validateur Rust avec trois validateurs Python | Il passe la bascule, mine les deux formes de ticket, propose et vote des deux côtés, même chaîne |

Ces essais tournent sur une seule machine, avec des époques de quelques secondes et un
petit puzzle. Le puzzle à la taille du mainnet tourne depuis le 14 décembre 2026 sur le
testnet de Paris, qui mine en version 2 depuis son premier bloc. Les fichiers du mineur
pour Windows, Mac et Linux fabriquent, avant d'être publiés, un ticket de chaque forme à la
taille du mainnet (`regam mineur --essai`) et joignent la passerelle du mainnet en HTTPS
avec leurs seuls certificats (`regam mineur --essai-reseau`).

Tests : `tests/test_bascule_polw2.py` (la bascule), `tests/test_rust_validateur.py` (le
validateur Rust), `tests/test_polw2.py` (puzzle, oignons, graine, refus, réseau complet),
`tests/test_mineur.py` (le mineur) et `tests/test_portefeuille.py` (tickets minés dans le
navigateur).
