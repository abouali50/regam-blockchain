# Pool avec cadenas — étape 1 de la plateforme d'échange sur REGAM

Auteur : Aziz Mernissi · 13 décembre 2026

`docs/exemples-rsvm/pool.rsc` est un contrat REGAM Script : un pool « un jeton natif contre
des RGC » dont la liquidité est **bloquée jusqu'à une date** choisie par le créateur du
jeton. Chacun peut y acheter le jeton avec des RGC et le revendre contre des RGC. L'acheteur
lit la date sur la chaîne avant d'acheter : il sait que le créateur ne peut pas partir avec
la liquidité avant.

Ce contrat vit sur un réseau qui a les contrats **et la règle `CALL_TOKENS`** (un testnet).
**Il n'est pas sur le mainnet** : ces règles n'y ont pas de hauteur (`docs/RSVM.md`).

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

## L'essayer sur le testnet RSVM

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
La règle reste à relire, et elle est absente du mainnet.

## Limites de cette étape

- **Un pool par jeton, contre des RGC seulement.** Pas d'échange direct d'un jeton contre
  un autre.
- **Un seul fournisseur de liquidité : le créateur.** Pas d'ajout de liquidité après
  l'ouverture, pas de parts de pool.
- **Les frais (0,3 %) restent dans le pool**, donc reviennent au créateur après la date.
  Une part pour la plateforme est une décision à prendre.
- **Pas de durée minimale de cadenas dans le contrat.** La date doit seulement être dans le
  futur. C'est à la fiche d'afficher clairement un cadenas court.
- **Le contrat ne lit pas si le jeton est ouvert ou fermé**, ni ce que détient le créateur.
  La fiche le lit dans la chaîne.
- **Des jetons envoyés au pool par un simple envoi vont au créateur** au retrait, pas à
  celui qui les a envoyés. Pour vendre, on joint ses jetons à l'appel de `sell`.
- **Les REGAM reçus d'une vente n'apparaissent pas dans l'historique** : c'est le contrat
  qui paie, pas une transaction. Le solde est juste ; le reçu de la vente dit combien.

## Depuis le portefeuille web

Sur un réseau qui a la règle `CALL_TOKENS`, l'onglet **Contrats** du portefeuille suffit
pour acheter et pour vendre, sans terminal (voir `docs/REGAM-SCRIPT.md` pour l'onglet) :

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
