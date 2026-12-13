// Multisignature 2 sur 3 — exemple REGAM Script (Aziz Mernissi)
// Trois signataires fixés au déploiement. Un paiement proposé par l'un d'eux part
// dès qu'il a deux approbations (la proposition compte comme la première).
contract Multisig {
    const THRESHOLD: u256 = 2;

    map signer: address => bool;
    storage count: u256;
    map dest: u256 => address;
    map amount: u256 => u256;
    map votes: u256 => u256;
    map done: u256 => bool;
    map approved: (u256, address) => bool;

    event Proposed(id: u256, to: address, amount: u256);
    event Approved(id: u256, by: address);
    event Executed(id: u256);

    init(a: address, b: address, c: address) {
        signer[a] = true;
        signer[b] = true;
        signer[c] = true;
    }

    receive { }

    pub fn propose(to: address, sum: u256) -> u256 {
        require(signer[caller], "not a signer");
        count += 1;
        dest[count] = to;
        amount[count] = sum;
        emit Proposed(count, to, sum);
        vote(count);
        return count;
    }

    pub fn approve(id: u256) {
        require(signer[caller], "not a signer");
        require(id >= 1 && id <= count, "unknown proposal");
        require(!done[id], "already executed");
        require(!approved[id, caller], "already approved");
        vote(id);
    }

    fn vote(id: u256) {
        approved[id, caller] = true;
        votes[id] += 1;
        emit Approved(id, caller);
        if votes[id] >= THRESHOLD {
            done[id] = true;
            transfer(dest[id], amount[id]);
            emit Executed(id);
        }
    }

    pub view fn approvals(id: u256) -> u256 {
        return votes[id];
    }
}
