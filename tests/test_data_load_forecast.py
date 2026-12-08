"""Checks on the REAL load forecast table. Skipped when it hasn't been built."""

import pandas as pd
import pytest

from ercot_data import dataset, load_forecast

pytestmark = pytest.mark.skipif(not dataset.has_data(load_forecast.DATASET), reason="no load forecast data built yet")


def test_structure():
    for c in load_forecast.check_vintages(None) + [load_forecast.check_unique(None), load_forecast.check_coverage(None)]:
        assert c["status"] != "FAIL", c


# From the API's query endpoint (np3-565-cd/lf_by_model_weather_zone), 2026-12-08:
# posted 2026-12-01 09:30 CPT, target 2026-12-02 HE18 (17:00-18:00 CPT)
KNOWN = {"X": (13522.9004, 54289.1603, True), "A3": (13567.4355, 55159.0733, False),
         "M": (13653.9756, 54186.3114, False)}


def test_spot_values():
    df = load_forecast.load(where="published_at = '2026-12-01 15:30:00+00' and interval_start_cpt = '2026-12-02 17:00'")
    assert len(df) == 8
    for model, (coast, total, in_use) in KNOWN.items():
        row = df[df.model == model].iloc[0]
        assert row.coast_mw == pytest.approx(coast) and row.system_total_mw == pytest.approx(total)
        assert row.in_use == in_use
        assert row.hours_ahead == pytest.approx(32.5)
