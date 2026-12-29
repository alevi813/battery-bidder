"""Dataset 1: real-time 15-minute settlement point prices at HB_HOUSTON (report NP6-905-CD).

What the data is: every 15 minutes ERCOT's real-time market (SCED) produces prices, and the
"settlement point price" for each 15-minute interval is what energy is actually settled at.
HB_HOUSTON is the Houston hub: an average over the Houston-area buses, the usual trading
reference for the zone. A battery at Houston Hub would be paid this price for discharging
and pay it for charging in real time.

Each archive file holds ONE interval for ~1,150 settlement points; we keep only HB_HOUSTON.

Usage:
    python -m ercot_data.rt_prices backfill    # everything since 2025-12-05 (idempotent)
    python -m ercot_data.rt_prices update      # daily incremental
    python -m ercot_data.rt_prices rebuild     # re-parse stored raw files, no downloads

Output: data/clean/dataset=rt_prices_hb_houston/month=YYYY-MM/data.parquet, one row per interval:
    settlement_point, settlement_point_type, price ($/MWh)
    delivery_date, delivery_hour, delivery_interval, dst_flag   (ERCOT's own fields, kept as-is)
    interval_start_utc, interval_end_utc                        (exact, tz-aware UTC)
    interval_start_cpt, interval_end_cpt   (local wall clock, America/Chicago, no tz. On the
                                            fall-back day the repeated hour shows the same wall
                                            times twice; dst_flag=True marks the second one.)
    published_at   (UTC; the archive postDatetime of the file the row came from)
    doc_id, source_file, n_postings   (n_postings > 1 means ERCOT re-posted this interval;
                                       we keep the most recently published value)
"""

import argparse
import csv
import re
import sys
from datetime import datetime, timedelta

import pandas as pd

from . import dataset
from .archive import START_DATE
from .dataset import add_interval_times, month_start, next_month
from .timeutil import parse_date

EMIL_ID = "NP6-905-CD"
DATASET = "rt_prices_hb_houston"
SETTLEMENT_POINTS = ("HB_HOUSTON",)
MINUTES = 15
KEY = ["settlement_point", "delivery_date", "delivery_hour", "delivery_interval", "dst_flag"]

# Intervals ERCOT never published: absent from the archive AND from the API's query endpoint
# (checked 2026-12-04). All are Thursdays, three at 15:30-15:45 CPT, which suggests a regular
# system window, but that's my guess, not a documented ERCOT fact. We leave them missing (no
# made-up values); validation reports them as FLAG and FAILs only on gaps not listed here.
KNOWN_GAPS_UTC = ["2026-01-08 21:30", "2026-06-04 20:30", "2026-07-09 20:30",
                  # found in the 2017+ history; no archive file (incl. late retries) and no API rows (2026-12-29):
                  "2023-04-13 20:45", "2023-04-13 21:00",   # another Thursday afternoon, 15:45-16:15 CDT
                  "2025-12-05 05:45",                       # last interval before RTC+B go-live (23:45 CST)
                  "2026-12-28 08:45", "2026-12-28 09:00"]   # 02:45-03:15 CST; may still arrive as a late retry


# ---------------------------------------------------------------------- parse
def parse_file(text, entry, points=SETTLEMENT_POINTS):
    """Rows for the wanted settlement points from one NP6-905-CD CSV."""
    lines = text.splitlines()
    wanted = [lines[0]] + [ln for ln in lines[1:] if any(p in ln for p in points)]  # fast pre-filter
    rows = []
    for r in csv.DictReader(wanted):
        if r["SettlementPointName"] not in points:
            continue
        rows.append({
            "settlement_point": r["SettlementPointName"],
            "settlement_point_type": r["SettlementPointType"],
            "price": float(r["SettlementPointPrice"]),
            "delivery_date": parse_date(r["DeliveryDate"]),
            "delivery_hour": int(r["DeliveryHour"]),
            "delivery_interval": int(r["DeliveryInterval"]),
            "dst_flag": r["DSTFlag"].strip().upper() == "Y",
            "published_at": pd.Timestamp(entry["published_at_utc"]),
            "doc_id": entry["docId"],
            "source_file": entry["friendlyName"],
        })
    return rows


def clean(rows):
    """Rows -> the cleaned table: add exact times, keep the latest posting per interval."""
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    df = add_interval_times(df, MINUTES, interval_col="delivery_interval")
    df["published_at"] = pd.to_datetime(df.published_at, utc=True)

    # Re-postings (corrections): keep the most recently published row, but count them.
    df = df.sort_values(["published_at", "doc_id"])
    df["n_postings"] = df.groupby(KEY)["price"].transform("size")
    df = df.drop_duplicates(KEY, keep="last")

    cols = ["settlement_point", "settlement_point_type", "price",
            "delivery_date", "delivery_hour", "delivery_interval", "dst_flag",
            "interval_start_utc", "interval_end_utc", "interval_start_cpt", "interval_end_cpt",
            "published_at", "doc_id", "source_file", "n_postings"]
    return df[cols].sort_values(["settlement_point", "interval_start_utc"]).reset_index(drop=True)


# ---------------------------------------------------------------------- build monthly partitions
def name_date(friendly_name):
    """The interval-end date in a file name, e.g. SPPHLZNP6905_20261203_2215_csv or
    SPPHLZNP6905_retry_20260827_1045_csv -> 2026-12-03 / 2026-08-27 (None if absent)."""
    m = re.search(r"_(\d{8})_\d{4}", friendly_name)
    return datetime.strptime(m.group(1), "%Y%m%d").date() if m else None


def build_month(store, month, manifest=None):
    """Cleaned table for one delivery month ("YYYY-MM") from the stored raw files."""
    manifest = manifest if manifest is not None else store.manifest()
    first, nxt = month_start(month), next_month(month_start(month))
    rows = []
    for e in manifest.values():
        # Pick files by the date in their name, not the posting date: ERCOT sometimes posts an
        # interval days later as a "_retry_" file (e.g. 2026-08-27 10:30 came on 2026-09-08).
        # The file ending at 00:00 belongs to the previous day, hence "<= nxt".
        d = name_date(e["friendlyName"])
        if d is None or first <= d <= nxt:
            rows += parse_file(store.read_member(e), e)
    rows = [r for r in rows if first <= r["delivery_date"] < nxt]
    return clean(rows)


def months_touched(records, store=None):
    """Delivery months that newly downloaded files can belong to."""
    out = set()
    for e in records:
        d = name_date(e["friendlyName"]) or datetime.fromisoformat(e["postDatetime"][:10]).date()
        out |= {d.strftime("%Y-%m"), (d - timedelta(days=1)).strftime("%Y-%m")}
    return {m for m in out if m >= START_DATE.strftime("%Y-%m")}


def partition_path(month, data_dir=None):
    return dataset.partition_path(DATASET, month, data_dir)


def write_month(df, month, data_dir=None):
    return dataset.write_month(df, DATASET, month, data_dir)


def load(data_dir=None, where=None):
    """The whole cleaned table as a DataFrame (via DuckDB, which reads the partitions)."""
    return dataset.load(DATASET, data_dir, where)


# ---------------------------------------------------------------------- spot checks
# Intervals compared against the API's separate query endpoint, which serves the same data
# through a different path. Chosen to include both DST days and the dataset's first interval.
SPOT_CHECKS = [  # (delivery_date, hour, interval, dst_flag)
    ("2025-12-05", 1, 1, False),
    ("2026-03-08", 4, 1, False),      # first interval after the spring-forward gap
    ("2026-11-01", 2, 1, False),      # fall back: first occurrence of hour 2 ...
    ("2026-11-01", 2, 1, True),       # ... and the repeated one
]


def spot_check(client, df, picks=None):
    picks = list(picks or SPOT_CHECKS)
    if not df.empty:   # plus one recent interval: 16:30-16:45 on the last complete day
        last_full = df.delivery_date.max() - timedelta(days=1)
        picks.append((last_full.isoformat(), 17, 3, False))
    results = []
    for d, h, i, f in picks:
        j = client.get_json("/np6-905-cd/spp_node_zone_hub", {
            "settlementPoint": "HB_HOUSTON", "deliveryDateFrom": d, "deliveryDateTo": d,
            "deliveryHourFrom": h, "deliveryHourTo": h, "deliveryIntervalFrom": i, "deliveryIntervalTo": i})
        api = [row[5] for row in j.get("data", []) if bool(row[6]) == f]
        ours = df[(df.delivery_date == parse_date(d)) & (df.delivery_hour == h) &
                  (df.delivery_interval == i) & (df.dst_flag == f)].price.tolist()
        ok = len(api) == 1 and len(ours) == 1 and abs(api[0] - ours[0]) < 0.005
        results.append({"interval": f"{d} H{h} I{i}{' DST=Y' if f else ''}",
                        "ours": ours[0] if ours else None, "api": api[0] if api else None, "ok": ok})
    return results


# ---------------------------------------------------------------------- report and run
def report(df, client=None, run_info=None):
    from . import validate
    checks = [validate.check_unique(df, ["settlement_point", "interval_start_utc"])]
    checks += validate.check_complete(df, MINUTES, known_gaps=KNOWN_GAPS_UTC)
    checks.append(validate.check_price_bounds(df))
    checks += validate.check_publication(df)
    checks.append(validate.check_repostings(df))
    spots = spot_check(client, df) if client else None
    return validate.build_report(DATASET, df, checks, run_info, spots)


def run(mode, client=None, data_dir=None, do_spot_check=True, log=print):
    return dataset.run(sys.modules[__name__], mode, client, data_dir, do_spot_check, log)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("mode", choices=["backfill", "update", "rebuild"])
    p.add_argument("--no-spot-check", action="store_true")
    a = p.parse_args(argv)
    report = run(a.mode, do_spot_check=not a.no_spot_check)
    sys.exit(0 if report["ok"] else 1)


if __name__ == "__main__":
    main()
