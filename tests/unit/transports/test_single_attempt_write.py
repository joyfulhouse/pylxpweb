"""``write_registers_once()`` puts exactly one write frame on the wire.

Each test counts the frames a loopback peer receives, so a resend anywhere in
the stack (transport, pymodbus, modbus-connection or tmodbus) fails it. The
paired ``write_parameters()`` tests pin that call's different, resending
policy.
"""

from __future__ import annotations

import asyncio
import contextlib
import struct
from collections.abc import AsyncIterator, Callable
from typing import Any, Literal

import pytest
from tmodbus.utils.crc import calculate_crc16

from pylxpweb.transports.exceptions import (
    SingleAttemptWriteUnsupportedError,
    TransportConnectionError,
    TransportError,
    TransportWriteError,
)
from pylxpweb.transports.modbus import ModbusTransport
from pylxpweb.transports.modbus_serial import ModbusSerialTransport

type Reply = Callable[[bytes], bytes | None]
type Backend = Literal["pymodbus", "modbus_connection"]

BACKENDS: tuple[Backend, ...] = ("pymodbus", "modbus_connection")
LINKS = ("tcp", "serial")


def echo(pdu: bytes) -> bytes:
    """The standard FC06/FC16 acknowledgement."""
    return pdu[:5]


def silent(pdu: bytes) -> None:
    """Swallow the request."""


def busy(pdu: bytes) -> bytes:
    """Exception 6: device busy."""
    return bytes([pdu[0] | 0x80, 6])


def refuse(pdu: bytes) -> bytes:
    """Exception 3: illegal value."""
    return bytes([pdu[0] | 0x80, 3])


def coil_acknowledgement(pdu: bytes) -> bytes:
    """An FC15 acknowledgement with the same address and count."""
    return bytes([15]) + pdu[1:5]


def other_function(pdu: bytes) -> bytes:
    """A late reply to an earlier one-register holding read."""
    return bytes([3, 2, 0, 0])


class Peer:
    """A Modbus TCP or RTU-over-TCP peer that records each write request PDU."""

    def __init__(self, link: str) -> None:
        self.link = link
        self.reply: Reply = echo
        self.hang_up = False
        self.writes: list[bytes] = []
        self.port = 0
        self._server: asyncio.Server | None = None
        self._writers: list[asyncio.StreamWriter] = []
        self._requests: list[tuple[asyncio.StreamWriter, bytes, bytes]] = []

    async def received(self, count: int) -> None:
        """Wait until ``count`` write frames have arrived."""
        async with asyncio.timeout(10):
            while len(self.writes) < count:
                await asyncio.sleep(0.005)

    async def answer(self, index: int) -> None:
        """Acknowledge a recorded request on the connection it came in on."""
        writer, prefix, pdu = self._requests[index]
        with contextlib.suppress(OSError):
            writer.write(self._frame(prefix, echo(pdu)))
            await writer.drain()

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        assert self._server is not None
        self._server.close()
        for writer in self._writers:
            writer.close()
        await self._server.wait_closed()

    async def _read(self, reader: asyncio.StreamReader) -> tuple[bytes, bytes]:
        """Return (framing prefix, PDU) of the next request."""
        if self.link == "tcp":
            header = await reader.readexactly(7)
            return header, await reader.readexactly(struct.unpack(">H", header[4:6])[0] - 1)
        unit = await reader.readexactly(1)
        pdu = await reader.readexactly(5)
        if pdu[0] == 16:
            size = await reader.readexactly(1)
            pdu += size + await reader.readexactly(size[0])
        await reader.readexactly(2)
        return unit, pdu

    def _frame(self, prefix: bytes, pdu: bytes) -> bytes:
        if self.link == "tcp":
            return prefix[:4] + struct.pack(">H", len(pdu) + 1) + prefix[6:7] + pdu
        body = prefix + pdu
        return body + calculate_crc16(body)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._writers.append(writer)
        with contextlib.suppress(asyncio.IncompleteReadError, OSError):
            while True:
                prefix, pdu = await self._read(reader)
                self.writes.append(pdu)
                self._requests.append((writer, prefix, pdu))
                if self.hang_up:
                    return writer.close()
                if (answer := self.reply(pdu)) is not None:
                    writer.write(self._frame(prefix, answer))
                    await writer.drain()


@pytest.fixture(params=LINKS)
async def peer(request: pytest.FixtureRequest) -> AsyncIterator[Peer]:
    peer = Peer(request.param)
    await peer.start()
    yield peer
    await peer.stop()


@contextlib.asynccontextmanager
async def connected(
    peer: Peer, backend: Backend, **kwargs: Any
) -> AsyncIterator[ModbusTransport | ModbusSerialTransport]:
    options: dict[str, Any] = {
        "serial": "1234567890",
        # Also the connect timeout, so not too tight for a loaded host.
        "timeout": 1.0,
        "pymodbus_retries": 3,
        "retries": 3,
        "retry_delay": 0.01,
        "backend": backend,
        **kwargs,
    }
    if peer.link == "serial" and backend == "pymodbus":
        pytest.importorskip("serial", reason="pymodbus serial needs pyserial")
    transport: ModbusTransport | ModbusSerialTransport
    if peer.link == "tcp":
        transport = ModbusTransport(host="127.0.0.1", port=peer.port, **options)
    else:
        transport = ModbusSerialTransport(port=f"socket://127.0.0.1:{peer.port}", **options)
    await transport.connect()
    try:
        yield transport
    finally:
        await transport.disconnect()


@pytest.mark.parametrize("backend", BACKENDS)
class TestSingleAttemptWrite:
    async def test_acknowledged_fc06_and_fc16(self, peer: Peer, backend: Backend) -> None:
        async with connected(peer, backend) as transport:
            assert await transport.write_registers_once(20, [4]) is True
            assert await transport.write_registers_once(68, [1, 2, 3]) is True
        assert peer.writes == [
            struct.pack(">BHH", 6, 20, 4),
            struct.pack(">BHHBHHH", 16, 68, 3, 6, 1, 2, 3),
        ]

    @pytest.mark.parametrize("values", [[4], [4, 5]], ids=["fc06", "fc16"])
    @pytest.mark.parametrize("reply", [silent, busy, other_function, coil_acknowledgement])
    async def test_no_acknowledgement_is_never_resent(
        self, peer: Peer, backend: Backend, reply: Reply, values: list[int]
    ) -> None:
        peer.reply = reply
        async with connected(peer, backend) as transport:
            with pytest.raises(TransportError):
                await transport.write_registers_once(20, values)
            await asyncio.sleep(0.5)
        assert len(peer.writes) == 1

    async def test_peer_hanging_up_is_never_resent(self, peer: Peer, backend: Backend) -> None:
        peer.hang_up = True
        async with connected(peer, backend) as transport:
            with pytest.raises(TransportError):
                await transport.write_registers_once(20, [4])
            await asyncio.sleep(0.5)
        assert len(peer.writes) == 1

    async def test_refusal_is_reported_and_not_a_link_error(
        self, peer: Peer, backend: Backend
    ) -> None:
        peer.reply = refuse
        async with connected(peer, backend) as transport:
            with pytest.raises(TransportWriteError):
                await transport.write_registers_once(20, [4])
            assert transport._consecutive_link_errors == 0
        assert len(peer.writes) == 1

    @pytest.mark.parametrize("values", [[4], [4, 5]], ids=["fc06", "fc16"])
    async def test_acknowledgement_of_another_write_is_not_accepted(
        self, peer: Peer, backend: Backend, values: list[int]
    ) -> None:
        """A late acknowledgement of an earlier write must not confirm this one."""
        peer.reply = lambda pdu: pdu[:3] + struct.pack(">H", 7)
        async with connected(peer, backend) as transport:
            with pytest.raises(TransportWriteError, match="may have been applied"):
                await transport.write_registers_once(20, values)
        assert len(peer.writes) == 1

    @pytest.mark.parametrize("abandon", ["timeout", "cancel"])
    async def test_late_acknowledgement_does_not_confirm_the_next_write(
        self, peer: Peer, backend: Backend, abandon: str
    ) -> None:
        """An FC16 acknowledgement echoes only the count, so two writes look alike."""
        peer.reply = silent
        async with connected(peer, backend) as transport:
            first = asyncio.create_task(transport.write_registers_once(20, [1, 2]))
            await peer.received(1)
            if abandon == "cancel":
                first.cancel()
            with pytest.raises((TransportError, asyncio.CancelledError)):
                await first

            second = asyncio.create_task(transport.write_registers_once(20, [3, 4]))
            await peer.received(2)
            await peer.answer(0)
            with pytest.raises(TransportError):
                await second
        assert len(peer.writes) == 2

    async def test_cancellation_reaches_the_caller(self, peer: Peer, backend: Backend) -> None:
        """pymodbus before 3.14 turns it into an I/O error; that must not leak out."""
        peer.reply = silent
        async with connected(peer, backend) as transport:
            write = asyncio.create_task(transport.write_registers_once(20, [4]))
            await peer.received(1)
            write.cancel()
            with pytest.raises(asyncio.CancelledError):
                await write
            assert transport._consecutive_link_errors == 0

    async def test_busy_is_a_refusal_not_a_link_error(self, peer: Peer, backend: Backend) -> None:
        peer.reply = busy
        async with connected(peer, backend) as transport:
            with pytest.raises(TransportWriteError) as caught:
                await transport.write_registers_once(20, [4])
            assert "may have been applied" not in str(caught.value)
            assert transport._consecutive_link_errors == 0

    async def test_write_to_every_unit_is_never_reported_as_acknowledged(
        self, peer: Peer, backend: Backend
    ) -> None:
        """No device answers unit 0; tmodbus's RTU client makes up a reply."""
        peer.reply = silent
        async with connected(peer, backend, unit_id=0) as transport:
            with pytest.raises(TransportError):
                await transport.write_registers_once(20, [4])

    async def test_link_is_usable_after_an_unconfirmed_write(
        self, peer: Peer, backend: Backend
    ) -> None:
        async with connected(peer, backend) as transport:
            peer.reply = silent
            with pytest.raises(TransportError):
                await transport.write_registers_once(20, [4])
            peer.reply = echo
            assert await transport.write_registers_once(20, [5]) is True
        assert [pdu[-1] for pdu in peer.writes] == [4, 5]


@pytest.mark.parametrize("stop", ["cancel", "shutdown"])
async def test_write_still_waiting_for_its_turn_is_not_sent_after_the_call_ends(stop: str) -> None:
    """On an owned tmodbus link a request outlives its caller (RequestSettler)."""
    peer = Peer("tcp")
    await peer.start()
    try:
        async with connected(peer, "modbus_connection") as transport:
            assert isinstance(transport, ModbusTransport)
            transport._unit._unit.set_message_spacing(0.5)  # type: ignore[union-attr]
            assert await transport.write_registers_once(20, [1]) is True
            write = asyncio.create_task(transport.write_registers_once(20, [2]))
            await asyncio.sleep(0.05)
            if stop == "cancel":
                write.cancel()
            else:
                await transport.async_shutdown()
            with pytest.raises((TransportError, asyncio.CancelledError)):
                await write
            await asyncio.sleep(0.8)
        assert [pdu[-1] for pdu in peer.writes] == [1]
    finally:
        await peer.stop()


class TestDefaultWritePolicy:
    """``write_parameters()`` may resend inside one call; callers must know that."""

    @pytest.mark.parametrize("retries", [0, 2])
    async def test_pymodbus_resends_an_unanswered_frame(self, peer: Peer, retries: int) -> None:
        peer.reply = silent
        async with connected(peer, "pymodbus", pymodbus_retries=retries) as transport:
            with pytest.raises(TransportWriteError):
                await transport.write_parameters({20: 4})
        assert len(peer.writes) == retries + 1

    async def test_modbus_connection_resends_after_a_busy_reply(self, peer: Peer) -> None:
        peer.reply = lambda pdu: busy(pdu) if len(peer.writes) == 1 else echo(pdu)
        async with connected(peer, "modbus_connection") as transport:
            assert await transport.write_parameters({20: 4}) is True
        assert len(peer.writes) == 2


class _HostUnit:
    """A host-injected unit that is not a tmodbus unit."""

    connected = True

    def __init__(self) -> None:
        self.writes = 0

    async def write_register(self, address: int, value: int) -> None:
        self.writes += 1

    write_registers = read_holding_registers = read_input_registers = write_register

    async def disconnect(self) -> None:
        return None


async def test_unit_without_the_guarantee_is_refused_before_sending() -> None:
    unit = _HostUnit()
    transport = ModbusTransport(host="10.0.0.1", serial="1234567890", unit=unit)  # type: ignore[arg-type]
    await transport.connect()
    with pytest.raises(SingleAttemptWriteUnsupportedError):
        await transport.write_registers_once(20, [4])
    assert unit.writes == 0
    assert transport._consecutive_errors == 0


async def test_not_connected() -> None:
    transport = ModbusTransport(host="10.0.0.1", serial="1234567890")
    with pytest.raises(TransportConnectionError):
        await transport.write_registers_once(20, [4])


@pytest.mark.parametrize(
    ("address", "values"),
    [
        (20, []),
        (20, [0] * 124),
        (20, [-1]),
        (20, [0x10000]),
        (20, [True]),
        (20, ["4"]),
        (-1, [4]),
        (0xFFFF, [1, 2]),
    ],
)
async def test_arguments_that_are_not_one_frame(address: int, values: list[Any]) -> None:
    transport = ModbusTransport(host="10.0.0.1", serial="1234567890")
    with pytest.raises(ValueError, match="Not one Modbus write frame"):
        await transport.write_registers_once(address, values)


async def test_updates_the_cached_register_110(peer: Peer) -> None:
    async with connected(peer, "pymodbus") as transport:
        await transport.write_registers_once(109, [1, 0x4000])
        assert transport._last_hold_110 == 0x4000
