"""Read DSP tracking RAM through the boot menu, follow it, or replay a snapshot."""

import sys
from argparse import Namespace
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import asdict, dataclass
from math import degrees, isfinite
from pathlib import Path
from statistics import fmean
from time import monotonic, sleep

from examples._console import (
    ExampleParser,
    restoration_report,
    run,
    validate_file_paths,
    write_json,
)
from um982py.errors import ResponseTimeout, UM982Error
from um982py.experimental import (
    DSP_EPHEMERIS_MEMORY_WINDOWS,
    DSP_NAVIGATION_MEMORY_WINDOWS,
    DSP_RECEIVER_MEMORY_WINDOWS,
    DSP_SATELLITE_STATE_WINDOWS,
    DSP_TRACKING_CLOCK_REFERENCE_WINDOW,
    DSP_TRACKING_MEMORY_WINDOWS,
    DspCnavEphemeris,
    DspEphemeris,
    DspGalileoEphemeris,
    DspGlonassPropagationRecord,
    DspKeplerEphemeris,
    DspNavigationParameters,
    DspReceiverDiagnostics,
    DspSatellitePosition,
    DspTrackingChannel,
    DspUtcParameters,
    MemorySnapshot,
    MemoryWindow,
    capture_memory,
    extract_dsp_ephemerides,
    extract_dsp_glonass_propagation,
    extract_dsp_navigation_parameters,
    extract_dsp_receiver_diagnostics,
    extract_dsp_satellite_positions,
    extract_dsp_tracking,
    follow_memory,
)
from um982py.gnss import WEEK_SECONDS
from um982py.messages.enums import SatelliteSystem
from um982py.receiver import Receiver
from um982py.state import preserved_receiver_state

DEFAULT_READER = (
    Path(__file__).resolve().parents[2] / "tools" / "boot-reader" / "reader.bin"
)


def _channel_report(channel: DspTrackingChannel) -> dict[str, object]:
    report = asdict(channel)
    report.pop("address", None)
    observation = channel.observation
    if observation is not None:
        report["observation"].pop("address", None)
        report["observation"]["phase_offset_cycles"] = observation.phase_offset_cycles
    report["raw"] = channel.raw.hex()
    report["constellation"] = channel.constellation
    report["band"] = channel.band
    report["frequency_hz"] = channel.frequency_hz
    report["wavelength_m"] = channel.wavelength_m
    report["glonass_frequency_channel"] = channel.glonass_frequency_channel
    report["doppler_hz"] = channel.doppler_hz
    report["diagnostic_words"] = channel.diagnostic_words
    report["normalized_accumulator"] = channel.normalized_accumulator
    return report


def _receiver_report(dsp: DspReceiverDiagnostics) -> dict[str, object]:
    report = asdict(dsp)
    report["cached_notices"] = [
        {
            "name": notice.name,
            "text": notice.raw.decode("latin1"),
        }
        for _, notice in dsp.cached_notices
    ]
    return report


def _value(value: object, spec: str = "") -> str:
    if value is None:
        return "-"
    return format(value, spec) if spec else str(value)


def _print_receiver_state(dsp: DspReceiverDiagnostics, restored: bool | None) -> None:
    epoch = (
        f"{dsp.gps_epoch.week}:{dsp.gps_epoch.tow_ms}"
        if dsp.gps_epoch is not None
        else "-"
    )
    agc = "/".join(str(code) for code in dsp.rf_agc_codes) if dsp.rf_agc_codes else "-"
    adc = (
        f"{dsp.sensor_adc.channel}:{dsp.sensor_adc.value_1}/{dsp.sensor_adc.value_2}"
        if dsp.sensor_adc is not None
        else "-"
    )
    restored_text = "-" if restored is None else "yes" if restored else "no"
    print(
        f"RX epoch={epoch} agc={agc} adc={adc} "
        f"notices={len(dsp.cached_notices)} navpos={len(dsp.nav_positions)} "
        f"navvel={len(dsp.nav_velocities)} restored={restored_text}"
    )
    if dsp.nav_positions:
        position = dsp.nav_positions[-1]
        print(
            f"  NAVPOS t={position.tag} type={position.position_type} "
            f"lat={position.latitude_deg:.6f} lon={position.longitude_deg:.6f} "
            f"h={position.height_m:.3f} ecef={position.x_m:.3f}/"
            f"{position.y_m:.3f}/{position.z_m:.3f}"
        )
    if dsp.nav_velocities:
        velocity = dsp.nav_velocities[-1]
        print(
            f"  NAVVEL age={velocity.age} v={velocity.values[0]:.3f}/"
            f"{velocity.values[1]:.3f}/{velocity.values[2]:.3f} "
            f"extra={velocity.values[3]:.3f}/{velocity.values[4]:.3f}/"
            f"{velocity.trailing:.3f}"
        )
    clock_state = dsp.clock_state
    if clock_state is not None:
        gps = clock_state.clocks[0]
        biases = " ".join(
            f"{name}={bias * 1e9:+.2f}ns"
            for name, bias in clock_state.inter_system_bias_s().items()
        )
        consistent = "yes" if clock_state.bias_vector_consistent else "no"
        print(
            f"  CLK gps={gps.clock_offset_s * 1e6:+.6f}us isb {biases} "
            f"consistent={consistent}"
        )


def _print_channels(channels: Sequence[DspTrackingChannel]) -> None:
    print(f"CH n={len(channels)}")
    if not channels:
        return
    print(
        " CH SIGNAL     ID RF    CN0   DOPPLER      CARRIER        TOW"
        "     NATIVE SCL       PRANGE    PRCORR  PHASEOFF  LOCK EPOCH"
    )
    for entry in channels:
        observation = entry.observation
        satellite = _value(entry.satellite_id)
        doppler = _value(entry.doppler_hz, "+9.2f")
        tow = _value(observation.gps_tow_ms if observation else None)
        native = _value(observation.native_time_s if observation else None, ".3f")
        scale = observation.native_time_scale if observation else None
        pseudorange = _value(observation.pseudorange_m if observation else None, ".3f")
        prcorr = _value(
            observation.range_correction_m if observation else None, "+8.1f"
        )
        phase_offset = _value(
            observation.phase_offset_cycles if observation else None, "+9.4f"
        )
        lock = _value(observation.phase_lock_ms if observation else None)
        epoch = _value(observation.epoch_counter if observation else None)
        print(
            f"{entry.channel:3d} {entry.constellation[:3]}/{entry.band:<3} "
            f"{satellite:>3} {entry.rf_index:2d} {entry.cn0_dbhz:6.2f} "
            f"{doppler:>9} {entry.carrier_word:12d} {tow:>9} "
            f"{native:>10} {scale or '-':>4} {pseudorange:>13} "
            f"{prcorr:>8} {phase_offset:>9} {lock:>5} {epoch:>5}"
        )


def _print_satellites(satellites: Sequence[DspSatellitePosition]) -> None:
    print(f"SAT n={len(satellites)}")
    if not satellites:
        return
    print(
        "SYS  ID SID     RADIUS     ELEV      AZ       RANGE          PR"
        "      RATE  AGE       T1       T2  FLAGS FREQ"
    )
    for position in satellites:
        elevation = (
            f"{degrees(position.elevation_rad):7.2f}"
            if position.elevation_rad is not None
            else "      -"
        )
        azimuth = (
            f"{degrees(position.azimuth_rad):8.2f}"
            if position.azimuth_rad is not None
            else "       -"
        )
        print(
            f"{position.constellation[:3]:>3} {position.satellite_id:3d} "
            f"{position.receiver_id:3d} {position.radius_m:10.0f} "
            f"{elevation} {azimuth} "
            f"{_value(position.range_m, '12.1f'):>12} "
            f"{_value(position.pseudorange_m, '14.1f'):>14} "
            f"{_value(position.approach_rate_mps, '+8.1f'):>8} "
            f"{_value(position.broadcast_ephemeris_age_s):>4} "
            f"{_value(position.state_time_ms):>8} "
            f"{_value(position.secondary_time_ms):>8} "
            f"{position.state_flags:08x} "
            f"{_value(position.glonass_frequency_channel):>4}"
        )


def _compact(data: dict[str, object]) -> str:
    return " ".join(f"{key}={_value(value)}" for key, value in data.items())


def _print_channel_details(channels: Sequence[DspTrackingChannel]) -> None:
    print(f"CHX n={len(channels)}")
    for entry in channels:
        calibration = entry.calibration
        cal = (
            f"{calibration.reference_word}/{calibration.hz_per_count:.9g}/"
            f"{calibration.effective_sample_clock_hz:.9g}"
            if calibration is not None
            else "-"
        )
        diagnostics = ",".join(f"{word:08x}" for word in entry.diagnostic_words)
        detail = {
            "ch": entry.channel,
            "fam": f"0x{entry.signal_family:02x}",
            "svid": entry.svid,
            "trk": entry.tracking_svid,
            "state": entry.state,
            "status": f"0x{entry.tracking_status:08x}",
            "lock": entry.lock_count,
            "addr": f"0x{entry.address:06x}",
            "freq": f"{entry.frequency_hz:.3f}",
            "wl": f"{entry.wavelength_m:.9f}",
            "dop": _value(entry.doppler_hz, "+.2f"),
            "norm": _value(entry.normalized_accumulator, ".3f"),
            "cal": cal,
            "diag": diagnostics,
            "raw": entry.raw.hex(),
        }
        print(f"  {_compact(detail)}")
        observation = entry.observation
        if observation is None:
            continue
        obs = asdict(observation)
        obs.pop("address", None)
        obs["addr"] = f"0x{observation.address:06x}"
        obs["phase_offset_cycles"] = observation.phase_offset_cycles
        print(f"  OBS ch={entry.channel} {_compact(obs)}")


def _print_receiver_details(dsp: DspReceiverDiagnostics) -> None:
    print(
        f"RXD notices={len(dsp.cached_notices)} navpos={len(dsp.nav_positions)} "
        f"navvel={len(dsp.nav_velocities)}"
    )
    for position in dsp.nav_positions:
        print(f"  NAVP {_compact(asdict(position))}")
    for velocity in dsp.nav_velocities:
        print(f"  NAVV {_compact(asdict(velocity))}")
    for base, notice in dsp.cached_notices:
        text = notice.raw.decode("latin1").rstrip("\r\n")
        print(f"  NOTE base=0x{base:06x} name={notice.name} text={text!r}")


def _floats(values: Iterable[float]) -> str:
    return "/".join(f"{value:.4g}" for value in values)


def _utc_text(name: str, utc: DspUtcParameters | None) -> str:
    if utc is None:
        return f"{name} -"
    week, time = utc.reference_week, utc.reference_time_s
    reference = "-" if week is None else f"{week}/{time}"
    change = f"{utc.future_leap_seconds}@{utc.leap_week}/{utc.leap_day}"
    return (
        f"{name} a0={utc.a0_s:+.3e} a1={utc.a1:+.3e} a2={utc.a2:+.3e} "
        f"ref={reference} ls={utc.leap_seconds} lsf={change}"
    )


def _print_navigation(nav: DspNavigationParameters) -> None:
    for name, utc in (
        ("GPS", nav.gps_utc),
        ("BDS", nav.beidou_utc),
        ("BDS3", nav.beidou3_utc),
        ("GAL", nav.galileo_utc),
    ):
        print(f"NAV UTC {_utc_text(name, utc)}")
    for name, model in (("GPS", nav.gps_klobuchar), ("BDS", nav.beidou_klobuchar)):
        if model is not None:
            print(
                f"NAV ION {name} alpha={_floats(model.alpha)} "
                f"beta={_floats(model.beta)} prn={model.source_prn}"
            )
    if nav.bdgim is not None:
        print(f"NAV ION BDGIM {_floats(nav.bdgim.coefficients)}")
    if nav.nequick is not None:
        storm = "".join("1" if flag else "0" for flag in nav.nequick.storm_flags)
        ai = (nav.nequick.ai0, nav.nequick.ai1, nav.nequick.ai2)
        print(f"NAV ION NEQUICK ai={_floats(ai)} storm={storm}")
    offset = nav.galileo_gps_offset
    if offset is not None:
        print(
            f"NAV GGTO a0={offset.a0g_s:+.3e} a1={offset.a1g:+.3e} "
            f"ref={offset.reference_week}/{offset.reference_time_s}"
        )
    glonass = nav.glonass_time
    if glonass is not None:
        print(
            f"NAV GLO N4={glonass.four_year_period} NT={glonass.day} "
            f"tau_gps={glonass.tau_gps_s:+.3e} tau_c={glonass.tau_c_s:+.3e} "
            f"b1={glonass.b1_s:+.4g} b2={glonass.b2:+.4g} kp={glonass.kp}"
        )
    print(f"NAV ALM gps={len(nav.gps_almanac)} glonass={len(nav.glonass_almanac)}")


def _print_ephemerides(ephemerides: Sequence[DspEphemeris]) -> None:
    print(f"EPH n={len(ephemerides)}")
    for entry in ephemerides:
        data = asdict(entry)
        if isinstance(entry, DspKeplerEphemeris):
            data["gps_week"] = entry.gps_week
            data["iode"] = entry.iode
        elif isinstance(entry, DspGalileoEphemeris | DspCnavEphemeris):
            data["gps_week"] = entry.gps_week
        print(f"  {_compact(data)}")


def _print_glonass_propagation(
    records: Sequence[DspGlonassPropagationRecord],
) -> None:
    print(f"GLOPROP n={len(records)}")
    for record in records:
        print(f"  {_compact(asdict(record))}")


@dataclass(frozen=True, slots=True)
class _Decoded:
    channels: tuple[DspTrackingChannel, ...]
    receiver: DspReceiverDiagnostics
    satellites: tuple[DspSatellitePosition, ...] | None
    ephemerides: tuple[DspEphemeris, ...]
    glonass_propagation: tuple[DspGlonassPropagationRecord, ...]
    navigation: DspNavigationParameters


def _decode(regions: Mapping[str, tuple[int, bytes]]) -> _Decoded:
    data = {name: content for name, (_, content) in regions.items()}
    satellites = (
        extract_dsp_satellite_positions(data)
        if any(name in data for name, _, _ in DSP_SATELLITE_STATE_WINDOWS)
        else None
    )
    return _Decoded(
        extract_dsp_tracking(regions),
        extract_dsp_receiver_diagnostics(regions),
        satellites,
        extract_dsp_ephemerides(data),
        extract_dsp_glonass_propagation(data),
        extract_dsp_navigation_parameters(regions),
    )


def _report(
    decoded: _Decoded,
    restored: bool | None,
    runtime_state: dict[str, object] | None,
) -> dict[str, object]:
    report: dict[str, object] = {
        "application_restored": restored,
        "runtime_state": runtime_state,
        "channels": [_channel_report(entry) for entry in decoded.channels],
        "receiver_state": _receiver_report(decoded.receiver),
    }
    if decoded.satellites is not None:
        report["satellite_positions"] = [asdict(entry) for entry in decoded.satellites]
    report["broadcast_ephemerides"] = [asdict(entry) for entry in decoded.ephemerides]
    report["glonass_propagation"] = [
        asdict(entry) for entry in decoded.glonass_propagation
    ]
    report["navigation_parameters"] = asdict(decoded.navigation)
    return report


def _print_snapshot(decoded: _Decoded, restored: bool | None) -> None:
    channels = decoded.channels
    satellites = decoded.satellites or ()
    print(f"DSP n={len(channels)} sats={len(satellites)}")
    _print_receiver_state(decoded.receiver, restored)
    _print_navigation(decoded.navigation)
    _print_channels(channels)
    if decoded.satellites is not None:
        _print_satellites(satellites)
    print("DETAIL")
    _print_channel_details(channels)
    _print_receiver_details(decoded.receiver)
    _print_ephemerides(decoded.ephemerides)
    _print_glonass_propagation(decoded.glonass_propagation)


def _counts(names: Iterable[str]) -> str:
    return " ".join(f"{name[:3]}={count}" for name, count in Counter(names).items())


def _cn0(values: Sequence[float]) -> str:
    return f"{fmean(values):.1f}/{max(values):.1f}" if values else "-"


def _print_follow_summary(
    index: int, memory: MemorySnapshot, decoded: _Decoded
) -> None:
    settings = memory.restoration is not None and memory.restoration.restored
    print(
        f"SNAP {index} utc={memory.started_utc:%H:%M:%S} "
        f"read={memory.read_seconds:.2f}s settings={'yes' if settings else 'no'}"
    )
    _print_receiver_state(decoded.receiver, memory.application_restored)
    channels = decoded.channels
    phase = sum(entry.observation is not None for entry in channels)
    print(
        f"CH n={len(channels)} obs={phase} "
        f"cn0={_cn0([entry.cn0_dbhz for entry in channels])} "
        f"{_counts(entry.constellation for entry in channels)}"
    )


def _live_range(log: list[dict[str, object]]) -> Callable[[Receiver, float], None]:
    """Poll RANGE once per second, which leaves the subscriptions unchanged."""

    def poll(receiver: Receiver, deadline: float) -> None:
        while deadline - monotonic() > 1.0:
            started = monotonic()
            try:
                samples = receiver.range_samples()
            except ResponseTimeout:
                continue
            systems = [SatelliteSystem(sample.key.system).name for sample in samples]
            cn0 = [sample.cn0_db_hz for sample in samples]
            satellites = {(s.key.system, s.key.prn) for s in samples}
            tow = samples[0].epoch % WEEK_SECONDS if samples else None
            log.append(
                {
                    "gps_tow_s": tow,
                    "signals": len(samples),
                    "satellites": len(satellites),
                    "cn0_mean_db_hz": fmean(cn0) if cn0 else None,
                    "cn0_max_db_hz": max(cn0) if cn0 else None,
                    "systems": dict(Counter(systems)),
                }
            )
            print(
                f"LIVE tow={_value(tow, '.1f')} sig={len(samples)} "
                f"sat={len(satellites)} cn0={_cn0(cn0)} {_counts(systems)}"
            )
            sleep(max(0.0, 1.0 - (monotonic() - started)))

    return poll


def _save_regions(directory: Path, regions: Mapping[str, tuple[int, bytes]]) -> None:
    directory.mkdir(parents=True)
    for name, (_, data) in regions.items():
        (directory / f"{name}.bin").write_bytes(data)


def _load_regions(
    directory: Path, windows: Sequence[MemoryWindow]
) -> dict[str, tuple[int, bytes]]:
    regions = {}
    satellite_names = {name for name, _, _ in DSP_SATELLITE_STATE_WINDOWS}
    for name, base, length in windows:
        path = directory / f"{name}.bin"
        if name not in ("tracking", "channels") and not path.exists():
            continue
        data = path.read_bytes()
        # Older archives hold 157 channel pointers and record-aligned prefixes
        # of the GPS and GLONASS satellite tables.
        prefix = (name == "channels" and len(data) % 4 == 0) or name in satellite_names
        if len(data) != length and not (prefix and 0 < len(data) < length):
            raise ValueError(f"{path} contains {len(data)} bytes, expected {length}")
        regions[name] = (base, data)
    return regions


def _follow(args: Namespace, windows: Sequence[MemoryWindow]) -> int:
    """Stream snapshots on a fixed cadence with live RANGE between them."""
    port = args.port or "/dev/ttyUSB0"
    reports: list[dict[str, object]] = []
    live: list[dict[str, object]] = []
    stopped: str | None = None
    complete = True
    try:
        for index, memory in enumerate(
            follow_memory(
                port,
                windows,
                helper=args.helper,
                baud=args.baud,
                interval=args.interval,
                snapshots=args.follow or None,
                live=_live_range(live),
            ),
            start=1,
        ):
            decoded = _decode(memory.regions)
            _print_follow_summary(index, memory, decoded)
            if args.save_ram is not None:
                _save_regions(args.save_ram / f"{index:04d}", memory.regions)
            runtime_state = restoration_report(memory.restoration)
            complete = complete and bool(
                memory.application_restored and runtime_state["restored"]
            )
            report = _report(decoded, memory.application_restored, runtime_state)
            report["snapshot"] = index
            report["started_utc"] = memory.started_utc.isoformat()
            report["read_seconds"] = memory.read_seconds
            reports.append(report)
    except KeyboardInterrupt:
        stopped = "interrupted"
    except UM982Error as error:
        # Keep the completed snapshots; follow_memory has already tried to
        # return the receiver to the application with its settings.
        stopped = str(error)
        print(f"error: {error}", file=sys.stderr)
    if args.json is not None:
        write_json({"snapshots": reports, "live": live, "stopped": stopped}, args.json)
    if stopped == "interrupted":
        return 130
    return 0 if reports and complete and stopped is None else 2


def main(argv: Sequence[str] | None = None) -> int:
    """Capture or replay a per-channel UM982 tracking snapshot."""
    parser = ExampleParser(prog="python3 -m examples.dsp_tracking", description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--port", help="serial device (default: /dev/ttyUSB0)")
    source.add_argument("--replay", type=Path, metavar="DIR", help="replay RAM windows")
    parser.add_argument("--baud", type=int, default=921600)
    parser.add_argument("--helper", type=Path, default=DEFAULT_READER)
    parser.add_argument(
        "--boot-menu", action="store_true", help="wait for an existing boot prompt"
    )
    parser.add_argument(
        "--save-ram", type=Path, metavar="DIR", help="archive RAM windows"
    )
    parser.add_argument(
        "--receiver-state", action="store_true", help="read additional DSP diagnostics"
    )
    parser.add_argument(
        "--satellite-states",
        action="store_true",
        help="read per-constellation satellite ECEF state tables",
    )
    parser.add_argument(
        "--follow",
        type=int,
        metavar="N",
        help="take N snapshots, 0 until Ctrl-C, with live RANGE between them",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=30.0,
        metavar="SECONDS",
        help="seconds between snapshot starts with --follow (default: 30)",
    )
    parser.add_argument("--json", type=Path, help="write the decoded records as JSON")
    args = parser.parse_args(argv)

    if args.replay is not None and (
        args.boot_menu
        or args.save_ram is not None
        or args.receiver_state
        or args.satellite_states
        or args.follow is not None
    ):
        parser.error(
            "--boot-menu, --save-ram, --receiver-state, --satellite-states and "
            "--follow require live capture"
        )
    if args.follow is not None and (args.follow < 0 or args.boot_menu):
        parser.error("--follow needs N >= 0 and a running application")
    if not isfinite(args.interval) or args.interval <= 0:
        parser.error("--interval must be finite and positive")
    if args.save_ram is not None and args.save_ram.exists():
        parser.error("--save-ram requires a new directory")
    directory = args.replay if args.replay is not None else args.save_ram
    windows: tuple[MemoryWindow, ...] = (
        *DSP_TRACKING_MEMORY_WINDOWS,
        DSP_TRACKING_CLOCK_REFERENCE_WINDOW,
        *DSP_EPHEMERIS_MEMORY_WINDOWS,
        *DSP_NAVIGATION_MEMORY_WINDOWS,
    )
    if args.replay is not None or args.receiver_state:
        windows += DSP_RECEIVER_MEMORY_WINDOWS
    if args.replay is not None or args.satellite_states:
        windows += DSP_SATELLITE_STATE_WINDOWS
        if not any(name == "gps_time" for name, _, _ in windows):
            windows += tuple(
                item for item in DSP_RECEIVER_MEMORY_WINDOWS if item[0] == "gps_time"
            )
    if directory is not None and args.follow is None:
        ram_files = tuple(directory / f"{name}.bin" for name, _, _ in windows)
        validate_file_paths({"json": args.json, "ram_windows": ram_files})
    if args.follow is not None:
        return _follow(args, windows)

    restored = None
    runtime_state: dict[str, object] | None = None
    if args.replay is not None:
        regions = _load_regions(args.replay, windows)
    else:
        port = args.port or "/dev/ttyUSB0"
        # The boot-menu session restarts the application, which reloads the
        # saved configuration. Runtime settings are captured first and
        # restored afterwards, unless the application is not running.
        with (
            nullcontext(None)
            if args.boot_menu
            else preserved_receiver_state(port, args.baud)
        ) as preserved:
            memory = capture_memory(
                port,
                windows,
                helper=args.helper,
                baud=args.baud,
                boot_menu_only=args.boot_menu,
            )
        regions = dict(memory.regions)
        restored = memory.application_restored
        if preserved is not None:
            runtime_state = restoration_report(preserved.restoration, preserved.error)
        if args.save_ram is not None:
            _save_regions(args.save_ram, regions)

    decoded = _decode(regions)
    _print_snapshot(decoded, restored)
    if args.json is not None:
        write_json(_report(decoded, restored, runtime_state), args.json)
    if restored is False or (
        runtime_state is not None and not runtime_state["restored"]
    ):
        return 2
    return 0 if decoded.channels else 1


if __name__ == "__main__":
    raise SystemExit(run(main))
