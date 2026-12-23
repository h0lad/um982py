"""The exception hierarchy for receiver and protocol errors."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from um982py.messages.frames import Message


class UM982Error(Exception):
    """Base class for receiver and protocol errors."""


class ProtocolError(UM982Error):
    pass


class UnknownLogError(ProtocolError):
    """The frame has no supported log definition."""


class ChecksumError(ProtocolError):
    pass


class TransportError(UM982Error):
    pass


class TransportClosed(TransportError):
    pass


class RecordingError(UM982Error):
    """The capture sink failed to preserve received bytes."""


class ResponseTimeout(UM982Error, TimeoutError):
    pass


class CommandRejected(UM982Error):
    def __init__(self, command: str, response: str) -> None:
        self.command = command
        self.response = response
        super().__init__(f"{command}: {response}")


class BootMenuError(TransportError):
    """A boot-menu session did not reach the stage required for memory reads."""


class BufferOverflow(UM982Error):
    """The oldest frames remain queued. Read them with drain_pending().

    Append overflow to those messages to recover the rest of the decoded
    batch in wire order. A command may already have been sent.
    """

    def __init__(self, *args: object, overflow: tuple[Message, ...] = ()) -> None:
        super().__init__(*args)
        self.overflow = overflow
