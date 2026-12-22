"""Transactions (account model), with the fields of the white paper, chapter 5.

Replay protection is two-fold: `chain_id` (other networks) and a strictly
sequential per-account `nonce` (same network). The transaction id is the hash of
the signed fields only, so nobody can change a tx id by tweaking the signature
(the malleability problem Bitcoin had before SegWit).

Kinds:
  TRANSFER  move coins
  STAKE     lock a deposit (needed to mine and to sit in the committee)
  UNSTAKE   release a deposit; it comes back after the unbonding period
  TICKET    a solved mining puzzle for the current epoch (see polw.py). Its
            sender may declare itself a candidate for the validator committee:
            only identities that run a validating node should, because a member
            that never votes weakens the committee.
  TOKEN_CREATE    creates a native token (tokens.py): `amount` is its whole supply,
                  credited to the sender; the payload describes it.
  TOKEN_TRANSFER  moves `amount` units of the token named by the payload (its id)
                  to `to`.
  TOKEN_MINT      the creator of an open token issues `amount` new units to `to`.
  TOKEN_BURN      the sender destroys `amount` units it holds of the token.
  TOKEN_CLOSE     the creator of an open token closes its issue, for good.
  COLLECTION_CREATE  creates a collection of unique pieces (nfts.py); the payload names it.
  NFT_MINT           the creator of an open collection adds a piece, owned by `to`.
  NFT_TRANSFER       the owner of a piece gives it to `to`.
  NFT_BURN           the owner of a piece destroys it.
  COLLECTION_CLOSE   the creator closes the collection, for good: no piece is added.
The token and collection kinds exist only where the rule TOKENS is active (upgrades.py):
elsewhere they are unknown transactions.
  CONTRACT_DEPLOY  creates a smart contract run by the RSVM (rsvm/): the payload holds
                   its init code, its runtime code and its constructor arguments;
                   `amount` is credited to the new contract. The fee above the block
                   fee is the gas the sender allows (rsvm/contracts.py).
  CONTRACT_CALL    calls the contract at `to` with the payload as call data and
                   `amount` sent along.
The contract kinds exist only where the rule CONTRACTS is active (upgrades.py).
  CONTRACT_CALL_TOKEN  calls the contract at `to` and joins units of one native token
                   to the call: they move from the sender to the contract in the same
                   transaction, and come back if the call fails. The payload is the
                   token id (32 bytes), the number of units (8 bytes, big-endian, not
                   zero), then the call data; `amount` is the REGAM sent along, as for
                   CONTRACT_CALL. Exists only where the rule CALL_TOKENS is active too.
  CONTRACT_CALL_NFT  calls the contract at `to` and joins one unique piece (nfts.py)
                   to the call: the piece goes from the sender to the contract in the
                   same transaction, and comes back if the call fails. The payload is
                   the collection id (32 bytes), the number of the piece (8 bytes,
                   big-endian, not zero), then the call data; `amount` is the REGAM
                   sent along. Exists only where the rule CONTRACT_NFTS applies.
"""
from __future__ import annotations

from .codec import CodecError, Reader, Writer
from .crypto import ADDR_LEN, HASH_LEN, PUB_LEN, SIG_LEN, ZERO_ADDR, KeyPair, address_from_pub, h, verify

TRANSFER, STAKE, UNSTAKE, TICKET = 1, 2, 3, 4
TOKEN_CREATE, TOKEN_TRANSFER, TOKEN_MINT, TOKEN_BURN, TOKEN_CLOSE = 5, 6, 7, 8, 9
KINDS = (TRANSFER, STAKE, UNSTAKE, TICKET)
COLLECTION_CREATE, NFT_MINT, NFT_TRANSFER, NFT_BURN, COLLECTION_CLOSE = 10, 11, 12, 13, 14
CONTRACT_DEPLOY, CONTRACT_CALL = 15, 16
CONTRACT_CALL_TOKEN = 17
CONTRACT_CALL_NFT = 18
TOKEN_KINDS = (TOKEN_CREATE, TOKEN_TRANSFER, TOKEN_MINT, TOKEN_BURN, TOKEN_CLOSE)
NFT_KINDS = (COLLECTION_CREATE, NFT_MINT, NFT_TRANSFER, NFT_BURN, COLLECTION_CLOSE)
ASSET_KINDS = TOKEN_KINDS + NFT_KINDS
# What runs code. CONTRACT_CALL_TOKEN is one of them only where the rule CALL_TOKENS
# applies, CONTRACT_CALL_NFT only where the rule CONTRACT_NFTS applies: check_static
# and apply_tx refuse them elsewhere as unknown kinds.
CONTRACT_KINDS = (CONTRACT_DEPLOY, CONTRACT_CALL, CONTRACT_CALL_TOKEN, CONTRACT_CALL_NFT)
CALL_KINDS = (CONTRACT_CALL, CONTRACT_CALL_TOKEN, CONTRACT_CALL_NFT)
CALL_TOKEN_HEAD = HASH_LEN + 8     # token id and units, before the call data
CALL_NFT_HEAD = HASH_LEN + 8       # collection id and number of the piece, before the call data
PUBLIC, HIDDEN = 0, 1          # payload_type: readable by all, or encrypted (Hidden Mode)
U64 = 1 << 64


class TxError(Exception):
    pass


class Transaction:
    __slots__ = ("chain_id", "kind", "sender_pub", "nonce", "to", "amount", "fee",
                 "payload_type", "payload", "signature", "_hash", "_sender")

    def __init__(self, chain_id: int, kind: int, sender_pub: bytes, nonce: int, to: bytes,
                 amount: int, fee: int, payload_type: int = PUBLIC, payload: bytes = b"",
                 signature: bytes = b"") -> None:
        self.chain_id = chain_id
        self.kind = kind
        self.sender_pub = sender_pub
        self.nonce = nonce
        self.to = to
        self.amount = amount
        self.fee = fee                    # the most the sender accepts to pay; the block's
        self.payload_type = payload_type  # fee is charged, never more
        self.payload = payload            # opaque to the chain when payload_type is HIDDEN
        self.signature = signature
        self._hash: bytes | None = None
        self._sender: bytes | None = None

    # ------------------------------------------------------------------ identity
    def signing_bytes(self) -> bytes:
        w = Writer()
        w.u32(self.chain_id).u8(self.kind).raw(self.sender_pub).u64(self.nonce)
        w.raw(self.to).u64(self.amount).u64(self.fee).u8(self.payload_type).var(self.payload)
        return w.done()

    @property
    def hash(self) -> bytes:
        if self._hash is None:
            self._hash = h(b"regam/tx", self.signing_bytes())
        return self._hash

    @property
    def sender(self) -> bytes:
        if self._sender is None:
            self._sender = address_from_pub(self.sender_pub)
        return self._sender

    # mining ticket fields (kind TICKET):
    # payload = epoch (8 bytes) | proof | candidate for the committee (1 byte)
    # proof, version 1: the puzzle nonce (8 bytes)
    # proof, version 2 (rule POLW2): puzzle nonce (8) | Equihash solution | beacon mode (1)
    #        | beacon value (32): see polw.py and beacon.py
    @property
    def ticket_epoch(self) -> int:
        return int.from_bytes(self.payload[:8], "big")

    @property
    def puzzle_nonce(self) -> bytes:
        return self.payload[8:16]

    @property
    def ticket_proof(self) -> bytes:
        return self.payload[8:-1]

    @property
    def ticket_candidate(self) -> bool:
        return self.payload[-1] == 1

    # a call that joins tokens (kind CONTRACT_CALL_TOKEN):
    # payload = token id (32 bytes) | units (8 bytes) | call data
    @property
    def call_token(self) -> bytes:
        return self.payload[:HASH_LEN]

    @property
    def call_token_amount(self) -> int:
        return int.from_bytes(self.payload[HASH_LEN:CALL_TOKEN_HEAD], "big")

    # a call that joins a unique piece (kind CONTRACT_CALL_NFT):
    # payload = collection id (32 bytes) | number of the piece (8 bytes) | call data
    @property
    def call_piece(self) -> bytes:
        return self.payload[:HASH_LEN]

    @property
    def call_piece_number(self) -> int:
        return int.from_bytes(self.payload[HASH_LEN:CALL_NFT_HEAD], "big")

    @property
    def call_data(self) -> bytes:
        """The call data of a contract call, with or without tokens or a piece."""
        if self.kind == CONTRACT_CALL_TOKEN:
            return self.payload[CALL_TOKEN_HEAD:]
        if self.kind == CONTRACT_CALL_NFT:
            return self.payload[CALL_NFT_HEAD:]
        return self.payload

    # ----------------------------------------------------------------- signature
    def sign(self, kp: KeyPair) -> "Transaction":
        if kp.public != self.sender_pub:
            raise TxError("signing key does not match sender")
        self.signature = kp.sign(self.hash)
        return self

    def verify_signature(self) -> bool:
        return len(self.signature) == SIG_LEN and verify(self.sender_pub, self.hash, self.signature)

    # ---------------------------------------------------------------- validation
    def check_static(self, params, tokens: bool = False, contracts: bool = False,
                     polw2: bool = False, call_tokens: bool = False,
                     contract_nfts: bool = False) -> None:
        """Checks that need no chain state. Raises TxError. `tokens` says whether the
        rule TOKENS applies at the height the transaction is checked for: without it
        the token kinds are unknown, as they were before the rule existed. `contracts`
        says the same for the rule CONTRACTS and the contract kinds, `polw2` for the
        rule POLW2 and the form of a ticket, `call_tokens` for the rule CALL_TOKENS and
        the call that joins tokens (it needs the two rules TOKENS and CONTRACTS too),
        `contract_nfts` for the call that joins a piece (State.nft_calls)."""
        if self.kind not in KINDS and not (tokens and self.kind in ASSET_KINDS) \
                and not (contracts and self.kind in CONTRACT_KINDS):
            raise TxError("unknown transaction kind")
        if self.kind == CONTRACT_CALL_TOKEN and not (call_tokens and tokens):
            raise TxError("unknown transaction kind")
        if self.kind == CONTRACT_CALL_NFT and not (contract_nfts and call_tokens and tokens):
            raise TxError("unknown transaction kind")
        if len(self.sender_pub) != PUB_LEN or len(self.to) != ADDR_LEN:
            raise TxError("malformed key or address")
        if len(self.signature) != SIG_LEN:
            raise TxError("malformed signature")
        if not 0 <= self.nonce < U64:
            raise TxError("nonce out of range")
        if not 0 < self.fee < U64:
            raise TxError("fee out of range")
        if self.payload_type not in (PUBLIC, HIDDEN):
            raise TxError("unknown payload type")
        if self.kind in CONTRACT_KINDS:
            # Code and call data are larger than any other payload; each kind has
            # its own limit (rsvm/contracts.py), checked here before anything else.
            from .rsvm.contracts import (MAX_CALLDATA, MAX_DEPLOY_PAYLOAD, ContractError,
                                         check_deploy_gas, parse_deploy)
            if self.payload_type != PUBLIC:
                raise TxError("a contract transaction is public")
            if not 0 <= self.amount <= params.max_supply:
                raise TxError("amount out of range")
            if self.kind == CONTRACT_DEPLOY:
                if self.to != ZERO_ADDR:
                    raise TxError("a deployment takes no recipient")
                if len(self.payload) > MAX_DEPLOY_PAYLOAD:
                    raise TxError("payload too large")
                try:
                    runtime = parse_deploy(self.payload)[1]
                    check_deploy_gas(self.payload, runtime)   # could never pay its own gas
                except ContractError as e:
                    raise TxError(str(e)) from e
            else:
                if self.to == ZERO_ADDR:
                    raise TxError("a call names the contract")
                if self.kind == CONTRACT_CALL_TOKEN:
                    if len(self.payload) < CALL_TOKEN_HEAD:
                        raise TxError("a call that joins tokens names a token and a number of units")
                    if self.call_token_amount == 0:
                        raise TxError("token amount out of range")
                if self.kind == CONTRACT_CALL_NFT:
                    if len(self.payload) < CALL_NFT_HEAD:
                        raise TxError("a call that joins a piece names its collection and its number")
                    if self.call_piece_number == 0:
                        raise TxError("pieces are numbered from 1")
                if len(self.call_data) > MAX_CALLDATA:
                    raise TxError("payload too large")
            return
        if len(self.payload) > params.max_tx_payload:
            raise TxError("payload too large")
        if self.kind == TICKET:
            if self.to != ZERO_ADDR or self.amount != 0:
                raise TxError("a ticket carries no recipient and no amount")
            if self.payload_type != PUBLIC or len(self.payload) != ticket_len(params, polw2) \
                    or self.payload[-1] > 1:
                raise TxError("malformed ticket")
            return
        if self.kind in NFT_KINDS:
            from .nfts import NftError, parse_collection, parse_piece, split_piece_id
            if self.amount != 0 or self.payload_type != PUBLIC:
                raise TxError("a collection or piece transaction is public and carries no amount")
            if (self.to == ZERO_ADDR) != (self.kind not in (NFT_MINT, NFT_TRANSFER)):
                raise TxError("adding or giving a piece names a recipient, and nothing else does")
            try:
                if self.kind == COLLECTION_CREATE:
                    parse_collection(self.payload)
                elif self.kind == NFT_MINT:
                    parse_piece(self.payload)
                elif self.kind == COLLECTION_CLOSE:
                    if len(self.payload) != HASH_LEN:
                        raise NftError("closing a collection names its id")
                else:
                    split_piece_id(self.payload)
            except NftError as e:
                raise TxError(str(e)) from e
            return
        if self.kind in TOKEN_KINDS:
            from .tokens import TokenError, parse_create
            if self.payload_type != PUBLIC:
                raise TxError("a token transaction is public")
            if self.kind == TOKEN_CLOSE:
                if self.amount != 0:
                    raise TxError("closing the issue of a token carries no amount")
            elif not 0 < self.amount < U64:
                raise TxError("token amount out of range")
            if self.kind == TOKEN_CREATE:
                if self.to != ZERO_ADDR:
                    raise TxError("a token creation takes no recipient")
                try:
                    parse_create(self.payload)
                except TokenError as e:
                    raise TxError(str(e)) from e
                return
            if len(self.payload) != HASH_LEN:
                raise TxError("a token transaction names a token id")
            if self.kind in (TOKEN_TRANSFER, TOKEN_MINT):
                if self.to == ZERO_ADDR:
                    raise TxError("a token transfer or issue names a recipient")
            elif self.to != ZERO_ADDR:
                raise TxError("destroying units or closing an issue takes no recipient")
            return
        if not 0 < self.amount <= params.max_supply:
            raise TxError("amount out of range")
        if self.kind == TRANSFER:
            if self.to == ZERO_ADDR:
                raise TxError("transfer to the zero address")
        elif self.to != ZERO_ADDR or self.payload:
            raise TxError("deposit transactions take no recipient and no payload")

    # ------------------------------------------------------------------ encoding
    def encode(self) -> bytes:
        return self.signing_bytes() + self.signature

    @classmethod
    def decode(cls, data: bytes) -> "Transaction":
        r = Reader(data)
        try:
            tx = cls(r.u32(), r.u8(), r.raw(PUB_LEN), r.u64(), r.raw(ADDR_LEN), r.u64(), r.u64(),
                     r.u8(), r.var(1 << 16), r.raw(SIG_LEN))
            r.end()
        except CodecError as e:
            raise TxError(f"malformed transaction: {e}") from e
        return tx


def transfer(kp: KeyPair, to: bytes, amount: int, nonce: int, fee: int, chain_id: int,
             payload: bytes = b"", payload_type: int = PUBLIC) -> Transaction:
    return Transaction(chain_id, TRANSFER, kp.public, nonce, to, amount, fee,
                       payload_type, payload).sign(kp)


def stake(kp: KeyPair, amount: int, nonce: int, fee: int, chain_id: int) -> Transaction:
    return Transaction(chain_id, STAKE, kp.public, nonce, ZERO_ADDR, amount, fee).sign(kp)


def unstake(kp: KeyPair, amount: int, nonce: int, fee: int, chain_id: int) -> Transaction:
    return Transaction(chain_id, UNSTAKE, kp.public, nonce, ZERO_ADDR, amount, fee).sign(kp)


def ticket_len(params, polw2: bool) -> int:
    """Bytes of a ticket's payload: version 1 before the rule POLW2, version 2 after."""
    if not polw2:
        return 17
    from .beacon import PART_LEN
    from .polw import proof_len
    return 8 + proof_len(params) + PART_LEN + 1


def ticket(kp: KeyPair, epoch: int, puzzle_nonce: bytes, nonce: int, fee: int,
           chain_id: int, candidate: bool = False) -> Transaction:
    """`puzzle_nonce` is the whole proof: the nonce (version 1), or what
    polw.make_proof returns (version 2)."""
    payload = epoch.to_bytes(8, "big") + puzzle_nonce + bytes([1 if candidate else 0])
    return Transaction(chain_id, TICKET, kp.public, nonce, ZERO_ADDR, 0, fee, PUBLIC,
                       payload).sign(kp)


def token_create(kp: KeyPair, supply: int, decimals: int, symbol: str, name: str, nonce: int,
                 fee: int, chain_id: int, is_open: bool = False) -> Transaction:
    from .tokens import create_payload
    return Transaction(chain_id, TOKEN_CREATE, kp.public, nonce, ZERO_ADDR, supply, fee, PUBLIC,
                       create_payload(decimals, symbol, name, is_open)).sign(kp)


def token_transfer(kp: KeyPair, token: bytes, to: bytes, amount: int, nonce: int, fee: int,
                   chain_id: int) -> Transaction:
    return Transaction(chain_id, TOKEN_TRANSFER, kp.public, nonce, to, amount, fee, PUBLIC,
                       token).sign(kp)


def token_mint(kp: KeyPair, token: bytes, to: bytes, amount: int, nonce: int, fee: int,
               chain_id: int) -> Transaction:
    return Transaction(chain_id, TOKEN_MINT, kp.public, nonce, to, amount, fee, PUBLIC,
                       token).sign(kp)


def token_burn(kp: KeyPair, token: bytes, amount: int, nonce: int, fee: int,
               chain_id: int) -> Transaction:
    return Transaction(chain_id, TOKEN_BURN, kp.public, nonce, ZERO_ADDR, amount, fee, PUBLIC,
                       token).sign(kp)


def token_close(kp: KeyPair, token: bytes, nonce: int, fee: int, chain_id: int) -> Transaction:
    return Transaction(chain_id, TOKEN_CLOSE, kp.public, nonce, ZERO_ADDR, 0, fee, PUBLIC,
                       token).sign(kp)


def collection_create(kp: KeyPair, symbol: str, name: str, nonce: int, fee: int,
                      chain_id: int) -> Transaction:
    from .nfts import collection_payload
    return Transaction(chain_id, COLLECTION_CREATE, kp.public, nonce, ZERO_ADDR, 0, fee, PUBLIC,
                       collection_payload(symbol, name)).sign(kp)


def nft_mint(kp: KeyPair, collection: bytes, to: bytes, nonce: int, fee: int, chain_id: int,
             digest: bytes = bytes(HASH_LEN), label: str = "") -> Transaction:
    from .nfts import piece_payload
    return Transaction(chain_id, NFT_MINT, kp.public, nonce, to, 0, fee, PUBLIC,
                       piece_payload(collection, digest, label)).sign(kp)


def nft_transfer(kp: KeyPair, collection: bytes, number: int, to: bytes, nonce: int, fee: int,
                 chain_id: int) -> Transaction:
    from .nfts import piece_id
    return Transaction(chain_id, NFT_TRANSFER, kp.public, nonce, to, 0, fee, PUBLIC,
                       piece_id(collection, number)).sign(kp)


def nft_burn(kp: KeyPair, collection: bytes, number: int, nonce: int, fee: int,
             chain_id: int) -> Transaction:
    from .nfts import piece_id
    return Transaction(chain_id, NFT_BURN, kp.public, nonce, ZERO_ADDR, 0, fee, PUBLIC,
                       piece_id(collection, number)).sign(kp)


def collection_close(kp: KeyPair, collection: bytes, nonce: int, fee: int,
                     chain_id: int) -> Transaction:
    return Transaction(chain_id, COLLECTION_CLOSE, kp.public, nonce, ZERO_ADDR, 0, fee, PUBLIC,
                       collection).sign(kp)


def contract_deploy(kp: KeyPair, runtime: bytes, nonce: int, base_fee: int, chain_id: int,
                    gas: int, init: bytes = b"", args: bytes = b"", amount: int = 0) -> Transaction:
    """Deploy a contract, allowing `gas` units of gas above the block fee `base_fee`.
    Raises ContractError before signing if no transaction could pay for it."""
    from .rsvm.contracts import check_deploy_gas, deploy_payload, fee_for_gas
    payload = deploy_payload(init, runtime, args)
    check_deploy_gas(payload, runtime)
    return Transaction(chain_id, CONTRACT_DEPLOY, kp.public, nonce, ZERO_ADDR, amount,
                       fee_for_gas(base_fee, gas), PUBLIC, payload).sign(kp)


def contract_call(kp: KeyPair, to: bytes, data: bytes, nonce: int, base_fee: int, chain_id: int,
                  gas: int, amount: int = 0) -> Transaction:
    """Call the contract at `to`, allowing `gas` units of gas above the block fee."""
    from .rsvm.contracts import fee_for_gas
    return Transaction(chain_id, CONTRACT_CALL, kp.public, nonce, to, amount,
                       fee_for_gas(base_fee, gas), PUBLIC, data).sign(kp)


def contract_call_token(kp: KeyPair, to: bytes, token: bytes, units: int, data: bytes, nonce: int,
                        base_fee: int, chain_id: int, gas: int, amount: int = 0) -> Transaction:
    """Call the contract at `to` and join `units` of the native token `token` to the
    call (rule CALL_TOKENS); `amount` is the REGAM sent along, as for contract_call."""
    from .rsvm.contracts import fee_for_gas
    if len(token) != HASH_LEN or not 0 < units < U64:
        raise TxError("a call that joins tokens names a token and a number of units")
    payload = token + units.to_bytes(8, "big") + data
    return Transaction(chain_id, CONTRACT_CALL_TOKEN, kp.public, nonce, to, amount,
                       fee_for_gas(base_fee, gas), PUBLIC, payload).sign(kp)


def contract_call_nft(kp: KeyPair, to: bytes, collection: bytes, number: int, data: bytes,
                      nonce: int, base_fee: int, chain_id: int, gas: int, amount: int = 0) -> Transaction:
    """Call the contract at `to` and join the piece `number` of `collection` to the call
    (rule CONTRACT_NFTS); `amount` is the REGAM sent along, as for contract_call."""
    from .rsvm.contracts import fee_for_gas
    if len(collection) != HASH_LEN or not 0 < number < U64:
        raise TxError("a call that joins a piece names its collection and its number")
    payload = collection + number.to_bytes(8, "big") + data
    return Transaction(chain_id, CONTRACT_CALL_NFT, kp.public, nonce, to, amount,
                       fee_for_gas(base_fee, gas), PUBLIC, payload).sign(kp)
