# Traduction automatique — ce qu'un navigateur n'a pas le droit de réécrire

Auteur : Aziz Mernissi · 14 décembre 2026

Un navigateur sait traduire une page tout seul. Pour cela il **envoie le texte de la page**
à un service de traduction, puis **écrit un autre texte à la place**. Les pages d'un nœud
REGAM sont en français : un lecteur dont le navigateur est réglé sur une autre langue les
voit donc traduites, souvent sans l'avoir demandé.

Le 14 décembre 2026, sur le testnet, la page du portefeuille d'un invité est apparue ainsi :

| Sur la page | Après la traduction du navigateur |
|---|---|
| le jeton `ESSAI` | « TRIAL » sur une ligne, « TEST » sur la suivante |
| `36 547,496598 ESSAI` | « 36 547.496598 TEST » : la virgule est devenue un point, sur ce montant-là seulement |
| « Solde » | « Pay » |
| « Miner » | « Undermine » |

Un acheteur lit un symbole et un montant avant de payer. Ni l'un ni l'autre ne doit changer
entre la chaîne et l'écran. Et la clé d'un portefeuille, quand elle est à l'écran, ne doit
jamais partir vers un service de traduction.

## La règle

Dans les quatre pages servies par un nœud (explorateur, portefeuille, pools, robinet) :

| Ce qui n'est jamais traduit | Exemples |
|---|---|
| La clé à l'écran et son code de contrôle | les 16 groupes, à la création et dans « Revoir ma clé » |
| Le symbole et le nom d'un jeton, d'une collection, d'une pièce | `ESSAI`, `jeton d essai` |
| Un montant, avec son unité | `19,4998 RGC`, `36 547,496598 ESSAI`, `1 000 RGC` |
| Une adresse, entière ou abrégée | `RGabd0fcb4…93f2` |
| Un identifiant, une empreinte, un numéro de réseau | jeton, transaction, bloc, code d'un contrat |
| Le nom d'un contrat et de ses fonctions | `PoolCadenas 1`, `buy(u256)` |
| Dans l'explorateur : hauteurs, heures, compteurs | `#365 244`, `16:33:05` |

Tout le reste, **la prose**, reste traduisible : les titres, les explications, les boutons,
les avertissements. Un lecteur qui ne lit pas le français garde donc l'aide de son
navigateur, avec ses défauts (« Miner » peut toujours devenir « Undermine »). La vraie
réponse à ces défauts est une traduction faite par le projet, qui n'est pas encore écrite.

## Comment

Un seul morceau de script, le même dans les quatre pages : `regam/page_text.py`.

- `keep(texte)` marque une donnée à l'endroit où une phrase est composée :
  `'Tu reçois environ ' + keep('33 288,785578 ESSAI') + '.'`
- `put(élément, …)` et `write(élément, …)` sont **la seule porte** par laquelle un texte entre
  dans une page. Chaque donnée marquée y devient un élément que le traducteur saute :
  `<bdi translate="no" class="notranslate">`. `translate="no"` est la règle de HTML,
  `notranslate` est le nom que le traducteur de Google reconnaît depuis toujours.
- `bdi` garde en plus le sens de lecture de la donnée : dans une phrase traduite vers une
  langue qui s'écrit de droite à gauche (l'arabe), les chiffres d'un montant restent dans
  leur ordre.
- Une phrase découpée reste **une seule boîte** (un `span` autour de ses morceaux), comme le
  texte nu l'était. Sans cela, dans une rangée (`flex`) ou une grille, chaque morceau
  deviendrait une case à part et la phrase se déferait : c'est arrivé à la légende de la
  fiche d'un pool pendant l'écriture de cette protection.
- `plain(texte)` retire les marques pour ce qui n'est pas la page : la question posée avant
  une signature (`confirm`), un attribut, un champ.
- Le choix d'une liste (`option`) ne contient que du texte : s'il porte une donnée, il est
  protégé en entier.
- Les onglets du portefeuille se reconnaissent à leur marque (`data-tab`), plus à leur
  texte : une page traduite garde ses onglets en état de marche.

Les marques sont deux caractères que personne ne tape (zone à usage privé d'Unicode). Un nom
de jeton qui en porterait une reste d'un seul tenant ; une marque jamais fermée protège la
suite du texte (trop, jamais trop peu). Rien n'est jamais écrit comme du HTML, protégé ou non.

## Pour qui modifie une page

1. Aucun `.textContent = …` (sauf pour vider) : `write(élément, …)`.
2. Toute donnée venue de la chaîne ou du lecteur passe par `keep()` quand elle entre dans
   une phrase. Un montant garde son unité dans la même pièce : `keep(amount(v) + ' RGC')`.
3. Un texte donné à `confirm()` passe par `plain()`.
4. La page ne lit jamais son propre texte pour décider quelque chose : un traducteur l'a
   peut-être réécrit.
5. Une donnée se donne avec sa phrase, en une seule chaîne : `'Gardés : ' + keep(x) + '.'`.
   Donnée à part (`el('li', {}, 'Gardés : ', keep(x))`), elle devient une case à part dans
   une rangée.

## Ce que cela garantit, et ce que cela ne garantit pas

- Un traducteur qui respecte `translate="no"` ne réécrit plus aucune de ces données. Les
  services de Google (Chrome) et de Microsoft (Edge) le respectent, d'après les essais
  publiés par le W3C ; le traducteur de Firefox aussi. C'est vérifié ici par les essais
  ci-dessous, avec un traducteur simulé : aucun vrai service de traduction n'est appelé.
- Pour la clé : elle n'est plus proposée à la traduction. Ce que chaque navigateur envoie
  exactement à son service ne se vérifie pas d'ici. La consigne reste donc : ne laisse pas
  le navigateur traduire la page pendant que ta clé est à l'écran, et ne te sers jamais sur
  le mainnet d'une clé affichée sur une page traduite.
- Ce n'est pas une traduction du site. Les montants gardent l'écriture française (espace
  des milliers, virgule décimale) dans toutes les langues.

## Essais

`tests/test_traduction.py` : la forme du texte des quatre pages (une seule porte, pas de
marque en clair, la clé protégée), le morceau de script dans un vrai navigateur, et deux
outils que les autres essais de pages appellent sur leurs vraies pages, sur un vrai réseau
local :

- `laisse(page, mots…)` : ce qui resterait à la merci d'un traducteur (une adresse, un
  identifiant, un montant, un des mots donnés, dans le texte ou dans un libellé), une
  marque restée dans la page, une phrase défaite dans une rangée. Doit être vide.
- `garde(page)` et `ouvert(page, sélecteur)` : ce qui est protégé, et ce qu'un traducteur
  lirait dans un élément donné (rien, pour un nombre sans unité ou un identifiant court).
- `traduit(page)` : un traducteur brutal, qui réécrit lettre par lettre tout ce qu'il a le
  droit de lire. Après lui, les données se lisent toujours et la page marche encore.

Chaque protection a été retirée une par une (106 fautes volontaires, dans les quatre pages
et dans le morceau de script) : chacune fait échouer un essai. Et vingt écrans (dix sur un
écran large, dix sur un téléphone) ont été dessinés par les pages d'avant puis par celles-ci,
sur le même réseau local et avec les mêmes données : neuf sont identiques au pixel ; dans
les onze autres, un caractère au bord d'une donnée bouge de moins d'un pixel (la plus grande
tache qui diffère mesure 17 pixels sur 4 : un tiret). Rien ne change pour l'œil.

Ils sont appelés dans les essais de l'explorateur, du portefeuille (clé, historique, jetons,
contrats, achat et vente, création d'un pool, « Mes pools »), des pools et du robinet.
