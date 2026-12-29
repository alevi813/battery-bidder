"""Offline tests of dataset 5 (actual load) on synthetic NP6-345-CD files: one per operating day,
posted 05:50 CPT the next morning, "HourEnding" as "01:00".."24:00"."""

from datetime import date, datetime, timedelta

import pandas as pd
import pytest

from ercot_data import actual_load, validate
from ercot_data.archive import RawStore
from test_da_prices import hours
from test_rt_prices import write_doc

HEADER = "OperDay,HourEnding,COAST,EAST,FAR_WEST,NORTH,NORTH_C,SOUTHERN,SOUTH_C,WEST,TOTAL,DSTFlag"


def make_store(tmp_path, days, extra=()):
    store = RawStore(actual_load.EMIL_ID, tmp_path)
    store.dir.mkdir(parents=True, exist_ok=True)
    for n, day in enumerate(days):
        d = date.fromisoformat(day)
        lines = [HEADER] + [f"{d:%m/%d/%Y},{h:02d}:00,{12000 + h},1000,7000,1200,11000,3600,7000,2000,{44800 + h},{'Y' if f else 'N'}"
                            for h, f in hours(day)]
        write_doc(store, 6000 + n, "ACTUALSYSLOADWZNP6345_csv", datetime.combine(d + timedelta(days=1), datetime.min.time()) + timedelta(hours=5, minutes=50), "\n".join(lines))
    for doc_id, posted, text in extra:
        write_doc(store, doc_id, "ACTUALSYSLOADWZNP6345_csv", posted, text)
    return store


@pytest.mark.parametrize("day,n", [("2026-11-01", 25), ("2026-03-08", 23), ("2026-06-15", 24)])
def test_dst_days_and_checks(tmp_path, day, n):
    df = actual_load.build_month(make_store(tmp_path, [day]), day[:7])
    assert len(df) == n and df.interval_start_utc.is_unique
    assert actual_load.check_total(df)["status"] == "PASS"
    assert actual_load.check_values(df)["status"] == "PASS"
    assert validate.check_publication(df, max_lag=timedelta(days=2))[0]["status"] == "PASS"


def test_month_by_operating_day(tmp_path):
    # Nov 30 is posted on Dec 1 but belongs to November
    store = make_store(tmp_path, ["2026-11-30", "2026-12-01"])
    assert len(actual_load.build_month(store, "2026-11")) == 24
    assert actual_load.months_touched(list(store.manifest().values()), store) == {"2026-11", "2026-12"}


def test_nothing_before_start_date(tmp_path):
    store = make_store(tmp_path, ["2025-12-04", "2025-12-05"])
    df = actual_load.build_month(store, "2025-12")
    assert df.delivery_date.min() == date(2025, 12, 5)


def test_repost_keeps_latest_and_total_check(tmp_path):
    fix = (99, datetime(2026, 6, 20, 9, 0), "\n".join([HEADER, "06/15/2026,05:00,1,1,1,1,1,1,1,1,20,N"]))
    df = actual_load.build_month(make_store(tmp_path, ["2026-06-15"], extra=[fix]), "2026-06")
    row = df[df.delivery_hour == 5].iloc[0]
    assert row.total_mw == 20 and row.n_postings == 2
    assert actual_load.check_total(df)["status"] == "FAIL"        # 8 x 1 != 20


def test_unpublished_day_before_go_live_is_a_known_gap(tmp_path, monkeypatch):
    """ERCOT never published operating day 2025-12-04: FLAG, not FAIL (seen in the 2017+ history)."""
    monkeypatch.setattr(actual_load, "START_DATE", date(2025, 12, 1))      # as with BATTERY_START_DATE
    df = actual_load.build_month(make_store(tmp_path, ["2025-12-03", "2025-12-05", "2025-12-06"]), "2025-12")
    checks = validate.check_complete(df, 60, start_date=date(2025, 12, 3), known_gaps=actual_load.KNOWN_GAPS_UTC)
    assert [c["status"] for c in checks] == ["PASS", "FLAG", "PASS"]
