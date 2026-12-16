# Essai multisite de la version 0.9.5

Auteur : Aziz Mernissi

La deuxième relecture indépendante de la version 0.9.5
([QUALIFICATION-0.9.5.md](QUALIFICATION-0.9.5.md)) a conclu : **oui, sous conditions**, à un
essai sur un réseau d'essai isolé entre plusieurs sites ; **non** à l'installation sur les
validateurs du mainnet, en `learn` comme en `pinned`, tant que le comportement entre des
serveurs éloignés, la reprise après incident et le rejeu de la chaîne ne sont pas
démontrés. Ce document est le plan de cet essai. Il est écrit **avant** l'essai, pour être
relu avant tout lancement : ce qui est mesuré, ce qui est attendu, ce qui arrête tout.

**État.** Rien n'a été lancé. L'essai ne se lance qu'à la main, par l'opérateur, depuis son
ordinateur.

**Version 2 du plan (16 décembre 2026)**, après la relecture du plan par ChatGPT, qui a
refusé le lancement de la version 1 pour cinq raisons, toutes fondées et corrigées ici :

| Relecture | Correction |
| --- | --- |
| Un validateur du mainnet disparu (service et API) pouvait passer pour « pas de validateur ici », donc pour un succès | Sur un vrai serveur, un validateur du mainnet est **toujours attendu** : son absence est une alarme (chapitre 5) |
| Le mainnet n'était regardé qu'à certains moments | Un **gardien** sur chaque serveur le regarde toutes les 3 secondes et arrête l'essai seul (chapitre 5) |
| La restauration oubliait l'état de signature | La sauvegarde comprend `sign_state.json`, elle est faite nœud arrêté, et un nœud ne démarre pas sans elle (phase 4) |
| Jusqu'à 1,5 Go de mémoire d'essai sur un serveur | 512 Mo pour le nœud, 256 Mo pour le témoin ; 1,5 Go libres exigés ; le gardien garde 700 Mo au serveur |
| Le nettoyage pouvait enlever ce qui existait avant, et dire « réussi » malgré une erreur | Il n'enlève que ce que l'essai a créé (inventaire), puis vérifie qu'il ne reste rien, sinon il échoue |
| Les cinq p95 étaient calculés sur les mêmes horodatages | Chaque serveur mesure l'arrivée des blocs **à sa propre horloge** |
| Une mesure absente ne doit jamais donner un succès | Verdict global : RÉUSSI, ÉCHEC ou **INCOMPLET** |
| Les pluies ne doivent pas toucher les validateurs réels | **La phase 5 n'est pas faite sur ces serveurs** |
| Une seule mesure de référence | Deux, et la moins bonne sert de référence |
| Le réglage `pinned` réellement chargé | Lu dans ce que le nœud écrit à son démarrage |
| Versions figées avant l'installation | `installer` exige la version essayée, en entier |

## 1. Ce que l'essai est, et ce qu'il n'est pas

Un **réseau d'essai** de cinq validateurs, un par serveur, sur les cinq serveurs qui
portent aujourd'hui les validateurs du mainnet : mêmes machines, mêmes distances, mêmes
liaisons. Ce réseau a sa propre genèse, son propre numéro de réseau (le code refuse celui
du mainnet), des clés créées pour l'essai et sans aucune valeur. Il parcourt, sur ces
machines, tout ce qu'une mise en service de la 0.9.5 demanderait : la mise à jour un
serveur à la fois, les fiches, le passage en `pinned`, les incidents, le retour arrière.

Ce n'est pas :

- **une installation sur le mainnet.** Les validateurs du mainnet ne sont ni arrêtés, ni
  mis à jour, ni reconfigurés. Leurs dossiers, leurs clés et leur code ne sont pas
  ouverts en écriture ;
- **une attestation des identités réelles.** Les fiches de l'essai sont celles de clés
  d'essai. Les vingt associations du mainnet restent à vérifier le jour venu ;
- **un rejeu du mainnet.** Voir le chapitre 7 ;
- **une preuve de sécurité.** Un essai montre qu'un parcours fonctionne, pas qu'un
  protocole est sûr.

## 2. Ce que l'essai installe sur un serveur, à côté du mainnet

| | Essai | Mainnet (jamais modifié) |
| --- | --- | --- |
| Code | `/opt/regam-essai` | `/opt/regam` |
| Données | `/var/lib/regam-essai` | `/var/lib/regam`, `/var/lib/regam-validator` |
| Services | `regam-essai`, `regam-essai-temoin` | `regam-validator`, `regam-node@N` |
| Ports | 28600 (réseau), 28601 (API locale) ; témoin : 28610, 28611 | 26600 à 26607 |
| Utilisateur | `regam-essai` | `regam` |

Le nœud d'essai tourne sous un autre utilisateur que le validateur : il ne peut pas lire
ses clés. Il a les mêmes isolements (`ProtectSystem=strict`, un seul dossier en
écriture…) et **passe après lui** : un demi-cœur au plus (`CPUQuota=50%`), 512 Mo au
plus (le témoin : 256 Mo), priorité basse (`CPUWeight=20`, `IOWeight=20`, `Nice=10`). Il n'est pas relancé
tout seul et ne démarre pas avec le serveur. Si le pare-feu `ufw` est actif, les ports
28600 et 28610 sont ouverts, et refermés au nettoyage.

L'outil refuse de travailler ailleurs que dans ses propres dossiers et sur ses propres
ports (`garde_fous`, `deploy/essai_multisite.py` ; essai :
`test_the_server_tool_never_works_on_the_folders_or_ports_of_the_mainnet`).

**Ce que l'essai lit du mainnet**, et rien d'autre : le service tourne-t-il, quelle
version est installée, la hauteur avance-t-elle. Ces trois lectures servent de
garde-fou (chapitre 5).

## 3. Les versions

- **Avant** : `997a32de344e`, la dernière version sans la preuve qui suit **les mêmes
  règles de chaîne** que la version essayée.
- **Essayée** : la tête de `main` au moment de l'installation (0.9.5 avec ses
  précisions). Notée dans le rapport.

Pourquoi pas la version réellement installée sur les validateurs ? Un réseau d'essai
applique toutes les règles dès le premier bloc, dont `DEPOSIT_SHARES`, que les versions
plus anciennes ne connaissent pas : les mêler sur un réseau d'essai l'arrête à la
première fin d'époque, pour une raison sans rapport avec la preuve. Sur le mainnet cette
règle n'est pas programmée. La différence entre la version installée et la version
essayée est donc qualifiée autrement : par le rejeu d'une copie de la chaîne (chapitre 7).
Le relevé note la version installée sur chaque serveur.

Le réseau d'essai a la durée de bloc du mainnet et des époques de 150 blocs : chaque
mesure (160 blocs) traverse une fin d'époque.

## 4. Les commandes

Tout se lance depuis l'ordinateur de l'opérateur, qui a déjà sa clé SSH sur les cinq
serveurs (liste : `~/.regam/serveurs.txt`, celle des mises à jour).

| Commande | Ce qu'elle fait | Durée |
| --- | --- | --- |
| `releve` | regarde les cinq serveurs. **Ne change rien.** | 1 min |
| `installer <commit>` | installe le réseau d'essai sur les cinq serveurs et le démarre, version d'avant. `<commit>` : la version essayée, en entier (40 chiffres), figée pour tout l'essai | 5 min |
| `essai` | l'essai entier, puis le rapport | 50 min environ |
| `essai 3` | reprend à la phase 3 (après un arrêt) | |
| `etat` | où en est le réseau d'essai, et le mainnet | |
| `rapport` | refait le rapport à partir de ce qui a été mesuré | |
| `nettoyer` | enlève tout l'essai des cinq serveurs | 1 min |

`installer` commence par le relevé et **n'installe rien** si un serveur a un obstacle :
port occupé, moins de 1,5 Go de mémoire libre, moins de 3 Go de disque, bibliothèque
manquante, ou un validateur du mainnet qui ne répond pas.

**Les ports, avant d'installer.** Les nœuds d'essai se joignent sur le port 28600 (TCP),
et le témoin de la phase 5 sur le port 28610 du deuxième serveur de la liste. Trois
pare-feu peuvent se trouver sur le chemin :

- `ufw`, sur le serveur : `installer` y ouvre les deux ports, `nettoyer` les referme ;
- **le pare-feu de l'hébergeur**, réglé dans son panneau : l'essai ne peut pas le
  changer. Si un serveur en a un qui ne laisse passer que certains ports, il faut y
  ajouter 28600/tcp (et 28610/tcp sur le deuxième serveur de la liste) avant
  d'installer, et retirer cette règle après le nettoyage. Le relevé signale un serveur
  qui ne répond pas sur ce port ; `installer` vérifie, avant de créer le réseau d'essai,
  que chaque serveur obtient une réponse du port des quatre autres, et s'arrête sinon,
  en nommant le serveur fermé.

Les clés des cinq validateurs d'essai sont créées sur le premier serveur, envoyées à
chaque serveur à travers l'ordinateur de l'opérateur (qui n'en garde rien), puis effacées
du premier serveur.

## 5. Ce qui arrête l'essai

**Le gardien.** Sur chaque serveur, un service à part (`regam-essai-gardien`) tourne tant
que l'essai est installé, et démarre avant tout nœud d'essai. Toutes les 3 secondes, il
regarde, et il **arrête seul les nœuds d'essai de son serveur**, sans attendre l'ordinateur
de l'opérateur, si :

- le validateur du mainnet de ce serveur ne répond plus, ou sa hauteur ne bouge plus
  depuis 40 secondes. Sur un vrai serveur, ce validateur est **toujours attendu** : s'il
  a disparu (service et API), c'est une alarme ;
- l'ordinateur de l'opérateur n'a envoyé aucune commande depuis 10 minutes (connexion
  perdue, ordinateur éteint) ;
- la mémoire libre du serveur passe sous 700 Mo.

Il écrit pourquoi dans `/var/lib/regam-essai/alarme.txt` ; ensuite plus rien de l'essai ne
démarre sur ce serveur, et l'essai s'arrête au premier échange. Le gardien ne touche
jamais au validateur du mainnet.

L'essai s'arrête aussi **tout de suite**, laisse le réseau d'essai tel quel et le dit, dans
chacun de ces cas :

1. **Le validateur du mainnet d'un serveur ne suit plus sa chaîne** : vu par le gardien,
   et aussi vérifié par l'ordinateur après chaque mise à jour, chaque passage en `pinned`
   et à la fin de chaque phase.
2. **Divergence** : deux serveurs n'ont pas le même bloc à la même hauteur.
3. Le comité d'essai n'a plus cinq validateurs, ou un serveur n'a plus ses quatre pairs
   alors qu'il devrait les avoir.
4. Un serveur relancé ne retrouve pas ses pairs et la chaîne en 240 secondes.
5. Une vérification de fiches ne donne pas ce qui est attendu (quatre associations
   garanties par serveur ; ou une seule différente, pendant la rotation).
6. Un serveur qui devrait être refusé par les autres ne l'est pas.
7. Une commande échoue sur un serveur.

Après un arrêt : `etat` pour voir, `essai N` pour reprendre à une phase, `nettoyer` pour
tout enlever.

## 6. Les phases

Les serveurs sont numérotés dans l'ordre de la liste. Les incidents de la phase 4 se font
sur le cinquième ; les pluies de la phase 5 vont du premier vers le deuxième.

### Phase 0 : la mesure de référence

Les cinq serveurs sont sur la version d'avant. **Deux** mesures de 160 blocs sur chacun,
en même temps : l'attente entre l'arrivée de deux blocs **sur ce serveur, à sa propre
horloge** (médiane, p95, p99, maximum), tours manqués, calcul et mémoire du nœud (au plus
haut), lignes écrites au journal, fautes comptées contre un pair. **Les seuils du
chapitre 8 se calculent sur la moins bonne des deux**, serveur par serveur.

### Phase 1 : la mise à jour, un serveur à la fois, en `learn`

Pour chaque serveur : arrêt, changement de version, démarrage (ce que fait
`deploy/mise-a-jour.sh`) ; attente de son retour (ses quatre pairs, la chaîne rattrapée) ;
accord des cinq ; lecture du mainnet de ce serveur. Les deux versions tournent donc
ensemble à chaque étape, à 1 contre 4, 2 contre 3, 3 contre 2, 4 contre 1. Puis la même
mesure que la référence, et le relevé des fautes.

Attendu : aucune divergence ; chaque serveur revient ; aucune faute comptée contre un
pair ; mesure dans les seuils.

### Phase 2 : les fiches et les vingt associations

Chaque serveur donne sa fiche signée (`regam pq --fiche`). Les cinq sont rassemblées en un
fichier. Sur chaque serveur : `--verifier` (attendu : quatre associations identiques,
quatre garanties par un membre du comité), `--fixer`, `--verifier` de nouveau (attendu :
les quatre « fixée par fiche »). Puis chaque serveur est **relancé**, un à la fois, et
vérifié de nouveau.

Attendu : **vingt associations sur vingt**, à trois moments : avant de fixer, après, et
après la relance de chaque serveur. La commande est lancée en root, comme le fera
l'opérateur : elle quitte root pour l'utilisateur du service (c'est la correction B,
essayée ici sur un vrai système).

### Phase 3 : la preuve est exigée (`pinned`), un serveur à la fois

Pour chaque serveur : `regam pq --mode pinned`, relance, et vérification que le nœud
**dit avoir chargé** `pinned` à son démarrage ; retour, accord des cinq, lecture du
mainnet. Puis la mesure, et les vingt associations de nouveau.

Attendu : comme la phase 1.

### Phase 4 : les incidents, sur un serveur, les quatre autres en `pinned`

| | Ce qui est fait | Attendu |
| --- | --- | --- |
| 4a | le nœud est tué sans prévenir (`SIGKILL`), puis relancé | il revient ; ses quatre empreintes sont intactes |
| 4b | le nœud est **arrêté**, ses fichiers sauvegardés (clés, clé post-quantique, empreintes, réglage, **état de signature**) ; son dossier est **effacé**, chaîne comprise ; restauration ; démarrage | il rattrape toute la chaîne et il est accepté ; quatre associations |
| 4c | nouvelle sauvegarde, nœud arrêté ; dossier effacé ; restauration **sans** `node_pq_key.json` : le nœud se fait une nouvelle clé | les quatre autres le **refusent**, et chacun l'écrit dans son journal (exigé) ; il reste sans aucun pair ; **la chaîne continue à quatre** ; puis le fichier de la sauvegarde est remis : il est accepté de nouveau |
| 4d | changement de clé voulu (`--nouvelle-cle`) | refusé par les quatre autres ; sa nouvelle fiche donne « DIFFÉRENTE » chez chacun ; `--fixer --rotation` chez chacun, **sans les relancer** : il est accepté ; vingt associations de nouveau |
| 4e | retour à la version d'avant sur ce serveur | refusé par les quatre autres (il ne prouve plus sa clé), et chacun l'écrit (exigé) ; la chaîne continue à quatre ; remis sur la version essayée : accepté |

**L'état de signature.** Une sauvegarde est toujours faite nœud arrêté, et le nœud reste
arrêté : sauvegarder un validateur qui tourne donnerait un état de signature déjà en
retard, et un nœud restauré depuis elle pourrait signer une seconde fois des hauteurs
déjà signées. Pour la même raison, l'outil refuse d'effacer le dossier d'un nœud relancé
depuis sa sauvegarde, et refuse une sauvegarde sans `sign_state.json`. C'est aussi la
règle à suivre pour les sauvegardes des vrais validateurs.

En 4c, 4d et 4e le réseau tourne à quatre validateurs sur cinq pendant une à deux minutes.
C'est ce que coûte, en `pinned`, un validateur qui perd sa clé ou revient en arrière :
l'essai le montre au lieu de le cacher.

### Phase 5 : les pluies de poignées de main, d'un serveur vers un autre

**Pas faite sur les cinq serveurs des validateurs du mainnet** (décision du
16 décembre 2026, après la relecture). Elle ne se lance qu'avec `REGAM_ESSAI_PLUIES=1`,
sur des serveurs qui ne portent aucun validateur du mainnet. Elle est répétée sur une
machine (chapitre 11). Ce qui suit la décrit pour ce jour-là.

Le premier serveur envoie 60 poignées de main par seconde pendant 30 secondes au
deuxième, quatre fois (des inconnus qui prouvent une clé ; sans preuve ; preuves fausses ;
poignées de main jamais finies), dans deux situations :

- **adresse exemptée** : vers le validateur d'essai du deuxième serveur. Le premier
  serveur est l'un de ses pairs configurés : aucune limite ne s'applique. C'est le pire
  cas pour le calcul ;
- **adresse non exemptée** : vers un **témoin**, un nœud observateur installé pour
  l'occasion sur le deuxième serveur, qui ne connaît que le validateur d'essai de ce
  serveur. Pour lui, le premier serveur est une adresse ordinaire : limitée à deux
  connexions par seconde (dix d'affilée), huit à la fois, et bannie quand elle accumule
  les fautes.

Pour chaque pluie : ce que le nœud visé a fait de chaque poignée de main (acceptée — son
premier message chiffré est arrivé —, refusée, sans réponse), et pendant ce temps sur le
serveur visé : l'attente entre deux blocs, le calcul, la mémoire, le journal. Une mesure
au calme précède.

Attendu : la chaîne garde son rythme ; les cinq validateurs restent connectés ; le témoin
continue de suivre la chaîne ; le validateur du mainnet des deux serveurs n'est pas gêné.

Ce que cette phase ne peut pas mesurer : la limite de 50 nouvelles connexions par seconde
**toutes adresses inconnues confondues**. Il faudrait plus de 25 adresses ; l'essai en a
une. Elle reste couverte par le test local (`tests/test_pq_disponibilite.py`).

### Phase 6 : l'état final

Accord des cinq, vingt associations, total des fautes, lecture du mainnet partout. Puis le
rapport.

## 7. Ce que l'essai ne couvre pas

- **La différence entre la version installée sur le mainnet et la version essayée.**
  Elle se qualifie par le rejeu d'une copie de la chaîne (`deploy/verifier-rejeu.sh`) :
  les deux versions doivent donner le même état aux mêmes hauteurs. C'est une étape à
  part, hors ligne, à faire avant toute installation.
- **Les identités réelles** des cinq validateurs.
- **La limite globale des connexions entrantes** (phase 5).
- **Le nœud Rust** : l'essai porte sur le nœud Python, celui des validateurs.
- **Une coupure entre deux centres** (partition du réseau), un disque plein, une horloge
  déréglée.
- Le chargement réel du mainnet : le réseau d'essai ne porte ni transactions ni tickets
  de mineurs.

## 8. Les seuils, fixés avant l'essai

La référence est la phase 0, serveur par serveur (la moins bonne des deux mesures). Le
rapport écrit « dans les seuils » ou « À EXAMINER » pour les mesures des phases 1 et 3,
puis **un verdict global** en tête :

- **RÉUSSI** : toutes les phases faites, toutes les mesures présentes et dans les seuils,
  20 associations garanties à chaque moment, aucune faute AUTRE, le mainnet toujours en
  marche, aucune alarme du gardien ;
- **ÉCHEC** : un seuil dépassé, une association manquante, une faute AUTRE, le mainnet
  arrêté ou une alarme ;
- **INCOMPLET** : une mesure ou une vérification manque, ou l'essai n'est pas allé au
  bout. Jamais un succès.

| Grandeur | Seuil |
| --- | --- |
| Divergence, perte du mainnet | aucune : arrêt immédiat (chapitre 5) |
| Attente entre l'arrivée de deux blocs sur le serveur, p95 | au plus 1,25 fois la référence, plus 250 ms |
| Tours manqués sur 160 blocs, les cinq validateurs présents | au plus la référence, plus 2 |
| Mémoire du nœud, au plus haut | au plus la référence, plus 64 Mo |
| Retour d'un serveur relancé | 240 secondes au plus (au-delà : arrêt) ; à relever |
| Fautes comptées contre un pair | le rapport classe chaque faute : envoyée exprès par une pluie ; « poignée de main ratée » pendant l'arrêt d'un nœud ; ou **AUTRE**. Attendu : **aucune faute AUTRE** |
| Associations | 20 sur 20, garanties, à chaque moment |
| Sous la pluie | la chaîne continue ; aucun validateur d'essai ne perd un pair ; à relever : attente, calcul, mémoire |

Un dépassement n'est pas un échec caché : il est écrit dans le rapport, avec les chiffres.

Sur les fautes « pendant l'arrêt d'un nœud ». Arrêter un nœud coupe les poignées de main
qu'il avait en cours : celui d'en face en compte une comme ratée. C'est connu
([QUALIFICATION-0.9.5.md](QUALIFICATION-0.9.5.md), chapitre 3), cela existait avant la
preuve, et cela se voit surtout en phase 4 : un serveur refusé par les autres les
rappelle sans cesse, et chaque arrêt a de bonnes chances de tomber pendant un appel.
Entre validateurs ces fautes ne mènent à aucun bannissement (les pairs configurés ne
sont jamais bannis). Le rapport les compte à part, pour qu'on voie leur nombre.

## 9. Ce que l'essai produit

Sur l'ordinateur de l'opérateur, dans `~/.regam/essai-multisite/` :

- `rapport-essai-multisite.md` : les serveurs avant l'essai (dont la version installée
  sur le mainnet), chaque mesure, chaque retour de serveur, les associations à chaque
  moment, les incidents, les pluies, les fautes, les lectures du mainnet, la comparaison
  avec la référence ;
- `transcription.txt` : tout ce qui s'est affiché, et chaque résultat brut (les lignes
  `RESULTAT`).

Ce sont ces deux fichiers qui vont à la relecture.

## 10. Quand le lancer, et quand ne pas le lancer

- **Pas le vendredi 18 décembre 2026** autour du bloc 523 801 du mainnet (le passage au
  minage version 2), ni dans les heures qui suivent tant que ce passage n'est pas vérifié.
- Pas pendant une mise à jour des validateurs ou du système d'un serveur.
- Pas en même temps qu'un autre essai lourd sur le serveur de Paris (testnet RSVM,
  validateur Rust à l'essai).
- L'ordinateur doit rester allumé et connecté pendant les 50 minutes.

Après l'essai : `nettoyer`. Il n'enlève que ce que l'essai a créé (noté dans un inventaire
au moment de l'installation : un utilisateur, une règle de pare-feu ou un service qui
existaient avant restent), puis vérifie sur chaque serveur qu'il ne reste ni dossier, ni
service, ni processus, ni port pris, ni règle ajoutée. S'il reste quelque chose, il le dit
et échoue.

## 11. Ce qui a été répété avant

Tout le parcours (relevé, installation, les sept phases, rapport, nettoyage) est rejoué
par `tests/test_essai_multisite.py` sur une seule machine : cinq « serveurs » qui ont
chacun leurs dossiers et leurs ports, la commande de l'ordinateur telle quelle, l'outil
du serveur tel quel, et **un mainnet simulé** à côté. Une fois l'essai fini, ce mainnet
simulé est figé : les cinq gardiens arrêtent seuls les nœuds d'essai, et l'essai refuse
de continuer. Le silence de l'ordinateur de l'opérateur et le manque de mémoire sont
vérifiés à part (`test_the_watchdog_stops_the_trial_when_the_mainnet_or_the_operator_goes_silent`). Ce que cette répétition **ne montre pas**, et que seuls les vrais
serveurs montreront : les services systemd et leurs limites, l'utilisateur `regam-essai`
et l'abandon de root par `regam pq`, le pare-feu, les vraies distances, et la
cohabitation avec le validateur du mainnet. La commande est écrite pour le bash du Mac
(3.2) mais n'a pu être essayée que sous le bash de Linux.

C'est pourquoi la première commande à lancer sur les serveurs est `releve`, qui ne change
rien, et pourquoi `installer` s'arrête au premier obstacle.
