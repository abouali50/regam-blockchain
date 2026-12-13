# Pool avec cadenas — étape 1 de la plateforme d'échange sur REGAM

Auteur : Aziz Mernissi · 13 décembre 2026

`docs/exemples-rsvm/pool.rsc` est un contrat REGAM Script : un pool « un jeton natif contre
des RGC » dont la liquidité est **bloquée jusqu'à une date** choisie par le créateur du
jeton. L'acheteur lit la date sur la chaîne avant d'acheter : il sait que le créateur ne
peut pas partir avec la liquidité avant.

Ce contrat vit sur un réseau qui a les contrats (un testnet). **Il n'est pas sur le
mainnet** : la règle `CONTRACTS` n'y a pas de hauteur (`docs/RSVM.md`).

## Le déroulement

| Qui | Fait quoi | Comment |
|---|---|---|
| Créateur | crée son jeton | transaction `TOKEN_CREATE` (`docs/JETONS.md`), 0,1 RGC |
| Créateur | déploie le pool | `init(jeton, fin_du_cadenas)` : la date est un horodatage en millisecondes |
| Créateur | envoie ses jetons au pool | un simple envoi de jetons à l'adresse du contrat |
| Créateur | ouvre le pool | `open(tokens)` en joignant ses RGC : premier prix = RGC joints / `tokens` |
| Acheteur | demande le prix | `quote_buy(rgc)` : lecture gratuite |
| Acheteur | achète | `buy(min_out)` en joignant des RGC |
| Créateur | repousse le cadenas | `extend(nouvelle_date)` : plus tard seulement |
| Créateur | reprend tout, après la date | `withdraw()` : le pool est fermé |

Avant l'ouverture rien n'est bloqué : le créateur peut renoncer (`cancel()`) et reprendre
ce qu'il a envoyé.

## Ce que le contrat garantit

Chaque ligne est vérifiée par un test (`tests/test_pool.py`).

- **Le cadenas tient.** Avant la date, `withdraw()` est refusé à tout le monde, créateur
  compris (« still locked »). Aucune autre fonction ne sort la liquidité du pool.
- **La date ne s'avance jamais.** `extend` n'accepte qu'une date plus tardive que
  l'actuelle, et jamais une date déjà passée.
- **Pas de cadenas, pas d'achat.** Dès que la date est atteinte, `buy` est refusé
  (« lock ended: buying is closed ») : personne n'achète dans un pool que son créateur peut
  vider. Si le créateur repousse la date, les achats reprennent.
- **Le prix suit le produit constant.** Jetons reçus = `réserve_jetons × net / (réserve_rgc +
  net)`, où `net` est le paiement moins 0,3 % de frais. Les frais restent dans le pool.
- **Les arrondis vont au pool.** Les frais sont arrondis vers le haut, les jetons vers le
  bas : le produit des deux réserves ne baisse jamais, et personne n'achète sans frais.
- **L'acheteur fixe son minimum.** Si le prix a bougé et qu'il recevrait moins que
  `min_out`, tout est annulé et ses RGC lui sont rendus.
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
| `trade_count()`, `total_paid()` | le nombre d'achats et les RGC payés au total |
| `quote_buy(rgc)` | les jetons reçus maintenant pour ce paiement |

Lu dans la chaîne, sans contrat :

- `GET /token/<identifiant>` : le jeton est-il **fermé** (quantité fixe pour toujours) ou
  **ouvert** (le créateur peut encore en émettre) ; sa quantité totale ; son créateur.
- `GET /token/<identifiant>/<adresse>` : ce que le créateur garde pour lui.
- `GET /contract/<adresse>` : l'empreinte du code (`code_hash`). La plateforme doit
  n'afficher comme « pool officiel » qu'un contrat dont l'empreinte est celle de ce fichier
  compilé : n'importe qui peut déployer un contrat qui lui ressemble.

Sur REGAM, un jeton n'est pas un programme : les règles sont les mêmes pour tous. Un
créateur ne peut pas cacher une fonction piégée dans son jeton.

## L'essayer sur le testnet RSVM

Ces commandes sont celles de `tests/test_pool_reseau.py`, qui les joue sur un vrai réseau
local. Sur le testnet de Paris, la commande est `rsvm` et la clé
`/var/lib/regam-rsvm/faucet.json`.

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

Essayer de retirer avant la date (le reçu doit dire « still locked ») :

```
rsvm contract-call --key /var/lib/regam-rsvm/faucet.json --to RG…pool --script docs/exemples-rsvm/pool.rsc --fn withdraw --gas 300000
```

## Ce que ça coûte

Mesuré le 13 décembre 2026, en gas (1 gas = 1 nano-RGC, en plus des frais du bloc) ; un test
vérifie que ces coûts ne sont pas dépassés :

| Opération | Gas |
|---|---|
| Déploiement (3 081 octets de code) | 782 761 |
| `open` | 107 452 |
| `buy` | 61 996 à 91 996 |
| `extend` | 30 901 |
| `withdraw` | 62 123 |

Un achat coûte donc moins de 0,0001 RGC de gas.

## Limites connues

### Ce contrat ne rachète pas les jetons : il manque une brique à la RSVM

**Un contrat REGAM ne voit pas qui lui envoie des jetons.** Recevoir des jetons n'exécute
aucun code : le contrat constate seulement que son solde a monté.

Pour vendre au pool, il faudrait donc deux transactions : envoyer les jetons, puis appeler
`sell()`. Entre les deux, n'importe qui peut appeler `sell()` le premier et se faire payer
les RGC à la place du vrai vendeur. Aucune écriture du contrat ne ferme ce trou :

- réserver un « tour » à un vendeur : un attaquant, ou le créateur lui-même, garde le tour
  indéfiniment et plus personne ne peut vendre ;
- comparer les soldes avant et après : un attaquant baisse son propre solde en envoyant ses
  jetons ailleurs, et réclame les jetons arrivés d'un autre.

Un pool où l'on achète sans pouvoir revendre n'est pas un marché. **Ce contrat ne doit donc
pas être proposé au public tel quel** : c'est la première moitié, sûre et testée, en
attendant la seconde.

### La brique proposée : joindre des jetons à un appel

Un appel de contrat peut déjà porter des RGC (`value`). La proposition est qu'il puisse
aussi porter des unités **d'un jeton natif**, déplacées du signataire vers le contrat dans
la même transaction, et rendues si l'appel échoue. Le contrat lirait alors deux nouvelles
valeurs (le jeton joint et sa quantité), comme il lit `value`.

Vendre deviendrait **une seule transaction**, sans fenêtre pour un voleur. La même brique
sert à ajouter de la liquidité, à échanger un jeton contre un autre et, plus tard, au pont.

C'est un changement de la chaîne (format de transaction, deux instructions de la machine,
leur prix en gas, le langage), donc une nouvelle règle avec sa propre hauteur, absente du
mainnet, à relire avant toute fusion. **Décision à prendre par Aziz Mernissi.**

Deux autres voies existent, moins bonnes ici :

- une autorisation donnée au contrat de prélever des jetons (le modèle « approve » des
  jetons Ethereum) : deux transactions au lieu d'une, et des autorisations oubliées qui
  restent ouvertes ;
- une transaction qui regroupe plusieurs opérations : plus général, mais un changement
  bien plus large.

### Les autres limites de cette étape

- **Un pool par jeton, contre des RGC seulement.** Pas d'échange direct d'un jeton contre
  un autre.
- **Un seul fournisseur de liquidité : le créateur.** Pas d'ajout de liquidité après
  l'ouverture, pas de parts de pool.
- **Les frais (0,3 %) restent dans le pool**, donc reviennent au créateur après la date.
  Une part pour la plateforme est une décision à prendre.
- **Pas de durée minimale de cadenas dans le contrat.** La date doit seulement être dans le
  futur. C'est à la fiche d'afficher clairement un cadenas court.
- **Le contrat ne lit pas si le jeton est ouvert ou fermé.** La fiche le lit dans la chaîne.
- **Des jetons envoyés au pool par erreur vont au créateur**, pas à celui qui les a envoyés.

## Tests

- `tests/test_pool.py` : 18 tests par de vraies transactions (ouverture, achat, arrondis,
  cadenas, prolongation, retrait, surplus, coût), dont 80 achats tirés au hasard comparés un à un
  à la règle récrite en Python. Douze fautes introduites exprès dans le contrat (retrait
  avant la date, retrait par un autre, frais arrondis vers le bas, cadenas avançable…) sont
  toutes détectées par ces tests.
- `tests/test_pool_reseau.py` : le parcours complet sur un vrai réseau local de quatre
  validateurs, par la ligne de commande.
