# Compare Klobuchar delay with dual-frequency TEC.

import sys
from bisect import bisect_right
from collections.abc import Sequence
from pathlib import Path

from examples._console import (
    ExampleParser,
    add_receiver_arguments,
    debug_header,
    progress_printer,
    run,
    write_json,
)
from examples._console_capture import capture_records, selected_log
from examples.ionosphere_tec import Observation
from examples.klobuchar_vs_tec import (
    KlobucharCoefficients,
    measured_vertical_delay,
    vertical_delay_metres,
)
from um982py.capture import (
    decode_records,
    gps_signals,
    read_frames,
    select_position_pair,
)
from um982py.commands import Log
from um982py.geodesy import geodetic_from_ecef
from um982py.gnss import F_L1, F_L2, F_L5, WEEK_SECONDS
from um982py.measurement import gps_epoch
from um982py.messages import Record


def gps_pairs(
    record: Record, secondary_frequency: float = F_L5
) -> dict[int, tuple[Observation, Observation]]:
    """GPS L1 observations paired with the selected L2 or L5 carrier."""
    if secondary_frequency not in (F_L2, F_L5):
        raise ValueError("secondary GPS carrier must be L2 or L5")
    by_prn: dict[int, dict[float, Observation]] = {}
    for observation, frequency in gps_signals(
        record, (F_L1, secondary_frequency), phase=False
    ):
        prn = observation.integer("prn")
        by_prn.setdefault(prn, {})[frequency] = Observation(
            prn=prn,
            frequency_hz=frequency,
            pseudorange=observation.real("pseudorange"),
            carrier_phase=observation.real("carrier_phase"),
        )
    return {
        prn: (signals[F_L1], signals[secondary_frequency])
        for prn, signals in by_prn.items()
        if F_L1 in signals and secondary_frequency in signals
    }


def _geometry(record: Record) -> dict[int, tuple[float, float]]:
    if record["constellation"] not in (0, "GPS"):
        return {}
    return {
        satellite.integer("prn"): (
            satellite.real("elevation"),
            satellite.real("azimuth"),
        )
        for satellite in record.records("satellites")
        if 0 <= satellite.real("elevation") <= 90
    }


def build_payload(
    coefficients: KlobucharCoefficients,
    epoch: float,
    latitude: float,
    longitude: float,
    pairs: dict[int, tuple[Observation, Observation]],
    geometry: dict[int, tuple[float, float]],
) -> dict[str, object]:
    """Render the per-satellite measured and modelled delays as JSON data."""
    delays = []
    for prn in sorted(set(pairs) & set(geometry)):
        elevation, azimuth = geometry[prn]
        measured = measured_vertical_delay(list(pairs[prn]), elevation)
        if measured is None:
            continue
        modelled = vertical_delay_metres(
            coefficients,
            latitude=latitude,
            longitude=longitude,
            elevation=elevation,
            azimuth=azimuth,
            gps_seconds=epoch,
        )
        delays.append(
            {
                "prn": prn,
                "elevation": elevation,
                "azimuth": azimuth,
                "measured_vertical_delay_metres": measured,
                "model_vertical_delay_metres": modelled,
                "difference_metres": modelled - measured,
                "absolute_difference_metres": abs(modelled - measured),
                "relative_difference": abs(modelled - measured) / measured
                if measured > 0.01
                else None,
            }
        )
    return {
        "epoch": epoch,
        "latitude": latitude,
        "longitude": longitude,
        "coefficients": {
            "a0": coefficients.a0,
            "a1": coefficients.a1,
            "a2": coefficients.a2,
            "a3": coefficients.a3,
            "b0": coefficients.b0,
            "b1": coefficients.b1,
            "b2": coefficients.b2,
            "b3": coefficients.b3,
        },
        "delays": delays,
    }


def main(argv: Sequence[str] | None = None) -> int:
    """Compare the Klobuchar model with dual-frequency vertical delay."""
    parser = ExampleParser(
        prog="python -m examples.klobuchar_vs_tec",
        description="Klobuchar vertical delay against dual-frequency TEC",
    )
    add_receiver_arguments(parser)
    parser.add_argument(
        "--secondary-frequency",
        type=float,
        choices=(F_L2, F_L5),
        help="second GPS carrier in Hz, defaulting to L5 on ANT1 and L2 on ANT2",
    )
    parser.add_argument(
        "--ionosphere",
        type=Path,
        default=None,
        help="captured GPSIONA frame for replay",
    )
    parser.add_argument(
        "--satvis",
        type=Path,
        default=None,
        help="captured SATVIS2A frame for replay",
    )
    parser.add_argument(
        "--position",
        type=Path,
        default=None,
        help="captured BESTPOS or BESTXYZ frame for replay",
    )
    parser.add_argument(
        "--duration", type=float, default=5.0, help="live collection time in seconds"
    )
    parser.add_output_interval(default=1.0, help="output interval in seconds")
    parser.add_argument(
        "--debug",
        action="store_true",
        help="print live capture updates to stderr",
    )
    parser.add_argument(
        "--position-tolerance",
        type=float,
        default=1.0,
        help="maximum receiver position epoch offset in seconds",
    )
    args = parser.parse_args(argv)
    range_log = selected_log(args, Log.RANGE)
    secondary_frequency = args.secondary_frequency
    if secondary_frequency is None:
        secondary_frequency = F_L2 if range_log.wire is Log.RANGEH else F_L5
    debug_header(args, "klobuchar_vs_tec")
    if args.replay is None:
        captured = capture_records(
            args,
            [Log.RANGE, Log.SATVIS2, Log.GPSION, Log.BESTPOS],
            duration=args.duration,
            interval=args.interval,
            on_progress=progress_printer("klobuchar_vs_tec") if args.debug else None,
        )
        range_records, satellites = captured["RANGE"], captured["SATVIS2"]
        ionosphere, positions = captured["GPSION"], captured["BESTPOS"]
    else:
        range_frames = read_frames(args.replay)
        ionosphere_frames = (
            list(read_frames(args.ionosphere))
            if args.ionosphere is not None
            else list(range_frames)
        )
        satvis_frames = (
            list(read_frames(args.satvis))
            if args.satvis is not None
            else list(range_frames)
        )
        position_frames = (
            read_frames(args.position) if args.position is not None else range_frames
        )
        range_records = decode_records(range_frames, range_log)
        ionosphere = decode_records(ionosphere_frames, Log.GPSION)
        satellites = decode_records(satvis_frames, Log.SATVIS2)
        positions = tuple(
            record
            for log in (Log.BESTPOS, Log.BESTXYZ)
            for record in decode_records(position_frames, selected_log(args, log))
        )
    if not range_records or not ionosphere or not satellites or not positions:
        parser.error("RANGE, GPSION, SATVIS2 and BESTPOS/BESTXYZ frames are required")
    gps_geometry = {
        gps_epoch(record): _geometry(record)
        for record in satellites
        if record.get("constellation") in (0, "GPS")
    }
    coefficients_by_epoch = {gps_epoch(record): record for record in ionosphere}
    coefficient_epochs = sorted(coefficients_by_epoch)
    eligible = (
        record
        for record in range_records
        if gps_epoch(record) >= coefficient_epochs[0]
        and gps_geometry.get(gps_epoch(record), {}).keys()
        & gps_pairs(record, secondary_frequency).keys()
    )
    range_record, position = select_position_pair(
        eligible, positions, args.position_tolerance
    )
    if range_record.message is None:
        parser.error("RANGE frame carries no timestamp")
    if "lat" in position:
        latitude, longitude = position.real("lat"), position.real("lon")
    else:
        latitude, longitude, _ = geodetic_from_ecef(
            position.real("p_x"), position.real("p_y"), position.real("p_z")
        )
    pairs = gps_pairs(range_record, secondary_frequency)
    epoch = gps_epoch(range_record.message) % WEEK_SECONDS
    gps_seconds = gps_epoch(range_record)
    coefficient_epoch = coefficient_epochs[
        bisect_right(coefficient_epochs, gps_seconds) - 1
    ]
    payload = build_payload(
        KlobucharCoefficients.from_record(coefficients_by_epoch[coefficient_epoch]),
        epoch,
        latitude,
        longitude,
        pairs,
        gps_geometry[gps_seconds],
    )
    payload["gps_seconds"] = gps_seconds
    payload["secondary_frequency_hz"] = secondary_frequency
    payload["position_gps_seconds"] = gps_epoch(position)
    payload["ionosphere_gps_seconds"] = coefficient_epoch
    sigma_fields = (
        ("lat_std", "lon_std", "hgt_std")
        if "lat" in position
        else ("p_x_std", "p_y_std", "p_z_std")
    )
    payload["position_precision"] = {
        "source": position.name,
        "receiver_standard_deviation_m": {
            name: position.real(name) if name in position else None
            for name in sigma_fields
        },
    }
    delays = payload["delays"]
    negative = (
        [
            item["prn"]
            for item in delays
            if isinstance(item, dict) and item["measured_vertical_delay_metres"] <= 0
        ]
        if isinstance(delays, list)
        else []
    )
    payload["status"] = (
        "no_synchronized_GPS_pairs"
        if not delays
        else "bias_dominated"
        if negative
        else "comparison_available"
    )
    payload["nonpositive_measured_delay_prns"] = negative
    if negative:
        payload["status_reason"] = (
            "a measured ionospheric delay at or below zero is physically impossible, "
            "so uncalibrated code biases and noise dominate this epoch's measurement"
        )
    payload["measurement"] = (
        "code TEC proxy; receiver/satellite biases are uncalibrated; relative "
        "difference is unavailable for measured delays at or below 0.01 m"
    )
    delays = payload["delays"]
    n_delays = len(delays) if isinstance(delays, list) else 0
    sigma_text = ", ".join(
        f"{name}={position.real(name):.3f} m" if name in position else f"{name}=unknown"
        for name in sigma_fields
    )
    print(
        f"Klobuchar vs TEC: {n_delays} satellite comparisons at "
        f"{latitude:.4f}, {longitude:.4f}; receiver std {sigma_text}",
        file=sys.stderr,
    )
    write_json(payload, args.json)
    return 0


if __name__ == "__main__":
    raise SystemExit(run(main))
