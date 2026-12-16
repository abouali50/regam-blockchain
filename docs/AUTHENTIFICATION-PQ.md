# Preuve post-quantique de l'identité des nœuds

Auteur : Aziz Mernissi

Version 0.9.5. Code : `regam/pqauth.py`, `regam/noise.py`, `regam/p2p.py` (Python) ;
`rust/regam-noeud/src/pqauth.rs`, `noise.rs`, `wire.rs` (Rust).

La version 0.9.4 a introduit cette preuve. Une relecture indépendante a conclu qu'elle
ne devait pas être installée telle quelle. La 0.9.5 en est la version corrigée : ce
document décrit la 0.9.5, et la section « Ce qui a changé depuis la 0.9.4 » dit quoi.
**La 0.9.4 ne doit être installée nulle part.**

## Le problème

Deux nœuds REGAM se parlent par un lien chiffré (`regam/noise.py`). Ce lien protège déjà
le **contenu** contre un ordinateur quantique : ses clés de session mêlent X25519 et
ML-KEM-768.

Il restait un point faible : un nœud prouvait **qui il est** avec une seule clé, sa clé
de nœud X25519 (`node_key.json`). Un ordinateur quantique retrouverait la clé privée
X25519 à partir de la clé publique, et la clé publique d'un nœud est connue de tous. Il
pourrait alors se faire passer pour ce nœud pendant une connexion en direct.

Ce que cet attaquant ne pouvait déjà pas faire, et ne peut toujours pas : lire le trafic,
ni fabriquer un bloc, un vote ou une transaction. Chacun est signé en ML-DSA-65 et vérifié
à l'arrivée, quel que soit le lien par lequel il arrive.

## Ce que la preuve garantit, et à quelles conditions

Chaque nœud a une seconde clé de réseau, ML-DSA-65 (`node_pq_key.json`), et la prouve à
chaque connexion. **La garantie obtenue dépend de deux choses que l'opérateur décide** :
le réglage `pq_auth` du nœud, et la façon dont il a obtenu l'empreinte de chaque pair.

| Réglage | Empreinte du pair | Ce qui est garanti face à un attaquant qui a la clé X25519 du pair |
| --- | --- | --- |
| `learn` | n'importe | **Rien de plus qu'avant, et rien de moins.** L'attaquant se présente sans preuve, comme un nœud d'une version d'avant, et il est accepté. `learn` sert à mettre le réseau à jour, pas à le protéger ; en échange, il ne refuse aucun pair |
| `pinned` | aucune retenue | Rien : un pair jamais vu, ou jamais retenu, est accepté sans preuve |
| `pinned` | apprise à la première connexion | Protégé, **si** la première connexion était bien avec le vrai pair. Un attaquant présent ce jour-là avec la clé X25519 aurait pu faire retenir sa propre clé (confiance au premier contact) |
| `pinned` | fixée d'après la fiche signée du pair | **Protégé.** Il faut casser ML-DSA-65, ou voler un fichier sur un serveur |
| `required` | fixée d'après la fiche signée | Protégé, et tout nœud sans preuve est refusé (un réseau entièrement à jour) |

La garantie visée — pour se faire passer pour un validateur il faut casser X25519 **et**
ML-DSA-65 — n'est donc atteinte que dans les deux dernières lignes : **tous les
validateurs à jour, les vingt empreintes vérifiées et fixées d'après les fiches, puis
`pinned`**. Avant cela, la preuve est échangée et vérifiée, mais on peut la contourner
en s'en passant.

Ce que la preuve ne fait dans aucun cas :

- elle ne protège pas contre le **vol** des fichiers d'un serveur : celui qui lit le
  dossier d'un nœud a ses deux clés ;
- elle ne change rien à ce qui protège le registre (les signatures des blocs, des votes et
  des transactions) ;
- elle n'a fait l'objet d'**aucune analyse formelle** ni d'un audit par un cryptographe.
  Les deux implémentations se vérifient l'une l'autre et suivent la spécification
  ci-dessous octet pour octet ; cela montre qu'elles font ce qui est écrit, pas que ce
  qui est écrit est sûr.

## La poignée de main

Nom : `Noise_XXhfs_25519+MLKEM768_ChaChaPoly_BLAKE2b`. C'est le motif XX du *Noise
Protocol Framework* (révision 34) avec l'extension « hfs » (*hybrid forward secrecy*) :
deux jetons de plus, `e1` et `ekem1`, pour l'échange ML-KEM-768.

```
-> e, e1
<- e, ee, ekem1, s, es
-> s, se
```

| Jeton | Ce qui est envoyé | Ce qui est mêlé à l'état |
| --- | --- | --- |
| `e` | la clé publique X25519 jetable, en clair | MixHash(clé) |
| `e1` | la clé publique ML-KEM-768 jetable de celui qui appelle | EncryptAndHash(clé) |
| `ee` | rien | MixKey(X25519(e, e')) |
| `ekem1` | le chiffré ML-KEM : celui qui répond encapsule vers `e1` | EncryptAndHash(chiffré), puis MixKey(secret) |
| `s` | la clé publique X25519 statique (la clé de nœud), chiffrée | EncryptAndHash(clé) |
| `es`, `se` | rien | MixKey(X25519(…)) |

Chaque message finit par sa charge utile, chiffrée : EncryptAndHash(charge). Le prologue
est `"regam/p2p/1"` suivi de l'empreinte de la genèse : un nœud d'un autre réseau ne
peut pas finir la poignée de main. Le détail de chaque opération (h, ck, HKDF, nonce) est
écrit en tête de `rust/verifier_poignee_hybride.py`, qui l'exécute.

Tailles : message 1, 1 216 octets ; message 2, 6 463 ; message 3, 5 327.

## La preuve

Elle est la charge utile du message 2 pour celui qui répond, du message 3 pour celui qui
appelle : le message où chacun envoie sa clé de nœud.

```
version (1 octet, 0x01) | clé publique ML-DSA-65 (1 953 octets) | signature (3 309 octets)
```

soit 5 263 octets. La signature porte sur
`BLAKE2b-256(personnalisation "regam/p2p/pq1", rôle | h | clé de nœud)` :

1. le **rôle** du signataire, un octet : 0x01 s'il appelle, 0x00 s'il répond ;
2. **h**, 64 octets : l'empreinte de tout ce qui a été échangé dans **cette** poignée de
   main, juste avant le chiffrement de la charge — les clés jetables des deux côtés, la
   clé et le chiffré ML-KEM, le réseau, la clé de nœud chiffrée ;
3. la **clé de nœud X25519** du signataire.

Conséquences : une preuve enregistrée dans une connexion ne sert dans aucune autre ; un
intermédiaire qui change un octet fait signer deux empreintes différentes aux deux côtés ;
la preuve de l'un ne vaut ni pour l'autre rôle, ni pour une autre clé de nœud.

L'**empreinte** d'une clé ML-DSA, 32 octets :
`BLAKE2b-256(personnalisation "regam/p2p/pqid", clé publique)`.

Une charge qui n'est pas une preuve valide (mauvaise taille, mauvaise version, signature
fausse) fait échouer la poignée de main. Elle n'est jamais comptée comme « pas de preuve ».
La poignée de main est toujours jouée jusqu'au bout avant toute décision : un pair refusé
voit une connexion qui se ferme, et aucune faute n'est comptée contre lui.

## Ce qu'un nœud décide d'un pair

Trois cas sont à distinguer :

- une **preuve invalide** (mauvaise taille, clé qui ne se lit pas, signature fausse) :
  la poignée de main échoue, quel que soit le réglage. Aucun nœud honnête n'en envoie ;
- **aucune preuve** : ce qu'envoie un nœud d'une version d'avant ;
- une **preuve valide d'une autre clé** que celle retenue pour cette clé de nœud.

Pour les deux derniers, une seule règle, la même dans les deux implémentations
(`pqauth.decide`), appliquée une fois la preuve vérifiée :

| Le pair… | Empreinte retenue pour lui | `learn` | `pinned` | `required` |
| --- | --- | --- | --- | --- |
| prouve une clé | aucune | accepté | accepté | accepté |
| prouve la clé retenue | oui | accepté | accepté | accepté |
| prouve **une autre** clé | oui | accepté, une ligne au journal ; l'empreinte retenue ne change pas | **refusé** | **refusé** |
| ne prouve rien | aucune | accepté | accepté | refusé |
| ne prouve rien | oui | accepté, une ligne au journal | **refusé** | refusé |

Les dix-huit cas (trois réglages ; une empreinte retenue ou non ; rien de prouvé, la clé
retenue, une autre clé) sont dans les vecteurs que les deux langages lisent
(`rust/vecteurs_reseau.py`, section `admissions`).

**`learn` ne refuse personne.** Dans la 0.9.4, un pair qui prouvait une autre clé que
celle retenue était refusé même en `learn`. Ce refus n'arrêtait aucun attaquant : il lui
suffit de n'envoyer aucune preuve, et `learn` l'accepte (ligne suivante du tableau). Il
ne pouvait qu'écarter un nœud honnête qui a perdu son fichier de clé — et deux
validateurs écartés sur cinq arrêtent la chaîne. Dans la 0.9.5, un nœud en `learn` se
conduit donc, pour tout pair honnête, exactement comme un nœud de la version d'avant : il
observe, retient, écrit ce qu'il voit d'anormal, et ne ferme aucune connexion. Seule une
preuve fausse (mauvaise taille, signature fausse) fait échouer la poignée de main, dans
tous les réglages : aucun nœud honnête n'en envoie. Les refus commencent avec `pinned`,
que l'opérateur choisit.

**`pinned` ne protège que les pairs dont l'empreinte est retenue.** Une clé de nœud pour
laquelle rien n'est retenu est acceptée sans preuve, en `pinned` comme en `learn`. Et en
`required`, une première preuve d'une clé de nœud inconnue est acceptée : elle dit que ce
nœud détient cette clé, pas **qui** il est. Ce qui dit qui il est, c'est la fiche signée
par son validateur (plus bas).

## Ce qu'un nœud retient

L'empreinte de chaque pair a trois origines possibles. La première qui parle l'emporte :

| Origine | Où | Qui l'écrit | Prise en compte |
| --- | --- | --- | --- |
| `config` | `config.json`, champ `pq_pins` (Rust : `--pq-pair`) | l'opérateur, à la main | au démarrage du nœud |
| `fixed` | `pq_pins.json` | l'opérateur, par `regam pq --fixer`, d'après les fiches | à la connexion suivante, sans relance |
| `learned` | `pq_pins.json` | le nœud, à la première connexion où un pair prouve une clé | tout de suite |

`pq_pins.json` :

```
{"version": 2, "fixed": {"<clé de nœud>": "<empreinte>"}, "learned": {"<clé de nœud>": "<empreinte>"}}
```

- **Le fichier est la référence**, pour le nœud comme pour la commande. Le nœud le
  regarde de nouveau avant chaque décision (un `stat` ; une lecture s'il a changé) : ce
  que l'opérateur fixe, remplace ou retire compte à la connexion suivante.
- **Qui est retenu.** Les nœuds que celui-ci a choisi de joindre : ses pairs de
  `config.json`, ceux de `allowed_peers`, ceux de son carnet d'adresses, et tout nœud
  qu'il appelle. Un inconnu qui se connecte une fois est vérifié, pas retenu.
- **Les pairs configurés passent d'abord.** La limite de 4 096 empreintes apprises ne
  vaut que pour les pairs ordinaires. Un pair de `config.json` ou de `allowed_peers` est
  toujours retenu, quoi que des inconnus aient rempli.
- **Une écriture à la fois.** Tout changement se fait sous un verrou
  (`pq_pins.json.lock`), à partir de ce que le fichier contient à ce moment-là, et
  remplace le fichier en entier ou pas du tout : écrit sous un nom tiré au hasard,
  jamais à travers un lien, synchronisé sur le disque, puis renommé. Le nœud Python, le
  nœud Rust et la commande prennent le même verrou.
- **Les erreurs se disent.** Un fichier illisible au démarrage arrête le nœud, en une
  ligne. Illisible en cours de route : le nœud garde ce qu'il a en mémoire et l'écrit au
  journal. Écriture impossible (disque plein) : l'empreinte reste en mémoire, une ligne
  le dit, et le nœud réessaie de l'écrire quand il regarde le fichier (à chaque nouvelle
  connexion), au plus une fois toutes les 30 secondes ; il le dit quand c'est rétabli.
  Sans nouvelle connexion, il n'y a pas de nouvel essai : l'empreinte reste en mémoire
  et compte pour ce nœud tant qu'il tourne. Un
  fichier d'une version inconnue, ou dont une seule entrée est fausse, est refusé en
  entier : rien n'est oublié en silence.
- Le fichier de la 0.9.4 (une table nue) est encore lu, et réécrit au format 2 au premier
  changement.

## Les fiches d'identité

Apprendre l'empreinte d'un pair à la première connexion, c'est lui faire confiance ce
jour-là. Pour les validateurs, on s'en passe : chacun écrit sa **fiche**, signée par la
clé que la chaîne connaît déjà de lui.

```
regam-pq1 <clé de nœud> <empreinte> <clé publique du validateur> <signature>
```

La signature (ML-DSA-65, la clé de `key.json`) porte sur
`BLAKE2b-256(personnalisation "regam/p2p/fiche", empreinte de genèse | clé de nœud | empreinte)`.
Son étiquette lui est propre : une fiche ne peut être prise ni pour un vote ni pour une
transaction, et elle ne vaut que pour ce réseau. Elle est authentifiée par elle-même :
peu importe le canal par lequel le fichier voyage, y compris un canal qu'un ordinateur
quantique saurait falsifier. Un nœud qui n'est pas validateur donne une fiche sans
signature (trois mots) ; elle vaut alors ce que vaut le canal.

Sur chaque serveur, la commande vérifie chaque signature, demande au nœud du serveur si
le signataire siège au comité, et compare :

```
regam pq --home <dossier> --fiche              affiche la fiche de ce nœud
regam pq --home <dossier> --verifier <fichier> compare les fiches à ce que ce nœud retient
regam pq --home <dossier> --fixer <fichier>    les retient comme fixées
```

`--verifier` écrit une ligne par autre nœud : `IDENTIQUE`, `DIFFÉRENTE` ou
`PAS ENCORE VUE`, avec l'adresse entière du validateur qui a signé la fiche, puis
« associations vérifiées : 4 sur 4, dont 4 garantie(s) par la signature d'un membre du
comité ». Elle finit en erreur s'il en manque une seule. Cinq serveurs, quatre lignes
chacun : **les vingt associations**.

Une fiche **ne compte que si un membre du comité l'a signée**. `--verifier` finit en
erreur, et `--fixer` ne modifie rien, dans chacun de ces cas :

- une signature fausse, ou une fiche d'un autre réseau ;
- une fiche signée par une clé qui ne siège pas au comité ;
- **une même clé de validateur qui signe les fiches de deux nœuds** : un validateur ne
  signe que pour son propre nœud ;
- deux fiches qui donnent deux empreintes au même nœud ;
- une fiche sans signature ;
- le nœud du serveur ne répond pas : la commande ne peut pas savoir qui siège au comité.
  Il faut le démarrer d'abord ;
- la fiche de ce serveur signée par une autre clé que la sienne (`--verifier`) ;
- une empreinte différente de celle déjà retenue pour un nœud (sauf `--rotation`, voir
  plus bas).

`--sans-signature` lève les deux cas « sans signature » et « nœud qui ne répond pas »,
et eux seuls : c'est pour les nœuds qui ne sont pas validateurs. La commande écrit alors
que ces fiches valent ce que vaut le canal par lequel le fichier est arrivé. **Pour les
validateurs, ne jamais l'utiliser.**

Ce que la commande ne sait pas : **quel validateur fait tourner quel nœud**. Rien sur la
chaîne ne lie une clé de nœud à un validateur. Un membre du comité malhonnête pourrait
donc signer une fiche pour le nœud d'un autre. Trois choses s'y opposent : avec les cinq
fiches dans le même fichier, sa fausse fiche contredit la vraie, ou bien sa clé signe
pour deux nœuds, et le fichier est refusé ; une empreinte déjà retenue ne se remplace
pas sans `--rotation` ; et chaque ligne écrit l'adresse du signataire, que l'opérateur
compare à la liste des validateurs. Fermer ce point tout à fait demanderait d'inscrire
l'identité de réseau de chaque validateur sur la chaîne, donc une règle de consensus de
plus : hors du périmètre de cette version.

## Les trois réglages

`pq_auth` dans `config.json` (Rust : `--pq`), lu au démarrage : `learn` (par défaut),
`pinned`, `required`. Le tableau « Ce qu'un nœud décide d'un pair » dit ce que chacun
fait. `regam pq --mode pinned` refuse, sans rien modifier, tant qu'un pair de
`config.json` n'a pas d'empreinte retenue, et rappelle combien d'empreintes n'ont pas
été vérifiées par fiche.

## Anciens et nouveaux nœuds ensemble

Un nœud d'une version d'avant n'envoie pas de preuve et ignore celle qu'il reçoit. Les
anciens et les nouveaux nœuds se connectent entre eux comme avant, dans les deux sens.
Mettre à jour les serveurs un par un n'arrête pas la chaîne et ne demande aucun bloc
d'activation : ce changement ne touche pas aux règles de la chaîne.

## Sur les serveurs

Les commandes se lancent en root dans le dossier du code ; `<dossier>` est le dossier du
validateur (`/var/lib/regam-validator`).

1. **Mettre à jour** les validateurs, un serveur à la fois, avec la commande habituelle
   ([MISE-A-JOUR.md](MISE-A-JOUR.md)). Au redémarrage, le nœud crée `node_pq_key.json`
   et reste en `learn`.
2. **Sauvegarder** `node_pq_key.json` de chaque serveur, avec `key.json` et
   `node_key.json`.
3. **Écrire le fichier des fiches** : sur chaque serveur, `regam pq --home <dossier> --fiche` ;
   les cinq lignes, l'une sous l'autre, font le fichier. Le même fichier sert partout.
4. **Vérifier**, sur chaque serveur : `regam pq --home <dossier> --verifier <fichier>`.
   Il faut « associations vérifiées : 4 sur 4, dont 4 garantie(s) par la signature d'un
   membre du comité », aucune ligne `ERREUR`, et sur les cinq lignes cinq adresses de
   validateurs différentes : celles des cinq validateurs.
5. **Fixer**, sur chaque serveur : `regam pq --home <dossier> --fixer <fichier>`. Aucune
   relance.
6. **Exiger la preuve**, un serveur à la fois : `regam pq --home <dossier> --mode pinned`,
   relancer le validateur, vérifier que la chaîne avance, passer au suivant.

Les étapes 1 et 2 ne protègent rien encore (voir le premier tableau). La protection
commence à l'étape 6. Entre les deux, rien ne presse : le réseau fonctionne comme avant.

## Changer de clé, clé perdue

**Rotation voulue.** Sur le serveur : `regam pq --home <dossier> --nouvelle-cle`, puis
relancer le nœud. L'ancien fichier est mis de côté, pas effacé. Les nœuds réglés sur
`pinned` ou `required` le refusent (« il prouve une autre clé ») jusqu'à ce que sa
nouvelle fiche soit fixée sur chacun ; ceux qui sont en `learn` l'acceptent et écrivent
« ATTENTION : il prouve une autre clé » dans leur journal :

```
regam pq --home <dossier> --fixer <fichier avec la nouvelle fiche> --rotation
```

Sans `--rotation`, la commande refuse : une autre empreinte pour un nœud connu est soit
une rotation, soit une attaque, et c'est à l'opérateur de le dire. Les autres serveurs
ne sont pas relancés : ils lisent le fichier à la connexion suivante. Pendant ce temps,
si les autres sont en `pinned`, le réseau tourne à quatre validateurs sur cinq : **ne
jamais changer la clé de deux validateurs à la fois**, et garder la sauvegarde de
`node_pq_key.json` pour ne pas y être forcé.

**Clé perdue.** Un serveur qui a perdu `node_pq_key.json` en crée une autre au
démarrage : c'est la même situation, à partir de la nouvelle fiche. Remettre le fichier
depuis la sauvegarde évite tout cela.

**`--oublier <clé de nœud>`** retire ce qu'un nœud retient d'un pair, fixé ou appris. Le
nœud retiendra alors la première clé que ce pair lui montrera : c'est de nouveau la
confiance au premier contact. À réserver aux nœuds qui ne sont pas validateurs ; pour un
validateur, passer par sa fiche.

**Un serveur remis sur une version d'avant la 0.9.4.** En `learn`, il est accepté ; le
journal des autres dit « il ne prouve plus la clé post-quantique qu'il prouvait avant ».
En `pinned`, les autres le refusent et continuent sans lui : le remettre à jour (il
retrouve la même clé, son dossier n'a pas changé), ou le faire oublier des autres.

## La commande, lancée en root

Le dossier d'un validateur appartient à l'utilisateur du service (`regam`), et
l'opérateur tape ses commandes en root. `regam pq` applique le moindre privilège :

- avant de lire ou d'écrire quoi que ce soit, elle **quitte root pour devenir le
  propriétaire du dossier**, définitivement (groupes supplémentaires abandonnés). Tout ce
  que cet utilisateur aurait pu préparer dans son dossier — un lien, un fichier au nom
  attendu — est alors rencontré avec ses droits à lui, jamais ceux de root ;
- un dossier qui appartient à root mais où d'autres peuvent écrire est refusé ;
- aucun lien n'est suivi, ni en lecture ni en écriture ; les fichiers sont créés par la
  commande seule (jamais un fichier existant), sous un nom tiré au hasard, droits `600` ;
  un fichier remplacé garde ses droits : un `config.json` ou un `pq_pins.json` lisible
  par tous le reste (ils ne contiennent que des clés publiques et des empreintes). La clé
  privée `node_pq_key.json`, elle, n'est jamais remplacée : elle est créée une fois,
  droits `600`, et `--nouvelle-cle` en crée une nouvelle à côté. Plus aucun changement de
  propriétaire ;
- le fichier de fiches que l'opérateur nomme est lu avant, avec ses droits à lui, et
  jamais à travers un lien.

## Python et Rust

| | Python | Rust |
| --- | --- | --- |
| Preuve, empreinte, octets signés | identiques : vecteurs dans les deux sens, connexions réelles | |
| Poignée de main hybride complète | rejouée dans les deux rôles, octet pour octet, par les deux | |
| Règle d'admission | `pqauth.decide` | `pqauth::decide`, même table de vecteurs |
| `pq_pins.json` | mêmes octets lus, refusés, écrits ; même verrou ; même relecture avant chaque décision | |
| Pairs toujours retenus | pairs de `config.json`, `allowed_peers` | pairs donnés par `--pair clé@hôte:port` |
| Retenu aussi | tout nœud appelé, carnet d'adresses | tout nœud appelé (pas de carnet d'adresses) |
| Erreurs de fichier | arrêt au démarrage ; ensuite journal, mémoire gardée, nouvel essai | pareil |
| Réglage et empreintes de départ | `config.json` : `pq_auth`, `pq_pins` | `--pq`, `--pq-pair` |
| Commande de l'opérateur | `regam pq` | aucune : `regam pq` ne lit pas un dossier Rust. Ses empreintes se fixent par `--pq-pair`, ou en écrivant `pq_pins.json` au format ci-dessus |
| Journal | lignes limitées : 30 d'affilée, puis une toutes les 2 s | une ligne par clé de nœud nouvelle, un refus entrant par motif toutes les 10 min |

Le nœud Rust reste un nœud d'essai : il refuse de voter sur le mainnet.

## Ce que cela coûte

Mesuré sur une seule machine de deux cœurs (Python 3.13), pas sur les serveurs des
validateurs : les ordres de grandeur comptent, pas les décimales. Les mesures se
relancent : `python3 tests/mesure_pq.py`, `python3 tests/mesure_continuite.py`,
`cargo run --release -p regam-noeud --example mesure_pq`.

**Par connexion.**

| | Sans preuve | Avec preuve |
| --- | --- | --- |
| Octets des trois messages | 1 216 + 1 200 + 64 | 1 216 + 6 463 + 5 327 |
| Calcul, celui qui appelle (Python) | 0,44 ms | 1,37 ms |
| Calcul, celui qui répond (Python) | 0,32 ms | 1,45 ms |
| Calcul, celui qui appelle (Rust) | 0,27 ms | 1,38 ms |
| Calcul, celui qui répond (Rust) | 0,25 ms | 1,41 ms |

Une signature ML-DSA-65 : 0,85 ms ; une vérification : 0,21 ms. La preuve ajoute donc
environ **1 ms de calcul et 10,5 Ko par connexion**, une fois, à l'ouverture. Rien n'est
ajouté aux messages échangés ensuite : les blocs et les votes circulent comme avant.

**Le fichier des empreintes.** Le regarder quand il n'a pas changé (avant chaque
décision) : 0,002 ms. Y retenir une empreinte : 0,5 ms s'il est vide, 1,3 ms avec 500
empreintes, 7,5 ms avec 4 096 (le fichier fait alors 565 Ko, et la table 0,7 Mo en
mémoire). Cinq validateurs : quatre empreintes, écrites une fois.

**Un validateur appelé sans arrêt.** Sur un réseau de cinq validateurs (de vrais
processus, un bloc toutes les 0,2 s), un validateur reçoit 900 poignées de main en 15
secondes, de la machine elle-même. Chaque poignée de main est comptée selon ce que le
validateur a fait : « acceptée » seulement si son premier message chiffré (HELLO) est
arrivé et se lit ; « refusée » s'il a fermé ; « sans réponse » à part.

| Pluie | Ce que le validateur a fait | Blocs par seconde, au calme puis sous la pluie | Calcul du validateur visé | Journal |
| --- | --- | --- | --- | --- |
| inconnus qui prouvent une clé | 900 acceptées (HELLO reçu), 0 sans réponse | 4,13 puis 4,27 | 5 % puis 19 % d'un cœur, + 2,3 ms par poignée de main | 0 ligne |
| inconnus sans preuve | 900 acceptées (HELLO reçu), 0 sans réponse | 4,40 puis 4,33 | + 2,1 ms par poignée de main | 0 ligne |
| preuves fausses | 900 refusées | 4,33 puis 4,33 | + 1,7 ms par poignée de main | 0 ligne |
| poignées de main jamais finies (43 par seconde) | 900 laissées en plan | 4,33 puis 4,29 | + 0,8 ms par poignée de main | 0 ligne |
| **version d'avant**, inconnus sans preuve | 900 acceptées (HELLO reçu) | 4,27 puis 4,33 | + 1,2 ms par poignée de main | 0 ligne |
| **version d'avant**, poignées de main jamais finies | 900 laissées en plan | 4,33 puis 4,34 | + 0,3 ms par poignée de main | 0 ligne |

Le rythme des blocs varie autant au calme (de 4,13 à 4,40) que sous la pluie : aucun
effet de la pluie n'est mesurable. Mémoire du validateur : 112 Mo, inchangée. Les cinq
validateurs siègent toujours, aucune adresse n'est bannie. Pour la même pluie, un
validateur de cette version dépense environ 1 ms de plus par poignée de main qu'un
validateur de la version d'avant : c'est le prix de la preuve.

**Ce que cette pluie ne mesure pas : les limites.** Elle vient de 127.0.0.1, que le
nœud ne limite pas (`Guard.exempt`). Elle mesure ce que coûtent les poignées de main,
pas le plafond de 50 connexions par seconde des adresses inconnues : celui-ci a ses
propres tests (`tests/test_pq_disponibilite.py`). Une mesure de ce plafond depuis des
adresses réelles, avec la disponibilité des pairs légitimes pendant ce temps, reste à
faire sur le testnet.

**Ce qui borne ce coût.** D'une même adresse, un nœud accepte deux connexions par
seconde (dix d'affilée) et huit à la fois ; soixante-quatre connexions en tout ; et, depuis
la 0.9.5, cinquante nouvelles connexions par seconde (cent d'affilée) toutes adresses
inconnues confondues. Les pairs de `config.json` ne sont pas comptés dans ces limites :
des inconnus ne peuvent pas empêcher un validateur d'en rejoindre un autre. Au pire,
cinquante poignées de main par seconde occupent environ 15 % d'un cœur.

**La production des blocs pendant une mise à jour.** Un validateur relancé manque les
tours où le tirage le désigne pour proposer : c'est vrai de toute relance, avec ou sans
cette version. Mesuré sur 60 blocs à quatre validateurs sur cinq, trois fois : 8 à 17
tours manqués avec la version d'avant, 14 à 22 avec celle-ci, 7 à 21 avec deux de
chaque — ce que le tirage donne seul (15 ± 4). Aucun tour manqué après le retour du
validateur, dans aucun essai. Les attentes les plus longues (jusqu'à 18 s, plusieurs
tours manqués de suite) se voient aussi quand rien n'est mis à jour.

Ce que ces mesures ne disent pas : la latence entre des serveurs éloignés, et le
comportement sur le matériel réel des validateurs.

## Ce qui a changé depuis la 0.9.4

| | 0.9.4 | 0.9.5 |
| --- | --- | --- |
| Empreintes des pairs configurés | soumises à la limite de 4 096 : des inconnus pouvaient prendre leur place | toujours retenues |
| `regam pq` en root | écrivait en root dans le dossier du service, sous un nom prévisible, puis changeait le propriétaire | quitte root d'abord ; nom au hasard, jamais un lien, plus de changement de propriétaire |
| Écritures de `pq_pins.json` | sans verrou : deux programmes pouvaient se perdre une écriture | verrou commun, écriture entière ou nulle, synchronisée |
| Écriture impossible | silencieuse | dite au journal, réessayée |
| Empreinte d'un validateur | apprise à la première connexion, ou recopiée à la main dans `config.json` | fiche signée par la clé de validateur, `--verifier`, `--fixer` ; seules comptent les fiches signées par un membre du comité, un nœud par signataire |
| Changement de clé | `--oublier`, puis confiance au premier contact | `--nouvelle-cle`, `--fixer --rotation`, sans relance des autres |
| Règle d'admission | écrite deux fois, comparée par des essais | une table, lue par les deux implémentations |
| Pair qui prouve une autre clé que celle retenue, en `learn` | refusé | accepté, avec une ligne au journal : `learn` ne refuse personne |
| Poignée de main hybride | vérifiée en direct entre Python et Rust | vecteurs complets, rejoués dans les deux rôles par les deux, et par un programme hors dépôt |
| Lignes de journal | une par pair et par motif toutes les 10 min, sans plafond global | plafond global |
| Format de `pq_pins.json` | table nue | version 2 (`fixed`, `learned`) ; la table nue est encore lue |

## Ce qui a été vérifié, ce qui ne l'a pas été

Le rapport de qualification de la version, test par test, est dans
[QUALIFICATION-0.9.5.md](QUALIFICATION-0.9.5.md).
