"""Offline tests of dataset 2 (DA prices) on synthetic NP4-190-CD files laid out like the real ones:
one file per delivery day, posted ~12:32 CPT the day before, "HourEnding" as "01:00".."24:00"."""

from datetime import date, datetime, timedelta

import pandas as pd
import pytest

from ercot_data import da_prices, validate
from ercot_data.archive import RawStore
from ercot_data.timeutil import expected_intervals
from test_rt_prices import write_doc

HEADER = "DeliveryDate,HourEnding,SettlementPoint,SettlementPointPrice,DSTFlag"


def hours(day):
    """ERCOT's (hour_ending, dst_flag) list for a local day: 23 / 24 / 25 hours."""
    n = expected_intervals(day, 60)
    if n == 23:
        return [(h, False) for h in range(1, 25) if h != 3]
    if n == 25:
        return [(1, False), (2, False), (2, True)] + [(h, False) for h in range(3, 25)]
    return [(h, False) for h in range(1, 25)]


def make_store(tmp_path, days, price=lambda d, h: 30.0 + h, extra=()):
    store = RawStore("NP4-190-CD", tmp_path)
    store.dir.mkdir(parents=True, exist_ok=True)
    for n, day in enumerate(days):
        d = date.fromisoformat(day)
        lines = [HEADER]
        for h, flag in hours(day):
            lines.append(f"{d:%m/%d/%Y},{h:02d}:00,AAA_RN, 1.5,{'Y' if flag else 'N'}")
            lines.append(f"{d:%m/%d/%Y},{h:02d}:00,HB_HOUSTON, {price(d, h)},{'Y' if flag else 'N'}")
        write_doc(store, 5000 + n, "DAMSPNP4190_csv", datetime.combine(d - timedelta(days=1), datetime.min.time()) + timedelta(hours=12, minutes=32), "\n".join(lines))
    for doc_id, posted, csv_text in extra:
        write_doc(store, doc_id, "DAMSPNP4190_csv", posted, csv_text)
    return store


@pytest.mark.parametrize("day,n", [("2026-11-01", 25), ("2026-03-08", 23), ("2026-06-15", 24)])
def test_dst_days(tmp_path, day, n):
    df = da_prices.build_month(make_store(tmp_path, [day]), day[:7])
    assert len(df) == n and df.interval_start_utc.is_unique
    assert (df.interval_start_utc.diff().dropna() == pd.Timedelta(hours=1)).all()
    assert (df.settlement_point == "HB_HOUSTON").all() and df.price.dtype == float


def test_fall_back_repeated_hour(tmp_path):
    df = da_prices.build_month(make_store(tmp_path, ["2026-11-01"]), "2026-11").set_index(["delivery_hour", "dst_flag"])
    assert df.loc[(2, False)].interval_start_utc == pd.Timestamp("2026-11-01 06:00", tz="UTC")
    assert df.loc[(2, True)].interval_start_utc == pd.Timestamp("2026-11-01 07:00", tz="UTC")


def test_published_before_delivery_and_month_by_delivery_date(tmp_path):
    # Dec 1's prices are posted on Nov 30 but belong to December
    store = make_store(tmp_path, ["2026-11-30", "2026-12-01"])
    nov, dec = da_prices.build_month(store, "2026-11"), da_prices.build_month(store, "2026-12")
    assert len(nov) == 24 and len(dec) == 24
    assert da_prices.check_published_before_delivery(dec)["status"] == "PASS"
    assert da_prices.months_touched(list(store.manifest().values()), store) == {"2026-11", "2026-12"}
    late = dec.assign(published_at=dec.interval_start_utc)
    assert da_prices.check_published_before_delivery(late)["status"] == "FAIL"


def test_correction_keeps_latest(tmp_path):
    corrected = (9999, datetime(2026, 6, 15, 9, 0), "\n".join([HEADER, "06/15/2026,05:00,HB_HOUSTON, 99.0,N"]))
    df = da_prices.build_month(make_store(tmp_path, ["2026-06-15"], extra=[corrected]), "2026-06")
    row = df[df.delivery_hour == 5].iloc[0]
    assert len(df) == 24 and row.price == 99.0 and row.n_postings == 2


def test_completeness_check_on_hourly_data(tmp_path):
    df = da_prices.build_month(make_store(tmp_path, ["2026-11-01", "2026-11-02"]), "2026-11")
    assert all(c["status"] == "PASS" for c in validate.check_complete(df, 60, start_date=date(2026, 11, 1)))
    gappy = df.drop(index=5)
    assert validate.check_complete(gappy, 60, start_date=date(2026, 11, 1))[0]["status"] == "FAIL"
