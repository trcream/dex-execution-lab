"""The constant-product pool against the exact reference, plus the properties that must always hold."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from dexlab.amm import FEE_TIERS_BPS, ConstantProductPool, PoolError, quote_exact_in, quote_exact_out
from dexlab.rng import Rng

from tests.reference import exact_in_for_out, exact_out

ROOT = Path(__file__).resolve().parents[1]


def random_swaps(seed: int, n: int) -> list[dict[str, int]]:
    rng = Rng(seed)
    swaps = []
    for _ in range(n):
        reserve_in = rng.between(1, 10**18)
        reserve_out = rng.between(1, 10**18)
        swaps.append(
            {
                "reserve_in": reserve_in,
                "reserve_out": reserve_out,
                "amount_in": rng.between(1, max(1, reserve_in * rng.between(1, 300) // 100)),
                "fee_bps": rng.between(0, 1000),
            }
        )
    return swaps


class ClosedForm(unittest.TestCase):
    def test_a_known_swap(self) -> None:
        # 1,000 in at 0.30% against 1,000,000 / 1,000,000: exact = 997,000,000 / 1,000,997 = 996.006..., so 996.
        self.assertEqual(quote_exact_in(1_000_000, 1_000_000, 1_000, 30), 996)

    def test_no_fee_is_the_plain_curve(self) -> None:
        self.assertEqual(quote_exact_in(100, 100, 100, 0), 50)

    def test_output_is_the_exact_answer_rounded_down(self) -> None:
        for s in random_swaps(seed=1, n=2_000):
            out = quote_exact_in(s["reserve_in"], s["reserve_out"], s["amount_in"], s["fee_bps"])
            exact = exact_out(s["reserve_in"], s["reserve_out"], s["amount_in"], s["fee_bps"])
            self.assertTrue(0 <= exact - out < 1, s)


class Properties(unittest.TestCase):
    def test_k_never_decreases_over_a_random_walk(self) -> None:
        rng = Rng(7)
        pool = ConstantProductPool(10**12, 5 * 10**13, 30)
        k = pool.k
        for _ in range(5_000):
            x_to_y = rng.chance(1, 2)
            reserve_in = pool.reserve_x if x_to_y else pool.reserve_y
            pool.swap_exact_in(rng.between(1, reserve_in // 20), x_to_y=x_to_y)
            self.assertGreaterEqual(pool.k, k)
            k = pool.k

    def test_a_round_trip_never_returns_more_than_was_paid(self) -> None:
        rng = Rng(11)
        for _ in range(2_000):
            tier = FEE_TIERS_BPS[rng.below(len(FEE_TIERS_BPS))]
            pool = ConstantProductPool(rng.between(10**6, 10**15), rng.between(10**6, 10**15), tier)
            paid = rng.between(1, pool.reserve_x // 2)
            got_y = pool.swap_exact_in(paid, x_to_y=True)
            if got_y == 0:
                continue
            back = pool.swap_exact_in(got_y, x_to_y=False)
            self.assertLessEqual(back, paid)

    def test_min_out_refuses_and_leaves_the_pool_unchanged(self) -> None:
        pool = ConstantProductPool(1_000_000, 1_000_000, 30)
        with self.assertRaises(PoolError):
            pool.swap_exact_in(1_000, x_to_y=True, min_out=997)
        self.assertEqual((pool.reserve_x, pool.reserve_y), (1_000_000, 1_000_000))

    def test_remove_liquidity_takes_the_same_share_of_each_side_rounded_down(self) -> None:
        pool = ConstantProductPool(1_000_003, 50_000_007, 30)
        self.assertEqual(pool.remove_liquidity(100), (10_000, 500_000))  # 1% of each, remainders stay in the pool
        self.assertEqual((pool.reserve_x, pool.reserve_y), (990_003, 49_500_007))
        for bad in (0, 10_000, -5):
            with self.assertRaises(PoolError):
                pool.remove_liquidity(bad)

    def test_bad_inputs_are_refused(self) -> None:
        with self.assertRaises(PoolError):
            ConstantProductPool(0, 1, 30)
        with self.assertRaises(PoolError):
            ConstantProductPool(1, 1, 10_000)
        with self.assertRaises(PoolError):
            ConstantProductPool(1, 1, 7)  # not a tier
        with self.assertRaises(PoolError):
            ConstantProductPool(1, 1, 0)
        with self.assertRaises(PoolError):
            ConstantProductPool(1, 1, 30).quote_exact_in(0, x_to_y=True)


class RoundingContract(unittest.TestCase):
    """Exact input rounds the output down; exact output rounds the input up. Both favour the pool, by under one unit."""

    def test_exact_out_input_is_the_exact_answer_rounded_up(self) -> None:
        rng = Rng(31)
        for _ in range(5_000):
            x, y = rng.between(2, 10**18), rng.between(2, 10**18)
            o = rng.between(1, y - 1)
            tier = FEE_TIERS_BPS[rng.below(len(FEE_TIERS_BPS))]
            paid = quote_exact_out(x, y, o, tier)
            exact = exact_in_for_out(x, y, o, tier)
            self.assertTrue(0 <= paid - exact < 1, (x, y, o, tier))

    def test_exact_out_is_the_smallest_input_that_reaches_the_output(self) -> None:
        rng = Rng(37)
        for _ in range(5_000):
            x, y = rng.between(2, 10**12), rng.between(2, 10**12)
            o = rng.between(1, y - 1)
            tier = FEE_TIERS_BPS[rng.below(len(FEE_TIERS_BPS))]
            paid = quote_exact_out(x, y, o, tier)
            self.assertGreaterEqual(quote_exact_in(x, y, paid, tier), o)
            if paid > 1:
                self.assertLess(quote_exact_in(x, y, paid - 1, tier), o)

    def test_swap_exact_out_moves_exactly_what_it_reports(self) -> None:
        pool = ConstantProductPool(1_000_000, 1_000_000, 30)
        k = pool.k
        paid = pool.swap_exact_out(996, x_to_y=True)
        self.assertEqual(paid, quote_exact_out(1_000_000, 1_000_000, 996, 30))
        self.assertEqual((pool.reserve_x, pool.reserve_y), (1_000_000 + paid, 1_000_000 - 996))
        self.assertGreaterEqual(pool.k, k)
        paid_back = pool.swap_exact_out(500, x_to_y=False)
        self.assertEqual(pool.reserve_x, 1_000_000 + paid - 500)
        self.assertEqual(pool.reserve_y, 1_000_000 - 996 + paid_back)

    def test_max_in_refuses_and_leaves_the_pool_unchanged(self) -> None:
        pool = ConstantProductPool(1_000_000, 1_000_000, 30)
        need = pool.quote_exact_out(996, x_to_y=True)
        with self.assertRaises(PoolError):
            pool.swap_exact_out(996, x_to_y=True, max_in=need - 1)
        self.assertEqual((pool.reserve_x, pool.reserve_y), (1_000_000, 1_000_000))
        self.assertEqual(pool.swap_exact_out(996, x_to_y=True, max_in=need), need)

    def test_an_output_outside_the_reserve_is_refused(self) -> None:
        pool = ConstantProductPool(1_000, 1_000, 30)
        for bad in (0, -1, 1_000, 1_001):
            with self.assertRaises(PoolError):
                pool.quote_exact_out(bad, x_to_y=True)


class FeeTiers(unittest.TestCase):
    def test_every_tier_matches_the_reference(self) -> None:
        rng = Rng(23)
        for tier in FEE_TIERS_BPS:
            for _ in range(500):
                pool = ConstantProductPool(rng.between(1, 10**18), rng.between(1, 10**18), tier)
                amount = rng.between(1, pool.reserve_x)
                out = pool.quote_exact_in(amount, x_to_y=True)
                exact = exact_out(pool.reserve_x, pool.reserve_y, amount, tier)
                self.assertTrue(0 <= exact - out < 1)

    def test_a_higher_tier_never_pays_more(self) -> None:
        rng = Rng(29)
        for _ in range(2_000):
            x, y, a = rng.between(1, 10**15), rng.between(1, 10**15), rng.between(1, 10**15)
            outs = [quote_exact_in(x, y, a, tier) for tier in FEE_TIERS_BPS]
            self.assertEqual(outs, sorted(outs, reverse=True))

    def test_the_cli_runs_each_tier(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for tier in FEE_TIERS_BPS:
                out = Path(tmp) / f"fills_{tier}.csv"
                cmd = [sys.executable, "-m", "dexlab", "run", "--seed", "1", "--slots", "20", "--traders", "4",
                       "--fee-bps", str(tier), "--out", str(out)]
                done = subprocess.run(cmd, cwd=ROOT, check=True, capture_output=True, text=True)
                self.assertTrue(json.loads(done.stdout)["k_never_fell"])
            bad = [sys.executable, "-m", "dexlab", "run", "--seed", "1", "--slots", "1", "--traders", "1", "--fee-bps", "7"]
            self.assertNotEqual(subprocess.run(bad, cwd=ROOT, capture_output=True).returncode, 0)


class TenThousandSwapsThroughTheCli(unittest.TestCase):
    def test_the_cli_matches_the_reference_on_10000_swaps(self) -> None:
        swaps = random_swaps(seed=2026, n=10_000)
        done = subprocess.run(
            [sys.executable, "-m", "dexlab", "quote"],
            input=json.dumps(swaps),
            capture_output=True,
            text=True,
            cwd=ROOT,
            check=True,
        )
        outs = json.loads(done.stdout)
        self.assertEqual(len(outs), len(swaps))
        for s, out in zip(swaps, outs, strict=True):
            exact = exact_out(s["reserve_in"], s["reserve_out"], s["amount_in"], s["fee_bps"])
            self.assertTrue(0 <= exact - out < 1, s)


if __name__ == "__main__":
    unittest.main()
