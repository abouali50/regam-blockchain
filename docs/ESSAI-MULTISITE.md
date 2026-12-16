# Essai multisite de la version 0.9.5

Auteur : Aziz Mernissi

La deuxième relecture indépendante de la version 0.9.5
([QUALIFICATION-0.9.5.md](QUALIFICATION-0.9.5.md)) a conclu : **oui, sous conditions**, à un
essai sur un réseau d'essai isolé entre plusieurs sites ; **non** à l'installation sur les
validateurs du mainnet, en `learn` comme en `pinned`, tant que le comportement entre des
serveurs éloignés, la reprise après incident et le rejeu de la chaîne ne sont pas
démontrés. Ce document est le plan de cet essai. Il est écrit **avant** l'essai, pour être
relu avant tout lancement : ce qui est mesuré, ce qui est attendu, ce qui arrête tout.

**État.** Rien n'a été lancé sur un serveur. Le lancement sur les cinq serveurs attend une
nouvelle relecture indépendante de cette version 3. L'essai ne se lance qu'à la main, par
l'opérateur, depuis son ordinateur.

## 0. Version 3 du plan (16 décembre 2026)

La relecture de la version 2 (ChatGPT Codex, commit `06123036eee2`) a refusé le lancement :
20 contrôles, 7 passés, 13 échoués. Chaque observation a d'abord été **vérifiée dans le
code** de la version 2 ; toutes étaient fondées. Le tableau donne, pour chacune, la
correction, le fichier, l'essai automatique qui la couvre et son résultat réel (répétition
sur une seule machine, sans aucun validateur réel : chapitre 11).

Fichiers : outil d'un serveur `deploy/essai_multisite.py` (« outil ») ; commande de
l'ordinateur `deploy/essai-multisite.sh` (« pilote ») ; essais
`tests/test_essai_multisite.py`.

| # | Observation (vérifiée dans la v2) | Correction | Fichier | Essai | Résultat |
| --- | --- | --- | --- | --- | --- |
| 1.1 | `garde_fous()` renouvelait le signal de présence ; une mesure l'appelle toutes les 3 s : 800 s sans l'ordinateur, aucune alarme | Le signal n'est écrit **que** par l'action `battement`, envoyée par le pilote chaque minute ; `garde_fous` et les mesures ne l'écrivent plus | outil, pilote | `test_only_the_pilot_renews_the_presence_signal` (267 appels de `garde_fous` sur un signal vieux de 800 s : fichier inchangé, alarme) | réussi |
| 1.2 | Signal absent, illisible ou périmé non traités | Absent, illisible, plus vieux que 600 s, daté dans le futur ou d'une autre tentative : arrêt | outil | `test_the_watchdog_stops_the_trial_on_every_bad_sign` | réussi |
| 1.3 | Une hauteur du mainnet qui recule comptait comme un progrès | Un recul est une alarme immédiate (gardien et commande `mainnet`) | outil | idem | réussi |
| 1.4 | Sans gardien actif, l'essai continuait | Une fois l'essai installé, toute action (sauf relevé, signal, état, rapport, nettoyage) refuse si le gardien ne tourne pas | outil | `test_nothing_goes_on_without_a_running_watchdog` | réussi |
| 1.5 | Le gardien n'arrêtait les nœuds qu'après avoir écrit l'alarme | Il arrête le nœud **d'abord**, puis tente d'écrire l'alarme ; ensuite il le maintient arrêté à chaque tour, alarme écrite ou non | outil | `test_the_watchdog_stops_the_node_even_if_it_cannot_write_the_alarm` ; répétition : silence de l'ordinateur → les cinq nœuds arrêtés seuls | réussi |
| 2.1 | Un nœud restauré (chaîne vide, état de signature à 501) pouvait signer au bloc 1 | La restauration remet **tout sauf `key.json`** : le nœud démarre **observateur**, ne propose ni ne vote, rattrape ; `reprendre-signature` ne rend la clé que si sa hauteur dépasse la dernière hauteur signée avant la sauvegarde **et** atteint celle des autres | outil, pilote (4b, 4c) | `test_a_backup_is_checked_whole_and_valid_and_a_restore_cannot_sign_first` ; répétition : 2 restaurations en observateur, clé rendue après rattrapage | réussi |
| 2.2 | Une sauvegarde restait utilisable après un redémarrage du nœud | Chaque démarrage est compté ; une sauvegarde dont le compte a changé est refusée (effacement et restauration) | outil | idem | réussi |
| 2.3 | Intégrité de la sauvegarde non vérifiée | Manifeste : empreinte SHA-256 de l'archive et de chaque fichier ; vérifiée avant l'effacement, avant la restauration, et pour la clé post-quantique remise | outil | idem (archive abîmée ; archive refaite avec un fichier changé) | réussi |
| 3.1 | RÉUSSI sans contrôle du mainnet | Exigé : un contrôle par serveur aux phases 0, 1, 2, 3, 4e, 6 | outil (`verdict`) | `test_the_verdict_needs_every_proof_of_the_last_attempt_only` | réussi |
| 3.2 | RÉUSSI sans relevé des fautes | Exigé : par serveur aux phases 1, 3, 4e, 6 | outil | idem | réussi |
| 3.3 | RÉUSSI sans vérification après relance | Exigé : `apres-relance` sur chaque serveur, et les six moments des associations | outil | idem | réussi |
| 3.4 | RÉUSSI sans la phase 4e | Chaque phase 0, 1, 2, 3, 4a à 4e, 6, et « essai terminé », est exigée | outil | idem | réussi |
| 3.5 | RÉUSSI sans mesure de mémoire | Une mesure sans relevé de mémoire, ou avec une hauteur manquante ou ambiguë, est **incomplète** (jamais zéro) | outil | idem, et `test_heights_seen_together_make_a_measure_incomplete` | réussi |
| 3.6 | La première référence comptée deux fois | Chaque mesure exigée doit figurer **une seule fois** par serveur | outil | idem | réussi |
| 3.7 | Les reprises mêlaient les tentatives | Chaque tentative a son identifiant, porté par chaque résultat ; seul celui de la dernière compte ; plus de reprise en cours de route | outil, pilote | idem (une tentative complète plus ancienne ne comble pas une plus récente) | réussi |
| 3.8 | Verdict et code de sortie | RÉUSSI = 0, ÉCHEC = 1, INCOMPLET = 2, pour `rapport` comme pour `essai` | outil, pilote | `test_the_report_exit_code_says_the_verdict` ; répétitions | réussi |
| 4.1 | Inventaire écrit après plusieurs modifications | Inventaire hors du dossier de données, écrit **avant** toute création ; chaque ressource y est notée **avant** d'être créée ; état du serveur avant l'installation noté | outil | `test_an_install_cut_short_is_cleaned_up_from_its_inventory` (installation tuée en cours) | réussi |
| 4.2 | Collision avec des ressources existantes | Dossier, inventaire, service, utilisateur ou port déjà là : **rien n'est installé** | outil | idem, et `test_a_trial_stops_by_itself_and_never_reads_as_a_success` | réussi |
| 4.3 | Suppression sans preuve d'appartenance | Chaque dossier et chaque service créés portent la marque de la tentative ; sans elle, le nettoyage n'y touche pas et échoue | outil | idem | réussi |
| 4.4 | Retour exact à l'état initial non vérifié | Le nettoyage compare l'état final à celui noté avant l'installation (services, utilisateur, règles `ufw`, ports, dossiers, processus) et échoue sinon ; il fait partie de la tentative et du verdict | outil, pilote | répétitions | réussi |
| 5.1 | Phase 5 seulement désactivée par un réglage | Phase 5, témoin, pluies, port 28610 et leurs règles **retirés** de l'outil et du pilote : rien ne permet de les lancer sur ces serveurs. Les essais de charge se feront sur une infrastructure dédiée, avec un autre outil | outil, pilote | `test_the_trial_takes_its_own_folders_and_two_ports_and_no_load_test` | réussi |
| 6.1 | Durées sur l'horloge murale | Horloge **monotone** pour les arrivées de blocs, les retours, les isolements | outil | répétition | réussi |
| 6.2 | Fenêtres avec hauteurs manquantes ou ambiguës acceptées | Deux hauteurs vues d'un coup : ambiguës, la mesure est incomplète | outil | `test_heights_seen_together_make_a_measure_incomplete` | réussi |
| 6.3 | Tours manqués déduits des attentes | Somme des `commit_round` des blocs (`regam/rpc.py`) | outil | répétition | réussi |
| 6.4 | Identités des pairs et du comité non vérifiées | Chaque serveur doit être relié **exactement** aux pairs de sa configuration ; comité = les cinq adresses de la genèse ; à la fin des phases 0, 1, 3 et 6, chaque membre doit avoir signé un des 40 derniers blocs | outil, pilote | répétition | réussi |
| 6.5 | Retour mesuré depuis la commande d'attente | Mesuré depuis **l'arrêt du nœud** jusqu'au rattrapage **stable** (tous ses pairs, hauteur des autres, tenus 5 s en avançant) ; au-delà de 240 s : échec | outil | `test_a_peer_seen_once_while_it_must_be_kept_out_fails_the_check` ; répétition | réussi |
| 6.6 | Historique des fautes perdu à l'effacement | Les fautes d'un dossier effacé sont gardées à part et comptées | outil | `test_a_backup_…` | réussi |
| 7.1 | Un pair admis 2 s puis 20 s sans pair passait | **Un seul** pair vu pendant l'observation : échec immédiat | outil | `test_a_peer_seen_once_while_it_must_be_kept_out_fails_the_check` | réussi |
| 7.2 | Rotation insuffisamment vérifiée | Sur chacun des quatre autres : exactement 3 associations inchangées **et garanties**, 1 différente, aucune non vue, aucune ligne d'erreur ; puis 20 sur 20 | outil | `test_a_rotation_must_give_three_unchanged_guaranteed_and_one_difference` ; répétition | réussi |
| 8.1 | Versions non toutes figées | Commits complets de l'outil, de la version d'avant et de la version essayée ; **empreinte SHA-256 du pilote** comparée à celle de la version figée : différente, arrêt | outil, pilote | `test_a_trial_stops_by_itself_…` (pilote modifié : arrêt, tout enlevé, INCOMPLET) | réussi |
| 8.2 | Identités des cinq serveurs non figées | Identité de chaque machine (`/etc/machine-id`) notée au début, dans l'ordre, cinq distinctes, revérifiée au début de chaque phase | outil, pilote | idem (verdict : deux lignes pour une machine = ÉCHEC) | réussi |
| 8.3 | Ressources cumulées | Nœud 512 Mo et ½ cœur, gardien 96 Mo et 1/10 de cœur ; 608 Mo + 700 Mo gardés ≤ 1 500 Mo libres exigés | outil | `test_the_trial_takes_its_own_folders_…` | réussi |

Ce qui reste vrai de la version 2 : un validateur du mainnet toujours attendu sur un vrai
serveur ; la sauvegarde faite nœud arrêté avec l'état de signature ; le réglage `pinned`
lu dans ce que le nœud écrit à son démarrage ; deux mesures de référence.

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
  d'essai ;
- **un essai de charge.** Aucune pluie de connexions sur ces serveurs (chapitre 7) ;
- **un rejeu du mainnet** (chapitre 7) ;
- **une preuve de sécurité.** Un essai montre qu'un parcours fonctionne, pas qu'un
  protocole est sûr.

## 2. Ce que l'essai installe sur un serveur, à côté du mainnet

| | Essai | Mainnet (jamais modifié) |
| --- | --- | --- |
| Code | `/opt/regam-essai` | `/opt/regam` |
| Données | `/var/lib/regam-essai` | `/var/lib/regam`, `/var/lib/regam-validator` |
| Inventaire | `/var/lib/regam-essai.inventaire.json` | |
| Services | `regam-essai`, `regam-essai-gardien` | `regam-validator`, `regam-node@N` |
| Ports | 28600 (réseau), 28601 (API locale) | 26600 à 26607 |
| Utilisateur | `regam-essai` | `regam` |

Le nœud d'essai tourne sous un autre utilisateur que le validateur : il ne peut pas lire
ses clés. Il a les mêmes isolements (`ProtectSystem=strict`, un seul dossier en
écriture…) et **passe après lui** : un demi-cœur au plus, 512 Mo au plus, priorité basse
(`CPUWeight=20`, `IOWeight=20`, `Nice=10`), premier tué si la mémoire manque
(`OOMScoreAdjust=500`). Il n'est pas relancé tout seul et ne démarre pas avec le serveur.
Le gardien : 96 Mo et un dixième de cœur au plus. Si le pare-feu `ufw` est actif, le port
28600 y est ouvert, et refermé au nettoyage.

**L'inventaire** est écrit avant toute création. Chaque ressource y est notée avant d'être
créée, avec l'état du serveur trouvé avant l'installation. Chaque dossier et chaque service
créés portent la marque de la tentative. Rien n'est installé si un dossier, l'inventaire,
un service, l'utilisateur ou un port de l'essai existe déjà.

**Ce que l'essai lit du mainnet**, et rien d'autre : le service tourne-t-il, quelle
version est installée, la hauteur avance-t-elle.

## 3. Les versions, et ce qui est figé

- **Avant** : `997a32de344e14ed701914c670e5596ed49a40ee`, la dernière version sans la preuve
  qui suit **les mêmes règles de chaîne** que la version essayée (pourquoi pas la version
  installée sur le mainnet : `DEPOSIT_SHARES`, chapitre 7).
- **Essayée** : un commit complet, donné à la commande `essai`. L'outil et le pilote sont
  ceux de ce même commit.

Au début de chaque tentative sont figés et écrits dans le rapport : l'identifiant de la
tentative ; les commits complets de l'outil, de la version d'avant et de la version
essayée ; l'empreinte SHA-256 du pilote, **comparée** à celle du pilote de la version
figée (différente : arrêt) ; les cinq serveurs, dans l'ordre, avec l'identité de chaque
machine (cinq distinctes, revérifiées au début de chaque phase).

Le réseau d'essai a la durée de bloc du mainnet et des époques de 150 blocs : chaque
mesure (160 blocs) traverse une fin d'époque.

## 4. Les commandes

Tout se lance depuis l'ordinateur de l'opérateur, qui a déjà sa clé SSH sur les cinq
serveurs (liste : `~/.regam/serveurs.txt`).

| Commande | Ce qu'elle fait | Durée |
| --- | --- | --- |
| `releve` | regarde les cinq serveurs. **Ne change rien.** | 1 min |
| `essai <commit>` | **une tentative entière** : installation, phases 0 à 4 et 6, nettoyage vérifié, verdict | une heure environ |
| `etat` | où en est le réseau d'essai, et le mainnet | |
| `rapport` | refait le rapport de la dernière tentative | |
| `nettoyer` | enlève ce qui reste d'une tentative arrêtée, et vérifie | 1 min |

Il n'y a plus de reprise à une phase : une tentative interrompue ne peut pas réussir. On
nettoie, puis on relance une tentative entière.

Code de sortie de `essai` et `rapport` : **0 RÉUSSI, 1 ÉCHEC, 2 INCOMPLET**.

`essai` commence par le relevé et **n'installe rien** si un serveur a un obstacle : port ou
dossier déjà pris, moins de 1,5 Go de mémoire libre, moins de 3 Go de disque, bibliothèque
manquante, validateur du mainnet qui ne répond pas, deux lignes de la liste pour une même
machine.

**Le port, avant d'installer.** Les nœuds d'essai se joignent sur le port 28600 (TCP). Le
pare-feu de l'hébergeur, réglé dans son panneau, ne peut pas être changé par l'essai : là
où il ne laisse passer que certains ports, il faut y ajouter 28600/tcp avant, et le retirer
après. `essai` vérifie, avant de créer le réseau d'essai, que chaque serveur obtient une
réponse du port des quatre autres, et s'arrête sinon en nommant le serveur fermé.

Les clés des cinq validateurs d'essai sont créées sur le premier serveur, envoyées à
chaque serveur à travers l'ordinateur de l'opérateur (qui n'en garde rien), puis effacées
du premier serveur.

## 5. Ce qui arrête l'essai

**Le signal de présence.** Tant que la tentative dure, le pilote envoie chaque minute à
chaque serveur un signal (`battement`) portant l'identifiant de la tentative. **Rien
d'autre ne l'écrit.**

**Le gardien.** Sur chaque serveur, un service à part (`regam-essai-gardien`) démarre avant
tout nœud d'essai et tourne tant que l'essai est installé ; sans lui, aucune action de
l'essai ne s'exécute. Toutes les 3 secondes, il **arrête seul le nœud d'essai de son
serveur** si :

- le validateur du mainnet de ce serveur ne répond plus, ou sa hauteur ne monte plus
  depuis 40 secondes, ou **redescend** ;
- le signal de présence manque, est illisible, a plus de 10 minutes, est daté dans le
  futur ou vient d'une autre tentative ;
- la mémoire libre du serveur passe sous 700 Mo.

Il arrête le nœud **d'abord**, puis écrit pourquoi dans `alarme.txt` s'il le peut ; ensuite
il le maintient arrêté à chaque tour, et plus rien de l'essai ne démarre sur ce serveur.
Il ne touche jamais au validateur du mainnet.

La tentative s'arrête aussi **tout de suite** dans chacun de ces cas ; tout ce qui est de
l'essai est alors enlevé des cinq serveurs et vérifié, et le rapport donne ÉCHEC ou
INCOMPLET :

1. le validateur du mainnet d'un serveur ne suit plus sa chaîne (gardien ; et l'ordinateur
   après chaque mise à jour, chaque passage en `pinned` et à la fin de chaque phase) ;
2. **divergence** : deux serveurs n'ont pas le même bloc à la même hauteur ;
3. un serveur n'est pas relié exactement à ses pairs attendus, ou le comité n'est pas les
   cinq adresses de la genèse ;
4. un serveur ne revient pas en 240 secondes, comptées depuis l'arrêt de son nœud ;
5. une vérification de fiches ne donne pas exactement ce qui est attendu ;
6. un serveur qui devrait être refusé par les autres est vu, **ne serait-ce qu'une fois**,
   avec un pair ;
7. une machine n'est plus celle du début de la tentative ;
8. une commande échoue sur un serveur, ou l'opérateur interrompt le pilote.

## 6. Les phases

Les serveurs sont numérotés dans l'ordre de la liste ; les incidents de la phase 4 se font
sur le cinquième. Chaque résultat porte la tentative et la phase.

### Phase 0 : la mesure de référence

Les cinq serveurs sont sur la version d'avant. **Deux** mesures de 160 blocs sur chacun,
en même temps : l'attente entre l'arrivée de deux blocs **sur ce serveur, à son horloge
monotone** (médiane, p95, p99, maximum), tours manqués (somme des `commit_round`), calcul
et mémoire du nœud (au plus haut), lignes écrites au journal, fautes. Une fenêtre avec une
hauteur manquante, deux hauteurs vues d'un coup, ou sans relevé de mémoire est
**incomplète**. Les seuils se calculent sur la moins bonne des deux, serveur par serveur.

### Phase 1 : la mise à jour, un serveur à la fois, en `learn`

Pour chaque serveur : arrêt, changement de version, démarrage ; son retour ; accord des
cinq ; lecture du mainnet de ce serveur. Puis la mesure, l'accord avec la participation de
chaque membre, les fautes et le mainnet partout.

### Phase 2 : les fiches et les vingt associations

Chaque serveur donne sa fiche signée ; les cinq sont rassemblées. Sur chaque serveur :
`--verifier` (exactement quatre associations identiques et garanties, aucune erreur),
`--fixer`, `--verifier` de nouveau. Puis chaque serveur est relancé, un à la fois, et
vérifié de nouveau (`apres-relance`).

### Phase 3 : la preuve est exigée (`pinned`), un serveur à la fois

Pour chaque serveur : `regam pq --mode pinned`, relance, et lecture de ce que le nœud **dit
avoir chargé** ; retour, accord, mainnet. Puis la mesure, les vingt associations, les
fautes.

### Phase 4 : les incidents, sur un serveur, les quatre autres en `pinned`

| | Ce qui est fait | Attendu |
| --- | --- | --- |
| 4a | le nœud est tué sans prévenir, puis relancé | retour en 240 s au plus ; quatre associations |
| 4b | nœud arrêté, sauvegarde avec manifeste ; dossier **effacé** (sauvegarde vérifiée entière et valable) ; restauration **sans `key.json`** ; démarrage en **observateur** | il rattrape la chaîne sans signer ; sa clé n'est rendue (`reprendre-signature`) qu'au-delà de sa dernière hauteur signée et à la hauteur des autres ; il revient |
| 4c | même chose, mais restauration **sans** `node_pq_key.json` | les quatre autres le refusent et l'écrivent ; **aucun** pair pendant 20 s ; la chaîne continue à quatre ; la clé post-quantique de la sauvegarde (empreinte vérifiée) est remise ; il revient, puis sa clé de validateur lui est rendue |
| 4d | changement de clé voulu (`--nouvelle-cle`) | aucun pair ; chez chacun des quatre autres : 3 associations inchangées et garanties, 1 différente, rien d'autre ; `--fixer --rotation` sans relance ; il revient ; 20 sur 20 |
| 4e | retour à la version d'avant | refusé par les quatre (« il ne prouve plus »), aucun pair, la chaîne continue à quatre ; remis sur la version essayée, il revient ; fautes et mainnet |

**L'état de signature.** Une sauvegarde est faite nœud arrêté, et ne vaut que tant que le
nœud n'a pas redémarré. Un nœud restauré ne retrouve sa clé de validateur qu'après avoir
rattrapé la chaîne : il ne peut pas signer une hauteur basse qu'il ne connaît plus. **C'est
la procédure à suivre aussi pour les vrais validateurs.** Le nœud lui-même ne garde, dans
son état de signature, que les hauteurs au-dessus de sa chaîne ; un garde-fou dans le nœud
serait une modification du nœud, hors de cet essai, à étudier à part.

### Phase 6 : l'état final

Accord des cinq avec la participation de chaque membre, vingt associations, fautes,
mainnet partout. Puis le nettoyage vérifié de chaque serveur, puis le rapport.

(Il n'y a plus de phase 5 : chapitre 7.)

## 7. Ce que l'essai ne couvre pas

- **Les essais de charge** (pluies de connexions, limite globale des connexions
  entrantes) : jamais sur des machines qui portent le mainnet ; à faire sur une
  infrastructure dédiée, avec un outil à part. Restent couverts en local par
  `tests/test_pq_disponibilite.py`.
- **La différence entre la version installée sur le mainnet et la version essayée** :
  rejeu d'une copie de la chaîne (`deploy/verifier-rejeu.sh`), hors ligne, avant toute
  installation. Un réseau d'essai applique `DEPOSIT_SHARES` dès le premier bloc, que les
  versions plus anciennes ne connaissent pas : on ne peut pas les y mêler.
- **Les identités réelles** des cinq validateurs.
- **Le nœud Rust**.
- **Une coupure entre deux centres**, un disque plein, une horloge déréglée.
- Le chargement réel du mainnet (ni transactions ni tickets de mineurs).

## 8. Le verdict et les seuils, fixés avant l'essai

Seuls comptent les résultats de **la dernière tentative**. Chaque phase et chaque serveur
ont leurs preuves exigées ; une preuve absente n'est jamais lue comme zéro.

- **RÉUSSI** (code 0) : tout ce qui suit est présent et conforme ;
- **ÉCHEC** (code 1) : un seuil dépassé, un accord rompu, un pair admis à tort, une
  rotation non conforme, une faute inexpliquée, le mainnet qui ne suivait pas, une
  alarme, un nettoyage qui ne rend pas l'état initial, deux lignes pour une machine ;
- **INCOMPLET** (code 2) : il manque une preuve. Jamais un succès.

| Preuve exigée | Où |
| --- | --- |
| Début : tentative, quatre versions figées, cinq machines distinctes | une fois |
| Phases 0, 1, 2, 3, 4a, 4b, 4c, 4d, 4e, 6 et « essai terminé » | une fois chacune |
| Contrôle du mainnet | chaque serveur, phases 0, 1, 2, 3, 4e, 6 |
| Relevé des fautes | chaque serveur, phases 1, 3, 4e, 6 |
| Mesures `reference-1`, `reference-2`, `apres-mise-a-jour-learn`, `pinned` | chaque serveur, **une fois**, complètes |
| Associations `avant-fixation`, `apres-fixation`, `apres-relance`, `en-pinned`, `apres-rotation`, `final` | chaque serveur, 4 sur 4 garanties |
| `rotation-avant` | les quatre autres : 3 + 3 garanties + 1 différente |
| Trois isolements (4c, 4d, 4e) | aucun pair, toute l'observation |
| Refus écrits « autre clé » (4c) et « ne prouve plus » (4e) | chacun des quatre autres |
| Clé de validateur rendue après rattrapage | 4b et 4c |
| Nettoyage : état d'avant l'installation retrouvé | chaque serveur |

| Grandeur | Seuil |
| --- | --- |
| Divergence, perte du mainnet | aucune : arrêt immédiat |
| Attente entre l'arrivée de deux blocs, p95 | au plus 1,25 fois la référence, plus 250 ms |
| Tours manqués sur 160 blocs | au plus la référence, plus 2 |
| Mémoire du nœud, au plus haut | au plus la référence, plus 64 Mo |
| Retour d'un serveur, de l'arrêt du nœud au rattrapage stable | 240 secondes au plus |
| Fautes comptées contre un pair | seule est expliquée une « poignée de main ratée » pendant l'arrêt d'un nœud ; toute autre : ÉCHEC |

## 9. Ce que l'essai produit

Sur l'ordinateur de l'opérateur, dans `~/.regam/essai-multisite/` :
`rapport-essai-multisite.md` (verdict et raisons, versions figées, machines, mesures,
retours, associations, incidents, fautes inexpliquées, mainnet, nettoyage) et
`transcription.txt` (tout ce qui s'est affiché et chaque résultat brut). Ce sont ces deux
fichiers qui vont à la relecture.

## 10. Quand le lancer, et quand ne pas le lancer

- **Seulement après une nouvelle relecture indépendante de cette version 3.**
- **Pas le vendredi 18 décembre 2026** autour du bloc 523 801 du mainnet (passage au
  minage version 2), ni dans les heures qui suivent tant que ce passage n'est pas vérifié.
- Pas pendant une mise à jour des validateurs ou du système d'un serveur.
- Pas en même temps qu'un autre essai lourd sur le serveur de Paris.
- L'ordinateur doit rester allumé et connecté pendant toute la tentative ; sinon les
  gardiens arrêtent l'essai au bout de 10 minutes, et il faut lancer `nettoyer`.

## 11. Ce qui a été répété avant

Uniquement sur une machine isolée, **sans aucun validateur réel, aucune clé réelle, aucun
serveur** : `tests/test_essai_multisite.py`. Cinq « serveurs » ont chacun leurs dossiers et
leurs ports ; la commande de l'ordinateur et l'outil du serveur sont ceux du dépôt, tels
quels ; le validateur du mainnet de chaque serveur est remplacé par un simulateur qui ne
fait que donner sa hauteur.

- **Une tentative entière** (blocs d’une seconde, mesures de 32 blocs, époques de 30) : verdict RÉUSSI, code
  0 ; deux restaurations en observateur, clé rendue après rattrapage ; trois isolements
  sans aucun pair ; rotation 3 + 1 sur les quatre autres ; nettoyage vérifié sur les cinq.
- **Une tentative qui doit s'arrêter seule** : collision avec un dossier existant (rien
  installé, rien enlevé) ; pilote modifié (arrêt, tout enlevé, INCOMPLET) ; arrêt après la
  phase 0 puis silence de l'ordinateur (les cinq gardiens arrêtent leur nœud seuls ;
  rapport INCOMPLET, code 2 ; nettoyage vérifié).
- **Une installation coupée en cours** : nettoyée depuis son inventaire, sans toucher à un
  dossier qui ne porte pas la marque de la tentative.
- Les essais unitaires du tableau du chapitre 0.

Résultat : **14 essais sur 14 réussis** (11 min 26 s). Une remarque honnête : avec des blocs
de 500 ms, une répétition a donné RÉUSSI et une autre **INCOMPLET** : la machine (deux
cœurs, cinq nœuds) a calé assez longtemps pour que deux blocs arrivent entre deux
relevés ; l'outil a marqué la mesure incomplète au lieu d'inventer une attente. C'est la
règle 3.5 qui joue. La répétition se fait donc avec des blocs d'une seconde ; sur les vrais
serveurs, la durée de bloc est celle du mainnet et la hauteur est relevée toutes les 50 ms.

Ce que cette répétition **ne montre pas**, et que seuls les vrais serveurs montreront :
les services systemd et leurs limites, l'utilisateur `regam-essai`, le pare-feu, les vraies
distances, et la cohabitation avec le validateur du mainnet. La commande est écrite pour le
bash du Mac (3.2) mais n'a pu être essayée que sous le bash de Linux.
