// Vente de jetons — exemple REGAM Script (Aziz Mernissi)
// Le vendeur dépose des jetons natifs dans le contrat (un simple envoi de jetons à
// son adresse). Chacun peut alors en acheter à prix fixe en payant des REGAM ; le
// vendeur encaisse les REGAM, peut suspendre la vente et reprendre les jetons invendus.
contract Vente {
    storage seller: address;
    storage token: u256;          // l'identifiant du jeton vendu
    storage price: u256;          // prix d'une unité, dans la plus petite unité de REGAM
    storage limit: u256;          // unités au plus par acheteur (0 : sans limite)
    storage open: bool;
    storage sold: u256;
    map bought: address => u256;

    event Bought(buyer: address, units: u256, paid: u256);
    event Closed(unsold: u256);

    init(t: u256, p: u256, l: u256) {
        require(p > 0, "price must not be zero");
        seller = caller;
        token = t;
        price = p;
        limit = l;
        open = true;
    }

    // Payer un multiple exact du prix : on reçoit value / price unités.
    pub payable fn buy() -> u256 {
        require(open, "sale closed");
        require(value > 0 && value % price == 0, "pay an exact multiple of the price");
        let units = value / price;
        require(units <= token_balance(token, self), "not enough tokens left");
        if limit > 0 {
            require(bought[caller] + units <= limit, "limit per buyer reached");
        }
        bought[caller] += units;
        sold += units;
        token_send(token, caller, units);
        emit Bought(caller, units, value);
        return units;
    }

    // Le vendeur encaisse les REGAM reçus.
    pub fn collect() {
        require(caller == seller, "only the seller");
        transfer(seller, self_balance);
    }

    // Le vendeur arrête la vente et reprend les jetons invendus.
    pub fn close() {
        require(caller == seller, "only the seller");
        require(open, "sale closed");
        open = false;
        let left = token_balance(token, self);
        if left > 0 {
            token_send(token, seller, left);
        }
        emit Closed(left);
    }

    pub view fn remaining() -> u256 { return token_balance(token, self); }
    pub view fn units_sold() -> u256 { return sold; }
    pub view fn bought_by(who: address) -> u256 { return bought[who]; }
    pub view fn is_open() -> bool { return open; }
}
