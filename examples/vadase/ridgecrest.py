"""Replay the permanent Ridgecrest offset at GPS station P595."""

import math
from collections.abc import Sequence
from datetime import datetime, timedelta
from itertools import pairwise
from pathlib import Path
from statistics import fmean

from examples._console import ExampleParser, run, write_json
from examples._rinex_reference import GPST_ORIGIN, gps_navigation, rinex_parser
from examples.time_transfer import gpst_from_utc
from um982py.experimental.gps_motion import (
    PhaseDifference,
    satellite_point_from_elements,
    solve_displacement,
)
from um982py.experimental.orbit import KeplerElements
from um982py.field_data import file_sha256, nearest_epoch
from um982py.geodesy import (
    enu_angles,
    enu_between,
    enu_from_ecef,
    geodetic_from_ecef,
    wavelength,
)
from um982py.gnss import F_L1
from um982py.stats import Vector, subtract

_ORIGIN_UTC = datetime(2019, 7, 6, 3, 19, 53, 40000)
_CADENCE_S = 15
# USGS P595 ITRF2014 offsets for event ci38457511, in E, N, U order.
_USGS_OFFSET_M = (0.52023, -0.25855, 0.05485)


def _zenith_hydrostatic_delay(observer: Vector) -> float:
    latitude, _, height_m = geodetic_from_ecef(*observer)
    pressure_hpa = 1013.25 * math.pow(1 - 2.2557e-5 * height_m, 5.2568)
    gravity = 1 - 0.00266 * math.cos(math.radians(2 * latitude)) - 2.8e-7 * height_m
    return 0.0022768 * pressure_hpa / gravity


def _difference(
    prn: int,
    gps: tuple[float, float],
    code: tuple[float, float],
    phase: tuple[float, float],
    lli: tuple[float, float],
    navigation: Sequence[tuple[float, KeplerElements]],
    observer: Vector,
    zenith_delay: float,
) -> PhaseDifference | None:
    first, last = gps
    if any(not math.isfinite(value) for value in (*code, *phase)) or min(code) <= 0:
        return None
    first_lock, last_lock = (int(flag) if math.isfinite(flag) else 0 for flag in lli)
    if first_lock & 2 or last_lock & 3:
        return None
    nearest = nearest_epoch(
        navigation, [toe for toe, _ in navigation], (first + last) / 2
    )
    if nearest is None or max(abs(epoch - nearest[0]) for epoch in gps) > 7200:
        return None
    toe, elements = nearest
    before, after = (
        satellite_point_from_elements(elements, toe, epoch, pseudorange)
        for epoch, pseudorange in zip(gps, code, strict=True)
    )
    elevation_first, elevation_last = (
        enu_angles(*enu_between(observer, point.position))[1]
        for point in (before, after)
    )
    if min(elevation_first, elevation_last) < 15:
        return None
    slant_change = zenith_delay * (
        1 / math.sin(math.radians(elevation_last))
        - 1 / math.sin(math.radians(elevation_first))
    )
    return PhaseDifference(
        prn,
        subtract(after.position, observer),
        (phase[1] - phase[0]) * wavelength(F_L1),
        math.dist(observer, after.position)
        - math.dist(observer, before.position)
        + slant_change,
        after.clock_m - before.clock_m,
    )


def _replay(observations: Path, nav: Path) -> dict[str, object]:
    origin = gpst_from_utc(_ORIGIN_UTC)
    origin_seconds = (origin - GPST_ORIGIN).total_seconds()
    with rinex_parser() as rinex:
        if (
            rinex.rinexheader(observations).get("MARKER NAME", "").strip().upper()
            != "P595"
        ):
            raise ValueError("Ridgecrest replay requires P595 RINEX observations")
        data = rinex.load(
            observations,
            use={"G"},
            meas=["C1", "L1"],
            useindicators=True,
            tlim=(origin - timedelta(seconds=60), origin + timedelta(seconds=130)),
        )
        navigation = gps_navigation(rinex, [nav])
    if (
        data.attrs.get("time_system") != "GPS"
        or not {"C1", "L1", "L1lli"} <= data.keys()
    ):
        raise ValueError(
            "P595 RINEX needs GPS time, C1, L1 and loss-of-lock indicators"
        )
    x, y, z = data.attrs["position"]
    observer = float(x), float(y), float(z)
    latitude, longitude, _ = geodetic_from_ecef(*observer)
    zenith_delay = _zenith_hydrostatic_delay(observer)
    times = [
        (epoch - GPST_ORIGIN).total_seconds()
        for epoch in data.time.values.astype("datetime64[us]").astype(object)
    ]
    if len(times) < 2 or any(
        abs(last - first - _CADENCE_S) > 0.001 for first, last in pairwise(times)
    ):
        raise ValueError("need continuous 15-second observations across the event")
    phases, codes, flags = (data[key].values for key in ("L1", "C1", "L1lli"))
    total: Vector = (0.0, 0.0, 0.0)
    series = [(times[0] - origin_seconds, total)]
    intervals = []
    for first, last in pairwise(range(len(times))):
        gps = times[first], times[last]
        differences = []
        for column, label in enumerate(data.sv.values):
            row = _difference(
                int(label[1:]),
                gps,
                (float(codes[first, column]), float(codes[last, column])),
                (float(phases[first, column]), float(phases[last, column])),
                (float(flags[first, column]), float(flags[last, column])),
                navigation.get(str(label), []),
                observer,
                zenith_delay,
            )
            if row is not None:
                differences.append(row)
        if len(differences) < 5:
            raise ValueError("need at least five continuous GPS arcs in every interval")
        solution = solve_displacement(differences, interval=gps[1] - gps[0])
        dx, dy, dz = solution.displacement_m
        total = total[0] + dx, total[1] + dy, total[2] + dz
        relative_time = gps[1] - origin_seconds
        series.append((relative_time, enu_from_ecef(*total, latitude, longitude)))
        intervals.append(
            {
                "seconds_after_origin": relative_time,
                "satellites": solution.satellites,
                "phase_residual_rms_m": solution.residual_rms_m,
            }
        )
    pre = [enu for seconds, enu in series if seconds < 0]
    post = [enu for seconds, enu in series if seconds >= 60]
    if len(pre) < 3 or len(post) < 3:
        raise ValueError(
            "need at least three position samples in both comparison windows"
        )
    offset = [
        fmean(b) - fmean(a)
        for a, b in zip(zip(*pre, strict=True), zip(*post, strict=True), strict=True)
    ]
    error = [
        measured - reference
        for measured, reference in zip(offset, _USGS_OFFSET_M, strict=True)
    ]
    return {
        "event": "ci38457511",
        "origin_utc": _ORIGIN_UTC.isoformat() + "Z",
        "station": "P595",
        "cadence_s": _CADENCE_S,
        "pre_samples": len(pre),
        "post_samples": len(post),
        "offset_enu_m": offset,
        "usgs_itrf2014_offset_enu_m": _USGS_OFFSET_M,
        "difference_enu_m": error,
        "horizontal_difference_m": math.hypot(*error[:2]),
        "intervals": intervals,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = ExampleParser(description=__doc__)
    parser.add_argument("--observations", type=Path, required=True)
    parser.add_argument("--navigation", type=Path, required=True)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)
    result = _replay(args.observations, args.navigation)
    write_json(
        {
            **result,
            "sources": [
                {"name": path.name, "sha256": file_sha256(path)}
                for path in (args.observations, args.navigation)
            ],
        },
        args.json,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(run(main))
