# REGAM Blockchain — revue de sécurité interne

Auteur : Aziz Mernissi

Revue faite en interne, sans auditeur extérieur, le 5 décembre 2026, sur la version 0.9
(post-quantique), le jour du lancement du mainnet à trois validateurs. Chaque attaque trouvée
est rejouée par un test dans `tests/test_security.py` : si une attaque redevient possible, la
suite de tests échoue.

## Ce qui a été relu

| Partie | Fichiers | Verdict |
|---|---|---|
| Consensus et finalité | `chain.py`, `consensus.py`, `node.py`, `driver.py`, `block.py` | 1 faille grave, corrigée |
| Transactions, soldes, dépôts, émission | `transaction.py`, `state.py`, `mempool.py`, `config.py` | rien trouvé |
| Signatures et hachage | `crypto.py`, `polw.py` | rien trouvé |
| Réseau et API | `p2p.py`, `service.py`, `rpc.py`, `guard.py`, Caddy | 1 faille moyenne, corrigée |
| Exploitation | serveurs, clés, fonds | 1 risque grave, traité le 7 décembre (voir plus bas) |
| Deuxième relecture (8 décembre) | 14 fichiers, 18 constats (19 points) | 17 confirmés : 13 corrigés, 4 suivis ; 2 écartés |

## Failles corrigées

### 1. Signature falsifiée acceptée grâce au cache (grave)

**Le problème.** Un nœud garde en mémoire les transactions dont il a déjà vérifié la
signature, pour ne pas la vérifier deux fois. La clé de ce cache était l'identifiant de la
transaction, qui ne contient pas la signature (c'est voulu : un identifiant ne doit pas pouvoir
changer quand on modifie la signature). Un validateur malveillant, quand c'était son tour de
proposer, pouvait donc copier une transaction connue de tous, remplacer sa signature par
n'importe quoi, et la mettre dans son bloc. Les autres validateurs, qui avaient la vraie
transaction en cache, acceptaient le bloc. Mais un nœud qui relit la chaîne depuis son disque
(après un redémarrage, ou un nouveau nœud) vérifie toutes les signatures sans cache : il
refusait ce bloc et ne pouvait plus démarrer. Un seul validateur malveillant pouvait ainsi
rendre la chaîne impossible à redémarrer.

**La correction.** Le cache retient la transaction **et** sa signature
(`chain.sig_key`). Une signature différente n'est jamais considérée comme déjà vérifiée.

**Le test.** `test_block_with_a_forged_signature_is_refused_even_if_the_tx_is_known` :
il échoue sur l'ancien code, il passe sur le nouveau.

### 2. Signatures fausses envoyées en masse (moyenne)

**Le problème.** Vérifier une signature post-quantique (ML-DSA-65) coûte du calcul. Un pair
pouvait envoyer des transactions, des votes ou des propositions dont la signature est fausse :
le nœud les vérifiait, les jetait, et gardait la connexion. Sans limite de nombre, c'est une
façon d'occuper le processeur d'un validateur.

**La correction.** Un nœud honnête ne relaie que ce qu'il a vérifié. Une signature qui échoue
sous la clé même de son auteur est donc forcément fabriquée : la connexion est coupée et
l'adresse reçoit des points de mauvaise conduite (bannie à 100 points, voir `guard.py`). Les
votes simplement en retard, ou d'un autre tour, ne sont jamais punis.

**Les tests.** `test_peer_sending_forged_transactions_is_cut_off`,
`test_peer_sending_a_forged_vote_is_cut_off_but_late_votes_are_not`.

## Vérifié, sans faille trouvée

- **Finalité** : un bloc n'est écrit qu'avec plus des deux tiers des voix signées
  (`verify_commit`) ; la synchronisation depuis un pair passe par la même vérification.
- **Double vote** : un validateur ne signe jamais deux votes différents pour la même hauteur,
  le même tour et la même étape, même après un redémarrage (`sign_state.json`) ; un double vote
  observé devient une preuve qui brûle son dépôt.
- **Rejeu de transactions** : identifiant de chaîne signé, compteur (nonce) strictement
  croissant, comptes jamais effacés une fois utilisés.
- **Monnaie** : toutes les vérifications ont lieu avant toute modification ; montants entiers,
  bornés ; émission plafonnée par la réserve de minage ; fonds bloqués (équipe, écosystème)
  impossibles à dépenser ou à déposer avant leur date.
- **Arbres de Merkle** : un nœud impair est remonté, jamais dupliqué (pas de faille du type
  CVE-2012-2459 de Bitcoin).
- **Blocs** : le bloc s'engage sur les signatures des transactions (racine des transactions) ;
  un bloc ne peut pas arriver moins de 2 secondes après le précédent.
- **API publique** : derrière Caddy, une seule écriture possible, `POST /tx` (64 Ko au plus),
  vers une passerelle sans clé ; les validateurs ne sont jamais exposés. Une transaction par
  seconde et par adresse IP ; la signature est vérifiée avant le mempool ; trois signatures
  fausses et l'adresse IP est bannie (`tests/test_mineur.py`).
- **Portefeuille** (`/portefeuille`) : la clé naît dans le navigateur (`getRandomValues`), est
  gardée chiffrée (PBKDF2-SHA256 600 000 tours, AES-256-GCM) et n'est jamais envoyée ; chaque
  transaction est vérifiée avant l'envoi. La page interdit tout échange avec un autre site
  (CSP `connect-src 'self'`), tout affichage dans le cadre d'un autre site, et ne se met pas
  en cache. Compatibilité vérifiée : une clé et une signature faites dans le navigateur sont
  acceptées par la chaîne (`tests/test_portefeuille.py`).

## Deuxième relecture — 8 décembre 2026

Relecture séparée faite par ChatGPT sur 14 fichiers (18 constats), puis vérifiée point par
point sur le code du mainnet (commit `1a8ab37`). Chaque constat corrigé est rejoué par un test
dans `tests/test_relecture.py`. Tous ces tests échouent sur `1a8ab37` et passent après
correction.

| N° | Constat | Verdict | Correction |
|---|---|---|---|
| 1 | Fausse preuve d'absence de compte (`state.verify_account_proof`) | confirmé, démontré | forme canonique exigée ; racines inchangées |
| 2 | Voix conservées après un retrait de dépôt (`state.apply_tx`, `_close_epoch`) | confirmé | règle `MANDATE_LOCK` |
| 3 | Comité reconduit vidé par des retraits | confirmé | règle `MANDATE_LOCK` |
| 4 | Vote omis par le proposeur compté comme absence (`state.note_votes`) | confirmé, limité | non corrigé (voir plus bas) |
| 5a | Double vote d'une clé hors comité sanctionné (`chain._check_evidence`) | confirmé, sans victime honnête | non corrigé |
| 5b | Preuve de double vote au bloc où le retrait est libéré | confirmé | règle `MANDATE_LOCK` |
| 6 | Dernier proposeur et tirage du comité | confirmé, inactif (moins de 201 candidats) | non corrigé |
| 7 | Mempool rempli de transactions impossibles (`mempool.add`) | confirmé | écart de nonce borné, solde cumulé, expiration |
| 8 | Quotas P2P appliqués après le déchiffrement (`p2p.Peer.read`) | confirmé | octets comptés à la réception, délai par trame |
| 9 | Nom DNS appris menant à une adresse interne (`p2p._dial_learned`) | confirmé | résolution vérifiée, connexion au numéro vérifié |
| 10 | Liste d'autorisation vide = réseau ouvert (`p2p.P2P.__init__`) | écarté : voulu | aucune |
| 11 | Historique coûteux, corps lu avant le quota, client sans adresse (`rpc.py`) | confirmé | cache des blocs, quota avant le corps, délai d'écriture, quota commun |
| 12 | Coût d'un compartiment d'état concentré (`state._flush`) | confirmé | non corrigé : changement de l'engagement d'état |
| 13 | Échec d'écriture : nœud en avance sur son disque (`chain.commit_block`) | confirmé, démontré | écriture avant de rendre l'état visible |
| 14 | Portefeuille : réseau et frais signés sans être montrés (`wallet_page.py`) | confirmé | réseau fixé dans la page, confirmation complète, empreinte comparée |
| 15 | Portefeuille oublié ouvert | confirmé | verrouillage après 5 min d'inactivité ou 2 min d'onglet caché |
| 16 | Historique : paiements sautés entre deux pages (`storage.history`) | confirmé | curseur hauteur.position |
| 17 | Corps de bloc différent écrit sur disque (`chain.execute_pending`, `commit_block`) | confirmé, démontré | octets exécutés gardés et écrits, revérification sinon |
| 18 | Horodatage très futur | écarté : `node.on_proposal` refuse au-delà de 5 s | aucune |

### Seconde relecture du 8 décembre (après-midi) : « à corriger d'abord », traité

| Point | Verdict | Ce qui a changé |
|---|---|---|
| Activation au bloc 0 : versions mélangées possibles pendant la mise à jour | juste | `MANDATE_LOCK` s'applique au mainnet à partir du **bloc 205 201** (début de l'époque 114, environ 48 h plus tard). Les 4 validateurs doivent avoir la nouvelle version avant. Test : 2 anciens et 2 nouveaux nœuds d'accord jusqu'à H-1, puis tous d'accord à H et H+1 |
| Dépôt déjà retiré sous l'ancienne règle | juste | Si le comité est reconduit, chaque membre ne garde que les voix que son dépôt couvre encore |
| Sortie d'un validateur | décision | Un validateur part en ne se portant plus candidat : il sort à la première époque où d'autres candidats peuvent former un comité, puis il retire son dépôt. Sans remplaçant, il reste. Le réseau ne garde jamais de voix sans dépôt et ne perd pas son quorum. Parcours complet testé, ainsi que deux départs à la fois |
| Pilote : plusieurs corps sous le même identifiant | juste | Corps dédupliqués par contenu, le corps déjà vérifié en premier. Un essai par corps distinct, au plus un par tour. Sans corps valide, les tours continuent. Tests de bout en bout sur le pilote |
| Reprise après écriture | en partie | SQLite passe en `synchronous=FULL`. Le journal de signature était déjà synchronisé sur disque (`node._save_sign_state`, `os.fsync`). Un arrêt après l'écriture se règle au redémarrage, qui rejoue avant de signer |
| Index d'historique avec un trou | juste | `indexed_to` n'avance que d'une hauteur à la fois. Le trou est comblé au redémarrage. Testé avec SQLite |
| Script de rejeu | juste | Sort en erreur sur toute incohérence (hauteur, pointe, racine, masse). Compare les valeurs complètes et peut épingler un commit |
| 5b : fenêtre réduite d'un bloc pour toutes les preuves | décision | Gardée : 2 secondes sur 21 jours. C'est la règle la plus simple à rejouer |
| Mempool : désordre, remplacement, retraits, pool plein | juste | Toute la file du compte est comptée. Les retraits sont cumulés. Pool plein : la transaction bloquée la plus récente laisse sa place. Ce test a trouvé une erreur, corrigée |
| P2P : premier fragment ; adresses non globales | juste | Délai aussi sur un enregistrement commencé. Les pairs appris doivent avoir une adresse publique globale (IPv4 et IPv6) |
| RPC : cache en nombre de blocs | juste | Cache borné à 32 Mo |
| Portefeuille : frais arrondis ; réponse ambiguë ; session | juste | Frais exacts. « Statut inconnu » avec l'empreinte locale au lieu de « Refusé ». Échéance vérifiée avant toute activité et juste avant la signature. Une opération est liée à sa session. La clé est effacée au verrouillage |
| Preuve : listes copiées avant la limite | juste | Taille contrôlée avant la copie |

### Troisième relecture du 8 décembre : les deux conditions restantes

| Point | Ce qui a changé |
|---|---|
| Pilote : travail borné | Chaque corps est encodé une fois, à son arrivée. Il est validé au plus une fois par hauteur : un corps refusé n'est plus jamais réessayé. Au plus 2 corps différents sont gardés sous un même identifiant ; un 3e est rejeté et n'est pas relayé. Testé : 200 quorums vus sans aucun réencodage. Test sur un vrai réseau de 4 nœuds TCP : le proposeur malhonnête envoie un faux corps à une victime, qui le refuse, continue, et récupère le vrai bloc |
| Reprise d'un validateur signataire | Test : arrêt après `SqliteStore.append` et avant la fin de `commit_block`. Au redémarrage, le validateur rejoue le disque et retrouve la pointe et la racine des autres. Sa première signature porte sur le bloc suivant, et il continue avec le réseau |
| P2P | Le délai court dès le premier octet d'un enregistrement (préfixe de longueur compris) |
| Mempool | Les retraits en attente sont comptés ensemble contre la garantie du mandat |
| Portefeuille | Seule une réponse 4xx du nœud vaut « Refusé ». Une erreur 5xx d'une passerelle donne « statut inconnu », avec l'empreinte locale |
| Tests | Un test de surplus de dépôt ne prouvait rien (fonds insuffisants pour augmenter le dépôt). Corrigé, et le dépôt est maintenant vérifié avant le retrait |

Configuration réelle : le mainnet a été créé avec 3 validateurs fondateurs, donc `committee_min = min(3, 21) = 3` (`__main__.py`, création du réseau). Avec 4 validateurs, un départ est remplacé dès que les 3 autres se portent candidats.

### Quatrième relecture du 8 décembre : condition 3 et portefeuille

| Point | Ce qui a changé |
|---|---|
| Une seule copie de chaque corps, recherche directe | `driver._bodies` indexe les corps par identifiant de bloc, puis par octets. Une copie reçue à un autre tour partage l'objet déjà gardé. `_find_block` fait une seule recherche dans un dictionnaire : il ne parcourt plus les tours et ne réencode rien. Test : 500 tours à la même hauteur, 2 corps en mémoire, partagés par les 500 propositions, et une recherche sans aucun encodage |
| Rejet définitif réservé au corps | `chain.commit_block` lève `CertificateError` quand le certificat ne prouve pas le bloc (votes, hauteur). Le pilote ne marque alors pas le corps comme refusé. Seule une erreur d'exécution du corps le fait. Test : un certificat de 10 voix sur 40 échoue, le corps reste candidat, puis se finalise avec le bon certificat |
| Portefeuille : « already known » | La même transaction renvoyée est affichée « déjà connue du réseau, en attente », avec son empreinte complète, et non « Refusé ». Test navigateur : la même transaction envoyée deux fois |

Ce qui grandit encore avec les tours : un petit enregistrement par tour (la proposition, au plus une par tour, et les votes du tour). C'est inhérent à Tendermint, et le nombre de tours en avance est borné par `MAX_ROUND_AHEAD`.

### Cinquième relecture du 8 décembre : les trois derniers points du pilote

| Point | Ce qui a changé |
|---|---|
| Mémoire avec des identifiants différents | Plafond global de 64 Mo de corps par hauteur (`MAX_HELD_BYTES`, environ 12 blocs de taille maximale). Au-delà, les corps des tours les plus anciens partent les premiers, avec leurs propositions. Restent toujours : le corps exécuté, le bloc verrouillé ou valide du nœud, et les corps du tour courant et des suivants. Un bloc écarté puis finalisé revient par la synchronisation. Test : 300 tours, 300 identifiants, un plafond de 5 corps jamais dépassé, le tour courant et le corps exécuté gardés |
| Bloc valide du nœud écarté si l'identifiant est plein | `_find_block` ajoute toujours `node.valid_block`, même quand les 2 places de l'identifiant sont prises, et le met en tête après le corps exécuté. Test : 2 faux corps occupent les places, le vrai bloc validé est essayé en premier et se finalise |
| Erreur temporaire prise pour définitive | Nouvelle exception `PendingProofError`, quand la preuve de finalité d'un reçu d'un autre shard manque encore. Comme `CertificateError`, elle ne condamne pas le corps : il est réessayé ensuite. Test : une preuve absente au premier essai, puis le bloc se finalise au second |

### Sixième relecture du 8 décembre : budget mémoire du pilote appliqué dès l'admission

| Point | Ce qui a changé |
|---|---|
| Budget dépassable | Le budget de 64 Mo est vérifié **avant** d'accepter un corps (`_hold` → `_make_room`). On libère d'abord la place en retirant les corps des tours plus anciens que le nouveau (et que le tour courant), les plus vieux d'abord. S'il n'y a toujours pas de place, le corps est refusé : ni gardé, ni relayé. |
| Blocs indispensables | Deux corps sont hors budget : celui que le nœud a exécuté et son bloc valide ou verrouillé (`_exempt`). Mémoire maximale : 64 Mo plus deux blocs. |
| Corps évincé encore référencé | Un corps n'est retiré (`_drop`) qu'avec toutes les propositions qui le portent. Un corps qui arrive ne peut plus être évincé par sa propre admission. |
| Corps refusés | `_failed` ne garde qu'une empreinte BLAKE2b de 32 octets par corps, jamais ses octets. |
| Test | Propositions futures (tour local 0) : 5 admises, les 35 suivantes refusées. Propositions tardives, tour courant, bloc valide hors budget, corps refusé. Après chaque étape, on vérifie : chaque proposition pointe vers un corps compté, le compteur égale la somme réelle des octets, le budget est respecté, au plus 2 corps exemptés, et les empreintes font 32 octets. |

### Septième relecture du 8 décembre : exemptions recalculées, tour courant prioritaire

| Point | Ce qui a changé |
|---|---|
| Exemptions qui s'accumulent | Il n'y a plus d'exemption mémorisée : **tous** les corps gardés sont comptés dans `_held`. Le budget autorisé vaut 64 Mo plus la taille des corps indispensables **à cet instant** (le corps exécuté et le bloc valide), recalculés à chaque fois (`_needed`, `_allowance`). Un ancien bloc en attente qui perd ce statut redevient un corps ordinaire, évinçable. `_enforce` remet la mémoire sous le budget à chaque admission, après chaque proposition locale et après l'exécution d'une proposition reçue. |
| Chemin local | `_propose` utilise le résultat de `_hold` et garde l'objet admis. |
| Tour courant prioritaire | Pour faire de la place au tour courant, `_make_room` retire d'abord les tours passés, puis les tours futurs, du plus lointain au plus proche. Un tour futur ne peut évincer que des tours passés. |
| Tests | 30 propositions locales successives, chacune avec un nouveau bloc en attente, et un bloc valide qui change de temps en temps : budget respecté à chaque tour. Budget rempli par des tours futurs : un autre tour futur est refusé, le tour courant est admis à la place du plus lointain. Les deux tests échouent sur `8901026`. |

### Huitième relecture du pilote

Le pilote limite à 64 Mio les octets sérialisés des corps ordinaires conservés. Il réserve
en plus la taille du corps exécuté et celle du bloc valide quand ils sont présents dans le
cache. Cette mesure porte sur les corps de blocs. Les votes, les objets Python et les
tampons réseau occupent aussi de la mémoire.

Le budget est réévalué après la construction d'un bloc, un prévote, un quorum de prévotes
et une tentative de finalisation ou de synchronisation, y compris si l'opération échoue.
Un corps indispensable peut remplacer une variante ordinaire dans les deux places de
son identifiant. Quand une synchronisation est interrompue après une écriture réussie,
le pilote reprend à la hauteur qui suit le dernier bloc enregistré.

**Règle `MANDATE_LOCK` (`regam/upgrades.py`).** Un membre du comité ne peut pas retirer la
part de son dépôt qui couvre ses voix tant qu'il siège, même si le comité est reconduit. Une
preuve de double vote n'est plus reçue au bloc où le dépôt retiré au moment du vote est
libéré. Cette règle change le consensus. Sur le mainnet, elle s'applique à partir du
bloc 205 201, et les quatre validateurs doivent avoir la nouvelle version avant ce bloc.
`deploy/verifier-rejeu.sh` rejoue la vraie chaîne avec la nouvelle version, sur une copie de
la base.

## Risques connus, non corrigés par du code

1. **Clés des fonds (traité le 7 décembre).** La création du mainnet avait laissé les clés des
   fonds (communauté, écosystème, équipe, réserve, 400 millions de REGAM) sur le serveur de
   Boston. Elles ont été recopiées sur papier (deux copies, vérifiées) puis effacées du serveur
   avec `shred`. Reste une archive sur un ordinateur, à effacer après une copie sur clé USB.
2. **Un seul exploitant.** Depuis le 13 décembre, cinq validateurs de 10 voix chacun (Boston,
   Paris, OVH, Royaume-Uni, Contabo) : la chaîne avance si l'un d'eux tombe (il faut 34 voix
   sur 50). Tant
   qu'une seule personne tient tous les serveurs, la chaîne n'est pas décentralisée.
3. **Clés des validateurs en clair sur disque** (lisibles par l'utilisateur `regam` seul).
   Quiconque prend le contrôle d'un serveur peut voter à sa place.
4. **Découverte des pairs sans réputation.** Un attaquant qui annonce beaucoup d'adresses peut
   occuper les connexions sortantes d'un nouveau nœud ; les pairs écrits dans `config.json`
   restent toujours connectés, ce qui protège les validateurs.
5. **Le proposeur du bloc suivant est connu un bloc à l'avance**, et les proposeurs
   des derniers blocs d'une époque gardent une influence limitée sur la graine du tirage du
   comité (règle POLW2, white paper, chapitre 10).
6. **Le portefeuille est une page web.** Elle vient du serveur de la passerelle : quelqu'un qui
   prendrait la main sur ce serveur pourrait changer la page. Les grosses sommes restent hors
   ligne (papier) ; une extension de navigateur ou une application signée réduira ce risque.
7. **Constats 4, 5a, 6 et 12 de la relecture du 8 décembre.** Un proposeur qui omet un
   vote ne peut faire écarter un validateur que si tous les proposeurs l'omettent pendant 300
   blocs de suite. L'écart dure 24 époques au plus, sans amende, et jamais plus d'un tiers des
   voix. Le tirage du comité n'est pas actif tant qu'il y a 201 candidats ou moins. Un
   compartiment d'état surchargé coûte du calcul, pas de l'argent. Ces quatre points demandent
   un changement de format (comité historique, graine collective, arbre d'état). Ils sont
   suivis pour une version suivante.
8. **Revue interne seulement.** Ceux qui ont écrit le code l'ont relu. Une relecture séparée
   par d'autres (ChatGPT et Gemini dans la REGAM Genius Room, puis une prime aux failles
   ouverte à la communauté) réduira les angles morts.

## Signaler une faille

Écrire à contact@pay212.online, sans publier la faille avant sa correction.

## Mineur dans la page du portefeuille (9 décembre 2026)

L'onglet « Miner » de `/portefeuille` résout le puzzle de l'époque (scrypt, le même que
`regam/polw.py`) et signe le ticket dans le navigateur. Rien ne change dans les règles de
la chaîne : un ticket fait dans la page est vérifié comme celui du logiciel.

- La clé ne quitte pas l'appareil ; le compteur, les frais et l'époque sont relus juste
  avant la signature, et un ticket d'une époque finie n'est pas envoyé.
- Le mode « Miner tout seul » est un choix explicite du lecteur, annoncé sous la case :
  tant qu'il est coché, ni le verrou d'inactivité (5 minutes) ni celui de l'onglet caché
  (2 minutes) ne s'appliquent, sinon le minage s'arrêterait dès que la page passe derrière
  une autre fenêtre. Le portefeuille reste donc déverrouillé : à ne cocher que sur son
  propre appareil. Sans cette case, les deux verrous sont inchangés.
- Le choix est retenu dans le navigateur (aucune clé n'y est gardée en clair) : après le
  mot de passe, le minage reprend seul. « Verrouiller » efface toujours la clé de la mémoire.

