"""Runs residual chi-square RAIM with exclusion and protection levels."""

import math
from collections.abc import Sequence
from dataclasses import dataclass

from examples.wls_position import (
    PositionSolution,
    RangeMeasurement,
    solve_position,
)
from um982py.geodesy import SPEED_OF_LIGHT, geodetic_from_ecef
from um982py.messages.enums import SatelliteSystem

DEFAULT_FALSE_ALARM_PROBABILITY = 1e-5
MINIMUM_FDE_SATELLITES = 5
STATE_SIZE = 4

__all__ = [
    "DEFAULT_FALSE_ALARM_PROBABILITY",
    "MINIMUM_FDE_SATELLITES",
    "RaimResult",
    "chi_square_threshold",
    "raim_fde",
]


@dataclass(frozen=True, slots=True)
class RaimResult:
    """Fault-detection verdict, exclusions and protection levels."""

    solution: PositionSolution
    alarm: bool
    test_statistic: float
    threshold: float
    excluded: tuple[tuple[SatelliteSystem, int], ...]
    hpl: float
    vpl: float
    integrity_passed: bool = False

    @property
    def exclusions(self) -> int:
        """Number of satellites removed by fault exclusion."""
        return len(self.excluded)


def chi_square_threshold(dof: int, probability: float) -> float:
    """Return the chi-square quantile at the given cumulative probability."""
    if not 0.0 < probability < 1.0:
        raise ValueError("probability must be in 0..1")
    return _chi_square_isf(dof, 1.0 - probability)


def _chi_square_isf(dof: int, tail_probability: float) -> float:
    """Invert the regularized gamma survival function directly in the upper tail."""
    if dof < 1:
        raise ValueError("dof must be positive")
    if not 0.0 < tail_probability < 1.0:
        raise ValueError("false alarm probability must be in 0..1")
    shape = dof / 2.0

    def survival(x: float) -> float:
        if x <= 0.0:
            return 1.0
        scale = math.exp(shape * math.log(x) - x - math.lgamma(shape))
        if x < shape + 1.0:
            term = total = 1.0 / shape
            for n in range(1, 10000):
                term *= x / (shape + n)
                total += term
                if abs(term) <= abs(total) * 1e-15:
                    return max(0.0, 1.0 - total * scale)
        else:
            tiny = 1e-300
            b = x + 1.0 - shape
            c = 1.0 / tiny
            d = 1.0 / b
            h = d
            for n in range(1, 10000):
                a = -n * (n - shape)
                b += 2.0
                d = a * d + b
                if abs(d) < tiny:
                    d = tiny
                c = b + a / c
                if abs(c) < tiny:
                    c = tiny
                d = 1.0 / d
                delta = d * c
                h *= delta
                if abs(delta - 1.0) <= 1e-15:
                    return min(1.0, max(0.0, scale * h))
        raise ArithmeticError("chi-square survival function did not converge")

    lower, upper = 0.0, max(1.0, float(dof))
    while survival(upper / 2.0) > tail_probability:
        upper *= 2.0
    for _ in range(100):
        middle = (lower + upper) / 2.0
        if survival(middle / 2.0) > tail_probability:
            lower = middle
        else:
            upper = middle
    return (lower + upper) / 2.0


def raim_fde(
    measurements: Sequence[RangeMeasurement],
    initial: tuple[float, float, float, float],
    *,
    false_alarm_probability: float = DEFAULT_FALSE_ALARM_PROBABILITY,
    max_exclusions: int = 2,
) -> RaimResult:
    """Run residual chi-square RAIM with leave-one-out fault exclusion."""
    if len(measurements) < MINIMUM_FDE_SATELLITES:
        raise ValueError("at least five measurements are required")
    if max_exclusions < 0:
        raise ValueError("max_exclusions must not be negative")
    active = list(measurements)
    excluded: list[tuple[SatelliteSystem, int]] = []
    solution = solve_position(active, initial)
    if not solution.converged:
        raise ValueError("least-squares solution did not converge")
    first_statistic, first_threshold = _test_statistic(
        active, solution, false_alarm_probability
    )
    alarm = first_statistic > first_threshold
    final_statistic, final_threshold = first_statistic, first_threshold
    while (
        final_statistic > final_threshold
        and len(active) > MINIMUM_FDE_SATELLITES
        and len(excluded) < max_exclusions
    ):
        next_threshold = _chi_square_isf(
            len(active) - 1 - STATE_SIZE, false_alarm_probability
        )
        best = _best_exclusion(active, solution, next_threshold)
        if best is None:
            break
        index, solution, final_statistic = best
        excluded.append((active[index].system, active[index].prn))
        active.pop(index)
        final_threshold = next_threshold
    hpl, vpl = _protection_levels(active, solution, final_threshold)
    passed = (
        final_statistic <= final_threshold and math.isfinite(hpl) and math.isfinite(vpl)
    )
    return RaimResult(
        solution=solution,
        alarm=alarm,
        test_statistic=first_statistic,
        threshold=first_threshold,
        excluded=tuple(excluded),
        hpl=hpl if passed else math.inf,
        vpl=vpl if passed else math.inf,
        integrity_passed=passed,
    )


def _test_statistic(
    measurements: Sequence[RangeMeasurement],
    solution: PositionSolution,
    false_alarm_probability: float,
) -> tuple[float, float]:
    residuals = _weighted_residuals(measurements, solution)
    dof = len(measurements) - STATE_SIZE
    if dof < 1:
        raise ValueError("at least five measurements are required")
    threshold = _chi_square_isf(dof, false_alarm_probability)
    return math.fsum(residual * residual for residual in residuals), threshold


def _weighted_residuals(
    measurements: Sequence[RangeMeasurement], solution: PositionSolution
) -> list[float]:
    residuals = []
    for measurement in measurements:
        geometry = _geometry_row(measurement, solution)
        corrected = measurement.pseudorange + (
            SPEED_OF_LIGHT * measurement.satellite_clock
        )
        predicted = geometry[3] + solution.clock_bias * SPEED_OF_LIGHT
        residuals.append((predicted - corrected) / measurement.pseudorange_std)
    return residuals


def _best_exclusion(
    measurements: Sequence[RangeMeasurement],
    solution: PositionSolution,
    threshold: float,
) -> tuple[int, PositionSolution, float] | None:
    initial = (solution.x, solution.y, solution.z, solution.clock_bias)
    residuals = _weighted_residuals(measurements, solution)
    order = sorted(range(len(measurements)), key=lambda i: -abs(residuals[i]))
    best = None
    for index in order:
        remaining = [*measurements[:index], *measurements[index + 1 :]]
        try:
            candidate = solve_position(remaining, initial)
        except ValueError:
            continue
        if not candidate.converged:
            continue
        statistic = math.fsum(
            residual**2 for residual in _weighted_residuals(remaining, candidate)
        )
        if statistic <= threshold:
            return index, candidate, statistic
        if best is None or statistic < best[2]:
            best = index, candidate, statistic
    return best


def _geometry_row(
    measurement: RangeMeasurement, solution: PositionSolution
) -> tuple[float, float, float, float]:
    delta_x = measurement.x - solution.x
    delta_y = measurement.y - solution.y
    delta_z = measurement.z - solution.z
    distance = math.sqrt(delta_x * delta_x + delta_y * delta_y + delta_z * delta_z)
    return (
        -delta_x / distance,
        -delta_y / distance,
        -delta_z / distance,
        distance,
    )


def _design(
    measurements: Sequence[RangeMeasurement], solution: PositionSolution
) -> tuple[list[list[float]], list[float]]:
    design = []
    weights = []
    for measurement in measurements:
        unit_x, unit_y, unit_z, _ = _geometry_row(measurement, solution)
        design.append([unit_x, unit_y, unit_z, 1.0])
        weights.append(1.0 / measurement.pseudorange_std)
    return design, weights


def _inverse(matrix: list[list[float]]) -> list[list[float]]:
    size = len(matrix)
    augmented = [
        [*row, *(1.0 if row_index == column else 0.0 for column in range(size))]
        for row_index, row in enumerate(matrix)
    ]
    for column in range(size):
        pivot = max(range(column, size), key=lambda row: abs(augmented[row][column]))
        if abs(augmented[pivot][column]) < 1e-12:
            raise ValueError("normal equations are singular")
        augmented[column], augmented[pivot] = augmented[pivot], augmented[column]
        lead = augmented[column][column]
        augmented[column] = [value / lead for value in augmented[column]]
        for row in range(size):
            if row == column:
                continue
            factor = augmented[row][column]
            if factor:
                augmented[row] = [
                    value - factor * lead_value
                    for value, lead_value in zip(
                        augmented[row], augmented[column], strict=True
                    )
                ]
    return [row[size:] for row in augmented]


def _protection_levels(
    measurements: Sequence[RangeMeasurement],
    solution: PositionSolution,
    threshold: float,
) -> tuple[float, float]:
    design, weights = _design(measurements, solution)
    normal = [[0.0] * STATE_SIZE for _ in range(STATE_SIZE)]
    for row, weight in zip(design, weights, strict=True):
        for i in range(STATE_SIZE):
            for j in range(STATE_SIZE):
                normal[i][j] += weight * weight * row[i] * row[j]
    inverse = _inverse(normal)
    coefficients = [
        [
            sum(inverse[i][j] * design[column][j] * weights[column] for j in range(4))
            for column in range(len(measurements))
        ]
        for i in range(STATE_SIZE)
    ]
    latitude, longitude = geodetic_from_ecef(solution.x, solution.y, solution.z)[:2]
    latitude_radians = math.radians(latitude)
    longitude_radians = math.radians(longitude)
    east = [
        -math.sin(longitude_radians) * coefficients[0][column]
        + math.cos(longitude_radians) * coefficients[1][column]
        for column in range(len(measurements))
    ]
    north = [
        -math.sin(latitude_radians)
        * math.cos(longitude_radians)
        * coefficients[0][column]
        - math.sin(latitude_radians)
        * math.sin(longitude_radians)
        * coefficients[1][column]
        + math.cos(latitude_radians) * coefficients[2][column]
        for column in range(len(measurements))
    ]
    up = [
        math.cos(latitude_radians)
        * math.cos(longitude_radians)
        * coefficients[0][column]
        + math.cos(latitude_radians)
        * math.sin(longitude_radians)
        * coefficients[1][column]
        + math.sin(latitude_radians) * coefficients[2][column]
        for column in range(len(measurements))
    ]
    horizontal_slopes = []
    vertical_slopes = []
    for column in range(len(measurements)):
        leverage = 1.0 - weights[column] * sum(
            design[column][row] * coefficients[row][column] for row in range(STATE_SIZE)
        )
        if leverage <= 1e-12:
            return math.inf, math.inf
        horizontal_slopes.append(
            math.hypot(east[column], north[column]) / math.sqrt(leverage)
        )
        vertical_slopes.append(abs(up[column]) / math.sqrt(leverage))
    root_threshold = math.sqrt(threshold)
    return (
        max(horizontal_slopes, default=math.inf) * root_threshold,
        max(vertical_slopes, default=math.inf) * root_threshold,
    )
