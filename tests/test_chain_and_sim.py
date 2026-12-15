"""The scheduler's ordering, compute limit and expiry, and that a run is fully determined by its seed."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from math import isqrt
from pathlib import Path

from dexlab.amm import ConstantProductPool
from dexlab.chain import Chain, Tx
from dexlab.rng import Rng
from dexlab.sim import (
    SimConfig,
    concentrated_pool,
    fills_csv,
    format_e9,
    pool_price_e9,
    prices_csv,
    run,
    shortfall_bps,
    sizing_reserves,
    summary,
)

ROOT = Path(__file__).resolve().parents[1]


def tx(tx_id: int, fee: int, units: int, submit: int = 0, expiry: int = 10) -> Tx:
    return Tx(tx_id=tx_id, priority_fee=fee, compute_units=units, submit_slot=submit, expiry_slot=expiry)


class Scheduler(unittest.TestCase):
    def test_highest_priority_lands_first_up_to_the_compute_limit(self) -> None:
        chain = Chain(compute_limit=300)
        for t in (tx(0, fee=5, units=200), tx(1, fee=9, units=200), tx(2, fee=7, units=100)):
            chain.submit(t)
        landed: list[int] = []
        outcomes = chain.produce_slot(lambda t, _slot: landed.append(t.tx_id))
        self.assertEqual(landed, [1, 2])
        self.assertEqual([o.tx.tx_id for o in outcomes if o.landed], [1, 2])
        self.assertEqual([t.tx_id for t in chain.pending], [0])

    def test_ties_break_by_submit_slot_then_id(self) -> None:
        chain = Chain(compute_limit=1_000)
        for t in (tx(3, 5, 1, submit=1), tx(2, 5, 1, submit=0), tx(1, 5, 1, submit=1)):
            chain.submit(t)
        landed: list[int] = []
        chain.produce_slot(lambda t, _slot: landed.append(t.tx_id))
        self.assertEqual(landed, [2, 1, 3])

    def test_a_waiting_transaction_expires_after_its_last_slot(self) -> None:
        chain = Chain(compute_limit=100)
        chain.submit(tx(0, fee=9, units=100, expiry=5))
        chain.submit(tx(1, fee=1, units=100, expiry=0))
        first = chain.produce_slot(lambda *_: None)
        self.assertEqual([(o.tx.tx_id, o.landed) for o in first], [(0, True)])
        second = chain.produce_slot(lambda *_: None)
        self.assertEqual([(o.tx.tx_id, o.landed) for o in second], [(1, False)])
        self.assertEqual(chain.pending, [])

    def test_a_transaction_bigger_than_a_slot_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            Chain(compute_limit=10).submit(tx(0, 1, 11))


class Determinism(unittest.TestCase):
    def test_the_rng_is_fixed_by_its_seed(self) -> None:
        a, b, c = Rng(42), Rng(42), Rng(43)
        seq_a = [a.next_u64() for _ in range(100)]
        self.assertEqual(seq_a, [b.next_u64() for _ in range(100)])
        self.assertNotEqual(seq_a, [c.next_u64() for _ in range(100)])

    def test_below_handles_ranges_wider_than_64_bits(self) -> None:
        rng = Rng(1)
        draws = [rng.below(10**30) for _ in range(2_000)]
        self.assertTrue(all(0 <= d < 10**30 for d in draws))
        self.assertGreater(max(draws), 10**29)  # values above 2**64 actually occur
        self.assertEqual(Rng(5).below(1 << 64), Rng(5).next_u64())  # exactly 2**64 still takes one word

    def test_two_runs_from_one_seed_are_byte_identical(self) -> None:
        cfg = SimConfig(seed=9, slots=200, traders=12)
        self.assertEqual(fills_csv(run(cfg)[0]), fills_csv(run(cfg)[0]))
        other = SimConfig(seed=10, slots=200, traders=12)
        self.assertNotEqual(fills_csv(run(cfg)[0]), fills_csv(run(other)[0]))

    def test_the_cli_writes_the_same_file_twice(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = [Path(tmp) / f"fills_{i}.csv" for i in range(2)]
            for p in paths:
                cmd = [sys.executable, "-m", "dexlab", "run", "--seed", "5", "--slots", "100", "--traders", "8", "--out", str(p)]
                subprocess.run(cmd, cwd=ROOT, check=True, capture_output=True)
            self.assertEqual(paths[0].read_bytes(), paths[1].read_bytes())


class SimulationInvariants(unittest.TestCase):
    def test_every_fill_respects_its_minimum_and_k_never_falls(self) -> None:
        cfg = SimConfig(seed=3, slots=300, traders=20)
        rows, pool = run(cfg)
        self.assertGreater(len(rows), 0)
        for row in rows:
            if row["status"] == "filled":
                self.assertGreaterEqual(int(row["realized_out"]), int(row["min_out"]))
                self.assertGreaterEqual(int(row["landing_slot"]), int(row["submit_slot"]))
        self.assertGreaterEqual(pool.k, cfg.reserve_x * cfg.reserve_y)

    def test_contention_produces_waits_expiries_and_slippage_failures(self) -> None:
        rows, _ = run(SimConfig(seed=4, slots=300, traders=40))
        statuses = {r["status"] for r in rows}
        self.assertIn("filled", statuses)
        self.assertIn("expired", statuses)
        delays = [int(r["landing_slot"]) - int(r["submit_slot"]) for r in rows if r["status"] == "filled"]
        self.assertGreater(max(delays), 0)


class Shortfall(unittest.TestCase):
    def test_shortfall_is_exact_and_rounds_half_to_even(self) -> None:
        self.assertEqual(shortfall_bps(3, 2), 3333)  # 3333.33...
        self.assertEqual(shortfall_bps(3, 4), -3333)  # floor division would give -3334
        self.assertEqual(shortfall_bps(20_000, 19_999), 0)  # exactly 0.5: to even
        self.assertEqual(shortfall_bps(20_000, 19_997), 2)  # exactly 1.5: to even
        self.assertEqual(shortfall_bps(20_000, 20_001), 0)  # exactly -0.5: to even
        self.assertEqual(shortfall_bps(0, 5), 0)

    def test_failed_trades_count_in_the_landed_mean(self) -> None:
        cfg = SimConfig(seed=4, slots=300, traders=40)
        rows, pool = run(cfg)
        failed = [r for r in rows if r["status"] == "failed_min_out"]
        filled = [r for r in rows if r["status"] == "filled"]
        self.assertGreater(len(failed), 0)
        for r in failed:
            self.assertLess(int(r["landing_out"]), int(r["min_out"]))
            self.assertEqual(r["realized_out"], "")
            self.assertEqual(int(r["shortfall_bps"]), shortfall_bps(int(r["quoted_out"]), int(r["landing_out"])))
        for r in filled:
            self.assertEqual(r["landing_out"], r["realized_out"])
        s = summary(rows, pool, cfg.reserve_x * cfg.reserve_y)
        landed = [int(r["shortfall_bps"]) for r in failed + filled]
        self.assertEqual(s["mean_shortfall_bps_landed"], round(sum(landed) / len(landed), 3))
        # Every failed trade fell short by more than the slippage limit, so leaving them out flatters the mean.
        self.assertGreater(s["mean_shortfall_bps_landed"], s["mean_shortfall_bps_filled"])


class ScenarioKnobs(unittest.TestCase):
    def test_a_config_round_trips_through_json_and_refuses_unknown_keys(self) -> None:
        cfg = SimConfig(seed=1, slots=10, traders=3, spike_start_slot=2, spike_end_slot=4, drain_bps_per_slot=5)
        self.assertEqual(SimConfig.from_json(cfg.to_json()), cfg)
        with self.assertRaises(ValueError):
            SimConfig.from_json('{"seed": 1, "slots": 1, "traders": 1, "colour": "red"}')
        with self.assertRaises(ValueError):
            SimConfig(seed=1, slots=1, traders=1, drain_bps_per_slot=10_000)

    def test_the_cli_runs_a_config_file_like_the_same_flags(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "c.json"
            config.write_text(SimConfig(seed=5, slots=100, traders=8).to_json())
            a, b = Path(tmp) / "a.csv", Path(tmp) / "b.csv"
            base = [sys.executable, "-m", "dexlab", "run"]
            subprocess.run([*base, "--config", str(config), "--out", str(a)], cwd=ROOT, check=True, capture_output=True)
            flags = ["--seed", "5", "--slots", "100", "--traders", "8", "--out", str(b)]
            subprocess.run([*base, *flags], cwd=ROOT, check=True, capture_output=True)
            self.assertEqual(a.read_bytes(), b.read_bytes())
            missing = subprocess.run([*base, "--seed", "5"], cwd=ROOT, capture_output=True)
            self.assertNotEqual(missing.returncode, 0)

    def test_a_fee_spike_brings_more_and_higher_bids_only_inside_its_window(self) -> None:
        cfg = SimConfig(seed=6, slots=60, traders=20, spike_start_slot=20, spike_end_slot=39,
                        spike_submit_chance_per_mille=900, spike_priority_fee_max=100_000)
        rows, _ = run(cfg)
        inside = [r for r in rows if 20 <= int(r["submit_slot"]) <= 39]
        outside = [r for r in rows if not 20 <= int(r["submit_slot"]) <= 39]
        self.assertLessEqual(max(int(r["priority_fee"]) for r in outside), cfg.priority_fee_max)
        self.assertGreater(max(int(r["priority_fee"]) for r in inside), cfg.priority_fee_max)
        self.assertGreater(len(inside), len(outside))  # 20 spike slots outdraw 40 normal ones

    def test_a_liquidity_drain_shrinks_the_pool_but_swaps_never_lower_k(self) -> None:
        cfg = SimConfig(seed=7, slots=200, traders=10, drain_bps_per_slot=50)
        rows, pool = run(cfg)  # run() raises if any single swap lowers k
        s = summary(rows, pool, cfg.reserve_x * cfg.reserve_y)
        self.assertFalse(s["k_never_fell"])
        self.assertLess(pool.reserve_x, cfg.reserve_x // 2)  # 0.995 ** 200 is about 0.37


    def test_fixed_size_traders_keep_their_size_as_the_pool_drains(self) -> None:
        def late_minus_early(size_from_start: bool) -> int:
            cfg = SimConfig(seed=8, slots=400, traders=10, drain_bps_per_slot=50, slippage_bps=10_000,
                            size_from_start_reserves=size_from_start)
            rows = [r for r in run(cfg)[0] if r["status"] == "filled"]
            amounts = [int(r["amount_in"]) for r in rows if r["direction"] == "x_to_y"]
            early, late = amounts[: len(amounts) // 4], amounts[-len(amounts) // 4 :]
            self.assertGreater(len(early), 50)
            return sum(late) // len(late) - sum(early) // len(early)

        self.assertLess(late_minus_early(False), 0)  # sizes shrink with the pool
        # Fixed sizes: no trend in size (only sampling noise, well under 30% of the 2.5e9 mean)
        self.assertLess(abs(late_minus_early(True)), 750_000_000)


class EitherPool(unittest.TestCase):
    def test_the_concentrated_layout_is_deeper_at_the_price_with_fewer_tokens(self) -> None:
        cfg = SimConfig(seed=1, slots=1, traders=1, pool_type="concentrated")
        pool = concentrated_pool(cfg)
        depth = isqrt(cfg.reserve_x * cfg.reserve_y)
        self.assertEqual(pool.liquidity, depth // 2 + 4 * (depth // 4))  # every range covers the starting price
        self.assertLess(pool.balance_x, cfg.reserve_x)
        self.assertLess(pool.balance_y, cfg.reserve_y)
        # Trades are sized from equal-value reserves: x * price is y, to rounding.
        x, y = sizing_reserves(pool, cfg)
        self.assertLess(abs(x * pool.sqrt_price**2 // 2**192 - y), y // 10**9)

    def test_a_concentrated_run_is_deterministic_and_respects_every_minimum(self) -> None:
        cfg = SimConfig(seed=9, slots=150, traders=12, pool_type="concentrated")
        rows, pool = run(cfg)
        self.assertEqual(fills_csv(rows), fills_csv(run(cfg)[0]))
        filled = [r for r in rows if r["status"] == "filled"]
        self.assertGreater(len(filled), 100)
        for r in filled:
            self.assertGreaterEqual(int(r["realized_out"]), int(r["min_out"]))
        s = summary(rows, pool, 0)
        self.assertNotIn("k_end", s)
        self.assertEqual(s["tick_end"], pool.tick)

    def test_the_cli_runs_either_pool_and_refuses_others(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            outs = {}
            for kind in ("constant_product", "concentrated"):
                out = Path(tmp) / f"{kind}.csv"
                cmd = [sys.executable, "-m", "dexlab", "run", "--seed", "3", "--slots", "60", "--traders", "8",
                       "--pool", kind, "--out", str(out)]
                subprocess.run(cmd, cwd=ROOT, check=True, capture_output=True)
                outs[kind] = out.read_bytes()
            self.assertNotEqual(outs["constant_product"], outs["concentrated"])
            config = Path(tmp) / "c.json"
            config.write_text(SimConfig(seed=3, slots=60, traders=8, pool_type="concentrated").to_json())
            again = Path(tmp) / "again.csv"
            cmd = [sys.executable, "-m", "dexlab", "run", "--config", str(config), "--out", str(again)]
            subprocess.run(cmd, cwd=ROOT, check=True, capture_output=True)
            self.assertEqual(again.read_bytes(), outs["concentrated"])
            bad = [sys.executable, "-m", "dexlab", "run", "--seed", "1", "--slots", "1", "--traders", "1", "--pool", "x"]
            self.assertNotEqual(subprocess.run(bad, cwd=ROOT, capture_output=True).returncode, 0)
        with self.assertRaises(ValueError):
            SimConfig(seed=1, slots=1, traders=1, pool_type="order_book")


class PricePerSlot(unittest.TestCase):
    def test_on_slot_sees_every_slot_and_does_not_change_the_run(self) -> None:
        cfg = SimConfig(seed=2, slots=50, traders=6)
        seen: list[tuple[int, int, int]] = []
        rows, pool = run(cfg, on_slot=lambda slot, p: seen.append((slot, p.reserve_x, p.reserve_y)))
        self.assertEqual([s[0] for s in seen], list(range(50)))
        self.assertEqual(seen[-1][1:], (pool.reserve_x, pool.reserve_y))
        self.assertEqual(fills_csv(rows), fills_csv(run(cfg)[0]))

    def test_prices_are_exact_and_formatted_without_floats(self) -> None:
        self.assertEqual(format_e9(50 * 10**9), "50.000000000")
        self.assertEqual(format_e9(123_456_789), "0.123456789")
        cfg = SimConfig(seed=1, slots=1, traders=1)
        concentrated = concentrated_pool(SimConfig(seed=1, slots=1, traders=1, pool_type="concentrated"))
        self.assertEqual(pool_price_e9(concentrated) // 10**6, 49_999)  # the root is rounded down: just under 50
        self.assertEqual(pool_price_e9(ConstantProductPool(cfg.reserve_x, cfg.reserve_y, 30)), 50 * 10**9)
        self.assertEqual(prices_csv([(0, 50 * 10**9), (1, 51_500_000_000)]), "slot,price\n0,50.000000000\n1,51.500000000\n")

    def test_the_cli_writes_one_price_per_slot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out, prices = Path(tmp) / "f.csv", Path(tmp) / "p.csv"
            for kind in ("constant_product", "concentrated"):
                cmd = [sys.executable, "-m", "dexlab", "run", "--seed", "4", "--slots", "30", "--traders", "5",
                       "--pool", kind, "--out", str(out), "--prices-out", str(prices)]
                subprocess.run(cmd, cwd=ROOT, check=True, capture_output=True)
                lines = prices.read_text().splitlines()
                self.assertEqual(lines[0], "slot,price")
                self.assertEqual([int(line.split(",")[0]) for line in lines[1:]], list(range(30)))


if __name__ == "__main__":
    unittest.main()
