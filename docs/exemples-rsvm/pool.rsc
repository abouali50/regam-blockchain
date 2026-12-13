// Pool avec cadenas — REGAM Script (Aziz Mernissi)
// Un pool « un jeton natif contre des RGC » dont la liquidité est bloquée jusqu'à une
// date choisie par le créateur. Première étape d'une plateforme d'échange sur REGAM.
//
// 1. Le créateur déploie le contrat : il donne l'identifiant du jeton et la date de fin
//    du cadenas (un horodatage en millisecondes, comme `timestamp`).
// 2. Il envoie ses jetons à l'adresse du contrat (un simple envoi de jetons).
// 3. Il appelle open(tokens) en joignant ses RGC : le pool ouvre avec exactement
//    `tokens` jetons et ces RGC. Le premier prix est « RGC joints / tokens ».
// 4. Chacun peut acheter : buy(min_out) en joignant des RGC. Le prix suit la règle du
//    produit constant (x * y = k) ; 0,3 % de frais restent dans le pool.
// 5. Chacun peut revendre : sell(min_out) en joignant ses jetons à l'appel. Les jetons
//    et le paiement en RGC passent dans la même transaction : personne ne peut se
//    faire payer à la place du vendeur.
// 6. Avant la date, personne ne peut retirer la liquidité, pas même le créateur. Il
//    peut repousser la date (extend), jamais l'avancer.
// 7. Après la date, les achats s'arrêtent (pas de cadenas, pas d'achat), les ventes
//    restent possibles, et le créateur peut reprendre tout ce que le pool contient
//    (withdraw) : le pool est alors fermé.
//
// La vente demande la règle CALL_TOKENS (jetons joints à un appel, docs/RSVM.md) : ce
// contrat ne tourne que sur un réseau qui l'a. Voir docs/POOL.md.
contract PoolCadenas {
    storage creator: address;
    storage token: u256;            // l'identifiant du jeton natif du pool
    storage unlock_at: u256;        // fin du cadenas (ms) : repoussable, jamais avancée
    storage step: u256;             // 0 créé, 1 ouvert, 2 fermé
    storage reserve_rgc: u256;      // les RGC qui comptent dans le prix
    storage reserve_token: u256;    // les jetons qui comptent dans le prix
    storage opened_at: u256;        // moment de l'ouverture (ms), 0 avant
    storage trades: u256;           // nombre d'achats et de ventes
    storage volume: u256;           // RGC payés par les acheteurs, au total
    storage paid_back: u256;        // RGC payés aux vendeurs, au total

    const CREATED: u256 = 0;
    const OPEN: u256 = 1;
    const CLOSED: u256 = 2;
    const FEE: u256 = 30;           // 0,3 % : 30 pour 10 000
    const BASE: u256 = 10_000;
    const MIN_LIQUIDITY: u256 = 1_000;

    event Opened(tokens: u256, rgc: u256, until: u256);
    event Bought(buyer: address, paid: u256, tokens: u256);
    event Sold(seller: address, tokens: u256, rgc: u256);
    event Extended(until: u256);
    event Withdrawn(tokens: u256, rgc: u256);
    event Cancelled(tokens: u256, rgc: u256);
    event Recovered(tokens: u256, rgc: u256);

    init(t: u256, until: u256) {
        require(until > timestamp, "the lock must end in the future");
        creator = caller;
        token = t;
        unlock_at = until;
    }

    // Le créateur ouvre le pool : `tokens` jetons, déjà envoyés au contrat, et les RGC
    // joints à cet appel deviennent la liquidité, bloquée jusqu'à la fin du cadenas.
    // Le créateur écrit lui-même la quantité : des jetons envoyés au contrat par
    // quelqu'un d'autre ne peuvent pas changer le premier prix.
    pub payable fn open(tokens: u256) {
        require(caller == creator, "only the creator");
        require(step == CREATED, "already opened");
        require(timestamp < unlock_at, "the lock date has passed");
        require(tokens >= MIN_LIQUIDITY, "not enough tokens");
        require(value >= MIN_LIQUIDITY, "not enough RGC");
        require(token_balance(token, self) >= tokens, "send the tokens to the pool first");
        reserve_token = tokens;
        reserve_rgc = value;
        opened_at = timestamp;
        step = OPEN;
        emit Opened(tokens, value, unlock_at);
    }

    // Jetons reçus pour `paid` RGC, au prix du moment. Les arrondis vont toujours dans
    // le sens du pool : les frais vers le haut, les jetons vers le bas.
    view fn tokens_for(paid: u256) -> u256 {
        let fee = (paid * FEE + BASE - 1) / BASE;
        let net = paid - fee;
        return reserve_token * net / (reserve_rgc + net);
    }

    // Acheter des jetons avec les RGC joints à l'appel. `min_out` protège l'acheteur :
    // s'il recevrait moins (le prix a bougé entre-temps), tout est annulé et rendu.
    pub payable fn buy(min_out: u256) -> u256 {
        require(step == OPEN, "pool not open");
        require(timestamp < unlock_at, "lock ended: buying is closed");
        let out = tokens_for(value);
        require(out > 0, "amount too small");
        require(out >= min_out, "price moved: less than the minimum asked");
        reserve_rgc += value;
        reserve_token -= out;
        trades += 1;
        volume += value;
        token_send(token, caller, out);
        emit Bought(caller, value, out);
        return out;
    }

    // RGC reçus pour `sold` jetons, au prix du moment. Mêmes arrondis que pour un
    // achat : les frais vers le haut, les RGC vers le bas.
    view fn rgc_for(sold: u256) -> u256 {
        let fee = (sold * FEE + BASE - 1) / BASE;
        let net = sold - fee;
        return reserve_rgc * net / (reserve_token + net);
    }

    // Vendre au pool les jetons joints à l'appel. Ils arrivent et les RGC repartent
    // dans la même transaction ; si l'appel est refusé, les jetons reviennent au
    // vendeur. Seul le jeton du pool est accepté. La vente reste ouverte après la fin
    // du cadenas, tant que le pool n'est pas fermé : on doit toujours pouvoir sortir.
    pub token_payable fn sell(min_out: u256) -> u256 {
        require(step == OPEN, "pool not open");
        require(token_in == token, "wrong token");
        let out = rgc_for(token_value);
        require(out > 0, "amount too small");
        require(out >= min_out, "price moved: less than the minimum asked");
        reserve_token += token_value;
        reserve_rgc -= out;
        trades += 1;
        paid_back += out;
        transfer(caller, out);
        emit Sold(caller, token_value, out);
        return out;
    }

    // Le créateur repousse la fin du cadenas. Jamais plus tôt, jamais dans le passé.
    pub fn extend(until: u256) {
        require(caller == creator, "only the creator");
        require(step != CLOSED, "pool closed");
        require(until > unlock_at, "the lock can only be extended");
        require(until > timestamp, "the lock must end in the future");
        unlock_at = until;
        emit Extended(until);
    }

    // Après la fin du cadenas, le créateur reprend tout et le pool ferme.
    pub fn withdraw() {
        require(caller == creator, "only the creator");
        require(step == OPEN, "pool not open");
        require(timestamp >= unlock_at, "still locked");
        step = CLOSED;
        reserve_rgc = 0;
        reserve_token = 0;
        let t = token_balance(token, self);
        let r = self_balance;
        if t > 0 { token_send(token, creator, t); }
        if r > 0 { transfer(creator, r); }
        emit Withdrawn(t, r);
    }

    // Avant l'ouverture, rien n'est encore bloqué : le créateur peut renoncer et
    // reprendre ce qu'il a envoyé. Le contrat est alors fermé pour toujours.
    pub fn cancel() {
        require(caller == creator, "only the creator");
        require(step == CREATED, "already opened");
        step = CLOSED;
        let t = token_balance(token, self);
        let r = self_balance;
        if t > 0 { token_send(token, creator, t); }
        if r > 0 { transfer(creator, r); }
        emit Cancelled(t, r);
    }

    // Une fois le pool fermé, ce qui arriverait encore au contrat par erreur revient
    // au créateur : rien ne reste coincé.
    pub fn recover() {
        require(caller == creator, "only the creator");
        require(step == CLOSED, "pool not closed");
        let t = token_balance(token, self);
        let r = self_balance;
        if t > 0 { token_send(token, creator, t); }
        if r > 0 { transfer(creator, r); }
        emit Recovered(t, r);
    }

    // ------------------------------------------------ lectures (fiche de confiance)
    pub view fn owner() -> address { return creator; }
    pub view fn token_id() -> u256 { return token; }
    pub view fn unlock_time() -> u256 { return unlock_at; }
    pub view fn open_time() -> u256 { return opened_at; }
    pub view fn state() -> u256 { return step; }
    pub view fn locked() -> bool { return step == OPEN && timestamp < unlock_at; }
    pub view fn rgc_reserve() -> u256 { return reserve_rgc; }
    pub view fn token_reserve() -> u256 { return reserve_token; }
    pub view fn trade_count() -> u256 { return trades; }
    pub view fn total_paid() -> u256 { return volume; }
    pub view fn total_paid_back() -> u256 { return paid_back; }

    // Combien de jetons on recevrait maintenant pour `paid` RGC (0 si le pool ne vend pas).
    pub view fn quote_buy(paid: u256) -> u256 {
        if step != OPEN || timestamp >= unlock_at { return 0; }
        return tokens_for(paid);
    }

    // Combien de RGC on recevrait maintenant pour `sold` jetons (0 si le pool est fermé).
    pub view fn quote_sell(sold: u256) -> u256 {
        if step != OPEN { return 0; }
        return rgc_for(sold);
    }
}
