"""BatteryModbusTransport on a host-owned Modbus link via ``unit_factory`` (#363).

Hardware-free: the factory hands out fakes shaped like ``modbus_connection``
units, so these tests exercise the transport's contract with its host. No
owned connection is ever created (``owned_modbus_connection`` is patched to
fail the test if called).
"""

from __future__ import annotations

import logging
from typing import Any
from unittest.mock import patch

import pytest
from modbus_connection import exceptions as mc_exc

from pylxpweb.transports import battery_modbus
from pylxpweb.transports.battery_modbus import BatteryModbusTransport

from .test_battery_modbus import _make_master_regs, _make_slave_regs


class _HostUnit:
    """One borrowed handle; ``registers`` maps start address to the reply."""

    def __init__(self, unit_id: int, link: _HostLink) -> None:
        self.unit_id = unit_id
        self.link = link
        self.registers: dict[int, list[int]] = {}
        self.error: BaseException | None = None

    @property
    def connected(self) -> bool:
        return self.link.connected

    async def read_holding_registers(self, address: int, count: int) -> list[int]:
        self.link.requests += 1
        self.link.connected = True
        if self.error is not None:
            raise self.error
        if address not in self.registers:
            raise mc_exc.ModbusTimeoutError("no response")
        return self.registers[address][:count]

    async def read_input_registers(self, address: int, count: int) -> list[int]:
        raise AssertionError("battery transport reads holding registers only")

    async def write_register(self, address: int, value: int) -> None:
        raise AssertionError("no writes")

    async def write_registers(self, address: int, values: list[int]) -> None:
        raise AssertionError("no writes")

    async def disconnect(self) -> None:
        self.link.disconnects += 1
        self.link.connected = False


class _HostLink:
    """The host's shared connection and its unit factory."""

    def __init__(self) -> None:
        self.connected = False
        self.requests = 0
        self.disconnects = 0
        self.closes = 0
        self.calls: list[int] = []
        self.units: dict[int, _HostUnit] = {}
        self.refuse: BaseException | None = None

    def factory(self, unit_id: int) -> _HostUnit:
        self.calls.append(unit_id)
        if self.refuse is not None:
            raise self.refuse
        return self.units.setdefault(unit_id, _HostUnit(unit_id, self))


@pytest.fixture(autouse=True)
def _no_owned_link() -> Any:
    def refuse(*_: Any, **__: Any) -> None:
        raise AssertionError("an injected transport must never open an owned link")

    with patch.object(battery_modbus, "owned_modbus_connection", side_effect=refuse):
        yield


def _bank(link: _HostLink) -> None:
    """Master on unit 1, slave on unit 2."""
    master = link.factory(1)
    master.registers = {0: _make_master_regs(), 113: [3310] * 16}
    slave = link.factory(2)
    slave.registers = {0: _make_slave_regs(), 105: [0] * 23}
    link.calls.clear()


def test_factory_selects_modbus_connection_and_rejects_pymodbus() -> None:
    link = _HostLink()
    transport = BatteryModbusTransport("10.0.0.5", unit_factory=link.factory)
    assert transport._backend == "modbus_connection"
    assert BatteryModbusTransport("10.0.0.5", unit_factory=link.factory, backend="auto")
    with pytest.raises(ValueError, match="pymodbus"):
        BatteryModbusTransport("10.0.0.5", unit_factory=link.factory, backend="pymodbus")
    with pytest.raises(TypeError, match="callable"):
        BatteryModbusTransport("10.0.0.5", unit_factory=object())  # type: ignore[arg-type]
    assert link.calls == []


async def test_reads_use_borrowed_handles_cached_for_the_transport_lifetime() -> None:
    link = _HostLink()
    _bank(link)
    transport = BatteryModbusTransport("10.0.0.5", unit_ids=[1, 2], unit_factory=link.factory)
    await transport.connect()
    assert transport.is_connected
    assert link.requests == 0  # connect() does not dial a borrowed link

    results = await transport.read_all()
    assert [r.battery_index for r in results] == [0, 1]
    assert link.calls == [1, 2]

    await transport.disconnect()
    assert not transport.is_connected
    assert link.disconnects == 0  # borrowed handles are never closed
    await transport.connect()
    await transport.read_all()
    assert link.calls == [1, 2]  # one acquisition per unit ID, ever
    await transport.disconnect()


async def test_scan_caches_handles_for_ids_whose_probe_missed() -> None:
    link = _HostLink()
    _bank(link)
    transport = BatteryModbusTransport("10.0.0.5", max_units=4, unit_factory=link.factory)
    await transport.connect()
    assert await transport.scan_units() == [1, 2]
    assert await transport.scan_units() == [1, 2]
    assert link.calls == [1, 2, 3, 4]
    assert link.disconnects == 0


async def test_disconnected_transport_does_not_read() -> None:
    link = _HostLink()
    _bank(link)
    transport = BatteryModbusTransport("10.0.0.5", unit_ids=[1], unit_factory=link.factory)
    assert await transport.read_unit(1) is None
    assert link.requests == 0


async def test_exception_responses_never_recycle_the_host_link() -> None:
    link = _HostLink()
    _bank(link)
    link.units[2].error = mc_exc.ModbusExceptionError.from_code(2, "illegal address")
    transport = BatteryModbusTransport("10.0.0.5", unit_ids=[1, 2], unit_factory=link.factory)
    await transport.connect()
    for _ in range(6):
        await transport._read_registers(0, 1, 2)
    await transport.read_all()
    assert transport._consecutive_errors == 0
    assert link.disconnects == 0


async def test_short_replies_never_recycle_the_host_link() -> None:
    link = _HostLink()
    _bank(link)
    link.units[2].registers[0] = [0] * 3
    transport = BatteryModbusTransport("10.0.0.5", unit_ids=[1, 2], unit_factory=link.factory)
    await transport.connect()
    for _ in range(6):
        assert await transport._read_registers(0, 42, 2) is None
    await transport.read_all()
    assert link.disconnects == 0


async def test_link_errors_recycle_the_host_link_once() -> None:
    link = _HostLink()
    _bank(link)
    transport = BatteryModbusTransport("10.0.0.5", unit_ids=[1, 2], unit_factory=link.factory)
    await transport.connect()
    for unit in link.units.values():
        unit.error = mc_exc.ModbusConnectionError("gateway reset")
    for _ in range(transport._max_consecutive_errors):
        assert await transport._read_registers(0, 1, 2) is None
    assert transport._consecutive_errors == transport._max_consecutive_errors
    for unit in link.units.values():
        unit.error = None

    results = await transport.read_all()

    # The gate recycled the host link through the one acquired handle (no
    # owned link was opened) and reset; the next reads re-dialed lazily.
    assert link.disconnects == 1
    assert transport._consecutive_errors == 0
    assert [r.battery_index for r in results] == [0, 1]
    assert sorted(link.calls) == [1, 2]  # each unit acquired once


async def test_owned_link_keeps_counting_exception_responses() -> None:
    """Unchanged accounting without a factory: exception responses still count."""
    transport = BatteryModbusTransport("10.0.0.5", unit_ids=[2])
    link = _HostLink()
    unit = link.factory(2)
    unit.error = mc_exc.ModbusExceptionError.from_code(2, "illegal address")
    transport._client = object()  # type: ignore[assignment]
    transport._units[2] = battery_modbus.ModbusConnectionUnit(unit)
    await transport._read_registers(0, 1, 2)
    assert transport._consecutive_errors == 1


async def test_refused_acquisition_is_not_a_link_fault_and_retries() -> None:
    link = _HostLink()
    _bank(link)
    link.refuse = RuntimeError("entry conflict")
    transport = BatteryModbusTransport("10.0.0.5", unit_ids=[1], unit_factory=link.factory)
    await transport.connect()
    for _ in range(5):
        assert await transport.read_unit(1) is None
    assert transport._consecutive_errors == 0
    assert link.disconnects == 0
    link.refuse = None
    assert await transport.read_unit(1) is not None
    assert link.calls == [1] * 6


@pytest.mark.parametrize(("error", "counts"), [("refused", False), ("timeout", True)])
async def test_empty_scan_counts_only_link_misses(error: str, counts: bool) -> None:
    link = _HostLink()
    transport = BatteryModbusTransport("10.0.0.5", max_units=2, unit_factory=link.factory)
    await transport.connect()
    for uid in (1, 2):
        unit = link.factory(uid)
        unit.error = (
            mc_exc.ModbusExceptionError.from_code(11, "no response from target")
            if error == "refused"
            else mc_exc.ModbusTimeoutError("silent")
        )
    assert await transport.scan_units() == []
    assert transport._consecutive_errors == (1 if counts else 0)


async def test_detached_transport_never_recycles_the_host_link() -> None:
    """After disconnect(), reads are refused without touching the host's link."""
    link = _HostLink()
    _bank(link)
    transport = BatteryModbusTransport("10.0.0.5", unit_ids=[1, 2], unit_factory=link.factory)
    await transport.connect()
    await transport.read_all()
    await transport.disconnect()
    requests = link.requests
    for _ in range(3 * transport._max_consecutive_errors):
        await transport.read_all()
        await transport.read_unit(2)
    assert transport._consecutive_errors == 0
    assert link.disconnects == 0
    assert link.requests == requests

    # Even a tripped gate left over from before detaching does not recycle.
    transport._consecutive_errors = transport._max_consecutive_errors
    transport._last_link_failure_unit = 2
    await transport._reconnect()
    assert link.disconnects == 0


async def test_gate_trip_after_a_scan_recycles_once() -> None:
    link = _HostLink()
    _bank(link)
    transport = BatteryModbusTransport("10.0.0.5", max_units=8, unit_factory=link.factory)
    await transport.connect()
    assert await transport.scan_units() == [1, 2]
    assert len(transport._borrowed_units) == 8
    for unit in link.units.values():
        unit.error = mc_exc.ModbusConnectionError("gateway reset")
    for _ in range(transport._max_consecutive_errors):
        assert await transport._read_registers(0, 1, 2) is None
    for unit in link.units.values():
        unit.error = None
    await transport.read_all()
    assert link.disconnects == 1


async def test_detached_scan_neither_probes_nor_warns(caplog: pytest.LogCaptureFixture) -> None:
    link = _HostLink()
    _bank(link)
    transport = BatteryModbusTransport("10.0.0.5", max_units=4, unit_factory=link.factory)
    await transport.connect()
    assert await transport.scan_units() == [1, 2]
    await transport.disconnect()
    requests = link.requests
    with caplog.at_level(logging.INFO, logger="pylxpweb.transports.battery_modbus"):
        assert await transport.scan_units() == []
    assert link.requests == requests
    assert transport._consecutive_errors == 0
    assert transport._discovered_unit_ids == [1, 2]
    assert not [r for r in caplog.records if r.levelno >= logging.INFO]
