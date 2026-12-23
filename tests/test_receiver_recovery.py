"""Check recovery across arbitrary transport read boundaries."""

import pytest

from conftest import acknowledgement, rtcm, sentence
from test_lband_tables import BEAMS, TRACK
from test_protocol import binary
from um982py.errors import ProtocolError
from um982py.protocol import StreamDecoder
from um982py.protocol.binex import frame_binex_observations

LISTING = b"#UNILOGLIST,98,GPS,FINE,2400,123000,2400,0,18,1;\n< 1\n< GNGGA COM1 1\n"
BAD = b"$bad\n"
ACK = acknowledgement("RESET")
FRAMES = (sentence(b"GNGGA,1"), LISTING, rtcm(b"\x3e\xd0"), binary(b"payload"))


@pytest.mark.parametrize(
    "middle", [LISTING, BEAMS, TRACK, b"$NAVPOS,1\r\n", b"notice\n"]
)
@pytest.mark.parametrize(
    "broken", [BAD, b"$bad*00\r\n", b"\xe2\x7f\x00", binary(b"broken")[:-1] + b"\x00"]
)
def test_resync_preserves_following_frames_at_every_split(
    broken: bytes, middle: bytes
) -> None:
    wire = broken + middle + ACK
    for split in range(len(wire) + 1):
        decoder = StreamDecoder()
        messages = decoder.feed(wire[:split]) + decoder.feed(wire[split:])
        assert [m.raw for m in messages] == [middle, ACK], split
        assert decoder.discarded_bytes == len(broken)
        assert len(decoder.errors) == 1
        decoder.finish()


def test_strict_recovery_stops_at_the_failed_line() -> None:
    decoder = StreamDecoder(strict=True)
    with pytest.raises(ProtocolError):
        decoder.feed(BAD + LISTING + ACK)
    assert decoder.pending == LISTING + ACK
    assert [m.raw for m in decoder.feed(b"")] == [LISTING, ACK]


def test_mixed_stream_recovers_byte_by_byte_and_in_bursts() -> None:
    frames = (*FRAMES, frame_binex_observations(b"\x05" + bytes(7)), TRACK, ACK)
    wire = b"".join(BAD + raw for raw in frames)
    for size in (1, 2, 7, 31, 64, 256, 65536):
        decoder = StreamDecoder()
        output = [
            m.raw
            for i in range(0, len(wire), size)
            for m in decoder.feed(wire[i : i + size])
        ]
        decoder.finish()
        assert tuple(output) == frames
        assert decoder.discarded_bytes == len(BAD) * len(frames)
