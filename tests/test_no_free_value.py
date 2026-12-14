"""No sequence of swaps creates value: the property behind docs/math.md, "No free value".

A trader runs any sequence of swaps (either direction, exact input or exact output) against one pool. Their net change
in X and Y, valued at the pool's starting price, is never positive. So in particular they can never end with more of
one token and no less of the other.

The seeded loop always runs, with the standard library alone. The hypothesis test runs too when hypothesis is installed
(from vendor/wheels on the offline desktop), searching for a counterexample and shrinking any it finds.
"""

from __future__ import annotations

import unittest

from dexlab.amm import FEE_TIERS_BPS, ConstantProductPool
from dexlab.rng import Rng

try:
    from hypothesis import given, settings
    from hypothesis import strategies as st

    HAVE_HYPOTHESIS = True
except ImportError:  # the standard-library run: the seeded loop below still checks the property
    HAVE_HYPOTHESIS = False

# One swap: (x_to_y, exact_out, size in thousandths). Exact input pays size/1000 of the input reserve (up to 3x it);
# exact output asks for size/1000 of the output reserve (always below the whole reserve).
Op = tuple[bool, bool, int]


def run_sequence(pool: ConstantProductPool, ops: list[Op]) -> tuple[int, int]:
    """Apply the swaps and return the trader's net change in (X, Y). Checks k never falls on the way."""
    dx = dy = 0
    k = pool.k
    for x_to_y, exact_out, size in ops:
        reserve_in, reserve_out = (pool.reserve_x, pool.reserve_y) if x_to_y else (pool.reserve_y, pool.reserve_x)
        if exact_out:
            if reserve_out < 2:
                continue
            amount_out = max(1, (reserve_out - 1) * min(size, 999) // 1000)
            amount_in = pool.swap_exact_out(amount_out, x_to_y=x_to_y)
        else:
            amount_in = max(1, reserve_in * size // 1000)
            amount_out = pool.swap_exact_in(amount_in, x_to_y=x_to_y)
        if x_to_y:
            dx, dy = dx - amount_in, dy + amount_out
        else:
            dx, dy = dx + amount_out, dy - amount_in
        assert pool.k >= k, "k fell"
        k = pool.k
    return dx, dy


class NoFreeValue(unittest.TestCase):
    def check(self, reserve_x: int, reserve_y: int, fee_bps: int, ops: list[Op]) -> None:
        pool = ConstantProductPool(reserve_x, reserve_y, fee_bps)
        dx, dy = run_sequence(pool, ops)
        # Value at the starting price y0 / x0, multiplied through by x0 to stay in integers.
        self.assertLessEqual(dx * reserve_y + dy * reserve_x, 0, (reserve_x, reserve_y, fee_bps, ops, dx, dy))
        self.assertFalse(dx >= 0 and dy >= 0 and (dx, dy) != (0, 0))
        self.assertEqual((pool.reserve_x, pool.reserve_y), (reserve_x - dx, reserve_y - dy))

    def test_seeded_sequences_never_gain(self) -> None:
        rng = Rng(41)
        for _ in range(3_000):
            ops = [(rng.chance(1, 2), rng.chance(1, 2), rng.between(1, 3_000)) for _ in range(rng.between(1, 20))]
            reserve_x, reserve_y = rng.between(1, 10**18), rng.between(1, 10**18)
            self.check(reserve_x, reserve_y, FEE_TIERS_BPS[rng.below(len(FEE_TIERS_BPS))], ops)

    def test_tiny_pools_never_gain(self) -> None:
        # Small reserves make rounding as large as possible relative to the trade.
        rng = Rng(43)
        for _ in range(3_000):
            ops = [(rng.chance(1, 2), rng.chance(1, 2), rng.between(1, 3_000)) for _ in range(rng.between(1, 20))]
            self.check(rng.between(1, 50), rng.between(1, 50), FEE_TIERS_BPS[rng.below(len(FEE_TIERS_BPS))], ops)

    @unittest.skipUnless(HAVE_HYPOTHESIS, "hypothesis is not installed (pip install it from vendor/wheels)")
    def test_hypothesis_finds_no_sequence_that_gains(self) -> None:
        @settings(max_examples=500, derandomize=True, database=None, deadline=None)
        @given(
            reserve_x=st.integers(1, 10**18),
            reserve_y=st.integers(1, 10**18),
            fee_bps=st.sampled_from(FEE_TIERS_BPS),
            ops=st.lists(st.tuples(st.booleans(), st.booleans(), st.integers(1, 3_000)), min_size=1, max_size=30),
        )
        def search(reserve_x: int, reserve_y: int, fee_bps: int, ops: list[Op]) -> None:
            self.check(reserve_x, reserve_y, fee_bps, ops)

        search()

if __name__ == "__main__":
    unittest.main()
