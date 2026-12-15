"""Generate data/scenarios/: five named market scenarios, each a config plus its fills and summary as golden outputs.

    .venv/bin/python scripts/make_data.py                 # rewrite data/scenarios/
    .venv/bin/python scripts/make_data.py --out-dir DIR   # write somewhere else (the regeneration test does this)

Every file comes from the configs below through the simulator, so the same code writes the same bytes. Each scenario
directory holds:
    config.json   every SimConfig field; `.venv/bin/python -m dexlab run --config <it>` replays the run
    fills.csv     one row per transaction, exactly as the CLI writes it
    summary.json  the CLI's summary, exactly as it prints it
    prices.csv    the pool price at the end of every slot, exactly as `--prices-out` writes it
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dexlab.sim import SimConfig, fills_csv, pool_price_e9, prices_csv, run, summary  # noqa: E402

SCENARIOS: dict[str, SimConfig] = {
    # A deep pool on the 5 bps tier, small trades, light traffic, tight slippage: quotes hold.
    "calm": SimConfig(
        seed=101, slots=500, traders=20, fee_bps=5,
        submit_chance_per_mille=200, max_trade_bps_of_reserve=10, slippage_bps=50,
    ),
    # Large trades on the 100 bps tier: the pool moves a lot between quote and landing, so slippage limits bite.
    "volatile": SimConfig(
        seed=102, slots=500, traders=40, fee_bps=100,
        max_trade_bps_of_reserve=300, slippage_bps=300,
    ),
    # A liquidity provider withdraws 0.2% of each reserve every slot (about 63% gone by the end) while traders keep
    # their size, so the same trades move the price more and more.
    "liquidity_drain": SimConfig(
        seed=103, slots=500, traders=30, fee_bps=30,
        drain_bps_per_slot=20, size_from_start_reserves=True,
    ),
    # Slots 200 to 299: demand nearly triples and bids go up to 20x, so ordinary bids wait and some expire.
    "priority_fee_spike": SimConfig(
        seed=104, slots=500, traders=40, fee_bps=30,
        spike_start_slot=200, spike_end_slot=299,
        spike_submit_chance_per_mille=800, spike_priority_fee_max=200_000,
    ),
    # The default market on a concentrated pool (dexlab.sim.concentrated_pool): 1.5x the depth at the price with fewer
    # tokens, against the same traders as a constant-product pool would see.
    "concentrated_liquidity": SimConfig(
        seed=106, slots=500, traders=40, fee_bps=30, pool_type="concentrated",
    ),
    # Half the compute per slot, more traders and a short time to live: many transactions never land.
    "congested_chain": SimConfig(
        seed=105, slots=500, traders=60, fee_bps=30,
        compute_limit=600_000, ttl_slots=2,
    ),
}


def scenario_files(cfg: SimConfig) -> dict[str, str]:
    """The three files for one scenario, as text."""
    prices: list[tuple[int, int]] = []
    rows, pool = run(cfg, on_slot=lambda slot, p: prices.append((slot, pool_price_e9(p))))
    stats = summary(rows, pool, cfg.reserve_x * cfg.reserve_y)
    return {
        "config.json": cfg.to_json(),
        "fills.csv": fills_csv(rows),
        "summary.json": json.dumps(stats, indent=2) + "\n",
        "prices.csv": prices_csv(prices),
    }


def write_all(out_dir: Path) -> list[Path]:
    written = []
    for name, cfg in SCENARIOS.items():
        folder = out_dir / name
        folder.mkdir(parents=True, exist_ok=True)
        for filename, text in scenario_files(cfg).items():
            path = folder / filename
            path.write_bytes(text.encode())
            written.append(path)
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out-dir", type=Path, default=ROOT / "data" / "scenarios")
    args = parser.parse_args(argv)
    for path in write_all(args.out_dir):
        print(f"{path.stat().st_size:>10,}  {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
