"""Merge GPS observations from bounded um982py RINEX recording segments."""

import os
import re
import shutil
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import TextIO

_IDENTITY = (
    "MARKER NAME",
    "MARKER TYPE",
    "OBSERVER / AGENCY",
    "REC # / TYPE / VERS",
    "ANT # / TYPE",
    "APPROX POSITION XYZ",
    "ANTENNA: DELTA H/E/N",
)
_PLACEHOLDERS = frozenset(
    {
        "Approximate position unknown; zeros are placeholders",
        "Antenna delta unknown; zeros are placeholders",
    }
)


@dataclass(frozen=True, slots=True)
class MergeResult:
    """Counts of merged epochs and conservative carrier-arc resets."""

    epochs: int
    gps_satellite_records: int
    non_gps_satellite_records: int
    boundary_phase_resets: int


@dataclass(frozen=True, slots=True)
class _Header:
    lines: tuple[str, ...]
    gps_codes: tuple[str, ...]
    identity: tuple[tuple[str, str], ...]
    l2c_declaration: tuple[str, ...]
    placeholders: frozenset[str]


def _read_header(path: Path) -> _Header:
    lines: list[str] = []
    codes: list[str] = []
    identity: dict[str, str] = {}
    comments: list[str] = []
    placeholders: set[str] = set()
    expected: int | None = None
    active = ""
    gps_phase_unknown = False
    gps_time = False
    native = False
    version_ok = False
    with path.open(encoding="ascii") as stream:
        for raw in stream:
            line = raw.rstrip("\r\n")
            lines.append(line)
            label = line[60:].strip()
            if label == "RINEX VERSION / TYPE":
                if line[:9].strip() != "3.05" or "OBSERVATION DATA" not in line[:60]:
                    raise ValueError("segments must be RINEX 3.05 observations")
                version_ok = True
            if label in _IDENTITY:
                if label in identity:
                    raise ValueError(f"duplicate {label} header")
                identity[label] = line[:60]
            if label == "COMMENT":
                native |= line[:60].startswith("Native RANGE input; GPST epochs")
                if line[:60].startswith("Type-9 L2C attribute supplied"):
                    comments.append(line[:60])
                if line[:60].strip() in _PLACEHOLDERS:
                    placeholders.add(line[:60].strip())
            if label == "SYS / # / OBS TYPES":
                if line[:1].strip():
                    active = line[0]
                    if active == "G":
                        if expected is not None:
                            raise ValueError("duplicate GPS observation header")
                        expected = int(line[3:6])
                if active == "G":
                    codes.extend(line[7:60].split())
            if label == "SYS / PHASE SHIFT" and line[:1] == "G":
                if line[1:60].strip():
                    raise ValueError("merge requires unknown GPS phase alignment")
                gps_phase_unknown = True
            if label == "TIME OF FIRST OBS":
                gps_time = line[48:51] == "GPS"
            if label == "END OF HEADER":
                break
        else:
            raise ValueError("RINEX header is incomplete")
    if (
        not version_ok
        or not native
        or not gps_time
        or not gps_phase_unknown
        or expected is None
        or not codes
        or expected != len(codes)
        or len(set(codes)) != len(codes)
        or any(len(code) != 3 or code[0] not in "CLDS" for code in codes)
        or any(key not in identity for key in _IDENTITY)
    ):
        raise ValueError("unsupported or incomplete um982py GPS observation header")
    return _Header(
        tuple(lines),
        tuple(codes),
        tuple(sorted(identity.items())),
        tuple(comments),
        frozenset(placeholders),
    )


type _Moment = tuple[int, int, int, int, int, Decimal]


def _epoch(line: str) -> tuple[int, int, int, int, int, Decimal]:
    parts = line[1:].split()
    if len(parts) < 8 or parts[6] != "0":
        raise ValueError("only normal RINEX observation epochs are supported")
    try:
        year, month, day, hour, minute = map(int, parts[:5])
        seconds = Decimal(parts[5])
        datetime(year, month, day, hour, minute)
        if not seconds.is_finite() or not 0 <= seconds < 60:
            raise ValueError("invalid epoch seconds")
    except (InvalidOperation, ValueError) as error:
        raise ValueError("invalid RINEX epoch") from error
    return year, month, day, hour, minute, seconds


def _header_line(content: str, label: str) -> str:
    return f"{content:<60}{label}\n"


@dataclass(frozen=True, slots=True)
class _MergeCounts:
    epochs: int
    gps_records: int
    other_records: int
    phase_resets: int
    first_moment: _Moment | None


def _require_matching_station_metadata(headers: Sequence[_Header]) -> None:
    reference = headers[0]
    if any(
        header.identity != reference.identity
        or header.l2c_declaration != reference.l2c_declaration
        or header.placeholders != reference.placeholders
        for header in headers[1:]
    ):
        raise ValueError(
            "station metadata or signal declarations differ between segments"
        )


def _skip_to_epoch_records(stream: TextIO) -> None:
    for line in stream:
        if line[60:].strip() == "END OF HEADER":
            return


def _checked_epoch_moment(epoch_line: str, previous: _Moment | None) -> _Moment:
    if not epoch_line.startswith(">"):
        raise ValueError("expected RINEX epoch record")
    moment = _epoch(epoch_line)
    if previous is not None and moment <= previous:
        raise ValueError("segment epochs overlap or are out of order")
    return moment


def _epoch_satellite_count(epoch_line: str) -> int:
    count = int(epoch_line[32:35])
    if count < 0:
        raise ValueError("invalid RINEX satellite count")
    return count


def _read_satellite_record(stream: TextIO) -> str:
    raw = stream.readline()
    if not raw:
        raise ValueError("truncated RINEX satellite records")
    record = raw.rstrip("\r\n")
    if len(record) < 3 or record[0] not in "GRSECJI" or not record[1:3].isdigit():
        raise ValueError("invalid RINEX satellite record")
    return record


def _flag_carrier_arc_reset(
    record: str,
    header: _Header,
    codes: tuple[str, ...],
    seen_phase: set[tuple[str, str]],
    *,
    first_segment: bool,
) -> tuple[str, int]:
    fields = {}
    for i, original_code in enumerate(header.gps_codes):
        # Native exports use F14.3 plus LLI and SSI. Only trailing blanks
        # may be omitted. Padding a partial number would change its value.
        field = record[3 + 16 * i : 3 + 16 * (i + 1)].ljust(16)
        if field[:14].strip() and not re.fullmatch(
            r" *-?[0-9]+[.][0-9]{3}", field[:14]
        ):
            raise ValueError(
                f"invalid RINEX observation field for {record[:3]} {original_code}"
            )
        if field[14] not in " 01234567":
            raise ValueError("invalid RINEX loss-of-lock flag")
        fields[original_code] = field
    values = []
    resets = 0
    for code in codes:
        field = fields.get(code, " " * 16)
        key = (record[:3], code)
        if code.startswith("L") and field[:14].strip() and key not in seen_phase:
            seen_phase.add(key)
            if not first_segment:
                flag = field[14]
                value = int(flag) if flag.strip() else 0
                field = field[:14] + str(value | 1) + field[15:]
                resets += 1
        values.append(field)
    return record[:3] + "".join(values) + "\n", resets


def _write_merged_epochs(
    body: TextIO,
    paths: Sequence[Path],
    headers: Sequence[_Header],
    codes: tuple[str, ...],
) -> _MergeCounts:
    epochs = gps_records = other_records = phase_resets = 0
    previous: _Moment | None = None
    first_moment: _Moment | None = None
    for segment_index, (path, header) in enumerate(zip(paths, headers, strict=True)):
        seen_phase: set[tuple[str, str]] = set()
        with path.open(encoding="ascii") as stream:
            _skip_to_epoch_records(stream)
            for epoch_line in stream:
                moment = _checked_epoch_moment(epoch_line, previous)
                previous = moment
                satellites: list[str] = []
                for _ in range(_epoch_satellite_count(epoch_line)):
                    record = _read_satellite_record(stream)
                    if record[0] != "G":
                        other_records += 1
                        continue
                    record, resets = _flag_carrier_arc_reset(
                        record,
                        header,
                        codes,
                        seen_phase,
                        first_segment=segment_index == 0,
                    )
                    phase_resets += resets
                    satellites.append(record)
                if not satellites:
                    continue
                if first_moment is None:
                    first_moment = moment
                body.write(epoch_line[:32] + f"{len(satellites):3d}" + epoch_line[35:])
                body.writelines(satellites)
                epochs += 1
                gps_records += len(satellites)
    return _MergeCounts(epochs, gps_records, other_records, phase_resets, first_moment)


def _first_observation_line(moment: _Moment) -> str:
    year, month, day, hour, minute, seconds = moment
    return f"{year:6d}{month:6d}{day:6d}{hour:6d}{minute:6d}{seconds:13.7f}     GPS"


def _write_observation_type_lines(destination: TextIO, codes: tuple[str, ...]) -> None:
    for start in range(0, len(codes), 13):
        prefix = f"G  {len(codes):3d}" if start == 0 else "      "
        row = "".join(f" {code}" for code in codes[start : start + 13])
        destination.write(_header_line(prefix + row, "SYS / # / OBS TYPES"))
    destination.write(_header_line("G", "SYS / PHASE SHIFT"))


def _write_merged_header(
    destination: TextIO, header: _Header, codes: tuple[str, ...], first: _Moment
) -> None:
    for line in header.lines:
        label = line[60:].strip()
        if label == "PGM / RUN BY / DATE":
            created = datetime.now(UTC).strftime("%Y%m%d %H%M%S UTC")
            destination.write(
                _header_line(f"{'um982py-merge':<20}{'':20}{created:<20}", label)
            )
            destination.write(
                _header_line("GPS segments merged with carrier arc resets", "COMMENT")
            )
        elif label in {
            "SYS / # / OBS TYPES",
            "SYS / PHASE SHIFT",
            "GLONASS SLOT / FRQ #",
            "GLONASS COD/PHS/BIS",
            "TIME OF LAST OBS",
        }:
            continue
        elif label == "TIME OF FIRST OBS":
            _write_observation_type_lines(destination, codes)
            destination.write(_header_line(_first_observation_line(first), label))
        else:
            destination.write(line + "\n")


def merge_gps_observations(
    inputs: Sequence[str | os.PathLike[str]], output: str | os.PathLike[str]
) -> MergeResult:
    """Merge um982py RANGE exports with unknown phase alignment into GPS RINEX.

    Inputs must be in time order and agree on station metadata, including
    placeholders. Validation precedes output. Each carrier's first observation
    after a segment boundary gets a loss-of-lock flag. Output contains only GPS.
    """
    if not inputs:
        raise ValueError("at least one segment is required")
    paths = [Path(path) for path in inputs]
    output = Path(output)
    if output.exists():
        raise FileExistsError(f"output already exists: {output}")
    headers = [_read_header(path) for path in paths]
    _require_matching_station_metadata(headers)
    codes = tuple(sorted({code for header in headers for code in header.gps_codes}))
    with tempfile.TemporaryFile(mode="w+t", encoding="ascii", newline="") as body:
        counts = _write_merged_epochs(body, paths, headers, codes)
        if counts.first_moment is None:
            raise ValueError("segments contain no GPS observations")
        body.seek(0)
        with output.open("x", encoding="ascii", newline="") as destination:
            _write_merged_header(destination, headers[0], codes, counts.first_moment)
            shutil.copyfileobj(body, destination)
    return MergeResult(
        counts.epochs, counts.gps_records, counts.other_records, counts.phase_resets
    )
