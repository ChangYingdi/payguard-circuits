"""Reference policy semantics for Payguard Circuits (plain Python oracle).

These functions define what the circuits must compute. They operate on the
*encoded* domain: values as the gateway presents them to the circuits, i.e.
saturated to the circuit input width (TAP-02 / ViperX TapeOutSignal.encode
semantics: saturate, never truncate).

Reason bits (shared by the gateway contract, the combined circuit and the
agent demo):
    1 = single-payment limit exceeded
    2 = daily limit exceeded
    4 = cooldown not yet met
    8 = counterparty category not allowed
"""

from __future__ import annotations

REASON_SINGLE = 1
REASON_DAILY = 2
REASON_COOLDOWN = 4
REASON_CATEGORY = 8

REASON_NAMES = {
    REASON_SINGLE: "single-payment limit exceeded",
    REASON_DAILY: "daily limit exceeded",
    REASON_COOLDOWN: "cooldown not yet met",
    REASON_CATEGORY: "counterparty category not allowed",
}


def saturate(value: int, bits: int = 16) -> int:
    """Cap a value at the all-ones input of a `bits`-wide circuit."""
    top = (1 << bits) - 1
    return max(0, min(int(value), top))


def bits_of(value: int, n: int) -> list[int]:
    """LSB-first bit list (TAP-02 section 5 packing order)."""
    return [(value >> i) & 1 for i in range(n)]


def ref_single(amount: int, single_limit: int) -> bool:
    return amount <= single_limit


def ref_daily(amount: int, spent_today: int, daily_limit: int) -> bool:
    # amount + spent is computed at 17 bits in the circuit, so no wrap:
    # both inputs are <= 65535, the sum is <= 131070 < 2**17.
    return amount + spent_today <= daily_limit


def ref_cooldown(seconds_since_last: int, cooldown_seconds: int) -> bool:
    return seconds_since_last >= cooldown_seconds


def ref_category(category: int, allowed: set[int]) -> bool:
    return category in allowed


def ref_all(
    amount: int,
    spent_today: int,
    seconds_since_last: int,
    category: int,
    *,
    single_limit: int,
    daily_limit: int,
    cooldown_seconds: int,
    allowed: set[int],
) -> tuple[bool, int]:
    """Full policy verdict: (allow, reason_bits). reason_bits == 0 iff allow."""
    reasons = 0
    if not ref_single(amount, single_limit):
        reasons |= REASON_SINGLE
    if not ref_daily(amount, spent_today, daily_limit):
        reasons |= REASON_DAILY
    if not ref_cooldown(seconds_since_last, cooldown_seconds):
        reasons |= REASON_COOLDOWN
    if not ref_category(category, allowed):
        reasons |= REASON_CATEGORY
    return reasons == 0, reasons
