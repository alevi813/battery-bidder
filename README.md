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
.venv/bin/python -m ercot_data backfill   # first time: everything since 2025-12-05 (~1 h, ~1.1 GB; safe to re-run)
.venv/bin/python -m ercot_data update     # afterwards, e.g. daily: only new files
.venv/bin/python -m ercot_data rebuild    # re-parse stored raw files, no downloads
.venv/bin/python -m ercot_data update --only da_prices   # one dataset
.venv/bin/python -m pytest -q             # includes checks on the built data, if present
```

Each run ends by writing a data-quality report per dataset to `data/reports/<dataset>/latest.md`
(PASS / FLAG = worth a look / FAIL), and exits non-zero if any check FAILs. The API is called at
most once per 2.5 s; an interrupted run can simply be re-run.

## Datasets

| Dataset (`--only` name) | Report | Rows | Partitioned by | Size / year |
|---|---|---|---|---|
| `rt_prices_hb_houston` (`rt_prices`) | NP6-905-CD | one per 15-min interval | delivery month | 2 MB |
| `da_prices_hb_houston` (`da_prices`) | NP4-190-CD | one per hour | delivery month | < 1 MB |
| `load_forecast` (`load_forecast`) | NP3-565-CD | vintage × model × target hour (8 models; Coast + system total) | posting month | ~155 MB |
| `wind_forecast` (`wind`) | NP4-732-CD | vintage × target hour (48 h back, 7 days ahead) | posting month | ~85 MB |
| `solar_forecast` (`solar`) | NP4-737-CD | vintage × target hour | posting month | small |
| `actual_load` (`actual_load`) | NP6-345-CD | one per hour (8 weather zones + total) | delivery month | < 1 MB |
| `weather_forecast` (`weather`) | IEM MOS archive (not ERCOT) | model × station × run × forecast time (GFS and NBM, 12 Texas airports, every 3 h out to 72 h) | run month (UTC) | ~4.5 MB (raw files ~100 MB) |

Every row has `interval_start_utc` / `interval_end_utc` (exact), `interval_start_cpt` /
`interval_end_cpt` (local wall clock; on the fall-back day `dst_flag` tells the two 01:00s apart),
ERCOT's own date/hour/DST fields, and `published_at` (UTC, when ERCOT posted the file). Forecast
tables also have `hours_ahead` (target-hour end minus `published_at`; **<= 0 means the hour had
already ended, so it isn't a forecast**). Each module's docstring explains its columns.

The weather table is different: its forecasts are for an instant, not an interval, so it has
`run_time_utc`, `valid_time_utc` / `valid_time_cpt`, and `published_at` = run time + 5 h. That
delay is an **assumption** (the archive has no publication times); see `ercot_data/weather.py`.

Actual wind/solar output per hour comes from the forecast tables (the latest posted `system_wide_gen`):
`WIND.actuals()` / `SOLAR.actuals()` in `ercot_data/wind_solar.py`.

### Exploring

```bash
.venv/bin/jupyter lab notebooks/explore.ipynb
```

RT vs DA prices for a week, the load forecast for one hour across all its vintages, and what a
day-ahead bidder knew (load, wind, solar forecasts) vs what happened. Change the parameters at the top.

In Python, each module has `load(where=...)`:

```python
from ercot_data import load_forecast
lf = load_forecast.load(where="in_use and interval_start_cpt = '2026-12-02 17:00' and hours_ahead > 0")
```

Or with DuckDB directly:

```sql
SET TimeZone = 'UTC';
SELECT interval_start_cpt, price, published_at
FROM read_parquet('data/clean/dataset=rt_prices_hb_houston/*/*.parquet', hive_partitioning = true)
WHERE month = '2026-11'
ORDER BY interval_start_utc;
```

## Data layout

```
data/raw/<emil-id>/<YYYY-MM>/<docId>.zip                 files exactly as ERCOT posted them (one per docId)
data/raw/<emil-id>/manifest.jsonl                        archive listing of every downloaded file (postDatetime etc.)
data/raw/iem_mos/<model>/<station>/<YYYY-MM>.csv         weather forecasts as downloaded from IEM (+ manifest.jsonl)
data/clean/dataset=<name>/month=<YYYY-MM>/data.parquet   cleaned tables
data/reports/<name>/                                     data-quality report per run
```

## Code

- `ercot_data/client.py`: shared HTTP client (auth, rate limiting, retries, bulk download)
- `ercot_data/archive.py`: raw layer, listing and downloading archive files idempotently
- `ercot_data/dataset.py`: what every dataset shares (partitions, loading, time columns, the run steps)
- `ercot_data/timeutil.py`: ERCOT interval-ending CPT times to UTC; the DST convention is documented at the top
- `ercot_data/validate.py`: checks and the data-quality report
- `ercot_data/rt_prices.py`, `da_prices.py`, `load_forecast.py`, `wind_solar.py`, `actual_load.py`: one module per dataset
- `ercot_data/weather.py`: weather forecasts from the Iowa Environmental Mesonet (needs network access to
  `mesonet.agron.iastate.edu`; no credentials)
- `ercot_data/__main__.py`: `python -m ercot_data ...` runs every dataset
- `notebooks/explore.ipynb`: exploration notebook
- `tests/`: offline tests, plus `test_data_*.py`, which check the real data once it's built
