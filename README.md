# Payguard Circuits

**A payment policy for AI agents, taped out as logic circuits on X Layer mainnet.**

An AI agent with a wallet will happily pay for things. The question is who
checks the payment *before* it leaves. Payguard Circuits turns the owner's
spending policy — per-payment limit, daily limit, cooldown between payments,
and an allowlist of counterparty categories — into NAND-gate circuits on a
TapeOut processor. A gateway contract evaluates the circuit before every
payment. If the circuit says no, the payment reverts with a reason bitmask
that says exactly which rule fired. The policy is not a config file on
someone's server; it is a circuit anyone can re-evaluate on-chain.

Built for the OKX X Layer **TapeOut Accelerate** hackathon. Everything below
is live on X Layer mainnet (chain ID 196) — addresses and transaction hashes
are the real ones.

## How it works

```
policy.json ──► gen_policy.py ──► NAND netlists (TAP-02)
                                       │  tape out via factory
                                       ▼
                        TapeOut processor (PGC, #486)
                          circuits 1–5 on X Layer mainnet
                                       ▲  eval(circuitId, inputs)
                                       │
agent ──► PayguardGateway.pay() ───────┘
              │ allow → transfer + bookkeeping (spentToday, lastPaidAt)
              └ deny  → revert PaymentDenied(reasonBits)
```

1. **Policy → circuits.** `circuits/gen_policy.py` compiles each rule into a
   NAND netlist in the TAP-02 format. Constants are baked into the gates:
   the single-payment rule is a 16-bit comparator, the daily rule is a real
   16-bit ripple-carry adder feeding a 17-bit comparison (so "amount +
   already spent today ≤ daily limit" is computed *inside* the circuit),
   the cooldown is a 16-bit ≥ comparator, and the category rule is a mask
   decoder. A fifth circuit, `policy_all`, composes all four and returns
   `allow` plus four reason bits in a single evaluation.
2. **Tape out.** The netlists are minted into a dedicated processor through
   the TapeOut factory: 630 NAND transistors minted, five `tapeout` calls,
   each verified in the same run (`keccak256` of the on-chain netlist equals
   the local file, `circuitInfo` matches the generated shape).
3. **Eval before pay.** `PayguardGateway.pay(to, amount, category)` encodes
   the request, calls `processor.eval()` on the policy circuits, and only
   transfers if every rule passes. Denials revert with
   `PaymentDenied(reasonBits)` — no silent failures, no off-chain oracle.
   `quote(agent, amount, category)` exposes the same decision read-only, so
   an agent can pre-flight a payment without spending gas.
4. **Bookkeeping stays in the gateway.** Circuits are stateless
   combinational logic; the gateway tracks `spentToday` (per UTC day) and
   `lastPaidAt` and feeds them into the circuit inputs. If the gateway is
   not configured with a valid processor and circuits, it fails closed —
   every payment reverts.

### Reason bits

| bit | value | meaning |
|-----|-------|---------|
| 0 | 1 | single-payment limit exceeded |
| 1 | 2 | daily limit exceeded |
| 2 | 4 | cooldown not yet met |
| 3 | 8 | counterparty category not allowed |

### Demo policy (the one taped out)

| parameter | value |
|---|---|
| single-payment limit | ≤ 1,000 |
| daily limit | ≤ 2,500 per UTC day |
| cooldown | ≥ 60 s between payments |
| allowed categories | 1 = services, 2 = compute, 4 = data, 7 = tools |

Amounts are whole units of the demo asset (PGD, a mock ERC-20). Limits are
16-bit; oversized amounts saturate the encoder and still fail the ceiling
instead of wrapping around.

## Live on X Layer mainnet

Factory: `0x1f09daefa827f02cbb40967cc91b259763760761`

| artifact | address |
|---|---|
| Processor "Payguard Circuits" (PGC, index 486) | `0xDf4C2852925495Ae4Ce86e30e3634b0107A20bBa` |
| Transistors token (630 NAND minted) | `0x01cB7FE36C232F90954Bb86d13Ba40CbF8BA8B90` |
| PayguardGateway | `0x6a9e880704b9026bc2ef441450745f4f0e89dce5` |
| MockERC20 (PGD, demo asset) | `0xe0c8bd1b9906eb5c2a3e0b619abf07fe986ff594` |

| circuit ID | name | inputs/outputs | NAND gates |
|---|---|---|---|
| 1 | `single_le` — amount ≤ single limit | 16 / 1 | 38 |
| 2 | `daily_le` — amount + spentToday ≤ daily limit | 32 / 1 | 184 |
| 3 | `cooldown_ge` — seconds since last pay ≥ cooldown | 16 / 1 | 39 |
| 4 | `category_in` — category on the allowlist | 8 / 1 | 49 |
| 5 | `policy_all` — all four rules, allow + reason bits | 56 / 5 | 320 |

Explorer: https://www.okx.com/web3/explorer/xlayer

### Evidence from the live run

- **Real payment:** `pay(250, category 2)` —
  tx `0x4ce07484024946035e928ccc3161adb0180399d4040484979647f8a72cb30d6d`.
  250 PGD moved, `spentToday` became 250.
- **Real denial:** `pay(1200, category 2)` reverts with
  `PaymentDenied(1)` — over the single-payment limit, exactly the bits
  `quote()` predicted beforehand.
- **Cooldown live:** immediately after the real payment,
  `quote(800, category 4)` returns reason 4 (cooldown).
- **Quote replay:** all 10 demo proposals replayed against the live gateway
  match the off-chain reference semantics 10/10.
- Full transaction list: `deploy_result.json` and `RUNLOG.md`
  (mainnet session). Independent post-run verification: `RECHECK.md`,
  round 3.

Total mainnet cost of the whole run: 0.11 BEM (0.1 processor deploy fee +
0.01 mint protocol fee) and ≈ 0.0067 OKB in tape-out fees and gas.

## Repository layout

| path | what |
|---|---|
| `circuits/` | TAP-02 codec + simulator (`tap02.py`), reference policy semantics (`policy_ref.py`), the generator (`gen_policy.py`), the demo policy (`policy.json`), and the five generated netlists (`*.json`) |
| `contracts/` | `PayguardGateway.sol` (eval-before-pay gateway), `TapeOutSignal.sol` (saturating input encoders), `ITapeOut.sol` (factory/processor/token interfaces, with the on-chain corrections documented), `MockERC20.sol` (PGD demo asset) |
| `agent/` | TypeScript agent demo — replays the actual netlists through an embedded TAP-02 evaluator over a 10-proposal scenario |
| `tests/` | Equivalence suite: generated circuits vs reference semantics |
| `deploy_mainnet.py` | The exact script that ran the mainnet deployment (re-reads every fee from the contracts, simulates before every send, verifies every netlist after tape-out) |
| `BUILD.md` | Tape-out runbook with the call sequence and cost formulas |
| `RUNLOG.md` / `RECHECK.md` | Build log and three rounds of verification notes, including the bugs the checks caught |

## Run it

Requirements: Python 3 (stdlib only) for circuits and tests, Node ≥ 22.6
for the agent demo (uses type stripping, no dependencies), Foundry if you
want to compile the contracts.

```bash
# 1. Equivalence tests — 204,273 cases, expect 0 failures
python3 tests/test_equivalence.py

# 2. Regenerate the netlists from the policy
python3 circuits/gen_policy.py        # writes circuits/*.json, self-checks first

# 3. Agent demo — 10 proposals through the taped-out netlists, offline
node agent/src/demo.ts                # expected output: agent/demo_output.txt

# 4. Contracts
forge build                           # solc 0.8.24
```

The demo scenario covers every denial reason: a payment inside all limits,
a cooldown violation that passes 31 seconds later, a payment over the
single limit, one that only breaks the daily limit, two rejected
categories (one off-list, one out of range), a saturating oversized
amount, and a next-day payment after the daily window rolls over.

## Notes and honest limitations

- The TAP-02 spec draft and the deployed contracts disagree in three
  places (transistor `mint` signature, the tape-out function selector, and
  the stateful `step` signature). `ITapeOut.sol` documents the
  selector-verified on-chain truth; every discrepancy was caught by
  `eth_call` simulation before any real transaction was sent.
- BEM (the TapeOut fee token) trades on X Layer against WOKB in the
  official Uniswap V3 deployment, pool fee tier 1% — that is where the
  0.43218843 BEM for this run came from (0.04 OKB in).
- PGD is a mock asset so the demo cannot hurt anyone; the gateway works
  with any ERC-20. The policy amounts in a production deployment would be
  scaled to the asset's decimals before generating the circuits.
- Circuits are immutable once taped out. Changing the policy means
  generating new netlists and taping out new circuit IDs, then pointing
  the gateway at them with `setCircuits` — the old circuits stay on-chain
  as an auditable history of what the policy used to be.

## License

MIT. `TapeOutSignal.sol` adapts the saturating-encoder pattern from the
ViperX project (MIT), credited in the file header.
