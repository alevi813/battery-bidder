"""Validation checks and the data-quality report written after every run.

Each check returns a dict {"check", "status", "detail"} where status is
  PASS  fine
  FAIL  the data is wrong (missing/duplicate intervals, impossible publication times...)
  FLAG  worth a look but not necessarily wrong (e.g. a price outside the usual bounds)
A run is "ok" when no check FAILs.
"""

import json
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

from .archive import DATA_DIR, START_DATE
from .timeutil import UTC, expected_intervals, local_day_bounds_utc

# RT prices have an administrative floor of -$251/MWh (Protocols §6.6.1). The cap is the HCAP,
# which I understand to be $5,000/MWh (UNVERIFIED, see RESEARCH.md §4). Settlement prices can
# legitimately exceed the cap (LMP + reliability adder), so these bounds FLAG, not FAIL.
PRICE_FLOOR, PRICE_CAP = -251.0, 5000.0


def _result(name, ok, detail, fail_status="FAIL"):
    return {"check": name, "status": "PASS" if ok else fail_status, "detail": detail}


def check_unique(df, keys, name="no duplicate intervals"):
    dups = df[df.duplicated(keys, keep=False)]
    return _result(name, dups.empty, f"{len(dups)} duplicated rows" +
                   (f", e.g. {dups[keys].head(3).to_dict('records')}" if len(dups) else ""))


def check_complete(df, minutes, start_date=START_DATE, known_gaps=()):
    """No missing intervals between the first expected interval and the latest one we have,
    and every complete local day has 96 (92 / 100 on DST days) 15-minute intervals.
    known_gaps: interval starts (UTC) that the source never published; reported, not failed."""
    out = []
    first, _ = local_day_bounds_utc(start_date)
    last = df.interval_start_utc.max()
    expected = pd.date_range(first, last, freq=f"{minutes}min", tz=UTC)
    missing = expected.difference(pd.DatetimeIndex(df.interval_start_utc))
    known = pd.DatetimeIndex([pd.Timestamp(t, tz=UTC) for t in known_gaps])
    unexpected, known_missing = missing.difference(known), missing.intersection(known)
    out.append(_result("no missing intervals", unexpected.empty,
                       f"{len(expected)} expected from {first:%Y-%m-%d %H:%M}Z to {last:%Y-%m-%d %H:%M}Z, "
                       f"{len(unexpected)} missing" + (f": {[str(t) for t in unexpected[:5]]}" if len(unexpected) else "")))
    if len(known_missing):
        out.append(_result("known source gaps (never published by ERCOT)", False,
                           f"{len(known_missing)} intervals: {[str(t) for t in known_missing]}", fail_status="FLAG"))

    counts = df.groupby("delivery_date").size()
    full_days = counts.index[counts.index < counts.index.max()]       # the last day may be partial
    known_days = {t.tz_convert("America/Chicago").date() for t in known_missing}
    expected_n = {d: expected_intervals(d, minutes) - sum(1 for t in known_missing if
                  (t.tz_convert("America/Chicago").date() == d)) for d in full_days}
    bad = {str(d): (int(counts[d]), expected_n[d]) for d in full_days if counts[d] != expected_n[d]}
    dst = {str(d): int(counts[d]) for d in full_days if expected_intervals(d, minutes) != 24 * 60 // minutes}
    n_day = 24 * 60 // minutes
    out.append(_result(f"intervals per day ({n_day}, or {n_day - 60 // minutes}/{n_day + 60 // minutes} on DST days)", not bad,
                       f"{len(full_days)} complete days checked; DST days: {dst}" +
                       (f"; days with known gaps: {sorted(str(d) for d in known_days)}" if known_days else "") +
                       (f"; wrong counts (got, expected): {bad}" if bad else "")))
    return out


def check_price_bounds(df, lo=PRICE_FLOOR, hi=PRICE_CAP, col="price"):
    out_of = df[(df[col] < lo) | (df[col] > hi)]
    detail = f"{len(out_of)} rows outside [{lo:,.0f}, {hi:,.0f}] $/MWh; range {df[col].min():,.2f} to {df[col].max():,.2f}"
    if len(out_of):
        detail += f"; e.g. {out_of[['interval_start_cpt', col]].head(5).astype(str).to_dict('records')}"
    return _result("prices within usual bounds", out_of.empty, detail, fail_status="FLAG")


def check_publication(df, max_lag=timedelta(hours=1)):
    """published_at must not precede the end of the interval; long delays are flagged."""
    lag = df.published_at - df.interval_end_utc
    early = df[lag < pd.Timedelta(0)]
    late = df[lag > max_lag]
    return [
        _result("published after interval end", early.empty,
                f"{len(early)} rows published before their interval ended" +
                (f", e.g. {early[['interval_end_utc', 'published_at', 'source_file']].head(3).astype(str).to_dict('records')}" if len(early) else "")),
        _result(f"publication lag <= {max_lag}", late.empty,
                f"lag median {lag.median()}, max {lag.max()}; {len(late)} rows later than {max_lag}",
                fail_status="FLAG"),
    ]


def check_vintage_gaps(published_at, max_gap=timedelta(hours=1, minutes=30)):
    """Forecasts are posted hourly: list gaps between consecutive postings longer than max_gap.
    A FLAG, not a FAIL: a missing posting leaves no hole in the target hours (the next covers them)."""
    t = pd.Series(sorted(pd.to_datetime(pd.Series(published_at).unique(), utc=True)))
    gaps = t.diff()
    missing = gaps[gaps > max_gap]
    return _result("hourly vintages", missing.empty,
                   f"{len(t)} vintages; {len(missing)} gaps longer than {max_gap}" +
                   (f", e.g. {[f'{t[i] - gaps[i]} -> {t[i]}' for i in missing.index[:5]]}" if len(missing) else ""),
                   fail_status="FLAG")


def check_repostings(df, col="n_postings"):
    reposted = int((df[col] > 1).sum())
    return _result("re-posted intervals (corrections)", reposted == 0,
                   f"{reposted} intervals had more than one posting (latest kept)", fail_status="FLAG")


def check_spot(spot_checks):
    bad = [s for s in spot_checks if not s["ok"]]
    return _result("spot checks vs API query endpoint", not bad, f"{len(spot_checks) - len(bad)}/{len(spot_checks)} match")


def build_report(dataset, df, checks, run_info=None, spot_checks=None, time_col="interval_start_cpt"):
    """Assemble a report. A run is ok when no check FAILs."""
    if spot_checks is not None:
        checks = checks + [check_spot(spot_checks)]
    return {
        "dataset": dataset,
        "generated_at_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "run": run_info or {},
        "rows": len(df),
        "first": str(df[time_col].min()) if len(df) else None,
        "last": str(df[time_col].max()) if len(df) else None,
        "time_col": time_col,
        "checks": checks,
        "spot_checks": spot_checks,
        "ok": all(c["status"] != "FAIL" for c in checks),
    }


def to_markdown(report):
    lines = [f"# Data-quality report: {report['dataset']}", "",
             f"Generated {report['generated_at_utc']}. Run: `{json.dumps(report['run'])}`", "",
             f"{report['rows']:,} rows; `{report['time_col']}` from {report['first']} to {report['last']}. "
             f"**Overall: {'OK' if report['ok'] else 'FAILED'}**", "",
             "| Check | Status | Detail |", "|---|---|---|"]
    lines += [f"| {c['check']} | {c['status']} | {c['detail']} |" for c in report["checks"]]
    if report.get("spot_checks"):
        lines += ["", "## Spot checks", "", "| Interval | Ours | API query endpoint | Match |", "|---|---|---|---|"]
        lines += [f"| {s['interval']} | {s['ours']} | {s['api']} | {'yes' if s['ok'] else 'NO'} |"
                  for s in report["spot_checks"]]
    return "\n".join(lines) + "\n"


def write_report(report, dataset, data_dir=None):
    d = Path(data_dir or DATA_DIR) / "reports" / dataset
    d.mkdir(parents=True, exist_ok=True)
    stamp = report["generated_at_utc"].replace(":", "").replace("+0000", "Z")
    md = to_markdown(report)
    (d / f"{stamp}.md").write_text(md)
    (d / f"{stamp}.json").write_text(json.dumps(report, indent=1, default=str))
    (d / "latest.md").write_text(md)
    return d / f"{stamp}.md"
