# Payguard Circuits — build-prep RUNLOG

Session: 2026-12-05 (evening, CST). Scope: everything that does not need
mainnet funds. No deployments, no spending, deployer key untouched (only the
address line of deployer-wallet.txt was read: 0x8bB2886F055fe24c6146b1018420150b3a2286F8).

## Research

- Read VERIFY.md (event facts, anti-collision angle vs the teammate's
  ChipJobs: ours is pre-payment authorization, not bounty/escrow checks).
- Read the authoritative TAP-02 spec (TapeOutProtocol/TAPs, commit 527477ec):
  record formats (NAND 7 B, LATCH 4 B, REF 27 B + inputs), signal numbering,
  one-beat semantics, well-formedness rules with exact revert reasons,
  LSB-first packing, function selectors.
- Studied ViperX (github.com/ritesh59697/ViperX), the closest open-source
  prior art (deployed on X Layer mainnet 2026-11): gen_comparator.py
  (polarity-tracking constant comparator, JSON circuit format, saturating
  semantics), TapeOutSignal.sol, TapeOutGuardian.sol (factory.isCPU +
  circuitInfo validation pattern), deploy script (exact factory call flow),
  fork test report (real costs: 0.11 BEM + ~0.0054 OKB for 4 circuits).
- Noted the TAPs PR #84 "Policy Circuit Gate" design (community policy
  circuit: allow bit + reason bits) — independent validation of our shape;
  ours adds a real adder-based daily limit, a cooldown, and a gateway.

## Built

- `circuits/tap02.py` — TAP-02 codec + well-formedness checker + beat
  evaluator (stdlib only). Cross-validated against ViperX's published
  cooldown_ge netlist: decodes to exactly 42 gates and matches x ≥ 10 on all
  65,536 inputs.
- `circuits/policy_ref.py` — plain-Python reference policy semantics +
  reason-bit constants shared by generator, tests, contract, and demo.
- `circuits/policy.json` — demo policy (single 1000, daily 2500, cooldown
  60 s, categories {1,2,4,7}).
- `circuits/gen_policy.py` — ViperX-style generator: polarity comparator
  scan generalized to arbitrary signal lists, 9-NAND full adder + ripple
  carry, category mask decoder, combined-circuit composer. Emits
  single_le (38 gates), daily_le (184), cooldown_ge (39), category_in (49),
  policy_all (320) as ViperX-format JSON with packed replay vectors.
- `tests/test_equivalence.py` — independent equivalence suite (different
  seeds/case strategy than the generator): exhaustive for the three
  single-input circuits, boundary grids + carry patterns + randoms for
  daily/combined, saturation properties, TAP-02 codec checks (ViperX
  fixture, LATCH delay semantics, pack/unpack, five IllFormed rejections).
  **204,273 cases, 0 failures** (tests/test_output.txt).
- `contracts/` — ITapeOut.sol (factory/processor/transistor interfaces),
  TapeOutSignal.sol (saturating encoders, adapted from ViperX MIT),
  PayguardGateway.sol (fail-closed gateway: 4 evals or 1 combined eval,
  PaymentDenied(reasonBits) reverts, day-window + cooldown bookkeeping,
  owner-managed agents/circuits), MockERC20.sol (demo asset).
- `agent/src/demo.ts` — zero-dependency TypeScript demo (Node 24 type
  stripping): embeds a TAP-02 evaluator, replays the actual netlists,
  cross-checks every verdict against TS reference semantics, 10-proposal
  scenario covering every reason bit, saturation, and day rollover.
  Runs clean (agent/demo_output.txt). Optional viem-based on-chain quote
  path included, inert unless env vars are set.
- `BUILD.md` — exact tape-out runbook (factory calls in order, formulas for
  every cost, go-live checks) + the blocked-on-funding list.

## Bugs found and fixed during the build (both caught by the generator's own self-check)

1. Combined circuit v1 used two-gate identity buffers to place the five
   outputs last; TAP-02 outputs are the last nOut signals *consecutively*,
   so buffer gates interleaved into the output window. Fixed by making the
   final five gates produce the outputs directly, one gate each.
2. First fix attempt computed allow as NAND(NAND(a,b), NAND(c,d)) — that is
   (a&b) OR (c&d), not AND. Fixed with an explicit AND tree whose final
   inversion lands in the output window.

## Not done (by design / blocked)

- No deployment, no tape-out, no spending (funding gate — see BUILD.md).
- Contracts not compiled: no solc/forge in this environment; manual review
  only, flagged in RECHECK.md.
- Submission form URL/fields not captured (needs a real browser — parent
  agent). Demo video not recorded.

---

# Deploy session — 2026-12-05 (evening, CST)

Deployer funded with 0.05 OKB on X Layer mainnet (verified by balance
read). Foundry installed at ~/.foundry/bin (forge/cast 1.10.1); contracts
compiled with solc 0.8.24 (only lint warnings). All mainnet interactions
in this session were READ-ONLY; every state-changing call ran on a local
anvil fork of mainnet. No mainnet funds were spent.

## Live parameters read from mainnet

- factory.bem() = 0x60e62Efa9405d6873C5deaBD4E6CC91c25363952 (BEM, 8 dp)
- factory.deployFee() = 10,000,000 = **0.1 BEM**
- factory.cpuCount() = 486 (our processor will take index 486)
- gas price ≈ 0.02 gwei; deployer OKB balance = 0.05 OKB; BEM balance = 0

## BEM acquisition investigation (conclusion: bridge from BSC)

- TapeOut market 0xd89f358c…DD75DB: an EIP-1967 proxy to a UUPS listing
  marketplace (listingOf/delist/nextListingId/setPrice; initialized with
  the factory). Holds 0 BEM / 0 OKB — it does not sell BEM.
- DexScreener: no BEM pairs on any DEX. Uniswap V3 factory: not deployed
  on X Layer. WOKB = 0xe538905cf8410324e03A5A23C1c177a474D59b2b.
- BEM (X Layer) is a **LayerZero OFT**: endpoint
  0x1a44076050125825900e736c501f859c50fE728c, peers(30102/BSC) =
  0xa84b8d3893de6e9922f2b29be1e1b115845f5e72. That BSC adapter's token() =
  BSC BEM 0x5ce033b2bfca3af30b3e8c8457deaf776a8b695a and its
  peers(30274/X Layer) points back at the X Layer BEM — bridge path
  verified in both directions. Deployer has 0 BNB / 0 BEM on BSC, so this
  path needs BSC-side funding first (parent/user decision).
- Only sizable X Layer BEM holder found: the market's protocolWallet
  0x571d447f4f24688eC35Ccf07f1D6993655F6aF15 with 119.54512395 BEM
  (used as the fork-impersonation source for the rehearsal).

## Interface corrections proven on-chain (TAP-02 draft was wrong)

The factory/processor/token contracts are clone proxies delegating via a
beacon (logic addresses resolved on-chain). Decoding the real logic
contracts showed:

- transistors mint: **`mint(uint256,uint256)` = 0x1b2ef1ca**, value = 0,
  pulls mintPrice*count + protocolFee BEM via transferFrom. The draft's
  `mint(uint8,uint32)` reverts (unknown selector). Transistors are
  ERC1155; NAND kind = 0.
- tape-out function: **selector 0x7bd3ac1d**, calldata
  (bytes,uint16,uint16), value = TAPEOUT_FEE (0.0013 OKB). Its canonical
  name is not `tapeout`. Found by probing every unknown dispatcher
  selector of the processor logic with tape-out-shaped calldata.
  **No ERC1155 setApprovalForAll is required** (verified with approval
  revoked — the processor consumes the caller's transistors directly).
- stateful eval entry point is `step(uint256,bytes,bytes)` = 0xe8281a1a.
- ITapeOut.sol updated with all three corrections; contracts recompiled.

## Fork rehearsal (anvil fork of X Layer mainnet, from block ~77,706,226)

Deployer funded on the fork only (2 BEM from the impersonated
protocolWallet). Full runbook executed; every send was preceded by an
eth_call simulation from the deployer (captain's #210 discipline — it
caught both wrong-signature bugs above before any real call):

| step | tx (fork) | gas |
|---|---|---|
| approve BEM (deployFee) | 0x309f6ed3…1fe2422 | — |
| createCPU("Payguard Circuits","PGC",…,630,0) | 0xb78d6eb8…1e4e35 | 799,503 |
| processor (index 486) | 0xDf4C2852925495Ae4Ce86e30e3634b0107A20bBa | |
| transistors token | 0x01cB7FE36C232F90954Bb86d13Ba40CbF8BA8B90 | |
| approve BEM (mintCost 0.01 BEM) | 0x65b0186a…a0b59d | — |
| mint 630 NAND | 0xad214fd9…115e15 | 171,411 |
| tapeout single_le → id 1 | 0x4c4dedc7…8b1653 | 348,530 |
| tapeout daily_le → id 2 | 0xa27bc36d…1f5c6b | 727,630 |
| tapeout cooldown_ge → id 3 | 0xd9e685ae…3c2bc60 | 317,085 |
| tapeout category_in → id 4 | 0x7bfd8d3c…fd14d6d | 345,354 |
| tapeout policy_all → id 5 | 0xd74e07d8…0a74fe | 1,109,791 |
| MockERC20 deploy | 0xff963992…0438dc | 497,526 |
| PayguardGateway deploy | 0xef4d5712…7b1a | 1,420,986 |
| pay #1 (250, cat2) | 0xd8e28ae8…9a99ecb | 914,817 |
| pay #2 (800, cat4, after +61 s) | 0x22f94ca8…f0b8aa | — |

Fork addresses (deterministic; mainnet will differ because the real
cpuCount/nonce state differs): gateway
0xfb194dc49176c196d9d400b094cd09492a867c24, mock
0xa1cee19a095ff835855c78fefa0cca12ad6cc188.

Projected mainnet cost from the rehearsal: **0.11 BEM** (0.1 deployFee +
0.01 protocolFee, mintPrice = 0) and **≈ 0.0066 OKB** (5 × 0.0013 tape-out
fees + ~6.1M gas at 0.02 gwei ≈ 0.00013 OKB). Well inside the 0.05 OKB.

## Mainnet status: BLOCKED on BEM only

The deployer holds 0 BEM on X Layer and 0 BNB/BEM on BSC. The moment
≥ 0.11 BEM (≥ 0.5 recommended) reaches the deployer on X Layer, the whole
run is one command: `python3 deploy_mainnet.py` (this directory) — it
re-checks balances, re-reads every fee from the contracts, simulates
before every send, verifies every netlist hash/circuitInfo, and runs the
go-live checks (quote replay, deliberate denial, real pay).

---

# Mainnet session — 2026-12-05 (late evening, CST) — EXECUTED

The BEM blocker was resolved on X Layer itself; the BSC bridge path was
NOT used. The earlier "no X Layer pool" conclusion was wrong: it had
queried a wrong V3 factory address. The official Uniswap V3 factory on
X Layer is `0x4B2ab38DBF28D31D467aA8993f6c2585981D6804`, and its
**WOKB/BEM pool at fee tier 10000** is
`0x2CcF8aa17F5DF9Fb5D51C9de12135a913fF29f7A` (verified on-chain:
factory(), token0 = BEM 0x60e6…3952, token1 = WOKB, fee = 10000, live
liquidity; DexView/DexScreener index it as the BEM/WOKB pair).

## BEM swap (direct vs SwapRouter02, simulate-before-send throughout)

Script: `swap_bem.py` (results in swap_result.json). Router:
SwapRouter02 `0x4f0C28f5926AFDA16bf2506D5D9e57Ea190f9bcA` (official
Uniswap X Layer deployment). QuoterV2 quotes before choosing the size:
0.042 OKB → 0.4538 BEM, 0.040 → 0.4322, 0.038 → 0.4106. Chose 0.040
OKB in: ≥ 3.9× the 0.11 BEM hard requirement while keeping ~0.010 OKB
(≥ the 0.008 reserve) for the deploy run. MIN_OUT guard 0.41 BEM;
eth_call simulation returned exactly 43,218,843 before sending.

| step | tx | gas |
|---|---|---|
| WOKB.deposit (0.04 OKB) | 0xd837d832814821226c52c8250b8d4c20b02c60e08899030d950dddb844788965 | 49,054 |
| WOKB.approve(router) | 0x1eb58d27c9caddfbf4d1995d2e343293abc0e819713a073cc3574926b63f4415 | 46,073 |
| exactInputSingle WOKB→BEM | 0x96af0f869bb1746a8c91f6e5fd2bb5a384bf3a30658074bc6987e8c33c080207 | 125,441 |

Swap totals: spent 0.040004411360220568 OKB (incl. gas), received
**0.43218843 BEM** (exactly the quote). deploy_mainnet.py's OKB
precondition was adjusted 0.02 → 0.008 to match the fork-verified
projected deploy spend (~0.0066 OKB).

## Mainnet deploy run (`python3 deploy_mainnet.py`, deploy_result.json)

Preconditions at start: OKB = 9,995,588,639,779,432 wei, BEM =
43,218,843. Live reads: deployFee = 0.1 BEM, cpuIndex = 486,
TAPEOUT_FEE = 0.0013 OKB, mintPrice = 0, protocolFee = 0.01 BEM.

| step | tx | gas |
|---|---|---|
| approve BEM (deployFee) | 0xb86f086c3652a14002be5108dda8ea891f282db715d0d23749ef5bf9f34f5ba0 | 46,393 |
| createCPU("Payguard Circuits","PGC",…,630,0) | 0x4ae5c9b5a43dd4250e33deef038fc9d16c5f1ecfd9955fbe6a1c32ebab2d4b6d | 799,503 |
| processor (index 486) | 0xDf4C2852925495Ae4Ce86e30e3634b0107A20bBa | |
| transistors token | 0x01cB7FE36C232F90954Bb86d13Ba40CbF8BA8B90 | |
| approve BEM (mintCost 0.01 BEM) | 0x2a2cfab553e9f4a4369d859241fa0480245fc13f62bb55fc41b8c23ee7863276 | |
| mint 630 NAND | 0x3d442b467626d15baff69e5a0565c9e1fa0a742c1ada66b08a99ebc71718b918 | 171,411 |
| tapeout single_le → id 1 | 0x22d83f21fb953aded01edf88dc9dbe9db14a576acbec487711435a5205b8f056 | 348,530 |
| tapeout daily_le → id 2 | 0xed1de7d77f01045504615c780795bc86c21c59761843426f3ede0ab463561bff | 727,630 |
| tapeout cooldown_ge → id 3 | 0x91373e6a90fcacf60291265504fdd0f6d458499d84ebf152b687f7b95a75a118 | 317,085 |
| tapeout category_in → id 4 | 0xbac3438de1e1c5af1d1ec8c6537d7ec5d803e3af60364f083faae017d70f4274 | 345,354 |
| tapeout policy_all → id 5 | 0x0130b510d4eb02241c05597f7da5f449850eebf384c23b7cb87dd5e9faec2007 | 1,109,791 |
| MockERC20 deploy | 0x274c4fc5bce68f2da70b7e97efc570e9c1bd903e8efff3b570bef86b19df4ec4 | 862,695 |
| mint 1,000,000 PGD | 0xd193ca04c3ad772fd8e7707aa4fede32e70dd5e2163ca1d5e60864b523e948d1 | |
| PayguardGateway deploy | 0x3a8c8362885bfc65c8dd9c1a0217a1964dc28cd9ea9564a7bc28c7b65e630e73 | 2,397,783 |
| setAgent(deployer, true) | 0x9519f72b855ad85de63e60d57f204c660238fae82fbd9de381fc870a9dac5ba3 | |
| fund gateway float 10,000 PGD | 0x7065575307a1b5bb960dda6954bba59384821bd70446603c0f12465804ca7520 | |
| real pay(250, cat2) | 0x4ce07484024946035e928ccc3161adb0180399d4040484979647f8a72cb30d6d | 928,845 |

Gateway: 0x6a9e880704b9026bc2ef441450745f4f0e89dce5; mock:
0xe0c8bd1b9906eb5c2a3e0b619abf07fe986ff594. Every tape-out verified
in-run (keccak of on-chain netlist == local file; circuitInfo exact).
Go-live: quote replay 10/10 vs reference semantics; deliberate denial
pay(1200, cat2) reverted PaymentDenied(1); real pay moved 250 PGD,
spentToday = 250, post-pay quote(800, cat4) = reasons 4 (cooldown).
Independent post-run reads re-confirmed: isCPU = true, cpuCount = 487,
circuitInfo(5) = 56/5/0/320, spentToday = 250. See RECHECK.md round 3.

## Final balances / total spend

- OKB: 0.05 → **0.003330170131159977** (swap leg 0.040004411360220568
  incl. gas; deploy leg 0.006665418508619455)
- BEM: 0 → **0.32218843** (acquired 0.43218843; spent exactly 0.11 =
  deployFee 0.1 + protocolFee 0.01, mintPrice 0)

Remaining: demo video + submission form (parent agent). No funds
returned (per instructions).
