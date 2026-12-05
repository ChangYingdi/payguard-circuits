"""Equivalence test suite for the Payguard Circuits netlists (round-1 check).

Loads the generated circuit JSON files from disk and replays them through
the TAP-02 evaluator (circuits/tap02.py), comparing every output against the
plain-Python reference policy semantics (circuits/policy_ref.py). Case
generation here is independent of the generator's own self-check (different
seed, different case strategy), so a generator bug cannot hide itself.

Coverage:
  * single_le    exhaustive over all 65,536 inputs
  * cooldown_ge  exhaustive over all 65,536 inputs
  * category_in  exhaustive over all 256 inputs
  * daily_le     boundary grid + carry-pattern cases + 3,000 random (seed B)
  * policy_all   boundary matrix + 3,000 random (seed B), incl. checking the
                 combined circuit agrees with the four single circuits
  * saturation properties (values above 16 bits, ViperX encode semantics)
  * TAP-02 codec: ViperX's published cooldown_ge netlist as a fixture,
    LATCH beat semantics, pack/unpack, well-formedness rejections

Run:  python3 tests/test_equivalence.py   (exit code 0 = all pass)
"""

from __future__ import annotations

import json
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
CIRC = HERE.parent / "circuits"
sys.path.insert(0, str(CIRC))

import tap02  # noqa: E402
import policy_ref as ref  # noqa: E402

CFG = json.loads((CIRC / "policy.json").read_text())
ALLOWED = set(CFG["allowedCategories"])
FAILURES: list[str] = []


def check(cond: bool, label: str) -> None:
    if not cond:
        FAILURES.append(label)
        print(f"FAIL: {label}")


def load_circuit(name: str) -> tuple[tap02.Circuit, dict]:
    doc = json.loads((CIRC / f"{name}.json").read_text())
    netlist = bytes.fromhex(doc["netlist"][2:])
    circuit = tap02.load(netlist, doc["nIn"], doc["nOut"])
    assert circuit.n_gates == doc["gates"], f"{name}: gate count mismatch"
    return circuit, doc


def ev(circuit: tap02.Circuit, bits: list[int]) -> list[int]:
    return tap02.beat(circuit, [], bits)[1]


# ---------------------------------------------------------------------------
# Per-circuit equivalence
# ---------------------------------------------------------------------------

def test_single() -> int:
    c, _ = load_circuit("single_le")
    n = 0
    for x in range(1 << 16):
        got = ev(c, ref.bits_of(x, 16))
        check(got == [int(ref.ref_single(x, CFG["singleLimit"]))], f"single_le x={x}")
        n += 1
    print(f"single_le: {n} exhaustive cases")
    return n


def test_cooldown() -> int:
    c, _ = load_circuit("cooldown_ge")
    n = 0
    for x in range(1 << 16):
        got = ev(c, ref.bits_of(x, 16))
        check(got == [int(ref.ref_cooldown(x, CFG["cooldownSeconds"]))], f"cooldown_ge x={x}")
        n += 1
    print(f"cooldown_ge: {n} exhaustive cases")
    return n


def test_category() -> int:
    c, _ = load_circuit("category_in")
    n = 0
    for x in range(256):
        got = ev(c, ref.bits_of(x, 8))
        check(got == [int(ref.ref_category(x, ALLOWED))], f"category_in x={x}")
        n += 1
    print(f"category_in: {n} exhaustive cases")
    return n


def test_daily() -> int:
    c, _ = load_circuit("daily_le")
    dl = CFG["dailyLimit"]
    cases: set[tuple[int, int]] = set()
    # boundary grid: amounts/spends around both limits and at width edges
    grid = [0, 1, 2, 999, 1000, 1001, 2499, 2500, 2501, 32767, 32768,
            65533, 65534, 65535]
    for a in grid:
        for s in grid:
            cases.add((a, s))
    # sums landing exactly on / one past the daily limit, many splits
    for a in range(0, 65536, 4096):
        for delta in (-2, -1, 0, 1, 2):
            s = dl - a + delta
            if 0 <= s <= 65535:
                cases.add((a, s))
    # carry-heavy patterns (adder stress): alternating and walking bits
    pats = [0xAAAA, 0x5555, 0xFFFF, 0x8000, 0x7FFF, 0x00FF, 0xFF00, 0x0001]
    for a in pats:
        for s in pats:
            cases.add((a, s))
    rng = random.Random(20261205)  # seed B (generator used seed 0)
    for _ in range(3000):
        cases.add((rng.randrange(65536), rng.randrange(65536)))
    n = 0
    for a, s in sorted(cases):
        got = ev(c, ref.bits_of(a, 16) + ref.bits_of(s, 16))
        check(got == [int(ref.ref_daily(a, s, dl))], f"daily_le a={a} s={s}")
        n += 1
    print(f"daily_le: {n} boundary+random cases")
    return n


def test_combined() -> int:
    c, _ = load_circuit("policy_all")
    singles = {name: load_circuit(name)[0]
               for name in ("single_le", "daily_le", "cooldown_ge", "category_in")}
    sl, dl, cd = CFG["singleLimit"], CFG["dailyLimit"], CFG["cooldownSeconds"]
    cats = sorted(ALLOWED) + [0, 3, 5, 6, 8, 15, 16, 17, 100, 255]
    cases: set[tuple[int, int, int, int]] = set()
    for a in (0, 1, sl - 1, sl, sl + 1, 65535):
        for s in (0, 1, dl - 1, dl, dl + 1, 65535):
            for sec in (0, 1, cd - 1, cd, cd + 1, 65535):
                for cat in (sorted(ALLOWED)[0], 3, 16):
                    cases.add((a, s, sec, cat))
    rng = random.Random(987654321)  # seed B
    for _ in range(3000):
        cases.add((rng.randrange(65536), rng.randrange(65536),
                   rng.randrange(65536), rng.choice(cats)))
    n = 0
    for a, s, sec, cat in sorted(cases):
        bits = (ref.bits_of(a, 16) + ref.bits_of(s, 16)
                + ref.bits_of(sec, 16) + ref.bits_of(cat, 8))
        got = ev(c, bits)
        allow, reasons = ref.ref_all(
            a, s, sec, cat, single_limit=sl, daily_limit=dl,
            cooldown_seconds=cd, allowed=ALLOWED)
        want = [int(allow),
                int(bool(reasons & ref.REASON_SINGLE)),
                int(bool(reasons & ref.REASON_DAILY)),
                int(bool(reasons & ref.REASON_COOLDOWN)),
                int(bool(reasons & ref.REASON_CATEGORY))]
        check(got == want, f"policy_all case={(a, s, sec, cat)} got={got} want={want}")
        # the combined circuit must agree with the four single circuits
        parts = [
            ev(singles["single_le"], ref.bits_of(a, 16))[0],
            ev(singles["daily_le"], ref.bits_of(a, 16) + ref.bits_of(s, 16))[0],
            ev(singles["cooldown_ge"], ref.bits_of(sec, 16))[0],
            ev(singles["category_in"], ref.bits_of(cat, 8))[0],
        ]
        want2 = [int(all(parts)), int(not parts[0]), int(not parts[1]),
                 int(not parts[2]), int(not parts[3])]
        check(got == want2, f"policy_all vs singles case={(a, s, sec, cat)}")
        n += 1
    print(f"policy_all: {n} boundary+random cases (x2 checks: reference + singles)")
    return n


# ---------------------------------------------------------------------------
# Saturation properties (gateway-side encode semantics)
# ---------------------------------------------------------------------------

def test_saturation() -> int:
    n = 0
    # A true amount above the 16-bit width saturates to 65535 and must still
    # fail the single ceiling (the generator refuses limit == 65535).
    for true_amount in (65536, 65537, 100_000, 2**32 - 1):
        sat = ref.saturate(true_amount)
        check(sat == 65535 and not ref.ref_single(sat, CFG["singleLimit"]),
              f"saturation single true={true_amount}")
        n += 1
    # Daily verdict is preserved under saturation whenever the true sum
    # exceeds the daily limit (saturation is monotone, sum computed at 17 bits).
    rng = random.Random(4242)
    for _ in range(500):
        a = rng.randrange(0, 200_000)
        s = rng.randrange(0, 200_000)
        if a + s > CFG["dailyLimit"]:
            sat_sum = ref.saturate(a) + ref.saturate(s)
            check(not ref.ref_daily(ref.saturate(a), ref.saturate(s), CFG["dailyLimit"])
                  or sat_sum <= CFG["dailyLimit"],
                  f"saturation daily a={a} s={s}")
        n += 1
    print(f"saturation: {n} property cases")
    return n


# ---------------------------------------------------------------------------
# TAP-02 codec checks
# ---------------------------------------------------------------------------

VIPERX_COOLDOWN_GE = (
    "0000000200000000000003000003000000130000120000001400001400000004000004"
    "000000160000150000000500001700000006000006000000190000180000001a00001a"
    "000000070000070000001c00001b0000001d00001d000000080000080000001f00001e"
    "000000200000200000000900000900000022000021000000230000230000000a00000a"
    "00000025000024000000260000260000000b00000b0000002800002700000029000029"
    "0000000c00000c0000002b00002a0000002c00002c0000000d00000d0000002e00002d"
    "0000002f00002f0000000e00000e00000031000030000000320000320000000f00000f"
    "0000003400003300000035000035000000100000100000003700003600000038000038"
    "000000110000110000003a000039"
)


def test_codec() -> int:
    n = 0
    # Fixture: ViperX's published cooldown_ge (x >= 10), 42 gates.
    c = tap02.load(bytes.fromhex(VIPERX_COOLDOWN_GE), 16, 1)
    check(c.n_gates == 42, "viperx fixture gate count")
    n += 1
    for x in range(1 << 16):
        got = tap02.beat(c, [], ref.bits_of(x, 16))[1]
        check(got == [int(x >= 10)], f"viperx fixture x={x}")
        n += 1
    print(f"codec fixture (ViperX cooldown_ge): {n} cases")

    # pack/unpack roundtrip, LSB-first (TAP-02 section 5).
    bits = [1, 0, 1, 1, 0, 0, 0, 1, 1]
    check(tap02.pack(bits) == bytes([0b10001101, 0b1]), "pack LSB-first")
    check(tap02.unpack(tap02.pack(bits), len(bits)) == bits, "pack/unpack roundtrip")
    check(tap02.unpack(b"", 4) == [0, 0, 0, 0], "lenient short input reads 0")
    n += 3

    # LATCH semantics: output is last beat's state; new state = s[d].
    # Circuit: 1 input, 1 LATCH whose d is the input -> a one-beat delay.
    els = [tap02.Element(tap02.LATCH, [2], first_out=3)]
    latch_c = tap02.load(tap02.encode(els), 1, 1)
    st, out = tap02.beat(latch_c, [0], [1])
    check(out == [0] and st == [1], "latch beat 1: out=old state, state<=input")
    st, out = tap02.beat(latch_c, st, [0])
    check(out == [1] and st == [0], "latch beat 2: delayed input appears")
    n += 2

    # Well-formedness rejections carry the TAP-02 reasons.
    def expect(data: bytes, n_in: int, n_out: int, reason: str) -> None:
        try:
            tap02.load(data, n_in, n_out)
        except tap02.IllFormed as e:
            check(reason in str(e), f"reject reason {reason!r} (got {e})")
            return
        check(False, f"expected IllFormed {reason!r}")

    expect(bytes([0x09]), 1, 1, "bad opcode")                       # unknown opcode
    expect(bytes([0x00, 0, 0]), 1, 1, "truncated")                  # short NAND
    expect(tap02.encode([tap02.Element(tap02.NAND, [9, 0])]), 1, 1,
           "NAND: future signal")                                   # forward ref
    expect(tap02.encode([tap02.Element(tap02.NAND, [0, 0])]), 1, 0,
           "no outputs")                                            # nOut = 0
    expect(tap02.encode([tap02.Element(tap02.LATCH, [99])]), 1, 1,
           "LATCH d out of range")                                  # d >= S
    n += 5
    print(f"codec: latch/packing/rejection checks passed ({n} total in fn)")
    return n


def main() -> int:
    total = 0
    total += test_single()
    total += test_cooldown()
    total += test_category()
    total += test_daily()
    total += test_combined()
    total += test_saturation()
    total += test_codec()
    print(f"\nTOTAL: {total} cases, {len(FAILURES)} failures")
    if FAILURES:
        print("RESULT: FAIL")
        return 1
    print("RESULT: ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
