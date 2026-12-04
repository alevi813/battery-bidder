"""Turning ERCOT's local "interval-ending" times into exact timestamps.

ERCOT's time convention (read this before touching any timestamp code)
----------------------------------------------------------------------
* ERCOT reports times in Central Prevailing Time (CPT): US Central time with daylight
  saving, i.e. the IANA zone America/Chicago.
* Times are INTERVAL-ENDING. "Hour Ending 1" (HE01) is 00:00-01:00. HE24 is 23:00-24:00,
  which ends at midnight of the *next* day. A 15-minute price for DeliveryHour 14,
  DeliveryInterval 3 covers 13:30-13:45.
* Spring forward (e.g. 2026-03-08): clocks jump from 02:00 to 03:00, so the 02:00-03:00
  hour does not exist. ERCOT skips HE03: the day has 23 hours (92 fifteen-minute intervals).
* Fall back (e.g. 2026-11-01): 01:00-02:00 happens twice. ERCOT reports HE02 twice and
  marks the second (standard-time) occurrence with DSTFlag = "Y". The day has 25 hours
  (100 intervals).
  -> VERIFY on the first real 2026-11-01 file: that "Y" marks the second occurrence is
     ERCOT's documented convention as I understand it, not yet checked on data here.

How we store time
-----------------
Every row gets interval_start_utc and interval_end_utc (exact, unambiguous, tz-aware UTC),
plus interval_end_local (the same instant in America/Chicago, for readability and for
grouping by local day/hour). The raw ERCOT fields (delivery date, hour ending, interval,
DST flag) are kept too, so any conversion can be re-checked.

How we convert
--------------
Work from the interval START in local wall-clock time, attach the time zone, then add the
interval length in UTC. Starting from the start avoids the awkward end labels (an
interval "ending 02:00" on spring-forward day ends at a wall time that never existed).
On fall-back day the start of a HE02 interval (01:xx) is ambiguous; the DST flag picks
the occurrence: "N" = first (still daylight time), "Y" = second (standard time).
"""

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

CPT = ZoneInfo("America/Chicago")
UTC = timezone.utc


def _parse_hour(hour_ending):
    """Accept 14, "14", "14:00" or "24:00" and return an int 1..24."""
    if isinstance(hour_ending, str):
        hour_ending = hour_ending.strip().split(":")[0]
    h = int(hour_ending)
    if not 1 <= h <= 24:
        raise ValueError(f"hour ending out of range: {hour_ending!r}")
    return h


def _is_repeated(dst_flag):
    if dst_flag is None:
        return False
    if isinstance(dst_flag, bool):
        return dst_flag
    return str(dst_flag).strip().upper() in ("Y", "TRUE", "1")


def interval_bounds(delivery_date, hour_ending, interval=None, minutes=60, dst_flag=None):
    """Return (start_utc, end_utc) for one ERCOT interval.

    delivery_date: date or "YYYY-MM-DD" / "MM/DD/YYYY"
    hour_ending:   1..24 (int or "HH:00")
    interval:      1..4 for 15-minute data (None for hourly data)
    minutes:       interval length, 60 or 15
    dst_flag:      ERCOT DSTFlag ("Y" marks the repeated hour on fall-back day)
    """
    d = parse_date(delivery_date)
    h = _parse_hour(hour_ending)
    offset = timedelta(hours=h - 1)
    if interval is not None:
        if not 1 <= int(interval) <= 60 // minutes:
            raise ValueError(f"interval out of range: {interval!r}")
        offset += timedelta(minutes=minutes * (int(interval) - 1))
    start_wall = datetime.combine(d, time()) + offset
    start_local = start_wall.replace(tzinfo=CPT, fold=1 if _is_repeated(dst_flag) else 0)

    # A start inside the spring-forward gap does not exist. zoneinfo would quietly shift it,
    # so check the round trip and refuse instead.
    round_trip = start_local.astimezone(UTC).astimezone(CPT).replace(tzinfo=None)
    if round_trip != start_wall:
        raise ValueError(f"non-existent local time (spring-forward gap): {start_wall} HE{h}")
    # A "Y" flag outside the repeated hour would be meaningless: refuse it too.
    if _is_repeated(dst_flag) and start_local.utcoffset() == start_local.replace(fold=0).utcoffset():
        raise ValueError(f"DSTFlag=Y on a non-repeated hour: {start_wall}")

    start_utc = start_local.astimezone(UTC)
    return start_utc, start_utc + timedelta(minutes=minutes)


def parse_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    s = str(value).strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    raise ValueError(f"unrecognised date: {value!r}")


def local_day_bounds_utc(day):
    """UTC instants of local midnight at the start and end of a CPT calendar day."""
    d = parse_date(day)
    start = datetime.combine(d, time(), tzinfo=CPT).astimezone(UTC)
    end = datetime.combine(d + timedelta(days=1), time(), tzinfo=CPT).astimezone(UTC)
    return start, end


def expected_intervals(day, minutes):
    """Number of intervals in a local day: 96/92/100 for 15-min, 24/23/25 for hourly."""
    start, end = local_day_bounds_utc(day)
    return int((end - start) / timedelta(minutes=minutes))
