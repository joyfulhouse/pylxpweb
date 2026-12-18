"""Clock port, transport exclusive sections and BaseInverter.read_clock (offline)."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from pylxpweb.clock.config import TransportKind
from pylxpweb.clock.errors import ClockUnavailable, ClockWriteNotPermitted
from pylxpweb.clock.port import TransportClockPort
from pylxpweb.devices.inverters.generic import GenericInverter
from pylxpweb.transports.dongle import DongleTransport
from pylxpweb.transports.http import HTTPTransport
from pylxpweb.transports.hybrid import HybridTransport
from pylxpweb.transports.modbus import ModbusTransport
from pylxpweb.transports.protocol import BaseTransport

from ._support import SERIAL, utc

WORDS = [3098, 2322, 5896]  # 2026-12-18 09:08:23


def _modbus() -> ModbusTransport:
    return ModbusTransport(host="192.0.2.10", serial=SERIAL)


def _http() -> HTTPTransport:
    return HTTPTransport.__new__(HTTPTransport)


def _ticks(start: datetime) -> tuple[Any, Any]:
    walls: Iterator[datetime] = (start + timedelta(milliseconds=200 * i) for i in range(100))
    monos: Iterator[float] = (10.0 + 0.2 * i for i in range(100))
    return (lambda: next(walls)), (lambda: next(monos))


def test_refuses_cloud_and_missing_transport() -> None:
    with pytest.raises(ClockUnavailable):
        TransportClockPort(None)
    with pytest.raises(ClockUnavailable, match="local transport"):
        TransportClockPort(_http())
    with pytest.raises(ClockUnavailable):
        TransportClockPort(object())


async def test_reads_words_with_timestamps() -> None:
    transport = _modbus()
    wall, mono = _ticks(utc(2026, 12, 18, 17, 8, 22))
    port = TransportClockPort(transport, wall=wall, monotonic=mono)
    assert port.transport_kind is TransportKind.MODBUS_TCP
    with patch.object(transport, "_read_holding_registers", AsyncMock(return_value=WORDS)) as read:
        raw = await port.read_words()
    read.assert_awaited_once_with(12, 3)
    assert raw.words == tuple(WORDS)
    assert raw.sent_utc == utc(2026, 12, 18, 17, 8, 22)
    assert raw.received_utc == utc(2026, 12, 18, 17, 8, 22, 200_000)
    assert raw.received_mono - raw.sent_mono == pytest.approx(0.2)


async def test_hybrid_reads_local_side_only() -> None:
    local = _modbus()
    hybrid = HybridTransport(local, _http())
    port = TransportClockPort(hybrid)
    with patch.object(local, "_read_holding_registers", AsyncMock(return_value=WORDS)):
        raw = await port.read_words()
    assert raw.words == tuple(WORDS)


async def test_missing_registers() -> None:
    transport = MagicMock()
    transport.read_parameters = AsyncMock(return_value={12: 1, 13: 2})
    with pytest.raises(ClockUnavailable, match="missing"):
        await TransportClockPort(transport).read_words()


async def test_write_always_refused() -> None:
    transport = _modbus()
    port = TransportClockPort(transport)
    with (
        patch.object(transport, "_write_holding_registers", AsyncMock()) as write,
        pytest.raises(ClockWriteNotPermitted),
    ):
        await port.write_words((3098, 2322, 5896))
    write.assert_not_called()


def test_transport_kinds() -> None:
    dongle = DongleTransport(host="127.0.0.1", dongle_serial="BA12345678", inverter_serial=SERIAL)
    assert TransportClockPort(dongle).transport_kind is TransportKind.DONGLE
    other = MagicMock(spec=["read_parameters"])
    assert TransportClockPort(other).transport_kind is TransportKind.UNKNOWN


def test_transaction_requires_exclusive() -> None:
    with pytest.raises(ClockUnavailable, match="exclusive"):
        TransportClockPort(MagicMock(spec=["read_parameters"])).transaction()


async def _assert_excludes(transport: Any, holder: Any, lock_probe: Any) -> None:
    """Inside ``holder`` another task's read waits; the holder's own read does not."""
    order: list[str] = []

    async def other() -> None:
        await transport.read_parameters(12, 3)
        order.append("other")

    with patch.object(transport, "_read_holding_registers", AsyncMock(return_value=WORDS)):
        async with holder():
            assert lock_probe()
            await transport.read_parameters(12, 3)  # re-entrant for the holder
            task = asyncio.create_task(other())
            await asyncio.sleep(0.01)
            order.append("holder")
        await task
    assert order == ["holder", "other"]


async def test_modbus_exclusive() -> None:
    transport = _modbus()
    await _assert_excludes(
        transport, transport.exclusive, lambda: transport._op_lock.held_by_current_task()
    )


async def test_port_transaction_is_exclusive() -> None:
    transport = _modbus()
    port = TransportClockPort(transport)
    await _assert_excludes(
        transport, port.transaction, lambda: transport._op_lock.held_by_current_task()
    )


async def test_hybrid_exclusive_holds_local_lock() -> None:
    local = _modbus()
    hybrid = HybridTransport(local, _http())
    async with hybrid.exclusive():
        assert local._op_lock.held_by_current_task()
    assert not local._op_lock.held_by_current_task()


async def test_dongle_exclusive_holds_channel_lock() -> None:
    dongle = DongleTransport(host="127.0.0.1", dongle_serial="BA12345678", inverter_serial=SERIAL)
    async with dongle.exclusive():
        assert dongle._op_lock.held_by_current_task()
        async with dongle.exclusive():  # re-entrant
            pass
    assert not dongle._op_lock.held_by_current_task()


async def test_base_transport_exclusive() -> None:
    transport = BaseTransport(SERIAL)
    async with transport.exclusive():
        assert transport._op_lock.held_by_current_task()
        async with transport.exclusive():
            pass
    assert not transport._op_lock.held_by_current_task()


async def test_inverter_read_clock() -> None:
    inverter = GenericInverter(client=MagicMock(), serial_number=SERIAL, model="18KPV")
    with pytest.raises(ClockUnavailable):
        await inverter.read_clock()
    transport = _modbus()
    inverter._transport = transport
    with patch.object(transport, "_read_holding_registers", AsyncMock(return_value=WORDS)):
        reading = await inverter.read_clock()
    assert reading.words == tuple(WORDS)
    assert reading.inverter_wall == datetime(2026, 12, 18, 9, 8, 23, 500_000)
    assert reading.rtt_s >= 0


async def test_inverter_read_clock_refuses_http_transport() -> None:
    inverter = GenericInverter(client=MagicMock(), serial_number=SERIAL, model="18KPV")
    inverter._transport = _http()
    with pytest.raises(ClockUnavailable):
        await inverter.read_clock()


# ---------------------------------------------------------------------------
# I-14: the real read_parameters path of each local transport, offline
# ---------------------------------------------------------------------------


def _pymodbus_unit(words: list[int]) -> tuple[Any, MagicMock]:
    from pylxpweb.transports._modbus_client import PymodbusUnit

    response = MagicMock()
    response.isError.return_value = False
    response.registers = list(words)
    client = MagicMock()
    client.read_holding_registers = AsyncMock(return_value=response)
    return PymodbusUnit(client, 1), client


@pytest.mark.parametrize("kind", ["tcp", "serial"])
async def test_modbus_read_path_through_read_parameters(kind: str) -> None:
    """No patch on the read helpers: _op_guard, _ensure_connected and FC03 all run."""
    from pylxpweb.transports.exceptions import TransportConnectionError
    from pylxpweb.transports.modbus_serial import ModbusSerialTransport

    transport: Any = (
        ModbusTransport(host="192.0.2.10", serial=SERIAL, retries=0)
        if kind == "tcp"
        else ModbusSerialTransport(port="/dev/null-test", serial=SERIAL, retries=0)
    )
    port = TransportClockPort(transport)
    assert port.transport_kind is (
        TransportKind.MODBUS_TCP if kind == "tcp" else TransportKind.SERIAL
    )
    # Not connected: the connection check is on the path, not bypassed.
    with pytest.raises(TransportConnectionError):
        await port.read_words()
    unit, client = _pymodbus_unit(WORDS)
    transport._unit = unit
    transport._connected = True
    async with port.transaction():  # the port's own section is re-entrant with the read
        raw = await port.read_words()
    assert raw.words == tuple(WORDS)
    client.read_holding_registers.assert_awaited_once()
    call = client.read_holding_registers.await_args
    assert call.kwargs.get("address", call.args[0] if call.args else None) == 12
    assert call.kwargs.get("count", call.args[1] if len(call.args) > 1 else None) == 3


async def test_dongle_read_path_over_loopback() -> None:
    """A real DongleTransport read of 12..14 against the loopback fake dongle."""
    from tests.unit.transports.test_dongle_channel import FakeDongleServer, _make

    fake = FakeDongleServer()
    port_number = await fake.start()
    dongle = _make(port_number, SERIAL)
    try:
        await dongle.connect()
        port = TransportClockPort(dongle)
        assert port.transport_kind is TransportKind.DONGLE
        async with port.transaction():
            raw = await port.read_words()
        # The fake answers each register with its own address.
        assert raw.words == (12, 13, 14)
        assert [frame[1:] for frame in fake.frames] == [(3, 12)]
        assert raw.received_mono >= raw.sent_mono
    finally:
        await dongle.async_shutdown()
        await fake.stop()
