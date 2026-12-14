# Robinet d'essai — des RGC d'essai pour qui veut essayer le testnet

Auteur : Aziz Mernissi · 14 décembre 2026

Un testnet ne sert à des inconnus que s'ils peuvent en obtenir la monnaie sans demander à
quelqu'un de taper une commande sur un serveur. Le **robinet d'essai** est une page du
testnet (`/robinet`) : on y colle son adresse, on reçoit quelques RGC d'essai. Le
portefeuille a aussi son bouton, qui demande pour sa propre adresse sans quitter la page.

Les RGC d'un testnet ne valent rien. Le robinet a pourtant deux règles qui ne se discutent
pas : **il n'existe jamais sur un réseau réel**, et **personne ne peut le vider**.

## Jamais sur un réseau réel

Un réseau réel est un réseau listé dans `regam/upgrades.py` (`ACTIVATIONS`) : le mainnet.
Le robinet y est refusé à trois endroits, chacun suffisant à lui seul :

| Où | Ce qui est refusé |
|---|---|
| `Faucet.from_config` (démarrage du nœud) | un nœud d'un réseau listé n'ouvre pas de robinet, quelle que soit sa configuration ; il l'écrit dans son journal et démarre sans |
| `Faucet.give` (chaque don) | même un robinet fabriqué autrement ne donne rien sur un réseau listé (refus `real`) |
| `deploy/testnet-robinet.sh` | le script lit la genèse avant d'écrire quoi que ce soit, et refuse aussi le code et les dossiers du mainnet |

Il est refusé de la même façon, aux trois mêmes endroits, sur un réseau d'essai qui
**porterait le numéro d'un réseau réel** : ce qu'un visiteur y signe vaudrait aussi sur le
réseau réel, et le robinet est ce qui invite les visiteurs. Un tel réseau repart d'abord
avec son propre numéro (`docs/NUMERO-DE-RESEAU.md`).

Sans robinet, un nœud n'a ni la page (`GET /robinet` : 404), ni la route (`/faucet` : 404),
et son `/status` est exactement celui d'avant le robinet (aucune ligne `faucet`) : le
portefeuille et la page des pools ne montrent alors ni bouton ni lien. Le site du mainnet
(son fichier Caddy) ne laisse pas passer `POST /faucet` ; il reste, à l'octet près, celui
d'avant le robinet.

## Les limites

Valeurs par défaut (`regam/faucet.py`), modifiables à l'installation :

| Limite | Valeur | Refus |
|---|---|---|
| Un don | 20 RGC d'essai | |
| Par adresse | 1 don par jour | `address` |
| Adresse qui a déjà un don ou plus | rien | `enough` |
| Par connexion Internet (adresse IP ; IPv6 : par réseau /64) | 3 dons par jour | `client` |
| En tout | 100 dons par jour | `day` |
| Réserve du robinet | ce que son portefeuille contient | `empty` |
| Dons en attente d'un bloc | 64 (limite d'un compte dans le mempool) | `busy` |

- Un « jour » est une fenêtre glissante de 24 heures, pas un jour de calendrier.
- Un refus ne consomme rien : ni le quota de l'adresse, ni celui de la connexion.
- La **réserve** est la limite qui ne peut pas être dépassée : le robinet a sa propre clé
  (`robinet.json`), qui ne reçoit qu'une somme limitée. Ce n'est jamais la clé de la monnaie
  d'essai du réseau (`faucet.json`, 50 millions de RGC d'essai), qui reste hors du nœud.
- Les dons qui attendent un bloc comptent déjà comme donnés : le robinet ne promet pas plus
  que ce que son portefeuille couvre.
- Les compteurs sont en mémoire : un redémarrage du nœud les oublie. La réserve, elle, est
  sur la chaîne, et une adresse qui a gardé son don a toujours « assez ».
- Le débit des demandes est limité à part de celui des transactions (`FAUCET_RATE`,
  `FAUCET_BURST` dans `regam/rpc.py`) : au-delà, HTTP 429 sans `reason`.

### Une page d'un autre site ne peut pas faire demander ses visiteurs

Sans précaution, une page piégée pourrait faire demander le robinet par le navigateur de
chacun de ses visiteurs, pour l'adresse de son auteur : autant de connexions différentes,
donc autant de quotas. Un navigateur nomme toujours la page qui demande (`Origin`) quand
elle s'adresse à un autre site. Le nœud refuse donc (`origin`, 403) toute demande dont
l'`Origin` n'est pas le site lui-même. Un programme qui n'envoie pas d'`Origin` passe : il
n'a que sa propre connexion, comptée comme les autres.

### Qui est « la connexion »

Derrière Caddy, le client est la dernière adresse de `X-Forwarded-For` : celle que Caddy a
vue lui-même. En inventer une devant ne change rien. Une demande arrivée sans cet en-tête
sur une passerelle publique partage un seul quota (`client-sans-adresse`).

## Ce que le nœud répond

| Requête | Réponse |
|---|---|
| `GET /status` | une ligne de plus, `"faucet": true`, seulement sur un nœud qui tient un robinet |
| `GET /faucet` | `amount`, `address`, `balance`, `per_client`, `per_day`, `left_today` (ce que le robinet peut encore donner aujourd'hui : quota du jour et réserve) |
| `POST /faucet {"to": "RG…"}` | 200 : `hash`, `to`, `amount` |
| | 400 `format` : ce n'est pas une adresse REGAM (forme ou contrôle) |
| | 403 `origin`, `enough`, `self`, `empty`, `real` |
| | 429 `address`, `client`, `day`, `busy`, avec `retry_ms` (le temps à attendre) |
| | 404 : ce nœud n'a pas de robinet |
| `GET /robinet` | la page (404 sans robinet) |

Un don est une transaction `TRANSFER` ordinaire, signée par la clé du robinet et envoyée
comme n'importe quelle autre : il arrive avec l'un des blocs suivants. Rien du robinet n'est
une règle de la chaîne.

## La page et le bouton du portefeuille

- `regam/faucet_page.py` : la page. Un seul champ, l'adresse ; **jamais de clé**. Elle dit
  ce qu'il reste aujourd'hui, suit l'arrivée du don (« Arrivés : ton adresse a maintenant
  20 RGC d'essai ») et mène au portefeuille et aux pools. Un lien `/robinet#RG…` remplit le
  champ. Tout ce qui vient du réseau est écrit comme du texte ; la politique de sécurité
  (CSP) est celle de la page des pools.
- Le portefeuille (`regam/wallet_page.py`) : le bouton « Recevoir 20 RGC d'essai », sous
  l'adresse, montré seulement quand `/status` annonce un robinet. Seule l'adresse quitte la
  page. On reste dans le portefeuille : pas de mot de passe à retaper.
- La page des pools : un lien « Robinet d'essai » et une phrase, sur un réseau d'essai
  seulement.
- Les phrases des refus sont les mêmes sur la page et dans le portefeuille : une seule
  source (`TAP_JS`).

## L'installer sur le serveur du testnet

Une fois le testnet en HTTPS (`deploy/testnet-rsvm-https.sh`), en root :

```
bash deploy/testnet-robinet.sh
```

Le script crée la clé du robinet dans le dossier de la passerelle publique du testnet, lui
envoie sa réserve depuis la monnaie d'essai du réseau, inscrit le robinet dans la
configuration de la passerelle (`"faucet": {"key", "amount", "per_client", "per_day"}`),
relance la passerelle et fait laisser passer `POST /faucet` par le site du testnet. Il
vérifie à la fin qu'une demande arrive bien jusqu'au nœud par le nom du site.

| Variable | Défaut | Sens |
|---|---|---|
| `ROBINET_DON` | 20 | RGC d'essai par don |
| `ROBINET_RESERVE` | 10000 | RGC d'essai gardés sur la clé du robinet |
| `ROBINET_PAR_CONNEXION` | 3 | dons par connexion et par jour |
| `ROBINET_PAR_JOUR` | 100 | dons par jour, en tout |

- **Remettre la réserve à niveau** : relancer la même ligne. Rien n'est refait en double.
- **Fermer le robinet** : `bash deploy/testnet-robinet.sh fermer` (la clé et ce qui reste
  de la réserve sont gardés).
- Une mise à jour (`deploy/testnet-rsvm.sh`) garde le robinet ouvert. Une remise à zéro
  (`RSVM_RESET=1`) l'emporte avec l'ancienne chaîne, et le dit : il se rouvre par la même
  ligne.

## Limites connues

- Quelqu'un qui dispose de beaucoup de connexions différentes peut prendre jusqu'au total
  du jour (100 dons, soit 2 000 RGC d'essai) et priver les autres pour la journée. Il ne
  peut rien prendre de plus, et ces pièces ne valent rien. Si cela arrive, baisser
  `ROBINET_PAR_JOUR` ou fermer le robinet.
- Les compteurs ne survivent pas à un redémarrage du nœud (voir plus haut).

## Tests

- `tests/test_robinet.py` : le robinet seul sur un réseau local en mémoire (chaque limite,
  l'horloge avancée par l'essai, la réserve, le refus sur un réseau réel, la configuration),
  puis les routes du nœud, jusqu'à une passerelle publique réelle derrière un proxy.
- `tests/test_page_robinet.py` : la page, le bouton du portefeuille et le lien de la page
  des pools dans un vrai navigateur, sur quatre validateurs et une passerelle.
- `tests/test_deploiement_testnet.py` : le site du mainnet reste inchangé ; le script du
  robinet se tient à l'écart du mainnet.
