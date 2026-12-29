"""Datasets 4a/4b: wind and solar production, forecasts and actuals, every vintage
(reports NP4-732-CD wind and NP4-737-CD solar).

What the data is: every hour (at about :55) ERCOT posts, for each hour from 2 days ago to 7 days
ahead, the actual generation so far and its forecasts:
    *_gen          actual output (MW, hourly average). Empty for hours that haven't happened.
    stwpf / stppf  Short-Term Wind / PhotoVoltaic Power Forecast: ERCOT's expected output
    wgrpp / pvgrpp a conservative forecast (80% probability of exceedance)
    cop_hsl        sum of the plants' own planned capacity (Current Operating Plan HSL)
    system_wide_hsl  sum of the plants' telemetered High Sustained Limits (actual hours)
Wind is also split by load zone (south_houston = the combined South and Houston zones, west, north);
solar is system-wide only. Column names are ERCOT's, lowercased; all values in MW.

Output, partitioned by the month the vintage was POSTED (CPT), one row per vintage x target hour:
    data/clean/dataset=wind_forecast/month=YYYY-MM/data.parquet
    data/clean/dataset=solar_forecast/month=YYYY-MM/data.parquet
Columns: published_at, doc_id, delivery_date, delivery_hour, dst_flag, interval_* times,
hours_ahead (<= 0: the hour had ended when posted), and the value columns.

Actual generation per hour: `WIND.actuals()` / `SOLAR.actuals()` take the most recently posted
`system_wide_gen` for each hour (ERCOT can revise an hour's actual in later postings).
"""

import io

import pandas as pd

from . import dataset, validate
from .archive import START_DATE
from .dataset import add_interval_times
from .timeutil import expected_intervals, interval_bounds, parse_date


def fix_spring_forward_label(meta):
    """On the spring-forward day the solar report labels the hour 01:00-02:00 CST as hour ending
    03 (its wall-clock end, 03:00 CDT) instead of ERCOT's usual 02. Its files list hours 01, 03,
    04 ... while the wind and load reports list 01, 02, 04 ... (checked on 2026-03-08: 23 hours
    either way). Relabel it 02 so the time conversion matches every other dataset."""
    for d in {d for d in meta.delivery_date if expected_intervals(d, 60) == 23}:
        hrs = set(meta.loc[meta.delivery_date == d, "delivery_hour"])
        if 3 in hrs and 2 not in hrs:
            meta.loc[(meta.delivery_date == d) & (meta.delivery_hour == 3), "delivery_hour"] = 2
    return meta


def impossible_dst_rows(meta):
    """Rows flagged DSTFlag=Y that can't be the repeated hour (only hour ending 02 on a fall-back
    day repeats). In the 2017 wind and solar files posted in the week before 2017-11-05, the last
    hour of the 7-day forecast appears twice as hour ending 01 of 2017-11-05, once flagged N and
    once Y. Solar files posted early on 2022-11-06 (24 of them) also flag hour ending 01 as Y, with
    labels that vary between postings; those are night hours with zero solar output. Every other
    fall-back day 2017-2025 is fine, as are the other reports. Which hour ERCOT meant is unclear,
    so these rows are dropped rather than guessed; other postings cover the same hours."""
    fall_back = meta.delivery_date.map(lambda d: expected_intervals(d, 60) == 25)
    return meta.dst_flag & ~((meta.delivery_hour == 2) & fall_back)


def rename_old_column(col):
    """Older files (checked: 2017-2021) call actual output ACTUAL_SYSTEM_WIDE / ACTUAL_LZ_...;
    current ones SYSTEM_WIDE_GEN / GEN_LZ_.... Use the current names throughout."""
    if col == "actual_system_wide":
        return "system_wide_gen"
    if col.startswith("actual_"):
        return "gen_" + col[len("actual_"):]
    return col


class RenewableReport:
    """One of the two reports. Has the attributes and functions dataset.run expects."""
    LEAD_DAYS = 1           # vintages posted on 2025-12-04 too, so 12-05 decisions have a forecast
    CHECK_ON_DISK = True    # ~2 M rows a year: validate the Parquet files with DuckDB
    HOURS_PER_VINTAGE = 216          # 48 past hours + 168 ahead (DST days shift it by one)

    def __init__(self, emil_id, dataset_name, endpoint, label, known_actual_gaps=()):
        self.EMIL_ID, self.DATASET, self.endpoint, self.label = emil_id, dataset_name, endpoint, label
        # Hours whose actual output ERCOT left blank in every posting (checked 2026-12-08).
        # Reported as FLAG; any other missing hour FAILs.
        self.known_actual_gaps = [pd.Timestamp(t, tz="UTC") for t in known_actual_gaps]

    # ------------------------------------------------------------------ parse and build
    def parse_file(self, text, entry):
        raw = pd.read_csv(io.StringIO(text), dtype={"HOUR_ENDING": str, "DSTFlag": str})
        values = raw.drop(columns=["DELIVERY_DATE", "HOUR_ENDING", "DSTFlag"]).astype(float)
        values.columns = [rename_old_column(c.lower()) for c in values.columns]
        meta = pd.DataFrame({
            "published_at": pd.Timestamp(entry["published_at_utc"]),
            "doc_id": entry["docId"],
            "delivery_date": [parse_date(d) for d in raw.DELIVERY_DATE],
            "delivery_hour": raw.HOUR_ENDING.str.split(":").str[0].astype(int),   # "09" or 9
            "dst_flag": raw.DSTFlag.str.strip().str.upper() == "Y",
        })
        df = pd.concat([fix_spring_forward_label(meta), values], axis=1)
        return df[~impossible_dst_rows(df)].reset_index(drop=True)

    def clean(self, frames):
        if not frames:
            return pd.DataFrame()
        df = pd.concat(frames, ignore_index=True)
        df["published_at"] = pd.to_datetime(df.published_at, utc=True)
        df = add_interval_times(df, 60)
        # Drop whole postings in which an hour appears more than once. Seen in 26 solar postings
        # (2022-06-30 15:55 to 2022-07-01 15:55 CPT): every hour 4 times with different values and
        # nothing saying which is which (perhaps regions; UNVERIFIED). Neighbouring postings cover
        # the same hours; the gap shows up in the "hourly vintages" check.
        repeated = df.duplicated(["published_at", "interval_start_utc"], keep=False)
        df = df[~df.published_at.isin(df.loc[repeated, "published_at"].unique())]
        df["hours_ahead"] = (df.interval_end_utc - df.published_at).dt.total_seconds() / 3600
        first = ["published_at", "doc_id", "delivery_date", "delivery_hour", "dst_flag", "interval_start_utc",
                 "interval_end_utc", "interval_start_cpt", "interval_end_cpt", "hours_ahead"]
        return df[first + [c for c in df.columns if c not in first]].sort_values(
            ["published_at", "interval_start_utc"]).reset_index(drop=True)

    def build_month(self, store, month, manifest=None):
        """All vintages POSTED in one month (CPT)."""
        manifest = manifest if manifest is not None else store.manifest()
        entries = sorted((e for e in manifest.values() if e["postDatetime"][:7] == month), key=lambda e: e["postDatetime"])
        return self.clean([self.parse_file(store.read_member(e), e) for e in entries])

    def months_touched(self, records, store=None):
        return {e["postDatetime"][:7] for e in records if e["postDatetime"][:7] >= START_DATE.strftime("%Y-%m")}

    def load(self, data_dir=None, where=None, order_by="published_at, interval_start_utc"):
        return dataset.load(self.DATASET, data_dir, where, order_by)

    def actuals(self, src=None, data_dir=None):
        """Actual system-wide output per hour: the most recently posted value."""
        df = self._sql(src, """
            select interval_start_utc, any_value(interval_start_cpt) as interval_start_cpt,
                   arg_max(system_wide_gen, published_at) as gen_mw,
                   max(published_at) as published_at, count(*) as n_postings
            from t where system_wide_gen is not null
            group by interval_start_utc order by interval_start_utc""", data_dir)
        for c in ("interval_start_utc", "published_at"):
            df[c] = pd.to_datetime(df[c], utc=True)
        return df

    # ------------------------------------------------------------------ checks and report
    def _sql(self, src, query, data_dir=None):
        return dataset.duck(src if src is not None else dataset.parquet_glob(self.DATASET, data_dir)).sql(query).df()

    def check_structure(self, src, data_dir=None):
        dups = self._sql(src, "select count(*) as n from (select 1 from t group by published_at, interval_start_utc "
                              "having count(*) > 1)", data_dir).n[0]
        v = self._sql(src, "select published_at, count(*) as n, min(delivery_date) as first_day "
                           "from t group by published_at order by published_at", data_dir)
        out = [validate._result("no duplicate rows (vintage x hour)", dups == 0, f"{dups} duplicated keys"),
               validate.check_vintage_gaps(v.published_at)]
        odd = v[(v.n - self.HOURS_PER_VINTAGE).abs() > 1]
        out.append(validate._result(f"~{self.HOURS_PER_VINTAGE} hours per vintage (2 days back, 7 ahead)", odd.empty,
                                    f"{len(odd)} vintages with another count" +
                                    (f", e.g. {odd.n.head(5).tolist()}" if len(odd) else ""), fail_status="FLAG"))
        return out

    def value_columns(self, src=None, data_dir=None):
        """The MW columns, in the report's own order (the same order as the API's query endpoint)."""
        cols = self._sql(src, "select * from t limit 0", data_dir).columns
        return [c for c in cols if c.startswith(("system_wide", "gen_", "cop_", "stwpf", "wgrpp", "stppf", "pvgrpp"))]

    def check_values(self, src, data_dir=None):
        value_cols = self.value_columns(src, data_dir)
        neg = " or ".join(f"{c} < -1" for c in value_cols)   # tiny negatives (station use) are normal
        r = self._sql(src, f"select count(*) filter (where {neg}) as bad, min(system_wide_gen) as g0, "
                           f"max(system_wide_gen) as g1 from t", data_dir).iloc[0]
        return validate._result("values not negative", r.bad == 0,
                                f"{int(r.bad)} rows with a value below -1 MW; actual output {r.g0:,.0f} to {r.g1:,.0f} MW",
                                fail_status="FLAG")

    def check_actuals(self, src, start_date=START_DATE, data_dir=None):
        """Every hour from the start to the latest posting has an actual value."""
        a = self.actuals(src, data_dir)
        if a.empty:
            return validate._result("an actual value for every hour", False, "no actual values")
        first = pd.Timestamp(interval_bounds(start_date, 1, minutes=60)[0])
        expected = pd.date_range(max(first, a.interval_start_utc.min()), a.interval_start_utc.max(), freq="60min")
        missing = expected.difference(pd.DatetimeIndex(a.interval_start_utc))
        known = missing.intersection(pd.DatetimeIndex(self.known_actual_gaps))
        # ERCOT often leaves the actual blank for hours next to a clock change (e.g. hour ending 01
        # on fall-back days 2017-2025, hour ending 02 on spring-forward days; checked in the files)
        on_dst_day = pd.DatetimeIndex([t for t in missing if expected_intervals(t.tz_convert("America/Chicago").date(), 60) != 24])
        unexpected = missing.difference(known).difference(on_dst_day)
        out = [validate._result("an actual value for every hour", unexpected.empty,
                                f"{len(expected)} hours from {expected[0]} checked, {len(unexpected)} missing" +
                                (f": {[str(t) for t in unexpected[:5]]}" if len(unexpected) else ""))]
        if len(known):
            out.append(validate._result("known source gaps (actual never published by ERCOT)", False,
                                        f"{len(known)} hours: {[str(t) for t in known]}", fail_status="FLAG"))
        if len(on_dst_day):
            out.append(validate._result("actual missing on clock-change days (ERCOT pattern)", False,
                                        f"{len(on_dst_day)} hours: {[str(t) for t in on_dst_day]}", fail_status="FLAG"))
        return out

    def spot_check(self, client, src=None, data_dir=None):
        """Compare a few full rows (all value columns) with the API's query endpoint."""
        # One row each: the first day, both DST days (the repeated hour on fall-back day), and an
        # actual value from the latest posting. hash() makes the choice arbitrary but repeatable.
        where = ["delivery_date = '2025-12-05'", "delivery_date = '2026-03-08'",
                 "delivery_date = '2026-11-01' and dst_flag",
                 "published_at = (select max(published_at) from t) and system_wide_gen is not null"]
        picks = pd.concat([self._sql(src, f"""select published_at, delivery_date, delivery_hour, dst_flag from t
                                             where {w} order by hash(published_at, delivery_hour) limit 1""", data_dir)
                           for w in where], ignore_index=True)
        results = []
        for p, d, h, f in picks.itertuples(index=False):
            p = pd.Timestamp(p).tz_convert("UTC")
            local = p.tz_convert("America/Chicago")
            j = client.get_json(self.endpoint, {
                "postedDatetimeFrom": local.strftime("%Y-%m-%dT%H:%M:%S"),
                "postedDatetimeTo": (local + pd.Timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%S"),
                "deliveryDateFrom": str(d)[:10], "deliveryDateTo": str(d)[:10], "hourEndingFrom": h, "hourEndingTo": h})
            api = [r[3:-1] for r in j.get("data", []) if bool(r[-1]) == bool(f)]
            ours = self._sql(src, f"""select {", ".join(self.value_columns(src, data_dir))}
                                      from t where published_at = '{p}' and delivery_date = '{str(d)[:10]}'
                                      and delivery_hour = {h} and dst_flag = {bool(f)}""", data_dir)
            ok = len(api) == 1 and len(ours) == 1 and all(
                (pd.isna(a) and pd.isna(b)) or (a is not None and abs(a - b) < 0.01)
                for a, b in zip(api[0], ours.iloc[0].tolist()))
            results.append({"interval": f"posted {local:%Y-%m-%d %H:%M}, target {str(d)[:10]} HE{h}{' DST=Y' if f else ''}",
                            "ours": f"{ours.shape[1]} values", "api": f"{len(api[0]) if api else 0} values", "ok": ok})
        return results

    def report(self, df=None, client=None, run_info=None, data_dir=None):
        checks = self.check_structure(df, data_dir) + [self.check_values(df, data_dir)] + self.check_actuals(df, data_dir=data_dir)
        spots = self.spot_check(client, df, data_dir) if client else None
        span = self._sql(df, "select count(*) as n, min(published_at) as p0, max(published_at) as p1 from t", data_dir).iloc[0]
        rep = validate.build_report(self.DATASET, pd.DataFrame({"published_at": [span.p0, span.p1]}),
                                    checks, run_info, spots, time_col="published_at")
        rep["rows"] = int(span.n)
        return rep

    def run(self, mode, client=None, data_dir=None, do_spot_check=True, log=print):
        return dataset.run(self, mode, client, data_dir, do_spot_check, log)


WIND = RenewableReport("NP4-732-CD", "wind_forecast", "/np4-732-cd/wpp_hrly_avrg_actl_fcast", "wind",
                       known_actual_gaps=["2026-03-08 07:00", "2026-04-03 13:00"])
SOLAR = RenewableReport("NP4-737-CD", "solar_forecast", "/np4-737-cd/spp_hrly_avrg_actl_fcast", "solar",
                        known_actual_gaps=["2026-04-03 13:00"])
