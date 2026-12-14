"""Price and amount math for the concentrated-liquidity pool, in exact integers. See docs/math.md.

Prices are kept as square roots in Q64.96 fixed point: an integer `s` stands for the real sqrt(price) = s / 2**96, where
price is Y per X. Tick `t` is the price 1.0001**t.

Rounding contract (pool's favour, one division per result):
- an amount the pool receives (a swap's input, a deposit) rounds UP;
- an amount the pool pays (a swap's output, a withdrawal) rounds DOWN;
- the price after an input moves the price as little as possible: down-moves round UP, up-moves round DOWN.
"""

from __future__ import annotations

from functools import cache
from math import isqrt

BPS = 10_000
Q96 = 1 << 96
Q128 = 1 << 128

MIN_TICK = -100_000  # price 1.0001**-100000, about 4.5e-5
MAX_TICK = 100_000  # price 1.0001**100000, about 22,000

# Ticks a position may start or end on, per fee tier: wider spacing for higher tiers, as is common.
TICK_SPACING = {1: 1, 5: 10, 30: 60, 100: 200}


def _ceil_div(a: int, b: int) -> int:
    return -(-a // b)


@cache
def _bit_ratios() -> tuple[int, ...]:
    """sqrt(1.0001 ** (2**i)) in Q128, rounded down, for i = 0..16: exact, from integer square roots."""
    return tuple(isqrt(10001 ** (1 << i) * (1 << 256) // 10000 ** (1 << i)) for i in range(17))


@cache
def sqrt_price_at_tick(tick: int) -> int:
    """sqrt(1.0001 ** tick) in Q96.

    Built from the binary digits of |tick|: multiply the Q128 constants for each set bit (each product rounded down),
    invert for a negative tick, then round up to Q96. The result is within a few parts in 2**96 of the exact root and
    strictly increases with the tick (the tests check both).
    """
    if not MIN_TICK <= tick <= MAX_TICK:
        raise ValueError(f"tick {tick} is outside [{MIN_TICK}, {MAX_TICK}]")
    ratios = _bit_ratios()
    r = Q128
    n = abs(tick)
    for i in range(17):
        if n >> i & 1:
            r = r * ratios[i] >> 128
    if tick < 0:
        r = (1 << 256) // r
    return _ceil_div(r, 1 << 32)


MIN_SQRT_PRICE = sqrt_price_at_tick(MIN_TICK)
MAX_SQRT_PRICE = sqrt_price_at_tick(MAX_TICK)


def tick_at_sqrt_price(sqrt_price: int) -> int:
    """The largest tick whose sqrt price is at or below `sqrt_price` (binary search on the increasing tick prices)."""
    if not MIN_SQRT_PRICE <= sqrt_price <= MAX_SQRT_PRICE:
        raise ValueError("sqrt price outside the tick range")
    lo, hi = MIN_TICK, MAX_TICK
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if sqrt_price_at_tick(mid) <= sqrt_price:
            lo = mid
        else:
            hi = mid - 1
    return lo


def sqrt_price_from_reserves(reserve_x: int, reserve_y: int) -> int:
    """sqrt(reserve_y / reserve_x) in Q96, rounded down: the starting price of a pool holding these amounts."""
    return isqrt(reserve_y * (1 << 192) // reserve_x)


def amount_x_delta(sqrt_a: int, sqrt_b: int, liquidity: int, round_up: bool) -> int:
    """X held by `liquidity` between two sqrt prices: L * (1/sqrt_a - 1/sqrt_b), with sqrt_a <= sqrt_b."""
    lo, hi = min(sqrt_a, sqrt_b), max(sqrt_a, sqrt_b)
    num = liquidity * Q96 * (hi - lo)
    den = hi * lo
    return _ceil_div(num, den) if round_up else num // den


def amount_y_delta(sqrt_a: int, sqrt_b: int, liquidity: int, round_up: bool) -> int:
    """Y held by `liquidity` between two sqrt prices: L * (sqrt_b - sqrt_a)."""
    lo, hi = min(sqrt_a, sqrt_b), max(sqrt_a, sqrt_b)
    num = liquidity * (hi - lo)
    return _ceil_div(num, Q96) if round_up else num // Q96


def next_sqrt_price_from_x_in(sqrt_price: int, liquidity: int, amount_x: int) -> int:
    """Paying X in lowers the price: s' = L * s / (L + x * s). Rounded UP, so the price falls as little as possible."""
    num = liquidity * Q96 * sqrt_price
    den = liquidity * Q96 + amount_x * sqrt_price
    return _ceil_div(num, den)


def next_sqrt_price_from_y_in(sqrt_price: int, liquidity: int, amount_y: int) -> int:
    """Paying Y in raises the price: s' = s + y / L. Rounded DOWN, so the price rises as little as possible."""
    return sqrt_price + amount_y * Q96 // liquidity


def swap_step(
    sqrt_price: int, sqrt_target: int, liquidity: int, amount_remaining: int, fee_bps: int
) -> tuple[int, int, int, int]:
    """One step of a swap inside a range of constant liquidity, toward `sqrt_target` (the next tick or the limit).

    Returns (sqrt_next, amount_in, amount_out, fee). The direction comes from the target: below the price means X in.
    The fee is taken from the input first; if what is left reaches the target, the step stops there and the fee is
    rounded up on the input used, otherwise the whole remaining input is spent and anything left over is fee.
    """
    x_in = sqrt_target < sqrt_price
    after_fee = amount_remaining * (BPS - fee_bps) // BPS
    if x_in:
        needed = amount_x_delta(sqrt_target, sqrt_price, liquidity, round_up=True)
    else:
        needed = amount_y_delta(sqrt_price, sqrt_target, liquidity, round_up=True)
    if after_fee >= needed:
        sqrt_next = sqrt_target
    elif x_in:
        sqrt_next = next_sqrt_price_from_x_in(sqrt_price, liquidity, after_fee)
    else:
        sqrt_next = next_sqrt_price_from_y_in(sqrt_price, liquidity, after_fee)
    reached = sqrt_next == sqrt_target
    if x_in:
        amount_in = needed if reached else amount_x_delta(sqrt_next, sqrt_price, liquidity, round_up=True)
        amount_out = amount_y_delta(sqrt_next, sqrt_price, liquidity, round_up=False)
    else:
        amount_in = needed if reached else amount_y_delta(sqrt_price, sqrt_next, liquidity, round_up=True)
        amount_out = amount_x_delta(sqrt_price, sqrt_next, liquidity, round_up=False)
    fee = _ceil_div(amount_in * fee_bps, BPS - fee_bps) if reached else amount_remaining - amount_in
    return sqrt_next, amount_in, amount_out, fee
