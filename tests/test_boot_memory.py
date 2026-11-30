import binascii
import struct
from pathlib import Path
from types import SimpleNamespace

import pytest

from um982py.errors import BootMenuError, TransportError
from um982py.experimental import (
    BootMemoryReader,
    boot_memory,
    image_record,
    sync_packet,
    xmodem_packet,
)
from um982py.experimental.boot_memory import _Wire, capture_memory, follow_memory


def test_sync_packet_scales_with_baud() -> None:
    assert sync_packet(115200) == b"T@T@" * 2
    assert sync_packet(921600) == b"T@T@" * 16
    assert sync_packet(460800) == b"T@T@" * 8


def test_image_record_round_trips_payload() -> None:
    payload = bytes(range(64))
    record = image_record(payload)
    assert len(record) == 32 + len(payload)
    words = [int.from_bytes(record[i : i + 4], "little") for i in range(0, 28, 4)]
    assert words[0] == 0xA6A7A8A9
    assert words[2] == 0x200000
    assert words[3] == len(payload)
    word_sum = sum(struct.unpack(f"<{len(payload) // 4}I", payload)) & 0xFFFFFFFF
    assert words[6] == word_sum
    header_crc = int.from_bytes(record[28:30], "little")
    assert header_crc == binascii.crc_hqx(record[:28], 0)


def test_image_record_pads_to_word_boundary() -> None:
    record = image_record(b"\x01")
    assert len(record) % 4 == 0
    assert record[32:] == b"\x01\x00\x00\x00"


def test_xmodem_packet_frames_block_with_crc() -> None:
    block = bytes(128)
    packet = xmodem_packet(7, block)
    assert packet[:3] == b"\x01\x07\xf8"
    assert packet[3 + 128 :] == binascii.crc_hqx(block, 0).to_bytes(2, "big")


def test_xmodem_packet_rejects_short_block() -> None:
    with pytest.raises(ValueError, match="128 bytes"):
        xmodem_packet(1, bytes(64))


def test_boot_menu_error_is_a_transport_error() -> None:
    assert issubclass(BootMenuError, TransportError)


class _FakePort:
    """Scripted serial port returning queued response blocks."""

    def __init__(self, responses: list[bytes]) -> None:
        self.responses = list(responses)
        self.pending = bytearray()
        self.writes: list[bytes] = []

    def read(self, size: int) -> bytes:
        while not self.pending and self.responses:
            self.pending.extend(self.responses.pop(0))
        data = bytes(self.pending[:size])
        del self.pending[:size]
        return data

    def write(self, data: bytes) -> int:
        self.writes.append(data)
        return len(data)

    def close(self) -> None:
        return None


def _reader_with(responses: list[bytes]) -> BootMemoryReader:
    reader = BootMemoryReader.__new__(BootMemoryReader)
    reader._wire = _Wire(_FakePort(responses))
    reader._port = None
    reader.application_restored = None
    return reader


def test_connect_at_existing_boot_menu(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    helper = tmp_path / "reader.bin"
    helper.write_bytes(b"test")
    port = _FakePort(
        [
            b"",
            b"boot>",
            b"## Ready for binary (xmodem)\r\nC",
            b"\x06",
            b"\x06UM982RAM2\r\n",
            b"$GNGGA",
            b"#VERSION;UM982,",
        ]
    )
    monkeypatch.setattr("serial.Serial", lambda *_args, **_kwargs: port)
    with BootMemoryReader.connect(
        "serial", helper=helper, boot_menu_only=True
    ) as reader:
        assert port.writes[0] == b"3\r"
        assert len(port.writes) == 3
        assert port.writes[-1] == b"\x04"
    assert port.writes[3:] == [b"Q", b"\r\nVERSION\r\n"]
    assert reader.application_restored is True


# Blocks produced by the helper's compressor for these inputs (bit-exact Python
# model of the 'Z' request, cross-checked with the reference LZ4 decoder).
LZ4_VECTORS = {
    "short": (b"\x10\x20\x30\x40", "4010203040"),
    "zeros": (bytes(300), "1f000100ff14500000000000"),
    "repeat": (b"GNSS" * 8 + b"tail-12345", "4f474e5353040009a07461696c2d3132333435"),
    "literals": (
        bytes(range(40)),
        "f019000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f"
        "2021222324252627",
    ),
}


def _read_response(
    address: int,
    length: int,
    block: bytes,
    checksum: int,
    *,
    block_size: int | None = None,
) -> bytes:
    return (
        b"noise-URZ1"
        + struct.pack("<II", address, length)
        + block
        + struct.pack("<II", len(block) if block_size is None else block_size, checksum)
    )


@pytest.mark.parametrize("name", LZ4_VECTORS)
def test_read_decodes_the_compressed_block(name: str) -> None:
    data, block = LZ4_VECTORS[name]
    reader = _reader_with(
        [_read_response(0x400000, len(data), bytes.fromhex(block), sum(data))]
    )
    assert reader.read(0x400000, len(data)) == data
    assert reader._wire.port.writes == [b"Z" + struct.pack("<II", 0x400000, len(data))]


def test_read_rejects_mismatched_range_echo() -> None:
    data, block = LZ4_VECTORS["short"]
    reader = _reader_with([_read_response(0x999999, 4, bytes.fromhex(block), 0)])
    with pytest.raises(BootMenuError, match="returned range"):
        reader.read(0x400000, len(data))


def test_read_rejects_checksum_mismatch() -> None:
    data, block = LZ4_VECTORS["repeat"]
    reader = _reader_with(
        [_read_response(0x400000, len(data), bytes.fromhex(block), 0)]
    )
    with pytest.raises(BootMenuError, match="checksum mismatch"):
        reader.read(0x400000, len(data))


def test_read_rejects_block_size_mismatch() -> None:
    data, block = LZ4_VECTORS["zeros"]
    response = _read_response(
        0x400000, len(data), bytes.fromhex(block), sum(data), block_size=99
    )
    with pytest.raises(BootMenuError, match="block size"):
        _reader_with([response]).read(0x400000, len(data))


@pytest.mark.parametrize(
    "block",
    [
        "000500",  # match before any output
        "50010203040500",  # literals overrun the requested length
        "1f0001ff",  # match overruns the requested length
    ],
)
def test_read_rejects_invalid_blocks(block: str) -> None:
    reader = _reader_with([_read_response(0x400000, 4, bytes.fromhex(block), 0)])
    with pytest.raises(BootMenuError, match=r"overruns|Invalid match"):
        reader.read(0x400000, 4)


def test_read_rejects_out_of_range_length() -> None:
    reader = _reader_with([])
    with pytest.raises(ValueError, match="Read length"):
        reader.read(0x400000, 0)
    with pytest.raises(ValueError, match="Read length"):
        reader.read(0x400000, 0x10001)


def test_read_windows_splits_requests_at_the_helper_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reader = _reader_with([])
    requests: list[tuple[int, int]] = []

    def read(address: int, length: int) -> bytes:
        requests.append((address, length))
        return bytes(length)

    monkeypatch.setattr(reader, "read", read)
    regions = reader.read_windows((("a", 0x318000, 0x18000), ("b", 0x13D443B0, 20)))
    assert requests == [(0x318000, 0x10000), (0x328000, 0x8000), (0x13D443B0, 20)]
    assert regions == {"a": (0x318000, bytes(0x18000)), "b": (0x13D443B0, bytes(20))}


def _fake_session(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Patch the boot-menu session and receiver reconnects of follow_memory."""
    events: list[str] = []

    class Reader:
        application_restored = True

        def __enter__(self) -> Reader:
            events.append("boot")
            return self

        def __exit__(self, *args: object) -> None:
            events.append("reset")

        def read_windows(self, windows: object) -> dict[str, tuple[int, bytes]]:
            events.append("read")
            return {"w": (0x400000, b"\x01\x02")}

    class Receiver:
        def close(self) -> None:
            events.append("close")

    monkeypatch.setattr(BootMemoryReader, "connect", lambda *a, **k: Reader())
    monkeypatch.setattr(boot_memory.Receiver, "connect", lambda *a, **k: Receiver())
    monkeypatch.setattr(boot_memory, "snapshot_receiver_state", lambda _: "before")

    def reopen(port: str, baud: int, expected: object) -> tuple[Receiver, object]:
        assert expected == "before"
        events.append("restore")
        return Receiver(), SimpleNamespace(restored=True)

    monkeypatch.setattr(boot_memory, "reopen_restored", reopen)
    monkeypatch.setattr(boot_memory, "sleep", lambda _: events.append("sleep"))
    return events


def test_capture_memory_reads_windows_in_one_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events = _fake_session(monkeypatch)
    snapshot = capture_memory("serial", (("w", 0x400000, 2),), helper=Path("r.bin"))
    assert events == ["boot", "read", "reset"]
    assert snapshot.data == {"w": b"\x01\x02"}
    assert snapshot.application_restored is True
    assert snapshot.restoration is None
    assert snapshot.started_utc <= snapshot.finished_utc


def test_follow_memory_restores_settings_and_runs_live_between_snapshots(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events = _fake_session(monkeypatch)
    snapshots = follow_memory(
        "serial",
        (("w", 0x400000, 2),),
        helper=Path("r.bin"),
        interval=5,
        snapshots=2,
        live=lambda receiver, deadline: events.append("live"),
    )
    restored = [snapshot.restoration.restored for snapshot in snapshots]
    assert restored == [True, True]
    assert events == [
        "close",
        *("boot", "read", "reset", "restore", "live", "close", "sleep"),
        *("boot", "read", "reset", "restore", "close"),
    ]


def test_follow_memory_restores_settings_after_a_failed_capture(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events = _fake_session(monkeypatch)

    def fail(*args: object, **kwargs: object) -> None:
        raise BootMenuError("no boot prompt")

    monkeypatch.setattr(boot_memory, "capture_memory", fail)
    with pytest.raises(BootMenuError, match="no boot prompt"):
        next(follow_memory("serial", (), helper=Path("r.bin")))
    assert events == ["close", "restore", "close"]


@pytest.mark.parametrize(
    ("interval", "snapshots"), [(0, None), (float("nan"), None), (1, 0), (True, 1)]
)
def test_follow_memory_validates_its_cadence(
    interval: float, snapshots: int | None
) -> None:
    with pytest.raises(ValueError, match=r"interval|snapshots"):
        next(
            follow_memory(
                "serial",
                (),
                helper=Path("r.bin"),
                interval=interval,
                snapshots=snapshots,
            )
        )
