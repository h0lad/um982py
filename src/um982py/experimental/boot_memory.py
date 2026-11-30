"""Receiver memory reads through the boot-menu helper protocol."""

import binascii
import struct
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from itertools import count
from math import isfinite
from pathlib import Path
from time import monotonic, sleep
from typing import Self

import serial

from um982py.errors import BootMenuError, ResponseTimeout, TransportError
from um982py.receiver import Receiver
from um982py.state import StateRestoration, reopen_restored, snapshot_receiver_state

__all__ = [
    "BootMemoryReader",
    "MemorySnapshot",
    "MemoryWindow",
    "capture_memory",
    "follow_memory",
    "image_record",
    "sync_packet",
    "window_bytes",
    "xmodem_packet",
]

type MemoryWindow = tuple[str, int, int]
"""A named memory window: name, base address and length in bytes."""

BOOT_PROMPT = b"boot>"
"""Boot-menu prompt transmitted after every menu action."""

IDENTITY_MARKER = b";UM982,"
"""Identity fragment expected in a receiver version response."""

READY = b"UM982RAM2\r\n"
"""Banner transmitted by the resident helper after upload."""

READ_MARKER = b"URZ1"
"""Prefix of every compressed helper read response."""

HELPER_LOAD_ADDRESS = 0x200000
"""Load address of the helper image record."""

IMAGE_MAGIC = 0xA6A7A8A9
"""Image record magic of a downloadable application record."""

MAX_READ_LENGTH = 0x10000
"""Longest single compressed memory read accepted by the helper."""

XMODEM_BLOCK = 128
"""XMODEM block size used for the helper upload."""

MENU_IDLE_TIMEOUT = 2.5
"""Seconds the boot menu waits before reprinting its prompt."""

ENTER_TIMEOUT = 30.0
"""Seconds to wait for the boot prompt after a reset request."""

TRANSFER_TIMEOUT = 10.0
"""Seconds to wait for a single upload or read response."""

APPLICATION_TIMEOUT = 8.0
"""Seconds to wait for the application after the final reset."""

SYNC_REPETITIONS: dict[int, int] = {115200: 2, 921600: 16}
"""Reset synchronisation word repetitions per baud rate."""


def sync_packet(baud: int) -> bytes:
    """Return the reset synchronisation word train for ``baud``."""
    return b"T@T@" * SYNC_REPETITIONS.get(baud, 8)


def image_record(payload: bytes, load_address: int = HELPER_LOAD_ADDRESS) -> bytes:
    """The 32-byte little-endian header carries the record magic, the load
    address, the payload length and a word sum. Its CRC-16/XMODEM protects the
    first 28 header bytes. The payload is padded to a word boundary.
    """
    payload = payload + b"\0" * (-len(payload) % 4)
    checksum = sum(struct.unpack(f"<{len(payload) // 4}I", payload)) & 0xFFFFFFFF
    header = struct.pack(
        "<7I", IMAGE_MAGIC, 0, load_address, len(payload), 0, 0, checksum
    )
    return header + struct.pack("<HH", binascii.crc_hqx(header, 0), 0) + payload


def _lz4_block(read: Callable[[int], bytes], length: int) -> tuple[bytes, int]:
    """Decode one LZ4 block of ``length`` bytes from ``read``.

    Return the data and the number of block bytes consumed. The block ends
    with the literals that complete ``length``, so no block size is needed.
    """
    data = bytearray()
    used = 0

    def extended(value: int) -> int:
        nonlocal used
        while True:
            extra = read(1)[0]
            used += 1
            value += extra
            if extra != 255:
                return value

    while True:
        token = read(1)[0]
        used += 1
        literals = token >> 4
        if literals == 15:
            literals = extended(literals)
        if len(data) + literals > length:
            raise BootMenuError("Compressed read overruns the requested length")
        data += read(literals)
        used += literals
        if len(data) == length:
            return bytes(data), used
        offset = int.from_bytes(read(2), "little")
        used += 2
        match = token & 15
        if match == 15:
            match = extended(match)
        match += 4
        if not 0 < offset <= len(data) or len(data) + match > length:
            raise BootMenuError("Invalid match in compressed read")
        start = len(data) - offset
        if offset >= match:
            data += data[start : start + match]
        else:
            data += (data[start:] * (match // offset + 1))[:match]


def xmodem_packet(number: int, block: bytes) -> bytes:
    if len(block) != XMODEM_BLOCK:
        raise ValueError(f"XMODEM block must contain {XMODEM_BLOCK} bytes")
    return (
        bytes((0x01, number & 0xFF, 0xFF - (number & 0xFF)))
        + block
        + struct.pack(">H", binascii.crc_hqx(block, 0))
    )


class _Wire:
    """Serial line bookkeeping for one boot-menu session."""

    def __init__(self, port: serial.SerialBase) -> None:
        self.port = port
        self.pending = bytearray()

    def send(self, data: bytes) -> None:
        self.port.write(data)

    def _fill(self, deadline: float) -> None:
        while monotonic() < deadline:
            data = self.port.read(65536)
            if data:
                self.pending.extend(data)
                return
        raise BootMenuError("Serial receive timeout")

    def exact(self, count: int, timeout: float = TRANSFER_TIMEOUT) -> bytes:
        """Return the next ``count`` bytes, waiting up to ``timeout``."""
        deadline = monotonic() + timeout
        while len(self.pending) < count:
            self._fill(deadline)
        data = bytes(self.pending[:count])
        del self.pending[:count]
        return data

    def until(self, marker: bytes, timeout: float = TRANSFER_TIMEOUT) -> bytes:
        """Return everything up to and including ``marker``."""
        deadline = monotonic() + timeout
        while marker not in self.pending:
            self._fill(deadline)
        end = self.pending.index(marker) + len(marker)
        data = bytes(self.pending[:end])
        del self.pending[:end]
        return data


class BootMemoryReader:
    """Read receiver memory through the boot-menu helper.

    The boot menu accepts a small helper image over UART. While the helper is
    resident it answers read requests for receiver memory, including the
    window that holds per-signal tracking state. The session is read-only:
    no flash write or erase is requested at any stage, and the final helper
    reset restarts the application from flash.

    Use :meth:`connect` as a context manager. Entering the boot menu pauses
    the running application, so leave the context promptly to let the
    receiver return to navigation.
    """

    def __init__(self, wire: _Wire, port: serial.SerialBase) -> None:
        self._wire = wire
        self._port = port
        self.application_restored: bool | None = None
        """Whether the application responded after the final reset."""

    @classmethod
    def connect(
        cls,
        port: str,
        baud: int = 921600,
        *,
        helper: Path,
        boot_menu_only: bool = False,
    ) -> Self:
        """Open ``port``, enter the boot menu and upload ``helper``.

        With ``boot_menu_only``, wait for an existing boot prompt without
        sending application commands to enter the menu.
        The returned reader holds the serial port and must be closed with
        :meth:`close` to reset the receiver back into the application.
        """
        payload = helper.read_bytes()
        handle = serial.Serial(port, baud, timeout=0.01, write_timeout=2)
        reader = cls.__new__(cls)
        reader._port = handle
        reader._wire = _Wire(handle)
        reader.application_restored = None
        try:
            if boot_menu_only:
                reader._receive_boot_prompt(2 * MENU_IDLE_TIMEOUT)
            else:
                reader._enter_boot_menu(baud)
            reader._upload(payload)
        except BootMenuError:
            # A failure after the reset request leaves the receiver in the boot
            # menu or with the helper resident, so return to the application.
            try:
                reader.application_restored = reader._return_to_application()
            except OSError, serial.SerialException:
                reader.application_restored = False
            finally:
                handle.close()
            raise
        return reader

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def _receive_boot_prompt(self, timeout: float, *, sync: bool = False) -> bytes:
        deadline = monotonic() + timeout
        data = bytearray()
        while monotonic() < deadline:
            if sync:
                self._wire.send(sync_packet(921600))
                sleep(0.005)
            chunk = self._port.read(65536)
            if chunk:
                data.extend(chunk)
                if BOOT_PROMPT in data:
                    self._wire.pending.extend(data)
                    return bytes(data)
        self._wire.pending.extend(data)
        raise BootMenuError("No boot-menu prompt before timeout")

    def _enter_boot_menu(self, baud: int, *, timeout: float = ENTER_TIMEOUT) -> None:
        del baud
        data = self._port.read(65536)
        if BOOT_PROMPT in data:
            self._wire.pending.extend(data)
            return
        self._wire.send(b"\r\nVERSION\r\n")
        identity = self._port.read(65536)
        deadline = monotonic() + 2.0
        while IDENTITY_MARKER not in identity and monotonic() < deadline:
            identity += self._port.read(65536)
        if BOOT_PROMPT in identity:
            self._wire.pending.extend(data + identity)
            return
        if IDENTITY_MARKER not in identity:
            raise BootMenuError(
                "Receiver identity missing; no reset was requested. Close other "
                "serial clients and retry, or reset the receiver physically."
            )
        self._wire.send(b"\r\nreset\r\nreset\r\n")
        self._receive_boot_prompt(timeout, sync=True)
        self._wire.send(b"\r\n")
        self._wire.until(BOOT_PROMPT, MENU_IDLE_TIMEOUT)

    def _upload(self, payload: bytes) -> None:
        record = image_record(payload)
        record += b"\x1a" * (-len(record) % XMODEM_BLOCK)
        self._wire.send(b"3\r")
        self._wire.until(b"## Ready for binary (xmodem)")
        self._wire.until(b"C")
        for index in range(0, len(record), XMODEM_BLOCK):
            packet = xmodem_packet(
                index // XMODEM_BLOCK + 1, record[index : index + XMODEM_BLOCK]
            )
            for _ in range(3):
                self._wire.send(packet)
                answer = self._wire.exact(1)
                if answer == b"\x06":
                    break
                if answer != b"\x15":
                    raise BootMenuError(f"Unexpected XMODEM response: {answer.hex()}")
            else:
                raise BootMenuError("XMODEM packet rejected three times")
        self._wire.send(b"\x04")
        if self._wire.exact(1) != b"\x06":
            raise BootMenuError("XMODEM transfer end not acknowledged")
        self._wire.until(READY)

    def read(self, address: int, length: int) -> bytes:
        """Read ``length`` bytes of receiver memory at ``address``.

        The helper compresses the range into one LZ4 block. The response
        repeats the requested range and ends with the block size and a word
        sum over the bytes the helper read, both checked after decoding.
        """
        if not 0 < length <= MAX_READ_LENGTH:
            raise ValueError(f"Read length must be 1..{MAX_READ_LENGTH}")
        self._wire.send(b"Z" + struct.pack("<II", address, length))
        self._wire.until(READ_MARKER)
        returned_address, returned_length = struct.unpack("<II", self._wire.exact(8))
        if (returned_address, returned_length) != (address, length):
            raise BootMenuError(
                f"Wrong returned range: {returned_address:#x}, {returned_length}"
            )
        data, used = _lz4_block(self._wire.exact, length)
        block, checksum = struct.unpack("<II", self._wire.exact(8))
        if block != used:
            raise BootMenuError(f"Compressed block size mismatch at {address:#x}")
        if sum(data) & 0xFFFFFFFF != checksum:
            raise BootMenuError(f"Read checksum mismatch at {address:#x}")
        return data

    def read_range(self, address: int, length: int) -> bytes:
        result = bytearray()
        for offset in range(0, length, MAX_READ_LENGTH):
            chunk = min(MAX_READ_LENGTH, length - offset)
            result += self.read(address + offset, chunk)
        return bytes(result)

    def read_windows(
        self, windows: Sequence[MemoryWindow]
    ) -> dict[str, tuple[int, bytes]]:
        """Read named windows and return their base addresses and bytes."""
        return {
            name: (base, self.read_range(base, size)) for name, base, size in windows
        }

    def close(self) -> None:
        """Reset the receiver and verify that the application returns."""
        try:
            self.application_restored = self._return_to_application()
        finally:
            self._port.close()

    def _return_to_application(self) -> bool:
        """Leave the helper or the boot menu and confirm the application answers.

        ``Q`` makes a resident helper reset the receiver. When the receiver
        instead waits at the top-level boot prompt, for example after a failed
        upload, menu 0 loads the application from flash. Without this a
        failed session left the receiver in the boot menu until a power cycle.
        """
        data = bytearray()
        self._wire.send(b"Q")
        if not self._application_output(data, APPLICATION_TIMEOUT):
            self._wire.send(b"\r\n")
            deadline = monotonic() + MENU_IDLE_TIMEOUT
            while monotonic() < deadline and BOOT_PROMPT not in data:
                data += self._port.read(65536)
            if BOOT_PROMPT in data:
                self._wire.send(b"0\r")
                self._application_output(data, APPLICATION_TIMEOUT)
        self._wire.send(b"\r\nVERSION\r\n")
        deadline = monotonic() + 3.0
        while monotonic() < deadline:
            data += self._port.read(65536)
            if IDENTITY_MARKER in data:
                return True
        return False

    def _application_output(self, data: bytearray, timeout: float) -> bool:
        deadline = monotonic() + timeout
        while monotonic() < deadline:
            data += self._port.read(65536)
            if b"$GN" in data or b"$GP" in data or b"#VERSION" in data:
                return True
        return False


@dataclass(frozen=True, slots=True)
class MemorySnapshot:
    """Memory windows read in one boot-menu session.

    The tracking firmware does not run while the helper is resident, so all
    windows show the state at the moment the application was reset. They
    are read one after another, compressed, through the helper.
    """

    regions: Mapping[str, tuple[int, bytes]]
    """Window name to base address and bytes."""

    started_utc: datetime
    """When the session asked the application to reset."""

    finished_utc: datetime
    """When the session ended after the closing reset."""

    read_seconds: float
    """Seconds spent transferring the windows."""

    application_restored: bool | None
    """Whether the application answered after the closing reset."""

    restoration: StateRestoration | None = None
    """Runtime settings restored after the restart, set by :func:`follow_memory`."""

    @property
    def data(self) -> dict[str, bytes]:
        """Window name to bytes, without base addresses."""
        return {name: data for name, (_, data) in self.regions.items()}


def window_bytes(
    regions: Mapping[str, tuple[int, bytes]], address: int, size: int
) -> bytes:
    """Return ``size`` bytes at ``address`` from the first window holding them.

    Returns empty bytes when no captured window covers the whole range.
    """
    for base, data in regions.values():
        offset = address - base
        if 0 <= offset <= len(data) - size:
            return data[offset : offset + size]
    return b""


def capture_memory(
    port: str,
    windows: Sequence[MemoryWindow],
    *,
    helper: Path,
    baud: int = 921600,
    boot_menu_only: bool = False,
) -> MemorySnapshot:
    """Enter the boot menu, read ``windows`` and restart the application."""
    started = datetime.now(UTC)
    with BootMemoryReader.connect(
        port, baud, helper=helper, boot_menu_only=boot_menu_only
    ) as reader:
        began = monotonic()
        regions = reader.read_windows(windows)
        read_seconds = monotonic() - began
    return MemorySnapshot(
        regions,
        started,
        datetime.now(UTC),
        read_seconds,
        reader.application_restored,
    )


def follow_memory(
    port: str,
    windows: Sequence[MemoryWindow],
    *,
    helper: Path,
    baud: int = 921600,
    interval: float = 30.0,
    snapshots: int | None = None,
    live: Callable[[Receiver, float], None] | None = None,
) -> Iterator[MemorySnapshot]:
    """Yield a memory snapshot every ``interval`` seconds.

    Every snapshot resets the receiver. Its runtime settings are captured
    once before the first snapshot and restored after every restart, so the
    application navigates with them between snapshots. Each snapshot carries
    its :class:`~um982py.state.StateRestoration`. Between two snapshots
    ``live`` runs with the restored application and the monotonic deadline of
    the next snapshot, for example to poll RANGE. It must leave the runtime
    settings unchanged. ``snapshots`` limits the count, and with ``None`` the
    stream runs until the caller stops iterating.
    """
    if isinstance(interval, bool) or not isfinite(interval) or interval <= 0:
        raise ValueError("interval must be finite and positive")
    if snapshots is not None and (type(snapshots) is not int or snapshots < 1):
        raise ValueError("snapshots must be a positive integer or None")
    receiver = Receiver.connect(port, baud)
    try:
        before = snapshot_receiver_state(receiver)
    finally:
        receiver.close()
    for index in count() if snapshots is None else range(snapshots):
        last = index + 1 == snapshots
        due = monotonic() + interval
        try:
            snapshot = capture_memory(port, windows, helper=helper, baud=baud)
        except BootMenuError:
            # The reader has returned the receiver to the application, which
            # restarted without its runtime settings.
            with suppress(TransportError, ResponseTimeout):
                reopen_restored(port, baud, before)[0].close()
            raise
        receiver, restoration = reopen_restored(port, baud, before)
        try:
            yield replace(snapshot, restoration=restoration)
            if live is not None and not last:
                live(receiver, due)
        finally:
            receiver.close()
        if not last:
            sleep(max(0.0, due - monotonic()))
