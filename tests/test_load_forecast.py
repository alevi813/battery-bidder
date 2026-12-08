"""Offline tests of dataset 3 (load forecast vintages) on synthetic NP3-565-CD files laid out like
the real ones: posted hourly at :30, today + 7 days, one row per model x hour, "1:00".."24:00"."""

from datetime import date, datetime, timedelta

import pandas as pd

from ercot_data import load_forecast
from ercot_data.archive import RawStore
from test_da_prices import hours
from test_rt_prices import write_doc

HEADER = ("DeliveryDate,HourEnding,Coast,East,FarWest,North,NorthCentral,SouthCentral,Southern,West,"
          "SystemTotal,Model,InUseFlag,DSTFlag")
MODELS = ["A3", "A6", "E", "E1", "E2", "E3", "M", "X"]


def vintage_csv(posted_day, in_use="X", base=50000.0):
    lines = [HEADER]
    for k in range(8):
        d = posted_day + timedelta(days=k)
        for h, flag in hours(d.isoformat()):
            for i, m in enumerate(MODELS):
                total = base + 100 * h + i
                lines.append(f"{d:%m/%d/%Y},{h}:00,{total * 0.25:.2f},1,1,1,1,1,1,1,{total:.2f},{m},"
                             f"{'Y' if m == in_use else 'N'},{'Y' if flag else 'N'}")
    return "\n".join(lines)


def make_store(tmp_path, posts, in_use=lambda p: "X"):
    """posts: local posting datetimes (CPT, naive)."""
    store = RawStore("NP3-565-CD", tmp_path)
    store.dir.mkdir(parents=True, exist_ok=True)
    for n, p in enumerate(posts):
        write_doc(store, 7000 + n, "LFMODWEATHERNP3565_csv", p, vintage_csv(p.date(), in_use(p)))
    return store


def hourly(start, n):
    return [start + timedelta(hours=k) for k in range(n)]


def test_shape_and_hours_ahead(tmp_path):
    store = make_store(tmp_path, hourly(datetime(2026, 6, 15, 0, 30), 3))
    df = load_forecast.build_month(store, "2026-06")
    assert len(df) == 3 * 8 * 8 * 24 and set(df.model) == set(MODELS)
    assert (df[df.in_use].model == "X").all()
    v = df[df.published_at == df.published_at.min()]
    # posted 00:30 CDT on Jun 15: HE1 (00:00-01:00) ends 30 min later
    he1 = v[(v.delivery_date == date(2026, 6, 15)) & (v.delivery_hour == 1)].iloc[0]
    assert he1.hours_ahead == 0.5
    assert he1.coast_mw < he1.system_total_mw


def test_partitioned_by_posting_month(tmp_path):
    store = make_store(tmp_path, [datetime(2026, 6, 30, 23, 30), datetime(2026, 7, 1, 0, 30)])
    june, july = load_forecast.build_month(store, "2026-06"), load_forecast.build_month(store, "2026-07")
    assert june.published_at.nunique() == 1 and july.published_at.nunique() == 1
    assert june.delivery_date.max() == date(2026, 7, 7)       # a June vintage reaches into July
    assert load_forecast.months_touched(list(store.manifest().values())) == {"2026-06", "2026-07"}


def test_dst_target_days(tmp_path):
    # Posted Oct 31: covers Nov 1 (25 hours) -> 8 days = 193 hours per model
    store = make_store(tmp_path, [datetime(2026, 10, 31, 12, 30)])
    df = load_forecast.build_month(store, "2026-10")
    per_model = df.groupby("model").size()
    assert (per_model == 193).all()
    nov1 = df[(df.model == "X") & (df.delivery_date == date(2026, 11, 1))]
    assert nov1.interval_start_utc.is_unique and len(nov1) == 25
    assert all(c["status"] == "PASS" for c in load_forecast.check_vintages(df))


def test_checks(tmp_path):
    posts = hourly(datetime(2026, 6, 15, 0, 30), 6)
    df = load_forecast.build_month(make_store(tmp_path, posts), "2026-06")
    assert all(c["status"] == "PASS" for c in load_forecast.check_vintages(df))
    assert load_forecast.check_values(df)["status"] == "PASS"
    assert load_forecast.check_coverage(df, start_date=date(2026, 6, 15))["status"] == "PASS"

    gappy = df[df.published_at != df.published_at.unique()[2]]          # a vintage missing
    assert load_forecast.check_vintages(gappy)[0]["status"] == "FLAG"
    no_in_use = df.assign(in_use=df.in_use & (df.published_at != df.published_at.min()))
    assert load_forecast.check_vintages(no_in_use)[1]["status"] == "FLAG"


def test_in_use_can_differ_by_target_day(tmp_path):
    """As in the real data: one posting can mark X in use for the next days and E further out."""
    store = make_store(tmp_path, [datetime(2026, 6, 15, 12, 30)])
    df = load_forecast.build_month(store, "2026-06")
    far = df.delivery_date >= date(2026, 6, 18)
    df.loc[df.model == "X", "in_use"] = ~far[df.model == "X"]
    df.loc[df.model == "E", "in_use"] = far[df.model == "E"]
    assert df[df.in_use].groupby("delivery_date").model.first().nunique() == 2
    assert load_forecast.check_vintages(df)[1]["status"] == "PASS"


def test_in_use_switch_is_kept(tmp_path):
    posts = hourly(datetime(2026, 6, 15, 12, 30), 3)
    store = make_store(tmp_path, posts, in_use=lambda p: "E" if p.hour >= 13 else "X")
    df = load_forecast.build_month(store, "2026-06")
    used = df[df.in_use].groupby("published_at").model.first().tolist()
    assert used == ["X", "E", "E"]
