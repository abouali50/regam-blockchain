# Numéro de réseau — ce qui est signé sur un réseau ne vaut sur aucun autre

Auteur : Aziz Mernissi · 14 décembre 2026

Chaque réseau REGAM porte un **numéro** (`chain_id`, dans sa genèse). Ce numéro est dans
chaque transaction, chaque bloc et chaque vote signés, et c'est **lui seul** qui distingue
un réseau d'un autre dans une signature.

Conséquence : ce qui est signé pour un réseau est valable sur **tout réseau qui porte le
même numéro**. Si un testnet portait le numéro du mainnet, une transaction qu'un visiteur y
signe « pour essayer » avec la clé de son vrai portefeuille pourrait être présentée au
mainnet par n'importe qui, et y déplacer ses vrais RGC. C'est ce qu'on appelle un rejeu.

Le mainnet REGAM porte le numéro **7342**. Jusqu'au 14 décembre 2026, tout réseau créé par
`regam init` recevait ce même numéro, les testnets aussi. Ce n'est plus le cas.

## Les règles

| Règle | Où |
|---|---|
| Le numéro d'un réseau réel est réservé | `regam/upgrades.py`, `NETWORK_NUMBERS` : un numéro par réseau listé |
| Un nouveau réseau tire son propre numéro, au hasard | `regam init` (`fresh_number`) : entre 100 millions et 2 milliards, jamais un numéro réservé |
| On peut choisir le numéro, sauf un numéro réservé | `regam init --chain-id N` ; 7342 est refusé avant que rien ne soit écrit |
| Un réseau qui porte quand même le numéro d'un réseau réel le dit en démarrant | `regam/service.py` : une ligne « attention » dans le journal du nœud |
| … et n'est pas ouvert aux visiteurs : il n'a jamais de robinet d'essai | `regam/faucet.py` (`docs/ROBINET.md`) |
| … et le script du testnet demande une nouvelle chaîne | `deploy/testnet-rsvm.sh` : « relance avec RSVM_RESET=1 », rien n'est modifié |

Rien ne change pour le mainnet : sa genèse, son numéro et ses règles sont les mêmes. Le
numéro par défaut du code (`Params.chain_id`, 7342) ne sert plus qu'aux réseaux en mémoire
des essais, qui ne quittent pas la machine.

## Ce que le reste lit, sans rien supposer

Le numéro vient toujours de la genèse :

- le nœud l'annonce (`GET /status`, `chain_id`) ;
- la page du portefeuille signe pour le numéro du nœud qui la sert, l'affiche avant chaque
  signature (« Réseau REGAM … ») et refuse de signer si la passerelle répond pour un autre
  réseau ;
- les commandes (`regam send`, `regam token-create`, …) lisent le numéro du nœud auquel
  elles parlent ;
- le mempool, l'exécution d'un bloc et l'en-tête d'un bloc refusent un autre numéro
  (« wrong chain id »).

Un nouveau numéro à chaque nouvelle genèse a un autre effet utile : après une remise à zéro
du testnet (`RSVM_RESET=1`), les transactions de l'ancienne chaîne d'essai ne se rejouent
pas sur la nouvelle.

## Les clés qui ont servi sur l'ancien testnet

Les transactions signées sur un testnet qui portait le numéro 7342 existent toujours, et
restent valables pour ce numéro. **Une clé qui a signé sur un tel testnet ne doit jamais
recevoir de vrais RGC sur le mainnet** : ses anciennes transactions d'essai pourraient y
être rejouées. Les clés du mainnet qui n'ont jamais servi sur un testnet ne sont pas
concernées.

## Tests

- `tests/test_numero_reseau.py` : les numéros réservés, le tirage, le refus du numéro du
  mainnet, le rejeu refusé entre deux numéros (mempool, exécution, bloc) et accepté entre
  deux réseaux du même numéro, un nœud et son portefeuille qui signent pour leur numéro.
- `tests/test_robinet.py` : pas de robinet sur un réseau qui porte le numéro du mainnet.
- `tests/test_deploiement_testnet.py` : les scripts du testnet.
