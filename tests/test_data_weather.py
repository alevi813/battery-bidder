"""Checks on the REAL weather forecast table. Skipped when it hasn't been built."""

import pandas as pd
import pytest

from ercot_data import dataset, weather

pytestmark = pytest.mark.skipif(not dataset.has_data(weather.DATASET), reason="no weather data built yet")


@pytest.fixture(scope="module")
def df():
    return weather.load()


def test_unique_and_complete(df):
    assert df.duplicated(weather.KEY).sum() == 0
    assert {(m, s) for m, s in df[["model", "station"]].drop_duplicates().itertuples(index=False)} == \
        {(m, s) for m in weather.MODELS for s in weather.STATIONS}


def test_values_plausible(df):
    assert weather.check_values(df)["status"] == "PASS"


@pytest.mark.parametrize("day", ["2026-03-08", "2026-11-01"])
def test_dst_days_have_all_runs(df, day):
    """UTC has no clock change, so the DST days should look like any other: 4 runs per model."""
    start = pd.Timestamp(day, tz="UTC")
    runs = df[(df.run_time_utc >= start) & (df.run_time_utc < start + pd.Timedelta(days=1))]
    assert runs.groupby(["model", "station"]).run_time_utc.nunique().eq(4).all()


def test_day_ahead_coverage(df):
    """A forecast published by 10:00 CPT on D-1 must reach the end of day D (about 38-39 h later)."""
    lead = df.groupby(["model", "station", "run_time_utc"]).hours_ahead.max()
    assert (lead >= 39).mean() > 0.99
