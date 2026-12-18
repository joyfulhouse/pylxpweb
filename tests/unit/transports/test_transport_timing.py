"""Operation-lock and frame timing counters on Modbus transports (#350).

A fake clock replaces ``time.monotonic`` inside ``_modbus_base`` only, so
the measured waits are exact and independent of host load.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from modbus_connection import exceptions as mc_exc

from pylxpweb.transports import _modbus_base
from pylxpweb.transports.exceptions import TransportReadError
from pylxpweb.transports.modbus import ModbusTransport
from pylxpweb.transports.modbus_serial import ModbusSerialTransport
from pylxpweb.transports.timing import DurationStats, TransportTiming


class _Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def monotonic(self) -> float:
        return self.now


class _GatedUnit:
    """A host-unit fake whose holding reads wait for ``gate`` (once set, they pass)."""

    def __init__(self) -> None:
        self.gate = asyncio.Event()
        self.started = asyncio.Event()
        self.error: BaseException | None = None
        self.connected = True

    async def read_holding_registers(self, address: int, count: int) -> list[int]:
        self.started.set()
        await self.gate.wait()
        if self.error is not None:
            raise self.error
        return [0] * count

    async def read_input_registers(self, address: int, count: int) -> list[int]:
        return [0] * count

    async def write_register(self, address: int, value: int) -> None:
        return None

    async def write_registers(self, address: int, values: list[int]) -> None:
        return None

    async def disconnect(self) -> None:
        return None


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    fake = _Clock()
    monkeypatch.setattr(_modbus_base, "time", SimpleNamespace(monotonic=fake.monotonic))
    return fake


def _transport(kind: str, unit: _GatedUnit) -> ModbusTransport | ModbusSerialTransport:
    if kind == "tcp":
        return ModbusTransport(host="10.0.0.1", serial="CE1", unit=unit, retries=0)
    return ModbusSerialTransport(port="/dev/ttyUSB0", serial="CE1", unit=unit, retries=0)


def test_duration_stats_accumulate() -> None:
    stats = DurationStats()
    assert stats.mean_seconds is None
    assert stats.last_seconds is None
    stats = stats.add(2.0).add(0.5).add(-1.0)
    assert stats == DurationStats(count=3, total_seconds=2.5, max_seconds=2.0, last_seconds=0.0)
    assert stats.mean_seconds == pytest.approx(2.5 / 3)


@pytest.mark.parametrize("kind", ["tcp", "serial"])
async def test_queued_operation_wait_equals_the_holders_frame_time(
    kind: str, clock: _Clock
) -> None:
    unit = _GatedUnit()
    transport = _transport(kind, unit)
    await transport.connect()
    assert transport.timing_snapshot() == TransportTiming()

    first = asyncio.create_task(transport.read_parameters(0, 1))
    await asyncio.wait_for(unit.started.wait(), 1.0)
    second = asyncio.create_task(transport.read_parameters(0, 1))
    await asyncio.sleep(0)
    clock.now += 2.5  # the first frame takes 2.5 s on the wire
    unit.gate.set()
    await asyncio.wait_for(asyncio.gather(first, second), 1.0)

    timing = transport.timing_snapshot()
    # Two operations: the first started at once, the second queued 2.5 s.
    assert timing.operation_wait == DurationStats(2, 2.5, 2.5, 2.5)
    assert timing.operation_hold.count == 2
    assert timing.operation_hold.max_seconds == pytest.approx(2.5)
    assert timing.frame_round_trip == DurationStats(2, 2.5, 2.5, 0.0)
    assert timing.frame_failure == DurationStats()
    await transport.disconnect()


async def test_nested_operation_counts_once(clock: _Clock) -> None:
    unit = _GatedUnit()
    unit.gate.set()
    transport = _transport("tcp", unit)
    await transport.connect()
    async with transport._op_guard():
        clock.now += 1.0
        async with transport._op_guard():
            await transport.read_parameters(0, 1)
    timing = transport.timing_snapshot()
    assert timing.operation_wait.count == 1
    assert timing.operation_hold == DurationStats(1, 1.0, 1.0, 1.0)
    assert timing.frame_round_trip.count == 1


async def test_failed_frame_is_counted_and_reset_clears(clock: _Clock) -> None:
    unit = _GatedUnit()
    unit.error = mc_exc.ModbusConnectionError("down")
    transport = _transport("tcp", unit)
    await transport.connect()
    read = asyncio.create_task(transport.read_parameters(0, 1))
    await asyncio.wait_for(unit.started.wait(), 1.0)
    clock.now += 4.0
    unit.gate.set()
    with pytest.raises(TransportReadError):
        await asyncio.wait_for(read, 1.0)

    timing = transport.timing_snapshot()
    assert timing.frame_round_trip == DurationStats(1, 4.0, 4.0, 4.0)
    assert timing.frame_failure == DurationStats(1, 4.0, 4.0, 4.0)
    assert timing.operation_hold.count == 1

    transport.reset_timing()
    assert transport.timing_snapshot() == TransportTiming()


async def test_timing_never_changes_results(clock: _Clock) -> None:
    unit = _GatedUnit()
    unit.gate.set()
    transport = _transport("tcp", unit)
    await transport.connect()
    before: Any = await transport.read_parameters(0, 2)
    transport.reset_timing()
    assert await transport.read_parameters(0, 2) == before
