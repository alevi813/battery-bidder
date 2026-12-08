"""Checks on the REAL actual-load table. Skipped when it hasn't been built."""

from datetime import date

import pytest

from ercot_data import actual_load, dataset, validate

pytestmark = pytest.mark.skipif(not dataset.has_data(actual_load.DATASET), reason="no actual load data built yet")


@pytest.fixture(scope="module")
def df():
    return actual_load.load()


def test_complete_and_consistent(df):
    assert validate.check_unique(df, ["interval_start_utc"])["status"] == "PASS"
    assert all(c["status"] == "PASS" for c in validate.check_complete(df, 60))
    assert actual_load.check_total(df)["status"] == "PASS"


# From the API's query endpoint (np6-345-cd/act_sys_load_by_wzn), 2026-12-08
KNOWN = [  # (date, hour ending, dst_flag, coast_mw, total_mw, interval start UTC)
    ("2026-11-01", 1, False, 13217.57, 48839.95, "2026-11-01 05:00"),
    ("2026-11-01", 2, False, 12666.98, 47226.15, "2026-11-01 06:00"),
    ("2026-11-01", 2, True, 12248.33, 45958.33, "2026-11-01 07:00"),
]


@pytest.mark.parametrize("d,h,flag,coast,total,start", KNOWN)
def test_spot_values(df, d, h, flag, coast, total, start):
    row = df[(df.delivery_date == date.fromisoformat(d)) & (df.delivery_hour == h) & (df.dst_flag == flag)]
    assert len(row) == 1
    assert row.coast_mw.iloc[0] == pytest.approx(coast) and row.total_mw.iloc[0] == pytest.approx(total)
    assert str(row.interval_start_utc.iloc[0].tz_localize(None)) == start + ":00"
