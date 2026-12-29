"""Dataset 5: actual hourly system load by weather zone (report NP6-345-CD).

What the data is: how much electricity was actually consumed in each hour, for the ERCOT system
and its 8 weather zones (Coast is the Houston area). One file per operating day, posted around
05:50 CPT the next morning. This is what load forecasts are scored against.

Output: data/clean/dataset=actual_load/month=YYYY-MM/data.parquet (delivery month), one row
per hour:
    delivery_date (ERCOT's "OperDay"), delivery_hour (1-24), dst_flag
    interval_start_utc, interval_end_utc, interval_start_cpt, interval_end_cpt
    coast_mw, east_mw, far_west_mw, north_mw, north_c_mw, southern_mw, south_c_mw, west_mw, total_mw
    published_at (UTC), doc_id, n_postings
Zone names follow this report (FAR_WEST, NORTH_C ...), which differ from the load forecast's
(FarWest, NorthCentral ...); Coast and the total are the same in both.
"""

import io
import sys
from datetime import timedelta

import pandas as pd

from . import dataset, validate
from .archive import START_DATE
from .dataset import add_interval_times, month_start, next_month
from .timeutil import parse_date

EMIL_ID = "NP6-345-CD"
DATASET = "actual_load"
KEY = ["delivery_date", "delivery_hour", "dst_flag"]
# Hours ERCOT never published (no archive file, no rows in the query endpoint; checked 2026-12-29):
# operating day 2025-12-04, the day before RTC+B go-live.
KNOWN_GAPS_UTC = [str(t)[:16] for t in pd.date_range("2025-12-04 06:00", "2025-12-05 05:00", freq="60min")]
ZONES = ["coast", "east", "far_west", "north", "north_c", "southern", "south_c", "west"]

_parsed = {}       # (raw folder, docId) -> DataFrame; each file is parsed once per process


def parse_file(text, entry):
    raw = pd.read_csv(io.StringIO(text), dtype={"HourEnding": str, "DSTFlag": str})
    df = pd.DataFrame({
        "delivery_date": [parse_date(d) for d in raw.OperDay],
        "delivery_hour": raw.HourEnding.str.split(":").str[0].astype(int),   # "01:00" .. "24:00"
        "dst_flag": raw.DSTFlag.str.strip().str.upper() == "Y",
    })
    for z in ZONES + ["total"]:
        df[f"{z}_mw"] = raw[z.upper()].astype(float)
    df["published_at"] = pd.Timestamp(entry["published_at_utc"])
    df["doc_id"] = entry["docId"]
    return df


def rows_for(store, entry):
    key = (str(store.dir), entry["docId"])
    if key not in _parsed:
        _parsed[key] = parse_file(store.read_member(entry), entry)
    return _parsed[key]


def build_month(store, month, manifest=None):
    """One delivery month. One small file per day, so every file is parsed (once) and filtered."""
    manifest = manifest if manifest is not None else store.manifest()
    first, nxt = max(month_start(month), START_DATE), next_month(month_start(month))
    frames = [f[(f.delivery_date >= first) & (f.delivery_date < nxt)] for f in (rows_for(store, e) for e in manifest.values())]
    frames = [f for f in frames if not f.empty]
    if not frames:
        return pd.DataFrame()
    df = pd.concat(frames, ignore_index=True)
    df["published_at"] = pd.to_datetime(df.published_at, utc=True)
    df = add_interval_times(df, 60)
    df = df.sort_values(["published_at", "doc_id"])
    df["n_postings"] = df.groupby(KEY)["total_mw"].transform("size")
    df = df.drop_duplicates(KEY, keep="last")
    cols = KEY + ["interval_start_utc", "interval_end_utc", "interval_start_cpt", "interval_end_cpt"] + \
        [f"{z}_mw" for z in ZONES] + ["total_mw", "published_at", "doc_id", "n_postings"]
    return df[cols].sort_values("interval_start_utc").reset_index(drop=True)


def months_touched(records, store):
    months = {d.strftime("%Y-%m") for e in records for d in rows_for(store, e).delivery_date}
    return {m for m in months if m >= START_DATE.strftime("%Y-%m")}


def load(data_dir=None, where=None):
    return dataset.load(DATASET, data_dir, where)


# ---------------------------------------------------------------------- checks and report
def check_total(df, tolerance_mw=1.0):
    """The total should equal the sum of the 8 zones."""
    diff = (df[[f"{z}_mw" for z in ZONES]].sum(axis=1) - df.total_mw).abs()
    return validate._result("total = sum of zones", (diff <= tolerance_mw).all(),
                            f"max difference {diff.max():.2f} MW; {(diff > tolerance_mw).sum()} rows over {tolerance_mw} MW")


def check_values(df, lo=20_000, hi=100_000):
    odd = df[(df.total_mw < lo) | (df.total_mw > hi)]
    return validate._result("total load plausible", odd.empty,
                            f"{len(odd)} hours outside {lo:,}-{hi:,} MW; range {df.total_mw.min():,.0f} to {df.total_mw.max():,.0f} MW",
                            fail_status="FLAG")


SPOT_DAYS = ["2025-12-05", "2026-03-08", "2026-11-01"]


def spot_check(client, df, days=None):
    days = list(days or SPOT_DAYS)
    if not df.empty:
        days.append((df.delivery_date.max() - timedelta(days=1)).isoformat())
    results = []
    for d in days:
        j = client.get_json("/np6-345-cd/act_sys_load_by_wzn", {"operatingDayFrom": d, "operatingDayTo": d})
        api = {(int(r[1][:2]), bool(r[11])): r[2:11] for r in j.get("data", [])}
        sel = df[df.delivery_date == parse_date(d)]
        ours = {(h, f): v for h, f, *v in sel[["delivery_hour", "dst_flag"] + [f"{z}_mw" for z in ZONES] + ["total_mw"]]
                .itertuples(index=False)}
        ok = bool(api) and api.keys() == ours.keys() and all(
            abs(a - b) < 0.01 for k in api for a, b in zip(api[k], ours[k]))
        results.append({"interval": f"{d} (all hours, all zones)", "ours": f"{len(ours)} hours",
                        "api": f"{len(api)} hours", "ok": ok})
    return results


def report(df, client=None, run_info=None):
    checks = [validate.check_unique(df, ["interval_start_utc"])]
    checks += validate.check_complete(df, 60, known_gaps=KNOWN_GAPS_UTC)
    checks += [check_total(df), check_values(df)]
    checks += validate.check_publication(df, max_lag=timedelta(days=2))
    checks.append(validate.check_repostings(df))
    spots = spot_check(client, df) if client else None
    return validate.build_report(DATASET, df, checks, run_info, spots)


def run(mode, client=None, data_dir=None, do_spot_check=True, log=print):
    return dataset.run(sys.modules[__name__], mode, client, data_dir, do_spot_check, log)
