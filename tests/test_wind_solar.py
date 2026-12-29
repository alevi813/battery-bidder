"""Offline tests of datasets 4a/4b (wind and solar vintages) on synthetic files laid out like the
real ones: posted hourly at :55, 48 past hours (with actuals) + 168 ahead, HOUR_ENDING "09"."""

from datetime import date, datetime, timedelta

import pandas as pd

from ercot_data.archive import RawStore
from ercot_data.timeutil import CPT, UTC
from ercot_data.wind_solar import SOLAR, WIND
from test_rt_prices import write_doc

SOLAR_HEADER = "DELIVERY_DATE,HOUR_ENDING,SYSTEM_WIDE_GEN,COP_HSL_SYSTEM_WIDE,STPPF_SYSTEM_WIDE,PVGRPP_SYSTEM_WIDE,SYSTEM_WIDE_HSL,DSTFlag"


def vintage_csv(posted_local, gen=lambda t: 1000.0 + t.hour):
    """Rows for every hour from 48 h before to 168 h after the posting (local, interval-ending)."""
    posted_utc = posted_local.replace(tzinfo=CPT).astimezone(UTC)
    first = (posted_utc - timedelta(hours=48)).replace(minute=0, second=0)
    lines = [SOLAR_HEADER]
    for k in range(216):
        start = first + timedelta(hours=k)
        local = start.astimezone(CPT)
        ended = start + timedelta(hours=1) <= posted_utc
        g = f"{gen(local):.2f}" if ended else ""
        hsl = "1500" if ended else ""
        lines.append(f"{local:%m/%d/%Y},{local.hour + 1:02d},{g},1200,1100,900,{hsl},{'Y' if local.fold else 'N'}")
    return "\n".join(lines)


def make_store(tmp_path, posts, gen=None):
    store = RawStore(SOLAR.EMIL_ID, tmp_path)
    store.dir.mkdir(parents=True, exist_ok=True)
    for n, p in enumerate(posts):
        write_doc(store, 8000 + n, "PVGRHRLYAVGACTNP4737_csv", p, vintage_csv(p, **({"gen": gen(n)} if gen else {})))
    return store


def hourly(start, n):
    return [start + timedelta(hours=k) for k in range(n)]


def test_parse_and_columns(tmp_path):
    df = SOLAR.build_month(make_store(tmp_path, [datetime(2026, 6, 15, 10, 55)]), "2026-06")
    assert len(df) == 216 and df.interval_start_utc.is_unique
    assert {"system_wide_gen", "stppf_system_wide", "pvgrpp_system_wide", "cop_hsl_system_wide"} <= set(df.columns)
    past, future = df[df.hours_ahead <= 0], df[df.hours_ahead > 0]
    assert past.system_wide_gen.notna().all() and future.system_wide_gen.isna().all()
    assert len(past) == 48


def test_checks_pass_and_flag(tmp_path):
    df = SOLAR.build_month(make_store(tmp_path, hourly(datetime(2026, 6, 15, 0, 55), 4)), "2026-06")
    checks = SOLAR.check_structure(df) + [SOLAR.check_values(df)] + SOLAR.check_actuals(df, start_date=date(2026, 6, 13))
    assert [c["status"] for c in checks] == ["PASS"] * 5, checks
    gappy = df[df.published_at != df.published_at.unique()[1]]          # one posting missing: a 2 h gap
    assert SOLAR.check_structure(gappy)[1]["status"] == "FLAG"


def test_actuals_take_latest_posting(tmp_path):
    # Two postings an hour apart that disagree about the same past hour: the later one wins
    posts = [datetime(2026, 6, 15, 10, 55), datetime(2026, 6, 15, 11, 55)]
    df = SOLAR.build_month(make_store(tmp_path, posts, gen=lambda n: (lambda t: 100.0 * (n + 1))), "2026-06")
    a = SOLAR.actuals(df)
    assert a.interval_start_utc.is_unique
    shared = a[a.n_postings == 2]
    assert len(shared) == 47 and (shared.gen_mw == 200.0).all()


def test_fall_back_day(tmp_path):
    df = SOLAR.build_month(make_store(tmp_path, [datetime(2026, 11, 2, 12, 55)]), "2026-11")
    nov1 = df[df.delivery_date == date(2026, 11, 1)]
    assert len(nov1) == 25 and nov1.dst_flag.sum() == 1 and nov1.interval_start_utc.is_unique


def test_wind_and_solar_are_configured():
    assert (WIND.EMIL_ID, WIND.DATASET) == ("NP4-732-CD", "wind_forecast")
    assert (SOLAR.EMIL_ID, SOLAR.DATASET) == ("NP4-737-CD", "solar_forecast")


def test_missing_actual_fails_unless_known(tmp_path):
    from ercot_data.wind_solar import RenewableReport
    df = SOLAR.build_month(make_store(tmp_path, [datetime(2026, 6, 15, 10, 55)]), "2026-06")
    hole = df[df.system_wide_gen.notna()].interval_start_utc.iloc[10]
    df.loc[df.interval_start_utc == hole, "system_wide_gen"] = None
    assert [c["status"] for c in SOLAR.check_actuals(df, start_date=date(2026, 6, 13))] == ["FAIL"]
    known = RenewableReport("X", "x", "/x", "x", known_actual_gaps=[str(hole.tz_localize(None))])
    assert [c["status"] for c in known.check_actuals(df, start_date=date(2026, 6, 13))] == ["PASS", "FLAG"]


def test_solar_spring_forward_label_is_fixed():
    from ercot_data.wind_solar import fix_spring_forward_label
    meta = pd.DataFrame({"delivery_date": [date(2026, 3, 8)] * 3 + [date(2026, 3, 9)],
                         "delivery_hour": [1, 3, 4, 3]})
    assert fix_spring_forward_label(meta).delivery_hour.tolist() == [1, 2, 4, 3]   # only on the DST day
    wind_style = pd.DataFrame({"delivery_date": [date(2026, 3, 8)] * 3, "delivery_hour": [1, 2, 4]})
    assert fix_spring_forward_label(wind_style).delivery_hour.tolist() == [1, 2, 4]


def test_old_column_names_are_renamed(tmp_path):
    """Files from 2017-2021 call actual output ACTUAL_*; they get the current GEN names, and a
    column added later (SYSTEM_WIDE_HSL) is simply empty in the older months."""
    old = ("DELIVERY_DATE,HOUR_ENDING,ACTUAL_SYSTEM_WIDE,COP_HSL_SYSTEM_WIDE,STPPF_SYSTEM_WIDE,PVGRPP_SYSTEM_WIDE,DSTFlag\n"
           "07/15/2019,14:00,2100.5,2300,2200,1900,N\n")
    new = ("DELIVERY_DATE,HOUR_ENDING,SYSTEM_WIDE_GEN,COP_HSL_SYSTEM_WIDE,STPPF_SYSTEM_WIDE,PVGRPP_SYSTEM_WIDE,SYSTEM_WIDE_HSL,DSTFlag\n"
           "07/15/2026,14:00,21000.5,23000,22000,19000,23500,N\n")
    entry = lambda n, t: {"docId": n, "published_at_utc": t}
    a = SOLAR.parse_file(old, entry(1, "2019-07-15T18:00:00+00:00"))
    assert "system_wide_gen" in a and "actual_system_wide" not in a and a.system_wide_gen.iloc[0] == 2100.5
    from ercot_data import dataset
    for month, text, e in [("2019-07", old, entry(1, "2019-07-15T18:00:00+00:00")),
                           ("2026-07", new, entry(2, "2026-07-15T18:00:00+00:00"))]:
        dataset.write_month(SOLAR.clean([SOLAR.parse_file(text, e)]), SOLAR.DATASET, month, tmp_path)
    df = SOLAR.load(tmp_path)
    assert list(df.system_wide_gen) == [2100.5, 21000.5]
    assert pd.isna(df.system_wide_hsl.iloc[0]) and df.system_wide_hsl.iloc[1] == 23500


def test_impossible_dst_rows_are_dropped():
    """2017 wind/solar files posted the week before 2017-11-05 end with hour 01 of that day twice,
    the second copy flagged Y: that copy is dropped, the real repeated hour (02, Y) is kept."""
    text = ("DELIVERY_DATE,HOUR_ENDING,ACTUAL_SYSTEM_WIDE,COP_HSL_SYSTEM_WIDE,STWPF_SYSTEM_WIDE,WGRPP_SYSTEM_WIDE,DSTFlag\n"
            "11/04/2017,24,,9900,10800,9200,N\n"
            "11/05/2017,01,,9927.8,10896.1,9278.7,N\n"
            "11/05/2017,01,,9900,10619.6,9002.4,Y\n")
    df = WIND.parse_file(text, {"docId": 1, "published_at_utc": "2017-10-29T07:31:00+00:00"})
    assert len(df) == 2 and not df.dst_flag.any()
    WIND.clean([df])                                  # converts to UTC without raising
    ok = ("DELIVERY_DATE,HOUR_ENDING,ACTUAL_SYSTEM_WIDE,COP_HSL_SYSTEM_WIDE,STWPF_SYSTEM_WIDE,WGRPP_SYSTEM_WIDE,DSTFlag\n"
          "11/05/2017,02,5,9900,10800,9200,N\n11/05/2017,02,6,9900,10800,9200,Y\n")
    assert list(WIND.parse_file(ok, {"docId": 2, "published_at_utc": "2017-11-05T09:31:00+00:00"}).dst_flag) == [False, True]


def test_missing_actual_on_clock_change_day_is_flagged_not_failed(tmp_path):
    """ERCOT often leaves the actual blank next to a clock change (e.g. hour ending 01 on fall-back
    days 2017-2025): reported as a FLAG, while a missing hour on an ordinary day still FAILs."""
    df = SOLAR.build_month(make_store(tmp_path, [datetime(2026, 11, 2, 10, 55)]), "2026-11")
    he01 = pd.Timestamp("2026-11-01 05:00", tz="UTC")              # 00:00-01:00 CDT on fall-back day
    df.loc[df.interval_start_utc == he01, "system_wide_gen"] = None
    checks = SOLAR.check_actuals(df, start_date=date(2026, 10, 31))
    assert [c["status"] for c in checks] == ["PASS", "FLAG"] and "clock-change" in checks[1]["check"]
    ordinary = pd.Timestamp("2026-10-31 20:00", tz="UTC")              # inside the 48 h window
    df.loc[df.interval_start_utc == ordinary, "system_wide_gen"] = None
    assert SOLAR.check_actuals(df, start_date=date(2026, 10, 31))[0]["status"] == "FAIL"


def test_postings_with_repeated_hours_are_dropped():
    """Some 2022 solar postings list every hour 4 times with different values: the whole posting
    is dropped, other postings are kept."""
    head = "DELIVERY_DATE,HOUR_ENDING,ACTUAL_SYSTEM_WIDE,COP_HSL_SYSTEM_WIDE,STPPF_SYSTEM_WIDE,PVGRPP_SYSTEM_WIDE,DSTFlag\n"
    bad = head + "".join(f"06/28/2022,16,{v},341.3,415,319.6,N\n" for v in (58.59, 695.89, 2172.93, 2743.02))
    good = head + "06/28/2022,16,5670.4,7000,7200,5800,N\n06/28/2022,17,5500.1,7000,7100,5700,N\n"
    frames = [SOLAR.parse_file(bad, {"docId": 1, "published_at_utc": "2022-06-30T20:55:00+00:00"}),
              SOLAR.parse_file(good, {"docId": 2, "published_at_utc": "2022-07-01T22:55:00+00:00"})]
    df = SOLAR.clean(frames)
    assert list(df.doc_id.unique()) == [2] and len(df) == 2
