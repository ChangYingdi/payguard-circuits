# Payguard Circuits — build & tape-out runbook

An AI-agent payment authorization layer on X Layer. The agent's spend policy
is compiled into TapeOut NAND netlists and taped out on a mainnet Processor;
`PayguardGateway` calls `processor.eval(...)` **before** moving any funds and
reverts with reason bits when the policy says no. Pre-payment authorization —
not post-hoc verification.

Policy (circuits/policy.json): single payment ≤ 1000, daily total ≤ 2500,
cooldown ≥ 60 s between payments, counterparty category ∈ {1, 2, 4, 7}.
Reason bits everywhere (circuit outputs, gateway revert data, demo):
1 = single, 2 = daily, 4 = cooldown, 8 = category.

## Circuits (generated, equivalence-proven — see RECHECK.md)

| # (tape-out order) | file | in/out | gates | netlist | semantics |
|---|---|---|---|---|---|
| 1 | circuits/single_le.json | 16/1 | 38 | 266 B | amount ≤ 1000 |
| 2 | circuits/daily_le.json | 32/1 | 184 | 1,288 B | amount + spentToday ≤ 2500 (16-bit adder + 17-bit compare) |
| 3 | circuits/cooldown_ge.json | 16/1 | 39 | 273 B | secondsSinceLast ≥ 60 |
| 4 | circuits/category_in.json | 8/1 | 49 | 343 B | category ∈ {1,2,4,7}, codes ≥ 16 rejected |
| 5 (optional) | circuits/policy_all.json | 56/5 | 320 | 2,240 B | all four in one eval; outputs [allow, failSingle, failDaily, failCooldown, failCategory] |

Total transistors to mint: **310 NAND** (circuits 1–4) or **630** with the
combined circuit included. Regenerate after any policy change:

```
cd circuits && python3 gen_policy.py && cd ../tests && python3 test_equivalence.py
```

## Chain & contracts (X Layer mainnet only — no testnet deployment exists)

- Chain ID 196, RPC https://rpc.xlayer.tech, explorer https://www.okx.com/web3/explorer/xlayer
- TapeOut factory: `0x1f09daefa827f02cbb40967cc91b259763760761`
- BEM (transistor token): read live via `factory.bem()` — do not hardcode
- Deployer EOA (this project): `0x8bB2886F055fe24c6146b1018420150b3a2286F8`
- Reference processor (ViperX, do not reuse — deploy our own):
  `0xb57b56034e2dc25161e2512CfC40b24EA3bee1Fb`

## Tape-out steps (exact calls; mirrors ViperX's proven deploy script)

All calls from the deployer EOA. Amounts marked "read live" change; the
formulas are the stable part.

0. **Fund the deployer** (see "Blocked on funding" below): OKB for tapeout
   fees + gas, BEM for the processor deploy fee + transistor mint.
1. **Read live parameters**
   - `bem = factory.bem()`, `deployFee = factory.deployFee()`
   - `idx = factory.cpuCount()` (our processor's index, needed in step 3)
2. **Create the processor**
   - `bem.approve(factory, deployFee)`
   - `factory.createCPU("Payguard Circuits", "PGC", <story>, totalGates, mintPrice)`
     - `totalGates` = 310 (or 630 with the combined circuit)
     - `mintPrice`: use **0** (private processor; third-party mints into
       our transistor token are harmless — tapeout consumes the *caller's*
       transistors). ViperX's whole 158-gate run cost 0.11 BEM ≈ deployFee
       + protocolFee only, i.e. their effective mintPrice was ~0; an earlier
       note in this file quoting "630000000000000 wei BEM/gate" was a
       unit-scale error (BEM has 8 decimals) and is retracted.
     - `story`: one line, e.g. "AI-agent spend policy (single/daily limits,
       cooldown, category allowlist) as NAND circuits; a gateway contract
       evals them before every payment."
3. **Bind the processor**
   - `cpu = factory.cpuAt(idx)`; assert `factory.isCPU(cpu)`
   - `t = cpu.transistorsContract()`; assert it equals the address returned
     by `createCPU`
4. **Mint the transistors** (VERIFIED on a mainnet fork, 2026-12-05 — the
   TAP-02 draft signatures are wrong on both calls below)
   - `mintCost = t.mintPrice() * totalGates + t.protocolFee()` (read live;
     with mintPrice = 0 this is just the 0.01 BEM protocol fee)
   - `bem.approve(t, mintCost)`
   - `t.mint(uint256(t.NAND()), uint256(totalGates))` with **value = 0** —
     selector 0x1b2ef1ca. The draft's `mint(uint8,uint32)` reverts.
     The mint pulls mintCost BEM via transferFrom.
5. **Tape out the circuits, in table order** (IDs are sequential from 1)
   - `fee = cpu.TAPEOUT_FEE()` (observed 0.0013 OKB; read live)
   - the tape-out function's selector is **0x7bd3ac1d** (its canonical name
     is NOT `tapeout` — that name reverts). Call with raw calldata:
     `0x7bd3ac1d ++ abi.encode(netlistBytes, uint16 nIn, uint16 nOut)`,
     `msg.value = fee`. No ERC1155 approval is needed first: the processor
     consumes the caller's transistors directly (verified both ways).
   - simulate every call with eth_call from the deployer before sending.
   - after each: assert `keccak256(cpu.netlist(id)) == keccak256(local bytes)`
     and `cpu.circuitInfo(id)` matches (nIn, nOut, nState = 0, gateCount)
6. **Deploy the gateway** (contracts/PayguardGateway.sol, solc ≥ 0.8.24)
   - constructor `(factory, token, processor, 1, 2, 3, 4, combinedIdOr0)`
     - `token` = `address(0)` for a native-OKB float, or an ERC20 address
       (contracts/MockERC20.sol for the demo)
     - the constructor validates the processor via `factory.isCPU` and every
       circuit's shape via `circuitInfo` — a wrong ID reverts the deploy
7. **Configure & fund**
   - `gateway.setAgent(<agent address>, true)`
   - fund the float: send OKB to the gateway, or transfer ERC20 to it
8. **Go-live checks**
   - `gateway.quote(agent, amount, category)` for the demo scenario in
     agent/src/demo.ts — verdicts must match the offline run
     (agent/demo_output.txt)
   - one tiny real `pay()` from the agent account, plus one deliberately
     denied `pay()` (expect revert `PaymentDenied` with the right bits)

## Cost drivers (what actually costs money)

| item | currency | formula | observed reference (ViperX, 2026-11-16 fork) |
|---|---|---|---|
| processor deploy | BEM | `factory.deployFee()` (fixed) | 0.10 BEM total create+mint for 158 gates |
| transistor mint | BEM | `totalGates × mintPrice + protocolFee` | included above; re-read live |
| tape-out | OKB | `N_circuits × cpu.TAPEOUT_FEE()` | 4 × 0.0013 OKB |
| gas (all steps) | OKB | gasUsed × gasPrice | 12.4M gas ≈ 0.00025 OKB at 0.02 gwei |
| gateway deploy + config | OKB | gas | small; same order |

Budget to be safe: **≥ 0.02 OKB and ≥ 0.5 BEM** in the deployer wallet
(covers 630 gates at ViperX's mint price with margin). BEM's USD price is
volatile (≈ $0.89 in Nov 2026, spiked to $4.70) — re-price before funding.
The teammate's comparable full run cost ≈ $0.11 USD total.

## BEM acquisition (RESOLVED on X Layer, 2026-12-05 — supersedes the bridge plan)

An earlier draft of this section concluded there was no X Layer pool —
that was based on a wrong V3 factory address. The official Uniswap V3
factory on X Layer (`0x4B2ab38DBF28D31D467aA8993f6c2585981D6804`) hosts a
**WOKB/BEM pool, fee tier 10000**:
`0x2CcF8aa17F5DF9Fb5D51C9de12135a913fF29f7A` (token0 = BEM, token1 =
WOKB; verified on-chain). Buy directly with the deployer's OKB via
SwapRouter02 `0x4f0C28f5926AFDA16bf2506D5D9e57Ea190f9bcA`:
WOKB.deposit → approve → exactInputSingle (script: `swap_bem.py`).
Executed: 0.04 OKB → 0.43218843 BEM at the QuoterV2 quote. The
TapeOut market contract (0xd89f358c48a7B632c9845af2a02A32eB90DD75DB)
remains an NFT marketplace that holds no BEM, and the BSC → LayerZero
OFT bridge path (adapter 0xa84b8d3893de6e9922f2b29be1e1b115845f5e72,
dst eid 30274) stays a verified fallback. Needed on X Layer:
**0.11 BEM** total (deployFee 0.1 + protocolFee 0.01, mintPrice 0).

## Status (2026-12-05, mainnet session) — DEPLOYED ✅

1. **LIVE on X Layer mainnet** (2026-12-05): BEM bought on-chain with
   the deployer's OKB (see acquisition section above), then the full
   runbook executed via `deploy_mainnet.py`. Processor
   0xDf4C2852925495Ae4Ce86e30e3634b0107A20bBa (index 486), circuits
   1–5, gateway 0x6a9e880704b9026bc2ef441450745f4f0e89dce5; go-live
   checks all pass (quote 10/10, PaymentDenied(1), real pay). See
   RUNLOG.md mainnet session / RECHECK.md round 3. Final deployer
   balances: 0.003330170131159977 OKB, 0.32218843 BEM.
2. Contracts **compiled** (forge, solc 0.8.24) and the runbook was
   rehearsed end-to-end on a mainnet fork before the real run
   (RECHECK.md round 2).
3. **Submission form**: captured by the parent agent (13 fields; see
   VERIFY.md). Needed answers once deployed: processor address, circuit
   IDs 1–5, gateway address, demo link.
4. **Demo video** (≤ 3 min) not yet recorded: script = agent demo scenario
   (offline run first, then the same proposals against the live gateway).

## Design notes / invariants

- **Fail closed**: unlike the ViperX demo guardian (which passes when
  unconfigured), PayguardGateway reverts when no processor is set — it moves
  money.
- **Saturation**: gateway inputs saturate at 65535 (TapeOutSignal), never
  wrap; the generator refuses limits ≥ 65535 so a saturated amount still
  fails every ceiling. Daily sums are computed at 17 bits inside the circuit.
- **Denial channel**: denials revert with `PaymentDenied(uint8 reasons)`;
  events are never emitted on the denial path (they would not survive the
  revert).
- **Policy changes** = new netlists = new tape-outs (circuit IDs are
  immutable); repoint with `gateway.setCircuits(...)` after validation.
- The category circuit bakes the allowlist as a bitmask decoder: codes
  0–15 only, high nibble must be zero.

## 队长 #210 经验（2026-12-05 20:41 读全，流片前必过）
1. 费用币种以合约实读为准：铸造协议费收 BEM（每笔固定 0.01 BEM、transferFrom 拉款），页面显示的「OKB」金额是误导（把原始数当 wei 显示）。动手前先读 factory.bem()/deployFee() 与处理器的 protocolFee() 定案。
2. 官方前端有 bug：它把协议费塞进 mint 的 msg.value，而合约要求 value==0，带 ≥1 wei 必无原因 revert；且前端全程没有 BEM approve 步骤。**我方全程直调合约（cast），不走官方前端**，mint 时 value=0、先 approve BEM 再 mint。
3. 任何交易签名前先用 eth_call 以干活钱包地址模拟、解码 revert 数据，模拟通过才发真交易；参数看似都对还 revert 时逐变量隔离测（value/授权/余额）+ 双 RPC 端点交叉验证。
4. 队长数据点：mint gas 约 111,858；流片费 0.0013 OKB/颗；其 #419 处理器 NAND 484 个一次铸满。
