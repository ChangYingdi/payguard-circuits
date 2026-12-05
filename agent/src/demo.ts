/**
 * Payguard Circuits — agent demo.
 *
 * An AI agent proposes payments; each proposal is authorized by the same
 * TAP-02 NAND netlists that will be taped out on the X Layer processor.
 * This offline run simulates the processor locally (the netlists are the
 * artifacts in ../../circuits/) and mirrors PayguardGateway's bookkeeping
 * (daily window by UTC day, cooldown from the last successful payment).
 * Every verdict is cross-checked against an independent TypeScript
 * implementation of the reference policy semantics (circuits/policy_ref.py).
 *
 * Run:  node src/demo.ts        (Node >= 22.18, no dependencies)
 *
 * On-chain mode: if PAYGUARD_RPC_URL and PAYGUARD_GATEWAY are set and the
 * `viem` package is installed, proposals are additionally quoted against
 * the deployed gateway (quote() is a view call; nothing is spent).
 */

import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const CIRC = join(HERE, "..", "..", "circuits");

// ---------------------------------------------------------------------------
// Policy (mirrors circuits/policy.json + circuits/policy_ref.py)
// ---------------------------------------------------------------------------

interface Policy {
  singleLimit: number;
  dailyLimit: number;
  cooldownSeconds: number;
  allowedCategories: number[];
}

const policy: Policy = JSON.parse(readFileSync(join(CIRC, "policy.json"), "utf8"));
const ALLOWED = new Set(policy.allowedCategories);

const REASON_SINGLE = 1;
const REASON_DAILY = 2;
const REASON_COOLDOWN = 4;
const REASON_CATEGORY = 8;
const REASON_NAMES: Record<number, string> = {
  [REASON_SINGLE]: "single-payment limit exceeded",
  [REASON_DAILY]: "daily limit exceeded",
  [REASON_COOLDOWN]: "cooldown not yet met",
  [REASON_CATEGORY]: "counterparty category not allowed",
};

function saturate(value: number, bits = 16): number {
  return Math.max(0, Math.min(Math.trunc(value), 2 ** bits - 1));
}

function referenceReasons(amount: number, spentToday: number, secondsSinceLast: number, category: number): number {
  let r = 0;
  if (!(amount <= policy.singleLimit)) r |= REASON_SINGLE;
  if (!(amount + spentToday <= policy.dailyLimit)) r |= REASON_DAILY;
  if (!(secondsSinceLast >= policy.cooldownSeconds)) r |= REASON_COOLDOWN;
  if (!ALLOWED.has(category)) r |= REASON_CATEGORY;
  return r;
}

// ---------------------------------------------------------------------------
// Minimal TAP-02 evaluator (combinational circuits only; mirrors tap02.py)
// ---------------------------------------------------------------------------

type Element =
  | { kind: 0; a: number; b: number; out: number }
  | { kind: 1; d: number; out: number };

interface Circuit {
  nIn: number;
  nOut: number;
  elements: Element[];
}

function loadCircuit(name: string): Circuit {
  const doc = JSON.parse(readFileSync(join(CIRC, `${name}.json`), "utf8"));
  const bytes = Buffer.from(doc.netlist.slice(2), "hex");
  const elements: Element[] = [];
  let pos = 0;
  let nextOut = 2 + doc.nIn;
  const u24 = (): number => {
    const v = (bytes[pos] << 16) | (bytes[pos + 1] << 8) | bytes[pos + 2];
    pos += 3;
    return v;
  };
  while (pos < bytes.length) {
    const op = bytes[pos++];
    if (op === 0) {
      const a = u24();
      const b = u24();
      elements.push({ kind: 0, a, b, out: nextOut++ });
    } else if (op === 1) {
      const d = u24();
      elements.push({ kind: 1, d, out: nextOut++ });
    } else {
      throw new Error(`${name}: REF elements are not supported by the demo simulator`);
    }
  }
  return { nIn: doc.nIn, nOut: doc.nOut, elements };
}

function evaluate(c: Circuit, inputs: number[]): number[] {
  if (inputs.length !== c.nIn) throw new Error(`expected ${c.nIn} inputs, got ${inputs.length}`);
  const total = 2 + c.nIn + c.elements.length;
  const s = new Array<number>(total).fill(0);
  s[1] = 1;
  inputs.forEach((v, i) => (s[2 + i] = v & 1));
  for (const el of c.elements) {
    // No LATCH elements in the policy circuits (all combinational).
    if (el.kind === 0) s[el.out] = 1 - (s[el.a] & s[el.b]);
  }
  return s.slice(total - c.nOut);
}

function bitsOf(value: number, n: number): number[] {
  return Array.from({ length: n }, (_, i) => (value >> i) & 1);
}

const circuits = {
  single: loadCircuit("single_le"),
  daily: loadCircuit("daily_le"),
  cooldown: loadCircuit("cooldown_ge"),
  category: loadCircuit("category_in"),
  combined: loadCircuit("policy_all"),
};

/** Authorize via the circuits; inputs are saturated exactly like the gateway encodes them. */
function circuitReasons(amountRaw: number, spentRaw: number, secondsRaw: number, category: number): number {
  const amount = saturate(amountRaw);
  const spent = saturate(spentRaw);
  const seconds = saturate(secondsRaw);
  const combinedIn = [
    ...bitsOf(amount, 16),
    ...bitsOf(spent, 16),
    ...bitsOf(seconds, 16),
    ...bitsOf(category & 0xff, 8),
  ];
  const out = evaluate(circuits.combined, combinedIn);
  let r = 0;
  if (out[1]) r |= REASON_SINGLE;
  if (out[2]) r |= REASON_DAILY;
  if (out[3]) r |= REASON_COOLDOWN;
  if (out[4]) r |= REASON_CATEGORY;
  if (out[0] !== (r === 0 ? 1 : 0)) throw new Error("combined circuit: allow bit inconsistent with reason bits");

  // Cross-check with the four single-purpose circuits.
  let r2 = 0;
  if (!evaluate(circuits.single, bitsOf(amount, 16))[0]) r2 |= REASON_SINGLE;
  if (!evaluate(circuits.daily, [...bitsOf(amount, 16), ...bitsOf(spent, 16)])[0]) r2 |= REASON_DAILY;
  if (!evaluate(circuits.cooldown, bitsOf(seconds, 16))[0]) r2 |= REASON_COOLDOWN;
  if (!evaluate(circuits.category, bitsOf(category & 0xff, 8))[0]) r2 |= REASON_CATEGORY;
  if (r2 !== r) throw new Error(`combined vs singles disagree: ${r} vs ${r2}`);
  return r;
}

// ---------------------------------------------------------------------------
// Scenario: an agent with a simulated clock, gateway-style bookkeeping
// ---------------------------------------------------------------------------

interface Proposal {
  advanceSeconds: number;
  amount: number;
  category: number;
  categoryName: string;
  note: string;
}

const CATEGORY_NAMES: Record<number, string> = { 1: "services", 2: "compute", 3: "marketing", 4: "data", 7: "tools", 16: "unknown-16" };

const proposals: Proposal[] = [
  { advanceSeconds: 0, amount: 250, category: 2, categoryName: "compute", note: "GPU minutes for inference" },
  { advanceSeconds: 30, amount: 800, category: 4, categoryName: "data", note: "dataset purchase, 30s after the last payment: too soon" },
  { advanceSeconds: 31, amount: 800, category: 4, categoryName: "data", note: "same purchase at 61s: cooldown met" },
  { advanceSeconds: 3600, amount: 950, category: 1, categoryName: "services", note: "API subscription top-up" },
  { advanceSeconds: 3600, amount: 1200, category: 2, categoryName: "compute", note: "big training run: over the single limit (and the day)" },
  { advanceSeconds: 120, amount: 600, category: 7, categoryName: "tools", note: "small, but it would push the day over the daily limit" },
  { advanceSeconds: 120, amount: 100, category: 3, categoryName: "marketing", note: "category not on the allowlist" },
  { advanceSeconds: 120, amount: 100, category: 16, categoryName: "unknown-16", note: "category code out of range" },
  { advanceSeconds: 120, amount: 70000, category: 2, categoryName: "compute", note: "absurd amount (saturates the 16-bit input)" },
  { advanceSeconds: 86400, amount: 500, category: 2, categoryName: "compute", note: "next day: daily window has rolled over" },
];

function reasonText(r: number): string {
  if (r === 0) return "ALLOW";
  const parts = Object.entries(REASON_NAMES)
    .filter(([bit]) => r & Number(bit))
    .map(([, name]) => name);
  return `DENY (reasons=${r}: ${parts.join("; ")})`;
}

function main(): void {
  console.log("Payguard Circuits — agent demo (offline simulation of the taped-out netlists)");
  console.log(
    `policy: single <= ${policy.singleLimit}, daily <= ${policy.dailyLimit}, ` +
      `cooldown >= ${policy.cooldownSeconds}s, categories {${policy.allowedCategories.join(", ")}}`,
  );
  let now = 1_767_225_600; // fixed simulated epoch (2026-01-01T00:00:00Z-ish)
  let spendDay = -1;
  let spentToday = 0;
  let lastPaidAt = 0;
  let failures = 0;

  proposals.forEach((p, i) => {
    now += p.advanceSeconds;
    const today = Math.floor(now / 86400);
    const spent = today === spendDay ? spentToday : 0;
    const secondsSince = lastPaidAt === 0 ? Number.MAX_SAFE_INTEGER : now - lastPaidAt;

    const viaCircuits = circuitReasons(p.amount, spent, secondsSince, p.category);
    const viaReference = referenceReasons(saturate(p.amount), saturate(spent), saturate(secondsSince), p.category);
    const ok = viaCircuits === viaReference;
    if (!ok) failures++;

    console.log(
      `#${i + 1} t+${p.advanceSeconds}s pay ${p.amount} to category ${p.category} (${p.categoryName}) — ${p.note}\n` +
        `     spentToday=${spent} secondsSinceLast=${secondsSince === Number.MAX_SAFE_INTEGER ? "inf" : secondsSince} -> ${reasonText(viaCircuits)}` +
        (ok ? "" : `  MISMATCH vs reference (${viaReference})`),
    );

    if (viaCircuits === 0) {
      if (today !== spendDay) {
        spendDay = today;
        spentToday = 0;
      }
      spentToday += p.amount;
      lastPaidAt = now;
    }
  });

  if (failures > 0) {
    console.error(`\n${failures} verdict(s) disagreed with the reference semantics`);
    process.exit(1);
  }
  console.log("\nAll verdicts: circuits == reference semantics. On-chain, PayguardGateway.pay() enforces exactly these decisions.");
}

main();

// ---------------------------------------------------------------------------
// Optional on-chain quote (skipped unless configured; spends nothing)
// ---------------------------------------------------------------------------

const rpc = process.env.PAYGUARD_RPC_URL;
const gateway = process.env.PAYGUARD_GATEWAY;
if (rpc && gateway) {
  try {
    // @ts-ignore - optional dependency, only used in on-chain mode
    const viem = await import("viem");
    const client = viem.createPublicClient({ transport: viem.http(rpc) });
    const abi = [
      {
        type: "function",
        name: "quote",
        stateMutability: "view",
        inputs: [
          { name: "agent", type: "address" },
          { name: "amount", type: "uint256" },
          { name: "category", type: "uint8" },
        ],
        outputs: [
          { name: "allow", type: "bool" },
          { name: "reasons", type: "uint8" },
        ],
      },
    ] as const;
    const agent = (process.env.PAYGUARD_AGENT ?? "0x0000000000000000000000000000000000000000") as `0x${string}`;
    const [allow, reasons] = await client.readContract({
      address: gateway as `0x${string}`,
      abi,
      functionName: "quote",
      args: [agent, 250n, 2],
    });
    console.log(`on-chain quote(agent, 250, category 2): allow=${allow} reasons=${reasons}`);
  } catch (e) {
    console.log(`on-chain quote skipped: ${(e as Error).message}`);
  }
}
