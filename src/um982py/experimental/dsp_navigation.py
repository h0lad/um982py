"""Navigation-message parameters retained in UM982 DSP RAM.

Besides the ephemerides (:mod:`~um982py.experimental.dsp_ephemeris`), DSP
RAM holds the UTC and ionosphere parameters of every constellation, the
Galileo-GPS time offset, the GLONASS time parameters and the GPS and GLONASS
almanacs. Together with the ephemerides they let a software receiver start
without waiting for the broadcast messages.

The UTC sets share one layout: A0, A1 (and A2 for BeiDou B-CNAV), the
reference week, the leap-second week, then one byte each for the reference
time, ΔtLS, ΔtLSF and the leap-second day, and a validity word. The
reference time byte keeps the broadcast units, which differ by message.
"""

from dataclasses import dataclass
from functools import partial
from math import isfinite, tau
from struct import unpack_from
from typing import TYPE_CHECKING

from um982py.experimental.boot_memory import window_bytes

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = [
    "DSP_NAVIGATION_MEMORY_WINDOWS",
    "DspBdgim",
    "DspGalileoGpsOffset",
    "DspGlonassAlmanac",
    "DspGlonassTime",
    "DspGpsAlmanac",
    "DspKlobuchar",
    "DspNavigationParameters",
    "DspNequick",
    "DspUtcParameters",
    "extract_dsp_navigation_parameters",
]

_GPS_UTC = 0x13D704A8
_GPS_KLOBUCHAR = 0x13D704C4
_BEIDOU_UTC = 0x13D4CD8C
_BEIDOU_KLOBUCHAR = 0x13D4CDA8
_BEIDOU3_UTC = 0x13D47490
_BDGIM = 0x13D474B4
_GALILEO_GPS_OFFSET = 0x13D133E0
_NEQUICK = 0x13D133FC
_GALILEO_UTC = 0x13D16478
_GLONASS_TIME = 0x13D5FCF0
_GPS_ALMANAC = (0x13D718D8, 32, 0x68)
_GLONASS_ALMANAC = (0x13D60C18, 24, 0x78)
_GLONASS_INCLINATION_RAD = 63 * tau / 360

DSP_NAVIGATION_MEMORY_WINDOWS = (
    ("gps_navigation", _GPS_UTC, 0x40),
    ("beidou_navigation", _BEIDOU_UTC, 0x40),
    ("beidou3_navigation", _BEIDOU3_UTC, 0x4C),
    ("galileo_navigation", _GALILEO_GPS_OFFSET, 0x34),
    ("galileo_utc", _GALILEO_UTC, 0x1C),
    ("glonass_time", _GLONASS_TIME, 0x28),
    ("gps_almanac", _GPS_ALMANAC[0], _GPS_ALMANAC[1] * _GPS_ALMANAC[2]),
    ("glonass_almanac", _GLONASS_ALMANAC[0], _GLONASS_ALMANAC[1] * _GLONASS_ALMANAC[2]),
)
"""Memory windows holding UTC, ionosphere, time-offset and almanac data."""


@dataclass(frozen=True, slots=True)
class DspUtcParameters:
    """UTC parameters of one navigation message.

    UTC = native time - (ΔtLS + A0 + A1·Δt + A2·Δt²), Δt measured from the
    reference time in the constellation's own time scale.
    """

    a0_s: float
    a1: float
    """Drift in seconds per second."""
    a2: float
    """Drift rate in seconds per second squared; zero outside BeiDou B-CNAV."""
    reference_week: int | None
    """WNt in the native week scale (GPS, GST or BDT); None for BeiDou D1/D2."""
    reference_time_s: int | None
    """tot in seconds of week; None for BeiDou D1/D2, which carry none."""
    leap_seconds: int
    """ΔtLS, the current leap-second count."""
    future_leap_seconds: int
    """ΔtLSF, the leap-second count after the announced change."""
    leap_week: int
    """WN_LSF, the week of the announced change, in the native week scale."""
    leap_day: int
    """DN, the day of week of the announced change."""


@dataclass(frozen=True, slots=True)
class DspKlobuchar:
    """Klobuchar ionosphere coefficients (GPS LNAV or BeiDou D1/D2)."""

    alpha: tuple[float, float, float, float]
    """alpha0..alpha3 in s, s/semicircle, s/semicircle², s/semicircle³."""
    beta: tuple[float, float, float, float]
    """beta0..beta3 in s, s/semicircle, s/semicircle², s/semicircle³."""
    source_prn: int
    """Satellite whose broadcast supplied the coefficients."""


@dataclass(frozen=True, slots=True)
class DspBdgim:
    """BeiDou global ionosphere model (BDGIM) coefficients 1..9 in TECU."""

    coefficients: tuple[float, ...]


@dataclass(frozen=True, slots=True)
class DspNequick:
    """Galileo NeQuick G effective-ionisation coefficients."""

    ai0: float
    """sfu."""
    ai1: float
    """sfu per degree of modified dip latitude."""
    ai2: float
    """sfu per squared degree of modified dip latitude."""
    storm_flags: tuple[bool, ...]
    """Ionospheric disturbance flags for regions 1..5."""


@dataclass(frozen=True, slots=True)
class DspGalileoGpsOffset:
    """Galileo-GPS time offset: GGTO = A0G + A1G·(t - t0G)."""

    a0g_s: float
    a1g: float
    """Drift in seconds per second."""
    reference_time_s: int
    """t0G in seconds of week."""
    reference_week: int
    """WN0G, the broadcast six-bit week number (GST week modulo 64)."""


@dataclass(frozen=True, slots=True)
class DspGlonassTime:
    """GLONASS time-scale parameters (the content of the GLOCLOCK log)."""

    satellite_type: int
    four_year_period: int
    """N4: four-year interval number since 1996."""
    day: int
    """NT: day number within the four-year interval."""
    tau_gps_s: float
    """Fractional offset of GLONASS time from GPS time."""
    tau_c_s: float
    """GLONASS time-scale correction to UTC(SU)."""
    b1_s: float
    """UT1 - UTC at the start of the day."""
    b2: float
    """UT1 - UTC daily rate in seconds per mean solar day."""
    kp: int
    """Leap-second notification."""


@dataclass(frozen=True, slots=True)
class DspGpsAlmanac:
    """One GPS almanac record. Angles are radians and rates radians per second."""

    satellite_id: int
    week: int
    """Full GPS week of the almanac reference time."""
    toa_s: int
    sqrt_a: float
    eccentricity: float
    inclination: float
    """Full inclination, not the offset from 0.3 semicircles."""
    ascending_node: float
    ascending_node_rate: float
    argument_of_perigee: float
    mean_anomaly: float
    af0: float
    af1: float


@dataclass(frozen=True, slots=True)
class DspGlonassAlmanac:
    """One GLONASS almanac record. Angles are radians."""

    slot: int
    frequency_channel: int
    ascending_node_time_s: float
    """tλ, time of the first ascending node passage of the day."""
    ascending_node_longitude: float
    """λ, PZ-90 longitude of that ascending node."""
    inclination: float
    """Full inclination, 63 degrees plus the broadcast correction."""
    eccentricity: float
    argument_of_perigee: float
    period_correction_s: float
    """ΔT, correction to the 43200 s mean draconic period."""
    period_rate: float
    """ΔT' in seconds per orbit."""
    clock_offset_s: float
    """τn, coarse satellite clock offset."""


@dataclass(frozen=True, slots=True)
class DspNavigationParameters:
    """Navigation-message parameters retained at capture time.

    A field is None, or a tuple empty, when its window was not captured or
    the receiver has not stored the parameter.
    """

    gps_utc: DspUtcParameters | None
    beidou_utc: DspUtcParameters | None
    """BeiDou D1/D2 UTC parameters."""
    beidou3_utc: DspUtcParameters | None
    """BeiDou B-CNAV UTC parameters."""
    galileo_utc: DspUtcParameters | None
    gps_klobuchar: DspKlobuchar | None
    beidou_klobuchar: DspKlobuchar | None
    bdgim: DspBdgim | None
    nequick: DspNequick | None
    galileo_gps_offset: DspGalileoGpsOffset | None
    glonass_time: DspGlonassTime | None
    gps_almanac: tuple[DspGpsAlmanac, ...]
    glonass_almanac: tuple[DspGlonassAlmanac, ...]


def _finite(*values: float) -> bool:
    return all(map(isfinite, values))


def _utc(raw: bytes, *, a2: bool, time_unit_s: int | None) -> DspUtcParameters | None:
    terms = 3 if a2 else 2
    if len(raw) < 8 * terms + 12:
        return None
    coefficients = unpack_from(f"<{terms}d", raw)
    week, leap_week, time, leap, future, day, valid = unpack_from(
        "<HHBbbBI", raw, 8 * terms
    )
    if valid != 1 or not _finite(*coefficients):
        return None
    return DspUtcParameters(
        a0_s=coefficients[0],
        a1=coefficients[1],
        a2=coefficients[2] if a2 else 0.0,
        reference_week=None if time_unit_s is None else week,
        reference_time_s=None if time_unit_s is None else time * time_unit_s,
        leap_seconds=leap,
        future_leap_seconds=future,
        leap_week=leap_week,
        leap_day=day,
    )


def _klobuchar(raw: bytes) -> DspKlobuchar | None:
    if len(raw) < 34 or raw[33] != 1:
        return None
    a0, a1, a2, a3, b0, b1, b2, b3 = unpack_from("<8f", raw)
    if not _finite(a0, a1, a2, a3, b0, b1, b2, b3):
        return None
    return DspKlobuchar((a0, a1, a2, a3), (b0, b1, b2, b3), raw[32])


def _bdgim(raw: bytes) -> DspBdgim | None:
    if len(raw) < 40 or unpack_from("<I", raw, 36)[0] != 1:
        return None
    coefficients = unpack_from("<9f", raw)
    return DspBdgim(coefficients) if _finite(*coefficients) else None


def _galileo_gps_offset(raw: bytes) -> DspGalileoGpsOffset | None:
    if len(raw) < 28:
        return None
    a0g, a1g, time, week, valid = unpack_from("<ddIII", raw)
    if valid != 1 or not _finite(a0g, a1g):
        return None
    return DspGalileoGpsOffset(a0g, a1g, time, week)


def _nequick(raw: bytes) -> DspNequick | None:
    if len(raw) < 24 or unpack_from("<I", raw, 20)[0] != 1:
        return None
    ai0, ai1, ai2 = unpack_from("<3f", raw)
    if not _finite(ai0, ai1, ai2):
        return None
    return DspNequick(ai0, ai1, ai2, tuple(bool(flag) for flag in raw[12:17]))


def _glonass_time(raw: bytes) -> DspGlonassTime | None:
    if len(raw) < 0x28:
        return None
    kind, period, day, tau_gps, tau_c, b1, b2, kp = unpack_from("<BBHddddH", raw)
    if not 0 < period < 32 or not 0 < day <= 1461 or not _finite(tau_gps, tau_c):
        return None
    return DspGlonassTime(kind, period, day, tau_gps, tau_c, b1, b2, kp)


def _gps_almanac(raw: bytes) -> tuple[DspGpsAlmanac, ...]:
    _, count, stride = _GPS_ALMANAC
    result = []
    for index in range(min(count, len(raw) // stride)):
        rec = raw[index * stride : (index + 1) * stride]
        if rec[0] != 1 or rec[1] != index + 1:
            continue
        (week,) = unpack_from("<H", rec, 0x06)
        mean, ecc, sqrt_a, node, inclination, perigee, node_rate, af0, af1 = (
            unpack_from("<9d", rec, 0x08)
        )
        (toa,) = unpack_from("<I", rec, 0x50)
        if not _finite(
            mean, ecc, sqrt_a, node, inclination, perigee, node_rate, af0, af1
        ):
            continue
        # Mean anomaly, node and node rate are kept in revolutions.
        result.append(
            DspGpsAlmanac(
                satellite_id=index + 1,
                week=week,
                toa_s=toa,
                sqrt_a=sqrt_a,
                eccentricity=ecc,
                inclination=inclination,
                ascending_node=node * tau,
                ascending_node_rate=node_rate * tau,
                argument_of_perigee=perigee,
                mean_anomaly=mean * tau,
                af0=af0,
                af1=af1,
            )
        )
    return tuple(result)


def _glonass_almanac(raw: bytes) -> tuple[DspGlonassAlmanac, ...]:
    _, count, stride = _GLONASS_ALMANAC
    result = []
    for index in range(min(count, len(raw) // stride)):
        rec = raw[index * stride : (index + 1) * stride]
        if rec[0] != 1:
            continue
        (channel,) = unpack_from("<b", rec, 1)
        node, inclination, ecc, perigee, period, rate = unpack_from("<6d", rec, 0x08)
        clock, node_time = unpack_from("<2d", rec, 0x60)
        if not _finite(node, inclination, ecc, perigee, period, rate, clock, node_time):
            continue
        result.append(
            DspGlonassAlmanac(
                slot=index + 1,
                frequency_channel=channel,
                ascending_node_time_s=node_time,
                ascending_node_longitude=node,
                inclination=inclination,
                eccentricity=ecc,
                argument_of_perigee=perigee,
                period_correction_s=period,
                period_rate=rate,
                clock_offset_s=clock,
            )
        )
    return tuple(result)


def extract_dsp_navigation_parameters(
    regions: Mapping[str, tuple[int, bytes]],
) -> DspNavigationParameters:
    """Decode navigation-message parameters from captured RAM windows.

    ``regions`` maps window names to base addresses and bytes, as read for
    :data:`DSP_NAVIGATION_MEMORY_WINDOWS`. Every window is optional.
    """
    read = partial(window_bytes, regions)
    gps_base, gps_count, gps_stride = _GPS_ALMANAC
    glonass_base, glonass_count, glonass_stride = _GLONASS_ALMANAC
    return DspNavigationParameters(
        gps_utc=_utc(read(_GPS_UTC, 0x1C), a2=False, time_unit_s=4096),
        beidou_utc=_utc(read(_BEIDOU_UTC, 0x1C), a2=False, time_unit_s=None),
        beidou3_utc=_utc(read(_BEIDOU3_UTC, 0x24), a2=True, time_unit_s=16),
        galileo_utc=_utc(read(_GALILEO_UTC, 0x1C), a2=False, time_unit_s=3600),
        gps_klobuchar=_klobuchar(read(_GPS_KLOBUCHAR, 34)),
        beidou_klobuchar=_klobuchar(read(_BEIDOU_KLOBUCHAR, 34)),
        bdgim=_bdgim(read(_BDGIM, 40)),
        nequick=_nequick(read(_NEQUICK, 24)),
        galileo_gps_offset=_galileo_gps_offset(read(_GALILEO_GPS_OFFSET, 28)),
        glonass_time=_glonass_time(read(_GLONASS_TIME, 0x28)),
        gps_almanac=_gps_almanac(read(gps_base, gps_count * gps_stride)),
        glonass_almanac=_glonass_almanac(
            read(glonass_base, glonass_count * glonass_stride)
        ),
    )
