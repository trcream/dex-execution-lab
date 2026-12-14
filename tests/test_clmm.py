"""The concentrated-liquidity pool against an exact reference (Fractions), on 10,000 generated positions.

- Deposits and withdrawals: every position's amounts are the exact formula, rounded up to deposit and down to withdraw.
- Tick crossing: in every swap step, the pool's active liquidity is exactly the sum over positions whose range covers
  the step's price.
- Fee growth: every position's collected fees equal its exact share of every step's fee (fee * L_position / L_active,
  summed over the steps it was active in), less under 2 units of rounding, and never more.
- Swaps: the output never exceeds an exact walk of the same swap, and the pool never pays more than it holds.
"""

from __future__ import annotations

import copy
import unittest
from fractions import Fraction

from dexlab.amm.clmath import MAX_TICK, MIN_TICK, Q96, TICK_SPACING, sqrt_price_at_tick, sqrt_price_from_reserves
from dexlab.amm.clmm import ConcentratedPool, InsufficientLiquidity
from dexlab.amm.cpmm import FEE_TIERS_BPS, BPS, PoolError
from dexlab.rng import Rng


def real(s: int) -> Fraction:
    return Fraction(s, Q96)


def exact_amounts(sqrt_price: int, lower: int, upper: int, liquidity: int) -> tuple[Fraction, Fraction]:
    """The exact X and Y that `liquidity` on [lower, upper) holds at a price, from the formulas in docs/math.md."""
    s, sa, sb = real(sqrt_price), real(sqrt_price_at_tick(lower)), real(sqrt_price_at_tick(upper))
    s = min(max(s, sa), sb)  # below the range it is all X, above it all Y
    return liquidity * (1 / s - 1 / sb), liquidity * (s - sa)


def generated_pool(rng: Rng, n_positions: int) -> tuple[ConcentratedPool, list[tuple[str, int, int, int]]]:
    """A pool at a random price with a full-range position and `n_positions` random ranges around the price."""
    fee = FEE_TIERS_BPS[rng.below(len(FEE_TIERS_BPS))]
    spacing = TICK_SPACING[fee]
    center = rng.between(-60_000, 60_000) // spacing * spacing
    pool = ConcentratedPool(fee, sqrt_price_at_tick(center) + rng.between(0, 10**20))
    full_lo = -(-MIN_TICK // spacing) * spacing
    full_hi = MAX_TICK // spacing * spacing
    positions = [("full", full_lo, full_hi, rng.between(10**15, 10**18))]
    for i in range(n_positions):
        lower = center + spacing * rng.between(-60, 59)
        upper = lower + spacing * rng.between(1, 60)
        positions.append((f"lp{i}", lower, upper, rng.between(1, 10**18)))
    for owner, lower, upper, liquidity in positions:
        pool.mint(owner, lower, upper, liquidity)
    return pool, positions


def active_liquidity(positions: list[tuple[str, int, int, int]], step_start: int, x_to_y: bool) -> int:
    """Liquidity of the positions covering the price just below (moving down) or just above (moving up) step_start."""
    total = 0
    for _, lower, upper, liquidity in positions:
        sa, sb = sqrt_price_at_tick(lower), sqrt_price_at_tick(upper)
        if (sa < step_start <= sb) if x_to_y else (sa <= step_start < sb):
            total += liquidity
    return total


class DepositsAndWithdrawals(unittest.TestCase):
    def test_10000_positions_deposit_and_withdraw_the_exact_amounts(self) -> None:
        rng = Rng(71)
        checked = 0
        while checked < 10_000:
            pool, positions = generated_pool(rng, 99)
            for owner, lower, upper, liquidity in positions:
                ex, ey = exact_amounts(pool.sqrt_price, lower, upper, liquidity)
                pos = pool.positions[(owner, lower, upper)]
                self.assertEqual(pos.liquidity, liquidity)
                bx, by = pool.burn(owner, lower, upper, liquidity)
                self.assertTrue(0 <= ex - bx < 1 and 0 <= ey - by < 1)  # withdrawals round down
                pool.collect(owner, lower, upper)
                mx, my = pool.mint(owner, lower, upper, liquidity)
                self.assertTrue(0 <= mx - ex < 1 and 0 <= my - ey < 1)  # deposits round up
                checked += 1
            self.assertGreaterEqual(pool.balance_x, 0)
            self.assertGreaterEqual(pool.balance_y, 0)

    def test_bad_ranges_and_amounts_are_refused(self) -> None:
        pool = ConcentratedPool(30, Q96)
        for lower, upper in ((60, 60), (120, 60), (61, 120), (MIN_TICK - 60, 0), (0, MAX_TICK + 60)):
            with self.assertRaises(PoolError):
                pool.mint("a", lower, upper, 1)
        with self.assertRaises(PoolError):
            pool.mint("a", -60, 60, 0)
        with self.assertRaises(PoolError):
            pool.burn("a", -60, 60, 1)
        with self.assertRaises(PoolError):
            ConcentratedPool(7, Q96)


class SwapsAgainstTheReference(unittest.TestCase):
    def test_tick_crossing_and_fee_growth_on_10000_positions(self) -> None:
        rng = Rng(73)
        total_positions = steps_checked = earning = 0
        while total_positions < 10_000:
            pool, positions = generated_pool(rng, 199)
            total_positions += len(positions)
            exact_fees = {p[0]: [Fraction(0), Fraction(0)] for p in positions}
            fees_charged = [0, 0]
            for _ in range(6):
                x_to_y = rng.chance(1, 2)
                balance_in = pool.balance_x if x_to_y else pool.balance_y
                try:
                    pool.swap_exact_in(rng.between(1, max(1, balance_in // 4)), x_to_y=x_to_y)
                except InsufficientLiquidity:
                    continue
                for step in pool.last_steps:
                    if step.sqrt_start == step.sqrt_end and step.fee == 0:
                        continue  # a zero-length step that only crosses a tick
                    self.assertEqual(step.liquidity, active_liquidity(positions, step.sqrt_start, x_to_y))
                    steps_checked += 1
                    if step.fee:
                        side = 0 if x_to_y else 1
                        fees_charged[side] += step.fee
                        share = Fraction(step.fee, step.liquidity)
                        for owner, lower, upper, liquidity in positions:
                            sa, sb = sqrt_price_at_tick(lower), sqrt_price_at_tick(upper)
                            if (sa < step.sqrt_start <= sb) if x_to_y else (sa <= step.sqrt_start < sb):
                                exact_fees[owner][side] += share * liquidity
            collected = [0, 0]
            for owner, lower, upper, _ in positions:
                fx, fy = pool.collect(owner, lower, upper)
                for side, got in ((0, fx), (1, fy)):
                    exact = exact_fees[owner][side]
                    self.assertTrue(0 <= exact - got < 2, (owner, side, exact, got))
                    collected[side] += got
                    earning += got > 0
            self.assertLessEqual(collected[0], fees_charged[0])  # fees paid out never exceed fees taken
            self.assertLessEqual(collected[1], fees_charged[1])
        # The run really exercised the pool: thousands of steps across ticks, and most positions earned fees.
        self.assertGreater(steps_checked, 2_000)
        self.assertGreater(earning, 5_000)

    def test_swap_output_never_beats_an_exact_walk(self) -> None:
        rng = Rng(79)
        checked = 0
        for _ in range(60):
            pool, positions = generated_pool(rng, 40)
            for _ in range(5):
                x_to_y = rng.chance(1, 2)
                amount = rng.between(1, max(1, (pool.balance_x if x_to_y else pool.balance_y) // 3))
                exact = exact_walk(pool, positions, amount, x_to_y)
                before = copy.deepcopy(pool)
                try:
                    got = pool.swap_exact_in(amount, x_to_y=x_to_y)
                except InsufficientLiquidity:
                    continue
                self.assertLessEqual(got, exact)
                # Rounding costs the trader under two units of input per step (the input needed and the fee both round
                # up) and under one unit of output per step (the output rounds down). So the output is at least the
                # exact walk with that much less input, less one unit per step.
                steps = len(pool.last_steps)
                if amount > 2 * steps + 1:
                    floor = exact_walk(before, positions, amount - 2 * steps - 1, x_to_y) - steps
                    self.assertGreaterEqual(got, floor)
                    checked += 1
        self.assertGreater(checked, 250)

    def test_quote_matches_the_swap_and_changes_nothing(self) -> None:
        rng = Rng(83)
        for _ in range(40):
            pool, _ = generated_pool(rng, 30)
            for _ in range(5):
                x_to_y = rng.chance(1, 2)
                amount = rng.between(1, max(1, (pool.balance_x if x_to_y else pool.balance_y) // 3))
                before = copy.deepcopy(pool)
                quoted = pool.quote_exact_in(amount, x_to_y=x_to_y)
                self.assertEqual(pool, before)
                self.assertEqual(pool.swap_exact_in(amount, x_to_y=x_to_y), quoted)

    def test_min_out_refuses_and_running_out_of_range_is_refused(self) -> None:
        pool = ConcentratedPool(30, Q96)
        pool.mint("a", -600, 600, 10**12)
        before = copy.deepcopy(pool)
        quoted = pool.quote_exact_in(10**9, x_to_y=True)
        with self.assertRaises(PoolError):
            pool.swap_exact_in(10**9, x_to_y=True, min_out=quoted + 1)
        self.assertEqual(pool, before)
        with self.assertRaises(InsufficientLiquidity):
            pool.swap_exact_in(10**15, x_to_y=True)  # more than the range can absorb
        self.assertEqual(pool, before)


def exact_walk(pool: ConcentratedPool, positions: list[tuple[str, int, int, int]], amount: int, x_to_y: bool) -> Fraction:
    """The same swap in exact arithmetic: constant-liquidity segments between the positions' ticks, exact fee."""
    s = real(pool.sqrt_price)
    remaining = Fraction(amount) * Fraction(BPS - pool.fee_bps, BPS)  # input after the fee
    bounds = sorted({real(sqrt_price_at_tick(t)) for _, lo, hi, _ in positions for t in (lo, hi)})
    out = Fraction(0)
    while remaining > 0:
        if x_to_y:
            below = [b for b in bounds if b < s]
            if not below:
                return out
            target = below[-1]
            liq = sum(L for _, lo, hi, L in positions if real(sqrt_price_at_tick(lo)) < s <= real(sqrt_price_at_tick(hi)))
            need = liq * (1 / target - 1 / s)
            if need >= remaining:
                end = liq * s / (liq + remaining * s)
                return out + liq * (s - end)
            out += liq * (s - target)
        else:
            above = [b for b in bounds if b > s]
            if not above:
                return out
            target = above[0]
            liq = sum(L for _, lo, hi, L in positions if real(sqrt_price_at_tick(lo)) <= s < real(sqrt_price_at_tick(hi)))
            need = liq * (target - s)
            if need >= remaining:
                end = s + remaining / liq
                return out + liq * (1 / s - 1 / end)
            out += liq * (1 / s - 1 / target)
        remaining -= need
        s = target
    return out


class NoFreeValue(unittest.TestCase):
    def test_no_sequence_of_swaps_gains_at_the_starting_price(self) -> None:
        rng = Rng(89)
        for _ in range(150):
            pool, _ = generated_pool(rng, 20)
            s0 = pool.sqrt_price
            dx = dy = 0
            for _ in range(rng.between(1, 12)):
                x_to_y = rng.chance(1, 2)
                amount = rng.between(1, max(1, (pool.balance_x if x_to_y else pool.balance_y) // 2))
                try:
                    got = pool.swap_exact_in(amount, x_to_y=x_to_y)
                except InsufficientLiquidity:
                    continue
                if x_to_y:
                    dx, dy = dx - amount, dy + got
                else:
                    dx, dy = dx + got, dy - amount
            # Value at the starting price p0 = (s0 / Q96)**2, multiplied through by Q96**2.
            self.assertLessEqual(dx * s0 * s0 + dy * Q96 * Q96, 0)

    def test_everyone_can_withdraw_everything_after_any_swaps(self) -> None:
        rng = Rng(97)
        for _ in range(100):
            pool, positions = generated_pool(rng, 30)
            for _ in range(10):
                x_to_y = rng.chance(1, 2)
                try:
                    pool.swap_exact_in(rng.between(1, max(1, (pool.balance_x if x_to_y else pool.balance_y) // 2)),
                                       x_to_y=x_to_y)
                except InsufficientLiquidity:
                    pass
            for owner, lower, upper, liquidity in positions:
                pool.burn(owner, lower, upper, liquidity)
                pool.collect(owner, lower, upper)
                self.assertGreaterEqual(pool.balance_x, 0)
                self.assertGreaterEqual(pool.balance_y, 0)
            self.assertEqual((pool.liquidity, pool.positions, pool.ticks, pool.initialized), (0, {}, {}, []))


if __name__ == "__main__":
    unittest.main()
