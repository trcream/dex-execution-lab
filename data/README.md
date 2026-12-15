# Generated data

Everything here is generated from a seed by `scripts/make_data.py`. None of it is real market, chain or price data.
`tests/test_data.py` regenerates every file and checks it byte for byte, so the files always match the code.

To rewrite all of it:

```bash
.venv/bin/python scripts/make_data.py
```

## scenarios/

Six named market scenarios. Each folder holds:

- `config.json`: every simulator setting for the run, seed included;
- `fills.csv`: one row per transaction (columns as in the main README);
- `summary.json`: the run's summary;
- `prices.csv`: the pool price (Y per X, nine decimals) at the end of every slot.

Any one replays exactly from its config with the CLI. For example:

```bash
.venv/bin/python -m dexlab run --config data/scenarios/calm/config.json --out calm_fills.csv \
  --prices-out calm_prices.csv > calm_summary.json
```

writes the same `fills.csv`, `prices.csv` and `summary.json`, byte for byte.

| Scenario | Seed | Slots | Traders | Fee tier | What's different from the defaults |
|---|---|---|---|---|---|
| `calm` | 101 | 500 | 20 | 5 bps | fewer, smaller trades (up to 0.1% of a reserve), 0.5% slippage limit |
| `volatile` | 102 | 500 | 40 | 100 bps | trades up to 3% of a reserve, 3% slippage limit |
| `liquidity_drain` | 103 | 500 | 30 | 30 bps | 0.2% of each reserve withdrawn every slot; trades sized from the starting reserves |
| `priority_fee_spike` | 104 | 500 | 40 | 30 bps | slots 200 to 299: 80% submit chance (from 30%) and bids up to 200,000 (from 10,000) |
| `congested_chain` | 105 | 500 | 60 | 30 bps | half the compute per slot (600,000 units), transactions live 2 slots (from 4) |
| `concentrated_liquidity` | 106 | 500 | 40 | 30 bps | a concentrated-liquidity pool (`pool_type`), otherwise the defaults |

The whole folder is about 3 MB. Larger runs are made on demand with the CLI and never committed; `data/` stays under
50 MB.
