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
- **Concentrated-liquidity pool** (`dexlab/amm/clmm.py`, math in `dexlab/amm/clmath.py`): liquidity providers place
  positions on tick ranges (tick `t` is the price 1.0001^t). Prices are square roots in 64.96 fixed point. A swap walks
  from tick to tick, adding or removing each crossed tick's liquidity. Fees are tracked as fee growth per unit of
  liquidity, so each position earns its share of every step it was active in. Positions can be minted, burned and
  collected. Every amount is one integer division rounded in the pool's favour: deposits and swap inputs up,
  withdrawals, outputs and fees owed down. Swaps fix the input, with a minimum output; one that would run past the end
  of the tick range is refused.
- **Slot-based chain** (`dexlab/chain.py`): each slot includes pending transactions by priority fee, highest first, up to
  a compute limit. Ties break by submit slot, then id. A transaction that doesn't fit waits, and expires after its last
  slot.
- **Simulator and CLI** (`dexlab/sim.py`, `python -m dexlab`): generated traders quote, submit with a priority fee and a
  slippage tolerance, and land some slots later. Each transaction is written to CSV with its quoted and realized output,
  landing slot and status. A summary goes to stdout. A run is set by flags or by a JSON config (`--config`), which can
  also set the priority-fee range, a window of surging demand and bids (a fee spike), and a liquidity provider
  withdrawing a share of both reserves every slot (a drain). Trades are sized from the pool's current reserves, or
  from its starting reserves so traders keep their size while a pool drains. A run uses either pool (`--pool
  constant_product` or `--pool concentrated`). The concentrated pool starts at the same price with a full-range
  position and four nested ranges: 1.5 times the depth at the price, using fewer tokens. `--prices-out` also
  writes the pool's price (Y per X, nine decimals, exact) at the end of every slot.
- **Generated scenarios** (`data/scenarios/`, made by `scripts/make_data.py`): six named runs (calm, volatile,
  liquidity drain, priority-fee spike, congested chain, and the default market on a concentrated pool), each with its
  config, fills CSV and summary saved as golden outputs. `data/README.md` lists each seed and how to replay it.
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
- Concentrated liquidity, against exact references (`tests/test_clmath.py`, `tests/test_clmm.py`):
  - tick prices are the exact root to within one unit of 2^-96, and strictly increase;
  - every amount and price formula rounds the right way, and swap steps never overpay or overshoot;
  - on 10,000 generated positions, deposits and withdrawals are the exact amounts rounded up and down;
  - in every swap step, the active liquidity is exactly that of the positions covering the price (tick crossing);
  - every position's fees equal its exact share of each step's fee, less under 2 units, and never more in total;
  - swap output never beats an exact walk of the same swap, and is within a few units of input of it;
  - quotes match swaps and change nothing, no sequence of swaps gains value, and every position can always withdraw.
- The viewer (`tests/test_viewer.py`) starts on a free port and from `.venv/bin/python app.py`. Its home and scenario
  pages carry exactly the numbers in `data/scenarios`, and large integers arrive as exact digits. Its Run form gives the
  same summary as the CLI for the same settings, and refuses bad settings with a message. The page loads nothing from
  outside.
- Either pool runs through the simulator and CLI, deterministically. The per-slot price file has one exact price per slot, and
  watching the slots doesn't change the run.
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
.venv/bin/python -m dexlab run --seed 1 --slots 500 --traders 40 --out fills.csv   # add --fee-bps 1|5|30|100 (default 30)
.venv/bin/python -m dexlab run --seed 1 --slots 500 --traders 40 --pool concentrated --out fills.csv
.venv/bin/python -m dexlab run --config my_config.json --out fills.csv     # every SimConfig field, in JSON
echo '[{"reserve_in":1000000,"reserve_out":1000000,"amount_in":1000,"fee_bps":30}]' | .venv/bin/python -m dexlab quote
```

A concentrated-pool run can also record `failed_liquidity`: the swap would have run the price off the end of the tick
range. `landing_out` in the CSV is what the pool offered when the transaction landed. A `filled` transaction received it; a
`failed_min_out` one was refused because it was below `min_out`. `shortfall_bps` is how far `landing_out` fell below the
quote, rounded half to even: positive is worse than quoted, negative means the pool moved in the trader's favour. The
summary gives the mean shortfall of fills alone and of every landed transaction. The second is the honest one, because the
trades that moved most against the trader fail their minimum and would otherwise drop out of the average.

## See it

```bash
.venv/bin/python app.py          # then open http://127.0.0.1:8765
```

A local results viewer, standard library only, serving one plain HTML page with no outside resources:

- **All scenarios:** every scenario in `data/scenarios` in one table: transactions, filled, failed min-out, expired,
  and the mean shortfall in bps (over all landed trades, and over fills only).
- **A scenario:** its summary and config, a chart of the pool price at the end of each slot with a mark wherever a fill
  landed, and its first 200 transactions.
- **Run:** a form for seed, slots, traders, pool type and fee tier. It runs the CLI above into a temporary folder and
  shows that run the same way.

The viewer computes nothing itself; every number is read from the files the simulator wrote. Integers too large for
JavaScript, such as k, are shown as exact digits. It shows results only: the cost breakdown, depth view and slot
timeline are the execution analyzer, on the roadmap.

Each repo uses exactly one virtualenv, `.venv`, on Python 3.12, and every command runs with `.venv/bin/python`.
Create it once (the only command that names another interpreter):

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install --no-index --only-binary=:all: --find-links vendor/wheels pytest hypothesis
```

## Test it (offline)

The code and the tests use only the Python standard library, so they run with no install and no network:

```bash
.venv/bin/python -m unittest discover -s tests -t .
```

pytest runs the same tests (`.venv/bin/python -m pytest`). The repo carries the wheels for pytest and hypothesis and
their dependencies in `vendor/wheels`, built for Linux x86_64 and Python 3.12, so the install above works on the offline
desktop. (The hypothesis wheel contains compiled Linux code, so it won't install on other platforms; there its test
shows as skipped, with the reason.) `scripts/vendor_wheels.sh` refreshes the wheels, on a machine with internet.

## Roadmap

Next, in order. Each milestone is done when its bar is met and tested.

1. **Bin-based pool:** liquidity in discrete price bins, with a per-bin fee and a variable fee. *Bar:* 100,000 random
   swaps match a `Fraction` reference, always rounded in the pool's favour, and no sequence of swaps creates value.
2. **Router:** split one swap across several pools of different designs, including multi-hop routes. *Bar:* on 10,000
   generated swaps across 6 pools, the split is within 0.1% of a brute-force optimum, and never worse than the best
   single pool.
3. **Chain replay:** a leader schedule, per-transaction compute requests, and dropped transactions. *Bar:* the same seed
   reproduces every slot and every inclusion decision of a whole run, byte for byte.
4. **Execution analyzer:** generated arbitrage traders, noise traders and liquidity providers, and a localhost dashboard
   (plain HTML and JavaScript) showing pool depth, a slot timeline and each trade's cost. *Bar:* every trade's quoted
   against realized price, landing delay, and cost split into fee, price impact and movement while waiting, adding up
   to its total shortfall.
5. **Rust core:** the pools and the scheduler in Rust (standard library only), called from Python over JSON lines or
   `ctypes`. *Bar:* the same tests pass against it, and the scheduler handles 50,000 transactions per second.

## License

MIT, see `LICENSE`.
