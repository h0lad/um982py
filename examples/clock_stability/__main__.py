# Collect a TIME track and report the Allan deviation of the clock offset.

import sys
from collections.abc import Callable, Sequence

from examples._console import ExampleParser, add_receiver_arguments, run, write_json
from examples._console_capture import capture_records
from examples.clock_stability import SLOPE_BLOCKS, ClockStability, analyse
from um982py.capture import uniform_interval
from um982py.commands import Log
from um982py.messages.record import Record


def payload_of(report: ClockStability) -> dict[str, object]:
    """Serialisable view of a stability report."""
    return {
        "sample_count": report.sample_count,
        "taus": list(report.taus),
        "phase_deviation": list(report.phase_deviation),
        "phase_deviation_definition": "tau times frequency Allan deviation; not TDEV",
        "frequency_deviation": list(report.frequency_deviation),
        "phase_slope": report.phase_slope,
        "frequency_slope": report.frequency_slope,
        "noise": None if report.noise is None else report.noise.value,
        "noise_basis": (
            "slope of overlapping ADEV over at least three taus"
            if report.noise is not None
            else "classification needs at least three positive overlapping ADEV points"
        ),
        "overlapping": [
            {
                "tau": point.tau,
                "adev": point.deviation,
                "terms": point.terms,
            }
            for point in report.overlapping
        ],
        "overlapping_slope": report.overlapping_slope,
        "measurement_note": (
            "TIME clock offsets are receiver navigation-filter estimates. "
            "Measurement noise and clock steering can contribute to their deviation."
        ),
    }


def _parser() -> ExampleParser:
    parser = ExampleParser(
        prog="python -m examples.clock_stability",
        description="TIME clock offset stability",
    )
    add_receiver_arguments(parser)
    parser.add_argument(
        "--duration",
        type=float,
        help="live collection time in seconds (defaults to allow 128 samples)",
    )
    parser.add_argument("--frames", type=int, default=600, help="TIME frames to keep")
    parser.add_output_interval(default=1.0, help="TIME output interval in seconds")
    parser.add_argument(
        "--debug",
        action="store_true",
        help="print live capture updates to stderr",
    )
    return parser


def _progress_callback() -> Callable[[dict[str, tuple[Record, ...]]], None]:
    seen: dict[str, int] = {}

    def progress(captured: dict[str, tuple[Record, ...]]) -> None:
        counts = {name: len(rows) for name, rows in captured.items()}
        if counts == seen:
            return
        seen.update(counts)
        print(f"clock_stability debug: records={counts}", file=sys.stderr, flush=True)

    return progress


def main(argv: Sequence[str] | None = None) -> int:
    """Collect TIME frames and report the Allan deviation of the clock offset."""
    parser = _parser()
    args = parser.parse_args(argv)
    minimum_frames = 2 * SLOPE_BLOCKS
    if args.frames < minimum_frames:
        parser.error(f"--frames must be at least {minimum_frames}")
    duration = (
        args.duration
        if args.duration is not None
        else minimum_frames * args.interval + args.timeout
    )
    if args.debug:
        origin = f"replay {args.replay}" if args.replay else f"receiver {args.port}"
        print(
            f"clock_stability debug: {origin}; "
            f"duration={duration:g}s; interval={args.interval:g}s",
            file=sys.stderr,
            flush=True,
        )
    records = capture_records(
        args,
        [Log.TIME],
        duration=duration,
        frames=args.frames,
        interval=args.interval,
        on_progress=_progress_callback() if args.debug else None,
    )["TIME"]
    if not records:
        parser.error("capture contains no TIME records")
    invalid = sum(record["clock_status"] not in (0, "VALID") for record in records)
    if invalid or len(records) < minimum_frames:
        write_json(
            {
                "status": "insufficient_data",
                "sample_count": len(records),
                "invalid_clock_samples": invalid,
                "reason": "valid clock model and at least 128 samples are required",
            },
            args.json,
        )
        return 1
    offsets = [record.real("clock_offset") for record in records][-args.frames :]
    report = analyse(offsets, tau0=uniform_interval(records, args.interval))
    print(
        f"Clock stability: {report.sample_count} samples; noise {report.noise}; "
        f"phase slope {report.phase_slope}; frequency slope {report.frequency_slope}",
        file=sys.stderr,
    )
    for tau, phase, frequency in zip(
        report.taus, report.phase_deviation, report.frequency_deviation, strict=True
    ):
        print(
            f"  tau {tau:>8.1f} s  tau*adev_y {phase:.3e} s  adev_y {frequency:.3e}",
            file=sys.stderr,
        )
    write_json(payload_of(report), args.json)
    return 0


if __name__ == "__main__":
    raise SystemExit(run(main))
