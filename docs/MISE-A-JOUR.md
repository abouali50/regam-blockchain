# Mettre à jour les validateurs

Auteur : Aziz Mernissi

Deux scripts. `deploy/mise-a-jour.sh` met à jour **un** serveur. `deploy/mise-a-jour-tous.sh`
met à jour **tous** les serveurs depuis un ordinateur, l'un après l'autre. Révision du
17 décembre 2026 (R3), après la seconde relecture indépendante de la R2.

## Règle de sécurité

Un seul serveur à la fois. La chaîne avance tant que plus des deux tiers des voix
votent : avec cinq validateurs de 10 voix (50 voix, quorum 34), un seul peut être
arrêté (il en reste 40) ; avec deux arrêtés, il en reste 30 et la chaîne s'arrête. Les
deux scripts respectent cette règle tout seuls : le premier refuse d'arrêter un
validateur si, sans lui, ceux qui votent n'ont pas le quorum, et le vérifie **juste avant
l'arrêt** ; le second attend qu'un serveur suive la chaîne **et vote de nouveau** avant de
toucher au suivant. Une telle vérification réduit le risque ; elle ne peut pas prédire
une panne qui arriverait au même moment ailleurs.

Une version qui change les règles de la chaîne se vérifie d'abord sur une copie du
mainnet (`deploy/verifier-rejeu.sh`). Ces scripts ne remplacent pas cette vérification.

**Jamais `... | bash`.** Si le programme qui écrit dans le tuyau échoue (`curl`, `git show`),
`bash` reçoit une entrée vide et rend 0 sans avoir rien fait. Les scripts sont donc
toujours écrits dans un fichier, vérifiés, puis lancés. Il n'y a pas de version par
défaut : on donne toujours l'identifiant complet du commit (40 caractères).

## Un serveur

Sur le serveur, en root, en remplaçant `<commit>` par l'identifiant complet, aux quatre
endroits :

```
cd /opt/regam && git fetch -q origin && git show <commit>:deploy/mise-a-jour.sh > /root/mise-a-jour.sh && [ "$(git hash-object /root/mise-a-jour.sh)" = "$(git rev-parse <commit>:deploy/mise-a-jour.sh)" ] && bash -n /root/mise-a-jour.sh && bash /root/mise-a-jour.sh <commit>
```

(Le fichier extrait doit avoir la même empreinte git que dans le commit, et une syntaxe
correcte, avant d'être lancé.)

Ce que le script vérifie, dans l'ordre :

1. **La machine et l'identité.** L'unité systemd `regam-validator` existe et est activée
   (une lecture ratée de systemd n'est jamais prise pour « pas de validateur ») ; sinon,
   rien n'est changé (une machine qui n'a qu'une passerelle est une passerelle
   observatrice : ce script ne la met pas à jour). La clé `/var/lib/regam-validator/key.json`
   est lisible ; le service utilise bien ce dossier (`--home` de son unité) ; le nœud est
   sur la **genèse attendue** (celle du mainnet par défaut) ; l'identité est au comité (ou
   mise à l'écart pour un temps) ; et le processus se dit validateur (`is_validator`)
   exactement quand cette identité a un siège. Seule l'adresse publique est affichée,
   jamais la clé.
2. **Avant d'arrêter quoi que ce soit** : la chaîne avance (deux hauteurs valides, la
   seconde plus haute) ; et le quorum tient sans ce validateur, compté sur **5 nouveaux
   blocs** produits après le début du contrôle, avec les votes que **la chaîne elle-même a
   vérifiés et comptés** (`counted_signers`, voir plus bas), pondéré par les voix. Un
   validateur « vote » s'il est dans au moins 4 de ces 5 blocs ; et **le dernier bloc
   examiné** doit garder le quorum sans ce validateur (un pair qui vient de s'arrêter n'y
   est plus). L'observation recommence si le comité change pendant elle, ou si la chaîne
   a avancé de plus de 3 blocs depuis le dernier bloc examiné (trois essais au plus).
3. **La nouvelle version** est installée, se charge, et ses règles sont comparées à celles
   de l'ancienne (le premier bloc où elles diffèrent est affiché). La relance est
   **préparée** (dépendances, unité systemd : `deploy/validator.sh preparer`) **sans arrêter
   le validateur**. Puis le quorum est compté **de nouveau, juste avant l'arrêt**, avec le
   siège et le rôle : si ce validateur a quitté le comité depuis le début, ou si le
   quorum ne tient plus, l'ancienne version est remise et rien n'est relancé.
4. **La relance du validateur seul** (`deploy/validator.sh relancer`), puis **la relecture
   de la chaîne** : quelques secondes depuis le point de reprise ; sans lui, toute la chaîne
   (454 039 blocs en 1 317 s à Paris le 16 décembre 2026). Le script attend tant que **le
   même programme** tourne. Puis il attend que le validateur ait **rattrapé la hauteur
   d'avant l'arrêt**, et lit la **hauteur de reprise** : une lecture ratée n'est jamais
   prise pour 0.
5. **Après la relance** : la version annoncée est celle installée ; la genèse ; le rôle ;
   la chaîne avance ; elle est la même que celle d'une **référence utilisable** ; et **la
   voix du validateur est dans au moins 8 de 10 nouveaux blocs, tous postérieurs à la
   hauteur de reprise**, avec les votes comptés par la chaîne.
6. **Alors seulement**, la passerelle publique (`regam-public`) et le mineur
   (`regam-mineur`), s'ils sont installés, sont relancés **un par un** et contrôlés : un
   **nouveau processus** qui tient ; le service tourne ; la passerelle annonce la même
   version et la même genèse, et la chaîne avance chez elle (son port est lu dans
   `/var/lib/regam-public/config.json`). Chaque résultat est écrit à part.
7. **Un contrôle final du validateur**, après la passerelle et le mineur : il répond, a la
   bonne version, suit la chaîne et vote dans 10 nouveaux blocs.

**Les votes comptés.** `/block/<h>` donne `signers` : le certificat gardé avec le bloc, plus
les votes que porte le bloc suivant. Un certificat est gardé tel qu'il est arrivé : son
contrôle écarte un vote mal signé, mais le vote reste dans les octets sur le disque. Le
champ `counted_signers` (ajouté dans cette révision, en lecture seule, Python et Rust) ne
donne que les votes que la chaîne a elle-même vérifiés et comptés : ceux que porte le bloc
suivant (ceux que compte aussi le décompte des absences), ou, pour le dernier bloc, ceux
vérifiés un par un. Un nœud plus ancien ne le donne pas : le script lit alors `signers` et
l'écrit en toutes lettres (« ATTENTION : votes lus dans le certificat brut »). C'est le cas
des validateurs encore en 0.9.3 pendant le lot.

**La référence.** Par défaut, la passerelle publique `https://blockchain.pay212.online`. On
peut en donner plusieurs, essayées dans l'ordre (`REGAM_REFERENCE="URL1 URL2"`). Une
référence n'est utilisée que si elle est **joignable, sur la genèse attendue,
indépendante** (son identité réseau, `/peers`, n'est pas celle d'un nœud de cette machine),
**récente** (au plus 30 blocs d'écart après 90 s d'attente) et **complète** (hauteur,
empreinte et racine d'état présentes). Sinon, la suivante est essayée. Une erreur de **ce**
validateur est un échec, jamais prise pour une référence absente. Une divergence vérifiée
(empreinte ou racine d'état différente au bloc commun) arrête tout. Si aucune référence ne
sert : code 5, la comparaison n'est **pas réalisée**. Dans un lot, la comparaison est faite
par `mise-a-jour-tous.sh`, entre deux serveurs (la passerelle publique est sur l'un d'eux :
elle ne serait pas indépendante pour celui-là).

**Le retour à l'ancienne version** (si le validateur ne va pas, avant l'étape 6) : refusé
si l'ancienne version ne pourrait plus suivre la chaîne (une règle qu'elle ne connaît pas
est active, ou le sera dans moins de 1 800 blocs) ; et, **si le validateur tourne encore**,
le quorum des autres est vérifié d'abord, comme avant l'arrêt : s'il ne tient pas, le
retour est refusé et la nouvelle version reste (code 2). Un validateur qui ne tourne plus
ne retire aucune voix : son retour se fait directement.

**Déjà à jour.** Si la version demandée est déjà installée, le validateur n'est pas
relancé, mais tout est vérifié comme après une mise à jour (étapes 1, 5, 6 et 7). La
passerelle ou le mineur qui **attend une relance** pour ce commit (noté après un arrêt aux
codes 3, 4 ou 5) la reçoit ; un service qui ne va pas est relancé, lui seul (une
passerelle ou un mineur ne vote pas). Un validateur encore mis à l'écart reste un arrêt
(code 3), à chaque lancement.

**Une seule mise à jour à la fois** sur un serveur (verrou `/run/lock/regam-mise-a-jour.lock`).

**Une connexion coupée** (SSH) n'arrête pas une mise à jour commencée : le script va au
bout, et tout est écrit dans `/var/log/regam/mise-a-jour.log` sur le serveur. **Une
interruption** (Ctrl+C) avant la relance remet l'ancienne version ; après la relance, le
script s'arrête (code 2) et la même commande, relancée, vérifie tout. **Une mise à jour
tuée** entre l'installation du code et la relance (panne, `kill -9`) **reprend** là où elle
en était au lancement suivant de la même commande.

La dernière ligne affichée dit le résultat :

- `RESULTAT : REUSSI` (code 0) : la nouvelle version tourne, le validateur suit la chaîne
  et vote, la passerelle et le mineur aussi, et le contrôle final est bon ;
- `RESULTAT : DEJA A JOUR` (code 0) : rien à installer, et tout a été vérifié ;
- `RESULTAT : ECHEC` (code 1) : la raison est écrite ; l'ancienne version a été remise
  (ou rien n'a été changé) ;
- `RESULTAT : ECHEC` (code 2), à regarder tout de suite (`journalctl -u regam-validator -n
  80`), ne rien mettre à jour d'autre avant : **retour impossible** (une règle que
  l'ancienne version ne connaît pas est active ou proche), **retour refusé** (le quorum ne
  tiendrait pas), ou le validateur **ne va plus au contrôle final** ; la nouvelle version
  reste en place ;
- `RESULTAT : ARRET` (code 3) : la version tourne et suit la chaîne, mais le validateur ne
  vote pas : il a été mis à l'écart (absence trop longue), ou n'est plus au comité. On
  attend qu'il revote, puis on relance la même commande, avant le serveur suivant ;
- `RESULTAT : ARRET` (code 4) : le validateur est à jour et vote, mais la passerelle ou le
  mineur de ce serveur ne va pas (la ligne au-dessus dit lequel et pourquoi). Après avoir
  regardé (`journalctl -u regam-public -n 50`), relancer la même commande ;
- `RESULTAT : ARRET` (code 5) : le validateur est à jour et vote, mais aucune référence
  utilisable : la comparaison n'a pas été faite. Relancer la même commande quand une
  référence répond.

**Pas de retour à une version qui ne suit plus la chaîne.** Exemple : la 0.9.3.1 partage le
pool selon le dépôt à partir du bloc 682 201. Installée avant le bloc 680 400 environ, un
échec remet la 0.9.3. Après, plus de retour automatique : la 0.9.3 paierait le pool par
ticket au bloc 682 201 et quitterait la chaîne.

## Tous les serveurs

Sur l'ordinateur, une seule fois, écrire la liste des serveurs dans
`~/.regam/serveurs.txt` : **exactement deux mots par ligne**, un nom puis
`utilisateur@adresse`, un serveur par ligne (les lignes vides et ce qui suit `#` sont
ignorés). L'ordinateur doit pouvoir se connecter à chacun par clé SSH.

Puis, à chaque mise à jour, le script **de la version installée**, d'abord écrit dans un
fichier, vérifié avec l'empreinte SHA-256 donnée avec la version, puis lancé (`<commit>`
aux deux endroits, `<empreinte>` donnée avec la version) :

```
curl -fsSL -o mise-a-jour-tous.sh https://raw.githubusercontent.com/abouali50/regam-blockchain/<commit>/deploy/mise-a-jour-tous.sh && echo "<empreinte>  mise-a-jour-tous.sh" | shasum -a 256 -c - && bash -n mise-a-jour-tous.sh && bash mise-a-jour-tous.sh <commit>
```

Ce que fait le lot :

1. **La liste** : chaque ligne a un nom et une destination ; pas de nom ni de destination
   en double ; autant de serveurs que de validateurs attendus (5 ;
   `REGAM_VALIDATEURS_ATTENDUS` sinon). Sinon, rien ne commence.
2. **L'inventaire, en lecture seule, avant toute mise à jour** : sur chaque serveur, le
   script de ce commit est extrait, vérifié (non vide, même empreinte git, syntaxe), puis
   lu en mode `--identite`. Il faut autant d'identités **distinctes** que de serveurs
   (deux noms pour une même machine donnent la même identité : refusé), toutes au comité,
   toutes sur la genèse attendue.
3. **Les mises à jour, une par une** : `git fetch` ; le commit existe sur le serveur ; le
   script est extrait, vérifié, et lancé en mode lot (`REGAM_LOT=1` : `REGAM_FORCER` et
   `REGAM_REFERENCE=non` y sont refusés). Il faut **une seule** ligne `RESULTAT`, **la
   dernière**, `REUSSI` ou `DEJA A JOUR`, **et** le code 0, **et** un journal local écrit
   sans erreur. Puis le code en place doit être ce commit, l'identité celle de
   l'inventaire, et la chaîne de ce serveur est **comparée à celle d'un autre serveur**
   (même genèse, au plus 30 blocs d'écart, un bloc commun : même empreinte, même racine
   d'état).

Au premier écart, tout s'arrête : les serveurs suivants ne sont pas touchés, et « TOUS LES
SERVEURS SONT A JOUR » n'est jamais affiché. Un seul lot à la fois sur l'ordinateur (verrou
`~/.regam/lot.verrou`). Si la connexion coupe pendant une mise à jour, celle-ci va au bout
sur le serveur ; le lot s'arrête et le dit.

## La genèse officielle, hors ligne

`deploy/lire-genese.py` lit une copie de `genesis.json` sans rien changer : il calcule
l'empreinte de la genèse et lit `slash_bps` **à partir du même objet** (celui que le nœud
construit), et compare l'empreinte à celle du mainnet :

```
python3 deploy/lire-genese.py <copie de genesis.json>
```
