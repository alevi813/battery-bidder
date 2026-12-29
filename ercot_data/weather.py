"""Dataset 6: weather forecasts for Texas airports, as they were issued (Iowa Environmental Mesonet).

What the data is
----------------
NOAA turns its weather models into forecasts for specific airport weather stations ("MOS",
Model Output Statistics: the raw model corrected statistically for each station). Iowa State's
Iowa Environmental Mesonet (IEM, mesonet.agron.iastate.edu) archives every run, so we can see
exactly what was forecast at the time, which is what a day-ahead load model may use. (Using the
weather that actually happened instead would leak information ERCOT didn't have.)

Two models, both every 3 hours out to 72 hours ahead:
  GFS  GFS MOS ("MAV"): 4 runs a day (00/06/12/18 UTC); archived since 2003.
  NBS  National Blend of Models, short-range text: 4 runs a day, at hours that changed over time
       (see NBS_CYCLES); archived since Nov 2018. Generally the better forecast.

Stations: two per big ERCOT weather zone, one per small zone (STATIONS). Picking airports for
zones is my choice, not ERCOT's official station list (which I haven't verified).

Times and published_at
----------------------
IEM gives the run time and the forecast time ("valid time"), both in UTC. Values are for an
instant (e.g. the temperature at 15:00 UTC), not an interval, so the time columns are
valid_time_utc / valid_time_cpt rather than interval_start/end. UTC has no daylight saving,
so the clock-change days need no special handling here.

IEM does not record when NOAA published each run. published_at is therefore ASSUMED to be the
run time + PUBLISH_DELAY (5 hours, chosen to be conservative). UNVERIFIED: my understanding is
that MOS bulletins come out roughly 1-4 hours after the run time, depending on the model.
hours_ahead = valid time - published_at.

Layout
------
  data/raw/iem_mos/<model>/<station>/<YYYY-MM>.csv    IEM's CSV for runs in that UTC month, as downloaded
  data/raw/iem_mos/manifest.jsonl                     one line per download
  data/clean/dataset=weather_forecast/month=YYYY-MM/data.parquet   partitioned by run month (UTC)

Columns: model, station, zone, run_time_utc, valid_time_utc, valid_time_cpt, published_at,
hours_ahead, tmp_f (temperature, °F), dpt_f (dew point, °F), wdr_deg (wind direction),
wsp_kt (wind speed, knots), pop06_pct (chance of rain in the 6 h ending then, %),
cloud (GFS only: CL/FW/SC/BK/OV, clear to overcast), sky_pct (NBS only: sky cover, %),
gust_kt (NBS only), source_file.
"""

import io
import json
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import requests

from . import dataset, validate
from .archive import DATA_DIR, START_DATE
from .dataset import next_month
from .timeutil import CPT

DATASET = "weather_forecast"
URL = "https://mesonet.agron.iastate.edu/cgi-bin/request/mos.py"
SPOT_URL = "https://mesonet.agron.iastate.edu/api/1/mos.json"
MODELS = ["GFS", "NBS"]
PUBLISH_DELAY = timedelta(hours=5)        # ASSUMED, see the docstring
MIN_GAP = 3.0                             # seconds between requests to IEM (it answers 429 if we go faster)
SLOW_DOWN_WAIT = 60                       # seconds to pause after a 429 "too many requests" (times the attempt number)
KEY = ["model", "station", "run_time_utc", "valid_time_utc"]

# station -> ERCOT weather zone (names as in the load forecast report)
STATIONS = {
    "KIAH": "Coast", "KHOU": "Coast",                 # Houston
    "KDFW": "NorthCentral", "KDAL": "NorthCentral",   # Dallas-Fort Worth
    "KAUS": "SouthCentral", "KSAT": "SouthCentral",   # Austin, San Antonio
    "KCRP": "Southern", "KBRO": "Southern",           # Corpus Christi, Brownsville
    "KTYR": "East",                                   # Tyler
    "KSPS": "North",                                  # Wichita Falls
    "KABI": "West",                                   # Abilene
    "KMAF": "FarWest",                                # Midland
}

# Run hours (UTC) archived by IEM, per period (from IEM's MOS archive page; checked on samples).
GFS_CYCLES = [(date(2000, 1, 1), (0, 6, 12, 18))]
NBS_CYCLES = [(date(2018, 11, 7), (0, 7, 12, 19)),
              (date(2020, 2, 26), (1, 7, 13, 19)),
              (date(2026, 5, 5), (0, 6, 12, 18))]

COLUMNS = {"tmp": "tmp_f", "dpt": "dpt_f", "wdr": "wdr_deg", "wsp": "wsp_kt", "p06": "pop06_pct",
           "cld": "cloud", "sky": "sky_pct", "gst": "gust_kt"}


# ---------------------------------------------------------------------- raw layer
class WeatherStore:
    """Downloaded IEM files: one CSV per model, station and UTC month of run time."""

    def __init__(self, data_dir=None):
        self.dir = Path(data_dir or DATA_DIR) / "raw" / "iem_mos"
        self.manifest_path = self.dir / "manifest.jsonl"
        self._last = 0.0
        self.downloaded = {}                 # relative path -> latest download time (UTC)
        if self.manifest_path.exists():
            for line in self.manifest_path.read_text().splitlines():
                if line.strip():
                    e = json.loads(line)
                    t = datetime.fromisoformat(e["downloaded_at_utc"])
                    self.downloaded[e["path"]] = max(t, self.downloaded.get(e["path"], t))

    def path(self, model, station, month):
        return self.dir / model / station / f"{month}.csv"

    @staticmethod
    def final_from(month):
        """When a month's file stops changing: a day after the month ends (allows for late runs)."""
        end = next_month(dataset.month_start(month))
        return datetime(end.year, end.month, end.day, tzinfo=timezone.utc) + timedelta(days=1)

    def have_final(self, model, station, month):
        """True if we hold this file and downloaded it after it became final."""
        p = self.path(model, station, month)
        t = self.downloaded.get(str(p.relative_to(self.dir)))
        return p.exists() and t is not None and t >= self.final_from(month)

    def get(self, session, url, params, accept, what, retries=6):
        """GET from IEM politely: MIN_GAP between requests, retries on dropped connections and
        errors, a long pause on HTTP 429 ("too many requests"). `accept(response)` says whether
        the answer is good. Raises RuntimeError if it never is."""
        for attempt in range(retries + 1):
            time.sleep(max(0.0, MIN_GAP - (time.time() - self._last)))
            try:
                r = session.get(url, params=params, timeout=120)
                status, err = r.status_code, f"HTTP {r.status_code}: {r.text[:100]!r}"
                if status == 200 and accept(r):
                    self._last = time.time()
                    return r
            except (requests.RequestException, ValueError) as e:   # reset connection, bad JSON
                status, err = None, repr(e)
            if attempt == retries:
                raise RuntimeError(f"IEM request failed for {what}: {err}")
            if status == 429:                        # IEM's rate limit: back off for a while
                time.sleep(SLOW_DOWN_WAIT * (attempt + 1))
            else:
                time.sleep(min(5 * 2 ** attempt, 120))
            self._last = time.time()

    def fetch(self, model, station, month, session, retries=6):
        """Download one month for one station, unless we already hold its final version.
        Returns True if a file was downloaded. Safe to repeat (idempotent)."""
        if self.have_final(model, station, month):
            return False
        start = dataset.month_start(month)
        params = {"station": station, "model": model, "format": "csv",
                  "sts": f"{start:%Y-%m-%d}T00:00Z",
                  "ets": f"{next_month(start) - timedelta(days=1):%Y-%m-%d}T23:59Z"}
        r = self.get(session, URL, params, lambda r: r.text.startswith("runtime"),
                     f"{model} {station} {month}", retries)
        target = self.path(model, station, month)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        tmp.write_text(r.text)
        tmp.replace(target)                  # atomic: no half-written files
        rel, now = str(target.relative_to(self.dir)), datetime.now(timezone.utc)
        self.downloaded[rel] = now
        with self.manifest_path.open("a") as f:
            f.write(json.dumps({"model": model, "station": station, "month": month, "path": rel,
                                "rows": r.text.count("\n") - 1,
                                "downloaded_at_utc": now.isoformat(timespec="seconds")}) + "\n")
        return True

    def needs_build(self, month, data_dir=None):
        """True if a month has raw files and its cleaned table is missing or older than any of
        them (e.g. a run downloaded files and then stopped before building)."""
        raw = [p for md in MODELS for s in STATIONS if (p := self.path(md, s, month)).exists()]
        if not raw:
            return False
        part = dataset.partition_path(DATASET, month, data_dir)
        return not part.exists() or part.stat().st_mtime < max(p.stat().st_mtime for p in raw)


# ---------------------------------------------------------------------- parsing
def parse_file(text, model, station, source_file=""):
    raw = pd.read_csv(io.StringIO(text), dtype=str, skipinitialspace=True)
    # IEM's older archive returns some runs twice, row for row (e.g. KABI GFS 2017-07-10 18Z).
    # Drop exact copies; copies with different values would still fail the duplicate check.
    raw = raw.drop_duplicates()
    if raw.empty:
        return pd.DataFrame()
    df = pd.DataFrame({
        "model": model,
        "station": station,
        "zone": STATIONS.get(station),
        "run_time_utc": pd.to_datetime(raw.runtime, utc=True),
        "valid_time_utc": pd.to_datetime(raw.ftime, utc=True),
    })
    for src, col in COLUMNS.items():
        if col == "cloud":
            df[col] = raw[src].str.strip() if src in raw else None
        else:
            df[col] = pd.to_numeric(raw[src], errors="coerce") if src in raw else float("nan")
    df["published_at"] = df.run_time_utc + PUBLISH_DELAY
    df["hours_ahead"] = (df.valid_time_utc - df.published_at).dt.total_seconds() / 3600
    df["valid_time_cpt"] = df.valid_time_utc.dt.tz_convert(CPT).dt.tz_localize(None)
    df["source_file"] = source_file
    return df


ORDER = ["model", "station", "zone", "run_time_utc", "valid_time_utc", "valid_time_cpt", "published_at",
         "hours_ahead"] + list(COLUMNS.values()) + ["source_file"]


def build_month(store, month):
    frames = []
    for model in MODELS:
        for station in STATIONS:
            p = store.path(model, station, month)
            if p.exists():
                frames.append(parse_file(p.read_text(), model, station, str(p.relative_to(store.dir))))
    frames = [f for f in frames if not f.empty]
    if not frames:
        return pd.DataFrame()
    df = pd.concat(frames, ignore_index=True)
    return df[ORDER].sort_values(KEY).reset_index(drop=True)


def load(data_dir=None, where=None):
    """The cleaned table, e.g. load(where="station = 'KIAH' and model = 'NBS' and hours_ahead > 0")."""
    return dataset.load(DATASET, data_dir, where, order_by="run_time_utc, valid_time_utc")


# ---------------------------------------------------------------------- checks and report
def expected_runs(model, first, last):
    """Run times (UTC) IEM should have between two UTC datetimes, from the cycle tables."""
    table = GFS_CYCLES if model == "GFS" else NBS_CYCLES
    out, d = [], first.date()
    while d <= last.date():
        hours = [h for since, h in table if since <= d]
        if hours:                            # none before the model's archive starts (NBS: 2018-11-07)
            out += [pd.Timestamp(datetime(d.year, d.month, d.day, h), tz="UTC") for h in hours[-1]]
        d += timedelta(days=1)
    return [t for t in out if first <= t <= last]


def check_runs(df, start, min_lead_h=48):
    """Every expected run present for every model and station (FLAG if not: an IEM/NOAA gap),
    and each run reaching at least min_lead_h ahead (needed for a day-ahead forecast)."""
    out, missing, short, empty = [], {}, {}, []
    for model in MODELS:
        last = df[df.model == model].run_time_utc.max()   # per model: one may publish before the other
        for station in STATIONS:
            sel = df[(df.model == model) & (df.station == station)]
            if sel.empty:
                empty.append(f"{model}/{station}")
                continue
            have = set(sel.run_time_utc)
            gone = [t for t in expected_runs(model, start, last) if t not in have]
            if gone:
                missing[f"{model}/{station}"] = (len(gone), [str(t)[:16] for t in gone[:3]])
            lead = sel.groupby("run_time_utc").apply(lambda g: (g.valid_time_utc.max() - g.name).total_seconds() / 3600,
                                                     include_groups=False)
            if (lead < min_lead_h).any():
                short[f"{model}/{station}"] = int((lead < min_lead_h).sum())
    out.append(validate._result("every model and station has data", not empty, f"missing entirely: {empty}" if empty else
                                f"{len(MODELS)} models x {len(STATIONS)} stations"))
    out.append(validate._result("no missing runs", not missing,
                                f"{sum(v[0] for v in missing.values())} runs missing (count, examples): {missing}" if missing
                                else "all expected runs present", fail_status="FLAG"))
    out.append(validate._result(f"runs reach {min_lead_h} h ahead", not short,
                                f"runs ending sooner, per model/station: {short}" if short else "all runs do", fail_status="FLAG"))
    return out


def check_values(df):
    odd = df[(df.tmp_f < -20) | (df.tmp_f > 125) | (df.dpt_f > df.tmp_f + 2) | (df.wsp_kt > 100) | df.tmp_f.isna()]
    return validate._result("values plausible (temp -20..125 °F, dew point <= temp, wind <= 100 kt, temp present)",
                            odd.empty, f"{len(odd)} odd rows; temp range {df.tmp_f.min()} to {df.tmp_f.max()} °F" +
                            (f"; e.g. {odd[KEY + ['tmp_f', 'dpt_f', 'wsp_kt']].head(3).astype(str).to_dict('records')}" if len(odd) else ""),
                            fail_status="FLAG")


def spot_check(session, df, store=None, n=4):
    """Compare a few temperatures from the newest run with IEM's separate JSON API (same source,
    different code path). A check that can't reach IEM gets "error" instead of counting as a mismatch."""
    store = store or WeatherStore()
    results = []
    latest = df.groupby(["model", "station"]).run_time_utc.transform("max")
    picks = df[df.station.isin(["KIAH", "KDFW"]) & (df.run_time_utc == latest)]
    picks = picks.drop_duplicates(["model", "station"]).head(n)
    for r in picks.itertuples():
        run = r.run_time_utc.strftime("%Y-%m-%dT%H:%MZ")
        res = {"interval": f"{r.model} {r.station} run {run}, valid {r.valid_time_utc:%Y-%m-%d %H:%M}Z (tmp)",
               "ours": r.tmp_f}
        try:
            j = store.get(session, SPOT_URL, {"station": r.station, "model": r.model, "runtime": run},
                          lambda resp: "data" in resp.json(), f"spot check {r.model} {r.station} {run}").json()
            rows = {pd.Timestamp(x["ftime"], tz="UTC"): x.get("tmp") for x in j["data"]}   # naive UTC
            api = rows.get(r.valid_time_utc)
            res.update(api=api, ok=api is not None and float(api) == r.tmp_f)
        except RuntimeError as e:
            res.update(api="could not reach IEM", ok=False, error=str(e)[:200])
        results.append(res)
    return results


def report(df, session=None, run_info=None, start=None, failed_downloads=(), store=None):
    start = start or pd.Timestamp(START_DATE, tz="UTC")
    checks = [validate._result("all downloads succeeded", not failed_downloads,
                               f"{len(failed_downloads)} failed: {list(failed_downloads)[:5]}" if failed_downloads
                               else "no download errors")]
    checks.append(validate.check_unique(df, KEY, "no duplicate forecasts"))
    checks += check_runs(df, start)
    checks.append(check_values(df))
    spots = None
    if session is not None:
        spots = spot_check(session, df, store)
        unreachable = [s for s in spots if "error" in s]
        if unreachable:          # IEM didn't answer: worth a look, but not a data problem
            checks.append(validate._result("spot checks could run", False,
                                           f"{len(unreachable)} could not reach IEM: {unreachable[0]['error']}",
                                           fail_status="FLAG"))
        spots = [s for s in spots if "error" not in s]
    return validate.build_report(DATASET, df, checks, run_info, spots, time_col="run_time_utc")


# ---------------------------------------------------------------------- a run
def months_between(first, last):
    out, d = [], first.replace(day=1)
    while d <= last:
        out.append(d.strftime("%Y-%m"))
        d = next_month(d)
    return out


def run(mode, data_dir=None, do_spot_check=True, log=print, start=START_DATE, session=None):
    """backfill / update: download every month since `start` that we don't hold in its final
    form (so a daily update only fetches the current month, plus last month in its first days);
    rebuild: re-parse stored files only. Then validate and write the report.
    (IEM needs no credentials, so this doesn't use the ERCOT client.)"""
    session = session or requests.Session()
    store = WeatherStore(data_dir)
    months = months_between(start, datetime.now(timezone.utc).date())
    failed = []
    if mode in ("backfill", "update"):
        for m in months:
            n = 0
            for md in MODELS:
                for s in STATIONS:
                    try:
                        n += store.fetch(md, s, m, session)
                    except RuntimeError as e:      # keep going; the report lists it as a FAIL
                        failed.append(f"{md} {s} {m}")
                        log(f"  ERROR: {e}")
            if n:
                log(f"{DATASET} {m}: downloaded {n} files")
        # build every month whose raw files are newer than its table (this run's downloads,
        # and any left unbuilt by an earlier run that stopped part-way)
        months = [m for m in months if store.needs_build(m, data_dir)]
    elif mode != "rebuild":
        raise ValueError(f"unknown mode {mode!r}")
    for m in months:
        df = build_month(store, m)
        if not df.empty:
            log(f"{DATASET} {m}: {len(df):,} rows -> {dataset.write_month(df, DATASET, m, data_dir)}")
    run_info = {"mode": mode, "months_rebuilt": months}
    df = load(data_dir) if dataset.has_data(DATASET, data_dir) else pd.DataFrame(columns=ORDER)
    rep = report(df, session if do_spot_check else None, run_info, start=pd.Timestamp(start, tz="UTC"),
                 failed_downloads=failed, store=store)
    log(f"data-quality report: {validate.write_report(rep, DATASET, data_dir)}")
    return rep
