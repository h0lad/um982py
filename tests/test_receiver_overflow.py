"""Simulate bursts across receiver transaction boundaries."""

import asyncio

import pytest

from conftest import ReplayTransport, acknowledgement, rtcm, sentence
from test_protocol import binary
from um982py import AsyncReceiver, Receiver
from um982py.commands.core import action
from um982py.errors import BufferOverflow

LISTING = b"#UNILOGLIST,98,GPS,FINE,2400,123000,2400,0,18,1;\n< 1\n< GNGGA COM1 1\n"
ACK = acknowledgement("RESET")
FRAMES = (sentence(b"GNGGA,1"), LISTING, rtcm(b"\x3e\xd0"), binary(b"payload"))


@pytest.mark.parametrize("operation", ["receive", "prepare", "execute", "collect"])
@pytest.mark.parametrize("limit", [1, 2, 3])
def test_overflow_preserves_the_oldest_frames_and_exposes_the_rest(
    operation: str, limit: int
) -> None:
    wire = b"".join(FRAMES)
    transport = ReplayTransport({b"RESET\r\n": wire}, chunk=65536)
    if operation in ("receive", "prepare"):
        transport.pending.extend(wire)
    with Receiver(transport, queue_limit=limit) as receiver:
        with pytest.raises(BufferOverflow) as caught:
            if operation == "receive":
                receiver.receive()
            elif operation == "collect":
                receiver.collect(action("RESET"))
            else:
                receiver.execute(action("RESET"))
        assert tuple(m.raw for m in receiver.drain_pending()) == FRAMES[:limit]
        assert tuple(m.raw for m in caught.value.overflow) == FRAMES[limit:]
        assert transport.writes == (
            [] if operation in ("receive", "prepare") else [b"RESET\r\n"]
        )
        assert not receiver.drain_pending()
        transport.responses[b"RESET\r\n"] = ACK
        assert receiver.execute(action("RESET")).accepted


@pytest.mark.parametrize("chunk", [1, 7, 32, 65536])
def test_recover_entire_stream_across_repeated_overflows(chunk: int) -> None:
    transport = ReplayTransport(chunk=chunk)
    transport.pending.extend(b"".join(FRAMES) * 8)
    recovered = []
    with Receiver(transport, queue_limit=2) as receiver:
        while transport.pending:
            try:
                recovered.append(receiver.receive().raw)
            except BufferOverflow as error:
                queued = receiver.drain_pending()
                assert len(queued) == 2
                recovered.extend(m.raw for m in (*queued, *error.overflow))
        recovered.extend(m.raw for m in receiver.drain_pending())
    assert tuple(recovered) == FRAMES * 8


def test_poll_overflow_includes_the_rest_of_the_read() -> None:
    transport = ReplayTransport({b"GPGGA\r\n": LISTING[-1:] + ACK}, chunk=65536)
    transport.pending.extend(FRAMES[0] + LISTING[:-1])
    with Receiver(transport, queue_limit=1) as receiver:
        with pytest.raises(BufferOverflow) as caught:
            next(receiver.poll_positions())
        assert [m.raw for m in receiver.drain_pending()] == [FRAMES[0]]
        assert [m.raw for m in caught.value.overflow] == [LISTING, ACK]


def test_async_overflow_preserves_prior_and_new_traffic() -> None:
    async def simulate() -> None:
        transport = ReplayTransport({b"RESET\r\n": ACK + FRAMES[2]}, chunk=65536)
        transport.pending.extend(LISTING)
        async with AsyncReceiver(Receiver(transport, queue_limit=2)) as receiver:
            with pytest.raises(BufferOverflow) as caught:
                await receiver.execute(action("RESET"))
            assert [m.raw for m in await receiver.drain_pending()] == [LISTING, ACK]
            assert [m.raw for m in caught.value.overflow] == [FRAMES[2]]

    asyncio.run(simulate())
