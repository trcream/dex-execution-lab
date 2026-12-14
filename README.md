# DEX execution lab

A lab for measuring what a swap on a decentralized exchange really costs. It runs on one machine, with no network:
a simulated slot-based chain, AMM pools in exact integer math, and generated traders.

The price you're quoted isn't always the price you get. Between the quote and the fill, other swaps move the pool, your
transaction competes on priority fee for limited room in each slot, and it may land late, fail its minimum output or
expire. This project models each of those pieces exactly and deterministically, so every cost can be measured and
explained.

## What works today

- **Constant-product pool** (`dexlab/amm/cpmm.py`): x * y = k with a fee in basis points, in exact integer math. Every
  division rounds down, in the pool's favour, so a trade never receives more than the exact answer. A swap can be given a
  minimum output and is refused below it.
- **Slot-based chain** (`dexlab/chain.py`): each slot includes pending transactions by priority fee, highest first, up to
  a compute limit. Ties break by submit slot, then id. A transaction that doesn't fit waits, and expires after its last
  slot.
- **Simulator and CLI** (`dexlab/sim.py`, `python -m dexlab`): generated traders quote, submit with a priority fee and a
  slippage tolerance, and land some slots later. Each transaction is written to CSV with its quoted and realized output,
  landing slot and status. A summary goes to stdout.
- **Deterministic:** the random numbers come from our own xoshiro256** generator, so the same seed gives the same CSV byte
  for byte, on any Python version.
- **Checked against an exact reference** (`tests/reference.py`): 10,000 random swaps through the CLI match exact rational
  arithmetic (`fractions.Fraction`), each within one unit and never above it.

## Run it

```bash
python3 -m dexlab run --seed 1 --slots 500 --traders 40 --out fills.csv
echo '[{"reserve_in":1000000,"reserve_out":1000000,"amount_in":1000,"fee_bps":30}]' | python3 -m dexlab quote
```

`shortfall_bps` in the CSV is how far the realized output fell below the quote: positive is worse than quoted, negative
means the pool moved in the trader's favour before the transaction landed.

## Test it (offline)

The code and the tests use only the Python standard library (3.12 or newer), so they run with no install and no network:

```bash
python3 -m unittest discover -s tests -t .
```

pytest runs the same tests (`python3 -m pytest`). For an offline Linux x86_64 machine, the repo carries the wheels for
pytest and hypothesis and their dependencies, built for Python 3.12, in `vendor/wheels`:

```bash
python3.12 -m venv .venv && . .venv/bin/activate
pip install --no-index --find-links vendor/wheels pytest hypothesis
python -m pytest
```

`scripts/vendor_wheels.sh` refreshes them, on a machine with internet.

## Roadmap

1. Constant-product pool: more fee tiers, and a property-based test suite (hypothesis) for the no-free-value rule.
2. Concentrated-liquidity pool: liquidity in price ranges with ticks, fee growth and positions, checked against the
   published formulas.
3. Bin-based pool: liquidity in discrete price bins with per-bin fees and a variable fee.
4. Router: split one swap across several pools and multi-hop routes, checked against a brute-force optimum.
5. Chain: a leader schedule, per-transaction compute requests, dropped transactions and deterministic replay of a whole
   run.
6. Generated market activity: arbitrage traders keeping pools aligned, noise traders and liquidity providers.
7. Execution analyzer: a localhost dashboard showing pool depth, a slot timeline and each trade's cost split into fee,
   price impact and price movement while waiting.
8. A Rust core for the pools and the scheduler, behind the same tests, and a throughput target.

## License

MIT, see `LICENSE`.
