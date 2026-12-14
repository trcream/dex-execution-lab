"""Tick prices and the concentrated-liquidity amount formulas against exact references (integer roots, Fractions)."""

from __future__ import annotations

import unittest
from fractions import Fraction
from math import isqrt

from dexlab.amm.clmath import (
    BPS,
    MAX_TICK,
    MIN_TICK,
    Q96,
    amount_x_delta,
    amount_y_delta,
    next_sqrt_price_from_x_in,
    next_sqrt_price_from_y_in,
    sqrt_price_at_tick,
    swap_step,
    tick_at_sqrt_price,
)
from dexlab.rng import Rng


def exact_floor_sqrt_price(tick: int) -> int:
    """floor(sqrt(1.0001 ** tick) * 2**96), computed exactly."""
    n = abs(tick)
    if tick >= 0:
        return isqrt(10001**n * (1 << 192) // 10000**n)
    return isqrt(10000**n * (1 << 192) // 10001**n)


def real(s: int) -> Fraction:
    return Fraction(s, Q96)


class TickPrices(unittest.TestCase):
    def test_tick_prices_are_the_exact_root_to_one_unit(self) -> None:
        rng = Rng(51)
        ticks = list(range(-300, 301)) + [rng.between(MIN_TICK, MAX_TICK) for _ in range(6)] + [MIN_TICK, MAX_TICK]
        for t in ticks:
            exact = exact_floor_sqrt_price(t)
            # At most one unit of 2**-96 above the exact root's floor, and never below it.
            self.assertIn(sqrt_price_at_tick(t) - exact, (0, 1), t)

    def test_tick_prices_strictly_increase_and_invert(self) -> None:
        rng = Rng(53)
        for _ in range(3_000):
            t = rng.between(MIN_TICK + 1, MAX_TICK - 1)
            s = sqrt_price_at_tick(t)
            self.assertLess(sqrt_price_at_tick(t - 1), s)
            self.assertLess(s, sqrt_price_at_tick(t + 1))
            self.assertEqual(tick_at_sqrt_price(s), t)
            self.assertEqual(tick_at_sqrt_price(s - 1), t - 1)
            self.assertEqual(tick_at_sqrt_price(sqrt_price_at_tick(t + 1) - 1), t)

    def test_tick_zero_is_price_one_and_ticks_outside_the_range_are_refused(self) -> None:
        self.assertEqual(sqrt_price_at_tick(0), Q96)
        for bad in (MIN_TICK - 1, MAX_TICK + 1):
            with self.assertRaises(ValueError):
                sqrt_price_at_tick(bad)


def random_range(rng: Rng) -> tuple[int, int, int]:
    """Two sqrt prices a < b from random ticks, and a liquidity."""
    t1 = rng.between(MIN_TICK, MAX_TICK - 1)
    t2 = rng.between(t1 + 1, min(MAX_TICK, t1 + rng.between(1, 20_000)))
    return sqrt_price_at_tick(t1), sqrt_price_at_tick(t2), rng.between(1, 10**24)


class AmountFormulas(unittest.TestCase):
    def test_amount_deltas_are_the_exact_answer_rounded_each_way(self) -> None:
        rng = Rng(57)
        for _ in range(5_000):
            a, b, liq = random_range(rng)
            exact_x = liq * (1 / real(a) - 1 / real(b))
            exact_y = liq * (real(b) - real(a))
            for got, exact in (
                (amount_x_delta(a, b, liq, round_up=False), exact_x),
                (amount_y_delta(a, b, liq, round_up=False), exact_y),
            ):
                self.assertTrue(0 <= exact - got < 1)
            for got, exact in (
                (amount_x_delta(a, b, liq, round_up=True), exact_x),
                (amount_y_delta(a, b, liq, round_up=True), exact_y),
            ):
                self.assertTrue(0 <= got - exact < 1)
            self.assertEqual(amount_x_delta(b, a, liq, True), amount_x_delta(a, b, liq, True))  # order-free

    def test_next_price_moves_as_little_as_possible(self) -> None:
        rng = Rng(59)
        for _ in range(5_000):
            _, s, liq = random_range(rng)
            amount = rng.between(0, 10**24)
            exact_down = liq * real(s) / (liq + amount * real(s))
            got_down = next_sqrt_price_from_x_in(s, liq, amount)
            self.assertTrue(0 <= real(got_down) - exact_down < Fraction(1, Q96))
            exact_up = real(s) + Fraction(amount, liq)
            got_up = next_sqrt_price_from_y_in(s, liq, amount)
            self.assertTrue(0 <= exact_up - real(got_up) < Fraction(1, Q96))


class SwapStep(unittest.TestCase):
    def test_a_step_never_overpays_never_overshoots_and_charges_at_least_the_fee(self) -> None:
        rng = Rng(61)
        for _ in range(5_000):
            a, b, liq = random_range(rng)
            x_in = rng.chance(1, 2)
            start, target = (b, a) if x_in else (a, b)
            fee_bps = (1, 5, 30, 100)[rng.below(4)]
            need = amount_x_delta(a, b, liq, True) if x_in else amount_y_delta(a, b, liq, True)
            remaining = rng.between(0, max(1, need * 2))
            s_next, amount_in, amount_out, fee = swap_step(start, target, liq, remaining, fee_bps)
            # The price moves toward the target and never past it.
            self.assertTrue(target <= s_next <= start if x_in else start <= s_next <= target)
            self.assertLessEqual(amount_in + fee, remaining)
            if s_next != target:
                self.assertEqual(amount_in + fee, remaining)  # a step that stops short spends everything
            self.assertGreaterEqual(fee * (BPS - fee_bps), amount_in * fee_bps)  # at least the tier's rate
            # The output never exceeds the exact curve for the input actually used, from the exact start.
            if x_in:
                end = liq * real(start) / (liq + amount_in * real(start))
                exact_out = liq * (real(start) - end)
            else:
                end = real(start) + Fraction(amount_in, liq)
                exact_out = liq * (1 / real(start) - 1 / end)
            self.assertLessEqual(amount_out, exact_out)


if __name__ == "__main__":
    unittest.main()
