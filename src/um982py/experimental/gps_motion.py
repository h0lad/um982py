"""Experimental GPS broadcast orbit, Doppler velocity and phase displacement models."""

import math
from collections.abc import Sequence
from dataclasses import dataclass

from um982py.experimental.orbit import KeplerElements, orbit_state
from um982py.geodesy import rotate_z
from um982py.gnss import EARTH_ROTATION_RATE, SPEED_OF_LIGHT, WEEK_SECONDS
from um982py.measurement import RangeSample
from um982py.messages import Record
from um982py.stats import Vector, dot, finite, least_squares, norm, rms, subtract, unit


@dataclass(frozen=True, slots=True)
class RateMeasurement:
    """Range rate, satellite velocity and clock drift in metres per second."""

    prn: int
    line_of_sight: Vector
    satellite_velocity: Vector
    rate_mps: float
    satellite_clock_mps: float = 0.0
    sigma_mps: float = 1.0


@dataclass(frozen=True, slots=True)
class VelocitySolution:
    """ECEF velocity and receiver clock drift in metres per second."""

    velocity: Vector
    clock_mps: float
    residual_rms_mps: float
    satellites: int
    formal_3d_std_mps: float | None = None
    """3D standard deviation from the assumed measurement sigmas."""
    aposteriori_3d_std_mps: float | None = None
    """Formal deviation scaled by sqrt(chi-square / redundancy), or ``None`` at zero
    redundancy. It reflects the observed residual scatter instead of the
    assumed sigma."""

    @property
    def redundancy(self) -> int:
        """Measurements beyond the four unknowns."""
        return self.satellites - 4


def _variance_factor(
    residuals: Sequence[float], sigmas: Sequence[float]
) -> float | None:
    redundancy = len(residuals) - 4
    if redundancy <= 0:
        return None
    chi_square = math.fsum((r / s) ** 2 for r, s in zip(residuals, sigmas, strict=True))
    return math.sqrt(chi_square / redundancy)


def solve_velocity(
    measurements: Sequence[RateMeasurement],
    *,
    max_velocity_std_mps: float | None = None,
) -> VelocitySolution:
    """Solve range rate and optionally reject large formal velocity uncertainty."""
    if max_velocity_std_mps is not None and (
        not math.isfinite(max_velocity_std_mps) or max_velocity_std_mps <= 0
    ):
        raise ValueError("maximum formal velocity standard deviation must be positive")
    if len(measurements) < 4 or len({item.prn for item in measurements}) != len(
        measurements
    ):
        raise ValueError("at least four distinct GPS satellites are required")
    rows = []
    values = []
    for measurement in measurements:
        finite(*measurement.satellite_velocity, measurement.satellite_clock_mps)
        direction = unit(measurement.line_of_sight)
        rows.append([-component for component in direction] + [1.0])
        values.append(
            measurement.rate_mps
            - dot(direction, measurement.satellite_velocity)
            + measurement.satellite_clock_mps
        )
    solution = least_squares(
        rows, values, [item.sigma_mps for item in measurements], uncertainty=True
    )
    formal_3d_std = math.hypot(*solution.parameter_standard_deviations[:3])
    if max_velocity_std_mps is not None and formal_3d_std > max_velocity_std_mps:
        raise ValueError(
            f"formal 3D velocity standard deviation {formal_3d_std:.3g} m/s "
            f"exceeds {max_velocity_std_mps:g} m/s"
        )
    vx, vy, vz, clock = solution.parameters
    factor = _variance_factor(
        solution.residuals, [item.sigma_mps for item in measurements]
    )
    return VelocitySolution(
        (vx, vy, vz),
        clock,
        rms(solution.residuals),
        len(measurements),
        formal_3d_std,
        None if factor is None else formal_3d_std * factor,
    )


@dataclass(frozen=True, slots=True)
class PhaseDifference:
    """Carrier and stationary-observer geometric changes in metres."""

    prn: int
    line_of_sight: Vector
    phase_change_m: float
    geometric_change_m: float
    satellite_clock_change_m: float
    sigma_m: float = 0.01


@dataclass(frozen=True, slots=True)
class DisplacementSolution:
    """ECEF displacement and clock change over a continuous phase interval."""

    displacement_m: Vector
    velocity_mps: Vector
    clock_change_m: float
    residual_rms_m: float
    satellites: int

    @property
    def redundancy(self) -> int:
        """Measurements beyond the four unknowns. Zero means no residual check."""
        return self.satellites - 4


def solve_displacement(
    differences: Sequence[PhaseDifference], *, interval: float
) -> DisplacementSolution:
    """Solve first-order TDCP displacement after orbit and clock differencing."""
    finite(interval)
    if interval <= 0:
        raise ValueError("interval must be positive")
    if len(differences) < 4 or len({item.prn for item in differences}) != len(
        differences
    ):
        raise ValueError("at least four distinct GPS satellites are required")
    rows = []
    values = []
    for item in differences:
        rows.append([-value for value in unit(item.line_of_sight)] + [1.0])
        values.append(
            item.phase_change_m
            - item.geometric_change_m
            + item.satellite_clock_change_m
        )
    solution = least_squares(rows, values, [item.sigma_m for item in differences])
    dx, dy, dz, clock = solution.parameters
    return DisplacementSolution(
        (dx, dy, dz),
        (dx / interval, dy / interval, dz / interval),
        clock,
        rms(solution.residuals),
        len(differences),
    )


@dataclass(frozen=True, slots=True)
class OrbitPoint:
    """Satellite position rotated into the reception frame and clock in metres."""

    position: Vector
    clock_m: float


def choose_ephemeris(
    records: Sequence[Record], prn: int, epoch: float, *, max_age: float = 7200.0
) -> Record:
    """Choose a healthy GPS ephemeris by full week and bounded toe age."""
    choices = [
        record
        for record in records
        if record.integer("prn") == prn
        and record.integer("health") == 0
        and record.integer("iode1") == record.integer("iode2")
        and record.integer("iodc") & 255 == record.integer("iode1")
        and abs(epoch - (record.integer("week") * WEEK_SECONDS + record.real("toe")))
        <= max_age
    ]
    if not choices:
        raise ValueError(f"GPS {prn} has no healthy ephemeris within {max_age:g}s")
    return min(
        choices,
        key=lambda record: abs(
            epoch - (record.integer("week") * WEEK_SECONDS + record.real("toe"))
        ),
    )


def satellite_point(record: Record, epoch: float, code_m: float) -> OrbitPoint:
    """Apply transmit-time, satellite-clock and Earth-rotation corrections."""
    elements = KeplerElements.from_record(record)
    toe = record.integer("week") * WEEK_SECONDS + elements.toe
    return satellite_point_from_elements(elements, toe, epoch, code_m)


def satellite_point_from_elements(
    elements: KeplerElements, toe: float, epoch: float, code_m: float
) -> OrbitPoint:
    """Like :func:`satellite_point`, for elements with an absolute GPST ``toe``."""
    finite(epoch, code_m)
    if code_m <= 0:
        raise ValueError("pseudorange must be positive")
    travel = code_m / SPEED_OF_LIGHT
    time = epoch - toe - travel
    state = orbit_state(elements, time)
    state = orbit_state(elements, time - state.clock_bias)
    return OrbitPoint(
        rotate_z(state.x, state.y, state.z, EARTH_ROTATION_RATE * travel),
        SPEED_OF_LIGHT * (state.clock_bias + elements.tgd),
    )


def doppler_measurement(
    sample: RangeSample, ephemeris: Record, observer: Vector, *, sigma_mps: float = 0.5
) -> RateMeasurement:
    """Include apparent satellite motion and clock drift in the range-rate model."""
    step = 0.05
    point = satellite_point(ephemeris, sample.epoch, sample.code_m)
    before = satellite_point(
        ephemeris, sample.epoch - step, sample.code_m - sample.rate_mps * step
    )
    after = satellite_point(
        ephemeris, sample.epoch + step, sample.code_m + sample.rate_mps * step
    )
    delta = subtract(after.position, before.position)
    velocity = delta[0] / (2 * step), delta[1] / (2 * step), delta[2] / (2 * step)
    return RateMeasurement(
        sample.key.prn,
        unit(subtract(point.position, observer)),
        velocity,
        sample.rate_mps,
        (after.clock_m - before.clock_m) / (2 * step),
        sigma_mps,
    )


def phase_difference(
    before: RangeSample, after: RangeSample, ephemeris: Record, observer: Vector
) -> PhaseDifference:
    """Difference the same ephemeris across a continuous GPS phase arc."""
    first = satellite_point(ephemeris, before.epoch, before.code_m)
    last = satellite_point(ephemeris, after.epoch, after.code_m)
    return PhaseDifference(
        after.key.prn,
        unit(subtract(last.position, observer)),
        after.phase_m - before.phase_m,
        norm(subtract(last.position, observer))
        - norm(subtract(first.position, observer)),
        last.clock_m - first.clock_m,
        math.hypot(before.phase_std_m, after.phase_std_m),
    )
