"""Measure Galileo CED acquisition after controlled erasures of broadcast words."""

from argparse import ArgumentTypeError
from collections.abc import Sequence
from itertools import pairwise
from pathlib import Path

from examples._console import ExampleParser, run, write_json
from um982py.experimental import (
    InavWord,
    assemble_inav_word,
    read_inav_stream_csv,
    recover_fec2_ced,
)
from um982py.field_data import file_sha256
from um982py.gnss import WEEK_SECONDS

_FULL = (1, 2, 3, 4)
_CED_TYPES = frozenset((*_FULL, 17, 18, 19, 20))
_GST_PERIOD = 4096 * WEEK_SECONDS


def _erasures(text: str) -> frozenset[int]:
    if text == "none":
        return frozenset()
    message = "use comma-separated CED word types 1 through 4 or 'none'"
    try:
        result = frozenset(map(int, text.split(",")))
    except ValueError as error:
        raise ArgumentTypeError(message) from error
    if not result <= set(_FULL):
        raise ArgumentTypeError(message)
    return result


def _compare_frame(
    words: Sequence[tuple[int, InavWord]], erased: frozenset[int]
) -> dict[str, object] | None:
    reference: dict[int, bytes] = {}
    for _, word in words:
        if word.word_type in _FULL:
            previous = reference.setdefault(word.word_type, word.content)
            if previous != word.content:
                return None
    if (
        len(reference) != len(_FULL)
        or len({int.from_bytes(data[:2], "big") & 0x3FF for data in reference.values()})
        != 1
    ):
        return None

    received: dict[int, InavWord] = {}
    legacy = fec2 = reduced = None
    recovered_types: tuple[int, ...] = ()
    expected = tuple(reference[kind] for kind in _FULL)
    for elapsed, word in words:
        kind = word.word_type
        if kind in erased:
            continue
        if kind == 16 and reduced is None:
            reduced = elapsed
        if kind not in _CED_TYPES:
            continue
        received.setdefault(kind, word)
        if legacy is None and all(kind in received for kind in _FULL):
            legacy = elapsed
        if fec2 is None and len(received) >= 4:
            result = recover_fec2_ced(received)
            if result is not None:
                if result.words != expected:
                    raise ValueError("FEC2 output differs from the reference CED")
                fec2 = elapsed
                recovered_types = result.recovered_types
            elif legacy is not None:
                fec2 = legacy
    return {
        "legacy_full_seconds": legacy,
        "fec2_full_seconds": fec2,
        "reduced_seconds": reduced,
        "bit_exact_recovered_types": list(recovered_types),
    }


def benchmark(
    parts: Sequence[bytes], erased: frozenset[int]
) -> list[dict[str, object]]:
    """Score only subframes containing all four original, CRC-checked CED words."""
    words = [
        (index, word)
        for index, (a, b) in enumerate(pairwise(parts))
        if (word := assemble_inav_word(a, b)) is not None
    ]
    origins = {
        (word.timing.gst_seconds - index) % _GST_PERIOD
        for index, word in words
        if word.word_type == 5
        and word.timing is not None
        and 0 <= word.timing.time_of_week < WEEK_SECONDS
        and word.timing.time_of_week % 2 == 1
    }
    if len(origins) != 1:
        return []
    origin = origins.pop()
    frames: dict[int, list[tuple[int, InavWord]]] = {}
    for index, word in words:
        # Galileo nominal E1-B word timing marks the odd second.
        gst = (origin + index) % _GST_PERIOD
        slot = gst % 30
        first_index = index - slot + 1
        if 0 <= first_index <= len(parts) - 30:
            frames.setdefault(gst - slot, []).append((slot + 1, word))
    return [
        {"subframe_gst_seconds": start, **result}
        for start, frame in frames.items()
        if (result := _compare_frame(frame, erased)) is not None
    ]


def main(argv: Sequence[str] | None = None) -> int:
    parser = ExampleParser(description=__doc__)
    parser.add_argument("--stream-csv", type=Path, required=True)
    parser.add_argument("--svid", type=int)
    parser.add_argument("--erase-words", type=_erasures, default="2,4")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)
    streams = read_inav_stream_csv(args.stream_csv)
    if args.svid is not None and args.svid not in streams:
        parser.error("the selected SVID is absent from the stream")
    rows = [
        {"svid": svid, **row}
        for svid, parts in streams.items()
        if args.svid is None or svid == args.svid
        for row in benchmark(parts, args.erase_words)
    ]
    write_json(
        {
            "stream_sha256": file_sha256(args.stream_csv),
            "erased_word_types": sorted(args.erase_words),
            "subframes": rows,
        },
        args.json,
    )
    return 0 if rows else 1


if __name__ == "__main__":
    raise SystemExit(run(main))
