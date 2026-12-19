# Mettre à jour les validateurs

Auteur : Aziz Mernissi

Deux scripts. `deploy/mise-a-jour.sh` met à jour **un** serveur. `deploy/mise-a-jour-tous.sh`
met à jour **tous** les serveurs depuis un ordinateur, l'un après l'autre. Révision du
17 décembre 2026 (R4), après la troisième relecture indépendante (celle de la R3).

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
2. **Avant d'arrêter quoi que ce soit** : la chaîne avance ; et le quorum tient sans ce
   validateur, compté avec les votes que **la chaîne elle-même a vérifiés et comptés** (voir
   plus bas), pondérés par les voix. **Chaque bloc**, depuis le début du contrôle jusqu'au
   **dernier dont les votes sont connus** (celui d'avant la pointe : la pointe porte ses
   votes), doit garder le quorum sans ce validateur ; il faut au moins 5 nouveaux blocs.
   Plusieurs blocs peuvent arriver pendant qu'on lit : la lecture continue tant qu'un bloc
   devient lisible, et la dernière lecture avant la décision est celle de la pointe, qui
   n'a pas bougé. Le bloc qui porte les votes du dernier bloc examiné doit avoir au plus
   30 secondes (sinon, le nœud rattrape peut-être la chaîne : rien n'est décidé). Le
   comité doit être le même au début et à la fin. Sinon, nouvelle observation (trois au
   plus), puis refus.
3. **Avant que le code change**, le script note sur le disque ce qu'il fait (pour reprendre
   après une coupure), les relances de la passerelle et du mineur qui seront obligatoires,
   et une **sauvegarde vérifiée** de l'unité systemd et du raccourci `regam` (voir plus
   bas). Puis **la nouvelle version** est installée, elle se charge, et ses règles sont
   comparées à celles de l'ancienne (le premier bloc où elles diffèrent est affiché). La
   relance est **préparée** (dépendances, unité systemd : `deploy/validator.sh preparer`)
   **sans arrêter le validateur**, et les **caches Python** du code sont effacés (voir plus
   bas). Toutes les préparations sont finies : alors seulement, le quorum est compté **de
   nouveau** (la décision finale), avec le siège et le rôle. Si le quorum ne tient plus, ou
   si ce validateur a quitté le comité depuis le début, l'ancienne version est remise, avec
   l'unité systemd d'avant, et rien n'est relancé.
4. **La relance du validateur seul** (`deploy/validator.sh relancer`). Sa **demande de
   redémarrage** (`systemctl restart regam-validator`) passe par un **garde** : à
   l'instant même, il relit **les votes devenus vérifiables depuis la décision**, le
   comité et l'heure du dernier bloc, puis la hauteur **en dernier** : si un bloc est
   venu pendant ces lectures, il recommence. Chacun de ces blocs doit garder le quorum sans
   ce validateur, le comité doit être celui de la décision, et le dernier bloc doit avoir
   au plus 30 secondes (une chaîne arrêtée ne démontre rien). Puis, sans plus rien lire :
   la marge d'activation (au retour) et l'âge de la décision, au plus 30 secondes **au
   moment de répondre**. Sinon, la demande **ne part pas** : rien n'est
   arrêté, l'ancienne version est remise, code 1. Puis **la relecture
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
contrôle écarte un vote mal signé, mais le vote reste dans les octets sur le disque. Ce
n'est donc pas une preuve. Les votes que la chaîne a vérifiés et comptés pour le bloc *h*
sont **ceux que porte le bloc *h+1*** : chaque nœud les vérifie un par un avant d'accepter
ce bloc (et le décompte des absences se fait avec eux). Le script les lit **dans la base du
validateur** (`chain.db`, en lecture seule, sous le compte du service), décodés avec le code
de la version demandée ; il vérifie que ce bloc suit bien le bloc *h* que donne l'API et
que chaque vote est pour ce bloc. Cette lecture est la même pour toutes les versions : la
0.9.3, qui tourne sur les serveurs avant la mise à jour, ne donne pas `counted_signers`,
et le quorum se démontre quand même avec des votes réellement vérifiés, dès le premier
serveur. (`counted_signers`, ajouté dans l'API en lecture seule, sert aux explorateurs et à
`comparer-api-rust.py`.)

**La référence.** Par défaut, la passerelle publique `https://blockchain.pay212.online`. On
peut en donner plusieurs, essayées dans l'ordre (`REGAM_REFERENCE="URL1 URL2"`). Une
référence n'est utilisée que si elle est **joignable, sur la genèse attendue,
indépendante** et **complète** (hauteur, empreinte et racine d'état présentes) ; sinon, la
suivante est essayée. **Indépendante** : son identité réseau (`/peers`) n'est celle d'aucun
nœud de cette machine, **toutes lues** : celle du validateur, et celle de la passerelle de
cette machine sauf si systemd dit qu'elle n'existe pas ou qu'elle est arrêtée. Si l'une
ne peut pas être lue, aucune référence n'est jugée indépendante : code 5, la comparaison
n'est pas faite. **L'écart de hauteur**, après 90 s d'attente : une référence **en retard
de plus de 30 blocs** est périmée, la suivante est essayée ; une référence **en avance de
plus de 30 blocs**, c'est ce validateur qui ne suit pas : c'est un échec (retour à
l'ancienne version, comme pour une divergence), pas une référence à passer. Une erreur de
**ce** validateur est un échec, jamais prise pour une référence absente. Une divergence
vérifiée (empreinte ou racine d'état différente au bloc commun) arrête tout. Si aucune
référence ne sert : code 5. Dans un lot, la comparaison est faite par
`mise-a-jour-tous.sh`, entre deux serveurs (la passerelle publique est sur l'un d'eux :
elle ne serait pas indépendante pour celui-là).

**Le retour à l'ancienne version** (si le validateur ne va pas, avant l'étape 6) se fait
avec **la propre commande de mise à jour de l'ancienne version** : `bash
deploy/validator.sh`, sans argument, qui existe dans toutes les versions, 0.9.3 comprise
(elle écrit son unité systemd et relance le validateur). Le script ne demande jamais à
l'ancienne version une action qu'elle ne connaît pas. Ensuite, il vérifie que le
validateur tourne l'ancienne version (une API sans champ « version », ou une autre
version que la nouvelle), suit la chaîne, et **vote** dans 10 nouveaux blocs ; sinon,
code 2. Le retour est **refusé** :

- si l'ancienne version ne pourrait plus suivre la chaîne (une règle qu'elle ne connaît pas
  est active, ou le sera dans moins de 1 800 blocs) : « RETOUR IMPOSSIBLE », code 2. C'est
  vérifié au début du retour, **de nouveau juste avant** la commande de l'ancienne
  version, et une troisième fois par le garde, à sa demande de redémarrage ;
- si le validateur **peut encore voter** et que le quorum des autres sans lui **n'est pas
  démontré** : « RETOUR REFUSE », code 2. Seul « arrêté » dans systemd (inactive ou failed)
  dit qu'il ne vote pas. Une API qui ne répond pas, un service que systemd relance en
  boucle, ou une lecture ratée de systemd **ne prouvent pas** qu'il ne vote pas : le quorum
  des autres doit alors être démontré, avec les votes comptés, sur des blocs récents, puis
  **confirmé par le même garde** à la demande de redémarrage de la commande de l'ancienne
  version (et, si systemd disait « arrêté », le garde vérifie qu'il le dit encore, et que
  la chaîne est encore sous la marge : sa hauteur est estimée comme au début du retour,
  au moins un bloc toutes les 2 secondes, ou lue si l'API répond encore). Si la
  participation ne peut pas être lue, ou si le garde refuse, le retour est refusé : la
  nouvelle version reste (avec son unité systemd), et la ligne RESULTAT donne la commande
  du retour à la main, à lancer seulement après avoir vérifié le quorum.

**Déjà à jour.** Si la version demandée est déjà installée, le validateur n'est pas
relancé, mais tout est vérifié comme après une mise à jour (étapes 1, 5, 6 et 7). La
passerelle ou le mineur qui ont une **relance obligatoire** pour ce commit la reçoivent ;
un service qui ne va pas est relancé, lui seul (une passerelle ou un mineur ne vote pas).
Ces relances obligatoires sont notées **avant que le code change** : une coupure à
n'importe quel moment ne les perd pas. Une obligation n'est retirée qu'après une relance
vérifiée (un nouveau processus qui tient), ou si systemd dit pour sûr que le service
n'existe pas sur cette machine, ou qu'il est désactivé et arrêté ; **une lecture ratée de
systemd ne retire jamais une obligation** (code 4, et elle reste pour la fois suivante).
Un validateur encore mis à l'écart reste un arrêt (code 3), à chaque lancement.

**Les caches Python.** Python ne vérifie un fichier `.pyc` que par la date et la taille de
sa source : deux versions d'un même fichier, de même taille, installées dans la même
seconde, partageraient un cache, et l'ancien code serait chargé. Les Python du script ne
lisent aucun cache (`-X pycache_prefix` vers un dossier vide, `-B`) ; les caches du code
(`__pycache__`) sont effacés à chaque changement de version, avant toute relance, dans
les deux sens.

**La sauvegarde de l'unité systemd.** Avant que le code change, l'unité
`regam-validator.service` et le raccourci `/usr/local/bin/regam` sont copiés dans un
dossier temporaire ; chaque copie est **comparée à l'original** et son empreinte SHA-256
est écrite dans un manifeste ; seulement alors le dossier devient la sauvegarde. Une copie
incomplète (disque plein) arrête tout : rien n'a été changé, l'original reste intact. Une
sauvegarde n'est crue intacte que si son manifeste est complet (il finit par une fin de
ligne) et a **exactement deux lignes**, une pour l'unité et une pour le raccourci, chacune
« empreinte SHA-256 (64 caractères hexadécimaux) et nom » ou « absent et nom » (et le
fichier n'est alors pas dans la sauvegarde), et que chaque copie a l'empreinte donnée.
Pour remettre l'unité d'avant (annulation), chaque fichier est copié à côté, vérifié, puis
mis en place, puis vérifié de nouveau. Si l'intégrité ne peut pas être démontrée (à
l'annulation, ou à la reprise d'une mise à jour coupée), rien n'est remis, **la sauvegarde
est gardée**, le code est **2**, et le lancement suivant refuse de commencer tant que
quelqu'un n'a pas regardé (puis supprimé le dossier `.git/regam-maj-sauvegarde`).

**Une seule mise à jour à la fois** sur un serveur (verrou `/run/lock/regam-mise-a-jour.lock`).

**Une connexion coupée** (SSH) n'arrête pas une mise à jour commencée : le script va au
bout, et tout est écrit dans `/var/log/regam/mise-a-jour.log` sur le serveur. Ce journal
doit être un fichier ordinaire qui accepte une première ligne, sinon rien ne commence ; à
la fin, son écriture est vérifiée (l'écrivain a fini sans erreur et la ligne RESULTAT est
sa dernière ligne) : sinon, c'est dit **après** la ligne RESULTAT, et le code n'est jamais 0
(2). **Une interruption** (Ctrl+C) avant la relance remet l'ancienne version et son unité
systemd ; après la relance, le script s'arrête (code 2) et la même commande, relancée,
vérifie tout. **Une mise à jour tuée** (panne, `kill -9`), à n'importe quelle étape,
**reprend** là où elle en était au lancement suivant de la même commande, avec toutes ses
vérifications, même depuis la 0.9.3 (dont l'API ne donne pas sa version : une API qui
répond sans ce champ, c'est l'ancienne version qui tourne encore) ; le validateur n'est
relancé qu'une fois.

La dernière ligne affichée dit le résultat :

- `RESULTAT : REUSSI` (code 0) : la nouvelle version tourne, le validateur suit la chaîne
  et vote, la passerelle et le mineur aussi, et le contrôle final est bon ;
- `RESULTAT : DEJA A JOUR` (code 0) : rien à installer, et tout a été vérifié ;
- `RESULTAT : ECHEC` (code 1) : la raison est écrite ; l'ancienne version a été remise
  (elle suit la chaîne et vote), ou rien n'a été changé ;
- `RESULTAT : ECHEC` (code 2), à regarder tout de suite (`journalctl -u regam-validator -n
  80`), ne rien mettre à jour d'autre avant : **retour impossible** (une règle que
  l'ancienne version ne connaît pas est active ou proche), **retour refusé** (le quorum ne
  tiendrait pas, ou la participation du validateur ne peut pas être lue), l'ancienne
  version remise **ne vote pas**, ou le validateur **ne va plus au contrôle final**, ou
  l'unité systemd d'avant **n'a pas pu être remise de façon vérifiée** (sa sauvegarde est
  gardée) ; ou bien le journal du serveur n'a pas tout reçu (dit après la ligne RESULTAT) ;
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
   (deux noms pour une même machine donnent la même identité : refusé), **toutes avec un
   siège actif au comité** (une identité mise à l'écart, absente du comité, ou dont le
   processus ne valide pas : rien ne commence), toutes sur la genèse attendue.
3. **Les mises à jour, une par une** : `git fetch` ; le commit existe sur le serveur ; le
   script est extrait, vérifié, et lancé en mode lot (`REGAM_LOT=1` : `REGAM_FORCER` et
   `REGAM_REFERENCE=non` y sont refusés). Il faut **une seule** ligne `RESULTAT`, **la
   dernière**, `REUSSI` ou `DEJA A JOUR`, **et** le code 0, **et** un journal local écrit
   sans erreur. Puis le code en place doit être ce commit ; **l'inventaire est refait sur
   tous les serveurs** (mêmes identités qu'au premier, toutes avec un siège actif) ; et la
   chaîne de ce serveur est **comparée à celle d'un autre serveur** (même genèse, au plus
   30 blocs d'écart, un bloc commun : même empreinte, même racine d'état). Chaque lecture
   par SSH est vérifiée (le code de la commande distante, et **exactement une ligne de deux
   valeurs**) **avant** que ses valeurs servent : une ligne complète suivie d'une connexion
   coupée, ou d'une autre ligne, n'est pas lue.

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
