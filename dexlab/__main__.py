"""Command line: `python -m dexlab run ...` simulates; `python -m dexlab quote` answers swap quotes as JSON.

`quote` reads a JSON list of {"reserve_in", "reserve_out", "amount_in", "fee_bps"} on stdin and prints a JSON list of
outputs, so tests (and other languages) can check the pool math in bulk.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from dexlab.amm import FEE_TIERS_BPS, quote_exact_in
from dexlab.sim import POOL_TYPES, SimConfig, fills_csv, pool_price_e9, prices_csv, run, summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="lab", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    run_p = sub.add_parser("run", help="simulate traders against one pool through the chain")
    run_p.add_argument("--config", type=Path, help="a JSON SimConfig (as in data/scenarios); replaces the flags below")
    run_p.add_argument("--seed", type=int)
    run_p.add_argument("--slots", type=int)
    run_p.add_argument("--traders", type=int)
    run_p.add_argument("--fee-bps", type=int, choices=FEE_TIERS_BPS, default=30, help="the pool's fee tier")
    run_p.add_argument("--prices-out", type=Path, help="also write the pool price at the end of each slot, as CSV")
    run_p.add_argument("--pool", choices=POOL_TYPES, default="constant_product", help="the pool design")
    run_p.add_argument("--out", type=Path, default=Path("fills.csv"), help="where the fills CSV is written")
    sub.add_parser("quote", help="read swaps as JSON on stdin, print outputs as JSON")
    args = parser.parse_args(argv)

    if args.command == "quote":
        swaps = json.load(sys.stdin)
        outs = [quote_exact_in(s["reserve_in"], s["reserve_out"], s["amount_in"], s["fee_bps"]) for s in swaps]
        json.dump(outs, sys.stdout)
        return 0

    if args.config is not None:
        cfg = SimConfig.from_json(args.config.read_text())
    elif None in (args.seed, args.slots, args.traders):
        parser.error("run needs --config, or all of --seed, --slots and --traders")
    else:
        cfg = SimConfig(
            seed=args.seed, slots=args.slots, traders=args.traders, fee_bps=args.fee_bps, pool_type=args.pool
        )
    start_k = cfg.reserve_x * cfg.reserve_y
    prices: list[tuple[int, int]] = []
    rows, pool = run(cfg, on_slot=lambda slot, p: prices.append((slot, pool_price_e9(p))))
    args.out.write_text(fills_csv(rows))
    if args.prices_out is not None:
        args.prices_out.write_text(prices_csv(prices))
    print(json.dumps(summary(rows, pool, start_k), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
