"""Run the pipeline for every built dataset:

    python -m ercot_data update      # daily incremental (what the daily schedule runs)
    python -m ercot_data backfill    # everything since 2025-12-05 (safe to re-run)
    python -m ercot_data rebuild     # re-parse stored raw files, no downloads

Exits non-zero if any dataset's validation FAILs, so a scheduler can alert on it.
"""

import argparse
import sys
from datetime import datetime

from . import actual_load, da_prices, load_forecast, rt_prices, weather
from .wind_solar import SOLAR, WIND
from .archive import DATA_DIR

DATASETS = {"rt_prices": rt_prices, "da_prices": da_prices, "load_forecast": load_forecast,
            "wind": WIND, "solar": SOLAR, "actual_load": actual_load, "weather": weather}    # more are added here as they're built


def main(argv=None):
    p = argparse.ArgumentParser(description="ERCOT data pipeline")
    p.add_argument("mode", choices=["backfill", "update", "rebuild"])
    p.add_argument("--only", choices=sorted(DATASETS), help="run one dataset only")
    a = p.parse_args(argv)
    print(f"{datetime.now():%Y-%m-%d %H:%M} {a.mode}; data folder: {DATA_DIR}")
    ok = True
    for name, module in DATASETS.items():
        if a.only and name != a.only:
            continue
        report = module.run(a.mode)
        print(f"{name}: {'OK' if report['ok'] else 'FAILED'}")
        ok &= report["ok"]
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
