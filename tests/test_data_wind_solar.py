"""Checks on the REAL wind and solar tables. Skipped when they haven't been built."""

import pytest

from ercot_data import dataset
from ercot_data.wind_solar import SOLAR, WIND


@pytest.mark.parametrize("report", [WIND, SOLAR], ids=["wind", "solar"])
def test_structure_and_actuals(report):
    if not dataset.has_data(report.DATASET):
        pytest.skip(f"no {report.label} data built yet")
    checks = report.check_structure(None) + [report.check_values(None)] + report.check_actuals(None)
    assert all(c["status"] != "FAIL" for c in checks), checks


def test_wind_spot_values():
    """From the API's query endpoint (np4-732-cd), 2026-12-08: posted 2026-12-03 10:55:13 CPT."""
    if not dataset.has_data(WIND.DATASET):
        pytest.skip("no wind data built yet")
    df = WIND.load(where="published_at = '2026-12-03 16:55:13+00' and interval_start_cpt = '2026-12-03 08:00'")
    row = df.iloc[0]
    assert row.system_wide_gen == pytest.approx(15997.79) and row.stwpf_system_wide == pytest.approx(17493.0)
    assert row.gen_lz_south_houston == pytest.approx(3695.16)
