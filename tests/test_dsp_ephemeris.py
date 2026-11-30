"""Check extraction of broadcast ephemerides retained in DSP RAM."""

import math
from pathlib import Path
from struct import pack_into

import pytest

from um982py.experimental import (
    DspCnavEphemeris,
    DspGalileoEphemeris,
    DspGlonassEphemeris,
    extract_dsp_ephemerides,
    extract_dsp_glonass_propagation,
)


def test_kepler_ephemeris_fields() -> None:
    data = bytearray(0xC0)
    pack_into("<H", data, 0x02, 2446)
    pack_into("<I", data, 0x08, 158400)
    pack_into("<H", data, 0xB8, 187)
    pack_into("<d", data, 0x10, math.sqrt(26_560_032.0))
    for offset, value in zip(
        range(0x18, 0x88, 8),
        (
            4e-9,
            0.1,
            0.01,
            0.2,
            1e-7,
            2e-7,
            100.0,
            -3.0,
            3e-8,
            -4e-8,
            1.0,
            5e-10,
            0.5,
            -7e-9,
        ),
        strict=True,
    ):
        pack_into("<d", data, offset, value)
    pack_into("<I", data, 0x90, 158400)
    for offset, value in ((0x98, 1e-5), (0xA0, 2e-12), (0xA8, 0.0), (0xB0, 3e-9)):
        pack_into("<d", data, offset, value)

    entries = extract_dsp_ephemerides({"gps_ephemeris": bytes(data)})
    assert len(entries) == 1
    entry = entries[0]
    assert entry.constellation == "GPS"
    assert entry.satellite_id == 1
    assert entry.toe_s == 158400
    assert entry.sqrt_a == math.sqrt(26_560_032.0)
    assert entry.mean_anomaly == 0.1
    assert entry.ascending_node_rate == -7e-9
    assert entry.af0 == 1e-5
    assert entry.group_delay_s == 3e-9
    assert entry.week_native == 2446
    assert entry.gps_week == 2446
    assert entry.iodc == 187
    assert entry.iode == 187


def test_galileo_keeps_both_clock_sets() -> None:
    data = bytearray(0xF0)
    pack_into("<H", data, 0x02, 1422)
    data[0x04] = 13
    pack_into("<I", data, 0x10, 152400)
    pack_into("<d", data, 0x18, 5440.5)
    pack_into("<I", data, 0x98, 152400)
    pack_into("<I", data, 0xB8, 151800)
    for offset, value in (
        (0xA0, 0.001),
        (0xA8, 1e-11),
        (0xB0, 0.0),
        (0xC0, 0.002),
        (0xC8, 2e-11),
        (0xD0, 0.0),
        (0xD8, 3e-9),
        (0xE0, 4e-9),
    ):
        pack_into("<d", data, offset, value)

    entries = extract_dsp_ephemerides({"galileo_ephemeris": bytes(data)})
    assert len(entries) == 1
    entry = entries[0]
    assert isinstance(entry, DspGalileoEphemeris)
    assert entry.inav_toc_s == 152400
    assert entry.inav_af0 == 0.001
    assert entry.fnav_toc_s == 151800
    assert entry.fnav_af0 == 0.002
    assert (entry.e1e5a_bgd_s, entry.e1e5b_bgd_s) == (3e-9, 4e-9)
    assert entry.week_native == 1422
    assert entry.gps_week == 2446
    assert entry.iodnav == 13


def test_beidou_issue_fields() -> None:
    data = bytearray(0xC0)
    pack_into("<H", data, 0x02, 1090)
    pack_into("<I", data, 0x08, 158400)
    pack_into("<d", data, 0x10, math.sqrt(42_159_016.0))
    data[0x06] = 1
    data[0x07] = 1

    entries = extract_dsp_ephemerides({"beidou_ephemeris": bytes(data)})
    assert len(entries) == 1
    entry = entries[0]
    assert entry.constellation == "BEIDOU"
    assert entry.week_native == 1090
    assert entry.gps_week == 2446
    assert (entry.aode, entry.aode_2) == (1, 1)


def test_glonass_state_vector() -> None:
    data = bytearray(0x78)
    for offset in range(0x08, 0x68, 8):
        pack_into("<d", data, offset, 0.0)
    for offset, value in (
        (0x20, 20_000_000.0),
        (0x28, 10_000_000.0),
        (0x30, 10_000_000.0),
    ):
        pack_into("<d", data, offset, value)
    data[0x02] = 9
    data[0x04] = 5
    pack_into("<I", data, 0x68, 81900)
    pack_into("<H", data, 0x70, 1058)

    entries = extract_dsp_ephemerides({"glonass_ephemeris": bytes(data)})
    assert len(entries) == 1
    entry = entries[0]
    assert isinstance(entry, DspGlonassEphemeris)
    assert entry.satellite_id == 38
    assert entry.e_time_sod_s == 81900
    assert (entry.x, entry.y, entry.z) == (20_000_000.0, 10_000_000.0, 10_000_000.0)
    assert entry.nt == 1058
    assert entry.ft == 5
    assert entry.flags == 9


def test_glonass_propagation_record() -> None:
    data = bytearray(0x40)
    pack_into("<I", data, 0, 900)
    for offset, value in zip(
        range(0x08, 0x40, 8),
        (825.0, 20_000_000.0, 10_000_000.0, 10_000_000.0, 1.0, 2.0, 3.0),
        strict=True,
    ):
        pack_into("<d", data, offset, value)

    (record,) = extract_dsp_glonass_propagation({"glonass_propagation": bytes(data)})
    assert record.index == 0
    assert record.reference_time_sod_s == 900
    assert record.propagation_time_sod_s == 825.0
    assert record.position_inertial_m == (20_000_000.0, 10_000_000.0, 10_000_000.0)
    assert record.velocity_inertial_mps == (1.0, 2.0, 3.0)
    # Back-propagated by 75 s: the inertial frame leads PZ-90 by -omega * 75 s.
    angle = -75.0 * 7.292115e-5
    x = math.cos(angle) * 20_000_000.0 + math.sin(angle) * 10_000_000.0
    y = -math.sin(angle) * 20_000_000.0 + math.cos(angle) * 10_000_000.0
    assert record.position_ecef_m == pytest.approx((x, y, 10_000_000.0), abs=1e-6)


def test_live_glonass_state_matches_broadcast_pz90_after_rotation() -> None:
    # DSP RAM of R4.10Build25164, 2026-11-24. Index 6 is R07, reference
    # 81900 s GLOT, propagated 410 s. The reference is RK4 integration of the
    # IGS BRDC record (toc 19:45 UTC) to the same time; before the rotation
    # into PZ-90 the stored state was 195 km away.
    fixture = Path(__file__).parent / "fixtures" / "crosscheck"
    raw = (fixture / "dsp-glonass-propagation.ram").read_bytes()
    records = extract_dsp_glonass_propagation({"glonass_propagation": raw})
    record = next(item for item in records if item.index == 6)
    reference = (-11768555.855, -889725.341, 22646710.218)
    assert math.dist(record.position_ecef_m, reference) < 10.0
    assert record.position_inertial_m is not None
    assert math.dist(record.position_inertial_m, reference) > 100_000.0


def test_missing_tables_return_no_ephemerides() -> None:
    assert extract_dsp_ephemerides({}) == ()


def test_beidou3_cnav_ephemeris_fields() -> None:
    table = bytearray(0x100 * 14)
    record = memoryview(table)[0x100 * 13 :]
    pack_into("<BBHBBB", record, 0, 1, 174, 1091, 0, 6, 3)
    pack_into("<HH", record, 0x08, 7, 7)
    pack_into("<I", record, 0x10, 126000)
    pack_into("<3d", record, 0x18, -2.2e-4, 7.5e-12, 0.0)
    record[0x30:0x34] = bytes((0, 30, 7, 7))
    pack_into("<I", record, 0x34, 422)
    pack_into("<3d", record, 0x38, 3.5e-8, 8.6e-8, -2.4e-9)
    pack_into("<I", record, 0x60, 126000)
    orbit = (236.4, -0.004, 3.9e-9, 2.9e-14, 3.11, 2.4e-5, -0.32, -0.19, 0.98)
    orbit += (-7.1e-9, 1.2e-10, 1e-8, -2e-8, 10.0, 200.0, 3e-6, -4e-6)
    pack_into("<17d", record, 0x68, *orbit)

    entries = extract_dsp_ephemerides({"beidou3_ephemeris": bytes(table)})
    assert len(entries) == 1
    entry = entries[0]
    assert isinstance(entry, DspCnavEphemeris)
    assert entry.satellite_id == 14
    assert (entry.week_native, entry.gps_week) == (1091, 2447)
    assert (entry.health, entry.sismai, entry.satellite_type) == (0, 6, 3)
    assert (entry.iode, entry.iodc, entry.toe_s, entry.toc_s) == (7, 7, 126000, 126000)
    assert entry.top_s == 422 * 300
    assert entry.semi_major_axis_m == 27_906_100.0 + 236.4
    assert entry.mean_anomaly == 3.11
    assert entry.inclination == 0.98
    assert entry.cuc == -4e-6
    assert (entry.af0, entry.af1) == (-2.2e-4, 7.5e-12)
    assert (entry.tgd_b1cp_s, entry.tgd_b2ap_s, entry.isc_b2ad_s) == (
        3.5e-8,
        8.6e-8,
        -2.4e-9,
    )
    assert entry.sisa == (0, 30, 7, 7)


def test_beidou3_cnav_record_needs_its_own_satellite_number() -> None:
    table = bytearray(0x100)
    pack_into("<BBH", table, 0, 1, 170, 1091)
    pack_into("<I", table, 0x60, 126000)
    assert extract_dsp_ephemerides({"beidou3_ephemeris": bytes(table)}) == ()
