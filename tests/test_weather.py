"""Offline tests of dataset 6 (IEM weather forecasts) with a fake IEM server: parsing, times,
idempotent downloads, run-schedule checks."""

from datetime import date, datetime, timezone
from types import SimpleNamespace as NS

import pandas as pd
import pytest

from ercot_data import weather

GFS_HEADER = "runtime,ftime,model,n_x,tmp,dpt,cld,wdr,wsp,p06,station"
NBS_HEADER = "runtime,ftime,model,tmp,dpt,sky,wdr,wsp,gst,p06,station"


def fake_csv(model, station, sts, ets, cycles=None, skip=()):
    """IEM-like CSV: every run of the cycle table between sts and ets, 6-72 h ahead every 3 h."""
    start, end = pd.Timestamp(sts), pd.Timestamp(ets)
    runs = weather.expected_runs(model, start, end) if cycles is None else cycles
    lines = [GFS_HEADER if model == "GFS" else NBS_HEADER]
    for run in runs:
        if run in skip:
            continue
        for lead in range(6, 73, 3):
            v = run + pd.Timedelta(hours=lead)
            t = 60 + lead % 24
            if model == "GFS":
                lines.append(f"{run:%Y-%m-%d %H:%M:%S},{v:%Y-%m-%d %H:%M:%S},GFS,,{t},{t - 10},SC,180,8,20.0,{station}")
            else:
                lines.append(f"{run:%Y-%m-%d %H:%M:%S},{v:%Y-%m-%d %H:%M:%S},NBS,{t},{t - 10},40,180,8,15,20.0,{station}")
    return "\n".join(lines) + "\n"


class FakeIEM:
    def __init__(self, skip=()):
        self.calls, self.skip = [], skip

    def get(self, url, params=None, timeout=None):
        self.calls.append(params)
        p = {k: v for k, v in params.items()}
        text = fake_csv(p["model"], p["station"], p["sts"], p["ets"], skip=self.skip)
        return NS(status_code=200, text=text)


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(weather.time, "sleep", lambda s: None)
    monkeypatch.setattr(weather, "STATIONS", {"KIAH": "Coast", "KDFW": "NorthCentral"})


def test_parse_times_and_columns():
    text = fake_csv("GFS", "KIAH", "2026-11-01T00:00Z", "2026-11-01T00:00Z")
    df = weather.parse_file(text, "GFS", "KIAH")
    assert len(df) == 23                                   # one run, 6..72 h every 3 h
    r = df.iloc[0]
    assert r.run_time_utc == pd.Timestamp("2026-11-01 00:00", tz="UTC")
    assert r.valid_time_utc == pd.Timestamp("2026-11-01 06:00", tz="UTC")
    # 06:00 UTC on fall-back day = 01:00 CDT (the first 01:00)
    assert r.valid_time_cpt == pd.Timestamp("2026-11-01 01:00")
    assert r.published_at == r.run_time_utc + weather.PUBLISH_DELAY
    assert r.hours_ahead == 6 - weather.PUBLISH_DELAY.total_seconds() / 3600
    assert r.zone == "Coast" and r.cloud == "SC" and pd.isna(r.sky_pct)
    nbs = weather.parse_file(fake_csv("NBS", "KDFW", "2026-11-01T00:00Z", "2026-11-01T00:00Z"), "NBS", "KDFW")
    assert nbs.sky_pct.iloc[0] == 40 and nbs.gust_kt.iloc[0] == 15 and nbs.cloud.isna().all()


def test_expected_runs_follow_nbs_schedule_changes():
    hours = lambda d: sorted(t.hour for t in weather.expected_runs("NBS", pd.Timestamp(d, tz="UTC"),
                                                                    pd.Timestamp(d, tz="UTC") + pd.Timedelta(hours=23)))
    assert hours("2019-07-01") == [0, 7, 12, 19]
    assert hours("2025-12-05") == [1, 7, 13, 19]
    assert hours("2026-11-01") == [0, 6, 12, 18]
    assert len(weather.expected_runs("GFS", pd.Timestamp("2026-03-08", tz="UTC"),
                                     pd.Timestamp("2026-03-08 23:00", tz="UTC"))) == 4


def test_backfill_is_idempotent_and_checks_pass(tmp_path):
    iem = FakeIEM()
    start = date(2025, 12, 5)
    rep = weather.run("backfill", tmp_path, start=start, session=iem, do_spot_check=False, log=lambda *a: None)
    months = weather.months_between(start, datetime.now(timezone.utc).date())
    assert len(iem.calls) == len(months) * 2 * 2           # months x models x stations
    assert rep["ok"], rep["checks"]
    assert {c["check"]: c["status"] for c in rep["checks"]}["no missing runs"] == "PASS"

    # A second run downloads only months that weren't final when fetched (the current one,
    # and last month during its first day): nothing already final is downloaded again.
    n = len(iem.calls)
    weather.run("update", tmp_path, start=start, session=iem, do_spot_check=False, log=lambda *a: None)
    assert len(iem.calls) - n <= 2 * 2 * 2

    df = weather.load(tmp_path)
    assert df.duplicated(weather.KEY).sum() == 0
    assert set(df.model) == {"GFS", "NBS"} and set(df.station) == {"KIAH", "KDFW"}


def test_missing_runs_are_flagged(tmp_path):
    gone = pd.Timestamp("2026-01-10 06:00", tz="UTC")
    iem = FakeIEM(skip={gone})
    rep = weather.run("backfill", tmp_path, start=date(2026, 1, 1), session=iem, do_spot_check=False, log=lambda *a: None)
    status = {c["check"]: c for c in rep["checks"]}
    assert status["no missing runs"]["status"] == "FLAG" and "2026-01-10 06:00" in status["no missing runs"]["detail"]
    assert rep["ok"]                                       # a source gap is worth a look, not a failure


def test_retries_then_gives_up(tmp_path):
    class Flaky:
        def __init__(self, fails):
            self.fails, self.calls = fails, 0

        def get(self, url, params=None, timeout=None):
            self.calls += 1
            if self.calls <= self.fails:
                raise weather.requests.ConnectionError("reset by peer")
            return NS(status_code=200, text=fake_csv("GFS", "KIAH", params["sts"], params["ets"]))

    store = weather.WeatherStore(tmp_path)
    assert store.fetch("GFS", "KIAH", "2026-01", Flaky(2))
    with pytest.raises(RuntimeError):
        weather.WeatherStore(tmp_path / "x").fetch("GFS", "KIAH", "2026-01", Flaky(99), retries=2)


def test_implausible_values_flagged():
    df = weather.parse_file(fake_csv("GFS", "KIAH", "2026-07-01T00:00Z", "2026-07-01T00:00Z"), "GFS", "KIAH")
    assert weather.check_values(df)["status"] == "PASS"
    df.loc[0, "tmp_f"] = 140
    assert weather.check_values(df)["status"] == "FLAG"


def test_backs_off_on_429(tmp_path, monkeypatch):
    waits = []
    monkeypatch.setattr(weather.time, "sleep", waits.append)

    class Limited:
        calls = 0

        def get(self, url, params=None, timeout=None):
            Limited.calls += 1
            if Limited.calls <= 2:
                return NS(status_code=429, text="Too many requests from your IP address, slow down.")
            return NS(status_code=200, text=fake_csv("GFS", "KIAH", params["sts"], params["ets"]))

    assert weather.WeatherStore(tmp_path).fetch("GFS", "KIAH", "2026-01", Limited())
    assert weather.SLOW_DOWN_WAIT in waits and 2 * weather.SLOW_DOWN_WAIT in waits


def test_months_downloaded_by_a_stopped_run_are_built_later(tmp_path):
    store = weather.WeatherStore(tmp_path)
    for model in weather.MODELS:                       # downloaded, but the run stopped before building
        for station in weather.STATIONS:
            store.fetch(model, station, "2026-01", FakeIEM())
    weather.run("update", tmp_path, start=date(2026, 1, 1), session=FakeIEM(), do_spot_check=False, log=lambda *a: None)
    assert weather.dataset.partition_path(weather.DATASET, "2026-01", tmp_path).exists()
