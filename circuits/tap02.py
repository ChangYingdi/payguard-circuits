"""TAP-02 netlist codec, well-formedness checker and reference-style evaluator.

Implements TapeOutProtocol TAP-02 ("Circuit Netlist Format and Evaluation
Semantics", Draft, commit 527477ec) byte-for-byte:

  * Records (§2): no header, no padding. u24 = 3-byte big-endian signal index.
      NAND  0x00, a:u24, b:u24          -> 7 bytes,  produces 1 signal
      LATCH 0x01, d:u24                 -> 4 bytes,  produces 1 signal
      REF   0x02, cpu:20B, id:u64, nIns:u8, nOuts:u8, ins:u24 * nIns
  * Signals (§2): 0 = const 0, 1 = const 1, 2..2+nIn-1 = inputs, then the
    outputs of the elements in record order.
  * One beat (§4): NAND out = 1 - (s[a] AND s[b]); a LATCH outputs its state
    bit from the *previous* beat; after all elements, each LATCH's new state
    bit is s[d] of this beat. Outputs are the last nOut signals.
  * Packing (§5): bit i is bit (i mod 8) of byte floor(i/8), LSB first.

The API mirrors the vendored TAP-02 reference evaluator used by ViperX
(Element / encode / load / beat / pack) so generated files stay drop-in
compatible with that toolchain. REF evaluation is supported when a resolver
for the referenced processor contract is supplied; the well-formedness
checks that need chain state (factory registration of a REF target) are
reported as warnings, exactly the parts `tapeout` checks on chain.

Standard library only.
"""

from __future__ import annotations

from dataclasses import dataclass, field

NAND = 0x00
LATCH = 0x01
REF = 0x02

MAX_PINS = 65_536
MAX_SIGNALS = 1 << 24


class IllFormed(Exception):
    """Raised when a netlist violates TAP-02 section 3 (message = revert reason)."""


@dataclass
class Element:
    """One decoded record. `first_out` is the index of its first output signal."""

    opcode: int
    ins: list[int] = field(default_factory=list)  # NAND: [a, b]; LATCH: [d]
    first_out: int = -1
    # REF only:
    cpu: bytes = b""
    ref_id: int = 0
    n_ins: int = 0
    n_outs: int = 0

    @property
    def n_out(self) -> int:
        if self.opcode == REF:
            return self.n_outs
        return 1


def _u24(v: int) -> bytes:
    if not 0 <= v < (1 << 24):
        raise ValueError(f"signal index {v} does not fit u24")
    return v.to_bytes(3, "big")


def encode(elements: list[Element]) -> bytes:
    """Serialise elements to TAP-02 netlist bytes (section 2)."""
    out = bytearray()
    for el in elements:
        if el.opcode == NAND:
            a, b = el.ins
            out.append(NAND)
            out += _u24(a)
            out += _u24(b)
        elif el.opcode == LATCH:
            (d,) = el.ins
            out.append(LATCH)
            out += _u24(d)
        elif el.opcode == REF:
            if len(el.cpu) != 20:
                raise ValueError("REF cpu must be a 20-byte address")
            out.append(REF)
            out += el.cpu
            out += el.ref_id.to_bytes(8, "big")
            out.append(el.n_ins)
            out.append(el.n_outs)
            for s in el.ins:
                out += _u24(s)
        else:
            raise ValueError(f"bad opcode {el.opcode}")
    return bytes(out)


def decode(data: bytes) -> list[Element]:
    """Parse netlist bytes into elements (no nIn/nOut context; see load())."""
    els: list[Element] = []
    i = 0
    n = len(data)
    while i < n:
        op = data[i]
        if op == NAND:
            if i + 7 > n:
                raise IllFormed("panic 0x32 (truncated NAND record)")
            a = int.from_bytes(data[i + 1 : i + 4], "big")
            b = int.from_bytes(data[i + 4 : i + 7], "big")
            els.append(Element(NAND, [a, b]))
            i += 7
        elif op == LATCH:
            if i + 4 > n:
                raise IllFormed("panic 0x32 (truncated LATCH record)")
            d = int.from_bytes(data[i + 1 : i + 4], "big")
            els.append(Element(LATCH, [d]))
            i += 4
        elif op == REF:
            if i + 31 > n:
                raise IllFormed("panic 0x32 (truncated REF record)")
            cpu = data[i + 1 : i + 21]
            ref_id = int.from_bytes(data[i + 21 : i + 29], "big")
            n_ins, n_outs = data[i + 29], data[i + 30]
            j = i + 31
            if j + 3 * n_ins > n:
                raise IllFormed("panic 0x32 (truncated REF inputs)")
            ins = [
                int.from_bytes(data[j + 3 * k : j + 3 * k + 3], "big")
                for k in range(n_ins)
            ]
            els.append(
                Element(REF, ins, cpu=cpu, ref_id=ref_id, n_ins=n_ins, n_outs=n_outs)
            )
            i = j + 3 * n_ins
        else:
            raise IllFormed("bad opcode")
    return els


@dataclass
class Circuit:
    elements: list[Element]
    n_in: int
    n_out: int
    n_state: int = 0  # own LATCH count; REF sub-circuit state needs a resolver

    @property
    def n_gates(self) -> int:
        return len(self.elements)

    @property
    def n_signals(self) -> int:
        return 2 + self.n_in + sum(el.n_out for el in self.elements)


def load(data: bytes, n_in: int, n_out: int, *, strict_ref: bool = False) -> Circuit:
    """Decode + check TAP-02 section 3 well-formedness (off-chain parts).

    Mirrors the revert reasons of Circuits.tapeout / NetlistVM.analyze.
    REF target checks (condition 6) need chain state; with strict_ref=False
    they are skipped here and enforced by `tapeout` on chain.
    """
    if n_out == 0:
        raise IllFormed("no outputs")
    if n_in > MAX_PINS or n_out > MAX_PINS:
        raise IllFormed("too many pins")
    els = decode(data)
    sig = 2 + n_in  # next signal index to be produced
    n_state = 0
    for el in els:
        el.first_out = sig
        if el.opcode == NAND:
            a, b = el.ins
            if a >= sig or b >= sig:
                raise IllFormed("NAND: future signal")
        elif el.opcode == LATCH:
            n_state += 1  # d range checked after S is known (condition 5)
        elif el.opcode == REF:
            if any(s >= sig for s in el.ins):
                raise IllFormed("REF: future signal")
            if strict_ref:
                raise IllFormed("REF: target not a registered CPU (unchecked off-chain)")
        sig += el.n_out
    total = sig
    if 2 + n_in + n_out > total:
        raise IllFormed("too few signals for outputs")
    if total > MAX_SIGNALS:
        raise IllFormed("size overflow")
    for el in els:
        if el.opcode == LATCH and el.ins[0] >= total:
            raise IllFormed("LATCH d out of range")
    return Circuit(els, n_in, n_out, n_state)


def pack(bits: list[int]) -> bytes:
    """Pack a bit vector LSB-first (section 5)."""
    out = bytearray((len(bits) + 7) // 8)
    for i, b in enumerate(bits):
        if b:
            out[i // 8] |= 1 << (i % 8)
    return bytes(out)


def unpack(data: bytes, n: int) -> list[int]:
    """Read n bits LSB-first; missing bytes read as 0 (section 5 leniency)."""
    bits = []
    for i in range(n):
        byte = data[i // 8] if i // 8 < len(data) else 0
        bits.append((byte >> (i % 8)) & 1)
    return bits


def beat(
    circuit: Circuit,
    state: list[int],
    inputs: list[int],
    ref_resolver=None,
) -> tuple[list[int], list[int]]:
    """One beat of evaluation (section 4). Returns (new_state, outputs).

    `state`/`inputs` are bit lists; short inputs are zero-padded and short
    state is zero-padded, matching the contracts' lenient reads.
    `ref_resolver(cpu_bytes, ref_id) -> Circuit` is needed only for REF.
    """
    n = circuit.n_signals
    s = [0] * n
    s[1] = 1
    for i in range(circuit.n_in):
        s[2 + i] = inputs[i] if i < len(inputs) else 0

    # State bits are consumed in record order: LATCH takes the next bit,
    # REF takes the next nState(sub) block (section 4, state layout).
    state = list(state) + [0] * max(0, circuit.n_state - len(state))
    new_state = [0] * circuit.n_state
    cursor = 0
    latch_slots: list[tuple[int, int]] = []  # (state position, element) for step 3

    for pos, el in enumerate(circuit.elements):
        o = el.first_out
        if el.opcode == NAND:
            a, b = el.ins
            s[o] = 1 - (s[a] & s[b])
        elif el.opcode == LATCH:
            s[o] = state[cursor] if cursor < len(state) else 0
            latch_slots.append((cursor, pos))
            cursor += 1
        elif el.opcode == REF:
            if ref_resolver is None:
                raise IllFormed("REF: no resolver supplied")
            sub = ref_resolver(el.cpu, el.ref_id)
            sub_state = state[cursor : cursor + sub.n_state]
            sub_inputs = [s[k] for k in el.ins]
            sub_new, sub_out = beat(sub, sub_state, sub_inputs, ref_resolver)
            for k in range(sub.n_state):
                if cursor + k < len(new_state):
                    new_state[cursor + k] = sub_new[k]
            cursor += sub.n_state
            for k, v in enumerate(sub_out):
                s[o + k] = v
        else:  # pragma: no cover - decode() rejects bad opcodes
            raise IllFormed("bad opcode")

    # Step 3: each LATCH's new state bit is s[d] of this beat.
    for state_pos, pos in latch_slots:
        el = circuit.elements[pos]
        new_state[state_pos] = s[el.ins[0]]

    outputs = s[n - circuit.n_out : n]
    return new_state, outputs


def evaluate(circuit: Circuit, input_bits: list[int]) -> list[int]:
    """One combinational beat (n_state == 0). Convenience wrapper."""
    if circuit.n_state:
        raise IllFormed("has latch: use step")
    _, out = beat(circuit, [], input_bits)
    return out
