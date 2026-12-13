// Coffre — exemple REGAM Script (Aziz Mernissi)
// Tout le monde peut y déposer des REGAM (un appel sans données suffit) ;
// seul le propriétaire, fixé au déploiement, peut retirer.
contract Coffre {
    storage owner: address;
    storage total: u256;
    map deposits: address => u256;
    event Deposit(from: address, amount: u256);
    event Withdraw(to: address, amount: u256);

    init(o: address) {
        owner = o;
    }

    receive {
        deposits[caller] += value;
        total += value;
        emit Deposit(caller, value);
    }

    pub fn withdraw(amount: u256) {
        require(caller == owner, "not owner");
        require(amount <= self_balance, "not enough");
        transfer(caller, amount);
        emit Withdraw(caller, amount);
    }

    pub view fn deposited(who: address) -> u256 {
        return deposits[who];
    }

    pub view fn stats() -> u256 {
        return total;
    }
}
