# REGAM — White Paper v0.3

Brouillon du 1er décembre 2026 · Projet REGAM Blockchain

Auteur : Aziz Mernissi

REGAM est une blockchain indépendante de couche 1, avec sa propre monnaie, le REGAM Coin (RGC), plafonnée à 1 000 000 000 d'unités. Elle garde les idées de Bitcoin (un registre public inaltérable, une monnaie distribuée par minage) mais remplace la course à la puissance de calcul par un minage léger, un comité de validateurs qui finalise un bloc toutes les 2 secondes, et des frais fixes quasi nuls. Les chiffres de ce document sont des objectifs de conception, à valider par des tests.

## 1. Résumé

REGAM vise une chaîne rapide, peu énergivore et peu chère, qui ne dépend d'aucune autre blockchain (ni BSC, ni Ethereum) ni d'un hébergeur particulier. Un VPS ne sert qu'à tester, comme n'importe quel ordinateur qui fait tourner un nœud.

| Paramètre | Valeur visée |
| --- | --- |
| Monnaie | REGAM Coin (RGC), 9 décimales |
| Supply total | 1 000 000 000 RGC, plafond fixé dans le code |
| Consensus | Comité de validateurs BFT + minage léger (PoLW) |
| Temps de bloc | 2 secondes |
| Finalité | 2 à 4 secondes, sans réorganisation |
| Débit visé | 1 000+ transactions/s sur le testnet v1 |
| Frais | 0,0001 RGC fixes, plafonnés en cas de congestion |
| Signatures | Ed25519 |
| Modèle | Comptes (et non UTXO) |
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
| Supply | 21 millions de BTC | 1 milliard de RGC |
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

Le testnet tourne avec un seul shard ; le code est prêt pour plusieurs. Un shard est une chaîne à part entière, avec son comité ; plusieurs shards qui partagent la même monnaie traitent leurs transactions en même temps.

- Le shard d'un compte est décidé par son adresse.
- Chaque bloc et chaque vote portent le numéro de leur shard.
- Un transfert entre deux shards est débité au départ, puis crédité à l'arrivée sur présentation d'un reçu numéroté et de la preuve qu'il figure dans un bloc final.
- La récompense de bloc est divisée par le nombre de shards, pour garder le calendrier d'émission du chapitre 6.

Un simulateur local fait tourner plusieurs shards ensemble sur une seule machine. La chaîne de coordination, la répartition des validateurs entre shards et la sécurité de chaque shard ne sont pas encore conçues (chapitre 10) : aucun vrai shard ne sera construit avant.

## 4. Consensus et minage léger

Bitcoin fait deux choses en même temps : distribuer la monnaie et décider quel bloc est valide. REGAM sépare les deux. Un comité de validateurs finalise les blocs, et le minage léger sert à distribuer la monnaie et à choisir qui peut entrer dans le comité.

### Le comité BFT

- Une époque dure 1 800 blocs, soit 1 heure.
- Un comité de 21 à 101 validateurs est tiré au sort parmi les porteurs de ticket qui se sont déclarés candidats, pondéré par leur dépôt bloqué. Seules les identités qui font tourner un nœud validateur se déclarent candidates : un mineur léger sans nœud ne siège pas, et garde sa part égale du pool de tickets.
- À chaque bloc, un proposeur propose et le comité vote en deux tours. Le bloc est final avec plus de 2/3 des votes (15 voix sur 21), donc sans fourche.
- Le réseau tolère moins de 1/3 de validateurs en panne ou malhonnêtes (6 sur 21). Dès que 1/3 des sièges ne votent plus, la chaîne s'arrête plutôt que de se diviser.

### Le minage léger (Proof of Light Work, PoLW)

1. **Dépôt** : bloquer au moins 1 000 RGC (paramètre à ajuster), rendus 21 jours après la sortie.
2. **Travail** : résoudre un puzzle à mémoire intensive (type Argon2id, 256 Mo), à difficulté fixe : environ 10 secondes sur un PC ordinaire.
3. **Ticket** : un seul ticket par identité et par époque. Plus de matériel ne donne pas plus de tickets, donc pas de course aux ASIC.
4. **Récompense** : une part égale du pool de l'époque pour chaque ticket valide.

La difficulté ne monte pas quand le réseau grandit : c'est ce qui garde la consommation basse.

Limite constatée sur le testnet : avec ce type de puzzle, vérifier un ticket demande de refaire un essai complet, soit environ 0,8 seconde et 256 Mo. Pour 100 000 tickets par époque, chaque validateur y consacrerait environ 22 cœurs de processeur en permanence. Le testnet utilise donc un puzzle plus léger (scrypt, 16 Mo : 2 à 6 secondes à résoudre, environ 45 millisecondes à vérifier) et accepte au plus 8 tickets par bloc, soit 14 400 par époque. Le choix définitif reste ouvert (chapitre 10).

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

Même en comptant les nœuds, REGAM consommerait environ 10 000 fois moins que Bitcoin. Ces chiffres sont des estimations à confirmer par mesure sur le testnet. Celui de 100 000 identités suppose un puzzle rapide à vérifier : avec son plafond actuel, le testnet accepte 14 400 tickets par époque.

## 5. Comptes, transactions et blocs

REGAM utilise un modèle à comptes : chaque adresse a un solde et un compteur. C'est plus simple et plus rapide que les UTXO de Bitcoin. L'adresse est le hash de la clé publique Ed25519.

### Transaction

| Champ | Rôle |
| --- | --- |
| chain\_id | identifie le réseau, empêche de rejouer la transaction sur une autre chaîne |
| from, to | adresses |
| amount | montant, en unités de 10⁻⁹ RGC |
| fee | frais fixes |
| nonce | compteur du compte, empêche le rejeu |
| payload\_type | public ou hidden (chapitre 8) |
| payload | contenu, en clair ou chiffré |
| signature | Ed25519, produite par le wallet |

### Bloc

| Champ | Rôle |
| --- | --- |
| index, timestamp | position et date |
| previous\_hash | lien avec le bloc précédent |
| tx\_root | racine de Merkle des transactions |
| state\_root | état des comptes après le bloc |
| proposer | validateur qui a proposé le bloc |
| commit | signatures de plus de 2/3 du comité |
| ticket\_root | racine des tickets de minage de l'époque |

Le champ nonce de Bitcoin disparaît : il servait à la course de calcul.

Pour la vitesse, les transactions qui touchent des comptes différents s'exécutent en parallèle, et les signatures sont vérifiées par lots. Un nœud léger n'a besoin que des signatures du comité pour vérifier un bloc.

## 6. La monnaie RGC

Le supply total est de 1 000 000 000 RGC, fixé dans le code du bloc genesis : aucune fonction ne permet d'en créer davantage. Avec 9 décimales, le total tient dans un entier 64 bits. La répartition ci-dessous est une proposition à ajuster.

### Répartition

| Part | % | RGC | Règle |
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

Après 10 ans, 581,25 millions de RGC sont émis, soit 96,9 % de la réserve de minage ; la série complète tend vers 600 millions sans les dépasser. Chaque récompense de bloc est partagée : 50 % pour le proposeur et le comité, 50 % pour le pool des tickets (le revenu des mineurs légers).

### Frais

- Frais de base fixes : 0,0001 RGC par transfert, avec une surtaxe de congestion plafonnée à ×10.
- Jusqu'à l'année 10, 50 % des frais sont brûlés et 50 % vont aux validateurs ; à partir de l'année 10, tous les frais vont aux validateurs, pour compenser la baisse des récompenses sans toucher au plafond de 1 milliard. Le supply de 1 milliard est donc un plafond qui peut baisser.
- Des frais strictement nuls ne sont pas viables : sans coût, un attaquant remplit les blocs de transactions inutiles. Des frais minuscules et fixes bloquent le spam sans pénaliser les vrais utilisateurs.

## 7. Sécurité

Aucune blockchain n'est « sans faille ». REGAM vise la résistance en profondeur : plusieurs défenses indépendantes, pour qu'une seule défaillance (une clé, un nœud, un bug) ne suffise pas à casser le réseau.

| Menace | Défense prévue |
| --- | --- |
| Contrôle du comité (1/3 des sièges ou plus bloque, plus de 2/3 falsifie) | tirage au sort par époque, dépôts bloqués et confisqués en cas de double vote |
| Fausses identités (Sybil) | dépôt minimum, puzzle par identité, un seul ticket par époque |
| Double dépense | finalité immédiate à plus de 2/3 des votes, nonce de compte |
| Rejeu de transaction | chain\_id et nonce dans chaque transaction |
| Spam | frais fixes, limite par compte, taille de bloc plafonnée |
| Isolement d'un nœud (attaque d'éclipse) | plusieurs nœuds seed, connexions sortantes variées, pairs authentifiés |
| DDoS sur les validateurs | proposeur révélé seulement au moment du bloc, nœuds sentinelles |
| Réécriture de l'ancien historique (long-range) | points de contrôle signés, délai de retrait des dépôts |
| Vol de clé privée | clé jamais dans la chaîne, wallet séparé, multi-signature, rotation de clé |
| Bug de code | audit externe, tests de fuzzing, spécification formelle du consensus, bug bounty, testnet avant mainnet |
| Ordinateurs quantiques | adresses = hash de la clé publique, signature remplaçable par un schéma post-quantique via mise à jour |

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

Les shards (chapitre 3) ne figurent dans aucune phase : le code y est préparé et un simulateur local existe, mais leur place dans cette feuille de route reste à fixer (chapitre 10).

## 10. Limites et questions ouvertes

Ces points sont les plus importants du document : ils disent ce que ce brouillon ne prouve pas encore.

- **Sécurité sans énergie.** La sécurité de Bitcoin vient de l'énergie dépensée. Celle de REGAM viendrait du capital bloqué et du comité. C'est un autre modèle de confiance, pas une version gratuite du même : il doit être simulé et audité.
- **Résistance aux fausses identités.** Le puzzle léger seul ne l'assure pas. Elle repose sur le dépôt minimum, dont le montant se règle par simulation.
- **Décentralisation au départ.** Au début, il y aura peu de validateurs et ils seront connus. Le réseau ne devient décentralisé que quand des tiers font tourner leurs propres nœuds.
- **Vitesse réelle.** Un bloc de 2 secondes dépend de la latence entre validateurs répartis sur plusieurs continents. Le débit annoncé est un objectif, pas une mesure.
- **Aucune garantie de zéro faille.** On réduit le risque par audit, tests et bug bounty, sans pouvoir l'annuler.
- **Cadre juridique.** Créer, distribuer ou vendre un token peut être réglementé selon les pays. Un réseau décentralisé n'exonère pas ses fondateurs (chapitre 12). Un avocat spécialisé doit valider ce point avant toute vente publique ou cotation.
- **Nom du ticker.** Vérifié le 13 novembre 2026 : « RGC » est déjà utilisé par d'autres projets, dont Ringcold et RGCoin (sources en fin de chapitre 11). Le testnet utilise encore « RGC ». Avant tout lancement public ou toute cotation, il faut décider : garder « RGC » en connaissance de cause, ou choisir un autre ticker et le vérifier de la même façon.
- **Coût de vérification des tickets.** Avec un puzzle à mémoire intensive, vérifier un ticket coûte autant qu'un essai du mineur (chapitre 4). Il faut choisir : une preuve coûteuse à produire mais rapide à vérifier, ou un plafond de tickets par époque. Le nombre d'identités que le réseau peut accueillir en dépend.
- **Taille minimale du comité.** Avec 21 sièges, un attaquant qui détient 20 % des mises bloque environ une époque sur dix (chapitre 11). Le minimum de 21 sièges du chapitre 4 est à revoir.
- **Sièges muets.** Un membre du comité qui ne vote pas n'est pas pénalisé aujourd'hui : il garde son siège jusqu'au tirage suivant. La pénalité reste à définir.
- **Shards.** Le code est préparé pour plusieurs shards (chapitre 3), mais leur conception n'est pas terminée. Il reste à décrire la chaîne de coordination, qui indique à chaque shard quels blocs des autres sont finals ; le tirage qui répartit les validateurs entre les shards ; la sécurité de chaque shard, dont le comité est plus petit et donc moins cher à corrompre ; le transport des reçus ; le partage des frais avec le shard d'arrivée ; le passage d'un seul shard à plusieurs sur une chaîne en marche ; et leur place dans la feuille de route.

## 11. Correspondance avec le papier de Nakamoto

Ce tableau suit les sections du [white paper de Bitcoin](https://bitcoin.org/bitcoin.pdf), comparées le 13 novembre 2026 avec la version publiée sur bitcoin.org. Il montre où REGAM garde l'idée de Nakamoto, où il la change, et ce que la comparaison oblige à ajouter.

| Section de Nakamoto | Idée de Bitcoin | Équivalent dans REGAM |
| --- | --- | --- |
| 1. Introduction | remplacer la confiance par la cryptographie | même principe, avec des objectifs de vitesse, d'énergie et de frais |
| 2. Transactions | chaîne de signatures numériques | comptes, nonce et signatures Ed25519 |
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

**1. Seuil d'honnêteté plus strict.** Le papier de Nakamoto tient tant que les mineurs honnêtes ont plus de la moitié de la puissance de calcul. Un comité BFT demande plus des 2/3 d'honnêtes pour ne pas se bloquer. Comme le comité est tiré au sort, sa taille compte : il se bloque avec 7 sièges malhonnêtes sur 21, 17 sur 51 ou 34 sur 101. Probabilité de blocage d'une époque (1 heure), selon la part de mises malhonnêtes (calcul binomial, approximation) :

| Part malhonnête | Comité de 21 | Comité de 51 | Comité de 101 |
| --- | --- | --- | --- |
| 10 % | 0,33 % | 0,0005 % | moins de 0,0001 % |
| 20 % | 10,9 % | 1,8 % | 0,09 % |
| 25 % | 25,6 % | 11,5 % | 3,2 % |
| 30 % | 44,9 % | 35,1 % | 24,1 % |

La falsification d'un bloc (plus de 2/3 du comité malhonnête) reste sous 0,02 % même à 30 % de mises malhonnêtes. Conclusion : REGAM est sûr tant que les mises malhonnêtes restent nettement sous 1/3. À 30 %, aucune taille de comité ne protège du blocage, et un comité de 21 se bloque déjà environ une époque sur dix à 20 %.

**2. Nœud léger trop lourd.** Chez Nakamoto (section 8), un nœud léger garde les en-têtes, environ 4,2 Mo par an. Si un nœud léger REGAM vérifiait les signatures du comité à chaque bloc, il devrait lire de 17 à 72 Go par an selon la taille du comité. Solution proposée : un point de contrôle par époque, où le comité sortant signe le comité suivant, soit de 14 à 66 Mo par an.

**3. Stockage des nœuds complets.** À 1 000 transactions par seconde en continu, avec 250 octets par transaction (hypothèse), l'historique grandirait d'environ 7,9 To par an, contre 0,8 To à 100 transactions par seconde. L'élagage de l'état (section 7 de Nakamoto) devient indispensable : seuls les nœuds d'archive gardent tout.

**4. Réseau moins tolérant aux retards.** Chez Nakamoto, un nœud qui rate un message récupère les blocs manquants plus tard. Un comité BFT doit recevoir les votes à temps, sinon la chaîne s'arrête. Les délais d'attente doivent être réglés par des tests entre plusieurs pays.

**5. Incitations.** Nakamoto prévoit que les frais prennent le relais quand l'émission s'arrête. REGAM suit la même idée à partir de l'année 10, et ajoute la confiscation des dépôts en cas de triche.

Sources : [Bitcoin: A Peer-to-Peer Electronic Cash System (bitcoin.org)](https://bitcoin.org/bitcoin.pdf) · [Ringcold (CoinPaprika)](https://coinpaprika.com/coin/rgc-ringcold/) · [RGCoin (CoinRanking)](https://coinranking.com/coin/NkNUeNQN6JazV+rgcoin-rgc/historical-data?unit=weeks)

## 12. Responsabilité des détenteurs et conversion

Le RGC n'est émis ni garanti par une autorité, mais chaque personne qui le détient reste soumise aux lois de son pays.

- Chaque détenteur est responsable de ses impôts et de ses déclarations dans le pays où il réside et dans celui où il convertit ses RGC.
- La conversion vers d'autres crypto-monnaies (USDT, BTC, ETH, BNB, SOL, TRX) ou vers des monnaies d'État (dollar, euro, livre sterling, couronne suédoise, dirham marocain, riyal saoudien, dirham des Émirats, etc.) passe par des plateformes tierces, qui appliquent leurs propres règles : identification des clients, lutte contre le blanchiment, limites par pays.
- Le projet REGAM n'exploite aucune plateforme d'échange. Il ne garantit ni la convertibilité, ni un prix, ni une liquidité. Au lancement, il n'existe aucun marché pour le RGC.
- Pour que la conversion soit possible, il faudra des ponts vers d'autres chaînes ou des cotations sur des plateformes. Les ponts entre chaînes ont été l'une des cibles d'attaques les plus coûteuses de la crypto : ils exigent un audit dédié.
- Un réseau décentralisé n'exonère pas pour autant les personnes qui le créent et le promeuvent : un tribunal américain a jugé en 2023 qu'une DAO pouvait être poursuivie comme une personne ([source](https://blockchain.bakermckenzie.com/2023/06/13/court-holds-dao-may-be-sued-as-person-and-orders-the-shutdown-of-ooki-dao-website/)).
- Ce document ne constitue ni un conseil financier, ni une offre d'investissement, ni une promesse de gain.

### Engagements de l'équipe fondatrice

- L'équipe fondatrice déclare ses revenus, y compris ceux perçus en RGC, et paie ses impôts dans son pays de résidence (pour le fondateur : le Maroc), selon les règles en vigueur à ce moment-là.
- Elle suit l'évolution des lois sur les crypto-actifs dans son pays. Au Maroc, la détention et l'échange de crypto-monnaies sont interdits depuis 2017 et un projet de loi (n° 42.25) est en cours d'examen : il n'est pas encore en vigueur.
- Aucune vente de RGC, aucune levée de fonds et aucune demande de cotation n'a lieu avant un avis écrit d'un avocat compétent.
- Les prestataires qui touchent au RGC (plateformes d'échange, ponts vers d'autres chaînes) sont choisis parmi ceux qui sont agréés dans leur pays.
- La légitimité du RGC ne vient pas d'une certification par un État, qui n'existe pas pour une monnaie : elle vient d'agréments obtenus par les prestataires, d'audits de sécurité indépendants et d'une gouvernance transparente.

## 13. Gouvernance

Peu de règles sont gravées pour toujours ; le reste se modifie par un vote avec un délai. Le fondateur n'a aucun pouvoir permanent : ses pouvoirs particuliers disparaissent à une date fixée dans le code.

### Quatre niveaux de décision

| Niveau | Exemples | Qui décide | Seuil | Délai |
| --- | --- | --- | --- | --- |
| Gravé | plafond de 1 milliard de RGC, règle ÷2 tous les 2 ans, finalité à plus de 2/3, clé privée jamais dans la chaîne | personne : le changer revient à créer une nouvelle chaîne | sans objet | sans objet |
| Critique | taille du comité, dépôt minimum, plafond de sièges par groupe, montant des frais fixes, part brûlée | les détenteurs de dépôts bloqués, vote pondéré par le dépôt | quorum 30 %, approbation 2/3 | 14 jours entre le vote et l'application, à un début d'époque |
| Courant | dépenses du fonds écosystème, réglages techniques (délais réseau) | vote des détenteurs + multisignature 3 sur 5 pour les paiements | quorum 20 %, majorité simple | 7 jours |
| Urgence | faille de sécurité | comité de validateurs | 80 % | 48 heures ; le correctif est public et expire après 30 jours s'il n'est pas confirmé par un vote |

### Les trois phases du pouvoir

1. **Phase fondatrice** (testnet, jusqu'au lancement) : l'équipe peut tout modifier, et chaque changement est documenté publiquement.
2. **Transition** (au plus 24 mois après le genesis) : une multisignature 3 sur 5, avec des membres connus dont des indépendants, peut seulement proposer ; c'est le vote qui valide.
3. **DAO** : les clés spéciales de l'équipe sont supprimées par le code à la date prévue.

### Règles contre les abus

- Les RGC encore bloqués par le calendrier de déblocage (équipe, fonds) ne votent pas.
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

### Règle ajoutée : un siège par identité

Un attaquant qui détient 25 % des mises dans seulement 5 identités ne peut pas bloquer un comité de 21 : il ne peut occuper que 5 sièges, et il en faut 7. Il faut donc qu'une identité ne puisse occuper qu'un seul siège par époque. Si l'attaquant répartit ses mises sur plus d'identités, le risque monte :

| Comité | 5 identités | 10 identités | 25 identités | 100 identités |
| --- | --- | --- | --- | --- |
| 21 | 0 % | 8,3 % | 15,9 % | 24,0 % |
| 51 | 0 % | 0 % | 0,3 % | 7,3 % |
| 101 | 0 % | 0 % | 0 % | 0,4 % |

Probabilité de blocage d'une époque quand l'attaquant détient 25 % des mises (valeurs simulées, à confirmer sur un testnet).

### Coût d'une attaque par fausses identités

Pour détenir 1/3 du poids avec 100 000 identités honnêtes, il faut 50 000 identités malveillantes.

| Dépôt minimum | Capital bloqué | Part du supply | Travail de calcul par époque |
| --- | --- | --- | --- |
| 100 RGC | 5 000 000 RGC | 0,5 % | environ 139 heures de processeur |
| 1 000 RGC | 50 000 000 RGC | 5 % | environ 139 heures de processeur |
| 10 000 RGC | 500 000 000 RGC | 50 % | environ 139 heures de processeur |

Le travail de calcul est presque gratuit pour un attaquant : la sécurité contre les fausses identités repose donc sur le dépôt bloqué, et seulement si le RGC a une vraie valeur. Un dépôt de 100 RGC est trop bas ; 1 000 RGC est un minimum de départ à réajuster selon le prix réel.

## 15. Constats du testnet (décembre 2026)

Écrire et faire tourner le testnet (versions 0.5 et 0.6 du code) a fait apparaître cinq points que la version 0.2 de ce document (13 novembre 2026) ne décrivait pas ou décrivait mal. La version 0.3 les reporte dans les chapitres concernés ; ce chapitre garde la trace de chaque constat et de ce qu'il reste à décider.

| Point | Chapitres corrigés en v0.3 | Ce qu'il reste à décider |
| --- | --- | --- |
| 1. Vérifier un ticket coûte autant que le résoudre | 4 et 10 | Choisir un puzzle bon marché à vérifier, ou garder un plafond de tickets par époque |
| 2. Un mineur sans nœud ne doit pas siéger au comité | 3, 4 et 10 | La pénalité d'un membre du comité qui ne vote pas |
| 3. Le testnet utilise encore le ticker « RGC » | 10 | Garder ce ticker ou en changer, avant tout lancement public |
| 4. Les shards n'étaient pas décrits | 3, 9 et 10 | Concevoir la coordination entre shards et la sécurité de chaque shard avant de les construire |
| 5. Un bloc est final avec plus de 2/3 des votes, pas « dès 2/3 » | 2, 4, 5, 7, 11, 13 et 14 | La taille minimale du comité |

### 1. Vérifier un ticket coûte autant que le résoudre

Le chapitre 4 prévoit un puzzle à mémoire intensive de 256 Mo, et son estimation d'énergie compte 100 000 identités par époque. Avec ce type de puzzle, un nœud qui vérifie un ticket doit refaire un essai complet : environ 0,8 seconde et 256 Mo par ticket sur la machine de test.

Un cœur de processeur vérifie donc environ 4 500 tickets par heure. Pour 100 000 tickets par époque d'une heure, chaque validateur devrait y consacrer environ 22 cœurs en permanence.

Le testnet utilise pour l'instant un puzzle plus léger : scrypt (même famille qu'Argon2id) avec 16 Mo, 2 à 6 secondes pour le résoudre, environ 45 millisecondes pour le vérifier. Il accepte 8 tickets par bloc au plus, soit 14 400 par époque.

Reporté en v0.3 aux chapitres 4 et 10. À décider : remplacer le puzzle par une preuve coûteuse à produire mais rapide à vérifier, ou garder un plafond de tickets par époque. Le chiffre de 100 000 identités du chapitre 4 dépend de ce choix.

### 2. Un mineur sans nœud ne doit pas siéger au comité

La v0.2 tirait le comité au sort parmi tous les porteurs de ticket. Or un mineur léger qui n'a pas de nœud serait tiré sans jamais voter. Dès que ces sièges muets dépassent un tiers du comité, la chaîne s'arrête : un essai local du testnet s'est arrêté pour cette raison.

Règle retenue dans le code : chaque ticket indique si son auteur est candidat au comité, et seules les identités qui font tourner un nœud validateur se déclarent candidates. Le tirage se fait parmi les candidats. Les mineurs légers gardent leur part égale du pool.

Reporté en v0.3 aux chapitres 3 et 4. Question encore ouverte (chapitre 10) : un membre du comité qui ne vote pas n'est pas pénalisé aujourd'hui ; il garde son siège jusqu'au tirage suivant.

### 3. Le testnet utilise encore le ticker « RGC »

La v0.2 notait au chapitre 10 que « RGC » est déjà utilisé par d'autres projets et qu'il fallait choisir un autre ticker. Le testnet affiche pourtant « RGC » partout : dans le code, la page d'état et la documentation. Aucune décision n'a été prise depuis.

Reporté en v0.3 au chapitre 10. À décider avant tout lancement public ou toute cotation : garder « RGC » en connaissance de cause, ou choisir un autre ticker et le vérifier comme au chapitre 10. Sur un testnet sans valeur, le changement reste simple : un paramètre du code et les textes qui citent le symbole.

### 4. Les shards n'étaient pas décrits dans ce document

La v0.2 ne parlait pas de shards, alors que le code du testnet (version 0.6) y est préparé. Un shard est une chaîne à part entière, avec son comité ; plusieurs shards qui partagent la même monnaie traitent leurs transactions en même temps.

Ce que le code contient déjà :

- le shard d'un compte est décidé par son adresse ;
- chaque bloc et chaque vote portent le numéro de leur shard ;
- un transfert entre deux shards est débité au départ, puis crédité à l'arrivée sur présentation d'un reçu numéroté et de la preuve qu'il figure dans un bloc final ;
- la récompense de bloc est divisée par le nombre de shards, pour garder le même calendrier d'émission.

Un simulateur local fait tourner plusieurs shards ensemble. Avec 4 shards et 20 % de transferts entre shards, le débit total atteint 3,5 à 4 fois celui d'un seul shard, sans RGC créé ni perdu. C'est une simulation sur une seule machine, pas une mesure sur un réseau ; le testnet réel garde un seul shard.

Reporté en v0.3 aux chapitres 3, 9 et 10. Ce qu'il reste à concevoir avant de construire de vrais shards :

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

Fait en v0.3 : les chapitres 2, 4, 5, 7 et 13 disent « plus de 2/3 », et les tableaux des chapitres 11 et 14 sont refaits avec cette règle. Reste à décider (chapitre 10) : la taille minimale du comité. À 21 sièges, un attaquant qui détient 20 % des mises bloque déjà environ une époque sur dix.
