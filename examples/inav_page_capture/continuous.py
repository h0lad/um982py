"""Capture consecutive Galileo E1-B page parts from the KU Leuven feed."""

import csv
import json
from collections.abc import Sequence
from pathlib import Path
from time import monotonic, sleep
from urllib.request import Request, urlopen

from examples._console import ExampleParser, run, write_json
from um982py.experimental import assemble_inav_word
from um982py.field_data import file_sha256
from um982py.gnss import WEEK_SECONDS

FEED_URL = "https://osnmalib.eu/septentrio/subframe_bits"
_SUBFRAME_SECONDS = 30
_PAGE_BYTES = 30
_PART_BYTES = _PAGE_BYTES // 2
_FEED_WINDOW_SECONDS = 12 * _SUBFRAME_SECONDS
_EMPTY_SUBFRAME = (b"",) * (_SUBFRAME_SECONDS // 2)
_MISSING_PAGE = bytes(_PAGE_BYTES)
_MAX_RESPONSE_BYTES = 2 * 1024**2

type Subframes = dict[int, dict[int, tuple[bytes, ...]]]


def parse_subframes(data: object) -> Subframes:
    """Decode reported E1-B slots and verify CRC-checked time and SVID anchors."""
    if not isinstance(data, list) or not data:
        raise ValueError("expected a nonempty array of I/NAV subframes")
    frames: Subframes = {}
    for row in data:
        if not isinstance(row, dict):
            raise ValueError("invalid I/NAV subframe")
        week, tow, satellites = row.get("WN"), row.get("TOW"), row.get("svid_bits")
        if (
            type(week) is not int
            or week < 0
            or type(tow) is not int
            or not 0 <= tow < WEEK_SECONDS
            or tow % _SUBFRAME_SECONDS
            or not isinstance(satellites, dict)
        ):
            raise ValueError("invalid I/NAV subframe timestamp or satellite table")
        frame = week * WEEK_SECONDS + tow
        if frame in frames:
            raise ValueError("duplicate I/NAV subframe timestamp")
        pages_by_svid: dict[int, tuple[bytes, ...]] = {}
        for label, signals in satellites.items():
            if not isinstance(label, str) or not label.isdecimal():
                raise ValueError("invalid I/NAV satellite identifier")
            svid = int(label)
            if (
                not 1 <= svid <= 63
                or svid in pages_by_svid
                or not isinstance(signals, dict)
            ):
                raise ValueError("invalid I/NAV satellite entry")
            slots = signals.get("E1-B")
            if slots is None:
                continue
            if not isinstance(slots, list) or len(slots) != len(_EMPTY_SUBFRAME):
                raise ValueError("expected 15 E1-B page slots per Galileo subframe")
            pages = []
            for index, value in enumerate(slots):
                if value is None or value == "":
                    pages.append(b"")
                    continue
                if not isinstance(value, str) or len(value) != _PAGE_BYTES * 2:
                    raise ValueError("expected a 30-byte E1-B page or an empty slot")
                page = bytes.fromhex(value)
                if len(page) != _PAGE_BYTES:
                    raise ValueError("invalid E1-B page width")
                word = assemble_inav_word(page[:_PART_BYTES], page[_PART_BYTES:])
                if word is not None and word.svid is not None and word.svid != svid:
                    raise ValueError("I/NAV word 4 disagrees with its reported SVID")
                if (
                    word is not None
                    and word.timing is not None
                    and (
                        word.timing.week_number != week % 4096
                        or word.timing.time_of_week != tow + 2 * index + 1
                    )
                ):
                    raise ValueError("I/NAV word 5 disagrees with its reported slot")
                pages.append(page)
            pages_by_svid[svid] = tuple(pages)
        frames[frame] = pages_by_svid
    return frames


def merge_subframes(target: Subframes, incoming: Subframes, after: int) -> None:
    """Deduplicate rolling snapshots and fill late slots without hiding conflicts."""
    for epoch, satellites in incoming.items():
        if epoch <= after:
            continue
        frame = target.setdefault(epoch, {})
        for svid, slots in satellites.items():
            previous = frame.get(svid, _EMPTY_SUBFRAME)
            if any(a and b and a != b for a, b in zip(previous, slots, strict=True)):
                raise ValueError(
                    f"conflicting E1-B pages for E{svid:02d} at GST {epoch}"
                )
            frame[svid] = tuple(a or b for a, b in zip(previous, slots, strict=True))


def write_stream(frames: Subframes, first: int, path: Path) -> dict[str, object]:
    """Write one aligned CSV row per satellite and report missing and invalid pages."""
    epochs = range(first, max(frames) + _SUBFRAME_SECONDS, _SUBFRAME_SECONDS)
    satellites = sorted({svid for frame in frames.values() for svid in frame})
    if not satellites:
        raise ValueError("the new subframes contain no E1-B streams")
    coverage = {}
    verified_total = 0
    rows = []
    for svid in satellites:
        slots = [
            slot
            for epoch in epochs
            for slot in frames.get(epoch, {}).get(svid, _EMPTY_SUBFRAME)
        ]
        present = sum(bool(slot) for slot in slots)
        verified = sum(
            assemble_inav_word(slot[:_PART_BYTES], slot[_PART_BYTES:]) is not None
            for slot in slots
            if slot
        )
        verified_total += verified
        coverage[svid] = {
            "nominal_crc_verified_pages": verified,
            "other_present_pages": present - verified,
            "missing_pages": len(slots) - present,
        }
        data = b"".join(slot or _MISSING_PAGE for slot in slots)
        rows.append((svid, len(data) * 8, data.hex()))
    if not verified_total:
        raise ValueError("the capture contains no CRC-verified nominal E1-B page")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="ascii", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("SVID", "NumNavBits", "NavBitsHEX"))
        writer.writerows(rows)
    return {
        "first_subframe_gst_seconds": epochs.start,
        "last_subframe_gst_seconds": epochs[-1],
        "subframes_received": len(frames),
        "subframes_missing": len(epochs) - len(frames),
        "nominal_crc_verified_pages": verified_total,
        "satellites": coverage,
    }


def _download(timeout: float) -> Subframes:
    request = Request(FEED_URL, headers={"Cache-Control": "no-cache"})
    with urlopen(request, timeout=timeout) as response:  # noqa: S310
        payload = response.read(_MAX_RESPONSE_BYTES + 1)
    if len(payload) > _MAX_RESPONSE_BYTES:
        raise ValueError("I/NAV feed response exceeds 2 MiB")
    return parse_subframes(json.loads(payload))


def main(argv: Sequence[str] | None = None) -> int:
    parser = ExampleParser(description=__doc__)
    parser.add_argument(
        "--duration",
        type=float,
        default=90.0,
        help="seconds to collect after reading the initial feed window",
    )
    parser.add_argument(
        "--poll-interval",
        type=float,
        default=10.0,
        help="seconds between feed requests",
    )
    parser.add_argument("--csv", type=Path, required=True, help="new replay CSV path")
    parser.add_argument("--json", type=Path, help="optional capture coverage report")
    args = parser.parse_args(argv)
    if args.csv.exists():
        parser.error("the capture CSV already exists")
    if not 0 < args.poll_interval < float("inf"):
        parser.error("poll interval must be finite and positive")
    baseline = max(_download(timeout=10))
    frames: Subframes = {}
    failed_requests = 0
    last_error = None
    deadline = monotonic() + args.duration
    interrupted = False
    try:
        while (remaining := deadline - monotonic()) > 0:
            sleep(min(args.poll_interval, remaining))
            try:
                incoming = _download(timeout=10)
            except OSError as error:
                failed_requests += 1
                last_error = error
                continue
            if max(incoming) - baseline > args.duration + _FEED_WINDOW_SECONDS:
                raise ValueError("I/NAV feed time jumped beyond the collection window")
            merge_subframes(frames, incoming, baseline)
    except KeyboardInterrupt:
        if not frames:
            raise
        interrupted = True
    if not frames:
        detail = f" (last request error: {last_error})" if last_error else ""
        raise ValueError(f"the I/NAV feed supplied no new subframes{detail}")
    coverage = write_stream(frames, baseline + _SUBFRAME_SECONDS, args.csv)
    write_json(
        {
            "source": FEED_URL,
            "failed_requests": failed_requests,
            "interrupted": interrupted,
            "stream_sha256": file_sha256(args.csv),
            **coverage,
        },
        args.json,
    )
    return 130 if interrupted else 0


if __name__ == "__main__":
    raise SystemExit(run(main))
