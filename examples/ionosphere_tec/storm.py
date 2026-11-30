"""Compare GPS phase ROTI during an optically observed aurora with a control day."""

import math
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

from examples._console import ExampleParser, run, validate_file_paths, write_json
from examples._rinex_reference import GPST_ORIGIN, rinex_parser
from examples.ionosphere_tec import (
    ROTI_WINDOW_MINUTES,
    TecSample,
    rate_of_tec,
    roti,
    tec_scale_per_metre,
)
from examples.time_transfer import gpst_from_utc
from um982py.field_data import file_sha256
from um982py.geodesy import wavelength
from um982py.gnss import F_L1, F_L2
from um982py.stats import percentile

_GPS_ORIGIN_UNIX_S = (GPST_ORIGIN - datetime(1970, 1, 1)).total_seconds()


def _utc(text: str) -> datetime:
    time = datetime.fromisoformat(text)
    if time.utcoffset() != timedelta():
        raise ValueError("event times need an explicit UTC offset")
    return time.astimezone(UTC).replace(tzinfo=None)


def _gps_time(value: datetime) -> float:
    return (gpst_from_utc(value) - GPST_ORIGIN).total_seconds()


def _window(
    times: Sequence[float],
    observations: Iterable[
        tuple[str, Iterable[float], Iterable[float], Iterable[float], Iterable[float]]
    ],
    start: float,
    end: float,
    cadence: float,
) -> dict[str, object]:
    l1_m, l2_m = wavelength(F_L1), wavelength(F_L2)
    scale = tec_scale_per_metre(F_L1, F_L2)
    indexes = []
    satellites = 0
    for label, phase1, phase2, lock1, lock2 in observations:
        prn = int(label[1:])
        samples = []
        arc = 0
        previous = -math.inf
        for epoch, high, low, high_lock, low_lock in zip(
            times, phase1, phase2, lock1, lock2, strict=True
        ):
            if not (math.isfinite(high) and math.isfinite(low)):
                continue
            flags = (int(high_lock) if math.isfinite(high_lock) else 0) | (
                int(low_lock) if math.isfinite(low_lock) else 0
            )
            if flags & 2:
                previous = -math.inf
                continue
            if flags & 1 or abs(epoch - previous - cadence) > 0.01:
                arc += 1
            samples.append(
                TecSample(prn, float(epoch), scale * (low * l2_m - high * l1_m), arc)
            )
            previous = epoch
        values = [
            item.index
            for item in roti(rate_of_tec(samples))
            if start <= item.epoch < end
        ]
        if values:
            satellites += 1
            indexes.extend(values)
    return {
        "complete_windows": len(indexes),
        "satellites": satellites,
        "median_roti_tecu_per_min": percentile(indexes, 0.5) if indexes else None,
        "p90_roti_tecu_per_min": percentile(indexes, 0.9) if indexes else None,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = ExampleParser(description=__doc__)
    parser.add_argument(
        "--pair",
        nargs=3,
        metavar=("STATION", "EVENT", "CONTROL"),
        action="append",
        required=True,
    )
    parser.add_argument("--optical-start", required=True, type=_utc)
    parser.add_argument("--optical-end", required=True, type=_utc)
    parser.add_argument("--control-days", type=int, default=1)
    parser.add_argument("--cadence", type=float, default=30.0)
    parser.add_argument("--l1", choices=("L1C", "L1W"), default="L1C")
    parser.add_argument("--l2", choices=("L2W", "L2X", "L2L"), default="L2W")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)
    if args.optical_end <= args.optical_start or args.control_days < 1:
        parser.error(
            "supply an increasing optical window and positive control-day offset"
        )
    if not math.isfinite(args.cadence) or not 0 < args.cadence <= 150:
        parser.error("cadence must be in (0, 150] seconds")
    pairs = [(name, Path(event), Path(control)) for name, event, control in args.pair]
    try:
        validate_file_paths(
            {"json": args.json, "pair": [path for _, *paths in pairs for path in paths]}
        )
    except ValueError as error:
        parser.error(str(error))
    rows = []
    complete = True
    with rinex_parser() as rinex:
        for station, event_path, control_path in pairs:
            row: dict[str, object] = {"station": station}
            for name, path, days in (
                ("event", event_path, 0),
                ("control", control_path, args.control_days),
            ):
                shift = timedelta(days=days)
                first, last = args.optical_start - shift, args.optical_end - shift
                before = gpst_from_utc(first) - timedelta(minutes=ROTI_WINDOW_MINUTES)
                marker = rinex.rinexheader(path).get("MARKER NAME", "").strip().upper()
                if marker != station.upper():
                    raise ValueError(
                        f"{path.name} has marker {marker!r}, expected {station}"
                    )
                data = rinex.load(
                    path,
                    use={"G"},
                    meas=[args.l1, args.l2],
                    useindicators=True,
                    tlim=(before, gpst_from_utc(last)),
                )
                if data.attrs.get("time_system") != "GPS":
                    raise ValueError(
                        f"{station} needs GPS time-tagged RINEX observations"
                    )
                columns = (args.l1, args.l2, args.l1 + "lli", args.l2 + "lli")
                if any(key not in data for key in columns):
                    raise ValueError(
                        f"{station} lacks the requested carrier or loss-of-lock columns"
                    )
                times = (
                    data.time.values.astype("datetime64[ns]").astype("int64") / 1e9
                    - _GPS_ORIGIN_UNIX_S
                )
                high, low, high_lock, low_lock = (data[key].values.T for key in columns)
                observations = zip(
                    data.sv.values, high, low, high_lock, low_lock, strict=True
                )
                stats = _window(
                    times, observations, _gps_time(first), _gps_time(last), args.cadence
                )
                complete &= bool(stats["complete_windows"])
                row[name] = {
                    **stats,
                    "source": path.name,
                    "sha256": file_sha256(path),
                }
            rows.append(row)
    write_json(
        {
            "optical_window_utc": [
                args.optical_start.isoformat() + "Z",
                args.optical_end.isoformat() + "Z",
            ],
            "control_days_before": args.control_days,
            "signals": [args.l1, args.l2],
            "stations": rows,
            "scope": "Slant phase ROTI over complete 5-minute windows, "
            "with RINEX loss-of-lock screening.",
        },
        args.json,
    )
    return 0 if complete else 1


if __name__ == "__main__":
    raise SystemExit(run(main))
