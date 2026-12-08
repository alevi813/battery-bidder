"""Dataset 3: ERCOT's 7-day hourly load forecast, every vintage (report NP3-565-CD).

What the data is: every hour (at about :30) ERCOT posts a forecast of electricity demand for each
hour of today plus the next 7 days. It comes from 8 models (A3, A6, E, E1, E2, E3, M, X), each with
8 weather zones and a system total; InUseFlag=Y marks the model ERCOT itself relied on. It's one
of the 8, not a blend, and it's chosen PER TARGET HOUR: one posting can use model X for the next
three days and E or M further out (seen in 59 of 216 postings checked). Each posting is a
"vintage". A fair backtest only uses vintages posted before its decision time.

Scope (decided 2026-12-05): all 8 models, the Coast weather zone (Houston) and the system total.
The other zones stay in the raw files, so adding them later is a rebuild.

Output: data/clean/dataset=load_forecast/month=YYYY-MM/data.parquet, partitioned by the month the
vintage was POSTED (CPT), so each raw file feeds exactly one partition. One row per vintage x
model x target hour:
    published_at (UTC), doc_id                   the vintage
    model, in_use                                the forecast model; in_use = ERCOT's choice
    delivery_date, delivery_hour, dst_flag       the target hour, ERCOT's fields
    interval_start_utc, interval_end_utc, interval_start_cpt, interval_end_cpt
    hours_ahead                                  interval_end_utc - published_at, in hours.
                                                 <= 0: the hour had already ended when posted.
                                                 Those rows are NOT forecasts (ERCOT keeps listing
                                                 the past hours of today at a frozen value).
    coast_mw, system_total_mw

Example: the in-use forecast for 17:00-18:00 CPT on Dec 2, as known at each posting:
    load_forecast.load(where="in_use and interval_start_cpt = '2026-12-02 17:00'")
"""

import io
import sys
from datetime import timedelta

import pandas as pd

from . import dataset, validate
from .archive import START_DATE
from .dataset import add_interval_times, cpt_month
from .timeutil import expected_intervals, interval_bounds, parse_date

EMIL_ID = "NP3-565-CD"
DATASET = "load_forecast"
LEAD_DAYS = 1      # include vintages posted on 2025-12-04, so day-ahead decisions for 12-05 have one
CHECK_ON_DISK = True   # ~13 M rows a year: validate the Parquet files with DuckDB, don't load them
KEY = ["published_at", "model", "interval_start_utc"]
COLUMNS = ["published_at", "doc_id", "model", "in_use", "delivery_date", "delivery_hour", "dst_flag",
           "interval_start_utc", "interval_end_utc", "interval_start_cpt", "interval_end_cpt",
           "hours_ahead", "coast_mw", "system_total_mw"]


def parse_file(text, entry):
    """One vintage -> DataFrame of its rows (Coast and system total only)."""
    raw = pd.read_csv(io.StringIO(text), dtype={"HourEnding": str, "DSTFlag": str, "InUseFlag": str, "Model": str})
    return pd.DataFrame({
        "published_at": pd.Timestamp(entry["published_at_utc"]),
        "doc_id": entry["docId"],
        "model": raw.Model.str.strip(),
        "in_use": raw.InUseFlag.str.strip().str.upper() == "Y",
        "delivery_date": [parse_date(d) for d in raw.DeliveryDate],
        "delivery_hour": raw.HourEnding.str.split(":").str[0].astype(int),   # "1:00" .. "24:00"
        "dst_flag": raw.DSTFlag.str.strip().str.upper() == "Y",
        "coast_mw": raw.Coast.astype(float),
        "system_total_mw": raw.SystemTotal.astype(float),
    })


def clean(frames):
    if not frames:
        return pd.DataFrame(columns=COLUMNS)
    df = pd.concat(frames, ignore_index=True)
    df["published_at"] = pd.to_datetime(df.published_at, utc=True)
    df = add_interval_times(df, 60)
    df["hours_ahead"] = (df.interval_end_utc - df.published_at).dt.total_seconds() / 3600
    return df[COLUMNS].sort_values(["published_at", "model", "interval_start_utc"]).reset_index(drop=True)


def build_month(store, month, manifest=None):
    """All vintages POSTED in one month (CPT)."""
    manifest = manifest if manifest is not None else store.manifest()
    entries = [e for e in manifest.values() if e["postDatetime"][:7] == month]
    return clean([parse_file(store.read_member(e), e) for e in sorted(entries, key=lambda e: e["postDatetime"])])


def months_touched(records, store=None):
    return {e["postDatetime"][:7] for e in records if e["postDatetime"][:7] >= START_DATE.strftime("%Y-%m")}


def load(data_dir=None, where=None, order_by="published_at, model, interval_start_utc"):
    """Load (part of) the table. It's ~13 M rows a year, so filter with `where` when you can."""
    return dataset.load(DATASET, data_dir, where, order_by)


# ---------------------------------------------------------------------- checks and report
# The table is large (~13 M rows a year), so the checks are SQL run by DuckDB, either on the
# Parquet files or (in tests) on a DataFrame. `src` is a DataFrame or None (= the built table).
def _sql(src, query, data_dir=None):
    con = dataset.duck(src if src is not None else dataset.parquet_glob(DATASET, data_dir))
    return con.sql(query).df()


def vintage_summary(src, data_dir=None):
    """One row per vintage: its models, the number of target hours without exactly one in-use
    model, the min/max target hours per model, and its first target day."""
    v = _sql(src, """
        with per_model as (select published_at, model, count(*) as n from t group by all),
             per_hour  as (select published_at, interval_start_utc, sum(in_use::int) as k from t group by all),
             bad       as (select published_at, sum((k != 1)::int) as hours_without_one_in_use from per_hour group by all),
             days      as (select published_at, min(delivery_date) as first_day from t group by all)
        select published_at, string_agg(model, ',' order by model) as models,
               min(n) as min_hours, max(n) as max_hours,
               any_value(hours_without_one_in_use) as hours_without_one_in_use, any_value(first_day) as first_day
        from per_model join bad using (published_at) join days using (published_at)
        group by published_at order by published_at""", data_dir)
    v["published_at"] = pd.to_datetime(v.published_at, utc=True)
    v["first_day"] = pd.to_datetime(v.first_day).dt.date
    return v.set_index("published_at")


def check_vintages(src, max_gap=timedelta(hours=1, minutes=30), data_dir=None):
    """Vintages arrive hourly, with one in-use model per target hour and today + 7 days for every model."""
    v = vintage_summary(src, data_dir)
    out = [validate.check_vintage_gaps(v.index, max_gap)]
    bad_in_use = v[v.hours_without_one_in_use > 0]
    out.append(validate._result("exactly one in-use model per vintage and target hour", bad_in_use.empty,
                                f"{len(bad_in_use)} vintages with target hours that have 0 or 2+ in-use models" +
                                (f": {bad_in_use.hours_without_one_in_use.head(5).to_dict()}" if len(bad_in_use) else ""),
                                fail_status="FLAG"))
    model_sets = v.models.value_counts()
    out.append(validate._result("same 8 models in every vintage", len(model_sets) == 1 and model_sets.index[0].count(",") == 7,
                                f"model sets: {model_sets.to_dict()}", fail_status="FLAG"))
    expected = v.first_day.map(lambda d: sum(expected_intervals(d + timedelta(days=k), 60) for k in range(8)))
    wrong = v[(v.min_hours != expected) | (v.max_hours != expected)]
    out.append(validate._result("today + 7 days for every model", wrong.empty,
                                f"{len(wrong)} vintages with an unexpected number of target hours" +
                                (f", e.g. {wrong[['min_hours', 'max_hours']].head(3).to_dict('index')}" if len(wrong) else ""),
                                fail_status="FLAG"))
    return out


def check_unique(src, data_dir=None):
    n = _sql(src, "select count(*) as n from (select 1 from t group by published_at, model, interval_start_utc "
                  "having count(*) > 1)", data_dir).n[0]
    return validate._result("no duplicate rows (vintage x model x hour)", n == 0, f"{n} duplicated keys")


def check_values(src, data_dir=None):
    r = _sql(src, """select count(*) filter (where coast_mw <= 0 or system_total_mw <= 0 or coast_mw >= system_total_mw) as bad,
                            min(system_total_mw) as t0, max(system_total_mw) as t1, min(coast_mw) as c0, max(coast_mw) as c1
                     from t""", data_dir).iloc[0]
    return validate._result("values plausible (0 < Coast < system total)", r.bad == 0,
                            f"{int(r.bad)} rows; system total {r.t0:,.0f}-{r.t1:,.0f} MW, Coast {r.c0:,.0f}-{r.c1:,.0f} MW",
                            fail_status="FLAG")


def check_coverage(src, start_date=START_DATE, data_dir=None):
    """Every target hour since the start (or since the first vintage, if later) should have an
    in-use forecast posted before the hour began."""
    hours = _sql(src, "select distinct interval_start_utc from t where in_use and interval_start_utc > published_at",
                 data_dir).interval_start_utc
    span = _sql(src, "select min(published_at) as p0, max(published_at) as p1 from t", data_dir).iloc[0]
    first = max(pd.Timestamp(interval_bounds(start_date, 1, minutes=60)[0]), pd.Timestamp(span.p0).tz_convert("UTC").ceil("h"))
    last = pd.Timestamp(span.p1).tz_convert("UTC").floor("h")
    expected = pd.date_range(first, last, freq="60min")
    missing = expected.difference(pd.DatetimeIndex(pd.to_datetime(hours, utc=True)))
    return validate._result("every hour has a forecast posted before it", missing.empty,
                            f"{len(expected)} target hours checked, {len(missing)} without one" +
                            (f": {[str(t) for t in missing[:5]]}" if len(missing) else ""))


SPOT_HOURS = [("2025-12-05T00:30:00", "2025-12-05", 18, False),
              ("2026-03-07T12:30:00", "2026-03-08", 4, False),   # target on the spring-forward day
              ("2026-10-31T12:30:00", "2026-11-01", 2, True),    # the repeated hour
              ("2026-12-01T09:30:00", "2026-12-02", 18, False)]


def spot_check(client, df=None, picks=None, data_dir=None):
    results = []
    for posted, d, he, dst in picks or SPOT_HOURS:
        j = client.get_json("/np3-565-cd/lf_by_model_weather_zone", {
            "postedDatetimeFrom": posted, "postedDatetimeTo": posted,
            "deliveryDateFrom": d, "deliveryDateTo": d, "hourEnding": f"{he}:00"})   # unpadded, like the CSV
        api = {r[12]: (r[3], r[11], bool(r[13])) for r in j.get("data", []) if bool(r[14]) == dst}
        pub = pd.Timestamp(posted).tz_localize("America/Chicago").tz_convert("UTC")
        sel = _sql(df, f"""select * from t where published_at = '{pub}' and delivery_date = '{parse_date(d)}'
                           and delivery_hour = {he} and dst_flag = {dst}""", data_dir)
        ours = {m: (c, t, u) for m, c, t, u in sel[["model", "coast_mw", "system_total_mw", "in_use"]].itertuples(index=False)}
        ok = bool(api) and api.keys() == ours.keys() and all(
            abs(api[m][0] - ours[m][0]) < 0.01 and abs(api[m][1] - ours[m][1]) < 0.01 and api[m][2] == ours[m][2] for m in api)
        results.append({"interval": f"posted {posted}, target {d} HE{he}{' DST=Y' if dst else ''} ({len(api)} models)",
                        "ours": f"{len(ours)} models", "api": f"{len(api)} models", "ok": ok})
    return results


def report(df=None, client=None, run_info=None, data_dir=None):
    """df=None: check the built table on disk (the normal case; it's too big to load whole)."""
    checks = [check_unique(df, data_dir)] + check_vintages(df, data_dir=data_dir)
    checks += [check_coverage(df, data_dir=data_dir), check_values(df, data_dir)]
    spots = spot_check(client, df, data_dir=data_dir) if client else None
    span = _sql(df, "select count(*) as n, min(published_at) as p0, max(published_at) as p1 from t", data_dir).iloc[0]
    summary = pd.DataFrame({"published_at": [span.p0, span.p1]})       # first and last vintage
    rep = validate.build_report(DATASET, summary, checks, run_info, spots, time_col="published_at")
    rep["rows"] = int(span.n)
    return rep


def run(mode, client=None, data_dir=None, do_spot_check=True, log=print):
    return dataset.run(sys.modules[__name__], mode, client, data_dir, do_spot_check, log)
