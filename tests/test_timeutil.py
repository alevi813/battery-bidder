"""ERCOT interval-ending times -> UTC, including both DST transitions in 2026."""

from datetime import datetime, timezone

import pytest

from ercot_data.timeutil import CPT, expected_intervals, interval_bounds

UTC = timezone.utc


def utc(*a):
    return datetime(*a, tzinfo=UTC)


@pytest.mark.parametrize("day,minutes,n", [
    ("2026-06-15", 15, 96), ("2026-03-08", 15, 92), ("2026-11-01", 15, 100),
    ("2026-06-15", 60, 24), ("2026-03-08", 60, 23), ("2026-11-01", 60, 25),
])
def test_expected_intervals(day, minutes, n):
    assert expected_intervals(day, minutes) == n


def test_ordinary_day_hour_ending():
    # HE01 on a summer day = 00:00-01:00 CDT = 05:00-06:00 UTC
    assert interval_bounds("2026-06-15", 1) == (utc(2026, 6, 15, 5), utc(2026, 6, 15, 6))
    # HE24 ends at local midnight of the next day
    start, end = interval_bounds("06/15/2026", "24:00")
    assert end.astimezone(CPT).replace(tzinfo=None) == datetime(2026, 6, 16, 0, 0)


def test_fifteen_minute_interval():
    # DeliveryHour 14, interval 3 = 13:30-13:45 CDT
    start, end = interval_bounds("2026-06-15", 14, interval=3, minutes=15)
    assert start.astimezone(CPT).replace(tzinfo=None) == datetime(2026, 6, 15, 13, 30)
    assert end - start == (utc(2026, 1, 1, 0, 15) - utc(2026, 1, 1))


def test_spring_forward_skips_he03():
    # HE02 01:00 CST -> ends 03:00 CDT (= 08:00 UTC); HE03 does not exist
    assert interval_bounds("2026-03-08", 2) == (utc(2026, 3, 8, 7), utc(2026, 3, 8, 8))
    with pytest.raises(ValueError):
        interval_bounds("2026-03-08", 3)
    assert interval_bounds("2026-03-08", 4)[0] == utc(2026, 3, 8, 8)  # no gap in UTC


def test_fall_back_repeated_hour():
    first = interval_bounds("2026-11-01", 2, dst_flag="N")   # 01:00-02:00 CDT
    second = interval_bounds("2026-11-01", 2, dst_flag="Y")  # 01:00-02:00 CST
    assert first == (utc(2026, 11, 1, 6), utc(2026, 11, 1, 7))
    assert second == (utc(2026, 11, 1, 7), utc(2026, 11, 1, 8))
    assert interval_bounds("2026-11-01", 3)[0] == utc(2026, 11, 1, 8)
    with pytest.raises(ValueError):
        interval_bounds("2026-11-01", 5, dst_flag="Y")      # Y outside the repeated hour


def test_full_fall_back_day_has_no_gaps_or_overlaps():
    rows = []
    for he in range(1, 25):
        for flag in (["N", "Y"] if he == 2 else ["N"]):
            for i in range(1, 5):
                rows.append(interval_bounds("2026-11-01", he, i, minutes=15, dst_flag=flag))
    rows.sort()
    assert len(rows) == 100
    assert all(a[1] == b[0] for a, b in zip(rows, rows[1:]))
