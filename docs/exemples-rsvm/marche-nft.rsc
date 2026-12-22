// Marché de pièces uniques (NFT) — exemple REGAM Script (Aziz Mernissi)
// Le vendeur joint sa pièce à l'appel de sell() et fixe son prix : la pièce passe au
// contrat, qui la garde tant qu'elle est en vente. Chacun peut l'acheter au prix
// exact : la pièce va à l'acheteur et les REGAM au vendeur, dans la même transaction.
// Le vendeur peut la retirer de la vente et la reprendre tant qu'elle n'est pas vendue.
// Le contrat sert toutes les collections ; il ne prend aucune commission.
// Règle CONTRACT_NFTS (docs/RSVM.md, « Pièces uniques dans les contrats »).
contract MarcheNft {
    map seller: (u256, u256) => address;     // (collection, numéro) -> qui vend ; zéro : pas en vente
    map price: (u256, u256) => u256;         // prix, dans la plus petite unité de REGAM
    storage sales: u256;                     // ventes conclues

    event Listed(collection: u256, number: u256, seller: address, price: u256);
    event Sold(collection: u256, number: u256, buyer: address, price: u256);
    event Withdrawn(collection: u256, number: u256);

    // Mettre en vente la pièce jointe à l'appel.
    pub nft_payable fn sell(p: u256) {
        require(nft_in != 0, "join the piece to sell");
        require(p > 0, "price must not be zero");
        seller[nft_in, nft_number] = caller;
        price[nft_in, nft_number] = p;
        emit Listed(nft_in, nft_number, caller, p);
    }

    // Acheter : payer le prix exact. La pièce part à l'acheteur, les REGAM au vendeur.
    pub payable fn buy(c: u256, n: u256) {
        let s = seller[c, n];
        require(s != address(0), "not for sale");
        require(value == price[c, n], "pay the exact price");
        seller[c, n] = address(0);
        price[c, n] = 0;
        sales += 1;
        nft_send(c, n, caller);
        transfer(s, value);
        emit Sold(c, n, caller, value);
    }

    // Le vendeur retire sa pièce de la vente et la reprend.
    pub fn withdraw(c: u256, n: u256) {
        require(seller[c, n] == caller, "only the seller");
        seller[c, n] = address(0);
        price[c, n] = 0;
        nft_send(c, n, caller);
        emit Withdrawn(c, n);
    }

    pub view fn seller_of(c: u256, n: u256) -> address { return seller[c, n]; }
    pub view fn price_of(c: u256, n: u256) -> u256 { return price[c, n]; }
    pub view fn holder_of(c: u256, n: u256) -> address { return nft_owner(c, n); }
    pub view fn sold() -> u256 { return sales; }
}
