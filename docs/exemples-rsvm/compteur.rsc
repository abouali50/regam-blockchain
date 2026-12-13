// Compteur — exemple REGAM Script (Aziz Mernissi)
// Le même compteur que compteur.rasm, écrit en REGAM Script.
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
