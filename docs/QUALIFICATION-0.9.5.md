# Qualification de la version 0.9.5

Auteur : Aziz Mernissi

La version 0.9.4 a ajouté la preuve post-quantique de l'identité des nœuds
([AUTHENTIFICATION-PQ.md](AUTHENTIFICATION-PQ.md)). Une relecture indépendante a conclu
qu'elle ne devait pas être installée sur les validateurs, ni en `learn` ni en `pinned`,
et a formulé dix observations. La 0.9.5 y répond. Ce document dit, observation par
observation, ce qui a été fait, comment c'est vérifié, ce qui reste discutable, puis donne
les résultats des tests et les risques qui restent.

**État.** Branche `correctif/preuve-pq-0.9.5`, non fusionnée. **Installée nulle part.**
Rien n'a été fait sur le mainnet ni sur aucun serveur. Aucune règle de la chaîne et aucun
paramètre économique ne sont touchés : dans `regam/`, seuls changent `pqauth.py`,
`p2p.py`, `noise.py`, `service.py`, `__main__.py` et le numéro de version ; ni
`chain.py`, ni `state.py`, ni `upgrades.py`, ni `node.py`. La décision d'installer
appartient à une seconde relecture indépendante.

## 1. Les dix observations

### 1. Valider la poignée de main hybride complète

*Fait.* Des vecteurs de conformité de la poignée de main **entière**
(`Noise_XXhfs_25519+MLKEM768_ChaChaPoly_BLAKE2b`, preuves ML-DSA-65 comprises) :

- `rust/regam-noeud/tests/vecteurs-hybrides-python.json` : trois poignées de main faites
  par le nœud Python, avec toutes les clés, les trois messages, les quatorze états
  intermédiaires (`etapes` : h, ck) et les clés de trafic (`cles`). Le champ `kem_m`
  (l'aléa d'où sort le chiffré ML-KEM) y est vide : la bibliothèque Python n'offre pas
  d'encapsulation à aléa imposé. Le chiffré est vérifié par décapsulation ;
- `rust/regam-noeud/tests/vecteurs-hybrides-rust.json` : trois autres, faites par le nœud
  Rust (`examples/vecteurs_hybrides.rs`). Ceux-là donnent `kem_m`, donc le chiffré
  ML-KEM se refait à l'identique ; ils ne contiennent ni `etapes` ni `cles`, qui se
  recalculent ;
- chaque implémentation rejoue les six, **dans les deux rôles**, octet pour octet :
  `tests/test_poignee_hybride.py`, `rust/regam-noeud/tests/hybride.rs` ;
- `rust/verifier_poignee_hybride.py` : un programme qui **n'importe rien du dépôt**. Il
  contient la spécification, opération par opération, et refait chaque poignée de main
  avec les primitives seules. Un octet changé n'importe où, et il le dit.

Les deux implémentations reposent sur des bibliothèques différentes (Python :
`cryptography` ; Rust : `x25519-dalek`, `ml-kem`, `ml-dsa`, `chacha20poly1305`,
`blake2b_simd`). La partie classique (motif XX sans l'extension) est en plus comparée à
la bibliothèque tierce `noiseprotocol` (`tests/test_noise.py`).

*Jugement.* L'observation est fondée, et ce travail ne la ferme pas entièrement. Trois
points à dire sans détour :

1. Des vecteurs montrent que deux programmes font **la même chose**, et qu'ils font ce
   que la spécification écrit. Ils ne montrent pas que ce qui est écrit est **sûr**.
   Aucune analyse formelle (Tamarin, ProVerif) n'a été faite, aucun cryptographe n'a
   audité le protocole.
2. Une validation « indépendante » ne peut pas venir de l'auteur. Ce qui est fourni est
   ce qui permet à un tiers de la faire sans croire le code : la spécification, les
   vecteurs, et un vérificateur de moins de 300 lignes à relire ou à réécrire.
3. Il n'existe pas d'implémentation tierce de ce protocole précis à laquelle se comparer :
   l'extension « hfs » de Noise est une spécification à l'état de projet, et aucune
   bibliothèque publique ne propose XXhfs avec ML-KEM-768. Les deux implémentations ont le
   même auteur.

Points de conception que la relecture devrait regarder : la preuve signe l'empreinte `h`
prise juste **avant** le chiffrement de la charge utile ; celle de celui qui répond
(message 2) ne couvre donc pas la clé statique de celui qui appelle, pas encore envoyée —
c'est l'ordre du motif XX. Celle de celui qui appelle (message 3) couvre tout l'échange,
preuve de l'autre comprise.

### 2. Authentifier les empreintes des cinq validateurs, vingt associations vérifiables

*Fait.* La **fiche d'identité** : `regam-pq1 <clé de nœud> <empreinte> <clé publique du
validateur> <signature>`, signée en ML-DSA-65 par la clé que la chaîne connaît déjà du
validateur (`key.json`), avec une étiquette propre (`regam/p2p/fiche`) et l'empreinte de
la genèse. L'ancre de confiance est la clé de validateur, pas la première connexion, ni
le canal par lequel le fichier voyage.

- `regam pq --fiche` l'affiche ; `--verifier <fichier>` compare les fiches à ce que le
  nœud retient et écrit une ligne par association ; `--fixer <fichier>` les retient.
- Cinq serveurs, quatre lignes chacun : la répétition (`tests/test_bascule_pq.py`,
  cinq validateurs réels) vérifie les **vingt** lignes, chacune « IDENTIQUE … membre du
  comité », et que les cinq adresses de signataires sont celles des cinq validateurs.
- Une fiche ne compte que si **un membre du comité** l'a signée, chaque membre pour **un
  seul** nœud. Sont refusés, sans rien modifier : signature fausse, autre réseau,
  signataire hors du comité, même clé qui signe pour deux nœuds, deux empreintes pour un
  nœud, fiche sans signature, nœud local arrêté (le comité ne peut pas être consulté),
  empreinte différente de celle retenue sans `--rotation`
  (`test_cards_checked_and_fixed_by_the_command_alone`).

*Jugement.* D'accord avec l'observation. Deux limites restent, écrites dans la
documentation :

- **La commande ne sait pas quel validateur fait tourner quel nœud** : rien sur la chaîne
  ne lie une clé de nœud à un validateur. Un membre du comité malhonnête peut signer une
  fiche pour le nœud d'un autre. Trois garde-fous existent (les cinq fiches dans un même
  fichier se contredisent alors ; pas de remplacement sans `--rotation` ; l'adresse du
  signataire est écrite sur chaque ligne), mais le dernier est un contrôle humain. Fermer
  ce point demande d'inscrire l'identité de réseau de chaque validateur **sur la chaîne** :
  une règle de consensus de plus, exclue du périmètre de cette version.
- Le comité est demandé au nœud du serveur, sur l'adresse locale, sans authentification.
  Celui qui peut répondre à la place du nœud sur ce serveur peut mentir sur le comité.

### 3. Correction A : les pairs configurés toujours retenus

*Fait.* `Pins.priority` et `Pins.room` (`regam/pqauth.py`) ; le nœud y met ses pairs de
`config.json` et de `allowed_peers` (`regam/p2p.py`). La limite de 4 096 ne compte que
les pairs ordinaires. Rust : `Auth::prefer`, `Pins::room`, pour les pairs donnés par
`--pair`.

*Vérifié par* `test_configured_and_allowed_peers_are_always_remembered`,
`test_strangers_cannot_take_the_place_of_a_configured_peer` (un nœud réel, la liste
remplie par des inconnus, puis son pair configuré), et côté Rust
`les_pairs_configures_sont_toujours_retenus`.

*Jugement.* D'accord. Ce qui reste : au-delà de 4 096, un pair **ordinaire** n'est plus
retenu ; pour lui `pinned` ne protège rien. Aucune empreinte n'est évincée pour faire de
la place : évincer, ce serait oublier, donc permettre à un attaquant de se faire
réapprendre.

### 4. Correction B : les écritures de `regam pq`, surtout en root

*Fait* (`regam/pqauth.py`, `regam/__main__.py`) :

- `drop_privileges` : avant toute lecture ou écriture, la commande quitte root pour le
  propriétaire du dossier, définitivement, groupes supplémentaires abandonnés ; un
  dossier de root où d'autres peuvent écrire est refusé ;
- `write_atomic` : nom tiré au hasard, création exclusive, jamais à travers un lien,
  droits `600`, synchronisation, renommage ; plus aucun changement de propriétaire ;
- `read_small` : jamais un lien, jamais autre chose qu'un fichier ordinaire, taille
  bornée ;
- le fichier de fiches nommé par l'opérateur est lu avant, avec ses droits à lui.

*Vérifié par* `test_the_command_gives_up_root_for_the_owner_of_the_folder`,
`test_a_file_is_replaced_entirely_or_not_at_all`, et de bout en bout par
`test_launched_as_root_the_command_writes_as_the_owner_of_the_folder` : la commande est
lancée en root sur un dossier d'un autre utilisateur, où des liens attendent aux noms
que la 0.9.4 utilisait.

*Jugement.* D'accord. Hors de ce qui a été revu : les scripts de déploiement
(`deploy/validator.sh`) font en root un `chown -R` sur le dossier du service. Ce n'est
pas `regam pq` et cela n'a pas changé ; cela mérite sa propre relecture. Sous Windows, il
n'y a ni abandon de privilège, ni refus des liens, ni verrou : les validateurs sont sous
Linux.

### 5. Fiabilité de `pq_pins.json`

*Fait.* Format 2 (`fixed`, `learned`), lu strictement ; verrou commun
`pq_pins.json.lock` (Python, Rust, commande) ; toute écriture part de ce que le fichier
contient à ce moment, et le remplace en entier ou pas du tout ; le nœud relit le fichier
avant chaque décision ; un fichier illisible au démarrage arrête le nœud ; en cours de
route le nœud garde sa mémoire, l'écrit au journal, et réessaie à la connexion suivante,
au plus une fois toutes les 30 secondes (pas de nouvel essai sans connexion) ;
rotation par `--nouvelle-cle`, puis `--fixer --rotation` sur les autres, sans les relancer.

*Vérifié par* `test_several_programs_write_the_file_at_once` (plusieurs processus, dont
deux nœuds Rust, écrivent ensemble : aucune écriture perdue),
`test_a_pin_that_cannot_be_written_is_kept_and_written_later`,
`test_the_file_of_pins_is_read_strictly`,
`test_the_file_is_the_reference_for_a_running_node`,
`test_what_the_operator_fixes_counts_for_a_running_node`,
`test_a_node_whose_files_are_wrong_says_so_and_does_not_start`, et la répétition à cinq
validateurs (les empreintes survivent à chaque relance ; rotation complète).

*Jugement.* D'accord. Limites : le verrou est consultatif et vaut sur un disque local ;
la durabilité dépend de ce que le disque fait d'une synchronisation.

### 6. Parité Python et Rust

*Fait.* Une seule règle d'admission, `decide`, avec une table de dix-huit cas lue par les
deux (`vecteurs-reseau.json`, section `admissions`) ; mêmes octets lus, refusés et écrits
pour `pq_pins.json` (section `empreintes`) ; même verrou ; même relecture avant chaque
décision ; mêmes pairs prioritaires ; mêmes erreurs de fichier ; changement de clé vu en
direct par un nœud Rust (`ce_que_l_operateur_fixe_ou_retire_compte_tout_de_suite`).

*Jugement.* La parité est atteinte sur ce que la sécurité demande. Elle n'est pas
complète, et ne doit pas être présentée comme telle. Le nœud Rust n'a pas : la commande
de l'opérateur (`regam pq` ne lit pas un dossier Rust), le carnet d'adresses, la relecture
de son réglage (comme Python, il le lit au démarrage), ni les limites de connexions et le
bannissement du nœud Python (`regam/guard.py`). Son journal suit une autre règle. Il reste
un nœud d'essai, qui refuse de voter sur le mainnet.

### 7. Disponibilité du réseau

*Fait.* Mesures dans [AUTHENTIFICATION-PQ.md](AUTHENTIFICATION-PQ.md), section « Ce que
cela coûte » ; elles se relancent (`tests/mesure_pq.py`, `tests/mesure_continuite.py`,
`examples/mesure_pq.rs`). En résumé : environ 1 ms de calcul et 10,5 Ko de plus par
connexion, une fois, à l'ouverture ; rien sur les blocs ni les votes ; un validateur qui
reçoit 60 poignées de main par seconde garde son rythme de blocs (4,13 puis 4,27 par
seconde, autant de variation qu'au calme), 19 % d'un cœur, mémoire inchangée, aucune
ligne de journal ; les 900 poignées de main comptées comme acceptées le sont parce que le
premier message chiffré du validateur est arrivé (correction après la deuxième
relecture : une première version du programme comptait aussi comme acceptée une absence
de réponse ; aucune ne s'est produite). Cette pluie vient de 127.0.0.1, que le nœud ne
limite pas : elle mesure le coût, pas les limites. Deux bornes
nouvelles : 50 nouvelles connexions entrantes par seconde toutes adresses inconnues
confondues, et un plafond global des lignes de journal.

*Vérifié par* `tests/test_pq_disponibilite.py` (un vrai réseau de cinq validateurs sous
une pluie de connexions ; les limites ; les fautes comptées) et
`test_the_log_cannot_be_filled_with_lines_about_peers`.

*Jugement.* Ces mesures ne suffisent pas à conclure. Tout a tourné sur **une seule
machine de deux cœurs** : aucune latence entre serveurs, aucun matériel réel. Elles
écartent un coût caché important ; elles ne remplacent pas un essai sur le testnet, entre
des serveurs éloignés, qui reste à faire.

### 8. Compatibilité avec les anciennes versions

*Fait.* Trois versions d'avant : `mineur-v0.9.2` (Python ; `mineur-v0.9.3` n'en diffère
que dans `regam/__main__.py`, le mineur), le commit `997a32d` (Python, dernier avant la
preuve), et le nœud Rust construit depuis `997a32d`.

- `test_five_validators_are_updated_one_by_one_then_ask_for_the_proof` : mise à jour un
  par un, observateurs qui se synchronisent à travers l'autre version, retour arrière en
  `learn` puis en `pinned`, clé perdue, rotation ; l'attente entre deux blocs est mesurée ;
- `test_no_node_counts_a_fault_against_a_node_of_the_other_version` : chaque nœud note
  chaque faute qu'il compte ; aucune n'est comptée contre un nœud de l'autre version, à
  travers deux fins d'époque ;
- `tests/test_rust_bascule_pq.py` : un validateur Rust d'avant parmi des validateurs
  Python de cette version ; et un validateur Rust de cette version parmi des validateurs
  Python d'avant, à travers trois fins d'époque.

*Résultats.* Un validateur relancé manque les tours où le tirage le désigne : c'est vrai
de toute relance. Sur 60 blocs à quatre validateurs sur cinq, trois fois chaque : 8 à 17
tours manqués avec la version d'avant, 14 à 22 avec celle-ci, 7 à 21 avec deux de
chaque ; le tirage seul en donne 15 ± 4. Aucun tour manqué après le retour d'un
validateur. Aucune faute comptée contre un pair.

*Jugement.* D'accord, avec deux constats faits en chemin (section 3) et une limite : un
réseau d'essai qui mêle `mineur-v0.9.2` et cette version n'a pu être suivi qu'à
l'intérieur d'une époque ; à travers les fins d'époque, la version d'avant est `997a32d`.

### 9. Tests et rapport

Voir la section 4.

### 10. Documentation et white paper

*Fait.* La garantie dépend du réglage et de la vérification initiale des identités :
c'est écrit, avec le tableau des cas, dans `docs/AUTHENTIFICATION-PQ.md`, et rappelé dans
`README.md` (trois endroits), `WHITEPAPER.md`, `WHITEPAPER-EN.md`, `WHITEPAPER-AR.md`
(chapitre 17, le tableau et « Ce qui reste à faire »), `rust/README.md` et
`docs/GUIDE-VALIDATEUR.md`. Les textes disent aussi que rien de cela n'est en place sur
le mainnet, et que la preuve n'a eu ni analyse formelle ni audit externe.

## 2. Trois décisions prises au-delà des observations

Elles changent un comportement. La relecture doit les juger comme le reste.

**`learn` ne refuse plus personne.** Dans la 0.9.4, un pair qui prouvait une autre clé
que celle retenue était refusé même en `learn`. Ce refus n'arrêtait aucun attaquant (il
lui suffit de n'envoyer aucune preuve : `learn` l'accepte) et ne pouvait qu'écarter un
validateur honnête qui a perdu son fichier de clé ; deux validateurs écartés sur cinq
arrêtent la chaîne. En 0.9.5 il est accepté, avec une ligne « ATTENTION » au journal, et
l'empreinte retenue ne change pas. Conséquence voulue : un nœud en `learn` se conduit,
pour tout pair honnête, comme un nœud de la version d'avant. Les refus commencent avec
`pinned`. (`decide` dans les deux langages ; table de vecteurs ; répétition : une clé
perdue en `learn`, les cinq restent connectés.)

**Les fiches sont strictes par défaut.** `--verifier` et `--fixer` ne comptent que les
fiches signées par un membre du comité. `--sans-signature` existe pour les nœuds qui ne
sont pas validateurs, et la commande écrit alors ce que ces fiches valent.

**Une limite de toutes les connexions entrantes.** 50 par seconde, 100 d'affilée, pour
l'ensemble des adresses inconnues ; les pairs configurés n'y sont pas soumis. Sous une
attaque répartie sur beaucoup d'adresses, un nœud inconnu honnête peut donc attendre pour
se connecter ; les validateurs entre eux, non.

## 3. Constats faits en chemin

**Une règle de la chaîne, sans rapport avec la preuve.** Sur un réseau d'essai (non
listé dans `regam/upgrades.py`), cette branche applique dès le premier bloc la règle
`DEPOSIT_SHARES` (fusionnée avant ce travail), que `mineur-v0.9.2` ne connaît pas : un
réseau d'essai qui mêle les deux s'arrête à la première fin d'époque. **Sur le mainnet
cette règle n'est pas programmée, dans aucune des deux versions.** Conséquences : un
réseau d'essai ne se met pas à jour nœud par nœud à travers ce changement ; et avant
d'installer sur le mainnet une version qui le contient, rejouer une copie de la chaîne
(`deploy/verifier-rejeu.sh`). Ce rejeu n'a pas été fait ici.

**Une faute comptée par un nœud qui s'arrête.** Un nœud à qui l'on demande de s'arrêter
ferme ses connexions, et compte comme « poignée de main ratée » celle qu'un pair était
en train d'ouvrir. Mesuré sur des réseaux d'une seule version, 130 relances rapprochées
chacun : 1 fois avec la version d'avant, 3 fois avec cette branche (dont 2 dans la même
seconde). Le mécanisme existait donc avant ; il est un peu plus fréquent ici, la poignée
de main étant plus longue. La faute est comptée par un processus dans ses dernières
millisecondes, gardée en mémoire seulement, et les adresses des pairs configurés ne sont
jamais bannies. Le code n'a pas été changé ; le test met ce cas précis de côté, et lui
seul (`Network.against_a_peer`). Avant ce diagnostic, ce test avait échoué 2 fois sur 5.

**Les signatures de référence.** Une signature ML-DSA n'est jamais deux fois la même. Le
générateur de vecteurs garde maintenant les preuves déjà dans le fichier : les trois
signatures de référence vérifiées hors du dépôt sont, octet pour octet, celles de la
0.9.4. Le fichier ne diffère de celui de la 0.9.4 que par des ajouts.

## 4. Résultats des tests

Passage complet, après toutes les corrections, sur un arbre propre, la branche posée sur
le `main` du moment (jusqu'à la PR 57 comprise). Machine : Linux, 2 cœurs, Python 3.13.18,
`cryptography` 50.0.1, Rust 1.97.0.

| Suite | Commande | Réussis | Échoués | Sautés | Non exécutés |
| --- | --- | --- | --- | --- | --- |
| Python, entière | `python3 -m pytest` | **670** | 0 | 0 | 0 |
| Rust, entière | `cargo test --release` | **55** (31 `regam-core`, 24 `regam-noeud`) | 0 | 0 | 0 |
| Vérificateur hors dépôt | `python3 rust/verifier_poignee_hybride.py` | 6 poignées de main conformes sur 6 | 0 | — | — |

La suite Python a duré 26 min 32 s. Elle avait déjà été passée en entier une première
fois, avec le même résultat (670 réussis), avant que la branche soit reposée sur le
nouveau `main`. Après le dernier passage, seuls les chiffres de ce document ont été
mis à jour.

Dans ces totaux, les tests qui portent sur la preuve :

| Fichier | Tests | Ce qu'ils couvrent |
| --- | --- | --- |
| `tests/test_pqauth.py` | 24 | la preuve, le fichier des empreintes, le verrou, l'écriture, root, la règle d'admission, les fiches, des nœuds réels |
| `tests/test_poignee_hybride.py` | 7 | les vecteurs de la poignée de main entière, le vérificateur hors dépôt |
| `tests/test_bascule_pq.py` | 6 | cinq validateurs en vrais processus : mise à jour, fiches, `pinned`, retours arrière, rotation, fautes, la commande |
| `tests/test_pq_disponibilite.py` | 4 | un réseau sous une pluie de connexions, les limites |
| `tests/test_rust_bascule_pq.py` | 2 | Rust d'avant avec Python de maintenant, et l'inverse |
| `tests/test_rust_reseau.py`, `test_rust_validateur.py`, `test_rust_mesure.py`, `test_rust_testnet.py` | 46 | le nœud Rust avec des nœuds Python |
| `rust/regam-noeud/tests/reseau.rs`, `hybride.rs`, tests de `src/` | 24 | les mêmes règles, côté Rust |

Deux tests qui existaient ont dû être adaptés, parce que ce qu'ils décrivaient a changé :
`test_rust_validateur.py` (le fichier `pq_pins.json` est au format 2) et
`test_rust_mesure.py` (le dossier du nœud contient aussi `pq_pins.json.lock`). Quelques
autres ont changé de sens avec la décision « `learn` ne refuse personne » : la table
d'admission et « la clé X25519 d'un nœud ne suffit pas », en Python et en Rust.

**Ce que ces chiffres ne disent pas.** Tous les tests ont tourné sur une seule machine.
Les tests à plusieurs processus dépendent du temps : la suite entière a été passée une
fois sur l'arbre final ; les fichiers de la preuve l'ont été plusieurs fois pendant le
travail.

## 5. Les contrôles, retirés un par un

Un test qui passe ne prouve pas qu'il vérifie quelque chose. Chaque contrôle ajouté a
donc été retiré du code, un à la fois, et les tests relancés : ils doivent échouer.

`python3 tests/controles_retires.py python` et `… rust` le refont.

| Famille | Contrôles retirés | Vus par un test |
| --- | --- | --- |
| Pairs configurés et limite de 4 096 | 4 | 4 |
| Verrou, lecture et écriture des fichiers | 5 | 5 |
| Commande lancée en root | 3 | 3 |
| Règle d'admission | 5 | 5 |
| Fiches : signature, réseau, comité, signataire, rotation | 10 | 10 |
| Fichier relu, écriture réessayée, lecture stricte | 4 | 4 |
| Limite des connexions, plafond du journal | 2 | 2 |
| Nœud Rust : admission, priorité, relecture, verrou, fichiers | 9 | 9 |
| **Total** | **42** | **42** |

Ce passage a trouvé trois contrôles que rien ne testait, corrigés depuis : l'abandon des
groupes supplémentaires de root (le test partait d'un root sans autres groupes), une
fiche à la bonne empreinte signée par le mauvais validateur, et le refus du nœud Rust de
remplacer ce qui n'est pas un fichier.

## 6. Ce qui n'a pas été fait

- Aucune analyse formelle du protocole, aucun audit par un cryptographe.
- Aucun essai entre des serveurs éloignés, ni sur le testnet, ni sur le matériel des
  validateurs. Tout a tourné sur une seule machine.
- Aucun rejeu d'une copie du mainnet avec cette branche.
- Aucune comparaison avec une implémentation tierce du protocole hybride : il n'en existe
  pas.
- Les scripts de déploiement n'ont pas été relus.
- Sous Windows et macOS, la commande `regam pq` n'a pas été essayée.

## 7. Risques qui restent

1. **La conception n'est pas prouvée.** Conformité n'est pas sécurité (observation 1).
2. **Le lien validateur → nœud n'est pas sur la chaîne.** Un membre du comité peut
   signer pour le nœud d'un autre ; la parade finale est un contrôle humain
   (observation 2).
3. **En `learn`, aucune protection.** C'est le réglage après la mise à jour. La
   protection ne commence qu'avec les fiches fixées, puis `pinned`.
4. **En `pinned`, un nouveau moyen de perdre un validateur.** Un validateur qui perd
   `node_pq_key.json`, ou qu'on remet sur une version d'avant, est refusé par les autres
   jusqu'à l'intervention de l'opérateur. Deux à la fois sur cinq arrêtent la chaîne.
   Parades : la sauvegarde du fichier, un seul serveur à la fois, `--fixer --rotation`
   sans relance.
5. **Le vol des fichiers d'un serveur** donne les deux clés. La preuve n'y change rien.
6. **Les pairs ordinaires au-delà de 4 096** ne sont pas retenus.
7. **Le comité est demandé au nœud local sans authentification** (observation 2).
8. **Les mesures viennent d'une seule machine** (observation 7).
9. **Le nœud Rust** n'a ni les limites de connexions ni la commande de l'opérateur.
10. **Les règles de la chaîne entre versions** : voir le premier constat de la section 3.

## 8. Avant toute installation

1. Une seconde relecture indépendante de cette branche. *Faite le 16 décembre 2026 :
   oui sous conditions pour un essai sur un réseau d'essai isolé entre plusieurs sites ;
   non pour le mainnet, en `learn` comme en `pinned`, tant que les points suivants ne
   sont pas démontrés.*
2. Un essai sur un réseau d'essai, entre des serveurs éloignés : mise à jour un par un,
   fiches, `pinned`, retour arrière, rotation, restauration. *Le plan, les commandes, les
   seuils et ce qui arrête l'essai : [ESSAI-MULTISITE.md](ESSAI-MULTISITE.md) (version 3).
   Pas encore lancé : attend une nouvelle relecture indépendante.*
3. Le rejeu d'une copie du mainnet.
4. La sauvegarde de `node_pq_key.json` prévue dans la procédure de chaque validateur.
5. Sur le mainnet : rester en `learn` tant que les vingt associations ne sont pas
   vérifiées et fixées ; passer en `pinned` un serveur à la fois.
