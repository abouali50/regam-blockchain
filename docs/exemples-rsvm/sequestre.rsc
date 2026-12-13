// Séquestre — exemple REGAM Script (Aziz Mernissi)
// L'acheteur dépose le prix ; il est versé au vendeur quand l'acheteur (ou l'arbitre)
// le libère, ou rendu à l'acheteur si l'arbitre (ou le vendeur) l'annule.
contract Sequestre {
    storage buyer: address;
    storage seller: address;
    storage arbiter: address;
    storage price: u256;
    storage step: u256;          // 0 créé, 1 payé, 2 libéré, 3 remboursé

    const CREATED: u256 = 0;
    const FUNDED: u256 = 1;
    const RELEASED: u256 = 2;
    const REFUNDED: u256 = 3;

    event Funded(buyer: address, amount: u256);
    event Released(seller: address, amount: u256);
    event Refunded(buyer: address, amount: u256);

    init(b: address, s: address, a: address) {
        buyer = b;
        seller = s;
        arbiter = a;
    }

    pub payable fn deposit() {
        require(caller == buyer, "only the buyer");
        require(step == CREATED, "already funded");
        require(value > 0, "nothing sent");
        price = value;
        step = FUNDED;
        emit Funded(caller, value);
    }

    pub fn release() {
        require(step == FUNDED, "already settled");
        require(caller == buyer || caller == arbiter, "only the buyer or the arbiter");
        step = RELEASED;
        transfer(seller, price);
        emit Released(seller, price);
    }

    pub fn refund() {
        require(step == FUNDED, "already settled");
        require(caller == arbiter || caller == seller, "only the arbiter or the seller");
        step = REFUNDED;
        transfer(buyer, price);
        emit Refunded(buyer, price);
    }

    pub view fn state() -> u256 {
        return step;
    }
}
