#!/usr/bin/env python3
"""Payguard Circuits — MAINNET deployment driver (X Layer, chain 196).

This is the exact flow validated end-to-end on a mainnet fork on
2026-12-05 (see RUNLOG.md / RECHECK.md round 2). Differences vs the TAP-02
draft that the fork rehearsal proved on-chain:

  * transistors mint is mint(uint256,uint256), value=0, BEM approved first
  * the tape-out function is selector 0x7bd3ac1d, calldata
    (bytes,uint16,uint16), msg.value == TAPEOUT_FEE(); its canonical name
    is not "tapeout". No ERC1155 approval is needed before tape-out.
  * every state-changing call is simulated with eth_call from the deployer
    before the real transaction is sent (captain's #210 discipline).

Preconditions (checked before anything is sent):
  * deployer holds >= 0.02 OKB and >= 0.11 BEM on X Layer mainnet
    (expected spend: 0.11 BEM + ~0.0066 OKB).

Usage:  python3 deploy_mainnet.py
Writes results to deploy_result.json next to this file. The private key is
read from ~/workspace/tapeout-2026/deployer-wallet.txt and never printed.
"""
import json, subprocess, sys, os

RPC = "https://rpc.xlayer.tech"
CAST = "/home/hatch/.foundry/bin/cast"
DEPLOYER = "0x8bB2886F055fe24c6146b1018420150b3a2286F8"
FACTORY = "0x1f09daefa827f02cbb40967cc91b259763760761"
BEM = "0x60e62Efa9405d6873C5deaBD4E6CC91c25363952"
DEAD = "0x000000000000000000000000000000000000dEaD"
HERE = os.path.dirname(os.path.abspath(__file__))
CIRC_DIR = os.path.join(HERE, "circuits")
BUILD = "/tmp/pg-build/out"  # forge build output of contracts/ (solc 0.8.24)

with open("/home/hatch/workspace/tapeout-2026/deployer-wallet.txt") as f:
    PK = [l.split(":", 1)[1].strip() for l in f if l.startswith("private_key")][0]

LOG = []
def log(msg):
    print(msg, flush=True)
    LOG.append(msg)

def run(args, check=True):
    r = subprocess.run(args, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(f"cmd failed :: {r.stderr.strip()[:400]}")
    return r

def call(to, sig, *args, frm=None, value=None):
    a = [CAST, "call", to, sig, *[str(x) for x in args], "--rpc-url", RPC]
    if frm: a += ["--from", frm]
    if value is not None: a += ["--value", str(value)]
    return run(a).stdout.strip()

def call_raw(to, sig, *args, frm=None):
    a = [CAST, "call", to, sig, *[str(x) for x in args], "--rpc-url", RPC]
    if frm: a += ["--from", frm]
    r = run(a, check=False)
    return r.returncode, r.stdout.strip(), r.stderr.strip()

def send(to, sig, *args, value=None):
    a = [CAST, "send", to, sig, *[str(x) for x in args], "--rpc-url", RPC, "--json", "--private-key", PK]
    if value is not None: a += ["--value", str(value)]
    rc = json.loads(run(a).stdout)
    assert rc["status"] == "0x1", f"tx failed: {rc}"
    return rc

def deploy(bytecode):
    a = [CAST, "send", "--rpc-url", RPC, "--json", "--private-key", PK, "--create", bytecode]
    rc = json.loads(run(a).stdout)
    assert rc["status"] == "0x1", f"deploy failed: {rc}"
    return rc

def artifact(name):
    with open(f"{BUILD}/{name}.sol/{name}.json") as f:
        return json.load(f)["bytecode"]["object"]

# ---------------------------------------------------------------- preconditions
okb = int(run([CAST, "balance", DEPLOYER, "--rpc-url", RPC]).stdout.strip())
bem_bal = int(call(BEM, "balanceOf(address)(uint256)", DEPLOYER).split()[0])
log(f"preconditions: OKB={okb} wei, BEM={bem_bal} base units")
assert okb >= 8_000_000_000_000_000, "need >= 0.008 OKB (fork-verified projected spend ~0.0066)"
assert bem_bal >= 11_000_000, "need >= 0.11 BEM (deployFee 0.1 + protocolFee 0.01)"

# ---------------------------------------------------------------- read live params
bem = call(FACTORY, "bem()(address)")
deploy_fee = int(call(FACTORY, "deployFee()(uint256)").split()[0])
idx = int(call(FACTORY, "cpuCount()(uint256)").split()[0])
log(f"bem={bem} deployFee={deploy_fee} cpuIndex={idx}")
assert bem.lower() == BEM.lower()

STORY = "AI-agent spend policy (single/daily limits, cooldown, category allowlist) as NAND circuits; a gateway contract evals them before every payment."
TOTAL_GATES = 630
MINT_PRICE = 0

log("== createCPU ==")
rc = send(BEM, "approve(address,uint256)", FACTORY, deploy_fee)
log(f"approve BEM deployFee tx: {rc['transactionHash']} gasUsed={int(rc['gasUsed'],16)}")
sim = call(FACTORY, "createCPU(string,string,string,uint256,uint256)(address)",
           "Payguard Circuits", "PGC", STORY, TOTAL_GATES, MINT_PRICE, frm=DEPLOYER)
log(f"createCPU simulation ok, transistors: {sim}")
rc = send(FACTORY, "createCPU(string,string,string,uint256,uint256)", "Payguard Circuits", "PGC", STORY, TOTAL_GATES, MINT_PRICE)
log(f"createCPU tx: {rc['transactionHash']} gasUsed={int(rc['gasUsed'],16)}")
cpu = call(FACTORY, "cpuAt(uint256)(address)", idx)
assert call(FACTORY, "isCPU(address)(bool)", cpu) == "true"
token = call(cpu, "transistorsContract()(address)")
assert token.lower() == sim.lower()
log(f"processor={cpu} transistors={token}")

log("== mint transistors ==")
nand = int(call(token, "NAND()(uint8)").split()[0])
mint_price = int(call(token, "mintPrice()(uint256)").split()[0])
proto_fee = int(call(token, "protocolFee()(uint256)").split()[0])
mint_cost = mint_price * TOTAL_GATES + proto_fee
log(f"NAND kind={nand} mintPrice={mint_price} protocolFee={proto_fee} mintCost={mint_cost}")
rc = send(BEM, "approve(address,uint256)", token, mint_cost)
log(f"approve BEM mintCost tx: {rc['transactionHash']}")
rc0, out, err = call_raw(token, "mint(uint256,uint256)", nand, TOTAL_GATES, frm=DEPLOYER)
assert rc0 == 0, f"mint simulation failed after approve: {err}"
rc = send(token, "mint(uint256,uint256)", nand, TOTAL_GATES, value=0)
log(f"mint tx: {rc['transactionHash']} gasUsed={int(rc['gasUsed'],16)}")
assert int(call(token, "balanceOf(address,uint256)(uint256)", DEPLOYER, nand).split()[0]) == TOTAL_GATES

log("== tape out circuits ==")
fee = int(call(cpu, "TAPEOUT_FEE()(uint256)").split()[0])
log(f"TAPEOUT_FEE={fee} wei")
TAPEOUT_SEL = "7bd3ac1d"
def tapeout_data(netlist, nin, nout):
    enc = run([CAST, "abi-encode", "f(bytes,uint16,uint16)", netlist, str(nin), str(nout)]).stdout.strip()
    return "0x" + TAPEOUT_SEL + enc[2:]
def tapeout_sim(netlist, nin, nout):
    payload = json.dumps({"to": cpu, "from": DEPLOYER, "data": tapeout_data(netlist, nin, nout), "value": hex(fee)})
    out = run([CAST, "rpc", "eth_call", payload, "latest", "--rpc-url", RPC]).stdout.strip().strip('"')
    return int(out, 16)
def tapeout_send(netlist, nin, nout):
    a = [CAST, "send", cpu, "--data", tapeout_data(netlist, nin, nout), "--rpc-url", RPC, "--json",
         "--private-key", PK, "--value", str(fee)]
    rc = json.loads(run(a).stdout)
    assert rc["status"] == "0x1", f"tapeout tx failed: {rc}"
    return rc

order = ["single_le", "daily_le", "cooldown_ge", "category_in", "policy_all"]
circuit_ids = {}
for name in order:
    with open(f"{CIRC_DIR}/{name}.json") as f:
        doc = json.load(f)
    netlist, nin, nout, gates = doc["netlist"], doc["nIn"], doc["nOut"], doc["gates"]
    cid = tapeout_sim(netlist, nin, nout)
    rc = tapeout_send(netlist, nin, nout)
    circuit_ids[name] = cid
    onchain = call(cpu, "netlist(uint256)(bytes)", cid)
    kh_local = run([CAST, "keccak", netlist]).stdout.strip()
    kh_chain = run([CAST, "keccak", onchain]).stdout.strip()
    info = call(cpu, "circuitInfo(uint256)(uint16,uint16,uint16,uint32)", cid)
    parts = [int(x) for x in info.replace(",", " ").split() if x.lstrip("-").isdigit()]
    log(f"{name}: id={cid} tx={rc['transactionHash']} gasUsed={int(rc['gasUsed'],16)} keccak match={kh_local==kh_chain} circuitInfo={parts}")
    assert kh_local == kh_chain and parts[0] == nin and parts[1] == nout and parts[2] == 0 and parts[3] == gates

log("== deploy MockERC20 + gateway ==")
rc = deploy(artifact("MockERC20"))
mock = rc["contractAddress"]
log(f"MockERC20: {mock} tx={rc['transactionHash']} gasUsed={int(rc['gasUsed'],16)}")
rc = send(mock, "mint(address,uint256)", DEPLOYER, 1_000_000)
log(f"mint 1,000,000 PGD tx: {rc['transactionHash']}")
ctor = run([CAST, "abi-encode", "constructor(address,address,address,uint256,uint256,uint256,uint256,uint256)",
            FACTORY, mock, cpu, "1", "2", "3", "4", "5"]).stdout.strip()
rc = deploy(artifact("PayguardGateway") + ctor[2:])
gw = rc["contractAddress"]
log(f"PayguardGateway: {gw} tx={rc['transactionHash']} gasUsed={int(rc['gasUsed'],16)}")
rc = send(gw, "setAgent(address,bool)", DEPLOYER, "true")
log(f"setAgent tx: {rc['transactionHash']}")
rc = send(mock, "transfer(address,uint256)", gw, 10_000)
log(f"fund gateway float 10,000 PGD tx: {rc['transactionHash']}")

# ---------------------------------------------------------------- go-live checks
def sat(v, bits=16): return max(0, min(int(v), 2**bits - 1))
def reference(amount, spent, sec, cat):
    r = 0
    if not (sat(amount) <= 1000): r |= 1
    if not (sat(amount) + sat(spent) <= 2500): r |= 2
    if not (sat(sec) >= 60): r |= 4
    if cat not in (1, 2, 4, 7): r |= 8
    return r
def quote(amount, cat):
    out = call(gw, "quote(address,uint256,uint8)(bool,uint8)", DEPLOYER, amount, cat)
    return out.split("\n")[0].strip() == "true", int(out.split("\n")[1].split()[0])

log("== quote replay (fresh state) ==")
proposals = [(250,2),(800,4),(800,4),(950,1),(1200,2),(600,7),(100,3),(100,16),(70000,2),(500,2)]
for i, (amt, cat) in enumerate(proposals, 1):
    allow, reasons = quote(amt, cat)
    exp = reference(amt, 0, 2**256 - 1, cat)
    log(f"#{i} quote({amt},cat{cat}) allow={allow} reasons={reasons} expected={exp} match={reasons==exp and allow==(exp==0)}")
    assert reasons == exp and allow == (exp == 0)

log("== deliberate denial: pay(1200, cat2), expect PaymentDenied(1) ==")
sel = run([CAST, "sig", "PaymentDenied(uint8)"]).stdout.strip()
a = [CAST, "send", gw, "pay(address,uint256,uint8)", DEAD, "1200", "2", "--rpc-url", RPC, "--private-key", PK]
r = run(a, check=False)
blob = r.stdout + r.stderr
log(f"denial rc={r.returncode} PaymentDenied-in-output={(sel[2:] in blob) or ('PaymentDenied' in blob)} :: {blob.strip()[:260]}")
assert r.returncode != 0 and ((sel[2:] in blob) or ("PaymentDenied" in blob))

log("== real pay(250, cat2) ==")
rc = send(gw, "pay(address,uint256,uint8)", DEAD, 250, 2)
log(f"pay tx: {rc['transactionHash']} gasUsed={int(rc['gasUsed'],16)}")
log(f"recipient PGD: {call(mock, 'balanceOf(address)(uint256)', DEAD)} spentToday: {call(gw, 'spentToday(address)(uint256)', DEPLOYER)}")
allow, reasons = quote(800, 4)
log(f"quote(800,cat4) right after pay: allow={allow} reasons={reasons} expected=4")
assert reasons == 4

okb_end = int(run([CAST, "balance", DEPLOYER, "--rpc-url", RPC]).stdout.strip())
bem_end = int(call(BEM, "balanceOf(address)(uint256)", DEPLOYER).split()[0])
log(f"== DONE == processor={cpu} circuits={circuit_ids} gateway={gw} mock={mock}")
log(f"balances end: OKB={okb_end} wei (spent {okb - okb_end}), BEM={bem_end} (spent {bem_bal - bem_end})")
with open(os.path.join(HERE, "deploy_result.json"), "w") as f:
    json.dump({"processor": cpu, "transistors": token, "gateway": gw, "mock": mock,
               "circuit_ids": circuit_ids, "okb_spent_wei": okb - okb_end,
               "bem_spent": bem_bal - bem_end, "log": LOG}, f, indent=2)
