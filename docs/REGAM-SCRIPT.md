# REGAM Script — le langage des contrats REGAM (RSVM v0.2)

Auteur : Aziz Mernissi · 13 décembre 2026

REGAM Script permet d'écrire un contrat en code lisible au lieu d'assembleur. Le
compilateur (`regam/rsvm/script.py`) le vérifie, puis le traduit en code RSVM : le code
d'init (exécuté une fois, au déploiement) et le code du contrat (exécuté à chaque appel).

**Rien de ce langage n'est consensus.** La chaîne ne voit que du code RSVM : le langage peut
évoluer sans toucher aux validateurs, et un contrat compilé s'exécute exactement comme un
contrat écrit en assembleur.

## Un premier contrat

```
contract Compteur {
    storage count: u256;
    event Incremented(by: address, count: u256);

    pub fn increment() -> u256 {
        count += 1;
        emit Incremented(caller, count);
        return count;
    }

    pub view fn get() -> u256 {
        return count;
    }
}
```

```
regam script-compile --source docs/exemples-rsvm/compteur.rsc
```

affiche la taille du code, les fonctions publiques avec leur sélecteur, et les événements.

## Le langage

### Types

| Type | Contenu |
|---|---|
| `u256` | entier non signé de 256 bits (montants, compteurs, identifiants de jetons) |
| `address` | une adresse REGAM (32 octets) |
| `bool` | `true` ou `false` |

Chaque valeur tient dans un mot de la machine. Pas de nombres négatifs, pas de virgule : un
montant s'écrit dans la plus petite unité, et `5 rgc` vaut 5 REGAM (5 × 10⁹). Les nombres
s'écrivent en décimal ou en hexadécimal (`0xff`), avec `_` pour les lire (`1_000_000`).

Conversions explicites : `address(x)` et `u256(x)`.

### L'état du contrat

```
storage owner: address;                     // une case
map deposits: address => u256;              // une table
map allowance: (address, address) => u256;  // une table à deux clés
const LIMIT: u256 = 100;                    // une constante, sans case
event Deposit(from: address, amount: u256); // un événement
```

Chaque `storage` et chaque `map` reçoit un numéro de case, dans l'ordre où il est écrit.
Une entrée de map est rangée sous le hash BLAKE2b-256 du numéro de sa map et de ses clés.
Une entrée jamais écrite vaut 0 (`false`, adresse nulle).

### Les fonctions

```
pub fn withdraw(amount: u256) { ... }        // appelable de l'extérieur
pub payable fn deposit() { ... }             // accepte des REGAM (value)
pub token_payable fn sell() { ... }          // accepte des jetons joints à l'appel (règle CALL_TOKENS)
pub view fn balance_of(who: address) -> u256 { ... }   // ne change rien
fn helper(x: u256) -> u256 { ... }           // interne, appelable par le contrat seul
init(owner: address) { ... }                 // exécuté une fois, au déploiement
receive { ... }                              // appel sans données (accepte des REGAM)
```

- **Sélecteur** : les 4 premiers octets du BLAKE2b-256 de la signature, par exemple
  `withdraw(u256)`. Les données d'un appel sont le sélecteur suivi d'un mot de 32 octets par
  argument.
- Une fonction sans `payable` **refuse** les REGAM envoyés avec l'appel.
- Une fonction `token_payable` reçoit des unités d'un jeton natif jointes à l'appel (voir
  « Recevoir des jetons » plus bas). Dans un contrat qui en a une, toutes les autres
  fonctions, et `receive`, **refusent** des jetons joints (« tokens not accepted »).
- Une fonction `view` ne peut ni écrire l'état, ni émettre d'événement, ni payer, ni appeler
  une fonction qui n'est pas `view`.
- Une fonction qui renvoie une valeur doit finir par `return` sur tous ses chemins.
- Les fonctions internes **ne peuvent pas s'appeler elles-mêmes**, même par un détour : leurs
  variables ont une place fixe en mémoire. Le compilateur refuse la récursion.

### Les instructions

```
let total = 0;                 // variable locale (type déduit)
let i: u256 = 1;               // ou écrit
x = e;  x += e;  x -= e;  x *= e;
m[k] = e;  m[a, b] += e;
if cond { ... } else if cond { ... } else { ... }
while cond { ... }
return e;   return;
require(cond, "message");      // sinon tout est annulé, avec ce message
revert("message");
emit Deposit(caller, value);
transfer(to, amount);          // en instruction : annule tout si le paiement échoue
```

Opérateurs : `+ - * / %`, `== != < <= > >=`, `&& || !` (évalués de gauche à droite, le
second terme n'est pas évalué si le premier suffit).

### Les valeurs et fonctions intégrées

| Nom | Type | Sens |
|---|---|---|
| `caller` | address | qui appelle |
| `value` | u256 | REGAM envoyés avec l'appel |
| `self` | address | l'adresse du contrat |
| `origin` | address | qui a signé la transaction |
| `height`, `epoch`, `timestamp`, `chain_id` | u256 | le bloc en cours |
| `self_balance` | u256 | le solde du contrat |
| `balance(a)` | u256 | le solde de `a` |
| `transfer(to, amount)` | bool | payer des REGAM, sans exécuter de code chez `to` |
| `token_balance(t, a)` | u256 | le solde de `a` en jeton natif `t` |
| `token_send(t, to, amount)` | bool | payer des unités d'un jeton natif que le contrat détient |
| `token_in` | u256 | l'identifiant du jeton joint à l'appel, 0 si aucun (règle `CALL_TOKENS`) |
| `token_value` | u256 | les unités de ce jeton jointes à l'appel, 0 si aucune |
| `nft_owner(c, n)` | address | le propriétaire de la pièce `n` de la collection `c` ; l'adresse zéro si elle n'existe pas (règle `CONTRACT_NFTS`) |
| `nft_send(c, n, to)` | bool | donner une pièce unique que le contrat possède |
| `nft_in` | u256 | la collection de la pièce jointe à l'appel, 0 si aucune (règle `CONTRACT_NFTS`) |
| `nft_number` | u256 | le numéro de cette pièce, 0 si aucune |
| `hash(x, ...)` | u256 | BLAKE2b-256 des valeurs (1 à 16) |

Ces noms sont réservés : ils ne peuvent pas servir de nom de variable ou de paramètre.

## Recevoir des jetons (règle `CALL_TOKENS`)

Un contrat ne voit pas qui lui envoie des jetons par un simple envoi. Pour recevoir des
jetons **de celui qui l'appelle**, dans la même transaction, une fonction se déclare
`token_payable` :

```
pub token_payable fn sell(min_out: u256) -> u256 {
    require(token_in == token, "wrong token");     // quel jeton m'arrive ?
    let out = rgc_for(token_value);                 // combien ?
    ...
    transfer(caller, out);
    return out;
}
```

- Les jetons sont déjà dans le contrat quand la fonction commence. Si elle annule
  (`require`, `revert`, une faute), ils **reviennent à l'appelant**.
- `token_in` et `token_value` valent 0 quand rien n'est joint.
- Le compilateur refuse une fonction `token_payable` qui ne regarde jamais `token_in` :
  elle prendrait n'importe quel jeton pour celui qu'elle attend.
- Il refuse aussi `token_in` et `token_value` dans un contrat sans fonction `token_payable`,
  et dans `init` (aucun jeton ne se joint à un déploiement).
- Une fonction peut être `payable` et `token_payable` à la fois : elle reçoit alors des
  REGAM et des jetons dans le même appel.
- Un contrat **sans** fonction `token_payable` se compile exactement comme avant, sans
  aucune instruction de la règle : il tourne aussi sur un réseau qui ne l'a pas. Des jetons
  joints à un de ses appels y resteraient, comme des jetons envoyés par un simple envoi.
- Un contrat **avec** une fonction `token_payable` ne tourne que sur un réseau qui a la
  règle (`call_tokens` dans sa description et dans `GET /status`). Ailleurs il se
  déploierait, mais chacun de ses appels échouerait : la commande `contract-deploy` refuse
  donc de l'y envoyer.

### Pièces uniques (NFT) : `nft_payable`

Règle `CONTRACT_NFTS` (`docs/RSVM.md`, « Pièces uniques dans les contrats »). Une fonction
`nft_payable` reçoit **une** pièce unique jointe à l'appel :

```
pub nft_payable fn sell(price: u256) {
    require(nft_in == collection, "wrong collection");
    seller[nft_number] = caller;
    ...
}
```

- `nft_in` et `nft_number` valent 0 quand rien n'est joint.
- Le compilateur refuse une fonction `nft_payable` qui ne regarde jamais `nft_in` : elle
  prendrait n'importe quelle pièce pour celle qu'elle attend. Il refuse aussi `nft_in` et
  `nft_number` dans un contrat sans fonction `nft_payable`, et dans `init`.
- Dans un contrat qui a une fonction `nft_payable`, toute autre fonction refuse une pièce
  jointe (« piece not accepted ») : elle revient à son propriétaire.
- `nft_send(c, n, to)` écrit comme instruction annule tout si le don échoue (le contrat ne
  possède pas la pièce) ; employé comme valeur, il répond `true` ou `false`.
- Un contrat qui emploie une de ces quatre choses ne tourne que sur un réseau qui a la règle
  (`contract_nfts` dans sa description et dans `GET /status`).
- Exemple complet : `docs/exemples-rsvm/marche-nft.rsc`.

Appeler une telle fonction en ligne de commande :

```
rsvm contract-call --key ma-cle.json --to RG…contrat --script mon-contrat.rsc --fn sell --params "0" --token <identifiant> --token-amount 500
```

La règle, la transaction et les prix : `docs/RSVM.md`, « Jetons joints à un appel ».

## La sécurité, assurée par le compilateur

- **Dépassements** : `+`, `-` et `*` annulent l'appel (« overflow ») au lieu de faire le tour
  du compteur ; `/` et `%` annulent sur une division par zéro.
- **REGAM non voulus** : une fonction sans `payable` les refuse (« not payable »).
- **Jetons non voulus** : dans un contrat qui reçoit des jetons, une fonction sans
  `token_payable` les refuse (« tokens not accepted ») ; une fonction `token_payable` doit
  vérifier `token_in`.
- **Arguments** : la taille des données d'appel doit être exacte (« bad arguments ») ; un
  `bool` autre que 0 ou 1 est refusé.
- **Paiements** : `transfer(...)` et `token_send(...)` écrits comme instructions annulent tout
  si le paiement échoue (« transfer failed ») ; écrits dans une expression, ils rendent
  `true` ou `false`, à vérifier soi-même.
- **Types** : on n'additionne pas une adresse, on ne compare pas une adresse et un nombre, une
  condition est un `bool`.
- **Réentrée** : impossible par construction dans la RSVM (un contrat en cours d'appel ne
  peut pas être rappelé), et `transfer` n'exécute jamais de code chez le destinataire.

Un appel annulé ne laisse aucune trace dans l'état ; ses frais de gas restent payés.

## Déployer et appeler sur un réseau qui a les contrats

Sur le testnet RSVM de Paris (commande `rsvm`, voir `docs/RSVM.md`) :

```
rsvm contract-deploy --key /var/lib/regam-rsvm/faucet.json --runtime docs/exemples-rsvm/sequestre.rsc --args "RG…acheteur RG…vendeur RG…arbitre"
```

```
rsvm contract-call --key /var/lib/regam-rsvm/faucet.json --to RG…contrat --script docs/exemples-rsvm/sequestre.rsc --fn deposit --amount 2
```

```
rsvm contract --address RG…contrat --script docs/exemples-rsvm/sequestre.rsc --fn state
```

Les valeurs se séparent par des espaces : adresses `RG…`, `true`/`false`, nombres entiers,
montants en REGAM terminés par `rgc` (`1,5rgc`).

### Depuis le portefeuille web (onglet « Contrats »)

Sur un réseau qui a les contrats (un testnet, pas le mainnet : l'onglet n'apparaît pas
ailleurs), le portefeuille du navigateur déploie et appelle un contrat **par nom**, sans
terminal :

1. `regam script-compile --source mon-contrat.rsc --out dossier` écrit
   `NomDuContrat.contrat.json` : la description des fonctions et le code ;
2. dans l'onglet **Contrats**, on choisit ce fichier (ou on colle son contenu) ;
3. **Déployer ce contrat** : on remplit les valeurs de `init`, les REGAM confiés au contrat
   et le gas ; la transaction est signée dans le navigateur, comme un envoi, et la page
   affiche l'adresse du contrat ;
4. **Utiliser un contrat déployé** : chaque fonction a ses champs. Une fonction `view` se
   **lit** gratuitement, sans signature ; les autres s'**envoient** (signées, seul le gas
   utilisé est payé). Un refus du contrat s'affiche avec son message (« not owner »…).
   Une fonction `token_payable` a deux champs de plus : l'identifiant du jeton et la
   quantité jointe à l'appel (règle `CALL_TOKENS`, voir `docs/POOL.md`).

Les valeurs s'écrivent comme en ligne de commande : `RG…`, `true`/`false`, un entier, ou un
montant en REGAM suivi de `rgc` (`1,5 rgc`). Une valeur mal écrite est refusée avant toute
signature.

En Python :

```python
from regam.rsvm.script import compile_script
c = compile_script(open("docs/exemples-rsvm/coffre.rsc").read())
c.runtime, c.init            # le code à déployer
c.init_args(owner)           # les arguments du déploiement
c.call_data("withdraw", 5)   # les données d'un appel
c.abi                        # fonctions, sélecteurs, événements
```

## Exemples

| Fichier | Contrat |
|---|---|
| `docs/exemples-rsvm/compteur.rsc` | le compteur de `compteur.rasm`, en REGAM Script |
| `docs/exemples-rsvm/coffre.rsc` | dépôts de tous, retrait par le seul propriétaire |
| `docs/exemples-rsvm/sequestre.rsc` | séquestre acheteur / vendeur / arbitre |
| `docs/exemples-rsvm/multisig.rsc` | portefeuille à 3 signataires, paiement à 2 approbations |
| `docs/exemples-rsvm/vente.rsc` | vente de jetons natifs à prix fixe, limite par acheteur, arrêt et reprise des invendus |
| `docs/exemples-rsvm/pool.rsc` | pool « un jeton contre des RGC » à liquidité bloquée jusqu'à une date, achat et vente (`docs/POOL.md`) ; demande la règle `CALL_TOKENS` |

Tous sont testés (`tests/test_script.py`, et `tests/test_pool.py` pour le pool) : compilés,
déployés, appelés, refus compris.

### Les essayer pour de vrai sur un testnet

```
rsvm rsvm-essais --key /var/lib/regam-rsvm/faucet.json
```

crée quatre personnages (acheteur, vendeur, arbitre, bénéficiaire), leur donne 20 RGC chacun,
puis déploie et utilise le séquestre, la multisignature, la vente de jetons et le pool avec
cadenas (avec de vrais jetons natifs créés pour l'occasion) par de vraies transactions. Chaque
étape est vérifiée sur la chaîne (reçus, soldes, lectures) : 47 vérifications, dont les refus
attendus (un vendeur qui veut se payer lui-même, un non-signataire, une double approbation,
un achat au-delà de la limite, un achat après l'arrêt de la vente, un retrait avant la fin
du cadenas, une vente sans jetons joints).
La commande refuse un réseau sans contrats, donc le mainnet. Le pool demande en plus la règle
`CALL_TOKENS` : sur un réseau qui ne l'a pas, cette partie est sautée et les 29 autres
vérifications sont faites. `tests/test_essais_reseau.py` joue cette commande sur un réseau
local de quatre validateurs.

## Limites de la version 0.2

- Trois types seulement, pas de tableaux ni de structures, pas de chaînes de caractères
  (sauf les messages de `require` et `revert`, 96 octets au plus).
- Pas d'appel d'un autre contrat depuis REGAM Script (l'instruction `CALL` existe dans la
  machine ; elle viendra dans le langage avec une protection explicite).
- Pas de vérification de signature post-quantique (`PQVERIFY`) depuis le langage : une clé
  ML-DSA-65 fait 1 953 octets, elle demande des données plus longues qu'un mot.
- Un événement a un seul sujet (son nom) ; ses valeurs sont dans ses données.
- Le compilateur n'optimise pas : le code est sûr et lisible avant d'être court. Les
  cinq exemples font de 450 à 1 400 octets, loin de la limite de 9 013 octets en v0.
