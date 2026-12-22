"""A stray frame must not leave later dongle replies one request behind (#464).

A dongle reply names the inverter serial, function and start register, but not
the request it answers.  If a request is resent, or another one is sent, while
an earlier one is still unanswered on the same socket, the late reply can pass
as the answer to the later request.  These tests drive real ``DongleTransport``
instances against a loopback dongle that answers in order, like the real one is
assumed to.
"""

from __future__ import annotations

import asyncio
import contextlib
import struct
from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any
from unittest.mock import patch

import pytest

from pylxpweb.transports import dongle as dongle_module
from pylxpweb.transports.dongle import (
    MODBUS_READ_HOLDING,
    MODBUS_READ_INPUT,
    MODBUS_WRITE_MULTI,
    MODBUS_WRITE_SINGLE,
    PACKET_PREFIX,
    PROTOCOL_VERSION,
    TCP_FUNC_HEARTBEAT,
    TCP_FUNC_READ_PARAM,
    TCP_FUNC_TRANSLATED,
    TCP_FUNC_WRITE_PARAM,
    DongleTransport,
    compute_crc16,
)
from pylxpweb.transports.exceptions import (
    TransportReadError,
    TransportResponseMismatchError,
    TransportTimeoutError,
    TransportWriteError,
)

DONGLE = "BA12345678"
SERIAL_A = "CE00000001"
SERIAL_B = "CE00000002"
SHORT_GRACE = 0.4
REPLY_DELAY = 0.15


def _wrap(data: bytes, *, tcp_func: int = TCP_FUNC_TRANSLATED, bad_crc: bool = False) -> bytes:
    crc = compute_crc16(data) ^ (0xFFFF if bad_crc else 0)
    packet = PACKET_PREFIX + struct.pack("<HH", PROTOCOL_VERSION, 14 + len(data) + 2)
    packet += bytes([0x01, tcp_func]) + DONGLE.encode("ascii")
    return packet + struct.pack("<H", len(data) + 2) + data + struct.pack("<H", crc)


def _reply(
    func: int,
    register: int,
    values: list[int],
    *,
    serial: str = SERIAL_A,
    tcp_func: int = TCP_FUNC_TRANSLATED,
    bad_crc: bool = False,
) -> bytes:
    data = bytes([0x01, func]) + serial.encode("ascii") + struct.pack("<H", register)
    if func in (MODBUS_WRITE_SINGLE, MODBUS_WRITE_MULTI):
        data += struct.pack("<H", values[0])
    else:
        data += bytes([len(values) * 2]) + struct.pack(f"<{len(values)}H", *values)
    return _wrap(data, tcp_func=tcp_func, bad_crc=bad_crc)


HEARTBEAT = _wrap(DONGLE.encode("ascii") + b"\x00", tcp_func=TCP_FUNC_HEARTBEAT)
CLOUD_REPLY = _reply(MODBUS_READ_INPUT, 80, [7, 7])


class InOrderDongle:
    """Holds registers and answers every request in order after ``delay``.

    ``before`` maps a request's index (counted over all connections) to frames
    sent ahead of its reply.  ``answer`` decides whether a request is answered.
    """

    def __init__(self) -> None:
        self.registers: dict[int, int] = {}
        self.delay = REPLY_DELAY
        self.before: Callable[[int], list[bytes]] = lambda _index: []
        self.answer: Callable[[int], bool] = lambda _index: True
        self.hang_up: Callable[[int], bool] = lambda _index: False
        self.dials = 0
        self.requests: list[tuple[int, str, int, int]] = []
        self.reply_serial: str | None = None
        self.port = 0
        self._server: asyncio.Server | None = None
        self._tasks: set[asyncio.Task[None]] = set()

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = int(self._server.sockets[0].getsockname()[1])

    async def stop(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        if self._server is not None:
            self._server.close()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        assert task is not None
        self._tasks.add(task)
        self.dials += 1
        connection = self.dials
        with contextlib.suppress(OSError, asyncio.IncompleteReadError, asyncio.CancelledError):
            while True:
                header = await reader.readexactly(6)
                body = await reader.readexactly(struct.unpack("<H", header[4:6])[0])
                packet = header + body
                func, serial = packet[21], packet[22:32].decode("ascii")
                register, value = struct.unpack("<HH", packet[32:36])
                index = len(self.requests)
                self.requests.append((connection, serial, func, register))
                for frame in self.before(index):
                    writer.write(frame)
                if self.hang_up(index):
                    break
                if not self.answer(index):
                    continue
                if func == MODBUS_WRITE_SINGLE:
                    self.registers[register] = value
                    values = [value]
                else:
                    values = [self.registers.get(register + i, 0) for i in range(value)]
                await asyncio.sleep(self.delay)
                writer.write(_reply(func, register, values, serial=self.reply_serial or serial))
        self._tasks.discard(task)
        writer.close()


@pytest.fixture
async def dongle() -> AsyncIterator[InOrderDongle]:
    fake = InOrderDongle()
    await fake.start()
    with patch.object(dongle_module, "_RESEND_DELAY", 0.0, create=True):
        yield fake
    await fake.stop()


@pytest.fixture
def short_grace() -> Iterator[None]:
    """For tests whose reply never comes; the others keep the real grace period."""
    with patch.object(dongle_module, "_STRAY_REPLY_GRACE", SHORT_GRACE, create=True):
        yield


def _make(fake: InOrderDongle, serial: str = SERIAL_A, timeout: float = 5.0) -> DongleTransport:
    return DongleTransport(
        host="127.0.0.1",
        dongle_serial=DONGLE,
        inverter_serial=serial,
        port=fake.port,
        timeout=timeout,
        connection_retries=1,
        use_ssl=False,
        write_step_delay=0.0,
    )


# ----------------------------------------------------------------------
# The reproduced lag
# ----------------------------------------------------------------------


async def test_reply_from_an_earlier_read_is_not_served_as_current(dongle: InOrderDongle) -> None:
    """One stray reply, then the register changes: the next read must see the change."""
    dongle.registers[20] = 4
    dongle.delay = 0.7  # longer than the pause before the old resend
    dongle.before = lambda index: [CLOUD_REPLY] if index == 0 else []
    transport = _make(dongle)
    try:
        assert await transport._read_holding_registers(20, 1) == [4]
        dongle.registers[20] = 0
        assert await transport._read_holding_registers(20, 1) == [0]
    finally:
        await transport.async_shutdown()
    assert dongle.dials == 1
    assert len(dongle.requests) == 2, "the request must not be resent while unanswered"


async def test_readback_after_a_write_is_current_after_a_stray(dongle: InOrderDongle) -> None:
    """Read, write, read back: the readback must not be the reply to the first read."""
    dongle.registers[20] = 4
    dongle.delay = 0.7
    dongle.before = lambda index: [CLOUD_REPLY] if index == 0 else []
    transport = _make(dongle)
    try:
        assert await transport._read_holding_registers(20, 1) == [4]
        assert await transport._write_holding_registers(20, [1])
        assert await transport._read_holding_registers(20, 1) == [1]
    finally:
        await transport.async_shutdown()


async def test_failed_write_does_not_leave_its_reply_behind(dongle: InOrderDongle) -> None:
    """A write is never resent, so a stray must not make it fail with its ACK still due."""
    dongle.before = lambda index: [CLOUD_REPLY] if index == 0 else []
    transport = _make(dongle)
    try:
        assert await transport._write_holding_registers(20, [1])
        assert await transport._read_holding_registers(20, 1) == [1]
    finally:
        await transport.async_shutdown()
    assert [request[2] for request in dongle.requests] == [
        MODBUS_WRITE_SINGLE,
        MODBUS_READ_HOLDING,
    ]
    assert dongle.dials == 1


# ----------------------------------------------------------------------
# Normal stray frames keep the connection
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "stray",
    [
        pytest.param(HEARTBEAT, id="heartbeat"),
        pytest.param(
            _reply(MODBUS_READ_HOLDING, 20, [9], tcp_func=TCP_FUNC_READ_PARAM), id="read-param"
        ),
        pytest.param(
            _reply(MODBUS_READ_HOLDING, 20, [9], tcp_func=TCP_FUNC_WRITE_PARAM), id="write-param"
        ),
        pytest.param(CLOUD_REPLY, id="other-register"),
        pytest.param(_reply(MODBUS_READ_HOLDING, 20, [9], serial=SERIAL_B), id="other-serial"),
        pytest.param(_reply(MODBUS_READ_HOLDING, 20, [9], bad_crc=True), id="bad-crc"),
    ],
)
async def test_stray_before_each_reply_keeps_the_connection(
    dongle: InOrderDongle, stray: bytes
) -> None:
    """A dongle that sends a stray before every reply still needs one connection."""
    dongle.registers[20] = 4
    dongle.before = lambda _index: [stray]
    transport = _make(dongle)
    try:
        for _ in range(4):
            assert await transport._read_holding_registers(20, 1) == [4]
    finally:
        await transport.async_shutdown()
    assert dongle.dials == 1
    assert len(dongle.requests) == 4


@pytest.mark.usefixtures("short_grace")
async def test_heartbeats_do_not_shorten_the_wait(dongle: InOrderDongle) -> None:
    """A heartbeat says nothing about our request: a slow reply still has the full timeout."""
    dongle.registers[20] = 4
    dongle.delay = SHORT_GRACE * 2
    dongle.before = lambda _index: [HEARTBEAT]
    transport = _make(dongle)
    try:
        assert await transport._read_holding_registers(20, 1) == [4]
    finally:
        await transport.async_shutdown()
    assert dongle.dials == 1


async def test_only_heartbeats_is_still_a_timeout(dongle: InOrderDongle) -> None:
    """Heartbeats must not extend the response timeout either."""
    dongle.before = lambda _index: [HEARTBEAT, HEARTBEAT]
    dongle.answer = lambda _index: False
    transport = _make(dongle)
    try:
        await transport.connect()
        transport._timeout = 0.3
        with pytest.raises(TransportTimeoutError):
            await transport._read_holding_registers(20, 1)
    finally:
        await transport.async_shutdown()
    assert len(dongle.requests) == 1


# ----------------------------------------------------------------------
# Repeated mismatches stay within the bound
# ----------------------------------------------------------------------


@pytest.mark.usefixtures("short_grace")
async def test_unanswered_request_after_a_stray_is_resent_on_a_new_connection(
    dongle: InOrderDongle,
) -> None:
    """If our reply never comes, drop the connection before asking again."""
    dongle.registers[20] = 4
    dongle.before = lambda index: [CLOUD_REPLY] if index == 0 else []
    dongle.answer = lambda index: index != 0
    transport = _make(dongle)
    try:
        assert await transport._read_holding_registers(20, 1) == [4]
    finally:
        await transport.async_shutdown()
    assert [request[0] for request in dongle.requests] == [1, 2]


@pytest.mark.usefixtures("short_grace")
async def test_repeated_mismatches_stay_within_the_reconnect_bound(dongle: InOrderDongle) -> None:
    """Only strays, never our reply: one resend per call, and the mismatch type survives."""
    dongle.before = lambda _index: [CLOUD_REPLY] * 5
    dongle.answer = lambda _index: False
    transport = _make(dongle)
    try:
        for call in range(1, 4):
            started = asyncio.get_running_loop().time()
            with pytest.raises(TransportResponseMismatchError, match="function mismatch"):
                await transport._read_holding_registers(20, 1)
            assert dongle.dials == call * 2
            # Each drop costs a full grace period, so calls cannot spin.
            assert asyncio.get_running_loop().time() - started >= SHORT_GRACE * 2 * 0.95
    finally:
        await transport.async_shutdown()


@pytest.mark.usefixtures("short_grace")
async def test_a_steady_stream_of_strays_does_not_extend_the_grace(dongle: InOrderDongle) -> None:
    """The grace period runs from the first stray, not from the latest one."""
    dongle.before = lambda _index: [CLOUD_REPLY]
    dongle.answer = lambda _index: False
    transport = _make(dongle, timeout=5.0)
    await transport.connect()

    async def chatter() -> None:
        while True:
            await asyncio.sleep(SHORT_GRACE / 4)
            reader = transport._reader
            if reader is not None:
                reader.feed_data(CLOUD_REPLY)

    task = asyncio.create_task(chatter())
    try:
        async with asyncio.timeout(4.0):
            with pytest.raises(TransportResponseMismatchError):
                await transport._read_holding_registers(20, 1)
    finally:
        task.cancel()
        await transport.async_shutdown()
    assert dongle.dials == 2


@pytest.mark.usefixtures("short_grace")
@pytest.mark.parametrize(
    ("before", "hang_up"),
    [
        pytest.param([[CLOUD_REPLY], []], [False, True], id="stray-then-hang-up"),
        pytest.param([[CLOUD_REPLY], [CLOUD_REPLY]], [True, True], id="stray-and-hang-up-twice"),
        pytest.param(
            [[CLOUD_REPLY, _reply(MODBUS_READ_HOLDING, 20, [1])]] * 2,
            [False, False],
            id="stray-and-short-read-twice",
        ),
    ],
)
async def test_one_resend_after_a_stray_whatever_fails_next(
    dongle: InOrderDongle, before: list[list[bytes]], hang_up: list[bool]
) -> None:
    """The limit holds across every kind of failure; a third request would succeed."""
    dongle.before = lambda index: before[index] if index < 2 else []
    dongle.hang_up = lambda index: index < 2 and hang_up[index]
    dongle.answer = lambda index: index >= 2
    transport = _make(dongle)
    try:
        with pytest.raises(TransportReadError):
            await transport._read_holding_registers(20, 2)
    finally:
        await transport.async_shutdown()
    assert len(dongle.requests) == 2
    assert dongle.dials <= 2


@pytest.mark.usefixtures("short_grace")
async def test_resend_shares_the_response_timeout(dongle: InOrderDongle) -> None:
    """A stray, then silence, must not cost a grace period plus a full timeout."""
    dongle.before = lambda index: [CLOUD_REPLY] if index == 0 else []
    dongle.answer = lambda _index: False
    transport = _make(dongle, timeout=30.0)
    waits: list[float] = []
    receive_answer = transport._receive_answer

    async def record(channel: Any, generation: int, timeout: float, **kwargs: Any) -> list[int]:
        waits.append(timeout)
        if len(waits) == 2:
            raise TimeoutError
        return await receive_answer(channel, generation, timeout, **kwargs)

    try:
        with (
            patch.object(transport, "_receive_answer", record),
            pytest.raises(TransportTimeoutError),
        ):
            await transport._read_holding_registers(20, 1)
    finally:
        await transport.async_shutdown()
    assert waits[0] == 30.0
    assert SHORT_GRACE <= waits[1] <= 30.0 - SHORT_GRACE


# ----------------------------------------------------------------------
# TLS and serial detection
# ----------------------------------------------------------------------


@pytest.mark.usefixtures("short_grace")
@pytest.mark.parametrize(
    "stray",
    [
        pytest.param(HEARTBEAT, id="heartbeat"),
        pytest.param(
            _reply(MODBUS_READ_HOLDING, 20, [9], tcp_func=TCP_FUNC_READ_PARAM), id="read-param"
        ),
        pytest.param(
            _reply(MODBUS_READ_HOLDING, 20, [9], tcp_func=TCP_FUNC_WRITE_PARAM), id="write-param"
        ),
    ],
)
async def test_other_kinds_of_frame_are_skipped_under_tls(
    dongle: InOrderDongle, stray: bytes
) -> None:
    """Without the TCP-function requirement these must still not pass as the answer."""
    dongle.registers[20] = 4
    dongle.delay = SHORT_GRACE * 2
    dongle.before = lambda _index: [stray]
    transport = _make(dongle)
    try:
        await transport.connect()
        transport._ssl_active = True  # only the parsing differs; the socket stays plain
        assert await transport._read_holding_registers(20, 1) == [4]
    finally:
        await transport.async_shutdown()
    assert dongle.dials == len(dongle.requests) == 1


async def test_stray_does_not_set_a_detected_serial(dongle: InOrderDongle) -> None:
    dongle.registers[20] = 4
    dongle.before = lambda _index: [_reply(MODBUS_READ_INPUT, 80, [7], serial=SERIAL_B)]
    transport = _make(dongle, serial="")
    dongle.reply_serial = SERIAL_A
    try:
        assert await transport._read_holding_registers(20, 1) == [4]
        assert transport._serial == SERIAL_A
    finally:
        await transport.async_shutdown()
    assert dongle.dials == 1


# ----------------------------------------------------------------------
# Other ways to leave a request unanswered
# ----------------------------------------------------------------------


async def test_cancelled_request_does_not_answer_the_next_one(dongle: InOrderDongle) -> None:
    """A caller that gives up leaves its reply due: the next request needs a new socket."""
    dongle.registers[20] = 4
    transport = _make(dongle)
    sibling = _make(dongle, SERIAL_B)
    try:
        await transport.connect()
        await sibling.connect()
        abandoned = asyncio.create_task(transport._read_holding_registers(20, 1))
        async with asyncio.timeout(5.0):
            while not dongle.requests:
                await asyncio.sleep(0.005)
        abandoned.cancel()
        with pytest.raises(asyncio.CancelledError):
            await abandoned
        dongle.registers[20] = 0
        assert await transport._read_holding_registers(20, 1) == [0]
        assert await sibling._read_holding_registers(20, 1) == [0]
    finally:
        await transport.async_shutdown()
        await sibling.async_shutdown()
    assert dongle.dials == 2


async def test_ack_for_another_value_drops_the_connection(dongle: InOrderDongle) -> None:
    """An ACK echoing another value is not ours, so our own is still due."""
    dongle.before = lambda index: [_reply(MODBUS_WRITE_SINGLE, 20, [3])] if index == 0 else []
    transport = _make(dongle)
    try:
        with pytest.raises(TransportWriteError, match="echo mismatch"):
            await transport._write_holding_registers(20, [1])
        assert await transport._write_holding_registers(20, [2])
    finally:
        await transport.async_shutdown()
    assert [request[0] for request in dongle.requests] == [1, 2]


async def test_refusal_and_short_read_keep_the_connection(dongle: InOrderDongle) -> None:
    """Both answer our request, so nothing is due and a resend may use the same socket."""
    refusal = _wrap(
        bytes([0x01, MODBUS_READ_HOLDING | 0x80])
        + SERIAL_A.encode("ascii")
        + struct.pack("<HB", 20, 2)
    )
    short = _reply(MODBUS_READ_HOLDING, 20, [1])
    answers = [refusal, short]
    dongle.registers.update({20: 5, 21: 6})
    dongle.before = lambda index: [answers[index]] if index < 2 else []
    dongle.answer = lambda index: index >= 2
    transport = _make(dongle)
    try:
        assert await transport._read_holding_registers(20, 2) == [5, 6]
        dongle.before = lambda _index: [refusal]
        dongle.answer = lambda _index: False
        with pytest.raises(TransportReadError, match="Modbus exception"):
            await transport._read_holding_registers(20, 2)
    finally:
        await transport.async_shutdown()
    assert dongle.dials == 1


# ----------------------------------------------------------------------
# Write frames on the wire
# ----------------------------------------------------------------------


def _refusal(func: int) -> bytes:
    return _wrap(bytes([0x01, func | 0x80]) + SERIAL_A.encode("ascii") + struct.pack("<HB", 20, 4))


def _write_frames(fake: InOrderDongle) -> int:
    return sum(func in (MODBUS_WRITE_SINGLE, MODBUS_WRITE_MULTI) for *_, func, _ in fake.requests)


@pytest.mark.usefixtures("short_grace")
@pytest.mark.parametrize(
    ("func", "values"),
    [(MODBUS_WRITE_SINGLE, [1]), (MODBUS_WRITE_MULTI, [1, 2])],
    ids=["fc06", "fc16"],
)
@pytest.mark.parametrize(
    "frames",
    [
        pytest.param(lambda _func: [], id="silence"),
        pytest.param(lambda _func: [HEARTBEAT], id="heartbeat-only"),
        pytest.param(lambda _func: [CLOUD_REPLY], id="stray-only"),
        pytest.param(lambda func: [_reply(func, 20, [1], bad_crc=True)], id="bad-crc-ack"),
        pytest.param(lambda func: [_reply(func, 21, [1])], id="ack-for-another-register"),
        # FC06 echoes the value (1) and FC16 the register count (2): 3 fits neither.
        pytest.param(lambda func: [_reply(func, 20, [3])], id="ack-for-another-value"),
        pytest.param(lambda func: [_refusal(func)], id="refusal"),
    ],
)
async def test_register_write_without_its_ack_is_sent_once(
    dongle: InOrderDongle,
    frames: Callable[[int], list[bytes]],
    func: int,
    values: list[int],
) -> None:
    """The device may have applied it, so ``write_parameters`` fails and never resends."""
    dongle.before = lambda _index: frames(func)
    dongle.answer = lambda _index: False
    transport = _make(dongle)
    try:
        await transport.connect()
        transport._timeout = 0.6  # for the reply; connecting keeps the longer one
        with pytest.raises((TransportWriteError, TransportTimeoutError)):
            await transport.write_parameters(dict(enumerate(values, start=20)))
        transport._timeout = 5.0
        # Nor does the next request bring it back.
        dongle.before = lambda _index: []
        dongle.answer = lambda _index: True
        await transport.read_parameters(20, 1)
    finally:
        await transport.async_shutdown()
    assert _write_frames(dongle) == 1


async def test_register_write_with_strays_before_its_ack_is_sent_once(
    dongle: InOrderDongle,
) -> None:
    dongle.before = lambda _index: [HEARTBEAT, CLOUD_REPLY]
    transport = _make(dongle)
    try:
        assert await transport.write_parameters({20: 1})
    finally:
        await transport.async_shutdown()
    assert _write_frames(dongle) == 1
    assert dongle.dials == 1


@pytest.mark.parametrize("write_retries", [0, 2])
async def test_named_write_repeats_its_sequence_only_as_configured(
    dongle: InOrderDongle, write_retries: int
) -> None:
    """Unchanged by #464: a named write repeats the whole sequence ``write_retries`` times.

    A plain value is sent again without a fresh read; only bit fields are re-read.
    """
    dongle.answer = lambda _index: False
    transport = _make(dongle, timeout=1.5)  # also limits each reconnect
    transport._write_retries = write_retries
    try:
        with (
            patch.object(dongle_module, "WRITE_RETRY_DELAY", 0.0),
            pytest.raises(TransportWriteError, match=f"after {write_retries + 1} attempts"),
        ):
            await transport.write_named_parameters({"HOLD_AC_CHARGE_SOC_LIMIT": 90})
    finally:
        await transport.async_shutdown()
    assert _write_frames(dongle) == len(dongle.requests) == write_retries + 1
