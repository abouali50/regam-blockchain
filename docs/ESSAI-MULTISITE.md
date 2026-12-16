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
nouvelle relecture indépendante de cette version 5. L'essai ne se lance qu'à la main, par
l'opérateur, depuis son ordinateur.

## 0 bis. Version 5 du plan (16 décembre 2026)

La relecture de la version 4 (ChatGPT Codex, commit `fc47738da15a`) a refusé le lancement
pour trois défauts. Chacun a d'abord été **reproduit sur la version 4** : les essais de
`tests/test_essai_multisite_v5.py`, lancés contre l'outil de la version 4
(`REGAM_ESSAI_OUTIL_A_TESTER=<fichier>`), échouent dans 21 cas sur 26 ; les 5 autres sont
des cas qui doivent réussir. Ils passent tous sur la version 5.

| # | Défaut (reproduit sur la V4) | Correction | Où | Essai |
| --- | --- | --- | --- | --- |
| B1 | Reprise de signature : la clé était rendue quand le champ `is_validator` de `/status` ou `signers` d'un bloc manquait | Une réponse n'est une preuve que si elle est **complète et de la bonne forme** : `/status` doit donner une hauteur entière et `is_validator` booléen, et la clé n'est rendue que si `is_validator` vaut exactement `false` ; chaque bloc doit donner une empreinte et une **liste** de signataires (texte). Champ absent, illisible ou d'un autre type : la clé reste de côté | outil : `statut_complet`, `bloc_complet`, `a_reprendre_signature` | `test_b1_…` (champ absent ×4, mauvais type ×3, signataires qui ne sont pas une liste ; et le cas complet qui rend toujours la clé) |
| B2 | Après le nettoyage, un mainnet arrêté donnait « vérifié, le serveur est revenu à son état d'avant l'essai » | Le nettoyage relit le validateur du mainnet du serveur (service, rôle, réseau, genèse, pairs, progression) et **échoue avec « ALERTE MAINNET »** s'il n'est pas ce qu'il doit être (l'essai est quand même enlevé). Puis le pilote relit **les cinq au même moment** (action `controle-mainnet`, avec l'outil de la tentative, sans rien de l'essai sur le serveur) et les compare (même chaîne officielle, hauteurs proches, même bloc) : phase `final`. Toute anomalie : grande alerte à l'écran, et le verdict ne peut pas être RÉUSSI (preuve `final` absente : INCOMPLET ; anomalie : ÉCHEC avec « ALERTE MAINNET ») | outil : `controle_mainnet_final`, `a_nettoyer`, `a_controle_mainnet`, `a_comparer_mainnet --fichier`, `plan`, `verdict` ; pilote : `nettoyer_partout`, `mainnet_final` | `test_b2_…` |
| B3 | Le verdict croyait les résultats sur parole : mesure dite complète avec 1 bloc compté sur 160 ; reprise sans bloc de preuve et bloc commun incohérent | Le verdict **recalcule** les conditions à partir des données : nombre de blocs prévu figé au début (`blocs`, `tenir`, `epoque` dans la ligne de début) ; une mesure n'est acceptée que si fenêtre, blocs comptés, attentes et blocs prévus sont égaux, sans hauteur ambiguë ou manquante, avec des grandeurs positives et une médiane au plus égale au p95 ; une reprise exige au moins 5 blocs de preuve et un bloc commun entre la dernière hauteur signée et la hauteur atteinte ; un isolement exige la durée prévue et au moins un relevé par seconde ; une attente, autant de pairs qu'attendu ; une association hors rotation, zéro différente. Une mesure incohérente n'entre pas dans les seuils | outil : `mesure_incoherente`, `reprise_incoherente`, `verdict` ; pilote : ligne de début | `test_b3_…` (15 cas) |

## 0. Version 4 du plan (16 décembre 2026)

La relecture de la version 3 (ChatGPT Codex, commit `c9d9190adbe8`) a refusé le lancement :
les 20 contrôles de la version 2 passaient, mais 18 des 20 contrôles complémentaires
échouaient. Chaque observation a d'abord été **vérifiée dans le code** de la version 3 ;
toutes étaient fondées. Les corrections sont dans l'outil d'un serveur
(`deploy/essai_multisite.py`, « outil ») et la commande de l'ordinateur
(`deploy/essai-multisite.sh`, « pilote »). Les essais : `tests/test_essai_multisite.py`
(ceux de la version 3, conservés et adaptés) et `tests/test_essai_multisite_v4.py` (un ou
plusieurs par observation). Le dossier de relecture donne, pour chaque fonction citée, son
numéro de ligne dans le commit relu.

| # | Observation (vérifiée dans la V3) | Correction | Où | Essai |
| --- | --- | --- | --- | --- |
| 1 | Le battement survivait au pilote (15 battements après sa mort) ; cinq envois ratés donnaient un succès ; un pilote bloqué n'était pas vu | Le processus du signal vérifie à chaque tour que le pilote vit (`kill -0`) et qu'il a avancé depuis moins de 40 min ; chaque envoi est contrôlé (réponse `BATTEMENT ok` exigée) ; premier envoi raté ou trois ratés de suite vers un serveur : la tentative s'arrête | pilote : `battre`, `battre_une_fois`, `avance` ; outil : `a_battement` | `test_1_the_signal_dies_with_the_pilot…`, `test_1_every_send_of_the_signal_is_checked`, `test_1_a_blocked_pilot_sends_no_more_signal` |
| 2 | Une API sans rôle de validateur, sans pair, sur une autre chaîne était acceptée | Avant l'installation et pendant l'essai : service `regam-validator` actif, `is_validator`, réseau 7342, genèse officielle (celle de `regam/upgrades.py`), au moins un pair, progression ; les cinq comparés entre eux (même bloc à une hauteur commune) à chaque phase | outil : `mainnet`, `mainnet_defauts`, `mainnet_avance`, `gardien_regarde`, `a_comparer_mainnet` ; pilote : `mainnet_partout` | `test_2_…` (dont l'installation refusée pour 4 mainnets faux) |
| 3 | Gardien : pas de premier regard exigé, pas de preuve qu'il tourne encore, arrêt non contrôlé, alarme perdue au nettoyage, tentative prise du signal | Le gardien écrit chaque regard (`gardien-vu.json`) ; il ne compte que s'il a regardé depuis moins de 15 s, sans rien trouver, pour la tentative de l'inventaire ; aucun nœud ne démarre avant un premier regard bon ; l'arrêt du nœud est vérifié (sinon « LE NŒUD NE S'ARRÊTE PAS », nouvel arrêt à chaque tour) ; le nettoyage garde toutes les alarmes pour le verdict ; la tentative vient de l'inventaire validé, aussi au redémarrage du gardien | outil : `a_gardien`, `gardien_actif`, `gardien_note`, `demarre`, `gardien_arrete_noeud`, `alarmes_gardees` | `test_3_…`, `test_a_trial_stops_by_itself…` |
| 4 | Un `releve` interrompu lançait cinq nettoyages ; une tentative t2 effaçait les dossiers de t3 | `releve` ne nettoie jamais (un arrêt ne nettoie que si cette tentative a installé quelque chose) ; toute action qui modifie exige que la tentative soit celle de l'inventaire ET que l'inventaire soit de cette machine ; services arrêtés seulement s'ils portent la marque de la tentative ; inventaire gardé si le nettoyage échoue ; verrou sur chaque serveur (installation, nettoyage) et sur l'ordinateur ; dossier propre à chaque tentative sur l'ordinateur ; `nettoyer` n'utilise que l'outil de la tentative (jamais celui de `main`) | outil : `garde_fous`, `inventaire_valide`, `Verrou`, `a_nettoyer` ; pilote : `arret`, `verrou`, `ouvrir`, `cmd_nettoyer` | `test_4_…`, `test_an_install_cut_short…` |
| 5 | Manifeste illisible : clé rendue avec une hauteur ramenée à 0 ; clé modifiée acceptée | La clé n'est rendue que si : manifeste entier, archive et chacun de ses fichiers conformes, état de signature de l'archive égal au manifeste ; clé en attente identique à celle de la sauvegarde ; nœud observateur, son propre état de signature sans rien au-dessus ; hauteur strictement au-dessus de la dernière signée et à celle des autres ; même bloc final récent que les quatre autres ; aucun bloc depuis la sauvegarde signé avec sa clé. Sinon il reste observateur | outil : `manifeste_strict`, `etat_signature`, `a_reprendre_signature` ; pilote : `rendre_cle` | `test_5_…` (13 cas) |
| 6 | Port 28600 ouvert à tous | Table nftables propre à l'essai (`regam_essai`, marquée) : 28600 seulement depuis les quatre autres serveurs, 28601 seulement depuis la machine, IPv6 refusé ; avec `ufw` actif, une règle par source ; chaque nœud n'accepte que les quatre identités (`allowed_peers`) et ne découvre aucun pair (`discover: false`) ; filtrage vérifié avant tout démarrage (une adresse qui n'est pas des quatre n'obtient aucune réponse) ; aucun essai de charge | outil : `regles_nft`, `a_installer`, `a_joindre`, `a_creer`, `a_comparer` | `test_6_…`, dont un essai qui charge la vraie table sur la machine de test et constate le filtrage |
| 7 | Retour 4d annoncé à 0,0 ou 0,5 s pour 16,4 s réels ; retour de 300 s accepté | Le chronomètre part au **premier arrêt** de l'incident et n'est jamais remis à zéro avant la confirmation du retour stable ; tous les retours sont limités à 240 s ; le verdict recalcule chaque durée depuis les arrêts écrits par le serveur et échoue si elle diffère de plus de 3 s | outil : `arrete`, `a_attendre`, `verdict` | `test_7_…` |
| 8 | Deux réponses à 0 et 20 s validaient un isolement (79 manquantes sur 81) | Observation **continue** exigée : une réponse manquante ou un trou de plus de 2 s la fait recommencer à zéro ; jamais continue assez longtemps : INCOMPLET. Même règle pour le retour stable | outil : `isole`, `retour_stable`, `a_attendre` | `test_8_…` |
| 9 | 218 résultats supprimés : toujours RÉUSSI ; huit autres situations aussi | Le verdict dérive du plan complet la liste de toutes les preuves, par tentative, phase, serveur et action, et vérifie la machine de chaque résultat ; preuve manquante : INCOMPLET ; violation : ÉCHEC ; aucune erreur n'est retirée du bilan ; arrêt par un problème : ÉCHEC, par l'opérateur : INCOMPLET | outil : `plan`, `verdict` | `test_9_…` (chaque sorte de preuve supprimée, et les huit situations) |
| 10 | 601e faute ignorée ; erreur de connexion justifiée par n'importe quel arrêt ; 161 blocs comptés pour 160 | Toutes les fautes gardées et analysées ; une « poignée de main ratée » n'est expliquée que par l'arrêt du pair dont elle vient (son adresse) ; la liste doit avoir autant d'entrées que le compte ; les tours manqués portent sur les `n` blocs dont l'arrivée est mesurée | outil : `fautes`, `a_fautes`, `verdict`, `a_mesurer` | `test_10_…` |
| 11 | Ressources de git et des commandes auxiliaires non bornées ; volumes et limites effectives non vérifiés | git, `regam init`, `regam pq` : priorité la plus basse (`nice 19`, `ionice` inactif) et, sous systemd, 256 Mo et un quart de cœur (`systemd-run --scope`) ; code au plus 600 Mo, données au plus 2 Go, disque libre au moins 2 Go (le gardien y veille) ; action `limites` : lit dans systemd les limites réellement appliquées aux deux services, échec sinon | outil : `auxiliaire`, `a_limites`, `gardien_regarde` | `test_11_…`, dont `systemd-analyze verify` des deux services |
| 12 | Répétition complète V4 | Tous les essais existants gardés ; répétition courte ; **répétition au profil complet** (160 blocs, époques de 150, durée de bloc normale, isolement de 20 s, retours limités à 240 s) ; seulement sur la machine de test | essais | chapitre 11 |

## 1. Ce que l'essai est, et ce qu'il n'est pas

Un **réseau d'essai** de cinq validateurs, un par serveur, sur les cinq serveurs qui
portent aujourd'hui les validateurs du mainnet : mêmes machines, mêmes distances, mêmes
liaisons. Ce réseau a sa propre genèse, son propre numéro de réseau (refusé s'il était
celui du mainnet), des clés créées pour l'essai et sans aucune valeur. Il parcourt tout ce
qu'une mise en service de la 0.9.5 demanderait : la mise à jour un serveur à la fois, les
fiches, le passage en `pinned`, les incidents, le retour arrière.

**Le minage automatique.** Comme sur le mainnet, chaque nœud d'essai mine : il produit des
tickets et des transactions **fictives**, sur le réseau d'essai seulement, sans valeur.
Elles apparaissent dans les journaux (« ticket de minage résolu ») ; elles n'existent sur
aucune autre chaîne.

Ce n'est pas : une installation sur le mainnet ; une attestation des identités réelles ; un
essai de charge (chapitre 7) ; un rejeu du mainnet ; une preuve de sécurité.

## 2. Ce que l'essai installe sur un serveur, à côté du mainnet

| | Essai | Mainnet (jamais modifié) |
| --- | --- | --- |
| Code | `/opt/regam-essai` (600 Mo au plus) | `/opt/regam` |
| Données | `/var/lib/regam-essai` (2 Go au plus) | `/var/lib/regam`, `/var/lib/regam-validator` |
| Inventaire | `/var/lib/regam-essai.inventaire.json` | |
| Services | `regam-essai`, `regam-essai-gardien` | `regam-validator`, `regam-node@N` |
| Ports | 28600 (seulement les quatre autres serveurs), 28601 (seulement la machine) | 26600 à 26607 |
| Pare-feu | table nftables `regam_essai`, qui ne touche que ces deux ports | ses règles, jamais touchées |
| Utilisateur | `regam-essai` | `regam` |

| Ressource | Nœud | Gardien | Commandes auxiliaires |
| --- | --- | --- | --- |
| Mémoire | 512 Mo | 96 Mo | 256 Mo (sous systemd) |
| Processeur | ½ cœur, priorité basse | 1/10 de cœur | ¼ de cœur, priorité la plus basse |

Total au plus 864 Mo ; 1 600 Mo libres exigés avant d'installer, 700 Mo gardés au serveur
par le gardien. **L'inventaire** est écrit avant toute création ; chaque ressource y est
notée avant d'être créée ; chaque dossier, service et la table portent la marque de la
tentative. Rien n'est installé si l'un d'eux existe déjà, ni pendant une autre
installation.

## 3. Les versions, et ce qui est figé

**Avant** : `997a32de344e14ed701914c670e5596ed49a40ee`. **Essayée** : un commit complet donné
à `essai` ; l'outil et le pilote sont ceux de ce commit. Au début de chaque tentative sont
figés : son identifiant ; les commits complets ; l'empreinte SHA-256 du pilote, comparée à
celle de la version figée ; les cinq serveurs dans l'ordre, avec l'identité de chaque
machine, revérifiée au début de chaque phase et portée par chaque résultat.

## 4. Les commandes

| Commande | Ce qu'elle fait | Durée |
| --- | --- | --- |
| `releve` (avec `REGAM_ESSAI_OUTIL=<commit>`) | regarde les cinq serveurs. **Ne change rien, ne nettoie rien.** | 1 min |
| `essai <commit>` | une tentative entière : installation, phases, nettoyage vérifié, verdict | 1 h 30 environ |
| `etat` | la tentative en cours, et le mainnet | |
| `rapport` | refait le rapport de la dernière tentative | |
| `nettoyer [<tentative>]` | enlève ce qui reste d'une tentative, avec **son** outil | 1 min |

Code de sortie de `essai` et `rapport` : **0 RÉUSSI, 1 ÉCHEC, 2 INCOMPLET**. Pas de reprise à
une phase. Une seule commande `essai` ou `nettoyer` à la fois sur l'ordinateur.

**Le port, avant d'installer.** Le pare-feu de l'hébergeur, réglé dans son panneau, ne peut
pas être changé par l'essai : là où il ne laisse passer que certains ports (Boston), il faut
y ajouter 28600/tcp **depuis les quatre autres adresses seulement**, avant, et le retirer
après.

## 5. Ce qui arrête l'essai

**Le signal de présence.** Tant que le pilote vit et avance, il envoie chaque minute à
chaque serveur un signal portant la tentative ; chaque envoi est contrôlé. Pilote mort ou
bloqué depuis 40 minutes : plus de signal. Trois envois ratés de suite vers un serveur :
arrêt.

**Le gardien** (un par serveur, démarré avant tout nœud) arrête seul le nœud d'essai de son
serveur, vérifie qu'il est arrêté, et le maintient arrêté, si : le validateur du mainnet de
ce serveur n'est plus validateur, plus sur le mainnet, sans pair depuis 40 s, immobile
depuis 40 s, ou si sa hauteur recule ; son service s'arrête ; le signal manque, est
illisible, a plus de 10 minutes, est daté dans le futur ou d'une autre tentative ; la
mémoire ou le disque manquent ; les données dépassent 2 Go. Sans gardien qui a regardé
depuis moins de 15 s, aucune action ne continue.

La tentative s'arrête aussi tout de suite (tout est enlevé et vérifié, verdict ÉCHEC, ou
INCOMPLET si c'est l'opérateur) : mainnet incohérent entre les serveurs ; divergence ;
serveur mal relié ; retour au-delà de 240 s ; vérification de fiches non conforme ; pair
admis à tort ; machine changée ; filtrage pas en vigueur ; limites systemd non appliquées ;
commande en échec.

## 6. Les phases

Comme en version 3 (phases 0, 1, 2, 3, 4a à 4e, 6 ; pas de phase 5), avec :

- chaque accord porte sur des états pris **pour lui** (`etat --pour`) ;
- en 4b et 4c, le nœud restauré reste observateur jusqu'à `reprendre-signature`, qui
  reçoit des quatre autres le même bloc final récent ;
- chaque retour est chronométré depuis le premier arrêt de l'incident (en 4c et 4d, le
  temps d'isolement et de vérification est donc compris) ;
- les isolements de 4c, 4d et 4e : 20 s d'observation **continue** sans aucun pair.

## 7. Ce que l'essai ne couvre pas

Les essais de charge (jamais sur des machines qui portent le mainnet) ; la différence entre
la version installée sur le mainnet et la version essayée (rejeu hors ligne) ; les
identités réelles ; le nœud Rust ; une coupure entre deux centres, un disque plein, une
horloge déréglée ; le chargement réel du mainnet.

## 8. Le verdict et les seuils

Seule compte **la dernière tentative**. Le verdict dérive du plan la liste complète des
preuves (installation, gardiens, filtrage, limites, chaque phase, chaque accord et ses
états, chaque retour, mise à jour, réglage, mesure, association, isolement, refus écrit,
sauvegarde, restauration, reprise, relevé du mainnet et sa cohérence, fautes, nettoyage,
relevé final des cinq validateurs du mainnet après le nettoyage),
chacune attendue d'un serveur précis à une phase précise, venant de la machine figée pour
ce serveur. Preuve absente : **INCOMPLET** ; violation : **ÉCHEC** ; toutes listées.
Depuis la version 5, le verdict ne croit plus un résultat sur parole : il recalcule chaque
condition (mesure, reprise, isolement, attente, association) à partir des données
mesurées et contrôle leur cohérence avec les réglages figés au début.

| Grandeur | Seuil |
| --- | --- |
| Attente entre l'arrivée de deux blocs, p95 | au plus 1,25 fois la référence, plus 250 ms |
| Tours manqués sur 160 blocs | au plus la référence, plus 2 |
| Mémoire du nœud, au plus haut | au plus la référence, plus 64 Mo |
| Retour d'un serveur, du premier arrêt à la confirmation | 240 s au plus |
| Fautes | seule est expliquée une « poignée de main ratée » venue d'un pair pendant son propre arrêt |

## 9. Ce que l'essai produit

Sur l'ordinateur, un dossier par tentative (`~/.regam/essai-multisite/tentatives/<tentative>/`)
avec l'outil utilisé, la transcription complète et le rapport.

## 10. Quand le lancer

Seulement après une nouvelle relecture indépendante de cette version 5 ; pas le vendredi
18 décembre 2026 autour du bloc 523 801 ; pas pendant une mise à jour ; l'ordinateur allumé
et connecté pendant toute la tentative.

## 11. Ce qui a été répété avant, et ce qui ne l'a pas été

Uniquement sur la machine de test, **sans aucun validateur réel, aucune clé réelle, aucun
serveur**. Le mainnet de chaque serveur est remplacé par un simulateur dont la hauteur
avance avec le temps.

Les résultats réels (nombre d'essais, durées, rapports) sont dans le dossier de relecture
qui accompagne ce commit.

### Version 5 : répétition sur cinq machines sous systemd

`tests/repetition_systemd/repetition.sh` : cinq conteneurs Ubuntu 24.04 (aucun n'est un
serveur du mainnet), chacun avec **systemd comme premier processus**, sa propre adresse
(172.30.0.11 à 15), sa propre identité de machine, ses utilisateurs, son pare-feu nftables
et les vraies limites systemd ; un validateur du mainnet **simulé**, lancé par systemd sous
le nom `regam-validator`. Le pilote tourne sans changement ; seul `ssh` est remplacé par
`docker exec`. Ce que cette répétition a montré :

- l'installation, le filtrage (vérifié par l'outil lui-même), les limites systemd
  réellement appliquées (512 Mo et 50 % pour le nœud, 96 Mo et 10 % pour le gardien, lues
  dans les cgroups), l'utilisateur `regam-essai`, le nettoyage complet et le contrôle final
  des cinq mainnets ;
- depuis une **sixième machine** (172.30.0.20) : 28600 et 28601 filtrés ; depuis un des
  quatre autres : 28600 ouvert, 28601 filtré ;
- un mainnet arrêté au moment du nettoyage : « ALERTE MAINNET », échec ;
- cinq machines copiées d'une même image (même identité) : l'installation est refusée ;
- **deux défauts trouvés** et traités : la mémoire et le calcul n'étaient pas mesurés
  quand systemd ne les compte pas (cgroup v1) : corrigé (`usage_processus`) ; deux
  « poignées de main ratées » venues de srv2 pendant une mesure, sans arrêt de srv2 :
  le verdict a correctement donné ÉCHEC. Elles ne sont pas revenues dans les répétitions
  suivantes ; leur cause n'est pas établie (hypothèse : cinq nœuds limités à 50 % sur les
  deux mêmes cœurs ; la poignée de main a 5 s). Point ouvert, laissé visible.

**Limites honnêtes, encore vraies :**

1. Les cinq machines de la répétition systemd partagent le même processeur, le même noyau
   (cgroup v1) et la même mémoire ; ce n'est pas un réseau entre centres éloignés.
2. Le validateur du mainnet y est simulé ; `ssh` y est remplacé par `docker exec` ; `ufw`
   n'y est pas installé.
3. Le pilote est écrit pour le bash du Mac (3.2) mais n'a été essayé que sous Linux.
4. Le gardien tourne en `root` (il doit pouvoir arrêter le nœud) ; le nœud tourne en
   `regam-essai`.
5. Le minage automatique produit des tickets et transactions fictives sur le réseau d'essai.
