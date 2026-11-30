"""Broadcast ephemerides retained in UM982 DSP RAM."""

from dataclasses import dataclass
from math import isfinite, sqrt
from struct import unpack_from
from typing import TYPE_CHECKING

from um982py.geodesy import rotate_z
from um982py.gnss import (
    BDT_GPS_WEEKS,
    DAY_SECONDS,
    EARTH_ROTATION_RATE_GLONASS,
    wrap,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = [
    "DSP_EPHEMERIS_MEMORY_WINDOWS",
    "DSP_GLONASS_PROPAGATION_WINDOW",
    "DspCnavEphemeris",
    "DspEphemeris",
    "DspGalileoEphemeris",
    "DspGlonassEphemeris",
    "DspGlonassPropagationRecord",
    "DspKeplerEphemeris",
    "earth_fixed_state",
    "extract_dsp_ephemerides",
    "extract_dsp_glonass_propagation",
]

_KEPLER_TABLES = (
    ("gps_ephemeris", 0x13D729E8, 42, 0xC0, "GPS"),
    ("beidou_ephemeris", 0x13D50510, 63, 0xC0, "BEIDOU"),
)
_GALILEO_TABLE = ("galileo_ephemeris", 0x13D13418, 36, 0xF0)
_GLONASS_TABLE = ("glonass_ephemeris", 0x13D61B18, 32, 0x78)
_BEIDOU3_TABLE = ("beidou3_ephemeris", 0x13D474E0, 63, 0x100)
_BEIDOU_SVID_BASE = 160
"""Receiver satellite numbering: BeiDou PRN n is SVID 160 + n."""
_BEIDOU3_REFERENCE_AXIS_M = {1: 42_162_200.0, 2: 42_162_200.0, 3: 27_906_100.0}
"""B-CNAV reference semi-major axis by satellite type: GEO, IGSO, MEO."""
DSP_GLONASS_PROPAGATION_WINDOW = ("glonass_propagation", 0x13D02600, 24 * 0x40)

DSP_EPHEMERIS_MEMORY_WINDOWS = (
    ("gps_ephemeris", 0x13D729E8, 42 * 0xC0),
    ("galileo_ephemeris", 0x13D13418, 36 * 0xF0),
    ("beidou_ephemeris", 0x13D50510, 63 * 0xC0),
    ("glonass_ephemeris", 0x13D61B18, 32 * 0x78),
    ("beidou3_ephemeris", 0x13D474E0, 63 * 0x100),
    DSP_GLONASS_PROPAGATION_WINDOW,
)
"""Memory windows holding the receiver's broadcast ephemeris copies."""


@dataclass(frozen=True, slots=True)
class DspGlonassPropagationRecord:
    """A GLONASS propagated state retained in DSP RAM."""

    index: int
    reference_time_sod_s: int
    """Ephemeris reference time in GLOT seconds of day."""
    propagation_time_sod_s: float
    """Time to which the state was propagated."""
    position_ecef_m: tuple[float, float, float]
    """Earth-fixed PZ-90 position at the propagation time."""
    velocity_ecef_mps: tuple[float, float, float]
    """Earth-fixed PZ-90 velocity at the propagation time."""
    position_inertial_m: tuple[float, float, float] | None = None
    """Stored state: the frame aligned with PZ-90 at the reference time."""
    velocity_inertial_mps: tuple[float, float, float] | None = None


def earth_fixed_state(
    position: tuple[float, float, float],
    velocity: tuple[float, float, float],
    elapsed_s: float,
) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """Rotate a state from the frame fixed at the reference time into PZ-90.

    DSP RAM keeps GLONASS states integrated in the inertial frame that
    coincides with PZ-90 at the ephemeris reference time. On 2026-11-24 the
    stored positions equalled IGS broadcast PZ-90 positions rotated by
    omega * (propagation - reference) about z, to a few metres.
    """
    omega = EARTH_ROTATION_RATE_GLONASS
    ex, ey, ez = rotate_z(*position, omega * elapsed_s)
    evx, evy, evz = rotate_z(*velocity, omega * elapsed_s)
    return (ex, ey, ez), (evx + omega * ey, evy - omega * ex, evz)


@dataclass(frozen=True, slots=True)
class DspKeplerEphemeris:
    """A GPS or BeiDou broadcast ephemeris in DSP RAM."""

    constellation: str
    satellite_id: int
    toe_s: int
    """Ephemeris reference time in native seconds of week."""
    sqrt_a: float
    """Square root of the semi-major axis."""
    delta_n: float
    mean_anomaly: float
    eccentricity: float
    argument_of_perigee: float
    cuc: float
    cus: float
    crc: float
    crs: float
    cic: float
    cis: float
    inclination: float
    idot: float
    ascending_node: float
    ascending_node_rate: float
    toc_s: int
    af0: float
    af1: float
    af2: float
    group_delay_s: float
    week_native: int | None = None
    """Week number in the constellation's native week scale."""
    iodc: int | None = None
    """GPS issue of data, clock."""
    aode: int | None = None
    """BeiDou issue of data, ephemeris."""
    aode_2: int | None = None
    """Second BeiDou issue-of-data field retained with the ephemeris."""

    @property
    def gps_week(self) -> int | None:
        """GPS week after applying the constellation's week offset."""
        if self.week_native is None:
            return None
        return self.week_native + (
            BDT_GPS_WEEKS if self.constellation == "BEIDOU" else 0
        )

    @property
    def iode(self) -> int | None:
        """Issue of data, ephemeris, derived from the GPS IODC."""
        if self.iodc is None:
            return None
        return self.iodc & 0xFF


@dataclass(frozen=True, slots=True)
class DspGalileoEphemeris:
    """A Galileo broadcast ephemeris with both F/NAV and I/NAV clocks."""

    satellite_id: int
    toe_s: int
    sqrt_a: float
    delta_n: float
    mean_anomaly: float
    eccentricity: float
    argument_of_perigee: float
    cuc: float
    cus: float
    crc: float
    crs: float
    cic: float
    cis: float
    inclination: float
    idot: float
    ascending_node: float
    ascending_node_rate: float
    fnav_toc_s: int
    fnav_af0: float
    fnav_af1: float
    fnav_af2: float
    inav_toc_s: int
    inav_af0: float
    inav_af1: float
    inav_af2: float
    e1e5a_bgd_s: float
    e1e5b_bgd_s: float
    week_native: int | None = None
    """Galileo week number in Galileo's native week scale."""
    iodnav: int | None = None
    """Galileo issue of data, navigation."""

    @property
    def gps_week(self) -> int | None:
        """GPS week after adding the Galileo epoch offset."""
        if self.week_native is None:
            return None
        return self.week_native + 1024


@dataclass(frozen=True, slots=True)
class DspGlonassEphemeris:
    """A GLONASS PZ-90 state vector in DSP RAM."""

    satellite_id: int
    """Receiver slot copied from the application's GLONASS slot numbering."""
    e_time_sod_s: int
    """Reference time in GLOT seconds of day."""
    x: float
    y: float
    z: float
    vx: float
    vy: float
    vz: float
    ax: float
    ay: float
    az: float
    tau_n: float
    delta_tau_n: float
    gamma: float
    nt: int
    ft: int | None = None
    """GLONASS ephemeris flag retained in byte 4."""
    flags: int | None = None
    """GLONASS ephemeris flags retained in byte 2."""


@dataclass(frozen=True, slots=True)
class DspCnavEphemeris:
    """A BeiDou-3 B-CNAV ephemeris (B1C and B2a) in DSP RAM.

    Orbit fields are in metres, seconds and radians, as in the BD3EPH log.
    """

    satellite_id: int
    week_native: int
    """BDT week."""
    health: int
    sismai: int
    satellite_type: int
    """1 GEO, 2 IGSO, 3 MEO."""
    iode: int
    iodc: int
    toe_s: int
    toc_s: int
    top_s: int
    """t_op, time of week of the data prediction (broadcast in units of 300 s).

    The record keeps the latest broadcast value. The BD3EPH log can report an
    earlier t_op for the same ephemeris issue.
    """
    delta_a_m: float
    """Semi-major axis minus the reference value for the satellite type."""
    a_dot_mps: float
    delta_n: float
    delta_n_dot: float
    mean_anomaly: float
    eccentricity: float
    argument_of_perigee: float
    ascending_node: float
    inclination: float
    ascending_node_rate: float
    idot: float
    cis: float
    cic: float
    crs: float
    crc: float
    cus: float
    cuc: float
    af0: float
    af1: float
    af2: float
    tgd_b1cp_s: float
    tgd_b2ap_s: float
    isc_b2ad_s: float
    sisa: tuple[int, ...]
    """SISAI_oe, SISAI_ocb, SISAI_oc1 and SISAI_oc2."""

    @property
    def semi_major_axis_m(self) -> float | None:
        """Semi-major axis at the reference time, when the type is known."""
        reference = _BEIDOU3_REFERENCE_AXIS_M.get(self.satellite_type)
        return None if reference is None else reference + self.delta_a_m

    @property
    def gps_week(self) -> int:
        return self.week_native + BDT_GPS_WEEKS


type DspEphemeris = (
    DspKeplerEphemeris | DspGalileoEphemeris | DspGlonassEphemeris | DspCnavEphemeris
)
"""Any broadcast ephemeris retained in DSP RAM."""


def _record(
    regions: Mapping[str, bytes], name: str, index: int, stride: int
) -> bytes | None:
    raw = regions.get(name)
    if raw is None:
        return None
    if len(raw) == 0 or len(raw) % stride:
        return None
    start = index * stride
    return raw[start : start + stride] if start + stride <= len(raw) else None


def _kepler(
    constellation: str, satellite_id: int, rec: bytes
) -> DspKeplerEphemeris | None:
    toe = unpack_from("<I", rec, 0x08)[0]
    sqrt_a = unpack_from("<d", rec, 0x10)[0]
    if toe == 0 or not isfinite(sqrt_a) or sqrt_a <= 0:
        return None
    values = [unpack_from("<d", rec, offset)[0] for offset in range(0x18, 0x88, 8)]
    if not all(map(isfinite, values)):
        return None
    (
        delta_n,
        mean_anomaly,
        eccentricity,
        argument_of_perigee,
        cuc,
        cus,
        crc,
        crs,
        cic,
        cis,
        inclination,
        idot,
        ascending_node,
        ascending_node_rate,
    ) = values
    clock = [unpack_from("<d", rec, offset)[0] for offset in (0x98, 0xA0, 0xA8, 0xB0)]
    if not all(map(isfinite, clock)):
        return None
    af0, af1, af2, group_delay = clock
    return DspKeplerEphemeris(
        constellation=constellation,
        satellite_id=satellite_id,
        toe_s=toe,
        sqrt_a=sqrt_a,
        delta_n=delta_n,
        mean_anomaly=mean_anomaly,
        eccentricity=eccentricity,
        argument_of_perigee=argument_of_perigee,
        cuc=cuc,
        cus=cus,
        crc=crc,
        crs=crs,
        cic=cic,
        cis=cis,
        inclination=inclination,
        idot=idot,
        ascending_node=ascending_node,
        ascending_node_rate=ascending_node_rate,
        toc_s=unpack_from("<I", rec, 0x90)[0],
        af0=af0,
        af1=af1,
        af2=af2,
        group_delay_s=group_delay,
        week_native=unpack_from("<H", rec, 0x02)[0],
        iodc=unpack_from("<H", rec, 0xB8)[0] if constellation == "GPS" else None,
        aode=rec[0x06] if constellation == "BEIDOU" else None,
        aode_2=rec[0x07] if constellation == "BEIDOU" else None,
    )


def _galileo(satellite_id: int, rec: bytes) -> DspGalileoEphemeris | None:
    toe = unpack_from("<I", rec, 0x10)[0]
    sqrt_a = unpack_from("<d", rec, 0x18)[0]
    if toe == 0 or not isfinite(sqrt_a) or sqrt_a <= 0:
        return None
    values = [unpack_from("<d", rec, offset)[0] for offset in range(0x20, 0x90, 8)]
    if not all(map(isfinite, values)):
        return None
    (
        delta_n,
        mean_anomaly,
        eccentricity,
        argument_of_perigee,
        cuc,
        cus,
        crc,
        crs,
        cic,
        cis,
        inclination,
        idot,
        ascending_node,
        ascending_node_rate,
    ) = values
    clock = [
        unpack_from("<d", rec, offset)[0]
        for offset in (0xA0, 0xA8, 0xB0, 0xC0, 0xC8, 0xD0, 0xD8, 0xE0)
    ]
    if not all(map(isfinite, clock)):
        return None
    return DspGalileoEphemeris(
        satellite_id=satellite_id,
        toe_s=toe,
        sqrt_a=sqrt_a,
        delta_n=delta_n,
        mean_anomaly=mean_anomaly,
        eccentricity=eccentricity,
        argument_of_perigee=argument_of_perigee,
        cuc=cuc,
        cus=cus,
        crc=crc,
        crs=crs,
        cic=cic,
        cis=cis,
        inclination=inclination,
        idot=idot,
        ascending_node=ascending_node,
        ascending_node_rate=ascending_node_rate,
        fnav_toc_s=unpack_from("<I", rec, 0xB8)[0],
        fnav_af0=clock[3],
        fnav_af1=clock[4],
        fnav_af2=clock[5],
        inav_toc_s=unpack_from("<I", rec, 0x98)[0],
        inav_af0=clock[0],
        inav_af1=clock[1],
        inav_af2=clock[2],
        e1e5a_bgd_s=clock[6],
        e1e5b_bgd_s=clock[7],
        week_native=unpack_from("<H", rec, 0x02)[0],
        iodnav=rec[0x04] & 0x1F,
    )


def _glonass(satellite_id: int, rec: bytes) -> DspGlonassEphemeris | None:
    e_time = unpack_from("<I", rec, 0x68)[0]
    values = [unpack_from("<d", rec, offset)[0] for offset in range(0x08, 0x68, 8)]
    if e_time == 0 or not all(map(isfinite, values)):
        return None
    gamma, tau_n, delta_tau_n, x, y, z, vx, vy, vz, ax, ay, az = values
    if not 20e6 <= sqrt(x * x + y * y + z * z) <= 50e6:
        return None
    return DspGlonassEphemeris(
        satellite_id=satellite_id,
        e_time_sod_s=e_time,
        x=x,
        y=y,
        z=z,
        vx=vx,
        vy=vy,
        vz=vz,
        ax=ax,
        ay=ay,
        az=az,
        tau_n=tau_n,
        delta_tau_n=delta_tau_n,
        gamma=gamma,
        nt=unpack_from("<H", rec, 0x70)[0],
        ft=rec[0x04] & 0x07,
        flags=rec[0x02] & 0x0F,
    )


def _cnav(satellite_id: int, rec: bytes) -> DspCnavEphemeris | None:
    if rec[0] != 1 or rec[1] != _BEIDOU_SVID_BASE + satellite_id:
        return None
    (toe,) = unpack_from("<I", rec, 0x60)
    orbit = unpack_from("<17d", rec, 0x68)
    clock = unpack_from("<3d", rec, 0x18)
    delays = unpack_from("<3d", rec, 0x38)
    if toe == 0 or not all(map(isfinite, (*orbit, *clock, *delays))):
        return None
    (
        delta_a,
        a_dot,
        delta_n,
        delta_n_dot,
        mean_anomaly,
        eccentricity,
        argument_of_perigee,
        ascending_node,
        inclination,
        ascending_node_rate,
        idot,
        cis,
        cic,
        crs,
        crc,
        cus,
        cuc,
    ) = orbit
    iode, iodc = unpack_from("<HH", rec, 0x08)
    return DspCnavEphemeris(
        satellite_id=satellite_id,
        week_native=unpack_from("<H", rec, 0x02)[0],
        health=rec[4],
        sismai=rec[5],
        satellite_type=rec[6],
        iode=iode,
        iodc=iodc,
        toe_s=toe,
        toc_s=unpack_from("<I", rec, 0x10)[0],
        top_s=unpack_from("<I", rec, 0x34)[0] * 300,
        delta_a_m=delta_a,
        a_dot_mps=a_dot,
        delta_n=delta_n,
        delta_n_dot=delta_n_dot,
        mean_anomaly=mean_anomaly,
        eccentricity=eccentricity,
        argument_of_perigee=argument_of_perigee,
        ascending_node=ascending_node,
        inclination=inclination,
        ascending_node_rate=ascending_node_rate,
        idot=idot,
        cis=cis,
        cic=cic,
        crs=crs,
        crc=crc,
        cus=cus,
        cuc=cuc,
        af0=clock[0],
        af1=clock[1],
        af2=clock[2],
        tgd_b1cp_s=delays[0],
        tgd_b2ap_s=delays[1],
        isc_b2ad_s=delays[2],
        sisa=tuple(rec[0x30:0x34]),
    )


def extract_dsp_glonass_propagation(
    regions: Mapping[str, bytes],
) -> tuple[DspGlonassPropagationRecord, ...]:
    """Decode GLONASS propagated states from captured DSP RAM.

    The reference time is the GLONASS ephemeris issue time converted to GLOT
    seconds of day.
    """
    raw = regions.get(DSP_GLONASS_PROPAGATION_WINDOW[0])
    if raw is None or len(raw) == 0 or len(raw) % 0x40:
        return ()
    result = []
    for index in range(min(len(raw) // 0x40, 24)):
        rec = raw[index * 0x40 : (index + 1) * 0x40]
        reference = unpack_from("<I", rec, 0x00)[0]
        values = [unpack_from("<d", rec, offset)[0] for offset in range(0x08, 0x40, 8)]
        if reference == 0 or not all(map(isfinite, values)):
            continue
        propagation_time, x, y, z, vx, vy, vz = values
        elapsed = wrap(propagation_time - reference, DAY_SECONDS)
        position, velocity = earth_fixed_state((x, y, z), (vx, vy, vz), elapsed)
        result.append(
            DspGlonassPropagationRecord(
                index=index,
                reference_time_sod_s=reference,
                propagation_time_sod_s=propagation_time,
                position_ecef_m=position,
                velocity_ecef_mps=velocity,
                position_inertial_m=(x, y, z),
                velocity_inertial_mps=(vx, vy, vz),
            )
        )
    return tuple(result)


def extract_dsp_ephemerides(
    regions: Mapping[str, bytes],
) -> tuple[DspEphemeris, ...]:
    """Decode the broadcast ephemerides retained in captured DSP windows.

    Kepler-element fields are in metres, seconds and radians. Galileo keeps
    both F/NAV and I/NAV clock sets. GLONASS state vectors are PZ-90 values and
    their reference time is GLOT seconds of day. BeiDou-3 B-CNAV entries
    come last.
    """
    result: list[DspEphemeris] = []
    for name, _, count, stride, constellation in _KEPLER_TABLES:
        for index in range(count):
            rec = _record(regions, name, index, stride)
            if rec is None:
                break
            entry = _kepler(constellation, index + 1, rec)
            if entry is not None:
                result.append(entry)
    name, _, count, stride = _GALILEO_TABLE
    for index in range(count):
        rec = _record(regions, name, index, stride)
        if rec is None:
            break
        galileo_entry = _galileo(index + 1, rec)
        if galileo_entry is not None:
            result.append(galileo_entry)
    name, _, count, stride = _GLONASS_TABLE
    for index in range(count):
        rec = _record(regions, name, index, stride)
        if rec is None:
            break
        glonass_entry = _glonass(index + 38, rec)
        if glonass_entry is not None:
            result.append(glonass_entry)
    name, _, count, stride = _BEIDOU3_TABLE
    for index in range(count):
        rec = _record(regions, name, index, stride)
        if rec is None:
            break
        cnav_entry = _cnav(index + 1, rec)
        if cnav_entry is not None:
            result.append(cnav_entry)
    return tuple(result)
