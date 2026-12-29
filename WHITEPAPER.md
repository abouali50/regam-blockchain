# REGAM — White Paper v0.5

Brouillon du 12 décembre 2026, mis à jour le 29 décembre 2026 · Projet REGAM Blockchain

Auteur : Aziz Mernissi

REGAM est une blockchain indépendante de couche 1, avec sa propre monnaie, le REGAM Coin (une pièce est un REGAM ; symbole des montants : RGC), plafonnée à 1 000 000 000 d'unités. Elle garde les idées de Bitcoin (un registre public inaltérable, une monnaie distribuée par minage) mais remplace la course à la puissance de calcul par un minage léger, un comité de validateurs qui finalise un bloc toutes les 2 secondes, et des frais fixes quasi nuls. Les chiffres de ce document sont des objectifs de conception, à valider par des tests.

## 1. Résumé

REGAM vise une chaîne rapide, peu énergivore et peu chère, qui ne dépend d'aucune autre blockchain (ni BSC, ni Ethereum) ni d'un hébergeur particulier. Un VPS ne sert qu'à tester, comme n'importe quel ordinateur qui fait tourner un nœud.

| Paramètre | Valeur visée |
| --- | --- |
| Monnaie | REGAM Coin — unité : le REGAM, symbole : RGC, 9 décimales |
| Supply total | 1 000 000 000 RGC, plafond fixé dans le code |
| Consensus | Comité de validateurs BFT + minage léger (PoLW) |
| Temps de bloc | 2 secondes |
| Finalité | 2 à 4 secondes, sans réorganisation |
| Débit visé | 1 000+ transactions/s sur le testnet v1 |
| Frais | 0,0001 RGC fixes, plafonnés en cas de congestion |
| Signatures | ML-DSA-65 (NIST FIPS 204), post-quantique (chapitre 17) |
| Chiffrement entre nœuds | hybride X25519 + ML-KEM-768 (NIST FIPS 203) |
| Modèle | Comptes (et non UTXO) |
| Jetons et pièces uniques | natifs, sans contrat : 0,1 RGC détruits à la création (chapitre 18) |
| Contrats intelligents | REGAM Smart Virtual Machine (RSVM), post-quantique ; sur le mainnet à partir du bloc 1 247 401, vers le 5 janvier 2027 (chapitre 19) |
| Confidentialité | Hidden Mode (chapitre 8), ajouté sans changer les blocs |

## 2. Pourquoi REGAM : ce qui change par rapport à Bitcoin

Bitcoin est sûr mais lent et gourmand en énergie parce que sa sécurité vient d'une course de calcul ouverte à tous. REGAM change cinq choix : le consensus, le minage, la finalité, les frais et le modèle de comptes.

| Critère | Bitcoin | REGAM (objectif) |
| --- | --- | --- |
| Temps de bloc | environ 10 minutes | 2 secondes |
| Finalité | probabiliste, environ 6 blocs (1 heure) | immédiate, avec plus de 2/3 des votes du comité |
| Débit | environ 7 tx/s | 1 000+ tx/s (testnet v1) |
| Minage | SHA-256, ASIC, course ouverte | puzzle léger à difficulté fixe, CPU |
| Énergie | plus de 100 TWh/an (estimation approximative) | de l'ordre de 10 GWh/an avec 10 000 nœuds (chapitre 4) |
| Frais | enchère sur l'espace du bloc, variables | fixes et minuscules |
| Supply | 21 millions de BTC | 1 milliard de REGAM |
| Modèle | UTXO | comptes |
| Confidentialité | pseudonyme, tout est public | public + Hidden Mode |

## 3. Architecture

REGAM s'organise en trois couches, plus un wallet séparé de la chaîne. La première règle de sécurité : la clé privée du propriétaire n'entre jamais dans la blockchain, qui ne contient que des clés publiques et des signatures.

| Couche | Rôle | Contenu |
| --- | --- | --- |
| Publique | Ordre, intégrité, validation | hash des blocs, horodatage, racines de Merkle, signatures du comité |
| Cachée (Hidden) | Confidentialité | données chiffrées, transactions privées, permissions d'accès |
| Consensus | Accord entre les nœuds | comité BFT, tickets de minage, règles de finalité |

Le réseau compte quatre types de participants.

| Type | Rôle |
| --- | --- |
| Validateur | vote les blocs lorsqu'il est dans le comité de l'époque |
| Nœud complet | stocke et vérifie tout l'historique |
| Nœud léger | vérifie seulement les signatures du comité sur les en-têtes (téléphone) |
| Mineur léger | produit un ticket par époque avec un PC ordinaire ; sans nœud validateur, il ne siège pas au comité |

### Shards (préparés, pas encore activés)

Le mainnet et le testnet tournent avec un seul shard ; le code est prêt pour plusieurs. Un shard est une chaîne à part entière, avec son comité ; plusieurs shards qui partagent la même monnaie traitent leurs transactions en même temps.

- Le shard d'un compte est décidé par son adresse.
- Chaque bloc et chaque vote portent le numéro de leur shard.
- Un transfert entre deux shards est débité au départ, puis crédité à l'arrivée sur présentation d'un reçu numéroté et de la preuve qu'il figure dans un bloc final.
- La récompense de bloc est divisée par le nombre de shards, pour garder le calendrier d'émission du chapitre 6.

Un simulateur local fait tourner plusieurs shards ensemble sur une seule machine. Le chapitre 16 propose la chaîne de coordination, la répartition des validateurs entre shards et la sécurité de chaque shard ; aucun vrai shard ne sera construit avant que cette conception soit simulée et auditée.

## 4. Consensus et minage léger

Bitcoin fait deux choses en même temps : distribuer la monnaie et décider quel bloc est valide. REGAM sépare les deux. Un comité de validateurs finalise les blocs, et le minage léger sert à distribuer la monnaie et à choisir qui peut entrer dans le comité.

### Le comité BFT

- Une époque dure 1 800 blocs, soit 1 heure.
- Les candidats au comité sont les porteurs de ticket qui se déclarent candidats : seules les identités qui font tourner un nœud validateur le font. Un mineur léger sans nœud ne siège pas, et garde sa part du pool de tickets.
- Chaque tranche de 1 000 RGC bloquée par un candidat lui donne une voix, jusqu'à 100 voix par identité. C'est le dépôt qui pèse, pas le nombre d'identités.
- Tant qu'il y a 201 candidats ou moins, tous siègent avec toutes leurs voix : il n'y a pas de tirage, donc aucune part de hasard. Au-delà, 201 voix sont tirées au sort parmi toutes les voix des candidats.
- À chaque bloc, un proposeur propose et le comité vote en deux tours. Le bloc est final avec plus de 2/3 des voix (135 sur 201), donc sans fourche tant que moins de 1/3 des voix sont malhonnêtes.
- Le réseau tolère moins de 1/3 de voix en panne ou malhonnêtes. Dès que 1/3 des voix ne votent plus, la chaîne s'arrête plutôt que de se diviser. Elle ne repart qu'au retour de ces voix : une époque se compte en blocs, donc un comité bloqué n'est pas remplacé au bout d'une heure.

Un membre du comité qui cesse de voter est écarté, sans amende. S'il manque 300 blocs de suite, soit dix minutes, il quitte le comité aussitôt et n'y revient pas pendant un jour (24 époques) ; la durée double à chaque récidive, jusqu'à 30 jours. Son dépôt reste intact. La chaîne tient ce compte elle-même : chaque bloc porte les votes qui ont finalisé le bloc précédent, y compris ceux arrivés juste après. Jamais plus de 1/3 des voix n'est écarté dans une même époque.

Ce que doit détenir un attaquant, en part des voix du comité :

| Pour… | Il lui faut | Ce qui l'arrête |
| --- | --- | --- |
| arrêter la chaîne | 1/3 des voix ou plus | il doit bloquer en dépôt la moitié de ce qu'ont déposé les validateurs honnêtes |
| faire finaliser deux blocs différents | plus de 1/3 des voix, en votant deux fois | le double vote se prouve : son dépôt est confisqué |
| finaliser seul un faux bloc | plus de 2/3 des voix | il doit bloquer plus du double des dépôts honnêtes |

Sans tirage, ces seuils ne dépendent d'aucun hasard : un attaquant qui détient moins de 1/3 des dépôts des candidats ne peut ni arrêter la chaîne, ni la diviser. Avec tirage, la protection dépend de la taille du comité (chapitre 11) et d'une graine que personne ne peut choisir (chapitre 10).

### Le minage léger (Proof of Light Work, PoLW)

1. **Dépôt** : bloquer au moins 1 000 RGC (paramètre à ajuster), rendus 21 jours après la sortie.
2. **Travail** : résoudre un puzzle à difficulté fixe. Version définitive, en service sur le mainnet depuis le bloc 523 801, le 18 décembre 2026 (règle POLW2) : **Equihash** (n = 96, k = 5), environ une seconde et quelques dizaines de Mo sur un PC ordinaire, un peu plus sur un téléphone, et **quelques microsecondes** à vérifier.
3. **Ticket** : un seul ticket par identité et par époque. Plus de matériel ne donne pas plus de tickets, donc pas de course aux ASIC.
4. **Récompense** : le pool de l'époque est partagé selon le dépôt. Chaque ticket valide compte une part par tranche de 1 000 RGC encore bloquée chez son auteur quand l'époque est payée : plusieurs identités ne rapportent rien de plus qu'une seule avec le même dépôt (règle `DEPOSIT_SHARES`, `docs/PARTS-SELON-DEPOT.md`). Sur le mainnet, à partir du bloc 682 201 (décision du 16 décembre 2026) ; avant ce bloc, chaque ticket avait une part égale. Les validateurs, qui minent aussi avec leur dépôt de validateur, en reçoivent une part plus grande : avec les dépôts de décembre 2026, environ 86 % du pool des mineurs (chiffres et exemple dans `docs/PARTS-SELON-DEPOT.md`).

La difficulté ne monte pas quand le réseau grandit : c'est ce qui garde la consommation basse.

Limite constatée sur le testnet : avec un puzzle à mémoire intensive de type Argon2id ou scrypt, vérifier un ticket demande de refaire un essai complet, soit environ 0,8 seconde et 256 Mo. Pour 100 000 tickets par époque, chaque validateur y consacrerait environ 22 cœurs de processeur en permanence. Le réseau a donc d'abord utilisé un puzzle plus léger (scrypt, 16 Mo : 2 à 6 secondes à résoudre, environ 45 millisecondes à vérifier), avec au plus 8 tickets par bloc, soit 14 400 par époque.

La version définitive (règle POLW2) remplace scrypt par **Equihash**, une preuve coûteuse à produire mais presque gratuite à vérifier. Le mineur remplit et trie une liste de 131 072 empreintes BLAKE2b (algorithme de Wagner) pour trouver 32 indices dont les empreintes s'annulent ; le nœud n'en recalcule que 32. Mesure du 13 décembre 2026 en Python : 0,9 seconde pour résoudre, 23 microsecondes pour vérifier, soit 2 000 fois moins que scrypt. Un bloc peut alors porter 64 tickets, soit 115 200 par époque : l'objectif de 100 000 identités devient atteignable. Le puzzle reste lié à l'identité (son adresse) et à l'époque (sa graine), et plus de matériel ne donne toujours pas plus de tickets.

### Groupes de minage (optionnel)

Pour les appareils très lents, 2 à 5 personnes peuvent former un groupe et se partager le travail. Sur le puzzle mémoire-CPU du PoLW, une carte graphique n'apporte aucun avantage : le groupe ne sert donc qu'aux appareils trop faibles pour résoudre seuls un ticket.

- Le puzzle du groupe est découpé en parts ; chaque membre prouve sa part sur son propre appareil.
- La récompense du ticket est répartie selon les parts prouvées.
- Chaque membre garde sa propre identité et son propre dépôt. Si un dépôt était partagé, la protection contre les fausses identités tomberait.
- Le nombre de sièges d'un même groupe dans le comité est plafonné (valeur à fixer par simulation), pour qu'un petit cartel ne pèse pas trop.
- Prévu pour la phase 2, après le minage individuel.

### Énergie (estimation)

| Scénario | Hypothèse | Résultat |
| --- | --- | --- |
| Mineurs légers | 100 000 identités × 10 s × 30 W par époque d'une heure | environ 8,3 kWh par heure, 73 MWh/an |
| Nœuds | 10 000 nœuds × 100 W en continu | environ 8,8 GWh/an |
| Bitcoin | ordre de grandeur, estimations variables | plus de 100 TWh/an |

Même en comptant les nœuds, REGAM consommerait environ 10 000 fois moins que Bitcoin. Ces chiffres sont des estimations à confirmer par mesure sur le testnet. Celui de 100 000 identités suppose un puzzle rapide à vérifier : c'est le cas avec Equihash (règle POLW2, 115 200 tickets par époque au plus) ; avant cette règle, le plafond est de 14 400. Avec un puzzle d'environ une seconde au lieu de dix, la part des mineurs légers est encore dix fois plus faible.

## 5. Comptes, transactions et blocs

REGAM utilise un modèle à comptes : chaque adresse a un solde et un compteur. C'est plus simple et plus rapide que les UTXO de Bitcoin. L'adresse est le hash de 32 octets de la clé publique ML-DSA-65 (chapitre 17).

### Transaction

| Champ | Rôle |
| --- | --- |
| chain\_id | identifie le réseau, empêche de rejouer la transaction sur une autre chaîne |
| from, to | adresses |
| amount | montant, en unités de 10⁻⁹ REGAM |
| fee | frais fixes |
| nonce | compteur du compte, empêche le rejeu |
| payload\_type | public ou hidden (chapitre 8) |
| payload | contenu, en clair ou chiffré |
| sender\_pub | clé publique de l'expéditeur : un octet d'algorithme puis la clé ML-DSA-65 (1 953 octets) |
| signature | ML-DSA-65 (3 309 octets), produite par le wallet |

### Bloc

| Champ | Rôle |
| --- | --- |
| index, timestamp | position et date |
| previous\_hash | lien avec le bloc précédent |
| tx\_root | racine de Merkle des transactions |
| state\_root | état des comptes après le bloc |
| proposer | validateur qui a proposé le bloc |
| commit | signatures de plus de 2/3 des voix du comité |
| ticket\_root | racine des tickets de minage de l'époque |
| rsvm\_root | racine des reçus de contrats, à partir du bloc 1 247 401 du mainnet (chapitre 19) |

Le champ nonce de Bitcoin disparaît : il servait à la course de calcul.

Pour la vitesse, les transactions qui touchent des comptes différents s'exécutent en parallèle, et les signatures sont vérifiées par lots. Un nœud léger n'a besoin que des signatures du comité pour vérifier un bloc.

## 6. La monnaie REGAM

Le supply total est de 1 000 000 000 RGC, fixé dans le code du bloc genesis : aucune fonction ne permet d'en créer davantage. Avec 9 décimales, le total tient dans un entier 64 bits. La répartition ci-dessous est une proposition à ajuster.

### Répartition

| Part | % | REGAM | Règle |
| --- | --- | --- | --- |
| Récompenses de minage et validation | 60 % | 600 000 000 | émis sur plus de 20 ans, divisés par 2 tous les 2 ans |
| Fonds écosystème et développement | 15 % | 150 000 000 | déblocage linéaire sur 4 ans |
| Équipe fondatrice | 10 % | 100 000 000 | 1 an de blocage, puis 4 ans linéaires |
| Réserve de sécurité réseau | 10 % | 100 000 000 | dépôts des premiers validateurs |
| Communauté et liquidité | 5 % | 50 000 000 | distribution à définir |

### Émission

Un bloc dure 2 secondes, soit 31 536 000 blocs tous les 2 ans. La récompense de départ est d'environ 9,51 RGC par bloc, divisée par 2 tous les 2 ans.

| Ère | Années | Récompense par bloc (RGC) | Émis (millions de RGC) | Cumul (millions de RGC) |
| --- | --- | --- | --- | --- |
| 1 | 0 à 2 | 9,5129 | 300 | 300 |
| 2 | 2 à 4 | 4,7565 | 150 | 450 |
| 3 | 4 à 6 | 2,3782 | 75 | 525 |
| 4 | 6 à 8 | 1,1891 | 37,5 | 562,5 |
| 5 | 8 à 10 | 0,5946 | 18,75 | 581,25 |

Après 10 ans, 581,25 millions de REGAM sont émis, soit 96,9 % de la réserve de minage ; la série complète tend vers 600 millions sans les dépasser. Chaque récompense de bloc est partagée : 50 % pour le proposeur et le comité, 50 % pour le pool des tickets (le revenu des mineurs légers).

### Frais

- Frais de base fixes : 0,0001 RGC par transfert, avec une surtaxe de congestion plafonnée à ×10.
- Jusqu'à l'année 10, 50 % des frais sont brûlés et 50 % vont aux validateurs ; à partir de l'année 10, tous les frais vont aux validateurs, pour compenser la baisse des récompenses sans toucher au plafond de 1 milliard. Le supply de 1 milliard est donc un plafond qui peut baisser.
- Des frais strictement nuls ne sont pas viables : sans coût, un attaquant remplit les blocs de transactions inutiles. Des frais minuscules et fixes bloquent le spam sans pénaliser les vrais utilisateurs.

## 7. Sécurité

Aucune blockchain n'est « sans faille ». REGAM vise la résistance en profondeur : plusieurs défenses indépendantes, pour qu'une seule défaillance (une clé, un nœud, un bug) ne suffise pas à casser le réseau.

| Menace | Défense prévue |
| --- | --- |
| Contrôle du comité (1/3 des voix ou plus bloque, plus de 1/3 peut faire finaliser deux blocs, plus de 2/3 falsifie) | une voix par part de dépôt, pas de tirage jusqu'à 201 validateurs, dépôts confisqués en cas de double vote |
| Fausses identités (Sybil) | voix et parts du pool proportionnelles au dépôt, dépôt minimum, puzzle par identité, un seul ticket par époque |
| Double dépense | finalité immédiate à plus de 2/3 des votes, nonce de compte |
| Rejeu de transaction | chain\_id et nonce dans chaque transaction |
| Spam | frais fixes, limite par compte, taille de bloc plafonnée |
| Isolement d'un nœud (attaque d'éclipse) | plusieurs nœuds seed, connexions sortantes variées, pairs authentifiés |
| DDoS sur les validateurs | proposeur révélé seulement au moment du bloc, nœuds sentinelles |
| Réécriture de l'ancien historique (long-range) | points de contrôle signés, délai de retrait des dépôts |
| Vol de clé privée | clé jamais dans la chaîne, wallet séparé, multi-signature, rotation de clé |
| Bug de code | audit externe, tests de fuzzing, spécification formelle du consensus, bug bounty, testnet avant mainnet |
| Ordinateurs quantiques | signatures ML-DSA-65 et chiffrement réseau hybride ML-KEM-768 depuis la version 0.9 du code ; aucune courbe elliptique dans ce qui protège les fonds ; algorithme remplaçable par vote (chapitre 17) |

## 8. Hidden Mode

Le Hidden Mode s'ajoute au niveau des transactions, pas des blocs : le bloc reste une structure publique qui garantit l'ordre et l'intégrité, que son contenu soit en clair ou chiffré.

- Une transaction à `payload_type = hidden` contient des données chiffrées. La couche publique vérifie la signature, les frais et le nonce sans lire le contenu.
- Chiffrement enveloppe : chaque enregistrement a sa propre clé symétrique, chiffrée séparément pour chaque destinataire autorisé. Aucune clé maître unique ne déverrouille tout.
- Un nœud du réseau ne peut pas lire les données privées sans être dans la liste d'accès.
- Révocation et clé compromise : rotation de clé sans réécrire l'historique.
- Version suivante : preuves à divulgation nulle (zero-knowledge) pour vérifier une information sans la révéler.

Limite à connaître : les métadonnées restent visibles (qui envoie, quand, taille, frais). Seul le contenu est caché. Un prototype du chiffrement enveloppe, des permissions et de la rotation de clé fonctionne déjà en Python.

## 9. Feuille de route

Chaque phase a un critère de sortie : on ne passe à la suivante que s'il est rempli. Le cœur sera réécrit en Rust ou en Go à partir de la phase 2, car Python sert à prototyper, pas à atteindre la vitesse visée.

| Phase | Contenu | Critère de sortie |
| --- | --- | --- |
| 0 | Prototype local en Python : bloc, chaîne, transactions signées, wallet | tests unitaires réussis |
| 1 | Mini-réseau de 3 à 4 nœuds (autorité), mesure du débit | débit mesuré et documenté |
| 2 | Comité BFT, tickets PoLW et groupes de minage sur testnet fermé | 100+ identités simulées, panne de 1/3 des validateurs testée |
| 3 | Hidden Mode | chiffrement et permissions testés |
| 4 | Testnet public, audit externe, bug bounty | aucune faille critique ouverte |
| 5 | Genesis et mainnet | validateurs externes indépendants en place |
| 6 | Shards (chapitre 16) : chaîne de coordination, puis deux shards ou plus | conception simulée et auditée, au moins 201 voix par shard, vote de gouvernance |

**État au 29 décembre 2026.** Le mainnet a été lancé le 5 décembre 2026, avant que les critères des phases 4 et 5 soient remplis : pas encore de testnet public de longue durée, d'audit externe ni de validateur indépendant. Il tourne donc en phase privée, avec cinq validateurs tous tenus par le fondateur ; l'ouverture publique est prévue avec la RSVM, vers le 5 janvier 2027. Hidden Mode (phase 3) n'est pas encore dans la chaîne. La phase 6 place les shards après le mainnet, qui démarre avec un seul shard ; le simulateur et les essais sur testnet peuvent avancer pendant les phases 2 à 4.

Deux capacités ont été ajoutées en décembre 2026 par des règles à hauteur d'activation, sans bifurcation : les jetons natifs (chapitre 18, mainnet au bloc 300 601) et la machine à contrats RSVM (chapitre 19, mainnet au bloc 1 247 401, vers le 5 janvier 2027). La RSVM suit sa propre feuille de route : v0 Python de référence (faite), v0.1 (racine des reçus dans l'en-tête, faite), v0.2 (langage simple compilé vers la machine, faite), puis v1 en Rust, essayée sur le réseau de test. La hauteur sur le mainnet a été décidée le 19 décembre 2026, avant la longue période de testnet public prévue au départ (chapitre 19).

## 10. Limites et questions ouvertes

Ces points sont les plus importants du document : ils disent ce que ce brouillon ne prouve pas encore.

- **Sécurité sans énergie.** La sécurité de Bitcoin vient de l'énergie dépensée. Celle de REGAM viendrait du capital bloqué et du comité. C'est un autre modèle de confiance, pas une version gratuite du même : il doit être simulé et audité.
- **Résistance aux fausses identités.** Le puzzle léger seul ne l'assure pas. Elle repose sur le dépôt minimum, dont le montant se règle par simulation.
- **Décentralisation au départ.** Au début, il y aura peu de validateurs et ils seront connus. Le réseau ne devient décentralisé que quand des tiers font tourner leurs propres nœuds. Au 29 décembre 2026, les cinq validateurs du mainnet, chez trois hébergeurs, sont tous tenus par le fondateur.
- **Vitesse réelle.** Un bloc de 2 secondes dépend de la latence entre validateurs répartis sur plusieurs continents. Sur le mainnet, en décembre 2026, un bloc arrive toutes les 2,1 secondes environ, avec cinq validateurs et peu de transactions. Le débit annoncé reste un objectif, pas une mesure.
- **Aucune garantie de zéro faille.** On réduit le risque par audit, tests et bug bounty, sans pouvoir l'annuler.
- **Cadre juridique.** Créer, distribuer ou vendre un token peut être réglementé selon les pays. Un réseau décentralisé n'exonère pas ses fondateurs (chapitre 12). Un avocat spécialisé doit valider ce point avant toute vente publique ou cotation.
- **Nom du ticker.** Vérifié le 13 novembre 2026 : « RGC », le symbole de la v0.2, est déjà utilisé par d'autres projets, dont Ringcold et RGCoin (sources en fin de chapitre 11). Le 1er décembre 2026, le symbole était devenu « REGAM ». Décision du 11 décembre 2026, prise en connaissance de ces homonymes : la monnaie suit le modèle de Bitcoin (nom Bitcoin, unité « un bitcoin », symbole BTC). Le nom est **REGAM Coin**, chaque pièce minée s'appelle **un REGAM**, et le symbole des montants est **RGC** (R et G de REGAM, C de Coin). Un symbole de trois lettres n'est jamais unique ; ce qui identifie la monnaie, c'est le nom de la chaîne, REGAM, et son identifiant de réseau (7342). Le dépôt de la marque reste à voir avec un avocat avant tout lancement public.
- **Coût de vérification des tickets.** Avec un puzzle à mémoire intensive, vérifier un ticket coûte autant qu'un essai du mineur (chapitre 4). Décision du 1er décembre 2026 : le puzzle définitif se choisit avant le testnet public (phase 4). Proposition du 13 décembre 2026, écrite dans le code (règle POLW2) : **Equihash**, une preuve coûteuse à produire et presque gratuite à vérifier (environ une seconde contre 23 microsecondes), et 64 tickets par bloc. Décision du 15 décembre 2026 : sur le mainnet, la règle s'applique à partir du **bloc 523 801** (premier bloc de l'époque 291), après la répétition de la bascule sur un réseau d'essai (`docs/MINAGE-V2.md`). Les mineurs (logiciel à partir de la version 0.9.2, portefeuille web, validateurs) produisent les deux formes de ticket ; un mineur téléchargé avant cette version s'arrête à ce bloc et doit être remplacé.
- **Taille du comité.** Décidée le 1er décembre 2026 : une voix par part de dépôt, tous les candidats siègent jusqu'à 201, puis 201 voix sont tirées au sort (chapitre 4). Le chiffre de 201 reste à confirmer par mesure de vitesse sur le testnet ; 301 serait plus sûr si le réseau le supporte (chapitre 11).
- **Sièges muets.** Un membre du comité qui ne vote pas restait sans pénalité jusqu'à la version 0.7 du code. Décision du 1er décembre 2026 : exclusion sans amende. Un membre qui manque 300 blocs de suite (dix minutes) sort aussitôt du comité et n'y revient pas pendant un jour (24 époques), le double à chaque récidive, jusqu'à 30 jours ; son dépôt n'est pas touché. Le code applique la règle depuis la version 0.8 (chapitre 4). Le seuil de 300 blocs et la durée d'un jour restent à confirmer sur le testnet.
- **Comité bloqué.** Si 1/3 des voix cessent de voter, la chaîne s'arrête et ne repart pas seule (chapitre 4). Procédure écrite le 13 décembre 2026 (`docs/RELANCE.md`) : on essaie d'abord de faire revenir les membres ; si leur perte est définitive, les opérateurs publient une version qui les met à l'écart, sans amende et dépôt intact, à partir du bloc bloqué, et les membres restants relancent la chaîne. Aucune relance automatique : elle pourrait diviser la chaîne en deux.
- **Graine du tirage.** Avant la règle POLW2, elle vient du hash du dernier bloc de l'époque, que son proposeur peut influencer. Les fonctions aléatoires vérifiables (VRF) post-quantiques ne sont pas encore mûres ; la proposition du 13 décembre 2026 (règle POLW2) n'utilise que des fonctions de hachage, comme le RANDAO d'Ethereum : chaque mineur s'engage une fois sur la fin d'une chaîne de hachages (un « oignon »), puis son ticket de chaque époque en révèle la valeur suivante. Chaque valeur est fixée d'avance : le mineur peut seulement la montrer ou la garder. Les valeurs de l'époque sont combinées dans un ordre indifférent, et aucun hash de bloc n'entre dans la graine : un proposeur ne peut plus l'orienter en changeant son bloc. Reste une influence limitée : un mineur peut taire sa valeur (il perd alors sa part du pool de l'époque), et les proposeurs des derniers blocs d'une époque peuvent laisser de côté un ticket arrivé à la toute fin ; avec k telles possibilités, un attaquant choisit le meilleur de 2^k tirages, rien de plus. Sur le mainnet, elle s'applique à partir du même bloc que le puzzle (523 801).
- **Shards.** Le chapitre 16 propose leur conception. Elle reste à simuler, à tester sur testnet et à faire auditer avant toute construction.
- **Contrats intelligents.** La RSVM (chapitre 19) s'active sur le mainnet au bloc 1 247 401, vers le 5 janvier 2027. Toutes les conditions fixées au départ ne sont pas remplies : le chapitre 19 dit lesquelles. Un contrat est du code que personne ne peut corriger une fois déployé : mieux vaut commencer avec de petites valeurs.

## 11. Correspondance avec le papier de Nakamoto

Ce tableau suit les sections du [white paper de Bitcoin](https://bitcoin.org/bitcoin.pdf), comparées le 13 novembre 2026 avec la version publiée sur bitcoin.org. Il montre où REGAM garde l'idée de Nakamoto, où il la change, et ce que la comparaison oblige à ajouter.

| Section de Nakamoto | Idée de Bitcoin | Équivalent dans REGAM |
| --- | --- | --- |
| 1. Introduction | remplacer la confiance par la cryptographie | même principe, avec des objectifs de vitesse, d'énergie et de frais |
| 2. Transactions | chaîne de signatures numériques | comptes, nonce et signatures post-quantiques ML-DSA-65 |
| 3. Timestamp Server | blocs datés et liés par hash | identique, avec state\_root en plus |
| 4. Proof-of-Work | puzzle SHA-256 en course ouverte | PoLW léger à difficulté fixe + comité BFT |
| 5. Network | la chaîne la plus longue gagne | finalité immédiate, pas de fourche |
| 6. Incentive | récompense de bloc + frais | pool de tickets + frais fixes, dont 50 % brûlés jusqu'à l'année 10 |
| 7. Reclaiming Disk Space | élagage par arbre de Merkle | élagage de l'état et instantanés (snapshots) |
| 8. Simplified Payment Verification | nœud léger qui vérifie les en-têtes | nœud léger qui vérifie les signatures du comité |
| 9. Combining and Splitting Value | entrées et sorties multiples | sans objet avec le modèle de comptes |
| 10. Privacy | clés publiques anonymes | Hidden Mode (chapitre 8) |
| 11. Calculations | probabilité qu'un attaquant rattrape la chaîne | à refaire : probabilité d'un comité compromis (1/3 et 2/3) |

### Ce que la comparaison change dans REGAM

**1. Seuil d'honnêteté plus strict.** Le papier de Nakamoto tient tant que les mineurs honnêtes ont plus de la moitié de la puissance de calcul. Un comité BFT demande plus des 2/3 de voix honnêtes pour ne pas se bloquer. Tant que tous les validateurs siègent (201 ou moins), cela ne dépend d'aucun hasard. Au-delà, le comité est tiré au sort et sa taille compte : il se bloque avec 7 voix malhonnêtes sur 21, 34 sur 101 ou 67 sur 201. Probabilité qu'un comité tiré au sort soit bloqué, selon la part des dépôts que détient l'attaquant (calcul binomial, approximation) :

| Part de l'attaquant | 21 voix | 101 voix | 201 voix | 301 voix | 501 voix |
| --- | --- | --- | --- | --- | --- |
| 10 % | 0,33 % | moins de 0,0001 % | moins de 0,0001 % | moins de 0,0001 % | moins de 0,0001 % |
| 20 % | 10,9 % | 0,09 % | 0,0006 % | moins de 0,0001 % | moins de 0,0001 % |
| 25 % | 25,6 % | 3,2 % | 0,50 % | 0,055 % | 0,0018 % |
| 30 % | 44,9 % | 24,1 % | 17,0 % | 10,1 % | 5,8 % |

Lecture : avec 201 voix, un attaquant qui détient 20 % des dépôts bloque moins d'un comité sur 150 000, soit moins d'une fois en dix ans ; à 25 %, un comité sur 200 ; à 30 %, aucune taille ne protège. Finaliser seul un faux bloc (plus de 2/3 des voix) reste sous 0,02 % même avec 21 voix, et devient négligeable au-delà. Conclusion : un tirage ne protège que si les dépôts malhonnêtes restent nettement sous 1/3. C'est pourquoi REGAM ne tire le comité au sort que lorsqu'il y a trop de validateurs pour que tous siègent.

**2. Nœud léger trop lourd.** Chez Nakamoto (section 8), un nœud léger garde les en-têtes, environ 4,2 Mo par an. Si un nœud léger REGAM vérifiait les signatures du comité à chaque bloc, il devrait lire de 17 à 140 Go par an selon la taille du comité (21 à 201 signataires). Solution proposée : un point de contrôle par époque, où le comité sortant signe le comité suivant, soit de 14 à 130 Mo par an.

**3. Stockage des nœuds complets.** À 1 000 transactions par seconde en continu, avec 250 octets par transaction (hypothèse), l'historique grandirait d'environ 7,9 To par an, contre 0,8 To à 100 transactions par seconde. L'élagage de l'état (section 7 de Nakamoto) devient indispensable : seuls les nœuds d'archive gardent tout.

**4. Réseau moins tolérant aux retards.** Chez Nakamoto, un nœud qui rate un message récupère les blocs manquants plus tard. Un comité BFT doit recevoir les votes à temps, sinon la chaîne s'arrête. Les délais d'attente doivent être réglés par des tests entre plusieurs pays.

**5. Incitations.** Nakamoto prévoit que les frais prennent le relais quand l'émission s'arrête. REGAM suit la même idée à partir de l'année 10, et ajoute la confiscation des dépôts en cas de triche.

Sources : [Bitcoin: A Peer-to-Peer Electronic Cash System (bitcoin.org)](https://bitcoin.org/bitcoin.pdf) · [Ringcold (CoinPaprika)](https://coinpaprika.com/coin/rgc-ringcold/) · [RGCoin (CoinRanking)](https://coinranking.com/coin/NkNUeNQN6JazV+rgcoin-rgc/historical-data?unit=weeks)

## 12. Responsabilité des détenteurs et conversion

Le REGAM Coin n'est émis ni garanti par une autorité, mais chaque personne qui le détient reste soumise aux lois de son pays.

- Chaque détenteur est responsable de ses impôts et de ses déclarations dans le pays où il réside et dans celui où il convertit ses REGAM.
- La conversion vers d'autres crypto-monnaies (USDT, BTC, ETH, BNB, SOL, TRX) ou vers des monnaies d'État (dollar, euro, livre sterling, couronne suédoise, dirham marocain, riyal saoudien, dirham des Émirats, etc.) passe par des plateformes tierces, qui appliquent leurs propres règles : identification des clients, lutte contre le blanchiment, limites par pays.
- Le projet REGAM n'exploite aucune plateforme d'échange. Il ne garantit ni la convertibilité, ni un prix, ni une liquidité. Au lancement, il n'existe aucun marché pour le REGAM Coin.
- Pour que la conversion soit possible, il faudra des ponts vers d'autres chaînes ou des cotations sur des plateformes. Les ponts entre chaînes ont été l'une des cibles d'attaques les plus coûteuses de la crypto : ils exigent un audit dédié.
- Un réseau décentralisé n'exonère pas pour autant les personnes qui le créent et le promeuvent : un tribunal américain a jugé en 2023 qu'une DAO pouvait être poursuivie comme une personne ([source](https://blockchain.bakermckenzie.com/2023/06/13/court-holds-dao-may-be-sued-as-person-and-orders-the-shutdown-of-ooki-dao-website/)).
- Ce document ne constitue ni un conseil financier, ni une offre d'investissement, ni une promesse de gain.

### Engagements de l'équipe fondatrice

- L'équipe fondatrice déclare ses revenus, y compris ceux perçus en REGAM, et paie ses impôts dans son pays de résidence (pour le fondateur : le Maroc), selon les règles en vigueur à ce moment-là.
- Elle suit l'évolution des lois sur les crypto-actifs dans son pays. Au Maroc, la détention et l'échange de crypto-monnaies sont interdits depuis 2017 et un projet de loi (n° 42.25) est en préparation : au 29 décembre 2026, il n'est ni adopté ni en vigueur.
- Aucune vente de REGAM, aucune levée de fonds et aucune demande de cotation n'a lieu avant un avis écrit d'un avocat compétent.
- Les prestataires qui touchent au REGAM Coin (plateformes d'échange, ponts vers d'autres chaînes) sont choisis parmi ceux qui sont agréés dans leur pays.
- La légitimité du REGAM Coin ne vient pas d'une certification par un État, qui n'existe pas pour une monnaie : elle vient d'agréments obtenus par les prestataires, d'audits de sécurité indépendants et d'une gouvernance transparente.

## 13. Gouvernance

Peu de règles sont gravées pour toujours ; le reste se modifie par un vote avec un délai. Le fondateur n'a aucun pouvoir permanent : ses pouvoirs particuliers disparaissent à une date fixée dans le code.

### Quatre niveaux de décision

| Niveau | Exemples | Qui décide | Seuil | Délai |
| --- | --- | --- | --- | --- |
| Gravé | plafond de 1 milliard de REGAM, règle ÷2 tous les 2 ans, finalité à plus de 2/3, clé privée jamais dans la chaîne | personne : le changer revient à créer une nouvelle chaîne | sans objet | sans objet |
| Critique | taille du comité, dépôt minimum, plafond de sièges par groupe, montant des frais fixes, part brûlée | les détenteurs de dépôts bloqués, vote pondéré par le dépôt | quorum 30 %, approbation 2/3 | 14 jours entre le vote et l'application, à un début d'époque |
| Courant | dépenses du fonds écosystème, réglages techniques (délais réseau) | vote des détenteurs + multisignature 3 sur 5 pour les paiements | quorum 20 %, majorité simple | 7 jours |
| Urgence | faille de sécurité | comité de validateurs | 80 % | 48 heures ; le correctif est public et expire après 30 jours s'il n'est pas confirmé par un vote |

### Les trois phases du pouvoir

1. **Phase fondatrice** (testnet, jusqu'au lancement) : l'équipe peut tout modifier, et chaque changement est documenté publiquement. Au 29 décembre 2026, le projet en est encore là : le vote de gouvernance décrit dans ce chapitre n'est pas dans le code.
2. **Transition** (au plus 24 mois après le genesis) : une multisignature 3 sur 5, avec des membres connus dont des indépendants, peut seulement proposer ; c'est le vote qui valide.
3. **DAO** : les clés spéciales de l'équipe sont supprimées par le code à la date prévue.

### Règles contre les abus

- Les REGAM encore bloqués par le calendrier de déblocage (équipe, fonds) ne votent pas.
- Un changement ne peut déplacer un paramètre que de 25 % au plus par proposition, et 30 jours minimum séparent deux changements du même paramètre.
- Déposer une proposition coûte 1 000 RGC, rendus si la participation atteint 10 % (contre le spam).
- Les nœuds annoncent la version qu'ils appliquent. Le dernier mot reste aux opérateurs de nœuds, qui peuvent refuser une mise à jour.
- La gouvernance on-chain ne remplace pas une structure juridique : l'entité qui détient la marque, le code et les contrats est à choisir avec l'avocat (chapitre 12).

### Limites connues

- Un vote pondéré par le dépôt favorise les gros détenteurs.
- Une personne peut diviser son dépôt entre plusieurs identités : un plafond par identité ne l'empêche pas.
- L'achat de votes et la faible participation sont des risques réels.
- Les seuils (30 %, 2/3, 14 jours) sont des propositions à tester par simulation et à faire relire par un juriste.

## 14. Simulations (première série)

Le script `simulations/committee_sim.py` du dépôt de code recalcule ces résultats. Le calcul exact et la simulation Monte Carlo donnent les mêmes chiffres que le tableau du chapitre 11.

### Règle retenue : une voix par part de dépôt

La v0.2 donnait un siège par identité, pour qu'un gros détenteur ne puisse pas occuper plusieurs sièges. Mais un siège coûtait alors le dépôt minimum, 1 000 RGC, quel que soit le dépôt des autres. Exemple calculé avec le code du testnet : face à 21 validateurs honnêtes qui ont bloqué 100 000 RGC chacun, 11 fausses identités suffisaient à arrêter la chaîne, et 43 à finaliser seules un bloc.

| Règle de vote | Pour arrêter la chaîne | Pour finaliser seul un faux bloc |
| --- | --- | --- |
| Un siège par identité (v0.2) | 11 000 RGC | 43 000 RGC |
| Une voix par part de dépôt (retenue) | 1 050 000 RGC | 4 201 000 RGC |

Dépôt que l'attaquant doit bloquer, face à 2 100 000 RGC de dépôts honnêtes, quand tous les candidats siègent. Avec une voix par tranche de 1 000 RGC, diviser son dépôt entre plusieurs identités ne change rien : seule compte la part des dépôts.

### Coût d'une attaque par fausses identités

Pour détenir 1/3 des voix face à 100 000 voix honnêtes, il faut 50 000 voix, par exemple 50 000 identités au dépôt minimum.

| Dépôt minimum | Capital bloqué | Part du supply | Travail de calcul par époque |
| --- | --- | --- | --- |
| 100 RGC | 5 000 000 RGC | 0,5 % | environ 139 heures de processeur |
| 1 000 RGC | 50 000 000 RGC | 5 % | environ 139 heures de processeur |
| 10 000 RGC | 500 000 000 RGC | 50 % | environ 139 heures de processeur |

Le travail de calcul est presque gratuit pour un attaquant : la sécurité contre les fausses identités repose donc sur le dépôt bloqué, et seulement si le REGAM Coin a une vraie valeur. Un dépôt de 100 RGC est trop bas ; 1 000 RGC est un minimum de départ à réajuster selon le prix réel.

## 15. Constats du testnet (décembre 2026)

Écrire et faire tourner le testnet (versions 0.5 et 0.6 du code), puis relire ses règles, a fait apparaître neuf points que la version 0.2 de ce document (13 novembre 2026) ne décrivait pas ou décrivait mal. La version 0.3 les reporte dans les chapitres concernés ; ce chapitre garde la trace de chaque constat et de ce qu'il reste à décider.

| Point | Chapitres corrigés en v0.3 | Ce qu'il reste à décider |
| --- | --- | --- |
| 1. Vérifier un ticket coûte autant que le résoudre | 4 et 10 | Décidé le 15 décembre 2026 : Equihash (règle POLW2), sur le mainnet à partir du bloc 523 801 |
| 2. Un mineur sans nœud ne doit pas siéger au comité | 3, 4 et 10 | Rien : exclusion sans amende, appliquée par le code depuis la version 0.8 (chapitres 4 et 10) |
| 3. Le testnet utilisait encore le ticker « RGC » | 10 | Rien : décision du 11 décembre 2026, le symbole est « RGC » (nom REGAM Coin, unité « un REGAM ») |
| 4. Les shards n'étaient pas décrits | 3, 9, 10 et 16 | Valider la conception du chapitre 16 par simulation et audit |
| 5. Un bloc est final avec plus de 2/3 des votes, pas « dès 2/3 » | 2, 4, 5, 7, 11, 13 et 14 | Rien |
| 6. Deux blocs finals sont possibles avec un peu plus de 1/3 des voix | 4, 7 et 11 | Rien : le double vote coûte déjà le dépôt |
| 7. Un siège par identité rendait un siège trop bon marché | 4, 7, 10, 11 et 14 | Confirmer la taille de 201 par mesure sur le testnet |
| 8. Un comité bloqué ne repart pas tout seul | 4 et 10 | Rien : procédure écrite le 13 décembre 2026 (`docs/RELANCE.md`) |
| 9. Le proposeur peut influencer la graine du tirage | 4 et 10 | Décidé le 15 décembre 2026 : graine à oignon de hachage (règle POLW2), sur le mainnet à partir du bloc 523 801 |

### 1. Vérifier un ticket coûte autant que le résoudre

Le chapitre 4 prévoit un puzzle à mémoire intensive de 256 Mo, et son estimation d'énergie compte 100 000 identités par époque. Avec ce type de puzzle, un nœud qui vérifie un ticket doit refaire un essai complet : environ 0,8 seconde et 256 Mo par ticket sur la machine de test.

Un cœur de processeur vérifie donc environ 4 500 tickets par heure. Pour 100 000 tickets par époque d'une heure, chaque validateur devrait y consacrer environ 22 cœurs en permanence.

Le testnet utilisait alors un puzzle plus léger : scrypt (même famille qu'Argon2id) avec 16 Mo, 2 à 6 secondes pour le résoudre, environ 45 millisecondes pour le vérifier. Il acceptait 8 tickets par bloc au plus, soit 14 400 par époque.

Reporté en v0.3 aux chapitres 4 et 10. À décider : remplacer le puzzle par une preuve coûteuse à produire mais rapide à vérifier, ou garder un plafond de tickets par époque. Le chiffre de 100 000 identités du chapitre 4 dépend de ce choix. Décision du 1er décembre 2026 : on suit la feuille de route, et ce choix se fait avant le testnet public (phase 4). Proposition du 13 décembre 2026 : Equihash, une preuve rapide à vérifier (règle POLW2, chapitres 4 et 10).

### 2. Un mineur sans nœud ne doit pas siéger au comité

La v0.2 tirait le comité au sort parmi tous les porteurs de ticket. Or un mineur léger qui n'a pas de nœud serait tiré sans jamais voter. Dès que ces sièges muets dépassent un tiers du comité, la chaîne s'arrête : un essai local du testnet s'est arrêté pour cette raison.

Règle retenue dans le code : chaque ticket indique si son auteur est candidat au comité, et seules les identités qui font tourner un nœud validateur se déclarent candidates. Le tirage se fait parmi les candidats. Les mineurs légers gardent leur part du pool.

Reporté en v0.3 aux chapitres 3 et 4. Restait une question (chapitre 10) : un membre du comité qui cessait de voter gardait son siège jusqu'au tirage suivant, sans pénalité. Décision du 1er décembre 2026 : exclusion sans amende. Le code l'applique depuis la version 0.8 : 300 blocs manqués de suite, un jour hors du comité, le double à chaque récidive (chapitres 4 et 10).

### 3. Le testnet utilisait encore le ticker « RGC »

La v0.2 notait au chapitre 10 que « RGC » est déjà utilisé par d'autres projets et qu'il fallait choisir un autre ticker. Le testnet affichait pourtant « RGC » partout : dans le code, la page d'état et la documentation.

Reporté en v0.3 au chapitre 10. Le 1er décembre 2026, le symbole était devenu « REGAM » (code à partir de la version 0.7). Décision du 11 décembre 2026 : retour à « RGC » comme symbole des montants, sur le modèle Bitcoin / BTC ; le nom reste REGAM Coin et une pièce s'appelle un REGAM. Le code l'affiche depuis la version 0.9.1, et ce document aussi.

### 4. Les shards n'étaient pas décrits dans ce document

La v0.2 ne parlait pas de shards, alors que le code du testnet (version 0.6) y est préparé. Un shard est une chaîne à part entière, avec son comité ; plusieurs shards qui partagent la même monnaie traitent leurs transactions en même temps.

Ce que le code contient déjà :

- le shard d'un compte est décidé par son adresse ;
- chaque bloc et chaque vote portent le numéro de leur shard ;
- un transfert entre deux shards est débité au départ, puis crédité à l'arrivée sur présentation d'un reçu numéroté et de la preuve qu'il figure dans un bloc final ;
- la récompense de bloc est divisée par le nombre de shards, pour garder le même calendrier d'émission.

Un simulateur local fait tourner plusieurs shards ensemble. Avec 4 shards et 20 % de transferts entre shards, le débit total atteint 3,5 à 4 fois celui d'un seul shard, sans REGAM créé ni perdu. C'est une simulation sur une seule machine, pas une mesure sur un réseau ; le testnet réel garde un seul shard.

Reporté en v0.3 aux chapitres 3, 9 et 10. Le chapitre 16 propose une réponse à chacune de ces questions :

- la chaîne de coordination, qui indique à chaque shard quels blocs des autres sont finals ;
- le tirage au sort qui répartit les validateurs entre les shards et les fait tourner ;
- la sécurité de chaque shard : avec N shards, un comité de shard est plus petit, et le corrompre coûte environ N fois moins que corrompre tout le réseau ;
- le transport des reçus d'un shard à l'autre ;
- le partage des frais avec le shard d'arrivée, qui travaille aujourd'hui sans être payé ;
- le passage d'un seul shard à plusieurs sur une chaîne en marche ;
- la place des shards dans la feuille de route du chapitre 9.

### 5. Un bloc est final avec plus de 2/3 des votes, pas « dès 2/3 »

La v0.2 disait au chapitre 4 qu'un bloc est final « dès 2/3 des votes », et ses tableaux des chapitres 11 et 14 comptaient ainsi : 14 voix sur 21. Le code exige plus de 2/3, soit 15 voix sur 21. C'est la règle à garder : avec exactement 2/3, un attaquant qui tient un tiers des sièges pourrait faire finaliser deux blocs différents.

Conséquence : quand la taille du comité est un multiple de 3 (21 ou 51 sièges), un siège de moins suffit à bloquer la chaîne, 7 au lieu de 8 sur 21. Les probabilités de blocage de la v0.2 étaient donc trop basses pour ces tailles ; un comité de 101 n'est pas concerné.

| Comité | Part malhonnête | v0.2 | v0.3 (règle du code) |
| --- | --- | --- | --- |
| 21 | 10 % | 0,06 % | 0,33 % |
| 21 | 20 % | 4,3 % | 10,9 % |
| 21 | 25 % | 13,0 % | 25,6 % |
| 21 | 30 % | 27,7 % | 44,9 % |
| 51 | 20 % | 0,79 % | 1,8 % |
| 51 | 25 % | 6,6 % | 11,5 % |
| 51 | 30 % | 24,7 % | 35,1 % |

Probabilité de blocage d'une époque (calcul binomial). Le script `simulations/committee_sim.py` donne les deux séries : par défaut celle du code, et celle de la v0.2 avec l'option `--v02`.

Fait en v0.3 : les chapitres 2, 4, 5, 7 et 13 disent « plus de 2/3 », et les tableaux des chapitres 11 et 14 sont refaits avec cette règle. La taille du comité a été revue le même jour (point 7) : à 21 sièges, un attaquant qui détient 20 % des mises bloquait déjà environ une époque sur dix.

### 6. Deux blocs finals sont possibles avec un peu plus de 1/3 des voix

La v0.2 disait qu'il faut plus de 2/3 du comité pour falsifier un bloc. C'est vrai pour un attaquant seul. Mais deux majorités de plus de 2/3 ont toujours des membres en commun : 9 voix sur 21, 69 sur 201. Si ces membres communs sont malhonnêtes et votent deux fois, deux blocs différents peuvent devenir finals à la même hauteur.

C'est une propriété connue de ce type de consensus ; elle n'a pas été reproduite sur le testnet. La défense existe déjà : un double vote se prouve, et le code confisque alors tout le dépôt. Avec un comité tiré au sort de 201 voix, un attaquant qui détient 20 % des dépôts obtient ces 69 voix moins d'une fois sur 600 000.

Reporté aux chapitres 4, 7 et 11, qui nomment maintenant ce cas.

### 7. Un siège par identité rendait un siège trop bon marché

La v0.2 donnait un siège, donc un vote, à chaque identité du comité. Or créer une identité candidate coûte le dépôt minimum : 1 000 RGC. Face à 21 validateurs honnêtes de 100 000 RGC chacun, 11 000 RGC suffisaient à arrêter la chaîne et 43 000 RGC à en prendre le contrôle (chapitre 14).

Règle retenue le 1er décembre 2026 (chapitre 4) :

- une voix par tranche de 1 000 RGC bloquée, jusqu'à 100 voix par identité ;
- jusqu'à 201 candidats, tous siègent : aucun tirage, donc aucune part de hasard ;
- au-delà, 201 voix sont tirées au sort parmi toutes les voix.

Limite à connaître : aucune règle ne rend l'attaque impossible. Sans tirage, un attaquant qui détient moins de 1/3 des dépôts des validateurs ne peut ni arrêter ni diviser la chaîne. À partir de 1/3, aucun consensus de ce type ne résiste.

Le code applique la nouvelle règle depuis la version 0.7. Cette version change le format de la chaîne : le testnet repart d'un nouveau bloc de départ.

### 8. Un comité bloqué ne repart pas tout seul

La v0.2 parlait du blocage « d'une époque (1 heure) ». Or une époque se compte en blocs : 1 800 blocs. Si 1/3 des voix cessent de voter, plus aucun bloc n'est finalisé, l'époque ne se termine pas et le comité n'est jamais remplacé. La chaîne reste arrêtée jusqu'au retour de ces voix. Un essai local du testnet s'est arrêté de cette façon (point 2).

Changer de comité sans bloc final risquerait de diviser la chaîne. La reprise passe donc par le retour des membres, ou par un redémarrage décidé par les opérateurs de nœuds ; cette procédure est écrite depuis le 13 décembre 2026 (`docs/RELANCE.md`). L'exclusion des membres silencieux (point 2) n'y change rien : elle compte les absences en blocs, donc elle n'agit que tant que la chaîne avance. C'est une raison de plus de ne pas tirer le comité au sort tant que tous les validateurs peuvent siéger.

Reporté aux chapitres 4 et 10.

### 9. Le proposeur peut influencer la graine du tirage

Le tirage du comité utilisait comme graine le hash du dernier bloc de l'époque précédente. Le validateur qui propose ce bloc en choisit le contenu : il peut essayer plusieurs versions et garder celle dont le tirage l'avantage.

À cette date, cela ne changeait rien, puisque tous les candidats siègent. Mais avant d'activer le tirage du comité ou la répartition entre shards, la graine devait venir d'une valeur que personne ne peut choisir, par exemple une fonction aléatoire vérifiable (VRF).

Reporté aux chapitres 4 et 10. Proposition du 13 décembre 2026 : une graine faite des valeurs révélées par les tickets (oignons de hachage, règle POLW2), sans hash de bloc (chapitre 10) ; en service sur le mainnet depuis le bloc 523 801.

## 16. Shards : conception proposée

Proposition du 1er décembre 2026 : une chaîne de coordination, et des shards dont les voix sont réparties au sort et changent chaque jour. Elle suit le schéma habituel des blockchains à shards, et reste à simuler, tester et auditer avant toute construction.

### Qui fait quoi

| Élément | Ce qu'il tient | Qui le valide |
| --- | --- | --- |
| Chaîne de coordination | les dépôts et les candidatures des validateurs, le tirage, la répartition des voix entre les shards, l'en-tête de chaque bloc final de chaque shard, les comptes de chaque shard, la gouvernance | le comité du chapitre 4 |
| Shard | les comptes des adresses qui lui reviennent, leurs transactions, les tickets de leurs mineurs légers | les validateurs dont des voix lui sont attribuées |
| Relais | le transport des reçus et de leurs preuves d'un shard à l'autre | n'importe quel nœud : un relais ne peut rien falsifier |

### Les règles

1. **Répartition.** Toutes les voix des validateurs sont réparties au sort entre les shards, à parts égales. Un gros validateur a des voix dans plusieurs shards et les suit tous. Personne ne choisit son shard.
2. **Rotation.** Chaque jour (24 époques), un tiers des voix de chaque shard change de shard, au sort. Un validateur dispose d'une époque pour se synchroniser avant de voter dans son nouveau shard.
3. **Taille.** Un shard n'existe que s'il compte au moins 201 voix. Le réseau n'ouvre donc un shard de plus que lorsqu'il a assez de validateurs : 402 voix pour deux shards, 804 pour quatre.
4. **Graine.** La répartition utilise une graine que personne ne peut choisir (chapitre 10).
5. **Comptes des shards.** La chaîne de coordination additionne ce que chaque shard a reçu, émis et envoyé, et refuse un bloc qui ferait sortir plus de REGAM que le shard n'en détient. Un comité de shard corrompu ne peut donc pas créer de monnaie pour les autres : les dégâts restent limités aux REGAM de son shard.
6. **Frais.** Un transfert entre deux shards paie deux fois les frais de base : une part pour le shard de départ, une part portée par le reçu pour le shard d'arrivée.
7. **Nombre de shards.** Il double à chaque fois (1, 2, 4, 8…) : chaque shard se coupe en deux, sans déplacer les comptes des autres shards. Le passage se décide par un vote de niveau « critique » (chapitre 13) et s'applique à un début d'époque, une fois crédités tous les reçus en route.

### Un transfert entre deux shards

1. Le shard de départ débite le compte et inscrit un reçu numéroté dans son bloc.
2. Ce bloc devient final. Son en-tête, qui contient la racine des reçus, est inscrit dans la chaîne de coordination.
3. Un relais apporte le reçu et sa preuve au shard d'arrivée.
4. Le shard d'arrivée vérifie la preuve contre l'en-tête inscrit, puis crédite le compte. Les reçus sont crédités une seule fois, dans l'ordre de leur numéro.

Délai visé : trois blocs, soit environ 6 secondes. Les étapes 1, 3 et 4 existent déjà dans le code et le simulateur ; l'étape 2 y est tenue par un objet partagé, pas par une vraie chaîne.

### Sécurité d'un shard

Le comité d'un shard vient toujours d'un tirage. Sa sécurité se lit donc dans le tableau du chapitre 11 : avec 201 voix, un shard résiste à un attaquant qui détient jusqu'à 20 % de tous les dépôts, pas à 25 %. Pour résister à 25 %, il faudrait environ 500 voix par shard, donc beaucoup plus de validateurs. Un réseau à plusieurs shards est moins sûr qu'une seule chaîne où tous les validateurs siègent : c'est le prix du débit.

### Ce que cette proposition ne règle pas encore

- la synchronisation rapide d'un validateur qui change de shard ;
- la preuve qu'un bloc de shard est faux, pour punir un comité de shard corrompu ;
- la reprise d'un shard bloqué (chapitre 10) ;
- les chiffres eux-mêmes (201 voix, rotation d'un tiers par jour, délai de 6 secondes) : ils viennent d'un raisonnement, pas d'une mesure.

## 17. Résistance aux ordinateurs quantiques (v0.4)

Décision du 5 décembre 2026 : REGAM devient post-quantique avant le mainnet. Changer d'algorithme après le lancement est très difficile ; c'est le problème que Bitcoin et Ethereum devront résoudre avec des milliards en jeu. REGAM le règle pendant qu'il est encore temps.

### La menace

Un ordinateur quantique assez puissant, avec l'algorithme de Shor, retrouverait une clé privée à partir de la clé publique pour toutes les courbes elliptiques (ECDSA, Ed25519, X25519) et pour RSA. Avec l'algorithme de Grover, il ne fait que diviser par deux la sécurité des fonctions de hachage. Un attaquant peut aussi enregistrer aujourd'hui le trafic chiffré pour le déchiffrer plus tard (« harvest now, decrypt later »).

### Ce que REGAM utilise (code v0.9)

| Usage | Avant (v0.8) | Maintenant (v0.9) | Pourquoi |
| --- | --- | --- | --- |
| Signer les transactions | Ed25519 | ML-DSA-65 (NIST FIPS 204, catégorie de sécurité 3) | standard finalisé, rapide à vérifier, fondé sur les réseaux euclidiens, sans courbe elliptique |
| Votes et propositions du comité | Ed25519 | ML-DSA-65 | un attaquant quantique ne peut pas voter à la place d'un validateur |
| Chiffrement entre nœuds | X25519 seul | X25519 + ML-KEM-768 (NIST FIPS 203), motif Noise « XXhfs » | le trafic enregistré reste secret ; si ML-KEM tombait un jour, X25519 protège encore |
| Identité des nœuds sur le réseau | X25519 seul | X25519, plus une preuve ML-DSA-65 signée dans la poignée de main (version 0.9.5) | se faire passer pour un nœud demande de casser les deux, **à deux conditions** : le nœud exige la preuve (réglage `pinned` ou `required`) et l'empreinte du pair a été vérifiée d'après sa fiche signée. Sans elles, rien de plus qu'avant |
| Hachage (blocs, Merkle, adresses) | BLAKE2b-256 | inchangé | 128 bits de sécurité même face à Grover |
| Chiffrement des données | ChaCha20-Poly1305 | inchangé | clé de 256 bits, résistante au quantique |
| Adresses | 20 octets | 32 octets | une recherche quantique d'antécédent reste hors de portée (2¹²⁸ essais) |

Les implémentations viennent de la bibliothèque `cryptography` (version 48 ou plus, adossée à OpenSSL). Rien n'est inventé dans le code de REGAM.

### Agilité cryptographique

Chaque clé publique commence par un octet qui désigne son algorithme (aujourd'hui 0x01 = ML-DSA-65). Un nouvel algorithme reçoit un nouvel octet : les transactions, les votes et les blocs gardent leur forme, et le changement passe par un vote de gouvernance (chapitre 13), sans bifurcation destructrice. Les candidats suivis :

- **FN-DSA (Falcon, futur FIPS 206)** : signatures environ 5 fois plus petites. Il n'est pas encore finalisé par le NIST ; il ne sera proposé qu'après sa publication définitive.
- **SLH-DSA (FIPS 205)** : sécurité fondée uniquement sur le hachage, la plus prudente, mais signatures de 8 à 17 Ko. Option pour les clés les plus sensibles (trésorerie de la DAO, clés de genèse).

### Le prix : la taille

| | Ed25519 (v0.8) | ML-DSA-65 (v0.9) |
| --- | --- | --- |
| Clé publique | 32 octets | 1 953 octets |
| Signature | 64 octets | 3 309 octets |
| Transaction de transfert | ≈ 150 octets | ≈ 5 330 octets |
| Commit d'un bloc, 201 voix | ≈ 28 Ko | ≈ 680 Ko |

Conséquences dans le code v0.9 :

- un bloc contient au plus **1 000 transactions** (5 000 avant), soit environ 5,3 Mo et 500 transactions par seconde **par shard**. Le calcul n'est pas le goulot (environ 10 000 transactions par seconde vérifiées par nœud sur 2 cœurs) : c'est la bande passante entre validateurs ;
- la file d'attente d'un nœud est ramenée à 20 000 transactions (environ 100 Mo de mémoire).

L'objectif de 1 000+ transactions par seconde du chapitre 1 passe donc par les shards (chapitre 16), ou par l'amélioration ci-dessous.

### Ce qui reste à faire

- **Clé publique une seule fois par compte.** Aujourd'hui, chaque transaction transporte la clé publique de l'expéditeur (1 953 octets). La chaîne pourrait la garder dans l'état après la première transaction, ce qui réduirait les transactions suivantes d'environ 36 %.
- **Clés réseau des nœuds.** Jusqu'à la version 0.9.3, un nœud prouvait son identité avec sa seule clé X25519 : un attaquant quantique aurait pu un jour se faire passer pour lui pendant une connexion en direct, sans pouvoir lire le trafic passé ni falsifier un bloc, un vote ou une transaction, tous signés en ML-DSA-65. Depuis la version 0.9.5, chaque nœud prouve en plus une clé ML-DSA-65, par une signature liée à la poignée de main en cours (`docs/AUTHENTIFICATION-PQ.md`). **Ce que cette preuve garantit dépend du réglage du nœud et de la vérification initiale des identités.** Avec le réglage par défaut (`learn`), un nœud accepte encore un pair qui ne présente que sa clé X25519 : la preuve est échangée et vérifiée, mais elle n'ajoute aucune protection, puisqu'un attaquant peut s'en passer. Elle protège quand deux conditions sont réunies : le nœud exige la preuve des nœuds qu'il connaît (`pinned`), et l'empreinte de chaque pair a été vérifiée d'après sa fiche, signée par la clé de validateur que la chaîne connaît déjà. Une empreinte seulement apprise à la première connexion repose sur la confiance accordée ce jour-là. Sur le mainnet, rien de cela n'est en place : les validateurs ne sont pas à jour, aucune empreinte n'est vérifiée. Cette preuve n'a fait l'objet ni d'une analyse formelle ni d'un audit externe ; ses essais ont eu lieu sur une seule machine.
- **Audit.** Ces algorithmes sont plus jeunes que les courbes elliptiques. Aucune sécurité n'est garantie pour toujours : c'est la raison de l'agilité cryptographique ci-dessus, et l'audit externe de la phase 4 doit couvrir cette partie.

## 18. Jetons natifs et pièces uniques (v0.5)

Décision du 9 décembre 2026, règles confirmées le 10 : REGAM porte des **jetons** (fongibles) et des **pièces uniques** (NFT) comme règles natives de la chaîne, sans contrat. Créer un jeton sur Ethereum ou BSC demande de déployer un programme ; sur REGAM, c'est une transaction, comme un transfert. C'est plus simple, moins cher, et il n'y a pas de code à auditer pour chaque jeton : les règles sont celles de la chaîne, les mêmes pour tous.

| Règle | Décision |
| --- | --- |
| Création | ouverte à tous, sans autorisation ; **0,1 RGC détruits** par jeton ou par collection, en plus des frais du bloc (montant modifiable plus tard à partir d'un bloc choisi) |
| Quantité d'un jeton | fixe par défaut ; « ouverte » seulement si le créateur le demande à la création ; un jeton ouvert peut être fermé, définitivement |
| Émission | le créateur seul, et seulement sur un jeton ouvert |
| Destruction | tout détenteur peut détruire ce qu'il détient ; la quantité totale baisse |
| Pièces uniques | une collection (symbole, nom) ; le créateur ajoute des pièces numérotées 1, 2, 3…, désigne leur propriétaire, et peut fermer la collection pour toujours |
| Contenu d'une pièce | fixé à la création, jamais modifiable ; une pièce donnée ne se reprend pas |
| Destruction d'une pièce | par son propriétaire seulement ; son numéro n'est jamais redonné |

Les soldes de jetons et les propriétaires de pièces vivent dans l'état de la chaîne, sous la même racine de Merkle que les comptes : un validateur qui tricherait sur un jeton changerait la racine d'état et serait rejeté comme pour un faux solde en RGC.

**Activation.** Règle `TOKENS` du code (0.9.1), à hauteur d'activation : sur le mainnet, **bloc 300 601** (premier bloc de l'époque 167) ; sur un nouveau réseau, dès le premier bloc. Avant ce bloc, ces transactions sont refusées ; après, elles sont valides, sans bifurcation ni nouvelle genèse. Les quatre validateurs d'alors et la passerelle publique sont passés à cette version le 11 décembre ; le mainnet compte cinq validateurs depuis le 13 décembre.

Détails dans `docs/JETONS.md`.

## 19. REGAM Smart Virtual Machine (RSVM) (v0.5)

Décision du 11 décembre 2026 : REGAM se dote de sa propre machine à contrats, la **REGAM Smart Virtual Machine**. Bitcoin n'a pas de programmes ; Ethereum a introduit l'EVM, que BNB Chain et d'autres ont copiée. La RSVM reprend ce que l'EVM a de bon (une machine à pile de 256 bits, un compteur de gas, un stockage par contrat, des instructions connues des outils existants) et change ce qui doit l'être pour REGAM.

### Ce qui est propre à REGAM

| Point | Choix | Pourquoi |
| --- | --- | --- |
| Signatures | instruction `PQVERIFY` : vérification ML-DSA-65 dans un contrat | un multisignature ou un séquestre post-quantique, sans courbe elliptique |
| Hachage | `HASH` = BLAKE2b-256, celui de toute la chaîne | une seule fonction partout |
| Jetons natifs | `TOKENBAL`, `TOKENSEND` : un contrat lit et déplace les jetons du chapitre 18 | pas de « jeton de contrat » parallèle : un seul type de jeton sur la chaîne |
| Réentrance | interdite par construction : un contrat déjà en cours d'appel ne peut pas être rappelé | la classe de failles qui a vidé The DAO n'existe pas |
| Surface | pas de création de contrat par un contrat, pas d'appel délégué, pas d'arithmétique signée en v0 | moins de code, moins de surprises ; ajouté seulement sur besoin réel |
| Code déployable | 24 576 octets au plus, 9 013 en pratique dans une transaction v0 | plafonds de gas de la version Python |
| Échec | une transaction qui échoue est quand même incluse et payée, l'état n'est pas touché | personne ne fait travailler les validateurs gratuitement |

### Gas et frais

Les frais fixes de REGAM ne changent pas. Un contrat y ajoute le gas qu'il consomme, à **1 nano-RGC le gas** : un appel ordinaire coûte quelques centièmes de centime. Le gas non utilisé n'est pas facturé ; la même part des frais est détruite que pour toute transaction. Plafonds de la v0 : 2 millions de gas par transaction, 8 millions par bloc, mesurés pour que la référence Python exécute un bloc plein en moins d'un tiers du temps de bloc.

Le barème des prix est **numéroté** (barème n° 1). Un réseau qui a enregistré des contrats ne peut plus changer un prix sur place, son historique cesserait de se rejouer ; tout changement sera un nouveau numéro, sous une règle à hauteur d'activation. Le barème n° 1 a été fixé le 12 décembre 2026 après mesure : les instructions bon marché coûtent huit fois leur prix EVM, parce que l'EVM suppose un interpréteur cinquante à cent fois plus rapide que Python. La version Rust pourra baisser ce facteur, par une règle.

### Ce qui est fait (29 décembre 2026)

- La machine, l'hôte à journal (un appel qui échoue ne laisse aucune trace), les contrats comme transactions, un assembleur, l'API et la ligne de commande : version 0 en Python, l'implémentation de référence.
- Deux relectures indépendantes par un second modèle d'IA, dix constats chacune, tous vérifiés dans le code et corrigés ; des vecteurs de référence figés (programmes → sorties, gas, reçus, racine d'état) qui serviront d'oracle à la version Rust.
- Un testnet privé de quatre validateurs sur un serveur, contrats actifs, où le compteur et le coffre d'exemple tournent ; une mesure de charge (12 décembre 2026) : un bloc plein de contrats s'exécute en 199 à 331 ms selon le nœud, les quatre nœuds produisant la même racine de reçus. Depuis le 13 décembre : la racine des reçus dans l'en-tête de bloc (v0.1), REGAM Script (v0.2) et les jetons natifs joints à un appel (règle `CALL_TOKENS`).

### La hauteur sur le mainnet, et ce qui n'est pas fait

Décision d'Aziz Mernissi du 19 décembre 2026 : sur le mainnet, la RSVM s'active au **bloc 1 247 401** (premier bloc de l'époque 693, vers le 5 janvier 2027), avec les règles `CONTRACTS`, `CONTRACT_RECEIPTS` et `CALL_TOKENS` (version 0.9.3.2, `docs/CONTRATS-MAINNET.md`). Avant ce bloc, les contrats y sont refusés. Les pièces uniques dans les contrats (règle `CONTRACT_NFTS`) n'ont pas de hauteur sur le mainnet. Ce document posait cinq conditions avant une hauteur ; voici où en est chacune :

1. **v0.1**, la racine des reçus écrite dans l'en-tête de bloc : **faite** (13 décembre 2026) ;
2. **v0.2**, un langage simple (REGAM Script) compilé vers la machine, avec vérification des types : **faite** (13 décembre 2026) ;
3. **testnet public** de plusieurs mois, avec une campagne de recherche de failles : **non remplie**. Les contrats tournent depuis le 12 décembre 2026 sur un réseau de test tenu par l'équipe, soit quelques semaines ;
4. **rejeu de l'historique réel du mainnet** sur la version candidate : **fait** le 19 décembre 2026 sur une copie du mainnet ;
5. **relecture complète du code** de la machine et décision écrite de l'auteur, avec la hauteur, publiée à l'avance : **remplie en partie**. La décision est publiée et la version 0.9.3.2 a été relue par un second modèle d'IA, mais aucun audit externe n'a eu lieu.

Un contrat ne se corrige pas une fois déployé, et une machine qui diverge d'un nœud à l'autre casse le consensus. Tant que les conditions 3 et 5 ne sont pas remplies, un contrat sur le mainnet est à considérer comme expérimental : il ne faut y mettre que ce qu'on accepte de perdre.

Spécification complète dans `docs/RSVM.md`.
