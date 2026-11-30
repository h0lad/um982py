"""Check decoding of navigation-message parameters retained in DSP RAM."""

import math
from dataclasses import fields
from struct import pack_into

import pytest

from um982py.experimental import (
    DSP_NAVIGATION_MEMORY_WINDOWS,
    extract_dsp_navigation_parameters,
    window_bytes,
)

WINDOWS = {name: (base, size) for name, base, size in DSP_NAVIGATION_MEMORY_WINDOWS}


def _regions() -> dict[str, tuple[int, bytearray]]:
    return {name: (base, bytearray(size)) for name, (base, size) in WINDOWS.items()}


def _utc(
    window: bytearray, offset: int, terms: tuple[float, ...], *fields: int
) -> None:
    pack_into(f"<{len(terms)}d", window, offset, *terms)
    pack_into("<HHBbbBI", window, offset + 8 * len(terms), *fields, 1)


def _populated() -> dict[str, tuple[int, bytearray]]:
    regions = _regions()
    gps = regions["gps_navigation"][1]
    _utc(gps, 0, (0.0, -8.881784197001252e-16), 2447, 2441, 78, 18, 18, 7)
    pack_into(
        "<8f2B",
        gps,
        0x1C,
        1.5e-8,
        -1.5e-8,
        -6e-8,
        1.2e-7,
        1.2e5,
        -2.3e5,
        -6.6e4,
        8.5e5,
        18,
        1,
    )
    beidou = regions["beidou_navigation"][1]
    _utc(beidou, 0, (0.0, 0.0), 0, 1085, 0, 4, 4, 6)
    pack_into("<8f2B", beidou, 0x1C, *range(1, 9), 24, 1)
    beidou3 = regions["beidou3_navigation"][1]
    _utc(beidou3, 0, (-2.3e-10, -2.7e-15, 0.0), 1091, 573, 208, 4, 4, 6)
    pack_into(
        "<9fI",
        beidou3,
        0x24,
        19.75,
        -3.5,
        7.625,
        4.375,
        -7.25,
        0.375,
        -0.5,
        1.875,
        0.375,
        1,
    )
    galileo = regions["galileo_navigation"][1]
    pack_into("<ddIII", galileo, 0, 4.2e-9, 1.9e-14, 86400, 15, 1)
    pack_into("<3f5B", galileo, 0x1C, 91.75, -0.1015625, -0.0037, 0, 1, 0, 0, 0)
    pack_into("<I", galileo, 0x30, 1)
    _utc(regions["galileo_utc"][1], 0, (1.86e-9, -8.9e-16), 1423, 1417, 24, 18, 18, 7)
    pack_into(
        "<BBHddddHH",
        regions["glonass_time"][1],
        0,
        1,
        8,
        1065,
        1.1e-8,
        -9.3e-10,
        -0.09,
        -0.0017,
        0,
        3,
    )
    almanac = regions["gps_almanac"][1]
    pack_into(
        "<BBxxxxH9dI",
        almanac,
        0,
        1,
        1,
        2447,
        -0.25,
        0.0023,
        5153.68,
        0.125,
        0.9556,
        0.151,
        -1.3e-9,
        1.2e-4,
        -7.3e-12,
        319488,
    )
    glonass = regions["glonass_almanac"][1]
    pack_into(
        "<Bb6x6d", glonass, 0x78, 1, -4, 0.18, 1.1416, 0.0024, -1.66, -2656.1, 0.00085
    )
    pack_into("<2d", glonass, 0x78 + 0x60, 7.6e-6, 7933.03125)
    return regions


def test_every_parameter_set_is_decoded() -> None:
    nav = extract_dsp_navigation_parameters(_populated())
    assert nav.gps_utc is not None
    assert (nav.gps_utc.reference_week, nav.gps_utc.reference_time_s) == (2447, 319488)
    assert (nav.gps_utc.leap_seconds, nav.gps_utc.future_leap_seconds) == (18, 18)
    assert (nav.gps_utc.leap_week, nav.gps_utc.leap_day) == (2441, 7)
    assert nav.gps_utc.a1 == -8.881784197001252e-16
    assert nav.beidou_utc is not None
    assert (nav.beidou_utc.reference_week, nav.beidou_utc.reference_time_s) == (
        None,
        None,
    )
    assert nav.beidou_utc.leap_seconds == 4
    assert nav.beidou3_utc is not None
    assert nav.beidou3_utc.reference_time_s == 208 * 16
    assert nav.beidou3_utc.a0_s == -2.3e-10
    assert nav.galileo_utc is not None
    assert nav.galileo_utc.reference_time_s == 24 * 3600
    assert nav.gps_klobuchar is not None
    assert nav.gps_klobuchar.source_prn == 18
    assert nav.gps_klobuchar.beta[0] == pytest.approx(1.2e5)
    assert nav.beidou_klobuchar is not None
    assert nav.beidou_klobuchar.alpha == (1.0, 2.0, 3.0, 4.0)
    assert nav.beidou_klobuchar.source_prn == 24
    assert nav.bdgim is not None
    assert nav.bdgim.coefficients[0] == 19.75
    assert len(nav.bdgim.coefficients) == 9
    assert nav.nequick is not None
    assert nav.nequick.ai0 == 91.75
    assert nav.nequick.storm_flags == (False, True, False, False, False)
    assert nav.galileo_gps_offset is not None
    assert (
        nav.galileo_gps_offset.reference_week,
        nav.galileo_gps_offset.reference_time_s,
    ) == (15, 86400)
    assert nav.glonass_time is not None
    assert (nav.glonass_time.four_year_period, nav.glonass_time.day) == (8, 1065)
    assert nav.glonass_time.tau_c_s == -9.3e-10
    assert nav.glonass_time.kp == 0


def test_almanacs_are_converted_to_radians() -> None:
    nav = extract_dsp_navigation_parameters(_populated())
    (gps,) = nav.gps_almanac
    assert (gps.satellite_id, gps.week, gps.toa_s) == (1, 2447, 319488)
    assert gps.mean_anomaly == -0.25 * math.tau
    assert gps.ascending_node == 0.125 * math.tau
    assert gps.ascending_node_rate == -1.3e-9 * math.tau
    assert (gps.inclination, gps.argument_of_perigee) == (0.9556, 0.151)
    assert gps.sqrt_a == 5153.68
    (glonass,) = nav.glonass_almanac
    assert (glonass.slot, glonass.frequency_channel) == (2, -4)
    assert glonass.inclination == 1.1416
    assert glonass.period_correction_s == -2656.1
    assert (glonass.clock_offset_s, glonass.ascending_node_time_s) == (
        7.6e-6,
        7933.03125,
    )


def test_unset_or_missing_parameters_are_absent() -> None:
    regions = _populated()
    gps = regions["gps_navigation"][1]
    pack_into("<I", gps, 0x18, 0)
    gps[0x1C + 33] = 0
    del regions["galileo_utc"]
    nav = extract_dsp_navigation_parameters(regions)
    assert nav.gps_utc is None
    assert nav.gps_klobuchar is None
    assert nav.galileo_utc is None
    empty = extract_dsp_navigation_parameters({})
    assert all(getattr(empty, field.name) in (None, ()) for field in fields(empty))


def test_window_bytes_reads_from_any_covering_window() -> None:
    regions = {"a": (0x1000, b"\x00\x01\x02\x03"), "b": (0x2000, b"\x10\x11")}
    assert window_bytes(regions, 0x1001, 2) == b"\x01\x02"
    assert window_bytes(regions, 0x2000, 2) == b"\x10\x11"
    assert window_bytes(regions, 0x1003, 2) == b""
    assert window_bytes(regions, 0x3000, 1) == b""
