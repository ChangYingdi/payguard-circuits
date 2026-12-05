"""Generate the Payguard Circuits TAP-02 netlists from a policy config.

Follows the ViperX generator conventions (contracts/tapeout/gen_comparator.py):
signal numbering per TAP-02 section 2 (0 = const 0, 1 = const 1, inputs from
2, each element appends its output), constants baked into the netlist, the
LSB-to-MSB polarity-tracking comparator scan, saturate-don't-truncate input
semantics, and the same JSON circuit-file shape (netlist / nIn / nOut /
gates / test vectors packed per TAP-02 section 5).

Circuits produced (one processor, IDs assigned at tape-out in this order):
    1 single_le    16 in, 1 out   amount <= singleLimit
    2 daily_le     32 in, 1 out   amount + spentToday <= dailyLimit
                                  (16-bit ripple-carry adder, 17-bit compare)
    3 cooldown_ge  16 in, 1 out   secondsSinceLast >= cooldownSeconds
    4 category_in   8 in, 1 out   category code in baked allowlist (0..15)
    5 policy_all   56 in, 5 out   all four checks in one eval; outputs are
                                  [allow, failSingle, failDaily, failCooldown,
                                  failCategory] (alternative single-eval wiring)

Usage:
    python3 gen_policy.py [--config policy.json] [--out-dir .] [--seed 0]
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import tap02  # noqa: E402
from tap02 import Element, NAND  # noqa: E402
import policy_ref as ref  # noqa: E402

CONST0, CONST1 = 0, 1


class Builder:
    """Appends NAND elements; signal indices follow TAP-02 section 2 numbering."""

    def __init__(self, n_in: int):
        self.n_in = n_in
        self.els: list[Element] = []

    def inp(self, i: int) -> int:
        return 2 + i

    def nand(self, a: int, b: int) -> int:
        idx = 2 + self.n_in + len(self.els)
        self.els.append(Element(NAND, [a, b], first_out=idx))
        return idx

    def inv(self, a: int) -> int:
        return self.nand(a, a)

    def and_(self, a: int, b: int) -> int:
        return self.inv(self.nand(a, b))

    def or_(self, a: int, b: int) -> int:
        return self.nand(self.inv(a), self.inv(b))

    def buffer(self, v: int) -> int:
        """Double inversion: re-emits `v` as a fresh (later) signal."""
        return self.inv(self.inv(v))

    # -- comparator: ViperX polarity scan, generalised to any signal list ----
    def cmp_le(self, sigs: list[int], k: int) -> tuple[int | None, int | None]:
        """Track le = (x[0..i] <= K[0..i]) in whichever polarity is cheaper.

        Returns (le, nle); exactly one is a live signal, the other is None,
        except before the first gate where constants stand in.
        """
        le: int | None = CONST1
        nle: int | None = CONST0
        for i, x in enumerate(sigs):
            if (k >> i) & 1:
                if nle is None:
                    nle = self.inv(le)  # type: ignore[arg-type]
                le, nle = self.nand(x, nle), None
            else:
                if le is None:
                    le = self.inv(nle)  # type: ignore[arg-type]
                nle, le = self.nand(self.inv(x), le), None  # type: ignore[arg-type]
        return le, nle

    def cmp_le_out(self, sigs: list[int], k: int) -> int:
        le, nle = self.cmp_le(sigs, k)
        return le if le is not None else self.inv(nle)  # type: ignore[arg-type]

    def cmp_ge_out(self, sigs: list[int], k: int) -> int:
        """x >= K, built as NOT(x <= K - 1): opposite polarity of the same scan."""
        le, nle = self.cmp_le(sigs, k - 1)
        return nle if nle is not None else self.inv(le)  # type: ignore[arg-type]

    # -- adder ---------------------------------------------------------------
    def full_adder(self, a: int, b: int, cin: int) -> tuple[int, int]:
        """Classic 9-NAND full adder. Returns (sum, carry_out)."""
        w1 = self.nand(a, b)
        w2 = self.nand(a, w1)
        w3 = self.nand(b, w1)
        s1 = self.nand(w2, w3)  # a XOR b
        w4 = self.nand(s1, cin)
        w5 = self.nand(s1, w4)
        w6 = self.nand(cin, w4)
        s = self.nand(w5, w6)  # a XOR b XOR cin
        cout = self.nand(w1, w4)  # majority(a, b, cin)
        return s, cout

    def add(self, a_bits: list[int], b_bits: list[int]) -> list[int]:
        """Ripple-carry add of two equal-length bit lists; returns len+1 bits."""
        assert len(a_bits) == len(b_bits)
        carry = CONST0
        out = []
        for x, y in zip(a_bits, b_bits):
            s, carry = self.full_adder(x, y, carry)
            out.append(s)
        out.append(carry)
        return out

    # -- category allowlist ---------------------------------------------------
    def category_ok(self, cat_sigs: list[int], allowed: set[int]) -> int:
        """1 iff the 8-bit category code is in `allowed` (codes 0..15).

        Low nibble is decoded against the baked mask; the high nibble must
        be zero, so codes >= 16 never pass.
        """
        xs = cat_sigs
        inv_x = [self.inv(x) for x in xs[:4]]
        terms = []
        for j in sorted(allowed):
            if not 0 <= j <= 15:
                raise ValueError("allowed categories must be in 0..15")
            t = xs[0] if (j >> 0) & 1 else inv_x[0]
            for i in range(1, 4):
                lit = xs[i] if (j >> i) & 1 else inv_x[i]
                t = self.and_(t, lit)
            terms.append(t)
        if terms:
            any_sel = terms[0]
            for t in terms[1:]:
                any_sel = self.or_(any_sel, t)
        else:
            any_sel = self.nand(CONST1, CONST1)  # constant-0 gate
        hi = xs[4]
        for x in xs[5:]:
            hi = self.or_(hi, x)
        valid = self.inv(hi)
        return self.and_(any_sel, valid)


# ---------------------------------------------------------------------------
# Circuit builders. Each returns (builder, kind, params, input_layout).
# ---------------------------------------------------------------------------

def build_single(cfg: dict) -> Builder:
    b = Builder(16)
    b.cmp_le_out([b.inp(i) for i in range(16)], cfg["singleLimit"])
    return b


def build_daily(cfg: dict) -> Builder:
    b = Builder(32)
    amount = [b.inp(i) for i in range(16)]
    spent = [b.inp(16 + i) for i in range(16)]
    total = b.add(amount, spent)  # 17 bits
    b.cmp_le_out(total, cfg["dailyLimit"])
    return b


def build_cooldown(cfg: dict) -> Builder:
    b = Builder(16)
    b.cmp_ge_out([b.inp(i) for i in range(16)], cfg["cooldownSeconds"])
    return b


def build_category(cfg: dict) -> Builder:
    b = Builder(8)
    b.category_ok([b.inp(i) for i in range(8)], set(cfg["allowedCategories"]))
    return b


def build_combined(cfg: dict) -> Builder:
    b = Builder(56)
    amount = [b.inp(i) for i in range(16)]
    spent = [b.inp(16 + i) for i in range(16)]
    secs = [b.inp(32 + i) for i in range(16)]
    cat = [b.inp(48 + i) for i in range(8)]
    ok_single = b.cmp_le_out(amount, cfg["singleLimit"])
    ok_daily = b.cmp_le_out(b.add(amount, spent), cfg["dailyLimit"])
    ok_cool = b.cmp_ge_out(secs, cfg["cooldownSeconds"])
    ok_cat = b.category_ok(cat, set(cfg["allowedCategories"]))
    # Outputs are the LAST 5 signals (TAP-02 section 4 step 4), so the final
    # five gates must produce them consecutively, one gate each, in order
    # [allow, failSingle, failDaily, failCooldown, failCategory]. A two-gate
    # identity buffer per output would interleave stray signals into the
    # output window; instead the AND tree's first level is computed early and
    # its final NAND lands in the output window.
    p = b.and_(ok_single, ok_daily)
    q = b.and_(ok_cool, ok_cat)
    s = b.nand(p, q)          # NOT(allow)
    b.inv(s)                  # allow
    b.inv(ok_single)          # failSingle
    b.inv(ok_daily)           # failDaily
    b.inv(ok_cool)            # failCooldown
    b.inv(ok_cat)             # failCategory
    return b


# ---------------------------------------------------------------------------
# Vector generation + self-check (generator-side, seed A; the independent
# equivalence suite in tests/ re-checks with different cases).
# ---------------------------------------------------------------------------

def encode_inputs(name: str, case: tuple) -> list[int]:
    if name == "single_le":
        return ref.bits_of(case[0], 16)
    if name == "daily_le":
        return ref.bits_of(case[0], 16) + ref.bits_of(case[1], 16)
    if name == "cooldown_ge":
        return ref.bits_of(case[0], 16)
    if name == "category_in":
        return ref.bits_of(case[0], 8)
    if name == "policy_all":
        a, s, sec, c = case
        return ref.bits_of(a, 16) + ref.bits_of(s, 16) + ref.bits_of(sec, 16) + ref.bits_of(c, 8)
    raise KeyError(name)


def reference(name: str, cfg: dict, case: tuple) -> list[int]:
    allowed = set(cfg["allowedCategories"])
    if name == "single_le":
        return [int(ref.ref_single(case[0], cfg["singleLimit"]))]
    if name == "daily_le":
        return [int(ref.ref_daily(case[0], case[1], cfg["dailyLimit"]))]
    if name == "cooldown_ge":
        return [int(ref.ref_cooldown(case[0], cfg["cooldownSeconds"]))]
    if name == "category_in":
        return [int(ref.ref_category(case[0], allowed))]
    if name == "policy_all":
        allow, reasons = ref.ref_all(
            case[0], case[1], case[2], case[3],
            single_limit=cfg["singleLimit"], daily_limit=cfg["dailyLimit"],
            cooldown_seconds=cfg["cooldownSeconds"], allowed=allowed,
        )
        return [int(allow),
                int(bool(reasons & ref.REASON_SINGLE)),
                int(bool(reasons & ref.REASON_DAILY)),
                int(bool(reasons & ref.REASON_COOLDOWN)),
                int(bool(reasons & ref.REASON_CATEGORY))]
    raise KeyError(name)


def cases_for(name: str, cfg: dict, rng: random.Random, n_random: int) -> list[tuple]:
    sl, dl, cd = cfg["singleLimit"], cfg["dailyLimit"], cfg["cooldownSeconds"]
    allowed = sorted(cfg["allowedCategories"])
    if name == "single_le":
        return [(x,) for x in range(1 << 16)]  # exhaustive, like ViperX
    if name == "cooldown_ge":
        return [(x,) for x in range(1 << 16)]  # exhaustive
    if name == "category_in":
        return [(x,) for x in range(256)]  # exhaustive
    if name == "daily_le":
        edge = [0, 1, sl - 1, sl, sl + 1, dl - 1, dl, dl + 1, 65534, 65535]
        cases = {(a, s) for a in edge for s in edge}
        cases |= {(dl, 0), (0, dl), (dl + 1, 0), (0, dl + 1), (65535, 65535),
                  (65535, 0), (0, 65535), (32768, 32768)}
        cases |= {(rng.randrange(65536), rng.randrange(65536)) for _ in range(n_random)}
        # sums clustered around the daily limit: where the answer flips
        for _ in range(n_random // 2):
            a = rng.randrange(65536)
            s = max(0, min(65535, dl - a + rng.randint(-3, 3)))
            cases.add((a, s))
        return sorted(cases)
    if name == "policy_all":
        cats = allowed + [0, 3, 5, 15, 16, 255]
        cases = set()
        for a in (0, 1, sl, sl + 1, 65535):
            for s in (0, dl, dl + 1):
                for sec in (0, cd - 1, cd, 65535):
                    for c in (allowed[0], 3, 16):
                        cases.add((a, s, sec, c))
        for _ in range(n_random):
            cases.add((rng.randrange(65536), rng.randrange(65536),
                       rng.randrange(65536), rng.choice(cats)))
        return sorted(cases)
    raise KeyError(name)


BUILDERS = {
    "single_le": (build_single, "le_const", 16, 1,
                  "bits 0..15: amount (LSB first)"),
    "daily_le": (build_daily, "sum_le_const", 32, 1,
                 "bits 0..15: amount; bits 16..31: spentToday (LSB first each)"),
    "cooldown_ge": (build_cooldown, "ge_const", 16, 1,
                    "bits 0..15: seconds since last payment (LSB first)"),
    "category_in": (build_category, "category_allowlist", 8, 1,
                    "bits 0..7: counterparty category code (LSB first)"),
    "policy_all": (build_combined, "policy_combined", 56, 5,
                   "bits 0..15 amount; 16..31 spentToday; 32..47 secondsSinceLast; "
                   "48..55 category. Outputs: [allow, failSingle, failDaily, "
                   "failCooldown, failCategory]"),
}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config", default=str(HERE / "policy.json"))
    ap.add_argument("--out-dir", default=str(HERE))
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--random-vectors", type=int, default=5000)
    a = ap.parse_args()

    cfg = json.loads(Path(a.config).read_text())
    if cfg["singleLimit"] >= 65535 or cfg["dailyLimit"] >= 65535:
        raise SystemExit("limits must be < 65535 so saturated inputs still fail")
    if cfg["cooldownSeconds"] < 1:
        raise SystemExit("cooldownSeconds must be >= 1")

    rng = random.Random(a.seed)
    out_dir = Path(a.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    cmd = "python3 gen_policy.py " + " ".join(sys.argv[1:])

    for name, (build, kind, n_in, n_out, layout) in BUILDERS.items():
        b = build(cfg)
        netlist = tap02.encode(b.els)
        circuit = tap02.load(netlist, n_in, n_out)  # IllFormed if TAP-02 rejects
        cases = cases_for(name, cfg, rng, a.random_vectors)
        inputs, outputs = [], []
        for case in cases:
            in_bits = encode_inputs(name, case)
            _, out = tap02.beat(circuit, [], in_bits)
            want = reference(name, cfg, case)
            if out != want:
                raise SystemExit(f"{name}: evaluator disagrees at {case}: got {out}, want {want}")
            inputs.append("0x" + tap02.pack(in_bits).hex())
            outputs.append("0x" + tap02.pack(out).hex())
        # Bounded subset kept in the file for on-chain replay (boundaries +
        # an even spread), like ViperX's chain_idx.
        keep = sorted(set(range(min(96, len(cases)))) | set(range(0, len(cases), max(1, len(cases) // 96))))
        doc = {
            "name": name,
            "kind": kind,
            "generatedBy": cmd,
            "params": {
                "singleLimit": cfg["singleLimit"],
                "dailyLimit": cfg["dailyLimit"],
                "cooldownSeconds": cfg["cooldownSeconds"],
                "allowedCategories": cfg["allowedCategories"],
            },
            "inputLayout": layout,
            "nIn": n_in,
            "nOut": n_out,
            "gates": circuit.n_gates,
            "netlist": "0x" + netlist.hex(),
            "vectorsCheckedOffChain": len(cases),
            "inputs": [inputs[i] for i in keep],
            "outputs": [outputs[i] for i in keep],
        }
        path = out_dir / f"{name}.json"
        path.write_text(json.dumps(doc, indent=2) + "\n")
        print(f"{name}: {kind}, {n_in} in / {n_out} out, {circuit.n_gates} NAND gates, "
              f"{len(netlist)} bytes, {len(cases)} vectors verified, {len(keep)} kept -> {path}")


if __name__ == "__main__":
    main()
