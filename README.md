<p align="center"><img src="docs/logo/regam-logo-256.png" alt="Logo officiel de REGAM Blockchain" width="160"></p>

# REGAM Blockchain

Blockchain indépendante de couche 1, écrite de zéro en Python, avec sa monnaie le
**REGAM Coin** : une pièce s'appelle un REGAM, les montants s'écrivent en **RGC**. Version 0.9.5, **post-quantique** — le code applique les
règles du [white paper v0.5](WHITEPAPER.md) :
comité de validateurs à finalité immédiate, minage léger, récompense divisée par 2 tous les
2 ans, frais fixes. La chaîne est prête pour les shards, et un simulateur local en fait
tourner plusieurs ensemble. Voir « Écarts avec le white paper » et « Limites » pour ce qui
reste à faire.

Auteur : Aziz Mernissi

## État du réseau : phase privée

Au 29 décembre 2026, le mainnet tourne en **phase privée** : le code et l'explorateur sont
publics, mais les cinq validateurs sont tous tenus par le fondateur. L'**ouverture publique**
est prévue avec la mise en marche de la RSVM (contrats intelligents) sur le mainnet, au bloc
1 247 401, vers le 5 janvier 2027. Les jetons et les NFT natifs y sont déjà actifs.

**English.** The mainnet is in its **private phase**: the code and the explorer are public, but
all five validators are run by the founder. The **public opening** is planned with the launch of
the RSVM (smart contracts) on the mainnet, at block 1,247,401, around 5 January 2027. Native
tokens and NFTs are already active.

**العربية.** الشبكة الرئيسية في **مرحلتها الخاصة**: الشفرة والمستكشف متاحان للجميع، لكن المُصادِقين
الخمسة يديرهم المؤسس. **الافتتاح العام** مقرر مع تشغيل RSVM (العقود الذكية) على الشبكة الرئيسية،
عند الكتلة 1,247,401، نحو 5 يناير 2027. الرموز وقطع NFT الأصلية مفعَّلة من الآن.

## Contact et devenir validateur

Le code est public : tout le monde peut faire tourner un nœud, miner des RGC et, avec au moins
1 000 RGC en dépôt, devenir validateur. Les RGC s'obtiennent **en minant**, avec le
[mineur](docs/GUIDE-MINEUR.md) ou l'onglet « Miner » du portefeuille web
(blockchain.pay212.online).

**Programme des premiers validateurs : candidatures ouvertes jusqu'au 30 juin 2027.**
Pour recevoir l'invitation du réseau et être accompagné, écrire à
**contact@pay212.online** en indiquant le pays et l'hébergeur du serveur. La marche à
suivre est dans le [guide du validateur](docs/GUIDE-VALIDATEUR.md).

## Les règles en bref

| Paramètre | Valeur |
|---|---|
| Monnaie | REGAM Coin — unité : le REGAM, symbole : RGC, 9 décimales |
| Offre maximale | 1 000 000 000 RGC, plafond dans le code |
| Temps de bloc | 2 secondes, finalité immédiate à 2/3 des votes du comité |
| Époque | 1 800 blocs, soit 1 heure |
| Récompense de bloc | 9,5129 RGC au départ, divisée par 2 tous les 2 ans (31 536 000 blocs) |
| Partage de la récompense | 50 % au validateur qui propose le bloc, 50 % au pool des mineurs légers |
| Frais | 0,0001 RGC fixes, surtaxe de congestion plafonnée à ×10 |
| Frais brûlés | 50 % jusqu'à l'année 10, puis tout va aux validateurs |
| Dépôt minimum | 1 000 RGC pour miner et entrer au comité, rendus 21 jours après le retrait |
| Comité | une voix par tranche de 1 000 RGC bloquée ; jusqu'à 201 validateurs tous siègent, au-delà 201 voix sont tirées au sort |
| Double vote | dépôt confisqué (brûlé) et identité exclue |
| Membre du comité qui ne vote plus | écarté du comité après 300 blocs manqués d'affilée (10 minutes), pour un jour, sans amende ; la durée double à chaque récidive, jusqu'à 30 jours |
| Signatures, comptes | ML-DSA-65 (NIST FIPS 204, post-quantique), modèle à comptes, adresses de 32 octets |
| Chiffrement entre nœuds | hybride X25519 + ML-KEM-768 (NIST FIPS 203) |
| Identité des nœuds | X25519, plus une preuve ML-DSA-65 dont la garantie dépend du réglage du nœud et de la vérification des empreintes ([docs/AUTHENTIFICATION-PQ.md](docs/AUTHENTIFICATION-PQ.md)) |
| Taille de bloc | 1 000 transactions au plus (≈ 5,3 Mo) |

### Répartition du milliard

| Part | REGAM | Règle dans le code |
|---|---|---|
| Minage et validation | 600 000 000 | créés uniquement par les récompenses de bloc |
| Fonds écosystème | 150 000 000 | déblocage linéaire sur 4 ans |
| Équipe fondatrice | 100 000 000 | 1 an de blocage, puis 4 ans linéaires |
| Réserve de sécurité réseau | 100 000 000 | dépôts des premiers validateurs |
| Communauté et liquidité | 50 000 000 | libres |

La genèse refuse toute distribution qui toucherait à la réserve de minage. Les fonds bloqués
ne peuvent ni être envoyés ni être déposés avant leur date.

### Calendrier d'émission

| Ère | Années | Récompense par bloc (RGC) | Émis (millions) | Cumul (millions) |
|---|---|---|---|---|
| 1 | 0 à 2 | 9,5129 | 300 | 300 |
| 2 | 2 à 4 | 4,7565 | 150 | 450 |
| 3 | 4 à 6 | 2,3782 | 75 | 525 |
| 4 | 6 à 8 | 1,1891 | 37,5 | 562,5 |
| 5 | 8 à 10 | 0,5946 | 18,75 | 581,25 |

La série complète reste sous 600 millions. Un bloc ne peut pas arriver moins de 2 secondes
après le précédent : c'est une règle de consensus, pour que personne n'accélère l'émission.

## Démarrage

```bash
pip install cryptography pytest
pip install noiseprotocol   # facultatif : test croisé du chiffrement avec une 2e implémentation
python -m pytest            # 114 tests (dont une partie sur de vrais nœuds en localhost)
python -m regam demo        # transferts, minage léger, division par 2, panne, double vote
python -m regam bench       # mesure de débit
python -m regam shards      # simulateur : plusieurs shards, transferts entre eux
python simulations/committee_sim.py   # chiffres des chapitres 11 et 14 du white paper
python -m regam keygen --out ma-cle.json
```

Python 3.10 ou plus récent ; une seule dépendance, `cryptography`.

## Lancer un testnet

```bash
python -m regam init --dir testnet            # genèse du white paper, 4 validateurs
python -m regam node --home testnet/node1     # un terminal par nœud (node1 … node4)
python -m regam status
python -m regam send --key testnet/faucet.json --to RG… --amount 250,5
python -m regam balance RG…
```

Chaque réseau créé par `init` reçoit **son propre numéro**, tiré au hasard : il est dans
chaque signature, si bien que ce qui est signé sur un testnet ne vaut ni sur le mainnet ni
sur un autre testnet ([docs/NUMERO-DE-RESEAU.md](docs/NUMERO-DE-RESEAU.md)).

`init` écrit `genesis.json`, la clé du fonds communauté (`faucet.json`), celles des autres
fonds (`fonds/`) et un dossier par nœud : `key.json` (identité du validateur), `node_key.json`
(identité réseau), `config.json`. Chaque nœud y ajoute `chain.db` (blocs),
`sign_state.json` (ce qu'il a déjà signé), `reprise.ckpt` (le point de reprise, voir
« Redémarrage »), `node_pq_key.json` (sa seconde clé réseau, post-quantique : à sauvegarder
avec les deux autres clés), `pq_pins.json` (les clés post-quantiques qu'il a retenues de
ses pairs) et `pq_pins.json.lock` (le verrou pris pour écrire ce fichier). Sans `key.json`,
un nœud est un observateur.

Les montants s'écrivent à la française : `100`, `12,5` ou `1 040 030 RGC`.

## Minage léger

Le minage distribue la monnaie et désigne qui peut entrer au comité. Il ne consomme presque
rien : chaque identité résout **un** puzzle par époque, à difficulté fixe. Plus de matériel
ne donne pas plus de tickets.

Guides : [miner des REGAM](docs/GUIDE-MINEUR.md), [devenir validateur](docs/GUIDE-VALIDATEUR.md).

**Le mineur pour tous** : une seule commande, ou un double-clic sur le fichier
`regam-mineur` (Windows, Mac, Linux, fabriqué par GitHub : onglet Actions, « Mineur REGAM »).

```bash
regam mineur
```

La première fois, il crée la clé du mineur sur l'ordinateur (`~/.regam/mineur.json`, elle
n'en sort jamais) et affiche l'adresse où recevoir des REGAM. Dès que 1 000 RGC sont
arrivés, il propose de les bloquer en dépôt, puis résout le puzzle de chaque époque et envoie
le ticket, sans fin. Une coupure réseau ne l'arrête pas : il attend et réessaie. Il passe par
la passerelle publique (`https://blockchain.pay212.online`, voir plus bas).

Les mêmes étapes, une par une :

```bash
regam keygen --out mineur.json                      # une identité
regam stake --key mineur.json --amount 1000         # dépôt minimum (après avoir reçu des REGAM)
regam mine  --key mineur.json                       # résout le puzzle, envoie le ticket
regam mine  --key mineur.json --loop                # recommence à chaque époque
regam unstake --key mineur.json --amount 1000       # retrait, rendu après 21 jours
```

À la fin de chaque époque, le pool est partagé entre les tickets valides **selon le dépôt** :
une part par tranche de 1 000 RGC bloqués (règle `DEPOSIT_SHARES`), pour que plusieurs
portefeuilles ne rapportent pas plus qu'un seul avec le même dépôt. Sur le mainnet, à partir
du **bloc 682 201** (mardi 22 décembre 2026, vers 12 h 40 UTC) ; avant ce bloc, chaque ticket
a une part égale (`docs/PARTS-SELON-DEPOT.md`).

- **Mineur léger** : un ordinateur ordinaire avec `regam mine`. Il touche sa part du pool,
  sans siéger au comité.
- **Validateur** : un nœud qui tourne avec une clé (`key.json`) et un dépôt. Il mine son
  ticket tout seul et se déclare candidat au comité. S'il est tiré au sort, il vote les blocs
  de l'époque suivante et reçoit la part des validateurs quand il propose un bloc.

Au comité, chaque tranche de 1 000 RGC bloquée donne une voix (100 au plus par identité) :
c'est le dépôt qui pèse, pas le nombre d'identités. Tant qu'il y a 201 candidats ou moins,
tous siègent avec toutes leurs voix, sans tirage. Au-delà, 201 voix sont tirées au sort parmi
les leurs. Si trop peu de candidats se présentent, le comité précédent reste en place.

## Shards

Un shard est une chaîne à part entière, avec son comité et ses blocs. Plusieurs shards qui
partagent la même monnaie traitent leurs transactions en même temps : c'est ce qui permet au
débit de grandir avec le réseau au lieu de buter sur ce qu'une seule chaîne peut faire.

**Où en est le code.** La chaîne est construite pour les shards, et le simulateur local en
fait tourner plusieurs ensemble. Le testnet garde **un seul shard** : un vrai réseau à
plusieurs shards demande encore les éléments listés plus bas.

| Dans la chaîne | Règle |
|---|---|
| Shard d'un compte | décidé par son adresse ; un compte n'existe que sur son shard |
| Genèse | une seule pour tout le réseau ; chaque shard démarre avec ses comptes et ses validateurs |
| En-tête de bloc | numéro du shard, racine des reçus envoyés, racine des reçus crédités |
| Votes | le numéro du shard est signé : un vote ne vaut que sur son shard |
| Transactions | un compte n'est débité que sur son shard, donc aucune transaction ne peut être rejouée ailleurs |
| Récompense | la récompense de bloc et la réserve de minage sont divisées par le nombre de shards : l'émission totale suit le même calendrier |
| Minage et comité | chaque shard a ses tickets, son pool et son tirage |

**Un transfert d'un shard à un autre** se fait en deux temps :

1. sur le shard de l'expéditeur, le montant quitte son compte et le bloc inscrit un **reçu**
   numéroté (qui, à qui, combien) ;
2. sur le shard du destinataire, un bloc suivant présente ce reçu avec la preuve qu'il figure
   dans un bloc **final** du shard d'origine, puis crédite le compte.

Les reçus entre deux shards sont numérotés et crédités dans l'ordre : aucun ne peut être
crédité deux fois, ni sauté, ni inventé. Entre les deux temps, les REGAM sont « en route » et
restent comptés : à tout moment, l'offre de tous les shards plus les reçus en route égale la
genèse plus les REGAM minés moins les REGAM brûlés. Les tests le vérifient après chaque bloc.

```bash
python -m regam shards                          # 4 shards, 12 000 transactions, 20 % entre shards
python -m regam shards --shards 8 --cross 50    # autre réglage
```

Le simulateur montre un transfert pas à pas, trois tentatives de fraude refusées, une mesure
de débit et les vérifications comptables. Tout tourne dans un seul programme : un groupe de
validateurs par shard, avec le vrai consensus, et un relais qui porte les reçus.

**Ce qui manque pour un vrai réseau à plusieurs shards :**

- **La chaîne de coordination.** Chaque shard doit savoir quels blocs des autres sont finals.
  Dans le simulateur, un objet partagé joue ce rôle : il n'accepte un bloc qu'avec son
  certificat de finalité, mais c'est le simulateur qui lui indique le comité de chaque shard.
- **La répartition des validateurs.** Ici, un validateur valide le shard où vit son compte. Un
  attaquant pourrait donc regrouper ses identités sur un seul shard : il faut un tirage au
  sort qui les répartit et les fait tourner.
- **La sécurité par shard.** Un comité de shard est plus petit que le comité d'une chaîne
  unique. Avec N shards, corrompre un shard coûte environ N fois moins que corrompre tout
  le réseau, sauf si la répartition aléatoire compense.
- **Le transport des reçus** par le protocole réseau chiffré, d'un shard à l'autre.
- **Les frais à l'arrivée.** Un transfert entre shards paie ses frais au départ ; le shard
  d'arrivée le crédite sans rien recevoir. Ces frais devront être partagés, sinon un shard
  peut être chargé à bas prix par les autres.
- **Le passage d'un shard à plusieurs** sur une chaîne en marche (déplacer des comptes).

Un nœud réel refuse donc une genèse à plusieurs shards : des REGAM envoyés vers un autre shard
n'arriveraient jamais.

## Installer sur un serveur

En root, sur un serveur Linux avec systemd (Ubuntu, Debian…), une fois le code dans
`/opt/regam` (dépôt privé : avec une clé de déploiement en lecture seule) :

```bash
bash /opt/regam/deploy/install-vps.sh
```

Le script `deploy/install-vps.sh` installe ou met à jour les nœuds du serveur. La
première fois, il :

- crée un utilisateur système `regam` sans droits, et le réseau dans `/var/lib/regam` ;
- lance 4 nœuds validateurs comme services `regam-node@1` … `regam-node@4`, relancés au
  redémarrage du serveur, isolés (écriture limitée à `/var/lib/regam`) et plafonnés en
  mémoire et en CPU ;
- ouvre les ports P2P et celui de la page d'état si un pare-feu est actif ;
- vérifie que la chaîne avance, puis affiche l'adresse de la page en direct.

Relancer la commande après un `git pull` met le code à jour en gardant la chaîne : les
validateurs sont relancés un par un, chacun attendu avant le suivant. Quand une
version change les règles de la chaîne (la genèse porte un numéro de format), le script le
détecte et s'arrête sans rien modifier ;
`REGAM_RESET=1 bash /opt/regam/deploy/install-vps.sh` efface alors la chaîne d'essai et
repart d'une nouvelle genèse.

Ensuite, sur le serveur :

```bash
regam status
regam send --key /var/lib/regam/faucet.json --to RG… --amount 12,5
journalctl -u regam-node@1 -f
```

**Page d'état.** Le nœud 1 sert une page en direct (hauteur, comité, époque, tickets,
récompense, pool des mineurs, derniers blocs) sur `http://<IP du serveur>:26601/`. Ce nœud
est en lecture seule : il refuse les transactions, qui passent par l'API locale des autres
nœuds.

**Un nom et le cadenas (HTTPS).** Une fois le nom pointé vers le serveur (enregistrement
DNS de type A), sur le serveur qui porte la page :

```bash
cd /opt/regam && git pull --ff-only && bash deploy/https.sh blockchain.pay212.online
```

Le script vérifie que le nom pointe bien vers ce serveur, ajoute le site au Caddy déjà en
place (sans toucher aux autres sites, avec retour arrière si Caddy refuse la configuration)
et attend le certificat, que Caddy renouvelle ensuite tout seul. Par cette adresse, seule la
lecture passe : toute écriture est refusée.

**Répartir les validateurs sur deux serveurs.** Sur le premier serveur, une nouvelle genèse
dont 2 des 4 validateurs sont laissés à un second serveur :

```bash
REGAM_RESET=1 REGAM_SECOND_SERVER=2 bash /opt/regam/deploy/install-vps.sh
```

Le script lance les validateurs 1 et 2, puis affiche la ligne à coller sur le second
serveur, avec un code. Sur le second serveur :

```bash
cd /opt/regam && git pull --ff-only && bash deploy/join-server.sh http://<IP du premier serveur>:26601 <code>
```

Le second serveur lit l'invitation du premier, crée les validateurs 3 et 4 et les lance. Les
clés de ces deux validateurs sont dérivées du code, des deux côtés : aucune clé ne circule
entre les serveurs, et le premier serveur ne garde pas le code. `REGAM_CODE=<code>` devant la
première commande impose un code choisi (16 caractères au moins, voir `regam code`) ; sinon
le script en tire un. Le second serveur n'ouvre aucun port : ses nœuds se connectent
eux-mêmes au premier. S'il portait un nœud observateur, celui-ci est retiré.

Il faut plus des deux tiers des voix pour écrire un bloc, et chaque serveur en porte la
moitié : la chaîne ne démarre que lorsque le second serveur a lancé ses validateurs, et
elle s'arrête dès qu'un des deux serveurs s'arrête, jusqu'à son retour. Si un seul
validateur s'arrête, les trois autres continuent et la chaîne l'écarte au bout de 300 blocs :
dix minutes au rythme normal, une vingtaine sur ce réseau de quatre, où chaque tour du
validateur absent fait attendre les autres. Pour que la chaîne survive à la perte d'un
serveur entier, il en faut au moins quatre.

Ensuite, la mise à jour est la même ligne sur les deux serveurs :

```bash
cd /opt/regam && git pull --ff-only && bash deploy/install-vps.sh
```

**Faire rejoindre une autre machine** (nœud observateur, à travers Internet). Un autre
serveur n'a besoin que de l'adresse de la page d'état du réseau :

```bash
cd /opt/regam && git pull --ff-only && bash deploy/join-server.sh http://<IP du réseau>:26601
```

Le script y lit l'invitation (adresse `/invite`), que l'installation a laissée aux nœuds.
La ligne met d'abord le code à jour (`git pull`), pour que les deux serveurs tournent sur la
même version. On peut aussi coller l'invitation elle-même, la longue ligne qu'affiche
`regam invite` ; c'est la seule voie pour un ordinateur :

```bash
python3 -m regam join --home ~/regam-node --token <invitation>
python3 -m regam node --home ~/regam-node
```

Une invitation d'une autre version que le code du serveur est refusée avec la marche à
suivre, sans rien modifier.

`deploy/join-server.sh` installe le nœud comme service `regam-observer`, isolé et plafonné
comme les validateurs. Le nœud observateur suit la chaîne et vérifie chaque bloc ; il n'ouvre
aucun port vers l'extérieur, il se connecte lui-même au réseau. L'invitation contient la
genèse et les pairs épinglés à leur clé réseau, aucune clé privée. Une invitation vers une
autre chaîne que celle suivie remplace le nœud.

API (HTTP JSON) : `GET /status`, `GET /account/<adresse>`, `GET /validators`,
`GET /mining/<adresse>`, `GET /block/<hauteur>`, `GET /invite`, `GET /peers`,
`POST /tx {"tx": "<hex>"}`. Chaque client est limité à 20 requêtes par seconde (pointe à 60)
et 10 transactions par seconde (pointe à 50) ; au-delà, réponse 429. Derrière Caddy, le
client est l'adresse que Caddy a vue.
`/status` et `/validators` indiquent les membres écartés du comité, `/account` jusqu'à
quelle époque ; `/block` donne toutes les signatures que la chaîne a enregistrées pour le
bloc, y compris celles arrivées juste après sa finalité.
`GET /distribution` donne la répartition de la monnaie : chaque fonds de la genèse avec son
nom, son adresse, son calendrier de déblocage, ce qu'il détient et ce qui y est encore bloqué,
les dépôts des premiers validateurs, et ce qu'il reste à miner. L'explorateur l'affiche à la
page `#/repartition`. Tout y est lu dans la genèse et dans l'état de la chaîne : rien n'est une
règle, rien n'est écrit.

## Un validateur par serveur : la genèse à plusieurs (v0.9)

Pour le mainnet, chaque validateur tourne sur son serveur, chez son hébergeur, et **crée sa
clé lui-même**. La clé privée ne quitte jamais la machine : seule une *candidature* publique
circule (clé publique du validateur, identité réseau, adresse, nom), signée par la clé du
validateur pour que personne ne puisse rattacher un autre serveur à sa clé.

**1. Sur chaque serveur validateur** (en root) :

```bash
cd /opt/regam && git pull --ff-only && bash deploy/validator.sh candidature
```

Le script détecte l'adresse IP publique (sinon : `candidature <IP> <nom>`), crée la clé dans
`/var/lib/regam-validator` et affiche une ligne `regam-candidat:…` à envoyer au coordinateur.

**2. Chez le coordinateur**, les lignes reçues dans un fichier (une par ligne, `#` pour
commenter) :

```bash
python3 -m regam init --dir mainnet --candidatures candidatures.txt
```

La commande vérifie chaque signature, refuse les doublons, crée la genèse (répartition du
white paper, un dépôt par validateur pris sur la réserve) et affiche la ligne de l'étape 3.
Aucune clé de validateur n'est créée chez le coordinateur ; les clés des fonds
(`faucet.json`, `fonds/`) y restent, à garder hors ligne. L'empreinte `sha256sum` de
`genesis.json` est affichée : chaque exploitant peut la comparer avant de démarrer.

**3. Sur chaque serveur validateur** :

```bash
cd /opt/regam && git pull --ff-only && bash deploy/validator.sh demarrer <invitation>
```

Le serveur vérifie que sa clé figure dans la genèse, épingle les autres validateurs à leur
clé réseau, ouvre le port P2P (26600) et lance le service `regam-validator`. La chaîne écrit
son premier bloc quand plus des deux tiers des voix sont en ligne. Mise à jour ensuite :
`git pull --ff-only && bash deploy/validator.sh`.

**Plus tard, un validateur de plus.** Un serveur qui n'était pas à la cérémonie crée sa clé
de la même façon (`candidature`), puis entre dans le réseau déjà lancé :

```bash
bash deploy/validator.sh rejoindre <invitation ou http://…/invite>
```

Le nœud rattrape la chaîne. Il reçoit ensuite des REGAM, bloque un dépôt
(`regam stake --key /var/lib/regam-validator/key.json --amount 10000` : une voix par tranche
de 1 000 RGC, 10 voix comme un validateur fondateur) et envoie lui-même son ticket de
minage ; il siège au comité à la fin de l'époque (une heure).

### Passerelle publique des transactions

Les validateurs ne sont jamais exposés à Internet. À côté de l'un d'eux, une **passerelle**
(un observateur sans clé) sert l'explorateur et accepte les transactions déjà signées :

```bash
bash deploy/passerelle.sh blockchain.pay212.online
```

Caddy ne laisse passer qu'une écriture, `POST /tx` (64 Ko au plus) ; tout le reste est en
lecture. La passerelle limite chaque adresse IP à une transaction par seconde, vérifie la
signature avant de garder quoi que ce soit, et bannit une adresse après trois signatures
fausses. Un portefeuille dans un navigateur peut l'appeler depuis un autre site (CORS) : elle
ne détient ni cookie ni secret.

### Portefeuille

La passerelle sert aussi le portefeuille : `https://blockchain.pay212.online/portefeuille`.
La clé est tirée au hasard par le navigateur, montrée une fois en 16 groupes de 4 (avec un
code de contrôle, comme la copie papier des clés des fonds) pour être recopiée, puis gardée
dans ce navigateur, chiffrée par un mot de passe (PBKDF2-SHA256 600 000 tours, AES-256-GCM).
Envoi, dépôt et retrait sont signés sur place en ML-DSA-65 (bibliothèque auditée
`@noble/post-quantum`, voir `deploy/portefeuille-js/`) ; le serveur ne voit jamais la clé. La
page interdit tout échange avec un autre site que le sien (CSP `connect-src 'self'`) et ne
s'affiche pas dans le cadre d'un autre site.

Limite à connaître : une page web vient du serveur. Si quelqu'un prenait la main sur le
serveur de la passerelle, il pourrait changer la page. Pour de grosses sommes, garder les
clés hors ligne (papier) et ne mettre dans le navigateur que ce qui sert au quotidien.

### Découverte des pairs

Chaque nœud annonce son adresse publique (`public_addr` dans `config.json`) et échange avec
ses pairs les adresses qu'il connaît (messages `GET_PEERS` / `PEERS`). Une adresse apprise
vient toujours avec la clé réseau qui doit y répondre : une fausse adresse ne coûte qu'une
connexion ratée. Un nœud se connecte aux adresses apprises jusqu'à avoir 8 pairs
(`target_peers`), garde son carnet dans `peers.json` pour retrouver le réseau après un
redémarrage, et réessaie une adresse qui échoue de plus en plus rarement (30 s, 1 min, 2 min…
jusqu'à 1 h). Une adresse privée ou locale (127.0.0.1, 10.x, 192.168.x) envoyée par un nœud
d'Internet est ignorée. Un nœud qui ne connaît qu'une seule adresse du réseau finit donc
relié à tous les autres, et le réseau continue si ce premier nœud s'arrête.

### Protection contre la saturation

| Règle | Valeur |
|---|---|
| Messages par connexion | 3 000 par seconde, pointe à 12 000 |
| Volume par connexion | 8 Mo par seconde, pointe à 80 Mo (le rattrapage envoie 8 Mo à la fois) |
| Nouvelles connexions d'une même adresse | 2 par seconde, pointe à 10 |
| Connexions simultanées d'une même adresse | 8 |
| Message invalide (illisible ou mal signé) | connexion coupée, +25 points |
| Poignée de main ratée ou trop lente | +10 points |
| Débit dépassé | connexion coupée, +100 points |
| Bannissement | à 100 points : 1 minute, puis le double à chaque récidive, jusqu'à 1 jour |

Les points s'effacent d'un par seconde : une erreur isolée est oubliée en quelques minutes.
Les bannissements visent l'adresse IP, pas la clé réseau (une clé neuve ne coûte rien).
Les pairs écrits dans `config.json` et les nœuds du même serveur (127.0.0.1) ne sont jamais
bannis, pour qu'une erreur ne coupe pas un validateur de ses pairs. Les bannissements sont
gardés en mémoire : redémarrer le nœud les efface. `GET /peers` donne les
pairs connectés, le nombre d'adresses connues et d'adresses bannies.

## Écarts avec le white paper v0.5

Le code suit le [white paper v0.5](WHITEPAPER.md), sauf sur les points ci-dessous. La v0.3
a repris dans son texte ce que le testnet avait montré : seuls les candidats qui font tourner
un nœud entrent au comité, et un bloc est final avec plus de 2/3 des voix. Son chapitre 15
garde la trace de ces constats, et `simulations/committee_sim.py --v02` redonne les chiffres
de l'ancienne règle.

1. **Renouvellement du comité.** Le code ne tire un nouveau comité que s'il y a au moins 21
   candidats (4 sur le testnet) ; sinon le précédent reste. Le white paper n'en parle pas.
2. **Membre écarté : détails que le white paper ne fixe pas.** Les absences se comptent sur
   les votes que chaque bloc porte pour le bloc précédent ; un vote arrivé juste après la
   finalité est repris par le bloc suivant. Jamais plus d'un tiers des voix n'est écarté
   dans une même époque, pour qu'une panne étendue n'emporte pas le comité.
3. **Coût de vérification du puzzle.** Le white paper vise un puzzle de 256 Mo et 100 000
   identités. Or vérifier un ticket coûte autant qu'un essai du mineur : environ 0,8 seconde
   et 256 Mo avec ce réglage, soit quelques milliers de tickets par heure pour un nœud.
   Le testnet utilise un puzzle plus léger (scrypt, 16 Mo, quelques secondes à résoudre) et
   limite à 8 les tickets par bloc, soit 14 400 par époque au plus. Le puzzle définitif est
   écrit (règle POLW2, [docs/MINAGE-V2.md](docs/MINAGE-V2.md)) : Equihash, environ une
   seconde à résoudre et 23 microsecondes à vérifier, 64 tickets par bloc. Sur le mainnet, il
   s'applique à partir du bloc 523 801 (décision du 15 décembre 2026).
4. **Fonction du puzzle.** scrypt (bibliothèque standard de Python) au lieu d'Argon2id :
   même famille de fonctions à mémoire intensive, sans dépendance de plus. Equihash
   (règle POLW2) n'utilise que BLAKE2b, comme le reste de la chaîne. Sous la même règle, le
   tirage du comité utilise une graine faite des valeurs révélées par les tickets
   (oignons de hachage) au lieu du hash du dernier bloc.
5. **Part des validateurs.** Elle va au validateur qui propose le bloc. Comme les membres du
   comité proposent à tour de rôle au hasard, elle se répartit entre eux dans la durée.
6. **Pas encore dans le code** : groupes de minage, gouvernance par vote (les paramètres sont
   fixés à la genèse), chiffrement du Hidden Mode (les transactions portent déjà le champ
   `payload_type`), points de contrôle pour nœuds légers, élagage de l'état.
7. **Shards.** Le code y est préparé (section « Shards »). Le white paper propose leur
   conception au chapitre 16 : chaîne de coordination, voix réparties au sort entre les
   shards, contrôle des comptes de chaque shard. Rien de cela n'est encore dans le code, et
   la proposition reste à simuler et à auditer.

## Protocole réseau chiffré

Toute communication entre nœuds passe par un protocole propre à REGAM, construit sur le
*Noise Protocol Framework*, la base de WireGuard et de Lightning, dans sa variante hybride
post-quantique `Noise_XXhfs_25519+MLKEM768_ChaChaPoly_BLAKE2b` : les clés de session mélangent
un secret X25519 et un secret ML-KEM-768. Aucune primitive cryptographique n'est inventée ici.

| Propriété | Comment |
|---|---|
| Confidentialité | ChaCha20-Poly1305 sur chaque enregistrement ; un test relaie une connexion par un proxy espion et vérifie que ni la transaction, ni son mémo, ni les adresses n'apparaissent |
| Intégrité | Un seul bit modifié, un enregistrement rejoué ou réordonné : la connexion est coupée |
| Authentification mutuelle | Chaque nœud prouve qu'il possède sa clé réseau (X25519, `node_key.json`) |
| Authentification post-quantique | Chaque nœud prouve aussi une clé ML-DSA-65 (`node_pq_key.json`), par une signature liée à la poignée de main en cours. **Ce que cela garantit dépend du réglage `pq_auth` et de la vérification initiale des identités.** En `learn` (réglage par défaut), un pair sans preuve reste accepté : la preuve n'ajoute alors aucune protection. Se faire passer pour un nœud ne demande de casser X25519 **et** ML-DSA-65 que si le nœud est réglé sur `pinned` ou `required` **et** si l'empreinte du pair a été vérifiée d'après sa fiche signée (`regam pq --verifier`, `--fixer`) : voir [docs/AUTHENTIFICATION-PQ.md](docs/AUTHENTIFICATION-PQ.md) |
| Anti-interception | Pairs épinglés `cléréseau@hôte:port` dans `config.json` : un serveur qui répond avec une autre clé est refusé |
| Confidentialité persistante | Clés de session issues de clés jetables : voler une clé de nœud plus tard ne déchiffre pas le trafic enregistré |
| Résistance au quantique | Échange ML-KEM-768 dans la poignée de main : le trafic enregistré aujourd'hui reste illisible pour un futur ordinateur quantique ; un seul octet modifié dans le chiffré ML-KEM fait échouer la connexion |
| Séparation des réseaux | Le hash de genèse est lié à la poignée de main : un nœud d'une autre chaîne ne peut pas la terminer |
| Réseau fermé (option) | `allowed_peers` : liste des clés réseau autorisées à se connecter |

La mécanique Noise est vérifiée par un test d'interopérabilité avec le paquet indépendant
`noiseprotocol`, dans les deux rôles (motif classique, que ce paquet connaît ; le motif hybride
réutilise le même code). Le chiffrement protège le lien ; le registre, lui,
reste protégé par les signatures vérifiées à l'arrivée de chaque message.

## Ce que la chaîne reprend des blockchains existantes — et ce qu'elle corrige

| Problème connu | Où | Réponse de REGAM |
|---|---|---|
| Minage énergivore, 10 min par bloc, confirmations probabilistes | Bitcoin | Un comité de validateurs finalise chaque bloc en 2 secondes ; le minage ne sert qu'à distribuer la monnaie, à difficulté fixe. |
| Réorganisations de chaîne, attaque des 51 % | preuve de travail, chaîne la plus longue | Impossible de finaliser deux blocs à la même hauteur tant que moins de 1/3 du comité triche (règles de verrouillage Tendermint). |
| Course au matériel de minage | Bitcoin | Un ticket par identité et par époque : plus de machines ne rapporte pas plus. |
| Frais imprévisibles, enchères | Bitcoin, Ethereum | Frais fixes ; la surtaxe de congestion est calculée par le protocole et plafonnée à ×10. |
| Exécution sur un seul cœur | Ethereum | Chaque transaction déclare les comptes touchés ; le bloc est découpé en vagues sans conflit, exécutables en parallèle. |
| Racine d'état recalculée sur tout l'état | chaînes naïves | Arbre de Merkle à 65 536 compartiments mis à jour seulement pour les comptes modifiés. |
| Malléabilité des transactions | Bitcoin avant SegWit | L'identifiant d'une transaction ne dépend pas de la signature, quelle qu'elle soit. |
| Rejeu d'une transaction sur une autre chaîne | Ethereum / Ethereum Classic 2016 | `chain_id` dans chaque signature + compteur strictement séquentiel par compte. |
| Courbes elliptiques cassables par un ordinateur quantique | Bitcoin, Ethereum, Solana | Signatures ML-DSA-65 et chiffrement hybride ML-KEM-768 dès avant le mainnet ; un octet d'algorithme dans chaque clé publique permet de changer d'algorithme par vote, sans bifurcation. |
| Débit plafonné par une chaîne unique | Bitcoin, Ethereum | Chaîne construite pour les shards : comptes répartis par adresse, transferts entre shards par reçus numérotés et prouvés. |
| Fonds créés ou perdus sur un pont entre chaînes | ponts inter-chaînes | Un reçu n'est crédité qu'avec la preuve d'un bloc final, une seule fois et dans l'ordre ; les REGAM en route restent comptés. |
| Deux listes de transactions pour une même racine | Bitcoin CVE-2012-2459 | Merkle avec séparation feuille/nœud, jamais de duplication du dernier élément. |
| Fonds envoyés à une adresse mal tapée | Bitcoin, Ethereum | Adresse avec somme de contrôle de 4 octets, vérifiée avant toute signature. |
| Comptes vides qui gonflent l'état | Ethereum 2016 | Les comptes vides sont supprimés automatiquement. |
| Spam | toutes | Frais jamais nuls, contrôles bon marché avant les contrôles coûteux, file bornée par compte, blocs de taille bornée, une seule vérification de ticket par identité et par époque. |
| Réseau bloqué après un redémarrage des validateurs | consensus à votes sans journal sur disque | Chaque validateur garde sur disque ce qu'il a signé et le bloc sur lequel il s'est engagé. Relancé au milieu d'un tour, il répète ses votes au lieu de se taire, ne propose pas un second bloc pour le même tour et peut reproposer le bloc engagé. |
| « Rien à perdre », attaques longue portée | premiers systèmes à mise | Double vote prouvé sur la chaîne : dépôt confisqué ; le dépôt reste saisissable pendant les 21 jours de retrait. |
| Émission accélérée par des blocs trop rapprochés | chaînes à récompense par bloc | L'écart minimal entre deux blocs est une règle de consensus. |
| Inflation sans limite | plusieurs | Plafond vérifié à chaque émission ; la réserve de minage ne peut pas être pré-allouée ; les frais brûlés réduisent l'offre. |
| Erreurs d'arrondi | applications en flottants | Uniquement des entiers ; l'égalité « comptes + pool des mineurs = offre » est testée. |

## Contrats intelligents : la RSVM

La **REGAM Smart Virtual Machine** (`regam/rsvm/`, [docs/RSVM.md](docs/RSVM.md)) exécute des
contrats intelligents : pile, mémoire, stockage et compteur de gas, numérotation des
instructions proche de l'EVM, mais avec ce que l'EVM n'a pas : la réentrance refusée par
construction, `TRANSFER` qui paie sans exécuter de code, les jetons natifs de REGAM lisibles
et transférables par un contrat (`TOKENBAL`, `TOKENSEND`), et `PQVERIFY`, la vérification
d'une signature post-quantique ML-DSA-65. Cette version 0 en Python est l'implémentation de
référence ; la version 1 en Rust devra lui donner les mêmes résultats.

Les transactions `CONTRACT_DEPLOY` et `CONTRACT_CALL` n'existent que là où la règle
`CONTRACTS` est active : tout réseau créé par `regam init` l'a dès son premier bloc ; **le
mainnet ne l'a pas** et ne l'aura qu'après une longue période sur un réseau de test.

Les contrats s'écrivent en **REGAM Script** ([docs/REGAM-SCRIPT.md](docs/REGAM-SCRIPT.md)),
un langage simple compilé vers le code RSVM, avec vérification des types et arithmétique
protégée contre les dépassements ; exemples : compteur, coffre, séquestre, multisignature
(`docs/exemples-rsvm/*.rsc`).

```
regam script-compile --source docs/exemples-rsvm/sequestre.rsc   # compile, montre les fonctions
regam contract-deploy --key ma-cle.json --runtime sequestre.rsc --args "RG… RG… RG…"
regam contract-call   --key ma-cle.json --to RG… --script sequestre.rsc --fn deposit --amount 2
regam rsvm-run --code compteur.rasm --gas 100000          # bac à sable, sans réseau
regam contract-deploy --key ma-cle.json --runtime compteur.rasm --gas 300000
regam contract-call   --key ma-cle.json --to RG… --gas 100000
bash deploy/testnet-rsvm.sh                                 # testnet RSVM sur un serveur, à côté du mainnet
```

## Architecture

```
regam/
  config.py       paramètres de la chaîne (hachés dans la genèse), calendrier d'émission
  codec.py        encodage binaire déterministe
  crypto.py       BLAKE2b-256, ML-DSA-65 (post-quantique), adresses, arbres de Merkle
  transaction.py  transfert, dépôt, retrait, ticket de minage
  polw.py         puzzle du minage léger (résolution, vérification)
  shard.py        shard d'un compte, reçus des transferts entre shards et leurs preuves
  state.py        comptes, dépôts, déblocages, époques, pool des mineurs, tirage du comité,
                  reçus envoyés et crédités
  executor.py     planification en vagues sans conflit
  block.py        bloc (avec les votes qui ont finalisé le précédent), vote, certificat
                  de finalité, proposition
  consensus.py    quorum des 2/3, choix du proposeur
  chain.py        genèse, construction / validation / validation finale des blocs
  mempool.py      transactions en attente
  storage.py      stockage SQLite (bloc + certificat)
  checkpoint.py   point de reprise : image de l'état à un bloc final, vérifiée contre
                  l'en-tête de ce bloc, pour ne relire que la suite au démarrage
  node.py         un nœud : règles de vote, preuves de double vote, ticket du nœud,
                  reprise après un redémarrage
  driver.py       consensus sur réseau réel : tours, délais, rattrapage de tour
  noise.py        canal chiffré et authentifié (Noise XX)
  p2p.py          protocole réseau : poignée de main, enregistrements chiffrés, trames,
                  découverte des pairs, limites par connexion
  guard.py        limitation de débit, score de mauvaise conduite, bannissements
  service.py      nœud complet : gossip, synchronisation, minage automatique, API
  rpc.py          API HTTP JSON
  rsvm/           REGAM Smart Virtual Machine : contrats intelligents (docs/RSVM.md) ;
                  instructions, interpréteur, hôte avec journal, transactions, assembleur,
                  REGAM Script (script.py, docs/REGAM-SCRIPT.md)
  webpage.py      page d'état en direct servie par le nœud
  page_text.py    ce qu'un navigateur ne traduit jamais dans les pages du nœud : clé, noms
                  et symboles des jetons, adresses, montants (docs/TRADUCTION.md)
  network.py      réseau simulé dans un processus (démo, benchmark, tests rapides)
  multishard.py   simulateur de plusieurs shards : coordination simulée, relais des reçus
simulations/      simulateur du comité : blocage, falsification, coût d'une attaque
deploy/           installation sur serveur (scripts + services systemd)
tests/            114 tests
```

Vie d'un bloc : le proposeur du tour (tiré au sort dans le comité) assemble le bloc →
chaque membre l'exécute et vérifie la racine d'état → **prevote** → à 2/3 de prevotes les
membres se verrouillent sur le bloc et envoient un **precommit** → à 2/3 de precommits le
bloc est final et stocké avec son certificat. Si le proposeur est absent, le tour suivant
désigne un autre proposeur. Le bloc suivant porte ces precommits, ceux arrivés après la
finalité compris : c'est ainsi que la chaîne sait qui vote, et écarte un membre resté
silencieux 300 blocs de suite.

Redémarrage : avant qu'un vote quitte le nœud, ce vote est écrit sur disque
(`sign_state.json`), et le bloc sur lequel le validateur se verrouille l'est aussi
(`sign_state.json.block`). Relancé, un validateur ne peut donc ni se contredire ni rester
muet : il répète ce qu'il avait signé, ce qui laisse le tour se terminer même si tous les
validateurs redémarrent en même temps. Sans ces fichiers (disque perdu), un validateur
risquerait un double vote : ils se sauvegardent avec la clé.

Si le disque refuse l'écriture (plein, en lecture seule), rien ne quitte le nœud : ni vote,
ni proposition, tant que l'écriture échoue, autant de fois qu'on le lui demande. Le nœud
reste relié aux autres, et suit la chaîne tant que sa base de blocs, elle, peut s'écrire.
Son journal le dit une fois : « ALERTE : l'état de signature ne s'écrit pas sur le
disque », puis une fois quand l'écriture reprend. Il suffit de libérer de la place : le
validateur revote de lui-même, sans redémarrage. À chaque période (celle de ses messages
d'état), le nœud lui redemande le vote qu'il avait décidé pour le tour en cours et n'avait
pas pu donner : dès que le disque reprend, ce vote part, dans le même tour. Seul ce qui
avait été décidé est redemandé, jamais un autre vote. Une limite reste : un bloc neuf qu'il
devait proposer pendant la panne est perdu pour ce tour, qui passe au suivant par son délai.

Reprise rapide (`checkpoint.py`, `docs/REPRISE.md`, décembre 2026) : toutes les 300 blocs et à l'arrêt propre,
le nœud écrit `reprise.ckpt`, une image de l'état final (comptes, file de sortie des dépôts,
jetons, pièces, contrats, compteurs) avec la hauteur et le hash du bloc où elle a été prise.
Au démarrage, il la charge, reconstruit l'arbre de Merkle à partir d'elle et compare la racine
obtenue à celle de l'en-tête du bloc correspondant sur le disque ; si tout concorde, seuls les
blocs suivants sont relus (quelques secondes au lieu de la chaîne entière). À la moindre
différence (fichier altéré, autre réseau, image en avance sur les blocs du disque, racine qui
ne correspond pas, masse monétaire ou file des retraits incohérente, index des adresses en
retard), l'image est ignorée, l'image précédente (`.precedent`) est essayée, et à défaut la
chaîne est relue depuis la genèse comme avant : le fichier n'est jamais cru sur parole
(`REGAM_REPLAY_ALL=1` force cette relecture). Le journal du nœud dit
ce qui s'est passé (« reprise rapide : état repris au bloc N » ou « point de reprise ignoré »).
Les reçus de contrats et les mesures des blocs antérieurs à l'image ne sont pas reconstruits
(ce sont des commodités de l'API, pas la chaîne). L'écriture est atomique (fichier temporaire
puis renommage) : une coupure pendant l'écriture laisse l'image précédente intacte.

Vie d'une époque : au premier bloc, la graine du puzzle devient le hash du dernier bloc de
l'époque précédente, que personne ne peut connaître à l'avance → chaque identité résout son
puzzle et envoie son ticket → au premier bloc de l'époque suivante, le pool est partagé
entre les tickets et le nouveau comité est tiré au sort parmi les candidats.

## Mesures

Machine de test : 2 cœurs, Python 3.13, 20 000 transferts signés, blocs de 5 000 transactions.
Ces chiffres datent de la version 0.8 (Ed25519). En version 0.9 (ML-DSA-65), sur la même
machine : environ 10 000 tx/s par nœud au lieu de 18 000, mesurés par `python3 -m regam bench`.
Le débit du réseau est désormais limité par la taille des blocs (1 000 transactions toutes les
2 secondes, soit 500 tx/s par shard), pas par le calcul : voir le chapitre 17 du white paper.

| Mesure | Résultat |
|---|---|
| Débit d'un nœud, de l'admission à la finalité | ≈ 11 000 tx/s |
| Validation complète d'un bloc de 5 000 tx (4 validateurs, un processus) | ≈ 200 ms |
| Finalité d'un petit bloc (4 validateurs, sans latence réseau) | 8 à 11 ms |
| Résolution du puzzle du testnet (16 Mo) | 2 à 6 secondes |
| Vérification d'un ticket du testnet | ≈ 45 ms |

Le goulot du débit est la vérification des signatures ; elle est répartie sur tous les cœurs,
donc le débit monte avec la machine. Sur le réseau, un bloc est produit toutes les 2 secondes
quelle que soit la machine : c'est la règle, pas une limite.

Simulateur multi-shards, même machine : 12 000 transferts, 4 validateurs par shard.

| Mesure | Résultat |
|---|---|
| Les 12 000 transferts sur un seul shard | 9 000 à 11 000 tx/s |
| 4 shards, 20 % des transferts entre shards (somme des shards) | 35 000 à 40 000 tx/s, soit ×3,5 à ×4 |
| 4 shards, tous les transferts entre shards | 27 000 à 30 000 tx/s, soit ×2,5 à ×3,3 |
| 8 shards, 20 % des transferts entre shards | ≈ 70 000 tx/s |
| Délai d'un transfert entre shards | crédité au bloc suivant (2 blocs si plus de 2 000 reçus attendent) |

Ces chiffres additionnent les débits des shards, chacun chronométré à part, comme si chaque
shard avait ses propres machines. Ils viennent d'une simulation sur une seule machine et
varient d'un essai à l'autre : ils montrent que le débit suit le nombre de shards et ce que
coûte un transfert entre shards (un débit d'un côté, un crédit avec preuve de l'autre), pas ce
qu'un réseau réel atteindra.

## Limites actuelles

- **Serveurs d'un seul exploitant.** Depuis la version 0.9, chaque validateur peut tourner
  sur son serveur avec une clé créée sur place (genèse à plusieurs), et les nœuds se
  découvrent seuls. Tant que tous les serveurs appartiennent à la même personne, le réseau
  résiste aux pannes d'hébergeur, pas à son exploitant : la décentralisation viendra des
  validateurs tenus par d'autres personnes. Le testnet actuel (deux serveurs, clés du second
  serveur tirées d'un code partagé, `regam adopt`) reste compatible ; la genèse à plusieurs
  est la voie prévue pour le mainnet.
- **Sécurité sans énergie.** Elle repose sur les dépôts bloqués, donc sur la valeur réelle du
  REGAM. Sur un testnet sans valeur, n'importe qui disposant de REGAM d'essai peut entrer au comité.
- Un membre écarté pour silence revient de lui-même à la fin de son exclusion, s'il mine de
  nouveau. Un proposeur peut omettre le vote d'un autre membre dans son bloc ; il ne peut le
  faire écarter que s'il propose 300 blocs de suite.
- **Un comité bloqué ne repart pas seul.** Si un tiers des voix cessent de voter en même
  temps, la chaîne s'arrête jusqu'à leur retour : les absences se comptent en blocs, donc
  personne n'est écarté tant qu'aucun bloc ne s'écrit. La relance se fait à la main
  ([docs/RELANCE.md](docs/RELANCE.md)).
- **Deux blocs finals** sont possibles si un peu plus d'un tiers des voix votent deux fois ;
  ces votes se prouvent et coûtent le dépôt. Jamais reproduit sur le testnet.
- La graine du tirage du comité vient, depuis le bloc 523 801 du mainnet, des valeurs révélées
  par les tickets (règle POLW2) : l'influence d'un mineur ou d'un proposeur est réduite, pas
  nulle. Sans effet tant que tous les candidats siègent.
- **Saturation** : débit limité par connexion et par client de l'API, bannissement
  temporaire des adresses abusives (version 0.9). Une attaque venue de milliers d'adresses
  à la fois reste possible : les limites protègent un nœud, pas la bande passante de son
  serveur. Un pare-feu chez l'hébergeur reste conseillé.
- **Découverte des pairs** sans réputation : un nœud tire au hasard parmi les adresses
  apprises ; un attaquant qui annonce beaucoup d'adresses peut occuper une partie des
  connexions sortantes d'un nouveau nœud (les pairs épinglés dans `config.json` restent
  toujours connectés). Un observateur du réseau voit quels nœuds se parlent et le volume
  échangé, pas le contenu.
- Le protocole chiffré suit la spécification Noise et interopère avec une implémentation de
  référence, mais **n'a pas été audité**.
- **Clés en clair sur disque** (droits 600) ; API sans authentification ni limitation de
  débit : n'ouvrir à Internet qu'un nœud en lecture seule (`rpc_allow_tx: false`).
- Des blocs vides sont produits en continu, comme le prévoit le calendrier d'émission.
- **Python** : le planificateur parallèle est implémenté et testé, mais les vagues
  s'exécutent l'une après l'autre ; le white paper prévoit un cœur en Rust ou en Go.
- Le proposeur est connu un bloc à l'avance ; un proposeur qui publie deux blocs n'est pas
  encore puni ; une identité exclue ne peut pas revenir.
- Redémarrage : reprise rapide depuis `reprise.ckpt` (voir « Redémarrage »), sinon relecture
  de toute la chaîne. La reprise après l'arrêt de tous les validateurs est testée sur une
  seule machine, pas entre serveurs.
- **Shards : simulés seulement.** Le réseau réel tourne sur un seul shard ; voir la section
  « Shards » pour ce qui manque.
- **Post-quantique (version 0.9), avec deux réserves** : chaque transaction transporte encore
  sa clé publique de 1 953 octets ; et la preuve post-quantique de l'identité des nœuds
  (0.9.5) ne protège que si deux conditions sont réunies : les validateurs sont à jour et
  réglés sur `pinned`, et leurs empreintes ont été vérifiées d'après leurs fiches signées.
  En `learn`, le réglage par défaut, un nœud accepte encore un pair qui ne présente que sa
  clé X25519, et la preuve n'ajoute aucune protection. Sur le mainnet, aucune des deux
  conditions n'est remplie aujourd'hui. Cette preuve n'a été essayée que sur une seule
  machine, pas entre serveurs ; elle n'a fait l'objet ni d'une analyse formelle ni d'un audit
  externe. Voir [docs/AUTHENTIFICATION-PQ.md](docs/AUTHENTIFICATION-PQ.md),
  [docs/QUALIFICATION-0.9.5.md](docs/QUALIFICATION-0.9.5.md) et le chapitre 17 du white paper.
- **Revue de sécurité interne** (décembre 2026, voir [SECURITY.md](SECURITY.md)) : deux failles corrigées, risques restants listés. Pas d'audit extérieur.

## Suite

1. Validateurs sur quatre serveurs et plus, tenus par des personnes différentes. Fait en
   v0.9 : clés créées sur chaque serveur, découverte des pairs, limitation de débit.
   Reste : lancer le réseau sur les serveurs loués, puis l'ouvrir à d'autres exploitants
2. Shards sur le réseau réel : chaîne de coordination, répartition aléatoire des validateurs,
   transport des reçus
3. Groupes de minage
4. Gouvernance par vote des détenteurs de dépôts
5. Hidden Mode au niveau transaction
6. Points de contrôle pour nœuds légers, instantanés et élagage de l'état
7. Cœur en Rust ou en Go, puis audit externe
