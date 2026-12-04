"""Offline tests of dataset 1 (RT prices): parse, clean, monthly build and validation,
on synthetic NP6-905-CD files laid out exactly like the real ones (see RESEARCH.md §0)."""

import io
import json
import zipfile
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import pytest

from ercot_data import rt_prices, validate
from ercot_data.archive import RawStore, month_chunks, published_at_utc
from ercot_data.timeutil import CPT, local_day_bounds_utc

UTC = timezone.utc
HEADER = "DeliveryDate,DeliveryHour,DeliveryInterval,SettlementPointName,SettlementPointType,SettlementPointPrice,DSTFlag"


def intervals(day):
    """ERCOT's (hour, interval, dst_flag, end_utc) for every 15-min interval of a local day."""
    start, end = local_day_bounds_utc(day)
    t = start
    while t < end:
        local = t.astimezone(CPT)
        yield local.hour + 1, local.minute // 15 + 1, local.fold == 1, t + timedelta(minutes=15)
        t += timedelta(minutes=15)


def make_store(tmp_path, days, price=lambda n: 20.0 + n, extra=()):
    """Write one archive document per interval, as ERCOT does, and a manifest."""
    store = RawStore("NP6-905-CD", tmp_path)
    store.dir.mkdir(parents=True)
    doc_id = 1000
    for day in days:
        for n, (h, i, flag, end_utc) in enumerate(intervals(day)):
            doc_id += 1
            posted = (end_utc + timedelta(minutes=2)).astimezone(CPT)
            label = end_utc.astimezone(CPT)
            name = f"SPPHLZNP6905_{label:%Y%m%d_%H%M}{'_xhr' if label.fold else ''}_csv"
            d = date.fromisoformat(day)
            csv_text = "\n".join([HEADER,
                f"{d:%m/%d/%Y},{h},{i},AAA_RN,RN,1.0,{'Y' if flag else 'N'}",
                f"{d:%m/%d/%Y},{h},{i},HB_HOUSTON,HU,{price(n)},{'Y' if flag else 'N'}",
                f"{d:%m/%d/%Y},{h},{i},HB_HUBAVG,SH,2.0,{'Y' if flag else 'N'}"])
            write_doc(store, doc_id, name, posted.replace(tzinfo=None), csv_text)
    for doc_id, name, posted, csv_text in extra:
        write_doc(store, doc_id, name, posted, csv_text)
    return store


def write_doc(store, doc_id, name, posted_local, csv_text):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(name.replace("_csv", ".csv"), csv_text)
    entry = {"docId": doc_id, "friendlyName": name, "postDatetime": posted_local.strftime("%Y-%m-%dT%H:%M:%S.000")}
    store._save(entry, buf.getvalue())


def test_published_at_uses_xhr_suffix_on_fall_back():
    first = published_at_utc("2026-11-01T01:17:02.000", "SPPHLZNP6905_20261101_0115_csv")
    second = published_at_utc("2026-11-01T01:17:02.000", "SPPHLZNP6905_20261101_0115_xhr_csv")
    assert first == datetime(2026, 11, 1, 6, 17, 2, tzinfo=UTC)      # CDT, UTC-5
    assert second == datetime(2026, 11, 1, 7, 17, 2, tzinfo=UTC)     # CST, UTC-6


def test_parse_keeps_only_hb_houston():
    entry = {"docId": 1, "friendlyName": "x", "published_at_utc": "2026-12-03T04:17:01+00:00"}
    rows = rt_prices.parse_file("\n".join([HEADER, "12/03/2026,23,1,HB_HOUSTON,HU,26.5,N",
                                           "12/03/2026,23,1,HB_HOUSTON2_RN,RN,9,N"]), entry)
    assert len(rows) == 1
    assert rows[0]["price"] == 26.5 and rows[0]["delivery_date"] == date(2026, 12, 3)
    assert rows[0]["dst_flag"] is False


@pytest.mark.parametrize("day,n", [("2026-11-01", 100), ("2026-03-08", 92), ("2026-06-15", 96)])
def test_build_month_dst_days(tmp_path, day, n):
    d = date.fromisoformat(day)
    store = make_store(tmp_path, [day, (d + timedelta(days=1)).isoformat()])
    df = rt_prices.build_month(store, day[:7])
    one_day = df[df.delivery_date == d]
    assert len(one_day) == n
    assert one_day.interval_start_utc.is_unique and one_day.interval_start_utc.is_monotonic_increasing
    assert (one_day.interval_start_utc.diff().dropna() == pd.Timedelta(minutes=15)).all()
    assert (df.published_at > df.interval_end_utc).all()
    assert (df.settlement_point == "HB_HOUSTON").all()

    checks = validate.check_complete(df, 15, start_date=d)
    assert all(c["status"] == "PASS" for c in checks), checks


def test_fall_back_repeated_hour_times(tmp_path):
    store = make_store(tmp_path, ["2026-11-01"])
    df = rt_prices.build_month(store, "2026-11").set_index(["delivery_hour", "delivery_interval", "dst_flag"])
    first, second = df.loc[(2, 1, False)], df.loc[(2, 1, True)]
    # 01:00-01:15 happens twice: first in CDT (06:00Z), then in CST (07:00Z)
    assert first.interval_start_utc == pd.Timestamp("2026-11-01 06:00", tz="UTC")
    assert second.interval_start_utc == pd.Timestamp("2026-11-01 07:00", tz="UTC")
    assert first.interval_start_cpt == second.interval_start_cpt == pd.Timestamp("2026-11-01 01:00")
    assert second.source_file.endswith("_xhr_csv")
    assert second.published_at == pd.Timestamp("2026-11-01 07:17", tz="UTC")


def test_reposting_keeps_latest(tmp_path):
    correction = (99999, "SPPHLZNP6905_20260615_0015_csv", datetime(2026, 6, 15, 9, 0),
                  "\n".join([HEADER, "06/15/2026,1,1,HB_HOUSTON,HU,99.0,N"]))
    store = make_store(tmp_path, ["2026-06-15"], extra=[correction])
    df = rt_prices.build_month(store, "2026-06")
    row = df[(df.delivery_hour == 1) & (df.delivery_interval == 1)].iloc[0]
    assert len(df) == 96 and row.price == 99.0 and row.n_postings == 2 and row.doc_id == 99999


def test_month_boundary(tmp_path):
    # HE24 interval 4 of Nov 30 is posted on Dec 1 but belongs to November
    store = make_store(tmp_path, ["2026-11-30", "2026-12-01"])
    nov, dec = rt_prices.build_month(store, "2026-11"), rt_prices.build_month(store, "2026-12")
    assert len(nov) == 96 and len(dec) == 96
    assert nov.delivery_date.max() == date(2026, 11, 30)


def test_write_and_load_roundtrip(tmp_path):
    store = make_store(tmp_path, ["2026-11-01"])
    rt_prices.write_month(rt_prices.build_month(store, "2026-11"), "2026-11", tmp_path)
    df = rt_prices.load(tmp_path)
    assert len(df) == 100 and str(df.interval_start_utc.dt.tz) == "UTC"


def test_validation_catches_problems(tmp_path):
    store = make_store(tmp_path, ["2026-06-15", "2026-06-16"], price=lambda n: 6000.0 if n == 5 else 20.0)
    df = rt_prices.build_month(store, "2026-06")
    gappy = df.drop(index=10)
    status = {c["check"]: c["status"] for c in validate.check_complete(gappy, 15, start_date=date(2026, 6, 15))}
    assert set(status.values()) == {"FAIL"}
    assert validate.check_unique(pd.concat([df, df.head(1)]), ["settlement_point", "interval_start_utc"])["status"] == "FAIL"
    assert validate.check_price_bounds(df)["status"] == "FLAG"
    early = df.assign(published_at=df.interval_start_utc)
    assert validate.check_publication(early)[0]["status"] == "FAIL"


def test_month_chunks():
    chunks = month_chunks(datetime(2025, 12, 5), datetime(2026, 2, 10, 12))
    assert [(a.isoformat(), b.isoformat()) for a, b in chunks] == [
        ("2025-12-05T00:00:00", "2025-12-31T23:59:59"),
        ("2026-01-01T00:00:00", "2026-01-31T23:59:59"),
        ("2026-02-01T00:00:00", "2026-02-10T12:00:00")]


def test_sync_is_idempotent(tmp_path):
    """sync downloads only documents not already in the manifest."""
    class FakeClient:
        def __init__(self):
            self.bulk_calls = []

        def get_json(self, path, params):
            return {"_meta": {"totalPages": 1}, "archives": [
                {"docId": 1, "friendlyName": "a_csv", "postDatetime": "2026-06-15T00:17:00.000"},
                {"docId": 2, "friendlyName": "b_csv", "postDatetime": "2026-06-15T00:32:00.000"}]}

        def download_bulk(self, emil, ids):
            self.bulk_calls.append(list(ids))
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as outer:
                for i in ids:
                    inner = io.BytesIO()
                    with zipfile.ZipFile(inner, "w") as z:
                        z.writestr("f.csv", HEADER)
                    outer.writestr(f"{i}.cdr.x.zip", inner.getvalue())
            return buf.getvalue()

    store, c = RawStore("NP6-905-CD", tmp_path), FakeClient()
    window = (datetime(2026, 6, 15), datetime(2026, 6, 15, 23))
    assert len(store.sync(c, *window, log=lambda *a: None)) == 2
    assert store.sync(c, *window, log=lambda *a: None) == []
    assert c.bulk_calls == [[1, 2]] and set(store.manifest()) == {1, 2}


def test_late_retry_file_lands_in_its_delivery_month(tmp_path):
    retry = (88888, "SPPHLZNP6905_retry_20260615_0030_csv", datetime(2026, 7, 2, 9, 0),
             "\n".join([HEADER, "06/15/2026,1,2,HB_HOUSTON,HU,77.0,N"]))
    store = make_store(tmp_path, ["2026-06-15"], extra=[retry])
    df = rt_prices.build_month(store, "2026-06")
    assert (df.price == 77.0).any()
    assert rt_prices.months_touched([{"friendlyName": retry[1], "postDatetime": "2026-07-02T09:00:00"}]) >= {"2026-06"}


def test_known_gaps_flag_instead_of_fail(tmp_path):
    store = make_store(tmp_path, ["2026-06-15", "2026-06-16"])
    df = rt_prices.build_month(store, "2026-06").drop(index=10)
    gap = str(rt_prices.build_month(store, "2026-06").interval_start_utc[10].tz_localize(None))
    checks = validate.check_complete(df, 15, start_date=date(2026, 6, 15), known_gaps=[gap])
    assert [c["status"] for c in checks] == ["PASS", "FLAG", "PASS"], checks
