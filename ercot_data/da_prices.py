"""Dataset 2: day-ahead hourly settlement point prices at HB_HOUSTON (report NP4-190-CD).

What the data is: the day-ahead market (DAM) runs once a day, around midday, and clears an
hourly price for every hour of the NEXT day. Most energy is bought and sold here; a battery
can sell its planned discharge day-ahead and then settle any deviation at real-time prices.
So the DA price for an hour is known about 12 hours before that day starts.

One archive file per DAM run, posted ~12:30 CPT on day D-1, holding all ~1,150 settlement
points for day D; we keep HB_HOUSTON. File names carry no date (always "DAMSPNP4190_csv"), so
the delivery date is read from the contents.

Output: data/clean/dataset=da_prices_hb_houston/month=YYYY-MM/data.parquet (delivery month),
one row per hour:
    settlement_point, price ($/MWh)
    delivery_date, delivery_hour (1-24), dst_flag            (ERCOT's own fields)
    interval_start_utc, interval_end_utc, interval_start_cpt, interval_end_cpt
    published_at (UTC), doc_id, n_postings   (n_postings > 1: a re-posted/corrected DAM result;
                                              the latest is kept)
"""

import csv
import sys
from datetime import timedelta

import pandas as pd

from . import dataset, validate
from .archive import START_DATE
from .dataset import add_interval_times, month_start, next_month
from .timeutil import local_day_bounds_utc, parse_date

EMIL_ID = "NP4-190-CD"
DATASET = "da_prices_hb_houston"
SETTLEMENT_POINTS = ("HB_HOUSTON",)
BATCH_SIZE = 500             # this report's downloadLimit
LEAD_DAYS = 1                # prices for 2025-12-05 were posted on 2025-12-04
KEY = ["settlement_point", "delivery_date", "delivery_hour", "dst_flag"]

_parsed = {}                 # (raw folder, docId) -> rows; each file is parsed once per process


def parse_file(text, entry, points=SETTLEMENT_POINTS):
    """Rows for the wanted settlement points from one NP4-190-CD CSV."""
    lines = text.splitlines()
    wanted = [lines[0]] + [ln for ln in lines[1:] if any(p in ln for p in points)]
    rows = []
    for r in csv.DictReader(wanted):
        if r["SettlementPoint"].strip() not in points:
            continue
        rows.append({
            "settlement_point": r["SettlementPoint"].strip(),
            "price": float(r["SettlementPointPrice"]),        # has a leading space; float() copes
            "delivery_date": parse_date(r["DeliveryDate"]),
            "delivery_hour": int(r["HourEnding"].split(":")[0]),   # "01:00" .. "24:00"
            "dst_flag": r["DSTFlag"].strip().upper() == "Y",
            "published_at": pd.Timestamp(entry["published_at_utc"]),
            "doc_id": entry["docId"],
        })
    return rows


def rows_for(store, entry):
    key = (str(store.dir), entry["docId"])
    if key not in _parsed:
        _parsed[key] = parse_file(store.read_member(entry), entry)
    return _parsed[key]


def clean(rows):
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    df = add_interval_times(df, 60)
    df["published_at"] = pd.to_datetime(df.published_at, utc=True)
    df = df.sort_values(["published_at", "doc_id"])
    df["n_postings"] = df.groupby(KEY)["price"].transform("size")
    df = df.drop_duplicates(KEY, keep="last")
    cols = ["settlement_point", "price", "delivery_date", "delivery_hour", "dst_flag",
            "interval_start_utc", "interval_end_utc", "interval_start_cpt", "interval_end_cpt",
            "published_at", "doc_id", "n_postings"]
    return df[cols].sort_values(["settlement_point", "interval_start_utc"]).reset_index(drop=True)


def build_month(store, month, manifest=None):
    """Cleaned table for one delivery month. There's one small file per day, so every file is
    parsed (once) and filtered by its delivery date: a late correction lands in the right month."""
    manifest = manifest if manifest is not None else store.manifest()
    first, nxt = month_start(month), next_month(month_start(month))
    rows = [r for e in manifest.values() for r in rows_for(store, e) if first <= r["delivery_date"] < nxt]
    return clean(rows)


def months_touched(records, store):
    months = {r["delivery_date"].strftime("%Y-%m") for e in records for r in rows_for(store, e)}
    return {m for m in months if m >= START_DATE.strftime("%Y-%m")}


def load(data_dir=None, where=None):
    return dataset.load(DATASET, data_dir, where)


# ---------------------------------------------------------------------- checks and report
def check_published_before_delivery(df):
    """A day-ahead price must be published before its delivery day starts."""
    day_start = pd.Series(pd.to_datetime([local_day_bounds_utc(d)[0] for d in df.delivery_date], utc=True),
                          index=df.index)
    lead_h = (day_start - df.published_at).dt.total_seconds() / 3600
    late = df[lead_h <= 0]
    return validate._result(
        "published before the delivery day", late.empty,
        f"{len(late)} rows published on/after their delivery day; lead time before the day starts: "
        f"min {lead_h.min():.1f} h, median {lead_h.median():.1f} h")


SPOT_DAYS = ["2025-12-05", "2026-03-08", "2026-11-01"]   # first day and both DST days


def spot_check(client, df, days=None):
    days = list(days or SPOT_DAYS)
    if not df.empty:
        days.append((df.delivery_date.max() - timedelta(days=1)).isoformat())
    results = []
    for d in days:
        j = client.get_json("/np4-190-cd/dam_stlmnt_pnt_prices",
                            {"settlementPoint": "HB_HOUSTON", "deliveryDateFrom": d, "deliveryDateTo": d})
        api = {(int(r[1][:2]), bool(r[4])): r[3] for r in j.get("data", [])}
        ours = {(h, f): p for h, f, p in df.loc[df.delivery_date == parse_date(d),
                                                 ["delivery_hour", "dst_flag", "price"]].itertuples(index=False)}
        diffs = [k for k in api.keys() | ours.keys() if k not in api or k not in ours or abs(api[k] - ours[k]) >= 0.005]
        results.append({"interval": f"{d} (all {len(api)} hours)", "ours": f"{len(ours)} hours",
                        "api": f"{len(api)} hours", "ok": bool(api) and not diffs})
    return results


def report(df, client=None, run_info=None):
    checks = [validate.check_unique(df, ["settlement_point", "interval_start_utc"])]
    checks += validate.check_complete(df, 60)
    checks.append(validate.check_price_bounds(df))
    checks.append(check_published_before_delivery(df))
    checks.append(validate.check_repostings(df))
    spots = spot_check(client, df) if client else None
    return validate.build_report(DATASET, df, checks, run_info, spots)


def run(mode, client=None, data_dir=None, do_spot_check=True, log=print):
    return dataset.run(sys.modules[__name__], mode, client, data_dir, do_spot_check, log)
