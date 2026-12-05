# battery-bidder

Phase 0: a clean historical ERCOT market-data set (from RTC+B go-live, 2025-12-05, onward)
for perfect-foresight and naive-rule benchmarks of a 100 MW / 200 MWh battery at Houston Hub.
Plain scheduled Python, no agent.

See [RESEARCH.md](RESEARCH.md) for the data sources, report IDs and open questions.

## Setup

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest -q
```

### ERCOT API credentials

Register at https://apiexplorer.ercot.com, subscribe to the Public API product and copy the
primary key. The client reads three environment variables:

| Variable | Value |
|---|---|
| `ERCOT_API_SUBSCRIPTION_KEY` | primary key from your API Explorer profile |
| `ERCOT_API_USERNAME` | the email you registered with |
| `ERCOT_API_PASSWORD` | your API Explorer password |

The client exchanges the username and password for a one-hour ID token and renews it as needed.

Use environment variables for all three. (Supplying the key as a Claude Code *network secret*
instead made every data call fail with HTTP 401, so don't.)

## Running (locally)

All data is saved in `data/` inside the repo (git-ignored, so it is never pushed), wherever you run
from. Set `BATTERY_DATA_DIR` to keep it somewhere else.

```bash
.venv/bin/python -m ercot_data backfill   # first time: everything since 2025-12-05 (~15 min, safe to re-run)
.venv/bin/python -m ercot_data update     # afterwards, e.g. daily: only new files
.venv/bin/python -m ercot_data rebuild    # re-parse stored raw files, no downloads
.venv/bin/python -m pytest -q             # includes checks on the built data, if present
```

Size: about 1 GB of raw files plus ~0.15 GB of tables per year once all datasets are built
(RT prices alone: ~280 MB raw, 2 MB cleaned).

### Exploring

```bash
.venv/bin/jupyter lab notebooks/explore.ipynb
```

One week of Houston Hub RT vs DA prices, and the load forecast for one hour across all its vintages.
Change the parameters at the top and re-run.

Each run ends by writing a data-quality report to `data/reports/<dataset>/` (`latest.md`), and exits
non-zero if a check FAILs. The API is called at most once per 2.5 s.

Query the tables with DuckDB:

```sql
SET TimeZone = 'UTC';
SELECT interval_start_cpt, price, published_at
FROM read_parquet('data/clean/*/*/*.parquet', hive_partitioning = true)
WHERE dataset = 'rt_prices_hb_houston' AND month = '2026-11'
ORDER BY interval_start_utc;
```

## Data layout

```
data/raw/<emil-id>/<YYYY-MM>/<docId>.zip           files exactly as ERCOT posted them (one per docId)
data/raw/<emil-id>/manifest.jsonl                  archive listing of every downloaded file (postDatetime etc.)
data/clean/dataset=<name>/month=<YYYY-MM>/data.parquet   cleaned tables, partitioned by delivery month
data/reports/<name>/                               data-quality report per run
```

`data/` is not committed. Every cleaned row has `interval_start_utc` / `interval_end_utc` (exact),
`interval_start_cpt` / `interval_end_cpt` (local wall clock), ERCOT's own date/hour/interval/DST
fields, and `published_at` (UTC, from the archive's postDatetime).

| Dataset | Module | Report | Rows |
|---|---|---|---|
| `rt_prices_hb_houston` | `ercot_data/rt_prices.py` | NP6-905-CD | one per 15-min interval |

## Code

- `ercot_data/client.py`: shared HTTP client (auth, rate limiting, retries, bulk download)
- `ercot_data/archive.py`: raw layer, listing and downloading archive files idempotently, shared by all datasets
- `ercot_data/timeutil.py`: ERCOT interval-ending CPT times to UTC; the DST convention is documented at the top
- `ercot_data/validate.py`: checks and the data-quality report
- `ercot_data/rt_prices.py`: dataset 1
- `ercot_data/__main__.py`: `python -m ercot_data ...` runs every built dataset
- `notebooks/explore.ipynb`: exploration notebook
- `tests/`: offline tests, plus `test_data_*.py`, which check the real data once it's built
