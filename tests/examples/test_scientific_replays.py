"""Regression checks for calibration holdouts and RINEX carrier continuity."""

import pytest
from examples.gnss_reflectometry.gauge_replay import compare
from examples.ionosphere_tec import tec_scale_per_metre
from examples.ionosphere_tec.storm import _window

from um982py.geodesy import wavelength
from um982py.gnss import F_L1, F_L2


def test_gauge_interpolation_keeps_calibration_and_validation_disjoint() -> None:
    gauge = [(0.0, 0.0), (10.0, 1.0), (20.0, 2.0), (30.0, 3.0), (40.0, 4.0)]
    heights = [(0.0, -5.0), (10.0, -4.0), (15.0, 300.0), (20.0, -2.0), (25.0, -1.5)]
    result = compare(heights, gauge, start=0, split=20, end=41)
    assert result["offset_added_to_negated_reflector_height_m"] == 5
    assert result["held_out_rms_m"] == pytest.approx(1)
    assert result["held_out_matches"] == 2
    assert result["unmatched"] == 1


def test_storm_replay_uses_only_complete_windows_after_loss_of_lock() -> None:
    times = [float(i * 30) for i in range(21)]
    phase = [float(i % 2) for i in range(21)]
    zeros = [0.0] * 21
    loss = zeros.copy()
    loss[10] = 1
    report = _window(times, [("G02", zeros, phase, loss, zeros)], 0, 630, 30)
    expected = 2 * wavelength(F_L2) * tec_scale_per_metre(F_L1, F_L2)
    assert report["complete_windows"] == 1
    assert report["satellites"] == 1
    assert report["median_roti_tecu_per_min"] == pytest.approx(expected)
    assert report["p90_roti_tecu_per_min"] == pytest.approx(expected)
