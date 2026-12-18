"""Owned-link release without pylxpweb's former release gate (issue #345).

These regressions run the real pylxpweb transports over the real
modbus-connection ``ModbusConnection`` and the real tmodbus (>= 1.1.0) RTU
and TCP transports. Only the OS resource beneath tmodbus is replaced:
``serialx.create_serial_connection`` for serial links and the running loop's
``create_connection`` for TCP. The fake link follows serialx's release
order: the resource is released first, then ``protocol.connection_lost``
fires. Its release can be held, which models a descriptor or ESPHome
connection that takes time to let go.

Every test asserts that no two links are ever open at once, which is what the
removed ``ReleaseGatedModbusConnection`` used to enforce on tmodbus 0.6.2.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import pytest

from pylxpweb.transports import _modbus_base, _modbus_client
from pylxpweb.transports.exceptions import TransportConnectionError, TransportReadError
from pylxpweb.transports.modbus import ModbusTransport
from pylxpweb.transports.modbus_serial import ModbusSerialTransport

from ._held_links import FakeWire

KINDS = ["tcp", "serial"]


@pytest.fixture
async def wire_factory(monkeypatch: pytest.MonkeyPatch) -> Any:
    def make(kind: str) -> FakeWire:
        wire = FakeWire(kind)
        wire.install(monkeypatch)
        return wire

    return make


def _transport(kind: str, timeout: float = 1.0) -> ModbusTransport | ModbusSerialTransport:
    if kind == "tcp":
        return ModbusTransport(
            host="10.0.0.1",
            serial="CE1",
            timeout=timeout,
            retries=0,
            retry_delay=0.01,
            inter_register_delay=0.0,
            backend="modbus_connection",
        )
    return ModbusSerialTransport(
        port="/dev/ttyUSB0",
        serial="CE1",
        timeout=timeout,
        retries=0,
        backend="modbus_connection",
    )


async def _until(condition: Any, timeout: float = 1.0) -> None:
    async def poll() -> None:
        while not condition():
            await asyncio.sleep(0)

    await asyncio.wait_for(poll(), timeout)


async def _blocked(task: asyncio.Future[Any], seconds: float = 0.05) -> bool:
    """True if ``task`` is still pending after ``seconds`` (it is not cancelled)."""
    done, _ = await asyncio.wait([task], timeout=seconds)
    return not done


def test_no_release_gate_remains() -> None:
    """The private-layout gate is gone; owned links use the plain connection."""
    from modbus_connection import ModbusTcpParams
    from modbus_connection.tmodbus import ModbusConnection

    connection = _modbus_client.owned_modbus_connection(
        ModbusTcpParams(host="10.0.0.1", port=502), timeout=1.0
    )
    assert type(connection) is ModbusConnection
    assert not hasattr(_modbus_client, "_release_gated_connection_class")
    assert not hasattr(_modbus_client, "_pending_releases")
    assert not hasattr(_modbus_client, "_link_release")


@pytest.mark.parametrize("kind", KINDS)
async def test_close_then_redial_waits_for_release(kind: str, wire_factory: Any) -> None:
    wire: FakeWire = wire_factory(kind)
    wire.hold_release = True
    transport = _transport(kind)
    await transport.connect()
    assert await transport.read_parameters(0, 2) == {0: 0, 1: 0}
    first = wire.links[0]

    disconnect = asyncio.create_task(transport.disconnect())
    await _until(first.is_closing)
    # tmodbus >= 1.1.0 close() waits for connection_lost, so the owned close
    # (and therefore disconnect()) is pending while the link is held.
    assert await _blocked(disconnect)
    first.release.set()
    await asyncio.wait_for(disconnect, 1.0)
    assert first.released
    assert transport._draining_units == []

    await transport.connect()
    assert len(wire.links) == 2
    assert wire.max_open == 1
    wire.links[1].release.set()
    await transport.disconnect()
    assert wire.open_links == []


@pytest.mark.parametrize("kind", KINDS)
async def test_replacement_connect_waits_for_a_held_close(kind: str, wire_factory: Any) -> None:
    """A connect() racing a disconnect() of a held link dials only after its release."""
    wire: FakeWire = wire_factory(kind)
    wire.hold_release = True
    transport = _transport(kind)
    await transport.connect()
    first = wire.links[0]
    disconnect = asyncio.create_task(transport.disconnect())
    await _until(first.is_closing)
    replacement = asyncio.create_task(transport.connect())
    assert await _blocked(replacement)
    assert wire.open_attempts == 1
    first.release.set()
    await asyncio.wait_for(asyncio.gather(disconnect, replacement), 1.0)
    assert wire.open_attempts == 2
    assert wire.max_open == 1
    wire.links[1].release.set()
    await transport.disconnect()


@pytest.mark.parametrize("kind", KINDS)
async def test_cancelled_close_keeps_the_link_tracked(kind: str, wire_factory: Any) -> None:
    wire: FakeWire = wire_factory(kind)
    wire.hold_release = True
    transport = _transport(kind)
    await transport.connect()
    first = wire.links[0]

    disconnect = asyncio.create_task(transport.disconnect())
    await _until(first.is_closing)
    disconnect.cancel()
    with pytest.raises(asyncio.CancelledError):
        await disconnect
    # The close itself was not cancelled: the link stays tracked and held.
    assert len(transport._draining_units) == 1
    assert not first.released

    reconnect = asyncio.create_task(transport.connect())
    assert await _blocked(reconnect)
    assert wire.open_attempts == 1
    first.release.set()
    await asyncio.wait_for(reconnect, 1.0)
    assert transport._draining_units == []
    assert wire.open_attempts == 2
    assert wire.max_open == 1
    wire.links[1].release.set()
    await transport.disconnect()


@pytest.mark.parametrize("kind", KINDS)
async def test_release_outliving_the_bound_refuses_a_replacement(
    kind: str, wire_factory: Any, monkeypatch: pytest.MonkeyPatch, caplog: Any
) -> None:
    monkeypatch.setattr(_modbus_client, "LINK_RELEASE_TIMEOUT_SECONDS", 0.05)
    wire: FakeWire = wire_factory(kind)
    wire.hold_release = True
    transport = _transport(kind)
    await transport.connect()
    first = wire.links[0]

    with caplog.at_level(logging.WARNING, logger=_modbus_client.__name__):
        await asyncio.wait_for(transport.disconnect(), 1.0)
    assert "not released" in caplog.text
    assert len(transport._draining_units) == 1
    with pytest.raises(TransportConnectionError, match="still being released"):
        await asyncio.wait_for(transport.connect(), 1.0)
    assert wire.open_attempts == 1

    first.release.set()
    await _until(lambda: first.released)
    await asyncio.wait_for(transport.connect(), 1.0)
    assert transport._draining_units == []
    assert wire.max_open == 1
    wire.links[1].release.set()
    await transport.disconnect()


@pytest.mark.parametrize("kind", KINDS)
async def test_failed_open_leaves_nothing_held_and_redials(kind: str, wire_factory: Any) -> None:
    wire: FakeWire = wire_factory(kind)
    wire.fail_open = OSError(2, "No such device")
    transport = _transport(kind)
    with pytest.raises(TransportConnectionError):
        await transport.connect()
    assert not transport.is_connected
    assert transport._unit is None
    assert wire.links == []

    wire.fail_open = None
    await transport.connect()
    assert await transport.read_parameters(0, 1) == {0: 0}
    assert wire.open_attempts == 2
    assert wire.max_open == 1
    await transport.disconnect()
    assert wire.open_links == []
    assert transport._draining_units == []


@pytest.mark.parametrize("kind", KINDS)
async def test_desync_drop_redials_only_after_release(kind: str, wire_factory: Any) -> None:
    """modbus-connection's own drop after a desync awaits the release before the redial."""
    wire: FakeWire = wire_factory(kind)
    wire.hold_release = True
    transport = _transport(kind)
    await transport.connect()
    first = wire.links[0]
    first.desync_next = True

    read = asyncio.create_task(transport.read_parameters(0, 1))
    await _until(first.is_closing)
    # The failing request is still inside the connection's awaited drop.
    assert await _blocked(read)
    assert wire.open_attempts == 1
    first.release.set()
    with pytest.raises(TransportReadError):
        await asyncio.wait_for(read, 1.0)
    assert first.released

    # The next request's automatic reconnect opens a fresh link.
    assert await asyncio.wait_for(transport.read_parameters(0, 1), 1.0) == {0: 0}
    assert wire.open_attempts == 2
    assert wire.max_open == 1
    wire.links[1].release.set()
    await transport.disconnect()
    assert wire.open_links == []


@pytest.mark.parametrize("kind", KINDS)
async def test_connection_loss_redials_a_fresh_link(kind: str, wire_factory: Any) -> None:
    wire: FakeWire = wire_factory(kind)
    transport = _transport(kind)
    await transport.connect()
    assert await transport.read_parameters(0, 1) == {0: 0}
    wire.links[0].drop()
    await asyncio.sleep(0)
    assert await asyncio.wait_for(transport.read_parameters(0, 1), 1.0) == {0: 0}
    assert wire.open_attempts == 2
    assert wire.max_open == 1
    await transport.disconnect()
    assert wire.open_links == []


@pytest.mark.parametrize("kind", KINDS)
async def test_cancelled_close_does_not_restart_the_bound(
    kind: str, wire_factory: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Re-awaiting a cancelled close waits out the first bound, not a fresh one."""
    monkeypatch.setattr(_modbus_client, "LINK_RELEASE_TIMEOUT_SECONDS", 30.0)
    deadlines: list[float] = []
    real_wait = _modbus_client._wait_until

    async def spy(steps: list[asyncio.Future[Any]], deadline: float) -> None:
        if any(not step.done() for step in steps):
            deadlines.append(deadline)
        await real_wait(steps, deadline)

    monkeypatch.setattr(_modbus_client, "_wait_until", spy)
    wire: FakeWire = wire_factory(kind)
    wire.hold_release = True
    transport = _transport(kind)
    await transport.connect()
    first = wire.links[0]

    disconnect = asyncio.create_task(transport.disconnect())
    await _until(lambda: len(deadlines) == 1)
    disconnect.cancel()
    with pytest.raises(asyncio.CancelledError):
        await disconnect
    again = asyncio.create_task(transport.disconnect())
    await _until(lambda: len(deadlines) == 2)
    assert deadlines[1] == deadlines[0]
    first.release.set()
    await asyncio.wait_for(again, 1.0)
    assert transport._draining_units == []


# ----------------------------------------------------------------------
# A caller cancelled while modbus-connection awaits its own desync drop.
# The connection has already cleared its client, so without RequestSettler
# the next request would dial while the old link is still held.
# ----------------------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
async def test_cancelled_request_during_desync_drop(kind: str, wire_factory: Any) -> None:
    wire: FakeWire = wire_factory(kind)
    wire.hold_release = True
    transport = _transport(kind)
    await transport.connect()
    first = wire.links[0]
    first.desync_next = True
    read = asyncio.create_task(transport.read_parameters(0, 1))
    await _until(first.is_closing)
    read.cancel()
    with pytest.raises(asyncio.CancelledError):
        await read

    following = asyncio.create_task(transport.read_parameters(0, 1))
    assert await _blocked(following)
    assert wire.open_attempts == 1
    first.release.set()
    assert await asyncio.wait_for(following, 1.0) == {0: 0}
    assert wire.open_attempts == 2
    assert wire.max_open == 1
    wire.links[1].release.set()
    await transport.disconnect()


@pytest.mark.parametrize("kind", KINDS)
async def test_check_link_timeout_during_desync_drop(
    kind: str, wire_factory: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_modbus_base, "LINK_PROBE_TIMEOUT_SECONDS", 0.05)
    wire: FakeWire = wire_factory(kind)
    wire.hold_release = True
    transport = _transport(kind)
    await transport.connect()
    first = wire.links[0]
    first.desync_next = True
    assert await transport.check_link() is False

    following = asyncio.create_task(transport.read_parameters(0, 1))
    assert await _blocked(following)
    assert wire.open_attempts == 1
    first.release.set()
    assert await asyncio.wait_for(following, 1.0) == {0: 0}
    assert wire.max_open == 1
    wire.links[1].release.set()
    await transport.disconnect()


@pytest.mark.parametrize("kind", KINDS)
async def test_owned_close_waits_for_an_abandoned_drop(kind: str, wire_factory: Any) -> None:
    """disconnect() then connect() after a cancelled desync drop cannot overlap it."""
    wire: FakeWire = wire_factory(kind)
    wire.hold_release = True
    transport = _transport(kind)
    await transport.connect()
    first = wire.links[0]
    first.desync_next = True
    read = asyncio.create_task(transport.read_parameters(0, 1))
    await _until(first.is_closing)
    read.cancel()
    with pytest.raises(asyncio.CancelledError):
        await read

    reconnect = asyncio.create_task(_reconnect(transport))
    assert await _blocked(reconnect)
    assert wire.open_attempts == 1
    first.release.set()
    await asyncio.wait_for(reconnect, 1.0)
    assert wire.open_attempts == 2
    assert wire.max_open == 1
    wire.links[1].release.set()
    await transport.disconnect()


async def _reconnect(transport: ModbusTransport | ModbusSerialTransport) -> None:
    await transport.disconnect()
    await transport.connect()


async def test_battery_units_share_one_settler(wire_factory: Any) -> None:
    """A cancelled drop on one battery unit holds back requests to every unit."""
    from pylxpweb.transports.battery_modbus import BatteryModbusTransport

    wire: FakeWire = wire_factory("tcp")
    wire.hold_release = True
    transport = BatteryModbusTransport("10.0.0.1", backend="modbus_connection")
    await transport.connect()
    first = wire.links[0]
    assert await transport._read_registers(0, 1, 2) == [0]
    first.desync_next = True
    read = asyncio.create_task(transport._read_registers(0, 1, 2))
    await _until(first.is_closing)
    read.cancel()
    with pytest.raises(asyncio.CancelledError):
        await read

    other = asyncio.create_task(transport._read_registers(0, 1, 3))
    assert await _blocked(other)
    assert wire.open_attempts == 1
    first.release.set()
    assert await asyncio.wait_for(other, 1.0) == [0]
    assert wire.max_open == 1
    wire.links[1].release.set()
    await transport.disconnect()


@pytest.mark.parametrize("kind", KINDS)
async def test_unreleased_abandoned_drop_fails_reads_instead_of_hanging(
    kind: str, wire_factory: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A drop whose release never completes bounds the next request's wait."""
    monkeypatch.setattr(_modbus_client, "LINK_RELEASE_TIMEOUT_SECONDS", 0.2)
    wire: FakeWire = wire_factory(kind)
    wire.hold_release = True
    transport = _transport(kind, timeout=0.05)  # bound: 2 * 0.05 + 0.2 s
    await transport.connect()
    first = wire.links[0]
    first.desync_next = True
    read = asyncio.create_task(transport.read_parameters(0, 1))
    await _until(first.is_closing)
    read.cancel()
    with pytest.raises(asyncio.CancelledError):
        await read

    # The first waiter gives up at the bound instead of hanging...
    with pytest.raises((TransportReadError, TransportConnectionError)):
        await asyncio.wait_for(transport.read_parameters(0, 1), 5.0)
    # ...and later requests fail at once: the bound is not restarted.
    loop = asyncio.get_running_loop()
    started = loop.time()
    with pytest.raises((TransportReadError, TransportConnectionError)):
        await transport.read_parameters(0, 1)
    assert loop.time() - started < 0.2  # well under the 0.3 s bound
    assert wire.open_attempts == 1

    # Once the abandoned drop releases, the next request redials one link.
    first.release.set()
    await _until(lambda: first.released)
    assert await asyncio.wait_for(transport.read_parameters(0, 1), 1.0) == {0: 0}
    assert wire.open_attempts == 2
    assert wire.max_open == 1
    wire.links[1].release.set()
    await transport.disconnect()


async def test_settler_bound_restarts_after_it_settles(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_modbus_client, "LINK_RELEASE_TIMEOUT_SECONDS", 0.1)
    settler = _modbus_client.RequestSettler()
    gate = asyncio.Event()
    stuck = asyncio.create_task(settler.run(gate.wait))
    await asyncio.sleep(0)
    stuck.cancel()
    assert await settler.settled() is False
    with pytest.raises(_modbus_client.RegisterLinkError):
        await settler.run(asyncio.sleep, 0)
    gate.set()
    assert await settler.settled() is True

    # A new abandoned request gets a fresh, full bound.
    gate2 = asyncio.Event()
    stuck2 = asyncio.create_task(settler.run(gate2.wait))
    await asyncio.sleep(0)
    stuck2.cancel()
    waiter = asyncio.create_task(settler.settled())
    assert await _blocked(waiter, 0.02)  # a fresh 0.1 s bound, not the expired one
    gate2.set()
    assert await waiter is True


async def test_recycle_skips_the_drop_while_an_abandoned_request_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_modbus_client, "LINK_RELEASE_TIMEOUT_SECONDS", 0.05)

    class _Unit:
        disconnects = 0

        async def disconnect(self) -> None:
            self.disconnects += 1

    unit = _Unit()
    settler = _modbus_client.RequestSettler()
    adapter = _modbus_client.ModbusConnectionUnit(unit, settler=settler)
    gate = asyncio.Event()
    stuck = asyncio.create_task(settler.run(gate.wait))
    await asyncio.sleep(0)
    stuck.cancel()
    await adapter.recycle()
    assert unit.disconnects == 0
    gate.set()
    await adapter.recycle()
    assert unit.disconnects == 1


@pytest.mark.parametrize("kind", KINDS)
async def test_ordinary_abandoned_request_on_a_slow_peer_does_not_fail_the_next(
    kind: str, wire_factory: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bound covers the request's own timeout, not only the link release."""
    monkeypatch.setattr(_modbus_client, "LINK_RELEASE_TIMEOUT_SECONDS", 0.05)
    wire: FakeWire = wire_factory(kind)
    transport = _transport(kind, timeout=2.0)
    await transport.connect()
    link = wire.links[0]
    link.reply_delay = 0.3  # slower than the release bound, well inside the timeout
    read = asyncio.create_task(transport.read_parameters(0, 1))
    await _until(lambda: link.requests == 1)
    read.cancel()
    with pytest.raises(asyncio.CancelledError):
        await read

    link.reply_delay = 0.0
    assert await asyncio.wait_for(transport.read_parameters(0, 1), 5.0) == {0: 0}
    assert wire.open_attempts == 1
    await transport.disconnect()
