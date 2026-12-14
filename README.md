# DEX execution lab

A lab for measuring what a swap on a decentralized exchange really costs. It runs on one machine, with no network:
a simulated slot-based chain, AMM pools in exact integer math, and generated traders.

The price you're quoted isn't always the price you get. Between the quote and the fill, other swaps move the pool, your
transaction competes on priority fee for limited room in each slot, and it may land late, fail its minimum output or
expire. This project models each of those pieces exactly and deterministically, so every cost can be measured and
explained.

## What it does today

- **Constant-product pool** (`dexlab/amm/cpmm.py`): x * y = k in exact integer math. Each pool has one of four fee
  tiers: 1, 5, 30 or 100 basis points. Swaps can fix the input (the output rounds down) or the output (the input rounds
  up). Each is one division at the end, rounded in the pool's favour, so a trader never receives more or pays less than
  the exact curve.
  An exact-input swap can be given a minimum output, and an exact-output swap a maximum input; outside it the swap is
  refused and the pool left unchanged.
- **Slot-based chain** (`dexlab/chain.py`): each slot includes pending transactions by priority fee, highest first, up to
  a compute limit. Ties break by submit slot, then id. A transaction that doesn't fit waits, and expires after its last
  slot.
- **Simulator and CLI** (`dexlab/sim.py`, `python -m dexlab`): generated traders quote, submit with a priority fee and a
  slippage tolerance, and land some slots later. Each transaction is written to CSV with its quoted and realized output,
  landing slot and status. A summary goes to stdout. A run is set by flags or by a JSON config (`--config`), which can
  also set the priority-fee range, a window of surging demand and bids (a fee spike), and a liquidity provider
  withdrawing a share of both reserves every slot (a drain). Trades are sized from the pool's current reserves, or
  from its starting reserves so traders keep their size while a pool drains.
- **Generated scenarios** (`data/scenarios/`, made by `scripts/make_data.py`): five named runs (calm, volatile,
  liquidity drain, priority-fee spike, congested chain), each with its config, fills CSV and summary saved as golden
  outputs. `data/README.md` lists each seed and how to replay it.
- **Deterministic:** the random numbers come from our own xoshiro256** generator rather than `random`, so the same seed
  gives the same CSV byte for byte.

## What the tests check

- The rounding contract (`docs/math.md`): exact-input outputs are the exact answer rounded down, exact-output inputs
  the exact answer rounded up and the smallest input that reaches the output, on 5,000 random swaps each.
- Pool output equals the exact rational answer (`fractions.Fraction`, `tests/reference.py`) rounded down, on 2,000
  random swaps in-process and 10,000 more through the CLI's `quote` command.
- No free value (`tests/test_no_free_value.py`): no sequence of swaps, in either direction, exact input or exact output,
  on any tier, leaves the trader better off at the pool's starting price. A seeded loop runs 6,000 sequences, on large
  pools and on tiny ones where rounding matters most. With hypothesis installed, it also searches 500 generated cases,
  deterministically (`derandomize=True`).
- `k` never falls over 5,000 random swaps, and a round trip (X to Y and back) never returns more than was paid.
- Every fee tier matches the reference, a higher tier never pays more for the same swap, and the CLI runs each tier
  and refuses any other fee.
- A swap below its minimum output is refused and leaves the pool unchanged; bad pool inputs are refused.
- The scheduler's fee ordering, tie-breaks, compute limit and expiry.
- The same seed gives byte-identical runs, in-process and through the CLI; every fill meets its minimum output.
- A config file round-trips through JSON and runs exactly like the same flags; a fee spike raises bids and submissions
  only inside its window; a drain shrinks the pool while no single swap lowers k.
- Every file in `data/` regenerates byte for byte from `scripts/make_data.py`, the CLI replays each scenario from its
  config to the same fills and summary, and `data/` stays under 50 MB.
- Shortfall rounds half to even exactly, and failed trades are counted in the landed mean at what they were offered.

## Run it

```bash
python3 -m dexlab run --seed 1 --slots 500 --traders 40 --out fills.csv   # add --fee-bps 1|5|30|100 (default 30)
python3 -m dexlab run --config my_config.json --out fills.csv     # every SimConfig field, in JSON
echo '[{"reserve_in":1000000,"reserve_out":1000000,"amount_in":1000,"fee_bps":30}]' | python3 -m dexlab quote
```

`landing_out` in the CSV is what the pool offered when the transaction landed. A `filled` transaction received it; a
`failed_min_out` one was refused because it was below `min_out`. `shortfall_bps` is how far `landing_out` fell below the
quote, rounded half to even: positive is worse than quoted, negative means the pool moved in the trader's favour. The
summary gives the mean shortfall of fills alone and of every landed transaction. The second is the honest one, because the
trades that moved most against the trader fail their minimum and would otherwise drop out of the average.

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
