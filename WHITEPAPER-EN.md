# REGAM — White Paper v0.5

Draft of 12 December 2026, updated on 29 December 2026 · REGAM Blockchain project · English edition of `WHITEPAPER.md` (the French text is the reference)

Author: Aziz Mernissi

REGAM is an independent layer 1 blockchain with its own currency, REGAM Coin (one coin is one REGAM; symbol for amounts: RGC), capped at 1,000,000,000 units. It keeps the ideas of Bitcoin (a public ledger that cannot be altered, a currency distributed by mining) but replaces the race for computing power with light mining, a committee of validators that finalises a block every 2 seconds, and fixed fees close to zero. The figures in this document are design targets, to be validated by tests.

## 1. Summary

REGAM aims at a chain that is fast, low on energy and cheap, and that depends on no other blockchain (neither BSC nor Ethereum) and on no particular hosting provider. A VPS is only used for testing, like any computer that runs a node.

| Parameter | Target value |
| --- | --- |
| Currency | REGAM Coin — unit: the REGAM, symbol: RGC, 9 decimals |
| Total supply | 1,000,000,000 RGC, cap set in the code |
| Consensus | BFT validator committee + light mining (PoLW) |
| Block time | 2 seconds |
| Finality | 2 to 4 seconds, with no reorganisation |
| Target throughput | 1,000+ transactions/s on the v1 testnet |
| Fees | 0.0001 RGC fixed, capped under congestion |
| Signatures | ML-DSA-65 (NIST FIPS 204), post-quantum (chapter 17) |
| Encryption between nodes | hybrid X25519 + ML-KEM-768 (NIST FIPS 203) |
| Model | Accounts (not UTXO) |
| Tokens and unique pieces | native, with no contract: 0.1 RGC destroyed at creation (chapter 18) |
| Smart contracts | REGAM Smart Virtual Machine (RSVM), post-quantum; on the mainnet from block 1,247,401, around 5 January 2027 (chapter 19) |
| Privacy | Hidden Mode (chapter 8), added without changing the blocks |

## 2. Why REGAM: what changes compared with Bitcoin

Bitcoin is secure but slow and energy-hungry because its security comes from a computing race open to everyone. REGAM changes five choices: consensus, mining, finality, fees and the account model.

| Criterion | Bitcoin | REGAM (target) |
| --- | --- | --- |
| Block time | about 10 minutes | 2 seconds |
| Finality | probabilistic, about 6 blocks (1 hour) | immediate, with more than 2/3 of the committee's votes |
| Throughput | about 7 tx/s | 1,000+ tx/s (v1 testnet) |
| Mining | SHA-256, ASIC, open race | light puzzle with fixed difficulty, CPU |
| Energy | more than 100 TWh/year (rough estimate) | around 10 GWh/year with 10,000 nodes (chapter 4) |
| Fees | auction for block space, variable | fixed and tiny |
| Supply | 21 million BTC | 1 billion REGAM |
| Model | UTXO | accounts |
| Privacy | pseudonymous, everything is public | public + Hidden Mode |

## 3. Architecture

REGAM is organised in three layers, plus a wallet that is separate from the chain. The first security rule: the owner's private key never enters the blockchain, which only contains public keys and signatures.

| Layer | Role | Content |
| --- | --- | --- |
| Public | Order, integrity, validation | block hashes, timestamps, Merkle roots, committee signatures |
| Hidden | Privacy | encrypted data, private transactions, access permissions |
| Consensus | Agreement between nodes | BFT committee, mining tickets, finality rules |

The network has four types of participants.

| Type | Role |
| --- | --- |
| Validator | votes on blocks when it sits on the committee of the epoch |
| Full node | stores and verifies the whole history |
| Light node | only verifies the committee's signatures on headers (phone) |
| Light miner | produces one ticket per epoch with an ordinary PC; without a validator node, it does not sit on the committee |

### Shards (prepared, not yet activated)

The mainnet and the testnet run with a single shard; the code is ready for several. A shard is a full chain with its own committee; several shards that share the same currency process their transactions at the same time.

- The shard of an account is decided by its address.
- Every block and every vote carry the number of their shard.
- A transfer between two shards is debited at the origin, then credited at the destination on presentation of a numbered receipt and of the proof that it is in a final block.
- The block reward is divided by the number of shards, to keep the issuance schedule of chapter 6.

A local simulator runs several shards together on one machine. Chapter 16 proposes the coordination chain, the distribution of validators between shards and the security of each shard; no real shard will be built before this design is simulated and audited.

## 4. Consensus and light mining

Bitcoin does two things at once: it distributes the currency and it decides which block is valid. REGAM separates the two. A committee of validators finalises the blocks, and light mining is used to distribute the currency and to choose who may enter the committee.

### The BFT committee

- An epoch lasts 1,800 blocks, that is 1 hour.
- The candidates for the committee are the ticket holders who declare themselves candidates: only identities that run a validator node do so. A light miner without a node does not sit, and keeps its share of the ticket pool.
- Each tranche of 1,000 RGC locked by a candidate gives it one vote, up to 100 votes per identity. What weighs is the deposit, not the number of identities.
- As long as there are 201 candidates or fewer, all of them sit with all their votes: there is no draw, so no element of chance. Beyond that, 201 votes are drawn at random among all the candidates' votes.
- At each block, a proposer proposes and the committee votes in two rounds. The block is final with more than 2/3 of the votes (135 out of 201), so there is no fork as long as fewer than 1/3 of the votes are dishonest.
- The network tolerates fewer than 1/3 of votes that are down or dishonest. As soon as 1/3 of the votes stop voting, the chain stops instead of splitting. It only restarts when these votes return: an epoch is counted in blocks, so a blocked committee is not replaced after an hour.

A committee member that stops voting is set aside, without a fine. If it misses 300 blocks in a row, that is ten minutes, it leaves the committee at once and does not come back for one day (24 epochs); the duration doubles at each repeat, up to 30 days. Its deposit stays intact. The chain keeps this count itself: each block carries the votes that finalised the previous block, including those that arrived just after. Never more than 1/3 of the votes is set aside in the same epoch.

What an attacker must hold, as a share of the committee's votes:

| To… | It needs | What stops it |
| --- | --- | --- |
| stop the chain | 1/3 of the votes or more | it must lock in deposit half of what the honest validators have deposited |
| have two different blocks finalised | more than 1/3 of the votes, by voting twice | double voting can be proved: its deposit is confiscated |
| finalise a false block alone | more than 2/3 of the votes | it must lock more than twice the honest deposits |

Without a draw, these thresholds depend on no chance: an attacker that holds less than 1/3 of the candidates' deposits can neither stop the chain nor split it. With a draw, the protection depends on the size of the committee (chapter 11) and on a seed that nobody can choose (chapter 10).

### Light mining (Proof of Light Work, PoLW)

1. **Deposit**: lock at least 1,000 RGC (parameter to be adjusted), returned 21 days after leaving.
2. **Work**: solve a puzzle with fixed difficulty. Final version, in service on the mainnet since block 523,801, on 18 December 2026 (rule POLW2): **Equihash** (n = 96, k = 5), about one second and a few dozen MB on an ordinary PC, a little more on a phone, and **a few microseconds** to verify.
3. **Ticket**: only one ticket per identity and per epoch. More hardware does not give more tickets, so there is no ASIC race.
4. **Reward**: the epoch's pool is shared by deposit. Each valid ticket counts one share per 1,000 RGC its author still has locked when the epoch is paid: several identities earn nothing more than one with the same deposit (rule `DEPOSIT_SHARES`, `docs/PARTS-SELON-DEPOT.md`). On the mainnet, from block 682,201 (decision of 16 December 2026); before that block, each ticket had an equal share. Validators, who also mine with their validator deposit, receive a larger part of it: with the deposits of December 2026, about 86% of the miners' pool (figures and example in `docs/PARTS-SELON-DEPOT.md`).

The difficulty does not rise when the network grows: this is what keeps consumption low.

Limit seen on the testnet: with a memory-hard puzzle of the Argon2id or scrypt type, verifying a ticket requires redoing a full attempt, that is about 0.8 second and 256 MB. For 100,000 tickets per epoch, each validator would devote about 22 processor cores to it permanently. The network therefore first used a lighter puzzle (scrypt, 16 MB: 2 to 6 seconds to solve, about 45 milliseconds to verify), with at most 8 tickets per block, that is 14,400 per epoch.

The final version (rule POLW2) replaces scrypt with **Equihash**, a proof that is costly to produce but almost free to verify. The miner fills and sorts a list of 131,072 BLAKE2b hashes (Wagner's algorithm) to find 32 indices whose hashes cancel out; the node recomputes only 32 of them. Measured on 13 December 2026 in Python: 0.9 second to solve, 23 microseconds to verify, 2,000 times less than scrypt. A block may then carry 64 tickets, that is 115,200 per epoch: the target of 100,000 identities becomes reachable. The puzzle stays tied to the identity (its address) and to the epoch (its seed), and more hardware still gives no more tickets.

### Mining groups (optional)

For very slow devices, 2 to 5 people can form a group and share the work. On the memory-and-CPU puzzle of PoLW, a graphics card gives no advantage: the group is therefore only useful for devices too weak to solve a ticket alone.

- The group's puzzle is cut into parts; each member proves its part on its own device.
- The ticket's reward is shared according to the parts proved.
- Each member keeps its own identity and its own deposit. If a deposit were shared, the protection against fake identities would fall.
- The number of seats of the same group on the committee is capped (value to be set by simulation), so that a small cartel does not weigh too much.
- Planned for phase 2, after individual mining.

### Energy (estimate)

| Scenario | Assumption | Result |
| --- | --- | --- |
| Light miners | 100,000 identities × 10 s × 30 W per one-hour epoch | about 8.3 kWh per hour, 73 MWh/year |
| Nodes | 10,000 nodes × 100 W continuously | about 8.8 GWh/year |
| Bitcoin | order of magnitude, estimates vary | more than 100 TWh/year |

Even counting the nodes, REGAM would consume about 10,000 times less than Bitcoin. These figures are estimates to be confirmed by measurement on the testnet. The figure of 100,000 identities assumes a puzzle that is quick to verify: that is the case with Equihash (rule POLW2, at most 115,200 tickets per epoch); before this rule the cap is 14,400. With a puzzle of about one second instead of ten, the share of the light miners is ten times lower still.

## 5. Accounts, transactions and blocks

REGAM uses an account model: each address has a balance and a counter. It is simpler and faster than Bitcoin's UTXOs. The address is the 32-byte hash of the ML-DSA-65 public key (chapter 17).

### Transaction

| Field | Role |
| --- | --- |
| chain\_id | identifies the network, prevents replaying the transaction on another chain |
| from, to | addresses |
| amount | amount, in units of 10⁻⁹ REGAM |
| fee | fixed fee |
| nonce | account counter, prevents replay |
| payload\_type | public or hidden (chapter 8) |
| payload | content, in clear or encrypted |
| sender\_pub | sender's public key: one algorithm byte, then the ML-DSA-65 key (1,953 bytes) |
| signature | ML-DSA-65 (3,309 bytes), produced by the wallet |

### Block

| Field | Role |
| --- | --- |
| index, timestamp | position and date |
| previous\_hash | link to the previous block |
| tx\_root | Merkle root of the transactions |
| state\_root | state of the accounts after the block |
| proposer | validator that proposed the block |
| commit | signatures of more than 2/3 of the committee's votes |
| ticket\_root | root of the epoch's mining tickets |
| rsvm\_root | root of the contract receipts, from block 1,247,401 of the mainnet (chapter 19) |

Bitcoin's nonce field disappears: it was used for the computing race.

For speed, transactions that touch different accounts run in parallel, and signatures are verified in batches. A light node only needs the committee's signatures to verify a block.

## 6. The REGAM currency

The total supply is 1,000,000,000 RGC, set in the code of the genesis block: no function allows more to be created. With 9 decimals, the total fits in a 64-bit integer. The distribution below is a proposal to be adjusted.

### Distribution

| Share | % | REGAM | Rule |
| --- | --- | --- | --- |
| Mining and validation rewards | 60% | 600,000,000 | issued over more than 20 years, halved every 2 years |
| Ecosystem and development fund | 15% | 150,000,000 | linear release over 4 years |
| Founding team | 10% | 100,000,000 | 1 year locked, then 4 years linear |
| Network security reserve | 10% | 100,000,000 | deposits of the first validators |
| Community and liquidity | 5% | 50,000,000 | distribution to be defined |

### Issuance

A block lasts 2 seconds, that is 31,536,000 blocks every 2 years. The starting reward is about 9.51 RGC per block, halved every 2 years.

| Era | Years | Reward per block (RGC) | Issued (millions of RGC) | Cumulative (millions of RGC) |
| --- | --- | --- | --- | --- |
| 1 | 0 to 2 | 9.5129 | 300 | 300 |
| 2 | 2 to 4 | 4.7565 | 150 | 450 |
| 3 | 4 to 6 | 2.3782 | 75 | 525 |
| 4 | 6 to 8 | 1.1891 | 37.5 | 562.5 |
| 5 | 8 to 10 | 0.5946 | 18.75 | 581.25 |

After 10 years, 581.25 million REGAM are issued, that is 96.9% of the mining reserve; the full series tends towards 600 million without exceeding it. Each block reward is shared: 50% for the proposer and the committee, 50% for the ticket pool (the income of the light miners).

### Fees

- Fixed base fee: 0.0001 RGC per transfer, with a congestion surcharge capped at ×10.
- Until year 10, 50% of the fees are burned and 50% go to the validators; from year 10, all fees go to the validators, to offset the fall in rewards without touching the cap of 1 billion. The supply of 1 billion is therefore a cap that can go down.
- Strictly zero fees are not viable: without a cost, an attacker fills the blocks with useless transactions. Tiny, fixed fees block spam without penalising real users.

## 7. Security

No blockchain is "flawless". REGAM aims for defence in depth: several independent defences, so that a single failure (a key, a node, a bug) is not enough to break the network.

| Threat | Planned defence |
| --- | --- |
| Control of the committee (1/3 of the votes or more blocks, more than 1/3 can have two blocks finalised, more than 2/3 falsifies) | one vote per share of deposit, no draw up to 201 validators, deposits confiscated in case of double voting |
| Fake identities (Sybil) | votes and pool shares proportional to the deposit, minimum deposit, puzzle per identity, a single ticket per epoch |
| Double spending | immediate finality with more than 2/3 of the votes, account nonce |
| Transaction replay | chain\_id and nonce in every transaction |
| Spam | fixed fees, limit per account, capped block size |
| Isolation of a node (eclipse attack) | several seed nodes, varied outgoing connections, authenticated peers |
| DDoS on validators | proposer revealed only at the time of the block, sentinel nodes |
| Rewriting old history (long-range) | signed checkpoints, deposit withdrawal delay |
| Theft of a private key | key never in the chain, separate wallet, multi-signature, key rotation |
| Code bug | external audit, fuzzing tests, formal specification of the consensus, bug bounty, testnet before mainnet |
| Quantum computers | ML-DSA-65 signatures and hybrid ML-KEM-768 network encryption since version 0.9 of the code; no elliptic curve in what protects the funds; algorithm replaceable by vote (chapter 17) |

## 8. Hidden Mode

Hidden Mode is added at the level of transactions, not of blocks: the block remains a public structure that guarantees order and integrity, whether its content is in clear or encrypted.

- A transaction with `payload_type = hidden` contains encrypted data. The public layer verifies the signature, the fee and the nonce without reading the content.
- Envelope encryption: each record has its own symmetric key, encrypted separately for each authorised recipient. No single master key unlocks everything.
- A node of the network cannot read private data unless it is on the access list.
- Revocation and compromised key: key rotation without rewriting history.
- Next version: zero-knowledge proofs to verify a piece of information without revealing it.

Limit to know: metadata remains visible (who sends, when, size, fee). Only the content is hidden. A prototype of envelope encryption, permissions and key rotation already works in Python.

## 9. Roadmap

Each phase has an exit criterion: we only move to the next one when it is met. The core will be rewritten in Rust or Go from phase 2, because Python is for prototyping, not for reaching the target speed.

| Phase | Content | Exit criterion |
| --- | --- | --- |
| 0 | Local prototype in Python: block, chain, signed transactions, wallet | unit tests passing |
| 1 | Mini-network of 3 to 4 nodes (authority), throughput measurement | throughput measured and documented |
| 2 | BFT committee, PoLW tickets and mining groups on a closed testnet | 100+ simulated identities, failure of 1/3 of the validators tested |
| 3 | Hidden Mode | encryption and permissions tested |
| 4 | Public testnet, external audit, bug bounty | no critical flaw open |
| 5 | Genesis and mainnet | independent external validators in place |
| 6 | Shards (chapter 16): coordination chain, then two shards or more | design simulated and audited, at least 201 votes per shard, governance vote |

**State on 29 December 2026.** The mainnet was launched on 5 December 2026, before the criteria of phases 4 and 5 were met: no long public testnet, external audit or independent validator yet. It therefore runs in a private phase, with five validators all run by the founder; the public opening is planned with the RSVM, around 5 January 2027. Hidden Mode (phase 3) is not in the chain yet. Phase 6 places the shards after the mainnet, which starts with a single shard; the simulator and the testnet trials can advance during phases 2 to 4.

Two capabilities were added in December 2026 by rules with an activation height, without a fork: native tokens (chapter 18, mainnet at block 300,601) and the RSVM contract machine (chapter 19, mainnet at block 1,247,401, around 5 January 2027). The RSVM follows its own roadmap: v0 Python reference (done), v0.1 (root of the receipts in the header, done), v0.2 (simple language compiled to the machine, done), then v1 in Rust, tried on the test network. The height on the mainnet was decided on 19 December 2026, before the long public testnet period planned at first (chapter 19).

## 10. Limits and open questions

These points are the most important in the document: they say what this draft does not yet prove.

- **Security without energy.** Bitcoin's security comes from the energy spent. REGAM's would come from locked capital and from the committee. It is a different trust model, not a free version of the same one: it must be simulated and audited.
- **Resistance to fake identities.** The light puzzle alone does not provide it. It rests on the minimum deposit, whose amount is tuned by simulation.
- **Decentralisation at the start.** At the beginning there will be few validators and they will be known. The network only becomes decentralised when third parties run their own nodes. On 29 December 2026, the five validators of the mainnet, at three hosting providers, are all run by the founder.
- **Real speed.** A 2-second block depends on the latency between validators spread over several continents. On the mainnet, in December 2026, a block arrives about every 2.1 seconds, with five validators and few transactions. The announced throughput remains a target, not a measurement.
- **No guarantee of zero flaws.** The risk is reduced by audit, tests and bug bounty, without being able to cancel it.
- **Legal framework.** Creating, distributing or selling a token may be regulated depending on the country. A decentralised network does not exempt its founders (chapter 12). A specialised lawyer must validate this point before any public sale or listing.
- **Ticker name.** Verified on 13 November 2026: "RGC", the symbol of v0.2, is already used by other projects, including Ringcold and RGCoin (sources at the end of chapter 11). On 1 December 2026, the symbol had become "REGAM". Decision of 11 December 2026, taken with knowledge of these namesakes: the currency follows the Bitcoin model (name Bitcoin, unit "one bitcoin", symbol BTC). The name is **REGAM Coin**, each mined coin is called **one REGAM**, and the symbol for amounts is **RGC** (R and G from REGAM, C from Coin). A three-letter symbol is never unique; what identifies the currency is the name of the chain, REGAM, and its network identifier (7342). Registering the trademark remains to be examined with a lawyer before any public launch.
- **Cost of verifying tickets.** With a memory-hard puzzle, verifying a ticket costs as much as one attempt by the miner (chapter 4). Decision of 1 December 2026: the final puzzle is chosen before the public testnet (phase 4). Proposal of 13 December 2026, written in the code (rule POLW2): **Equihash**, a proof that is costly to produce and almost free to verify (about one second against 23 microseconds), and 64 tickets per block. Decision of 15 December 2026: on the mainnet the rule applies from **block 523,801** (first block of epoch 291), after the switch was rehearsed on a test network (`docs/MINAGE-V2.md`). The miners (program from version 0.9.2, web wallet, validators) produce both forms of ticket; a miner downloaded before that version stops at this block and must be replaced.
- **Committee size.** Decided on 1 December 2026: one vote per share of deposit, all candidates sit up to 201, then 201 votes are drawn at random (chapter 4). The figure of 201 remains to be confirmed by speed measurement on the testnet; 301 would be safer if the network supports it (chapter 11).
- **Silent seats.** A committee member that does not vote had no penalty until version 0.7 of the code. Decision of 1 December 2026: exclusion without a fine. A member that misses 300 blocks in a row (ten minutes) leaves the committee at once and does not come back for one day (24 epochs), doubled at each repeat, up to 30 days; its deposit is not touched. The code has applied the rule since version 0.8 (chapter 4). The threshold of 300 blocks and the duration of one day remain to be confirmed on the testnet.
- **Blocked committee.** If 1/3 of the votes stop voting, the chain stops and does not restart alone (chapter 4). Procedure written on 13 December 2026 (`docs/RELANCE.md`): first try to bring the members back; if they are lost for good, the operators publish a version that sets them aside, with no fine and their deposit intact, from the blocked block, and the remaining members restart the chain. There is no automatic restart: it could split the chain in two.
- **Seed of the draw.** Before the rule POLW2 it comes from the hash of the last block of the epoch, which its proposer can influence. Post-quantum verifiable random functions (VRF) are not mature yet; the proposal of 13 December 2026 (rule POLW2) uses only hash functions, like Ethereum's RANDAO: each miner commits once to the end of a hash chain (an "onion"), then its ticket of each epoch reveals the next value. Each value is fixed in advance: the miner can only show it or keep it back. The values of the epoch are combined in any order, and no block hash goes into the seed: a proposer can no longer steer it by changing its block. A limited influence remains: a miner can withhold its value (it then loses its share of the epoch's pool), and the proposers of the last blocks of an epoch can leave out a ticket that arrives at the very end; with k such choices an attacker picks the best of 2^k draws, nothing more. On the mainnet it applies from the same block as the puzzle (523,801).
- **Shards.** Chapter 16 proposes their design. It remains to be simulated, tested on the testnet and audited before anything is built.
- **Smart contracts.** The RSVM (chapter 19) activates on the mainnet at block 1,247,401, around 5 January 2027. Not all the conditions set at first are met: chapter 19 says which ones. A contract is code that nobody can correct once deployed: it is better to start with small values.

## 11. Correspondence with Nakamoto's paper

This table follows the sections of the [Bitcoin white paper](https://bitcoin.org/bitcoin.pdf), compared on 13 November 2026 with the version published on bitcoin.org. It shows where REGAM keeps Nakamoto's idea, where it changes it, and what the comparison requires adding.

| Nakamoto's section | Bitcoin's idea | Equivalent in REGAM |
| --- | --- | --- |
| 1. Introduction | replace trust with cryptography | same principle, with targets for speed, energy and fees |
| 2. Transactions | chain of digital signatures | accounts, nonce and ML-DSA-65 post-quantum signatures |
| 3. Timestamp Server | blocks dated and linked by hash | identical, with state\_root in addition |
| 4. Proof-of-Work | SHA-256 puzzle in an open race | light PoLW with fixed difficulty + BFT committee |
| 5. Network | the longest chain wins | immediate finality, no fork |
| 6. Incentive | block reward + fees | ticket pool + fixed fees, 50% of which are burned until year 10 |
| 7. Reclaiming Disk Space | pruning by Merkle tree | state pruning and snapshots |
| 8. Simplified Payment Verification | light node that verifies headers | light node that verifies the committee's signatures |
| 9. Combining and Splitting Value | multiple inputs and outputs | not applicable with the account model |
| 10. Privacy | anonymous public keys | Hidden Mode (chapter 8) |
| 11. Calculations | probability that an attacker catches up with the chain | to be redone: probability of a compromised committee (1/3 and 2/3) |

### What the comparison changes in REGAM

**1. Stricter honesty threshold.** Nakamoto's paper holds as long as honest miners have more than half of the computing power. A BFT committee requires more than 2/3 of honest votes in order not to block. As long as all validators sit (201 or fewer), this depends on no chance. Beyond that, the committee is drawn at random and its size matters: it blocks with 7 dishonest votes out of 21, 34 out of 101 or 67 out of 201. Probability that a randomly drawn committee is blocked, according to the share of deposits held by the attacker (binomial calculation, approximation):

| Attacker's share | 21 votes | 101 votes | 201 votes | 301 votes | 501 votes |
| --- | --- | --- | --- | --- | --- |
| 10% | 0.33% | less than 0.0001% | less than 0.0001% | less than 0.0001% | less than 0.0001% |
| 20% | 10.9% | 0.09% | 0.0006% | less than 0.0001% | less than 0.0001% |
| 25% | 25.6% | 3.2% | 0.50% | 0.055% | 0.0018% |
| 30% | 44.9% | 24.1% | 17.0% | 10.1% | 5.8% |

Reading: with 201 votes, an attacker that holds 20% of the deposits blocks fewer than one committee in 150,000, that is less than once in ten years; at 25%, one committee in 200; at 30%, no size protects. Finalising a false block alone (more than 2/3 of the votes) stays under 0.02% even with 21 votes, and becomes negligible beyond. Conclusion: a draw only protects if dishonest deposits stay clearly under 1/3. This is why REGAM only draws the committee at random when there are too many validators for all of them to sit.

**2. Light node too heavy.** In Nakamoto (section 8), a light node keeps the headers, about 4.2 MB per year. If a REGAM light node verified the committee's signatures at every block, it would have to read from 17 to 140 GB per year depending on the size of the committee (21 to 201 signers). Proposed solution: one checkpoint per epoch, where the outgoing committee signs the next committee, that is from 14 to 130 MB per year.

**3. Storage of full nodes.** At 1,000 transactions per second continuously, with 250 bytes per transaction (assumption), the history would grow by about 7.9 TB per year, against 0.8 TB at 100 transactions per second. State pruning (Nakamoto's section 7) becomes essential: only archive nodes keep everything.

**4. Network less tolerant of delays.** In Nakamoto, a node that misses a message retrieves the missing blocks later. A BFT committee must receive the votes in time, otherwise the chain stops. The timeouts must be tuned by tests between several countries.

**5. Incentives.** Nakamoto expects fees to take over when issuance stops. REGAM follows the same idea from year 10, and adds the confiscation of deposits in case of cheating.

Sources: [Bitcoin: A Peer-to-Peer Electronic Cash System (bitcoin.org)](https://bitcoin.org/bitcoin.pdf) · [Ringcold (CoinPaprika)](https://coinpaprika.com/coin/rgc-ringcold/) · [RGCoin (CoinRanking)](https://coinranking.com/coin/NkNUeNQN6JazV+rgcoin-rgc/historical-data?unit=weeks)

## 12. Responsibility of holders and conversion

REGAM Coin is neither issued nor guaranteed by an authority, but each person who holds it remains subject to the laws of their country.

- Each holder is responsible for their taxes and declarations in the country where they reside and in the one where they convert their REGAM.
- Conversion to other cryptocurrencies (USDT, BTC, ETH, BNB, SOL, TRX) or to state currencies (dollar, euro, pound sterling, Swedish krona, Moroccan dirham, Saudi riyal, UAE dirham, etc.) goes through third-party platforms, which apply their own rules: customer identification, anti-money-laundering, limits by country.
- The REGAM project operates no exchange platform. It guarantees neither convertibility, nor a price, nor liquidity. At launch, there is no market for REGAM Coin.
- For conversion to be possible, bridges to other chains or listings on platforms will be needed. Bridges between chains have been one of the most costly targets of attacks in crypto: they require a dedicated audit.
- A decentralised network does not, for all that, exempt the people who create and promote it: a US court ruled in 2023 that a DAO could be sued as a person ([source](https://blockchain.bakermckenzie.com/2023/06/13/court-holds-dao-may-be-sued-as-person-and-orders-the-shutdown-of-ooki-dao-website/)).
- This document is neither financial advice, nor an investment offer, nor a promise of gain.

### Commitments of the founding team

- The founding team declares its income, including income received in REGAM, and pays its taxes in its country of residence (for the founder: Morocco), according to the rules in force at that time.
- It follows the evolution of the laws on crypto-assets in its country. In Morocco, holding and exchanging cryptocurrencies has been prohibited since 2017 and a bill (no. 42.25) is in preparation: on 29 December 2026 it is neither adopted nor in force.
- No sale of REGAM, no fundraising and no listing request takes place before a written opinion from a competent lawyer.
- The providers that handle REGAM Coin (exchange platforms, bridges to other chains) are chosen among those that are licensed in their country.
- The legitimacy of REGAM Coin does not come from certification by a state, which does not exist for a currency: it comes from licences obtained by the providers, from independent security audits and from transparent governance.

## 13. Governance

Few rules are engraved forever; the rest is changed by a vote with a delay. The founder has no permanent power: his particular powers disappear at a date set in the code.

### Four levels of decision

| Level | Examples | Who decides | Threshold | Delay |
| --- | --- | --- | --- | --- |
| Engraved | cap of 1 billion REGAM, halving rule every 2 years, finality with more than 2/3, private key never in the chain | nobody: changing it amounts to creating a new chain | not applicable | not applicable |
| Critical | committee size, minimum deposit, cap on seats per group, amount of the fixed fee, burned share | holders of locked deposits, vote weighted by deposit | quorum 30%, approval 2/3 | 14 days between the vote and its application, at the start of an epoch |
| Ordinary | spending of the ecosystem fund, technical settings (network timeouts) | vote of the holders + 3-of-5 multi-signature for payments | quorum 20%, simple majority | 7 days |
| Emergency | security flaw | validator committee | 80% | 48 hours; the fix is public and expires after 30 days if it is not confirmed by a vote |

### The three phases of power

1. **Founding phase** (testnet, until launch): the team can change everything, and each change is documented publicly. On 29 December 2026 the project is still at this point: the governance vote described in this chapter is not in the code.
2. **Transition** (at most 24 months after genesis): a 3-of-5 multi-signature, with known members including independent ones, can only propose; it is the vote that validates.
3. **DAO**: the team's special keys are removed by the code at the planned date.

### Rules against abuse

- REGAM still locked by the release schedule (team, funds) do not vote.
- A change can only move a parameter by 25% at most per proposal, and at least 30 days separate two changes to the same parameter.
- Submitting a proposal costs 1,000 RGC, returned if participation reaches 10% (against spam).
- Nodes announce the version they apply. The last word remains with the node operators, who can refuse an update.
- On-chain governance does not replace a legal structure: the entity that holds the trademark, the code and the contracts is to be chosen with the lawyer (chapter 12).

### Known limits

- A vote weighted by deposit favours large holders.
- A person can split their deposit between several identities: a cap per identity does not prevent it.
- Vote buying and low participation are real risks.
- The thresholds (30%, 2/3, 14 days) are proposals to be tested by simulation and reviewed by a lawyer.

## 14. Simulations (first series)

The script `simulations/committee_sim.py` in the code repository recalculates these results. The exact calculation and the Monte Carlo simulation give the same figures as the table in chapter 11.

### Rule adopted: one vote per share of deposit

Version 0.2 gave one seat per identity, so that a large holder could not occupy several seats. But a seat then cost the minimum deposit, 1,000 RGC, whatever the deposit of the others. Example calculated with the testnet's code: against 21 honest validators that each locked 100,000 RGC, 11 fake identities were enough to stop the chain, and 43 to finalise a block alone.

| Voting rule | To stop the chain | To finalise a false block alone |
| --- | --- | --- |
| One seat per identity (v0.2) | 11,000 RGC | 43,000 RGC |
| One vote per share of deposit (adopted) | 1,050,000 RGC | 4,201,000 RGC |

Deposit that the attacker must lock, against 2,100,000 RGC of honest deposits, when all candidates sit. With one vote per tranche of 1,000 RGC, splitting a deposit between several identities changes nothing: only the share of the deposits counts.

### Cost of an attack by fake identities

To hold 1/3 of the votes against 100,000 honest votes, 50,000 votes are needed, for example 50,000 identities at the minimum deposit.

| Minimum deposit | Locked capital | Share of supply | Computing work per epoch |
| --- | --- | --- | --- |
| 100 RGC | 5,000,000 RGC | 0.5% | about 139 processor hours |
| 1,000 RGC | 50,000,000 RGC | 5% | about 139 processor hours |
| 10,000 RGC | 500,000,000 RGC | 50% | about 139 processor hours |

The computing work is almost free for an attacker: security against fake identities therefore rests on the locked deposit, and only if REGAM Coin has real value. A deposit of 100 RGC is too low; 1,000 RGC is a starting minimum to be readjusted according to the real price.

## 15. Findings from the testnet (December 2026)

Writing and running the testnet (versions 0.5 and 0.6 of the code), then rereading its rules, brought out nine points that version 0.2 of this document (13 November 2026) did not describe or described badly. Version 0.3 carries them into the chapters concerned; this chapter keeps the trace of each finding and of what remains to be decided.

| Point | Chapters corrected in v0.3 | What remains to be decided |
| --- | --- | --- |
| 1. Verifying a ticket costs as much as solving it | 4 and 10 | Decided on 15 December 2026: Equihash (rule POLW2), on the mainnet from block 523,801 |
| 2. A miner without a node must not sit on the committee | 3, 4 and 10 | Nothing: exclusion without a fine, applied by the code since version 0.8 (chapters 4 and 10) |
| 3. The testnet still used the ticker "RGC" | 10 | Nothing: decision of 11 December 2026, the symbol is "RGC" (name REGAM Coin, unit "one REGAM") |
| 4. Shards were not described | 3, 9, 10 and 16 | Validate the design of chapter 16 by simulation and audit |
| 5. A block is final with more than 2/3 of the votes, not "from 2/3" | 2, 4, 5, 7, 11, 13 and 14 | Nothing |
| 6. Two final blocks are possible with a little more than 1/3 of the votes | 4, 7 and 11 | Nothing: double voting already costs the deposit |
| 7. One seat per identity made a seat too cheap | 4, 7, 10, 11 and 14 | Confirm the size of 201 by measurement on the testnet |
| 8. A blocked committee does not restart alone | 4 and 10 | Nothing: procedure written on 13 December 2026 (`docs/RELANCE.md`) |
| 9. The proposer can influence the seed of the draw | 4 and 10 | Decided on 15 December 2026: hash-onion seed (rule POLW2), on the mainnet from block 523,801 |

### 1. Verifying a ticket costs as much as solving it

Chapter 4 plans a memory-hard puzzle of 256 MB, and its energy estimate counts 100,000 identities per epoch. With this type of puzzle, a node that verifies a ticket must redo a full attempt: about 0.8 second and 256 MB per ticket on the test machine.

One processor core therefore verifies about 4,500 tickets per hour. For 100,000 tickets per one-hour epoch, each validator would have to devote about 22 cores to it permanently.

At that time the testnet used a lighter puzzle: scrypt (same family as Argon2id) with 16 MB, 2 to 6 seconds to solve it, about 45 milliseconds to verify it. It accepted 8 tickets per block at most, that is 14,400 per epoch.

Carried in v0.3 to chapters 4 and 10. To decide: replace the puzzle with a proof that is costly to produce but quick to verify, or keep a cap on tickets per epoch. The figure of 100,000 identities in chapter 4 depends on this choice. Decision of 1 December 2026: we follow the roadmap, and this choice is made before the public testnet (phase 4). Proposal of 13 December 2026: Equihash, a proof that is quick to verify (rule POLW2, chapters 4 and 10).

### 2. A miner without a node must not sit on the committee

Version 0.2 drew the committee at random among all ticket holders. But a light miner that has no node would be drawn without ever voting. As soon as these silent seats exceed one third of the committee, the chain stops: a local trial of the testnet stopped for this reason.

Rule adopted in the code: each ticket states whether its author is a candidate for the committee, and only identities that run a validator node declare themselves candidates. The draw is made among the candidates. Light miners keep their share of the pool.

Carried in v0.3 to chapters 3 and 4. One question remained (chapter 10): a committee member that stopped voting kept its seat until the next draw, without penalty. Decision of 1 December 2026: exclusion without a fine. The code has applied it since version 0.8: 300 blocks missed in a row, one day out of the committee, doubled at each repeat (chapters 4 and 10).

### 3. The testnet still used the ticker "RGC"

Version 0.2 noted in chapter 10 that "RGC" is already used by other projects and that another ticker had to be chosen. Yet the testnet displayed "RGC" everywhere: in the code, the status page and the documentation.

Carried in v0.3 to chapter 10. On 1 December 2026, the symbol had become "REGAM" (code from version 0.7). Decision of 11 December 2026: return to "RGC" as the symbol for amounts, on the Bitcoin / BTC model; the name remains REGAM Coin and one coin is called one REGAM. The code has displayed it since version 0.9.1, and so does this document.

### 4. Shards were not described in this document

Version 0.2 did not mention shards, although the testnet code (version 0.6) is prepared for them. A shard is a full chain with its own committee; several shards that share the same currency process their transactions at the same time.

What the code already contains:

- the shard of an account is decided by its address;
- every block and every vote carry the number of their shard;
- a transfer between two shards is debited at the origin, then credited at the destination on presentation of a numbered receipt and of the proof that it is in a final block;
- the block reward is divided by the number of shards, to keep the same issuance schedule.

A local simulator runs several shards together. With 4 shards and 20% of transfers between shards, total throughput reaches 3.5 to 4 times that of a single shard, with no REGAM created or lost. It is a simulation on a single machine, not a measurement on a network; the real testnet keeps a single shard.

Carried in v0.3 to chapters 3, 9 and 10. Chapter 16 proposes an answer to each of these questions:

- the coordination chain, which tells each shard which blocks of the others are final;
- the random draw that distributes the validators between the shards and rotates them;
- the security of each shard: with N shards, a shard committee is smaller, and corrupting it costs about N times less than corrupting the whole network;
- the transport of receipts from one shard to another;
- the sharing of fees with the destination shard, which today works without being paid;
- the move from a single shard to several on a running chain;
- the place of shards in the roadmap of chapter 9.

### 5. A block is final with more than 2/3 of the votes, not "from 2/3"

Version 0.2 said in chapter 4 that a block is final "from 2/3 of the votes", and its tables in chapters 11 and 14 counted that way: 14 votes out of 21. The code requires more than 2/3, that is 15 votes out of 21. This is the rule to keep: with exactly 2/3, an attacker that holds one third of the seats could have two different blocks finalised.

Consequence: when the size of the committee is a multiple of 3 (21 or 51 seats), one seat fewer is enough to block the chain, 7 instead of 8 out of 21. The blocking probabilities of v0.2 were therefore too low for these sizes; a committee of 101 is not concerned.

| Committee | Dishonest share | v0.2 | v0.3 (rule of the code) |
| --- | --- | --- | --- |
| 21 | 10% | 0.06% | 0.33% |
| 21 | 20% | 4.3% | 10.9% |
| 21 | 25% | 13.0% | 25.6% |
| 21 | 30% | 27.7% | 44.9% |
| 51 | 20% | 0.79% | 1.8% |
| 51 | 25% | 6.6% | 11.5% |
| 51 | 30% | 24.7% | 35.1% |

Probability that an epoch is blocked (binomial calculation). The script `simulations/committee_sim.py` gives both series: by default that of the code, and that of v0.2 with the option `--v02`.

Done in v0.3: chapters 2, 4, 5, 7 and 13 say "more than 2/3", and the tables of chapters 11 and 14 are redone with this rule. The size of the committee was reviewed the same day (point 7): at 21 seats, an attacker that holds 20% of the stakes already blocked about one epoch in ten.

### 6. Two final blocks are possible with a little more than 1/3 of the votes

Version 0.2 said that more than 2/3 of the committee is needed to falsify a block. That is true for an attacker alone. But two majorities of more than 2/3 always have members in common: 9 votes out of 21, 69 out of 201. If these common members are dishonest and vote twice, two different blocks can become final at the same height.

It is a known property of this type of consensus; it has not been reproduced on the testnet. The defence already exists: a double vote can be proved, and the code then confiscates the whole deposit. With a randomly drawn committee of 201 votes, an attacker that holds 20% of the deposits obtains these 69 votes less than once in 600,000.

Carried to chapters 4, 7 and 11, which now name this case.

### 7. One seat per identity made a seat too cheap

Version 0.2 gave one seat, and so one vote, to each identity on the committee. But creating a candidate identity costs the minimum deposit: 1,000 RGC. Against 21 honest validators with 100,000 RGC each, 11,000 RGC were enough to stop the chain and 43,000 RGC to take control of it (chapter 14).

Rule adopted on 1 December 2026 (chapter 4):

- one vote per tranche of 1,000 RGC locked, up to 100 votes per identity;
- up to 201 candidates, all sit: no draw, so no element of chance;
- beyond that, 201 votes are drawn at random among all the votes.

Limit to know: no rule makes the attack impossible. Without a draw, an attacker that holds less than 1/3 of the validators' deposits can neither stop nor split the chain. From 1/3, no consensus of this type resists.

The code has applied the new rule since version 0.7. This version changes the format of the chain: the testnet restarts from a new starting block.

### 8. A blocked committee does not restart alone

Version 0.2 spoke of the blocking "of one epoch (1 hour)". But an epoch is counted in blocks: 1,800 blocks. If 1/3 of the votes stop voting, no block is finalised any more, the epoch does not end and the committee is never replaced. The chain stays stopped until these votes return. A local trial of the testnet stopped in this way (point 2).

Changing the committee without a final block would risk splitting the chain. Recovery therefore goes through the return of the members, or through a restart decided by the node operators; this procedure has been written since 13 December 2026 (`docs/RELANCE.md`). The exclusion of silent members (point 2) changes nothing here: it counts absences in blocks, so it only acts while the chain is moving. It is one more reason not to draw the committee at random as long as all validators can sit.

Carried to chapters 4 and 10.

### 9. The proposer can influence the seed of the draw

The committee draw used as its seed the hash of the last block of the previous epoch. The validator that proposes this block chooses its content: it can try several versions and keep the one whose draw favours it.

At that date this changed nothing, since all candidates sit. But before activating the committee draw or the distribution between shards, the seed had to come from a value that nobody can choose, for example a verifiable random function (VRF).

Carried to chapters 4 and 10. Proposal of 13 December 2026: a seed made of the values revealed by the tickets (hash onions, rule POLW2), with no block hash (chapter 10); in service on the mainnet since block 523,801.

## 16. Shards: proposed design

Proposal of 1 December 2026: a coordination chain, and shards whose votes are distributed at random and change every day. It follows the usual scheme of sharded blockchains, and remains to be simulated, tested and audited before anything is built.

### Who does what

| Element | What it holds | Who validates it |
| --- | --- | --- |
| Coordination chain | the validators' deposits and candidacies, the draw, the distribution of votes between shards, the header of every final block of every shard, the accounts of each shard, governance | the committee of chapter 4 |
| Shard | the accounts of the addresses assigned to it, their transactions, the tickets of their light miners | the validators that have votes assigned to it |
| Relay | the transport of receipts and their proofs from one shard to another | any node: a relay cannot falsify anything |

### The rules

1. **Distribution.** All the validators' votes are distributed at random between the shards, in equal parts. A large validator has votes in several shards and follows all of them. Nobody chooses their shard.
2. **Rotation.** Every day (24 epochs), one third of the votes of each shard changes shard, at random. A validator has one epoch to synchronise before voting in its new shard.
3. **Size.** A shard only exists if it has at least 201 votes. The network therefore only opens one more shard when it has enough validators: 402 votes for two shards, 804 for four.
4. **Seed.** The distribution uses a seed that nobody can choose (chapter 10).
5. **Accounts of the shards.** The coordination chain adds up what each shard has received, issued and sent, and refuses a block that would take out more REGAM than the shard holds. A corrupted shard committee therefore cannot create currency for the others: the damage stays limited to the REGAM of its shard.
6. **Fees.** A transfer between two shards pays the base fee twice: one part for the origin shard, one part carried by the receipt for the destination shard.
7. **Number of shards.** It doubles each time (1, 2, 4, 8…): each shard is cut in two, without moving the accounts of the other shards. The move is decided by a vote of "critical" level (chapter 13) and applies at the start of an epoch, once all receipts on the way have been credited.

### A transfer between two shards

1. The origin shard debits the account and writes a numbered receipt in its block.
2. This block becomes final. Its header, which contains the root of the receipts, is written in the coordination chain.
3. A relay brings the receipt and its proof to the destination shard.
4. The destination shard verifies the proof against the header written, then credits the account. Receipts are credited once only, in the order of their number.

Target delay: three blocks, that is about 6 seconds. Steps 1, 3 and 4 already exist in the code and the simulator; step 2 is held there by a shared object, not by a real chain.

### Security of a shard

The committee of a shard always comes from a draw. Its security is therefore read in the table of chapter 11: with 201 votes, a shard resists an attacker that holds up to 20% of all deposits, not 25%. To resist 25%, about 500 votes per shard would be needed, so many more validators. A network with several shards is less safe than a single chain where all validators sit: that is the price of throughput.

### What this proposal does not yet settle

- the fast synchronisation of a validator that changes shard;
- the proof that a shard block is false, to punish a corrupted shard committee;
- the recovery of a blocked shard (chapter 10);
- the figures themselves (201 votes, rotation of one third per day, delay of 6 seconds): they come from reasoning, not from measurement.

## 17. Resistance to quantum computers (v0.4)

Decision of 5 December 2026: REGAM becomes post-quantum before the mainnet. Changing algorithm after launch is very difficult; it is the problem that Bitcoin and Ethereum will have to solve with billions at stake. REGAM settles it while there is still time.

### The threat

A sufficiently powerful quantum computer, with Shor's algorithm, would recover a private key from the public key for all elliptic curves (ECDSA, Ed25519, X25519) and for RSA. With Grover's algorithm, it only halves the security of hash functions. An attacker can also record encrypted traffic today in order to decrypt it later ("harvest now, decrypt later").

### What REGAM uses (code v0.9)

| Use | Before (v0.8) | Now (v0.9) | Why |
| --- | --- | --- | --- |
| Signing transactions | Ed25519 | ML-DSA-65 (NIST FIPS 204, security category 3) | finalised standard, quick to verify, based on lattices, with no elliptic curve |
| Committee votes and proposals | Ed25519 | ML-DSA-65 | a quantum attacker cannot vote in place of a validator |
| Encryption between nodes | X25519 alone | X25519 + ML-KEM-768 (NIST FIPS 203), Noise pattern "XXhfs" | recorded traffic stays secret; if ML-KEM fell one day, X25519 still protects |
| Identity of the nodes on the network | X25519 alone | X25519, plus an ML-DSA-65 proof signed inside the handshake (version 0.9.5) | passing oneself off as a node requires breaking both, **on two conditions**: the node requires the proof (setting `pinned` or `required`) and the peer's fingerprint was verified from its signed identity card. Without them, nothing more than before |
| Hashing (blocks, Merkle, addresses) | BLAKE2b-256 | unchanged | 128 bits of security even against Grover |
| Data encryption | ChaCha20-Poly1305 | unchanged | 256-bit key, resistant to quantum attacks |
| Addresses | 20 bytes | 32 bytes | a quantum preimage search stays out of reach (2¹²⁸ attempts) |

The implementations come from the `cryptography` library (version 48 or later, backed by OpenSSL). Nothing is invented in REGAM's code.

### Cryptographic agility

Each public key starts with a byte that designates its algorithm (today 0x01 = ML-DSA-65). A new algorithm receives a new byte: transactions, votes and blocks keep their form, and the change goes through a governance vote (chapter 13), with no destructive fork. The candidates being followed:

- **FN-DSA (Falcon, future FIPS 206)**: signatures about 5 times smaller. It is not yet finalised by NIST; it will only be proposed after its final publication.
- **SLH-DSA (FIPS 205)**: security based only on hashing, the most cautious, but signatures of 8 to 17 KB. An option for the most sensitive keys (DAO treasury, genesis keys).

### The price: size

| | Ed25519 (v0.8) | ML-DSA-65 (v0.9) |
| --- | --- | --- |
| Public key | 32 bytes | 1,953 bytes |
| Signature | 64 bytes | 3,309 bytes |
| Transfer transaction | ≈ 150 bytes | ≈ 5,330 bytes |
| Commit of a block, 201 votes | ≈ 28 KB | ≈ 680 KB |

Consequences in the v0.9 code:

- a block contains at most **1,000 transactions** (5,000 before), that is about 5.3 MB and 500 transactions per second **per shard**. Computation is not the bottleneck (about 10,000 transactions per second verified per node on 2 cores): it is the bandwidth between validators;
- a node's queue is brought down to 20,000 transactions (about 100 MB of memory).

The target of 1,000+ transactions per second of chapter 1 therefore goes through shards (chapter 16), or through the improvement below.

### What remains to be done

- **Public key only once per account.** Today, each transaction carries the sender's public key (1,953 bytes). The chain could keep it in the state after the first transaction, which would reduce the following transactions by about 36%.
- **Network keys of the nodes.** Up to version 0.9.3, a node proved its identity with its X25519 key alone: a quantum attacker could one day have passed itself off as that node during a live connection, without being able to read past traffic or to falsify a block, a vote or a transaction, all signed in ML-DSA-65. Since version 0.9.5, every node also proves an ML-DSA-65 key, with a signature bound to the handshake in progress (`docs/AUTHENTIFICATION-PQ.md`). **What this proof guarantees depends on the node's setting and on the initial verification of identities.** With the default setting (`learn`), a node still accepts a peer that presents only its X25519 key: the proof is exchanged and verified, but it adds no protection, since an attacker can do without it. It protects when two conditions are met: the node requires the proof from the nodes it knows (`pinned`), and the fingerprint of each peer was verified from its identity card, signed by the validator key the chain already knows. A fingerprint merely learned at the first connection rests on the trust granted that day. On the mainnet, none of this is in place: the validators are not updated, no fingerprint is verified. This proof has had neither a formal analysis nor an external audit; its trials took place on a single machine.
- **Audit.** These algorithms are younger than elliptic curves. No security is guaranteed forever: this is the reason for the cryptographic agility above, and the external audit of phase 4 must cover this part.

## 18. Native tokens and unique pieces (v0.5)

Decision of 9 December 2026, rules confirmed on the 10th: REGAM carries **tokens** (fungible) and **unique pieces** (NFTs) as native rules of the chain, with no contract. Creating a token on Ethereum or BSC requires deploying a program; on REGAM, it is a transaction, like a transfer. It is simpler, cheaper, and there is no code to audit for each token: the rules are those of the chain, the same for all.

| Rule | Decision |
| --- | --- |
| Creation | open to all, without permission; **0.1 RGC destroyed** per token or per collection, on top of the block fee (amount changeable later from a chosen block) |
| Quantity of a token | fixed by default; "open" only if the creator asks for it at creation; an open token can be closed, for good |
| Issuance | the creator alone, and only on an open token |
| Destruction | any holder can destroy what they hold; the total quantity goes down |
| Unique pieces | a collection (symbol, name); the creator adds pieces numbered 1, 2, 3…, designates their owner, and can close the collection forever |
| Content of a piece | fixed at creation, never changeable; a piece given away cannot be taken back |
| Destruction of a piece | by its owner only; its number is never given again |

Token balances and owners of pieces live in the state of the chain, under the same Merkle root as the accounts: a validator that cheated on a token would change the state root and would be rejected as for a false balance in RGC.

**Activation.** Rule `TOKENS` of the code (0.9.1), with an activation height: on the mainnet, **block 300,601** (first block of epoch 167); on a new network, from the first block. Before this block, these transactions are refused; after it, they are valid, without a fork or a new genesis. The four validators of that time and the public gateway moved to this version on 11 December; the mainnet has had five validators since 13 December.

Details in `docs/JETONS.md`.

## 19. REGAM Smart Virtual Machine (RSVM) (v0.5)

Decision of 11 December 2026: REGAM gets its own contract machine, the **REGAM Smart Virtual Machine**. Bitcoin has no programs; Ethereum introduced the EVM, which BNB Chain and others copied. The RSVM takes what the EVM does well (a 256-bit stack machine, a gas counter, a storage per contract, instructions known to existing tools) and changes what must be changed for REGAM.

### What is specific to REGAM

| Point | Choice | Why |
| --- | --- | --- |
| Signatures | `PQVERIFY` instruction: ML-DSA-65 verification inside a contract | a post-quantum multi-signature or escrow, with no elliptic curve |
| Hashing | `HASH` = BLAKE2b-256, the one of the whole chain | a single function everywhere |
| Native tokens | `TOKENBAL`, `TOKENSEND`: a contract reads and moves the tokens of chapter 18 | no parallel "contract token": a single kind of token on the chain |
| Reentrancy | forbidden by construction: a contract already being called cannot be called again | the class of flaws that emptied The DAO does not exist |
| Surface | no creation of a contract by a contract, no delegated call, no signed arithmetic in v0 | less code, fewer surprises; added only on real need |
| Deployable code | 24,576 bytes at most, 9,013 in practice in a v0 transaction | gas caps of the Python version |
| Failure | a transaction that fails is still included and paid, the state is not touched | nobody makes the validators work for free |

### Gas and fees

REGAM's fixed fees do not change. A contract adds the gas it consumes, at **1 nano-RGC per gas**: an ordinary call costs a few hundredths of a cent. Unused gas is not charged; the same share of the fees is destroyed as for any transaction. Caps of v0: 2 million gas per transaction, 8 million per block, measured so that the Python reference executes a full block in less than a third of the block time.

The price schedule is **numbered** (schedule no. 1). A network that has recorded contracts can no longer change a price in place, its history would stop replaying; any change will be a new number, under a rule with an activation height. Schedule no. 1 was set on 12 December 2026 after measurement: the cheap instructions cost eight times their EVM price, because the EVM assumes an interpreter fifty to a hundred times faster than Python. The Rust version will be able to lower this factor, by a rule.

### What is done (29 December 2026)

- The machine, the journaled host (a call that fails leaves no trace), contracts as transactions, an assembler, the API and the command line: version 0 in Python, the reference implementation.
- Two independent reviews by a second AI model, ten findings each, all verified in the code and corrected; frozen reference vectors (programs → outputs, gas, receipts, state root) that will serve as the oracle for the Rust version.
- A private testnet of four validators on one server, contracts active, where the example counter and vault run; a load measurement (12 December 2026): a block full of contracts executes in 199 to 331 ms depending on the node, the four nodes producing the same root of receipts. Since 13 December: the root of the receipts in the block header (v0.1), REGAM Script (v0.2) and native tokens joined to a call (rule `CALL_TOKENS`).

### The height on the mainnet, and what is not done

Decision of Aziz Mernissi of 19 December 2026: on the mainnet, the RSVM activates at **block 1,247,401** (first block of epoch 693, around 5 January 2027), with the rules `CONTRACTS`, `CONTRACT_RECEIPTS` and `CALL_TOKENS` (version 0.9.3.2, `docs/CONTRATS-MAINNET.md`). Before this block, contracts are refused there. Unique pieces in contracts (rule `CONTRACT_NFTS`) have no height on the mainnet. This document set five conditions before a height; here is where each one stands:

1. **v0.1**, the root of the receipts written in the block header: **done** (13 December 2026);
2. **v0.2**, a simple language (REGAM Script) compiled to the machine, with type checking: **done** (13 December 2026);
3. **public testnet** for several months, with a flaw-hunting campaign: **not met**. Contracts have run since 12 December 2026 on a test network operated by the team, that is a few weeks;
4. **replay of the real history of the mainnet** on the candidate version: **done** on 19 December 2026 on a copy of the mainnet;
5. **full review of the code** of the machine and a written decision of the author, with the height, published in advance: **partly met**. The decision is published and version 0.9.3.2 was reviewed by a second AI model, but no external audit has taken place.

A contract cannot be corrected once deployed, and a machine that diverges from one node to another breaks consensus. As long as conditions 3 and 5 are not met, a contract on the mainnet is to be considered experimental: put into it only what you accept to lose.

Full specification in `docs/RSVM.md`.
