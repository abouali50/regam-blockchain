# Pool avec cadenas — étape 1 de la plateforme d'échange sur REGAM

Auteur : Aziz Mernissi · 13 décembre 2026

`docs/exemples-rsvm/pool.rsc` est un contrat REGAM Script : un pool « un jeton natif contre
des RGC » dont la liquidité est **bloquée jusqu'à une date** choisie par le créateur du
jeton. Chacun peut y acheter le jeton avec des RGC et le revendre contre des RGC. L'acheteur
lit la date sur la chaîne avant d'acheter : il sait que le créateur ne peut pas partir avec
la liquidité avant.

Ce contrat vit sur un réseau qui a les contrats **et la règle `CALL_TOKENS`** (un testnet).
**Il n'est pas sur le mainnet** : ces règles n'y sont actives qu'à partir du bloc 1 247 401,
vers le 5 janvier 2027 (`docs/CONTRATS-MAINNET.md`).

## Le déroulement

| Qui | Fait quoi | Comment |
|---|---|---|
| Créateur | crée son jeton | transaction `TOKEN_CREATE` (`docs/JETONS.md`), 0,1 RGC |
| Créateur | déploie le pool | `init(jeton, fin_du_cadenas)` : la date est un horodatage en millisecondes |
| Créateur | envoie ses jetons au pool | un simple envoi de jetons à l'adresse du contrat |
| Créateur | ouvre le pool | `open(tokens)` en joignant ses RGC : premier prix = RGC joints / `tokens` |
| Acheteur | demande le prix | `quote_buy(rgc)` : lecture gratuite |
| Acheteur | achète | `buy(min_out)` en joignant des RGC |
| Vendeur | demande le prix | `quote_sell(jetons)` : lecture gratuite |
| Vendeur | vend | `sell(min_out)` en **joignant ses jetons à l'appel** : une seule transaction |
| Créateur | repousse le cadenas | `extend(nouvelle_date)` : plus tard seulement |
| Créateur | reprend tout, après la date | `withdraw()` : le pool est fermé |

Avant l'ouverture rien n'est bloqué : le créateur peut renoncer (`cancel()`) et reprendre
ce qu'il a envoyé.

## Ce que le contrat garantit

Chaque ligne est vérifiée par un test (`tests/test_pool.py`).

- **Le cadenas tient.** Avant la date, `withdraw()` est refusé à tout le monde, créateur
  compris (« still locked »). Aucune autre fonction ne sort la liquidité du pool, sinon
  l'échange au prix du pool, ouvert à tous.
- **La date ne s'avance jamais.** `extend` n'accepte qu'une date plus tardive que
  l'actuelle, et jamais une date déjà passée.
- **Pas de cadenas, pas d'achat.** Dès que la date est atteinte, `buy` est refusé
  (« lock ended: buying is closed ») : personne n'achète dans un pool que son créateur peut
  vider. Si le créateur repousse la date, les achats reprennent.
- **On peut toujours sortir.** `sell` reste ouvert après la date, tant que le créateur n'a
  pas fermé le pool.
- **Le prix suit le produit constant.** Pour un achat : jetons reçus = `réserve_jetons × net
  / (réserve_rgc + net)`. Pour une vente : RGC reçus = `réserve_rgc × net / (réserve_jetons
  + net)`. `net` est ce qu'on apporte moins 0,3 % de frais ; les frais restent dans le pool.
- **Les arrondis vont au pool.** Les frais sont arrondis vers le haut, ce qu'on reçoit vers
  le bas : le produit des deux réserves ne baisse jamais, et personne n'échange sans frais.
- **Tourner en rond ne rapporte rien.** Acheter puis tout revendre rend toujours moins que
  ce qu'on a payé.
- **Chacun fixe son minimum.** Si le prix a bougé et qu'on recevrait moins que `min_out`,
  tout est annulé : les RGC de l'acheteur, ou les jetons du vendeur, lui sont rendus.
- **Personne n'est payé pour les jetons d'un autre.** Les jetons d'une vente sont joints à
  l'appel du vendeur : ils arrivent et le paiement repart dans la même transaction. Des
  jetons envoyés au pool par un simple envoi ne donnent de droit à personne.
- **Seul le jeton du pool est accepté.** `sell` refuse tout autre jeton (« wrong token »),
  et les autres fonctions refusent des jetons joints (« tokens not accepted ») : dans les
  deux cas ils reviennent à celui qui les a joints.
- **Le prix ne se manipule pas par un envoi.** Le prix se calcule sur les réserves que le
  contrat compte lui-même, pas sur son solde : des jetons ou des RGC envoyés au contrat ne
  changent rien au prix. Le créateur écrit lui-même la quantité de départ (`open(tokens)`) :
  un tiers ne peut pas changer le premier prix.
- **Rien ne reste coincé.** Ce qui arrive au contrat hors du prix revient au créateur au
  retrait ; après la fermeture, `recover()` lui rend un envoi fait par erreur.
- **Pas de réentrée.** Elle est impossible dans la RSVM, et un paiement n'exécute aucun
  code chez celui qui le reçoit.

La date se compare à l'horodatage du bloc. Les validateurs le bornent : un bloc ne peut pas
dater d'avant son parent, et un bloc trop en avance sur leur horloge n'obtient pas leur vote
(`max_clock_drift_ms`). Le cadenas vaut donc ce que vaut le comité des validateurs.

## Ce que le cadenas ne garantit pas

Le cadenas bloque **la liquidité du pool**. Il ne bloque pas **les jetons que le créateur
garde pour lui** : il peut les vendre au pool comme tout le monde, au prix du pool, et faire
baisser le prix. La fiche de confiance doit donc montrer aussi ce que le créateur détient,
et si le jeton est ouvert (il pourrait en émettre d'autres). Un cadenas pour les jetons du
créateur (un contrat qui les retient jusqu'à une date) est l'étape suivante naturelle.

## Ce que la fiche de confiance peut afficher

Lu dans le contrat, gratuitement (`POST /contract/call`, ou `regam contract --script … --fn …`) :

| Lecture | Donne |
|---|---|
| `owner()` | l'adresse du créateur |
| `token_id()` | l'identifiant du jeton |
| `state()` | 0 créé, 1 ouvert, 2 fermé |
| `locked()` | vrai si le pool est ouvert et la date pas encore atteinte |
| `unlock_time()` | la fin du cadenas (ms) |
| `open_time()` | le moment de l'ouverture (ms) : la durée totale du cadenas s'en déduit |
| `rgc_reserve()`, `token_reserve()` | la liquidité bloquée, donc le prix du moment |
| `trade_count()` | le nombre d'achats et de ventes |
| `total_paid()`, `total_paid_back()` | les RGC payés par les acheteurs, et payés aux vendeurs |
| `quote_buy(rgc)` | les jetons reçus maintenant pour ce paiement |
| `quote_sell(jetons)` | les RGC reçus maintenant pour ces jetons |

Lu dans la chaîne, sans contrat :

- `GET /token/<identifiant>` : le jeton est-il **fermé** (quantité fixe pour toujours) ou
  **ouvert** (le créateur peut encore en émettre) ; sa quantité totale ; son créateur.
- `GET /token/<identifiant>/<adresse>` : ce que le créateur garde pour lui.
- `GET /contract/<adresse>` : l'empreinte du code (`code_hash`). La plateforme doit
  n'afficher comme « pool officiel » qu'un contrat dont l'empreinte est celle de ce fichier
  compilé : n'importe qui peut déployer un contrat qui lui ressemble.

Sur REGAM, un jeton n'est pas un programme : les règles sont les mêmes pour tous. Un
créateur ne peut pas cacher une fonction piégée dans son jeton.

## La fiche du pool : la page et la réponse du nœud

Un nœud d'un réseau qui a les contrats sert la fiche d'un pool, en lecture seule :

- **la page** : `GET /pools` montre la liste des pools ; une ligne mène à la fiche d'un
  pool, qu'on ouvre aussi par son adresse (`/pools#/RG…`). Aucune clé, rien à signer.
  L'explorateur y mène par le lien « Pools », visible seulement là où les contrats
  existent ;
- **la liste** : `GET /pool/list`, les pools du plus récent au plus ancien, vingt à la fois
  (`"next"` donne la page suivante : `GET /pool/list/<next>`) ;
- **la fiche** : `GET /pool/<adresse>`, une seule réponse JSON, que toute autre application
  peut lire aussi (`regam/pools.py`) ;
- **un devis** : `GET /pool/<adresse>/buy/<montant>` (RGC, plus petite unité) et
  `GET /pool/<adresse>/sell/<montant>` (unités du jeton) : ce que le pool donnerait
  maintenant. C'est la lecture `quote_buy` ou `quote_sell` du contrat, pas un calcul refait
  ailleurs.

Tout est lu au dernier bloc final, dans le bloc où passerait une transaction envoyée
maintenant (comme `POST /contract/call`). Le temps qui reste au cadenas se compte donc à
l'heure de la chaîne, pas à celle de l'ordinateur du lecteur.

### D'abord : est-ce bien le pool ?

N'importe qui peut déployer un contrat qui répond comme un pool et qui ment. Le nœud compare
donc l'empreinte du code déployé (`code_hash`) aux versions qu'il connaît
(`POOL_VERSIONS` dans `regam/pools.py`) :

| Version | Empreinte du code |
|---|---|
| PoolCadenas 1 | `4587f6a3b01d230626b00c9e8aeebd1a2d0873fa720f93c5d8affbcbd355cede` |

Le jeton et la date sont rangés dans le stockage, pas dans le code : tous les pools ont la
même empreinte. Pour un autre code, la réponse dit `"recognized": false` et **ne répète rien
de ce que ce contrat prétend** ; la page affiche une alerte et rien d'autre. Un devis lui
est refusé. Une nouvelle version du contrat **s'ajoute** à la table ; une ancienne n'en sort
jamais, les pools déjà déployés gardent leur code. Un test échoue si `pool.rsc` ou le
compilateur change sans que la table suive.

### La liste des pools

Le nœud tient un index des pools : chaque déploiement dont le contrat existe avec le code
d'une version reconnue du pool, dans l'ordre des blocs (`regam/storage.py`, table `pool`).
Un autre contrat, un contrat qui imite le pool ou un déploiement raté n'y entrent pas.
L'index dit seulement où regarder : ce que vaut chaque pool est lu dans l'état de la
chaîne, comme sa fiche. Il n'est pas du consensus ; chaque nœud le tient pour lui-même.

- **Tenu bloc après bloc**, dans la même écriture que l'historique des adresses.
- **Complété une fois au démarrage** sur une base remplie avant que l'index existe : le
  nœud relit les blocs que la marque n'a pas atteints, à partir de la hauteur où les
  contrats existent. Sur un réseau sans contrats (le mainnet aujourd'hui), aucun bloc n'est
  relu. Six mille blocs se relisent en moins d'une seconde.
- **Une ligne par pool** : le jeton, le temps de cadenas qui reste, la liquidité en RGC, le
  nombre d'alertes et de points à regarder de sa fiche.

Sur la page, la barre d'une ligne est le temps qui reste, à la même échelle pour toutes :
pleine pour un an ou plus. Un cadenas court y paraît court. (Sur la fiche, la barre va de
l'ouverture à la fin du cadenas.)

Toute la ligne mène à la fiche, et un bouton « Voir la fiche » le dit sur chaque ligne :
sous le verdict sur un écran large, sur toute la largeur sur un téléphone. Sous un doigt,
rien d'autre ne montre qu'une ligne se touche (constaté à l'essai sur iPhone, le
14 décembre 2026).

### Les signaux

Des faits lus sur la chaîne, classés par des seuils fixes. Ces seuils sont des décisions de
la plateforme, pas de la chaîne : ils se changent dans `regam/pools.py` et ici ensemble.

| Signal | Rien à signaler | À regarder | Alerte |
|---|---|---|---|
| Cadenas (pool ouvert) | il reste 30 jours ou plus | moins de 30 jours | moins de 7 jours, ou date passée |
| Jeton | quantité fixe pour toujours | jeton « ouvert » : son créateur peut en émettre | jeton inconnu sur ce réseau |
| Nom du jeton | | le symbole est `RGC` ou `REGAM` : ce n'est pas la monnaie | |
| Ce que gardent les créateurs | 20 % de la quantité ou moins | plus de 20 % | plus de la moitié |
| Recoupement | le pool détient ce qu'il annonce | | il détient moins que ce qu'il annonce |
| État | | pas encore ouvert (information) | pool fermé |

« Les créateurs » : le créateur du pool, et celui du jeton si c'est quelqu'un d'autre ; leurs
jetons s'additionnent. Tant que le pool n'est pas ouvert, son créateur détient encore ce
qu'il y déposera : la part est dite, pas classée. La part se compare exactement, pas sur un pourcentage arrondi : un
jeton au-dessus d'un seuil est au-dessus. Le recoupement compare les réserves que le contrat
annonce au solde en RGC et en jetons que la chaîne connaît à son adresse ; avec le vrai
contrat l'alerte ne se produit pas, la fiche le vérifie quand même à chaque lecture.

**Ce que la fiche ne dit pas.** Elle ne dit pas si le projet est sérieux, ni si le prix
montera. Un long cadenas sur un jeton sans valeur reste un long cadenas. La page l'écrit en
bas de chaque fiche.

### Le poids d'un échange dans le pool

Le prix d'un pool bouge à chaque achat et à chaque vente, **y compris pendant l'échange
lui-même** : plus un achat est gros par rapport au pool, plus il fait monter le prix contre
lui. Sur un petit pool, l'acheteur peut recevoir bien moins de jetons que le « prix du
moment » ne le laisse attendre. Le devis le dit donc, avant toute signature.

À côté de ce que le pool donnerait (`"out"`), la réponse du devis porte :

- `"impact_bp"` : ce que l'échange donne **de moins qu'au prix du moment**, en centièmes de
  pour cent, arrondi vers le bas. Au prix du moment, un montant payé vaut
  `montant × réserve reçue / réserve payée` ; le pool donne `"out"`. L'écart contient les
  frais du pool (0,3 %) et, surtout, le prix que l'échange déplace lui-même ;
- `"impact"` : le niveau, selon deux seuils fixes.

| Niveau | Quand | Ce que disent la fiche et le portefeuille |
|---|---|---|
| `ok` | 5 % de moins, ou moins | rien |
| `warn` | plus de 5 % de moins | « Ton achat pèse dans ce pool : tu reçois 7,2 % de moins qu'au prix du moment. » |
| `danger` | plus de 15 % de moins | « Ton achat pèse lourd dans ce pool : tu reçois 64 % de moins qu'au prix du moment. Acheter moins coûte moins cher par jeton. » |

Les seuils se comparent exactement, pas sur le pourcentage arrondi. Le pourcentage affiché
est coupé, jamais arrondi vers le haut. Un devis qui vaut 0 (le pool ne vend pas, ou le
montant est trop petit) ne porte pas ces deux valeurs. Les seuils sont une décision de la
plateforme (`IMPACT_WARN_BP`, `IMPACT_DANGER_BP` dans `regam/pools.py`), pas de la chaîne.

Exemple, relevé sur le testnet : un pool de 5,46 RGC et 91 688 jetons affiche 16 800 jetons
pour 1 RGC. Un achat de 10 RGC n'en reçoit pas 168 000 mais 59 253 : 64,73 % de moins, parce
qu'il pèse presque deux fois le pool.

**Ce n'est pas l'« écart de prix accepté ».** Celui-ci protège contre les échanges *des
autres*, passés entre le devis et la transaction (`min_out`, voir « Acheter et vendre depuis
la fiche »). Le poids, lui, est l'effet de son *propre* échange : il est connu d'avance, et
le contrat ne le refuse pas. La page ne bloque rien non plus : elle le dit, l'acheteur
décide.

### La page

- **Tout ce qui vient de la chaîne est écrit comme du texte**, jamais comme du HTML : le nom
  d'un jeton est choisi par celui qui le crée. Les caractères de contrôle et ceux qui
  inversent le sens de lecture en sont retirés, et un nom trop long est coupé.
- **Un navigateur qui traduit la page n'y réécrit aucune donnée** : le symbole et le nom d'un
  jeton, les montants, les adresses et les identifiants ne sont jamais offerts à sa
  traduction automatique. Il en va de même dans le portefeuille, l'explorateur et le robinet
  ([TRADUCTION.md](TRADUCTION.md)).
- **En-têtes** : la page ne charge aucun fichier extérieur, n'exécute aucun code qui ne soit
  le sien, ne parle qu'au nœud qui la sert et ne peut pas être affichée dans le cadre d'un
  autre site (mêmes en-têtes que le portefeuille).
- **Une couleur, un sens** : l'or désigne ce qui est sous cadenas (le temps qui reste, les
  jetons détenus par le pool), et rien d'autre.
- Elle se met à jour seule toutes les 20 secondes, sans effacer ce qui est tapé dans le
  devis.

### Ce qui n'y est pas encore

- **Trier et chercher dans la liste.** Elle va du plus récent au plus ancien. La trier par
  durée de cadenas ou par liquidité, ou y chercher un jeton, demande d'autres index.
- **Sans https, pas d'achat.** Le portefeuille ne s'ouvre que sur une adresse sûre (https,
  ou la machine elle-même) : ouverte par une adresse en chiffres, la fiche se lit, mais
  n'offre pas les boutons et le dit. `deploy/testnet-rsvm-https.sh <nom>` donne au testnet
  un nom en https (`docs/RSVM.md`).
- **D'autres langues que le français** : les textes sont regroupés dans la page pour être
  traduits.

## L'essayer sur le testnet RSVM

**Depuis le site.** Un visiteur n'a besoin d'aucune commande : il crée son portefeuille,
reçoit des RGC d'essai au robinet (`docs/ROBINET.md`), puis achète, vend ou crée son pool.

**En une commande.** Elle crée un jeton, déploie un pool avec un cadenas de 30 jours, achète,
revend, et tente tout ce que le cadenas doit refuser (18 vérifications pour le pool, après
celles des autres contrats d'exemple) :

```
rsvm rsvm-essais --key /var/lib/regam-rsvm/faucet.json
```

**Pas à pas.** Les commandes ci-dessous sont celles de `tests/test_pool_reseau.py`, qui les joue sur un vrai réseau
local. Sur le testnet de Paris, la commande est `rsvm` et la clé
`/var/lib/regam-rsvm/faucet.json`. Le testnet doit tourner avec cette version (règle
`CALL_TOKENS`) : sinon la commande refuse de déployer le pool, en disant que le réseau ne
permet pas de joindre des jetons à un appel.

Créer un jeton sans décimales (les quantités se lisent telles quelles) :

```
rsvm token-create --key /var/lib/regam-rsvm/faucet.json --symbol POOL --name "Jeton du pool" --supply "1 000 000" --decimals 0
```

Déployer le pool avec un cadenas de 30 jours (remplacer `IDENTIFIANT` par l'identifiant du
jeton, 64 caractères) :

```
rsvm contract-deploy --key /var/lib/regam-rsvm/faucet.json --runtime docs/exemples-rsvm/pool.rsc --args "0xIDENTIFIANT $(( ($(date +%s) + 30*86400) * 1000 ))" --gas 1500000
```

Envoyer 100 000 jetons au pool (remplacer `RG…pool` par l'adresse du contrat) :

```
rsvm token-send --key /var/lib/regam-rsvm/faucet.json --token IDENTIFIANT --to RG…pool --amount "100 000"
```

Ouvrir le pool avec 1 000 RGC :

```
rsvm contract-call --key /var/lib/regam-rsvm/faucet.json --to RG…pool --script docs/exemples-rsvm/pool.rsc --fn open --params "100000" --amount 1000 --gas 300000
```

Demander le prix pour 10 RGC :

```
rsvm contract --address RG…pool --script docs/exemples-rsvm/pool.rsc --fn quote_buy --params "10rgc"
```

Acheter pour 10 RGC, en exigeant au moins 987 jetons :

```
rsvm contract-call --key /var/lib/regam-rsvm/faucet.json --to RG…pool --script docs/exemples-rsvm/pool.rsc --fn buy --params "987" --amount 10 --gas 300000
```

Demander ce que rapportent 500 jetons :

```
rsvm contract --address RG…pool --script docs/exemples-rsvm/pool.rsc --fn quote_sell --params "500"
```

Vendre 500 jetons, joints à l'appel (ici sans minimum exigé) :

```
rsvm contract-call --key /var/lib/regam-rsvm/faucet.json --to RG…pool --script docs/exemples-rsvm/pool.rsc --fn sell --params "0" --token IDENTIFIANT --token-amount 500 --gas 300000
```

Essayer de retirer avant la date (le reçu doit dire « still locked ») :

```
rsvm contract-call --key /var/lib/regam-rsvm/faucet.json --to RG…pool --script docs/exemples-rsvm/pool.rsc --fn withdraw --gas 300000
```

## Ce que ça coûte

Mesuré le 13 décembre 2026, en gas (1 gas = 1 nano-RGC, en plus des frais du bloc) ; un test
vérifie que ces coûts ne sont pas dépassés :

| Opération | Gas |
|---|---|
| Déploiement (3 805 octets de code) | 939 154 |
| `open` | 107 572 |
| `buy` | 62 135 à 92 135 |
| `sell` | 71 753 à 86 753 (dont 10 000 pour les jetons joints) |
| `extend` | 31 204 |
| `withdraw` | 62 437 |

Un achat ou une vente coûte donc moins de 0,0001 RGC de gas.

## Pourquoi la vente demande une règle de la chaîne

**Un contrat REGAM ne voit pas qui lui envoie des jetons.** Recevoir des jetons n'exécute
aucun code : le contrat constate seulement que son solde a monté.

Sans autre moyen, vendre au pool demandait deux transactions : envoyer les jetons, puis
appeler `sell()`. Entre les deux, n'importe qui pouvait appeler `sell()` le premier et se
faire payer les RGC à la place du vrai vendeur. Aucune écriture du contrat ne ferme ce trou :

- réserver un « tour » à un vendeur : un attaquant, ou le créateur lui-même, garde le tour
  indéfiniment et plus personne ne peut vendre ;
- comparer les soldes avant et après : un attaquant baisse son propre solde en envoyant ses
  jetons ailleurs, et réclame les jetons arrivés d'un autre.

La règle `CALL_TOKENS` (`docs/RSVM.md`, « Jetons joints à un appel ») ferme le trou dans la
chaîne elle-même : un appel de contrat porte des unités d'un jeton, comme il porte déjà des
RGC. Elles passent du vendeur au contrat dans la transaction de l'appel et reviennent s'il
échoue. `sell` est donc **une seule transaction**, sans fenêtre pour un voleur.

Les trois prix en gas de cette règle ont été décidés par Aziz Mernissi le 13 décembre 2026.
La règle reste à relire, et elle s'applique sur le mainnet à partir du bloc 1 247 401.

## Limites de cette étape

- **Un pool par jeton, contre des RGC seulement.** Pas d'échange direct d'un jeton contre
  un autre.
- **Un seul fournisseur de liquidité : le créateur.** Pas d'ajout de liquidité après
  l'ouverture, pas de parts de pool.
- **Les frais (0,3 %) restent dans le pool**, donc reviennent au créateur après la date.
  Une part pour la plateforme est une décision à prendre.
- **Pas de durée minimale de cadenas dans le contrat.** La date doit seulement être dans le
  futur. La fiche signale un cadenas court (moins de 30 jours, puis moins de 7).
- **Le contrat ne lit pas si le jeton est ouvert ou fermé**, ni ce que détient le créateur.
  La fiche le lit dans la chaîne et le signale.
- **Des jetons envoyés au pool par un simple envoi vont au créateur** au retrait, pas à
  celui qui les a envoyés. Pour vendre, on joint ses jetons à l'appel de `sell`.
- **Les REGAM reçus d'une vente n'apparaissent pas dans l'historique** : c'est le contrat
  qui paie, pas une transaction. Le solde est juste ; le reçu de la vente dit combien.

## Acheter et vendre depuis la fiche

La fiche ne signe rien et ne voit jamais de clé. Quand un montant est tapé dans son devis
et que le pool donne un prix, elle montre un bouton « Acheter » ou « Vendre » : c'est un
lien vers le portefeuille du même nœud,

```
/portefeuille#/pool/<adresse du pool>/acheter/<RGC, plus petite unité>
/portefeuille#/pool/<adresse du pool>/vendre/<unités du jeton>
```

Le portefeuille s'ouvre (mot de passe, ou création s'il n'y en a pas encore dans ce
navigateur) sur un onglet « Pool ». **Le lien ne fait que choisir le pool et remplir le
montant** : n'importe qui peut écrire un tel lien, il ne vaut donc rien par lui-même.

- **Le pool est revérifié auprès du nœud** (`GET /pool/<adresse>`) : si le contrat n'est
  pas une version reconnue du pool, le portefeuille n'offre ni champ ni bouton.
- **Au clic, tout est relu** : le pool vend-il encore (ou rachète-t-il), le prix du moment,
  le solde en RGC ou en jetons. Si quelque chose manque, rien n'est signé.
- **La question avant de signer** redit le pool, ce qu'on paie, ce qu'on reçoit environ et
  **au moins**, le jeton par son identifiant, le poids de l'échange s'il dépasse un seuil
  (« Le poids d'un échange dans le pool »), et les alertes de la fiche s'il y en a.
- **Le minimum est écrit dans la transaction** : `buy(min_out)` ou `sell(min_out)`, avec
  le prix lu au clic moins l'écart accepté (1 % par défaut ; 0,5 %, 3 % ou 5 % au choix).
  Si le prix a bougé davantage quand la transaction passe, le contrat refuse : rien n'est
  échangé, les RGC ou les jetons restent à leur propriétaire, seuls les frais sont payés.
- **La vente joint les jetons à l'appel** (règle `CALL_TOKENS`) : une seule transaction.
- Le gas autorisé est de 150 000 (un achat en utilise 62 000 à 92 000, une vente 72 000 à
  87 000) ; seul le gas utilisé est payé.

Les deux fonctions sont appelées par leur sélecteur, calculé depuis leur signature
(`regam/wallet_page.py`) ; un test vérifie que ce sont ceux du fichier publié.

## Créer un pool depuis le portefeuille

Un créateur n'a pas besoin de la ligne de commande. Sur la page des pools, « Créer un
pool » mène au portefeuille du même nœud (`/portefeuille#/creer-pool`), qui s'ouvre sur
l'onglet « Mes pools », où se trouve la création. Comme pour un achat, **la page des pools ne signe rien** : le
lien ne porte aucune valeur, tout se décide et se signe dans le portefeuille. La porte
n'apparaît que sur un réseau qui a les pools, et sur une adresse en https.

Quatre transactions au plus, chacune demandée et signée à part :

| Étape | Transaction | Ce que dit la question avant de signer |
|---|---|---|
| Le jeton, s'il n'existe pas encore | `TOKEN_CREATE` | symbole, nom, quantité totale, fixe pour toujours ; le prix de la création |
| 1. Le contrat du pool | `CONTRACT_DEPLOY` | le jeton, la fin du cadenas en clair, « personne ne pourra retirer, pas même toi » |
| 2. Les jetons envoyés au pool | `TOKEN_TRANSFER` | la quantité, l'adresse du pool ; on peut encore renoncer |
| 3. L'ouverture | `open(tokens)` avec les RGC | jetons et RGC déposés, premier prix, date ; la liquidité est bloquée à partir de là |

- **Le code déployé est celui du fichier publié**, octet pour octet (`regam/pool_code.py`),
  pas ce qu'un compilateur donnerait ce jour-là : un pool créé ici est donc reconnu par les
  nœuds et sa fiche dit « Contrat reconnu ». Un test recompile `docs/exemples-rsvm/pool.rsc`
  et compare.
- **La page dit ce que dira la fiche, avec les seuils de la fiche** : cadenas de moins de 30
  jours (« cadenas court »), de moins de 7 jours (alerte) ; part des jetons que le créateur
  garde, au-delà de 20 % puis de la moitié, comparée exactement. Le créateur le voit avant
  de signer, pas après. Le premier prix est donné dans les deux sens.
- **La fin du cadenas se compte à l'heure de la chaîne**, pas à celle de l'ordinateur. La
  durée va de 1 à 3 650 jours : une faute de frappe ne bloque pas une liquidité pour un
  siècle. La date pourra être repoussée, jamais avancée.
- **Le jeton créé ici a une quantité fixe.** Un jeton « à émission ouverte » est signalé sur
  la fiche ; la page n'en crée pas. Elle refuse aussi les symboles `RGC` et `REGAM` (la
  chaîne, elle, les permet : la fiche les signale).
- **Où en est le créateur se lit sur la chaîne**, pas dans le navigateur : à chaque
  ouverture, le portefeuille demande au nœud les pools de ce créateur (`/pool/of`), trouve
  celui qui n'est pas encore ouvert et reprend à la bonne étape. Les montants tapés sont
  gardés dans le navigateur pour le confort seulement.
- **Renoncer** : tant que le pool n'est pas ouvert, rien n'est bloqué. « Renoncer et
  reprendre mes jetons » appelle `cancel()` : ce que le contrat détient revient au créateur,
  et ce contrat est fermé pour toujours. C'est aussi la seule issue d'un pool créé puis
  oublié jusqu'après sa date.
- **Avant l'ouverture, tout est relu** : le pool est-il toujours à ouvrir, détient-il les
  jetons, le solde suffit-il. Sinon rien n'est signé.

Limites : un seul pool en attente est repris à la fois (le plus récent, ou celui choisi
dans « Mes pools ») ; le jeton se
divise en millionièmes, en centièmes ou pas du tout ; une quantité tient sur 64 bits, en
plus petites unités.

## « Mes pools » : retrouver ses pools, repousser le cadenas, retirer à la fin

L'onglet « Mes pools » du portefeuille réunit la liste des pools que ce portefeuille a
créés et, dessous, la création d'un nouveau. Il s'ouvre par les liens de la page des pools
(« Créer un pool », « Voir mes pools » : `/portefeuille#/creer-pool`, `#/mes-pools`), et il
est là de lui-même dès que le portefeuille a créé un pool.

- **La liste vient du nœud**, pas de l'historique du navigateur : `GET /pool/of/<adresse>`
  donne les pools d'un créateur, du plus récent au plus ancien, vingt à la fois, chaque
  ligne étant le résumé de sa fiche. Le créateur d'un pool est celui qui l'a déployé, et le
  contrat ne permet pas d'en changer : l'index du nœud retient donc l'émetteur de la
  transaction de déploiement. Sur une base remplie avant cet index, chaque pool reçoit son
  créateur au démarrage, relu dans cette transaction ; une ligne que les blocs ne
  confirment pas reste sans créateur plutôt que d'en recevoir un deviné. Comme le reste de
  l'index, cela ne touche ni aux blocs ni à l'état.
- **Chaque ligne** donne le jeton, l'état (pas encore ouvert, sous cadenas encore *n*
  jours, cadenas terminé, fermé), la liquidité et le lien vers la fiche. Un pool pas encore
  ouvert se reprend d'un clic, à l'étape où il en était.
- **Repousser le cadenas** : on ajoute des jours à la fin actuelle (ou à maintenant, si elle
  est passée) ; `extend(until)`. La question redit l'ancienne et la nouvelle date, et
  qu'on ne revient pas en arrière. Le cadenas ne dépasse pas 3 650 jours à partir
  d'aujourd'hui.
- **Retirer la liquidité** n'est proposé qu'une fois le cadenas terminé ; `withdraw()`.
  La question dit ce qui revient au créateur et que le pool ferme pour toujours. Avant la
  date, la page ne le propose pas, le portefeuille relit le pool avant de signer, et le
  contrat refuse de toute façon (`still locked`).
- **Avant chaque signature le pool est relu** : toujours reconnu, toujours à ce
  portefeuille, toujours ouvert. Sinon rien n'est signé.

**Un onglet resté ouvert pendant une mise à jour du nœud** garde l'ancienne page, qui peut
ne pas connaître un lien plus récent. Quand un lien inconnu est suivi dans un portefeuille
déjà ouvert, la page se recharge une fois : la version à jour le reconnaît. (Le portefeuille
se verrouille alors, comme à tout rechargement.)

## Depuis l'onglet « Contrats » du portefeuille

Sur un réseau qui a la règle `CALL_TOKENS`, l'onglet **Contrats** du portefeuille permet
aussi d'acheter et de vendre à la main (voir `docs/REGAM-SCRIPT.md` pour l'onglet) :

- **acheter** : fonction `buy`, avec les REGAM envoyés ;
- **vendre** : fonction `sell`. Elle montre deux champs de plus, l'identifiant du jeton et
  la quantité jointe. Les jetons partent avec l'appel, dans une seule transaction, et
  reviennent si l'appel échoue. La question de confirmation redit le jeton et la quantité.

Le jeton acheté au pool apparaît dans l'onglet **Jetons**. L'historique et l'explorateur
nomment ces transactions : « Appel de contrat » et « Appel de contrat avec jetons ».

## Tests

- `tests/test_pool.py` : 26 tests par de vraies transactions (ouverture, achat, vente,
  arrondis, cadenas, prolongation, retrait, surplus, coût), dont 160 achats et ventes tirés
  au hasard, comparés un à un à la règle récrite en Python. Vingt fautes introduites exprès
  dans le contrat (retrait avant la date, vente payée à un autre, n'importe quel jeton
  accepté, frais arrondis vers le bas, cadenas avançable…) sont toutes détectées par ces
  tests.
- `tests/test_pool_reseau.py` : le parcours complet, vente comprise, sur un vrai réseau
  local de quatre validateurs, par la ligne de commande.
- `tests/test_jetons_joints.py` : la règle `CALL_TOKENS` elle-même (36 tests).
- `tests/test_portefeuille_contrats.py` : un achat puis une vente depuis le portefeuille
  web, dans un vrai navigateur, sur un réseau local ; le jeton acheté dans l'onglet
  « Jetons », les deux appels nommés dans l'historique et dans l'explorateur.
- `tests/test_fiche_pool.py` : la fiche (46 tests) sur un vrai état de chaîne : contrat
  reconnu, contrat qui imite le pool, chaque seuil des signaux à une unité près, pool d'un
  autre que le créateur du jeton, recoupement, devis, poids d'un échange (recalculé à part
  en fractions exactes, seuils à une unité près, et l'achat et la vente faits sur le
  testnet rejoués). Vingt-huit fautes introduites exprès dans `regam/pools.py`, puis
  vingt-deux dans le calcul du poids, sont toutes détectées.
- `tests/test_page_pool.py` : la page dans un vrai navigateur, sur un réseau local de
  quatre validateurs : la liste, un jeton au nom hostile (du HTML, un caractère qui inverse
  la lecture) affiché comme du texte, le contrat qui imite le pool, la mise à jour seule
  après un achat, les en-têtes de sécurité, et la ligne qui dit le poids d'un échange
  (absente, « à regarder », alerte ; un nombre anormal n'est pas affiché).
- `tests/test_acheter_pool.py` : acheter et vendre depuis la fiche, dans un vrai navigateur
  sur un réseau local : le lien de la fiche, la création du portefeuille, l'achat, un prix
  qui bouge entre le devis et la transaction (le contrat refuse, tout reste), la vente d'un
  jeton à deux décimales, les refus avant signature (solde, jetons, pool qui ne vend plus),
  un lien vers un contrat qui imite le pool, un lien mal écrit, une adresse sans https,
  et un achat qui pèse lourd : la ligne sous le devis, la même phrase dans la question,
  l'achat qui passe quand même. Un second essai passe par une passerelle publique, comme
  le testnet en HTTPS. Vingt et une fautes introduites exprès dans l'affichage du poids
  (treize dans la fiche, huit dans le portefeuille) sont toutes détectées.
- `tests/test_creer_pool.py` : créer un pool depuis le portefeuille, dans un vrai navigateur
  sur un réseau local : le jeton créé, les refus avant toute signature, le cadenas et la
  part gardée jugés aux seuils de la fiche (au jeton près), le contrat déployé reconnu par
  le nœud, la page fermée en route puis reprise depuis la chaîne, l'ouverture, la fiche du
  pool créé, un achat dedans, un second pool auquel on renonce, un pool dont la date est
  passée. Un test vérifie que le code déployé est celui du fichier publié. Trente-sept
  fautes introduites exprès dans la page de création et dans sa porte sont toutes détectées.
  Le même parcours éprouve « Mes pools » : la liste tenue par le nœud, le pool repris, le
  cadenas repoussé de trente jours exactement, le retrait refusé sous cadenas (par la page,
  puis par le contrat), un troisième pool au cadenas très court dont la liquidité est
  retirée une fois la date passée, l'onglet resté ouvert qui se recharge sur un lien
  inconnu. Dix-neuf fautes introduites exprès y sont toutes détectées.
- `tests/test_liste_pools.py` : l'index des pools (16 tests) sur un vrai réseau en mémoire
  et sur une base SQLite : seuls les pools y entrent, les quatre validateurs ont le même,
  lecture par pages, base remplie avant l'index complétée au démarrage, aucun bloc relu
  sur un réseau sans contrats, vingt-trois pools lus en deux pages par la route du nœud.
  Vingt-quatre fautes introduites exprès dans l'index, sa route et la liste de la page sont
  toutes détectées. Huit autres tests portent sur les pools par créateur : chaque créateur
  retrouve les siens et eux seuls, par pages, sur les quatre validateurs et sur disque ; la
  table des pools garde sa forme ; une base d'avant reçoit ses créateurs au démarrage ; un
  créateur n'est jamais deviné ; la route `/pool/of`. Vingt et une fautes introduites
  exprès y sont toutes détectées.
