"""What every dataset shares: monthly Parquet partitions, loading through DuckDB, time columns,
and the steps of a run (download new raw files -> rebuild affected months -> validate -> report).

A dataset module (rt_prices.py, da_prices.py, ...) provides:
    EMIL_ID, DATASET                  the ERCOT report and our table name
    BATCH_SIZE (optional)             documents per bulk download (default 1000)
    LEAD_DAYS (optional)              start the backfill this many days before 2025-12-05 (default 0)
    build_month(store, month, manifest) -> DataFrame   the cleaned rows of one partition
    months_touched(records, store)    partitions that newly downloaded files can change
    report(df, client, run_info)      the data-quality report (see validate.py)
    CHECK_ON_DISK (optional)          True: report(None, client, run_info, data_dir) checks the
                                      Parquet files directly instead of a loaded DataFrame
"""

from datetime import date, datetime
from pathlib import Path

import pandas as pd

from .archive import DATA_DIR, START_DATE, RawStore, sync_window
from .timeutil import CPT, interval_bounds


# ---------------------------------------------------------------------- months
def month_start(m):
    return date(int(m[:4]), int(m[5:7]), 1)


def next_month(d):
    return date(d.year + d.month // 12, d.month % 12 + 1, 1)


def all_months(today=None):
    """Every month from the dataset start (2025-12) to the current one."""
    today = today or datetime.now(CPT).date()
    out, d = [], START_DATE.replace(day=1)
    while d <= today:
        out.append(d.strftime("%Y-%m"))
        d = next_month(d)
    return out


# ---------------------------------------------------------------------- time columns
def add_interval_times(df, minutes, date_col="delivery_date", hour_col="delivery_hour",
                       interval_col=None, dst_col="dst_flag"):
    """Add interval_start_utc / interval_end_utc (exact, UTC) and interval_start_cpt /
    interval_end_cpt (local wall clock) from ERCOT's date, hour-ending, [interval] and DST fields.
    Each distinct (date, hour, interval, dst) is converted once, so millions of rows stay fast."""
    keys = [date_col, hour_col] + ([interval_col] if interval_col else []) + [dst_col]
    uniq = df[keys].drop_duplicates()
    starts = [interval_bounds(r[0], r[1], r[2] if interval_col else None, minutes=minutes, dst_flag=r[-1])[0]
              for r in uniq.itertuples(index=False)]
    uniq = uniq.assign(interval_start_utc=pd.to_datetime(starts, utc=True))
    df = df.merge(uniq, on=keys, how="left")
    df["interval_end_utc"] = df.interval_start_utc + pd.Timedelta(minutes=minutes)
    df["interval_start_cpt"] = df.interval_start_utc.dt.tz_convert(CPT).dt.tz_localize(None)
    df["interval_end_cpt"] = df.interval_end_utc.dt.tz_convert(CPT).dt.tz_localize(None)
    return df


def cpt_month(ts_utc):
    """YYYY-MM of a UTC timestamp series, in local Central time."""
    return ts_utc.dt.tz_convert(CPT).dt.strftime("%Y-%m")


# ---------------------------------------------------------------------- partitions
def dataset_dir(dataset, data_dir=None):
    return Path(data_dir or DATA_DIR) / "clean" / f"dataset={dataset}"


def partition_path(dataset, month, data_dir=None):
    return dataset_dir(dataset, data_dir) / f"month={month}" / "data.parquet"


def write_month(df, dataset, month, data_dir=None):
    path = partition_path(dataset, month, data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    df.to_parquet(tmp, index=False)
    tmp.replace(path)                        # atomic: readers never see half a file
    return path


def parquet_glob(dataset, data_dir=None):
    return str(dataset_dir(dataset, data_dir) / "*" / "*.parquet")


def duck(src):
    """A DuckDB connection with a view `t` over a DataFrame or a Parquet glob (times in UTC).
    Partitions are matched by column name, so a column ERCOT added later is NULL in older months."""
    import duckdb
    con = duckdb.connect()
    con.execute("SET TimeZone = 'UTC'")
    if isinstance(src, pd.DataFrame):
        con.register("t", src)
    else:
        con.execute(f"create view t as select * from read_parquet('{src}', hive_partitioning = true, union_by_name = true)")
    return con


def load(dataset, data_dir=None, where=None, order_by="interval_start_utc"):
    """A cleaned table as a DataFrame, read with DuckDB. `where` is an optional SQL filter,
    e.g. "model = 'X'" or "month >= '2026-06'" (month is the partition)."""
    import duckdb
    pattern = dataset_dir(dataset, data_dir) / "*" / "*.parquet"
    con = duckdb.connect()
    con.execute("SET TimeZone = 'UTC'")      # otherwise DuckDB shows tz-aware columns in the machine's zone
    sql = f"select * exclude (dataset, month) from read_parquet('{pattern}', hive_partitioning=true, union_by_name=true)"
    if where:
        sql += f" where {where}"
    df = con.sql(sql + (f" order by {order_by}" if order_by else "")).df()
    for c in df.columns:
        if isinstance(df[c].dtype, pd.DatetimeTZDtype):
            df[c] = df[c].dt.tz_convert("UTC")
    if "delivery_date" in df:
        df["delivery_date"] = pd.to_datetime(df.delivery_date).dt.date
    return df


def has_data(dataset, data_dir=None):
    return any(dataset_dir(dataset, data_dir).glob("month=*/data.parquet"))


# ---------------------------------------------------------------------- a run
def run(module, mode, client=None, data_dir=None, do_spot_check=True, log=print):
    """backfill / update / rebuild one dataset, then validate it and write the report."""
    from . import validate
    store = RawStore(module.EMIL_ID, data_dir)
    new = []
    if mode in ("backfill", "update"):
        from .client import ErcotClient
        client = client or ErcotClient()
        window = sync_window(mode, store, lead_days=getattr(module, "LEAD_DAYS", 0))
        new = store.sync(client, *window, batch_size=getattr(module, "BATCH_SIZE", 1000), log=log)
        months = all_months() if mode == "backfill" else sorted(module.months_touched(new, store))
    elif mode == "rebuild":
        months = all_months()
    else:
        raise ValueError(f"unknown mode {mode!r}")

    manifest = store.manifest()
    for m in months:
        df = module.build_month(store, m, manifest)
        if not df.empty:
            log(f"{module.DATASET} {m}: {len(df):,} rows -> {write_month(df, module.DATASET, m, data_dir)}")

    run_info = {"mode": mode, "new_documents": len(new), "months_rebuilt": months}
    spot_client = client if do_spot_check else None
    if getattr(module, "CHECK_ON_DISK", False):      # too big to load: the module checks the Parquet files itself
        report = module.report(None, spot_client, run_info, data_dir)
    else:
        report = module.report(load(module.DATASET, data_dir), spot_client, run_info)
    log(f"data-quality report: {validate.write_report(report, module.DATASET, data_dir)}")
    return report
