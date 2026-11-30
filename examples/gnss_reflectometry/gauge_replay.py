"""Retrieve Friday Harbor water levels from GPS SNR and verify them against NOAA."""

import json
import math
from bisect import bisect_left
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import fmean, stdev
from types import ModuleType

from examples._console import ExampleParser, run, write_json
from examples._rinex_reference import GPST_ORIGIN, gps_navigation, rinex_parser
from examples.gnss_reflectometry import SatelliteSample, assess_arc, segment_arcs
from examples.time_transfer import utc_from_gpst
from um982py.experimental.orbit import orbit_state
from um982py.field_data import file_sha256, nearest_epoch
from um982py.geodesy import enu_angles, enu_between, rotate_z
from um982py.gnss import (
    EARTH_ROTATION_RATE,
    F_L1,
    SPEED_OF_LIGHT,
)
from um982py.stats import correlation, rms


def _utc(value: str) -> float:
    time = datetime.fromisoformat(value.replace(" ", "T"))
    if time.tzinfo is None:
        time = time.replace(tzinfo=UTC)
    return time.timestamp()


def _gauge(path: Path) -> list[tuple[float, float]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("metadata", {}).get("id") != "9449880" or not data.get("data"):
        raise ValueError("expected NOAA water levels for Friday Harbor station 9449880")
    rows = sorted(
        (_utc(item["t"]), float(item["v"]))
        for item in data["data"]
        if item.get("v") and item.get("q") == "v"
    )
    if any(not math.isfinite(level) for _, level in rows):
        raise ValueError("gauge levels must be finite")
    times = [epoch for epoch, _ in rows]
    if len(times) != len(set(times)):
        raise ValueError("gauge times must be unique")
    return rows


def _match(
    gauge: Sequence[tuple[float, float]], times: Sequence[float], epoch: float
) -> float | None:
    index = bisect_left(times, epoch)
    if index < len(times) and times[index] == epoch:
        return gauge[index][1]
    if index == 0 or index == len(times):
        return None
    before, after = gauge[index - 1], gauge[index]
    if after[0] - before[0] > 720:
        return None
    fraction = (epoch - before[0]) / (after[0] - before[0])
    return before[1] + fraction * (after[1] - before[1])


def compare(
    heights: Sequence[tuple[float, float]],
    gauge: Sequence[tuple[float, float]],
    start: float,
    split: float,
    end: float,
) -> dict[str, object]:
    """Fit one vertical datum offset before split and score later pairs."""
    if not start < split < end:
        raise ValueError("require start < split < end")
    calibration_gauge = [(epoch, z) for epoch, z in gauge if start <= epoch < split]
    evaluated_gauge = [(epoch, z) for epoch, z in gauge if split <= epoch < end]
    calibration_times = [epoch for epoch, _ in calibration_gauge]
    evaluated_times = [epoch for epoch, _ in evaluated_gauge]
    calibration = []
    evaluated = []
    unmatched = 0
    for epoch, height in heights:
        if not start <= epoch < end:
            continue
        if epoch < split:
            level = _match(calibration_gauge, calibration_times, epoch)
            if level is not None:
                calibration.append(level - height)
        else:
            level = _match(evaluated_gauge, evaluated_times, epoch)
            if level is not None:
                evaluated.append((height, level))
        if level is None:
            unmatched += 1
    if len(calibration) < 2 or len(evaluated) < 2:
        raise ValueError("need at least two gauge matches in both intervals")
    offset = fmean(calibration)
    gnss, reference = zip(*evaluated, strict=True)
    residuals = [a + offset - b for a, b in evaluated]
    return {
        "calibration_matches": len(calibration),
        "held_out_matches": len(evaluated),
        "unmatched": unmatched,
        "offset_added_to_negated_reflector_height_m": offset,
        "held_out_bias_m": fmean(residuals),
        "held_out_rms_m": rms(residuals),
        "held_out_residual_std_m": stdev(residuals),
        "held_out_correlation": correlation(gnss, reference),
        "gauge_range_m": max(reference) - min(reference),
    }


def _retrieve(
    rinex: ModuleType, observations: Sequence[Path], navigation: Sequence[Path]
) -> tuple[list[tuple[float, float]], Counter[str]]:
    satellites = gps_navigation(rinex, navigation)
    heights = []
    rejected: Counter[str] = Counter()
    for path in observations:
        if rinex.rinexheader(path).get("MARKER NAME", "").strip().upper() != "SC02":
            raise ValueError("Friday Harbor replay requires SC02 RINEX observations")
        data = rinex.load(path, use={"G"}, meas=["S1"])
        if data.attrs.get("time_system") != "GPS" or "S1" not in data:
            raise ValueError(
                "SC02 observations need GPST epochs and the GPS S1 observable"
            )
        x, y, z = data.attrs["position"]
        observer = float(x), float(y), float(z)
        times = [
            (epoch - GPST_ORIGIN).total_seconds()
            for epoch in data.time.values.astype("datetime64[us]").astype(object)
        ]
        samples = []
        for prn, strengths in zip(data.sv.values, data.S1.values.T, strict=True):
            entries = satellites.get(str(prn), [])
            toes = [entry[0] for entry in entries]
            for epoch, strength in zip(times, strengths, strict=True):
                if not 0 < strength <= 100:
                    continue
                match = nearest_epoch(entries, toes, epoch)
                if match is None or abs(epoch - match[0]) > 7200:
                    continue
                toe, elements = match
                nominal = orbit_state(elements, epoch - toe - 0.075)
                distance = math.dist(observer, (nominal.x, nominal.y, nominal.z))
                travel = distance / SPEED_OF_LIGHT
                state = orbit_state(elements, epoch - toe - travel)
                position = rotate_z(
                    state.x, state.y, state.z, EARTH_ROTATION_RATE * travel
                )
                azimuth, elevation = enu_angles(*enu_between(observer, position))
                samples.append(
                    SatelliteSample(
                        0,
                        int(prn[1:]),
                        0,
                        F_L1,
                        epoch,
                        elevation,
                        azimuth,
                        float(strength),
                    )
                )
        for arc in segment_arcs(
            samples,
            max_gap_s=45,
            min_elevation=5,
            max_elevation=13,
            azimuth_start=60,
            azimuth_end=220,
        ):
            result = assess_arc(arc, min_height=3, max_height=12, threshold=3)
            if result.estimate is None:
                rejected[result.rejection or "unknown"] += 1
                continue
            mean_epoch = fmean(sample.time_s for sample in arc.samples)
            gps = GPST_ORIGIN + timedelta(seconds=mean_epoch)
            utc = utc_from_gpst(gps).replace(tzinfo=UTC).timestamp()
            heights.append((utc, -result.estimate.height))
    return heights, rejected


def main(argv: Sequence[str] | None = None) -> int:
    parser = ExampleParser(description=__doc__)
    parser.add_argument("--observations", required=True, nargs="+", type=Path)
    parser.add_argument("--navigation", required=True, nargs="+", type=Path)
    parser.add_argument("--noaa-gauge-json", required=True, type=Path)
    parser.add_argument(
        "--start", required=True, type=_utc, help="calibration start in UTC"
    )
    parser.add_argument(
        "--split", required=True, type=_utc, help="validation start in UTC"
    )
    parser.add_argument("--end", required=True, type=_utc, help="validation end in UTC")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)
    if not args.start < args.split < args.end:
        parser.error("require start < split < end")
    gauge = _gauge(args.noaa_gauge_json)
    with rinex_parser() as rinex:
        heights, rejected = _retrieve(rinex, args.observations, args.navigation)
    result = compare(heights, gauge, args.start, args.split, args.end)
    paths = (*args.observations, *args.navigation, args.noaa_gauge_json)
    write_json(
        {
            **result,
            "accepted_arcs": len(heights),
            "arc_rejections": dict(rejected),
            "utc_window": [
                datetime.fromtimestamp(epoch, UTC).isoformat()
                for epoch in (args.start, args.split, args.end)
            ],
            "sources": [
                {"name": path.name, "sha256": file_sha256(path)} for path in paths
            ],
            "scope": "SC02 GPS L1 reflector heights versus verified NOAA water levels. "
            "The model uses a constant reflector height within each satellite pass.",
        },
        args.json,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(run(main))
