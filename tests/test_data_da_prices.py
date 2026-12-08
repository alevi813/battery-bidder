"""Checks on the REAL cleaned DA price table. Skipped when it hasn't been built."""

from datetime import date

import pytest

from ercot_data import da_prices, dataset, validate

pytestmark = pytest.mark.skipif(not dataset.has_data(da_prices.DATASET), reason="no DA price data built yet")


@pytest.fixture(scope="module")
def df():
    return da_prices.load()


def test_unique_and_complete(df):
    assert validate.check_unique(df, ["settlement_point", "interval_start_utc"])["status"] == "PASS"
    assert all(c["status"] == "PASS" for c in validate.check_complete(df, 60))
    counts = df.groupby("delivery_date").size()
    assert counts[date(2026, 3, 8)] == 23 and counts[date(2026, 11, 1)] == 25


def test_published_before_delivery(df):
    assert da_prices.check_published_before_delivery(df)["status"] == "PASS"


# From the API's query endpoint (np4-190-cd/dam_stlmnt_pnt_prices), 2026-12-08
KNOWN = [  # (date, hour ending, dst_flag, price, interval start UTC)
    ("2026-11-01", 2, False, 47.72, "2026-11-01 06:00"),
    ("2026-11-01", 2, True, 40.51, "2026-11-01 07:00"),
    ("2026-11-01", 24, False, 23.72, "2026-11-02 05:00"),
]


@pytest.mark.parametrize("d,h,flag,price,start", KNOWN)
def test_spot_values(df, d, h, flag, price, start):
    row = df[(df.delivery_date == date.fromisoformat(d)) & (df.delivery_hour == h) & (df.dst_flag == flag)]
    assert len(row) == 1 and row.price.iloc[0] == pytest.approx(price)
    assert str(row.interval_start_utc.iloc[0].tz_localize(None)) == start + ":00"
