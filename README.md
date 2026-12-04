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

In a Claude Code cloud environment the key can instead be a **network secret** for host
`api.ercot.com` with header name `Ocp-Apim-Subscription-Key` (not `Authorization`, which carries
the hourly token). Then leave `ERCOT_API_SUBSCRIPTION_KEY` unset. Username and password must still
be environment variables, since they go in the body of the login request.

## Layout (so far)

- `ercot_data/client.py`: shared HTTP client (auth, rate limiting, retries)
- `ercot_data/timeutil.py`: ERCOT interval-ending CPT times to UTC; the DST convention is documented at the top
- `tests/`: offline tests

Dataset modules, backfill/update commands and validation are added one dataset at a time.
