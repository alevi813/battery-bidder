"""Checks on the REAL cleaned RT price table. Skipped when data/ hasn't been built
(run `python -m ercot_data.rt_prices backfill` first)."""

from datetime import date

import pytest

from ercot_data import rt_prices, validate

PARTITIONS = list(rt_prices.partition_path("x").parent.parent.glob("month=*/data.parquet"))
pytestmark = pytest.mark.skipif(not PARTITIONS, reason="no RT price data built yet")


@pytest.fixture(scope="module")
def df():
    return rt_prices.load()


def test_no_duplicates(df):
    assert validate.check_unique(df, ["settlement_point", "interval_start_utc"])["status"] == "PASS"


def test_complete_with_dst_days(df):
    checks = validate.check_complete(df, 15, known_gaps=rt_prices.KNOWN_GAPS_UTC)
    assert all(c["status"] != "FAIL" for c in checks), checks
    counts = df.groupby("delivery_date").size()
    assert counts[date(2026, 3, 8)] == 92 and counts[date(2026, 11, 1)] == 100


def test_published_after_interval_end(df):
    assert validate.check_publication(df)[0]["status"] == "PASS"


# HB_HOUSTON prices read straight from ERCOT's archive files (and confirmed by the API's query
# endpoint) on 2026-12-04, while checking the DST conventions.
KNOWN = [  # (date, hour, interval, dst_flag, price $/MWh, interval start UTC)
    ("2026-11-01", 2, 1, False, 59.22, "2026-11-01 06:00"),
    ("2026-11-01", 2, 1, True, 44.33, "2026-11-01 07:00"),
    ("2026-11-01", 2, 4, True, 53.99, "2026-11-01 07:45"),
    ("2026-03-08", 2, 4, False, 31.61, "2026-03-08 07:45"),
    ("2026-03-08", 4, 1, False, 37.42, "2026-03-08 08:00"),
    ("2026-08-27", 11, 3, False, 21.88, "2026-08-27 15:30"),   # only in a "_retry_" file 12 days later
]


@pytest.mark.parametrize("d,h,i,flag,price,start", KNOWN)
def test_spot_values(df, d, h, i, flag, price, start):
    row = df[(df.delivery_date == date.fromisoformat(d)) & (df.delivery_hour == h) &
             (df.delivery_interval == i) & (df.dst_flag == flag)]
    assert len(row) == 1
    assert row.price.iloc[0] == pytest.approx(price)
    assert str(row.interval_start_utc.iloc[0].tz_localize(None)) == start + ":00"
