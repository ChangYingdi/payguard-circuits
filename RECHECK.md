# Payguard Circuits — RECHECK

## Round 1 (2026-12-05, self-check by the builder)

Scope: netlist correctness (the part that cannot be patched after tape-out),
codec fidelity to TAP-02, demo consistency, contract review.

### 1. Equivalence tests — PASS

`python3 tests/test_equivalence.py` → **204,273 cases, 0 failures**
(full output: tests/test_output.txt). The suite loads the generated JSON
files from disk and uses independent case generation (different seeds and
strategy from the generator's built-in self-check):

| circuit | coverage |
|---|---|
| single_le | exhaustive, all 65,536 inputs |
| cooldown_ge | exhaustive, all 65,536 inputs |
| category_in | exhaustive, all 256 inputs |
| daily_le | 3,246 cases: boundary grid around both limits, sums landing on dailyLimit ± 2 for many splits, carry-heavy bit patterns (0xAAAA/0x5555/0xFFFF/0x8000…), 3,000 random |
| policy_all | 3,648 boundary+random cases, each checked twice: against reference semantics AND against the four single circuits |
| saturation | 504 property cases (oversized true amounts saturate and still fail ceilings; daily monotonicity) |

Generator-side self-check (separate run, seed 0): single/cooldown/category
exhaustive again, daily 7,556 vectors, combined 5,180 vectors — all matched
before the files were written.

### 2. Codec fidelity — PASS

- ViperX's published cooldown_ge netlist (real mainnet circuit) decoded by
  circuits/tap02.py: exactly 42 gates (matches their file), and evaluates to
  x ≥ 10 on all 65,536 inputs.
- LATCH one-beat delay semantics verified on a hand-built circuit.
- Pack/unpack LSB-first roundtrip; short-input lenient zero-fill matches
  TAP-02 §5.
- Five malformed netlists rejected with the spec's own reason strings
  (bad opcode, truncated record, NAND future signal, no outputs, LATCH d
  out of range).

### 3. Bugs the checks caught (fixed before this round closed)

1. Combined-circuit outputs misaligned (identity buffers interleaved into
   the TAP-02 output window) — caught by the generator self-check on its
   first run; fixed by emitting the five outputs as the final five gates.
2. De Morgan error in the allow AND-tree (computed OR of pairs) — caught by
   the same self-check on the next run; fixed, then the full suite passed.
   Lesson recorded: multi-output circuits need the output-window discipline
   spelt out in gen_policy.py comments.

### 4. Agent demo — PASS

`node agent/src/demo.ts` exits 0; all 10 proposals: circuit verdicts ==
reference semantics, and every intended reason bit is exercised (cooldown
only, daily only, single+daily, category ×2 incl. out-of-range code,
saturation, day rollover). Output saved to agent/demo_output.txt.

### 5. Contracts — reviewed, NOT compiled (open item)

- No solc/forge/cast exists in this environment, so PayguardGateway.sol,
  TapeOutSignal.sol, ITapeOut.sol, MockERC20.sol have had manual review and
  delimiter-balance checks only. **Compile + fork-test before any mainnet
  deploy** (constructor circuit validation makes a fork rehearsal cheap).
- Manual review notes: saturation encoder copied from ViperX's deployed
  library; gateway fails closed when unconfigured (deliberate divergence
  from ViperX's demo); denial path uses revert data, not events; CEI order
  in pay() (bookkeeping before transfer); day window = block.timestamp /
  1 days, matching the demo's simulated bookkeeping.
- Known simplification: `_evalBit` reports an unexpected eval-output length
  as BadCircuit — acceptable, since circuit shapes are validated at
  configuration time.

### Round 1 verdict

Netlists and off-chain stack: ready for tape-out. Remaining gates are
external: deployer funding (OKB + BEM), Solidity compile/fork rehearsal,
submission-form capture, demo video. See BUILD.md "Blocked on funding".

## Round 2 (2026-12-05, deploy session — on-chain verification on a mainnet fork)

Scope: compile the contracts, rehearse the complete tape-out runbook
against real mainnet state (anvil fork from block ~77,706,226), and verify
every on-chain artifact against the off-chain originals. The mainnet
replay itself is pending BEM funding (deployer holds 0.05 OKB, 0 BEM);
the fork rehearsal used fork-only BEM from an impersonated holder. All
checks below were executed against the fork, which runs the real factory /
processor / token logic contracts byte-for-byte.

### 1. Compile — PASS

forge 1.10.1, solc 0.8.24: PayguardGateway, TapeOutSignal, ITapeOut,
MockERC20 compile clean (lint warnings only: reentrancy-events,
arbitrary-send-eth on the owner-controlled withdraw/pay path,
unused-return on circuitInfo's gateCount — all reviewed, intended).

### 2. Interface truth vs the TAP-02 draft — 3 bugs found and fixed

The draft interface (round 1's ITapeOut.sol) was wrong in three places;
each was caught by eth_call simulation before any send (the #210 rule):

| item | draft | on-chain truth (selector-verified) |
|---|---|---|
| transistors mint | `mint(uint8,uint32)` | `mint(uint256,uint256)` = 0x1b2ef1ca, value = 0, BEM pulled via transferFrom |
| tape-out | `tapeout(bytes,uint16,uint16)` | selector **0x7bd3ac1d**, same calldata layout, value = TAPEOUT_FEE; canonical name unknown |
| stateful eval | `step(uint256,bytes)` + `beat(...)` | `step(uint256,bytes,bytes)` = 0xe8281a1a |

Also disproven: tape-out needs an ERC1155 `setApprovalForAll` first
(probed with approval revoked — succeeds; the processor consumes the
caller's transistors directly). ITapeOut.sol now documents all of this.

### 3. Netlist integrity after tape-out — PASS (5/5)

For every circuit, `keccak256(cpu.netlist(id))` equals the local file's
keccak and `circuitInfo(id)` matches the generated shape exactly:

| id | circuit | nIn/nOut/nState | gates (chain vs local) | keccak |
|---|---|---|---|---|
| 1 | single_le | 16/1/0 | 38 = 38 | match |
| 2 | daily_le | 32/1/0 | 184 = 184 | match |
| 3 | cooldown_ge | 16/1/0 | 39 = 39 | match |
| 4 | category_in | 8/1/0 | 49 = 49 | match |
| 5 | policy_all | 56/5/0 | 320 = 320 | match |

Gateway constructor validation (factory.isCPU + per-circuit circuitInfo)
accepted the processor and all five IDs — a wrong shape would have
reverted the deploy.

### 4. quote() vs the off-chain simulator — PASS (10/10)

The deployed gateway's `quote()` was replayed over all 10 demo proposals
in fresh state (spentToday = 0, lastPaidAt = 0). Every (allow, reasons)
pair equals the reference semantics used by tests/test_equivalence.py and
agent/src/demo.ts — including the saturation case (70,000 → reasons 3)
and the out-of-range category (16 → reasons 8). One nuance worth
recording: proposal #5 (1,200, cat 2) yields reasons **1** in fresh state
(single limit only); the demo script's sequential run shows 1|2 because
2,000 was already spent by then. State-dependent, both correct.

### 5. Live enforcement on the fork — PASS

- Deliberate denial: `pay(1200, cat2)` reverts with
  `PaymentDenied(1)` — exactly the bits `quote()` predicted (0x72ece22d…01).
- Real pay: `pay(250, cat2)` succeeds; recipient +250 PGD,
  spentToday = 250, PaymentExecuted emitted.
- Cooldown: immediately after, `quote(800, cat4)` → reasons 4; after
  advancing fork time 61 s, `pay(800, cat4)` succeeds; spentToday = 1,050,
  recipient balance = 1,050.
- Direct `processor.eval(5, …)` spot-checks (5 vectors, incl. a
  cooldown+daily double-failure) match the reference bit-for-bit.

### 6. Cost audit (projected mainnet, from fork gas)

BEM 0.11 total (deployFee 0.1 + protocolFee 0.01, mintPrice = 0);
OKB ≈ 0.0066 (5 × 0.0013 tape-out fees + ~6.1M gas ≈ 0.00013 OKB).
Budget guard holds: 0.05 OKB is ~7× the projected OKB spend.

### Round 2 verdict

The full pipeline is proven against real mainnet contracts; the only
remaining gate is BEM funding (≥ 0.11 BEM to the deployer on X Layer —
verified acquisition path: PancakeSwap on BSC → LayerZero OFT adapter
0xa84b8d3893de6e9922f2b29be1e1b115845f5e72 → X Layer; see BUILD.md).
Mainnet replay is a single command (`deploy_mainnet.py`) and must be
followed by a round-3 recheck of the real mainnet artifacts before the
submission form is filled.

## Round 3 (2026-12-05, deploy session — REAL mainnet artifacts)

Scope: acquire BEM on X Layer itself, execute the full runbook on
mainnet, and verify every artifact with independent post-run reads.

### 1. BEM acquisition — round 2's "no pool" conclusion CORRECTED

Round 2 checked a wrong V3 factory address and concluded no X Layer
pool exists. The official Uniswap V3 deployment on X Layer (factory
`0x4B2ab38DBF28D31D467aA8993f6c2585981D6804`) hosts a **WOKB/BEM pool
at fee tier 10000**: `0x2CcF8aa17F5DF9Fb5D51C9de12135a913fF29f7A`.
Verified on-chain before any spend: pool.factory() = the official
factory, token0 = BEM `0x60e6…3952` (the real TapeOut BEM), token1 =
WOKB, fee = 10000, live liquidity present. Swap executed directly
against SwapRouter02 `0x4f0C28f5926AFDA16bf2506D5D9e57Ea190f9bcA`
(no aggregator): WOKB.deposit → approve → exactInputSingle, each step
eth_call-simulated from the deployer first. Result: **0.04 OKB →
0.43218843 BEM, exactly the QuoterV2 quote** (swap tx
0x96af0f869bb1746a8c91f6e5fd2bb5a384bf3a30658074bc6987e8c33c080207).
The BSC→LayerZero bridge path is no longer needed.

### 2. Mainnet artifacts

| artifact | address |
|---|---|
| processor (index 486, "Payguard Circuits" / PGC) | 0xDf4C2852925495Ae4Ce86e30e3634b0107A20bBa |
| transistors token | 0x01cB7FE36C232F90954Bb86d13Ba40CbF8BA8B90 |
| MockERC20 (PGD) | 0xe0c8bd1b9906eb5c2a3e0b619abf07fe986ff594 |
| PayguardGateway | 0x6a9e880704b9026bc2ef441450745f4f0e89dce5 |

Circuit IDs: single_le = 1, daily_le = 2, cooldown_ge = 3,
category_in = 4, policy_all = 5 (630 NAND minted, tx
0x3d442b467626d15baff69e5a0565c9e1fa0a742c1ada66b08a99ebc71718b918).

### 3. Netlist integrity on mainnet — PASS (5/5)

During the run, after each tape-out, `keccak256(cpu.netlist(id))` was
compared against the local file and `circuitInfo(id)` against the
generated shape: all five match exactly (16/1/0/38, 32/1/0/184,
16/1/0/39, 8/1/0/49, 56/5/0/320). Independent post-run reads confirm:
`factory.isCPU(processor)` = true, `cpuCount` advanced 486 → 487,
`circuitInfo(5)` re-read = 56/5/0/320.

### 4. quote() vs the off-chain simulator on mainnet — PASS (10/10)

All 10 demo proposals replayed against the live gateway in fresh
state; every (allow, reasons) pair equals the reference semantics —
same table as round 2 §4, now on real mainnet contracts.

### 5. Live enforcement on mainnet — PASS

- Deliberate denial: `pay(1200, cat2)` reverts `PaymentDenied(1)`
  (revert data 0x72ece22d…01) — exactly the predicted bits.
- Real pay: `pay(250, cat2)` tx
  0x4ce07484024946035e928ccc3161adb0180399d4040484979647f8a72cb30d6d;
  recipient +250 PGD, spentToday = 250 (re-read independently after
  the run: still 250). Immediately after, `quote(800, cat4)` →
  reasons 4 (cooldown), as expected.

### 6. Cost audit (actual mainnet spend)

| leg | OKB | BEM |
|---|---|---|
| BEM swap (deposit + approve + swap, incl. gas) | 0.040004411360220568 | +0.43218843 acquired |
| deploy run (createCPU → go-live) | 0.006665418508619455 | 0.11 spent (0.1 deployFee + 0.01 protocolFee, mintPrice 0) |
| **final deployer balances** | **0.003330170131159977 OKB** | **0.32218843 BEM** |

Deploy-run OKB matches the round-2 projection (≈0.0066) to three
significant figures. Full tx list in RUNLOG.md (mainnet session) and
deploy_result.json.

### Round 3 verdict

Payguard Circuits is LIVE on X Layer mainnet: processor taped out,
five circuits verified byte-for-byte, gateway enforcing the policy
with real payments and real denials. Remaining work is off-chain:
demo video (≤ 3 min) and the submission form (fields already captured
in VERIFY.md; answers: processor / circuit IDs 1–5 / gateway above).
