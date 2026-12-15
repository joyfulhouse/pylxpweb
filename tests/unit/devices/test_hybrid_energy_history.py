"""Offline transitions between HTTP and local counters (issue #396)."""

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from pylxpweb.devices.base import TRANSPORT_LINK_DOWN_THRESHOLD, BaseDevice
from pylxpweb.devices.inverters.hybrid import HybridInverter
from pylxpweb.devices.mid_device import MIDDevice
from pylxpweb.models import EnergyInfo, MidboxRuntime
from pylxpweb.provenance import EnergyProvenance
from pylxpweb.transports.data import InverterEnergyData, InverterRuntimeData, MidboxRuntimeData
from pylxpweb.transports.http import HTTPTransport
from pylxpweb.transports.protocol import TerminalInverterTransport


def _down(device: BaseDevice) -> None:
    for _ in range(TRANSPORT_LINK_DOWN_THRESHOLD):
        device._record_transport_read_failure()


def _cloud(today: int) -> EnergyInfo:
    return EnergyInfo(
        success=True,
        todayYielding=today,
        todayCharging=0,
        todayDischarging=0,
        todayImport=0,
        todayExport=0,
        todayUsage=0,
        totalYielding=1000,
        totalCharging=0,
        totalDischarging=0,
        totalImport=0,
        totalExport=0,
        totalUsage=0,
        provenance={
            "todayYielding": EnergyProvenance("http", "portal", datetime(2026, 1, 2, tzinfo=UTC))
        },
    )


@pytest.mark.parametrize("combined", [False, True])
async def test_source_clocks_and_publication(
    monkeypatch: pytest.MonkeyPatch, combined: bool
) -> None:
    clock = Mock(return_value=100.0)
    monkeypatch.setattr("pylxpweb.devices.base.time", Mock(monotonic=clock))
    client = Mock()
    read = client.api.devices.get_inverter_energy = AsyncMock(return_value=_cloud(26))
    inverter = HybridInverter(client, "A", "Test")
    inverter.validate_data = True
    inverter._rated_power_kw = 21
    for _ in range(4):
        await inverter._fetch_energy_http()
    assert inverter.total_energy_today == 2.6

    transport = Mock()
    inverter._transport = transport
    local = EnergyProvenance("local", "bus", datetime(2026, 1, 1, 23, 59, tzinfo=UTC))

    async def publish(today: float, lifetime: float = 100.0) -> None:
        data = InverterEnergyData(
            pv_energy_today=today, pv_energy_total=lifetime, provenance={"pv_energy_today": local}
        )
        if combined:
            transport.read_all_input_data = AsyncMock(
                return_value=(InverterRuntimeData(), data, None)
            )
            await inverter._fetch_combined_input_data()
        else:
            transport.read_energy = AsyncMock(return_value=data)
            await inverter._fetch_energy()

    clock.return_value = 15000.0
    for _ in range(4):
        await publish(16.5)
    clock.return_value = 15060.0
    await publish(16.6)
    assert inverter.total_energy_today == 16.6
    clock.return_value = 15112.0
    _down(inverter)
    assert inverter.total_energy_today is None
    assert inverter.energy_provenance == {}
    read.side_effect = [OSError(), None, _cloud(99999), _cloud(166), _cloud(24)]
    for expected in [26, 26, 26, 166, 24]:
        await inverter._fetch_energy_http()
        assert inverter._energy.todayYielding == expected
        assert inverter.total_energy_today is None
        assert inverter.total_energy_lifetime is None
        assert inverter.energy_provenance == {}

    await publish(500.0, 10000.0)
    assert inverter.transport_energy is None
    await publish(16.7)
    assert inverter.total_energy_today == 16.7
    assert inverter.energy_provenance["total_energy_today"] == local
    _down(inverter)
    assert inverter.total_energy_today is None
    clock.return_value += 120
    local = EnergyProvenance("local", "bus", datetime(2026, 1, 2, 0, 1, tzinfo=UTC))
    await publish(0.1, 100.1)
    assert inverter.total_energy_today == 0.1
    assert inverter.energy_provenance["total_energy_today"] == local


async def test_mid_http_runtime_does_not_replace_local_counters() -> None:
    client = Mock()
    sample = Path(__file__).parent / "mid/samples/midbox_4524850115.json"
    cloud = MidboxRuntime.model_validate_json(sample.read_bytes())
    client.api.devices.get_midbox_runtime = AsyncMock(return_value=cloud)
    mid = MIDDevice(client, "A", "GridBOSS")
    await mid._refresh_via_http()
    assert mid.e_load_today is not None
    transport = Mock()
    transport.check_link = AsyncMock(return_value=True)
    transport.read_midbox_runtime = AsyncMock(
        return_value=MidboxRuntimeData(load_energy_today_l1=10.0, load_energy_total_l1=100.0)
    )
    mid._transport = transport
    await mid.refresh()
    assert mid.e_load_today == 10.0
    assert "e_load_today_l2" not in mid.energy_provenance
    _down(mid)
    assert mid.e_load_today is None
    await mid._refresh_via_http()
    assert mid.grid_voltage is not None
    assert mid.transport_runtime.load_energy_today_l1 is None
    assert mid.transport_runtime.provenance == {}
    assert mid.e_load_today is None
    assert mid.energy_provenance == {}
    mid._last_link_probe_monotonic = None
    transport.read_midbox_runtime.return_value = MidboxRuntimeData(load_energy_total_l1=2.0)
    await mid.refresh()
    assert mid.e_load_total is None
    transport.read_midbox_runtime.return_value = MidboxRuntimeData(load_energy_total_l1=100.1)
    await mid.refresh()
    assert mid.e_load_total == 100.1
    _down(mid)
    changed = cloud.midboxData.model_copy(update={"eLoadTotalL1": 999999, "gridL1RmsVolt": 1190})
    client.api.devices.get_midbox_runtime.return_value = cloud.model_copy(
        update={"midboxData": changed}
    )
    await mid._refresh_via_http()
    assert mid._http_energy_history.reject_count == 1
    assert mid.grid_l1_voltage == mid.transport_runtime.grid_l1_voltage
    assert mid.grid_l1_voltage == 119.0
    assert mid.e_load_total is None


async def test_rejected_mid_fallback_cannot_replace_smart_port_state() -> None:
    """A failed validation must never create a fresh port observation (#641)."""
    client = Mock()
    sample = Path(__file__).parent / "mid/samples/midbox_4524850115.json"
    cloud = MidboxRuntime.model_validate_json(sample.read_bytes())
    cloud.midboxData.smartPort1Status = 1
    read = client.api.devices.get_midbox_runtime = AsyncMock(return_value=cloud)
    mid = MIDDevice(client, "A", "GridBOSS")
    mid.validate_data = True
    mid.set_max_system_power(12)
    await mid._refresh_via_http()
    mid._transport = Mock()
    mid._transport.read_midbox_runtime = AsyncMock(
        return_value=MidboxRuntimeData(smart_port_1_status=2)
    )
    await mid.refresh()
    assert mid.smart_port1_status == 2
    accepted = mid._last_refresh
    _down(mid)
    rejected = cloud.model_copy(deep=True)
    rejected.midboxData.eLoadTodayL1 = 9_000_000
    rejected.midboxData.smartPort1Status = 0
    read.return_value = rejected
    await mid._refresh_via_http()
    assert mid._runtime is cloud
    assert mid._last_refresh == accepted
    assert mid._transport_runtime is None
    assert mid.smart_port1_status != 0
    assert mid.e_load_today is None
    assert mid.energy_provenance == {}
    fresh = cloud.model_copy(deep=True)
    fresh.midboxData.smartPort1Status = 2
    read.return_value = fresh
    await mid._refresh_via_http()
    assert mid._runtime is fresh
    assert mid.smart_port1_status == 2


async def test_dedicated_http_transport_is_a_cloud_only_stream() -> None:
    client = Mock()
    client.login = AsyncMock()
    client.api.devices.get_inverter_energy = AsyncMock(return_value=_cloud(72))
    transport = HTTPTransport(client, "A")
    await transport.connect()
    inverter = HybridInverter(client, "A", "Test", transport=transport)
    await inverter._fetch_energy()
    assert inverter.total_energy_today == 7.2
    assert inverter.energy_provenance["total_energy_today"].source == "http"
    assert inverter._energy_cache_time is not None

    local = Mock(spec=TerminalInverterTransport, serial="A", is_connected=True)
    local.read_energy = AsyncMock(
        side_effect=[OSError("offline"), InverterEnergyData(pv_energy_today=8.4)]
    )
    await inverter.attach_local_transport(local)
    for _ in range(2):
        assert inverter.transport_energy is None
        assert inverter.total_energy_today is None
        assert inverter.total_energy_lifetime is None
        assert inverter.energy_provenance == {}
        await inverter._fetch_energy()
    assert inverter.total_energy_today == 8.4


async def test_delayed_mid_fallback_cannot_replace_recovered_local() -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    async def delayed(_serial: str) -> MidboxRuntime:
        started.set()
        await release.wait()
        sample = Path(__file__).parent / "mid/samples/midbox_4524850115.json"
        return MidboxRuntime.model_validate_json(sample.read_bytes())

    client = Mock()
    client.api.devices.get_midbox_runtime = delayed
    mid = MIDDevice(client, "A", "GridBOSS")
    transport = Mock()
    transport.check_link = AsyncMock(return_value=True)
    transport.read_midbox_runtime = AsyncMock(
        return_value=MidboxRuntimeData(load_energy_today_l1=3.0)
    )
    mid._transport = transport
    _down(mid)
    pending = asyncio.create_task(mid._refresh_via_http())
    await started.wait()
    mid._last_link_probe_monotonic = None
    await mid.refresh()
    release.set()
    await pending
    assert mid.e_load_today == 3.0


async def test_recovery_window_and_rejection_budget_are_source_specific(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = Mock(return_value=100.0)
    monkeypatch.setattr("pylxpweb.devices.base.time", Mock(monotonic=clock))
    client = Mock()
    read = client.api.devices.get_inverter_energy = AsyncMock(return_value=_cloud(26))
    transport = Mock()
    transport.read_energy = AsyncMock(return_value=InverterEnergyData(pv_energy_total=100))
    inverter = HybridInverter(client, "A", "Test", transport=transport)
    inverter._max_energy_delta = 15.0
    await inverter._fetch_energy_http()
    await inverter._fetch_energy()
    _down(inverter)
    clock.return_value += 5 * 3600
    read.return_value = _cloud(26).model_copy(update={"totalYielding": 1300})
    for _ in range(4):
        await inverter._fetch_energy_http()
    assert inverter._http_energy_history.reject_count == 4
    transport.read_energy.return_value = InverterEnergyData(pv_energy_total=1000)
    await inverter._fetch_energy()
    assert inverter.total_energy_lifetime is None
    assert inverter._local_energy_history.reject_count == 1
    transport.read_energy.return_value = InverterEnergyData(pv_energy_total=130)
    await inverter._fetch_energy()
    assert inverter.total_energy_lifetime == 130
    assert inverter._local_energy_history.stale is False
    assert inverter._http_energy_history.reject_count == 4


async def test_transport_cloud_observation_is_not_a_local_recovery() -> None:
    transport = Mock()
    cloud = _cloud(25)
    cloud.provenance.clear()
    transport.read_energy = AsyncMock(
        side_effect=[
            InverterEnergyData(pv_energy_today=8, pv_energy_total=120),
            InverterEnergyData.from_http_response(cloud),
            InverterEnergyData(pv_energy_today=8.1, pv_energy_total=120.1),
        ]
    )
    inverter = HybridInverter(Mock(), "A", "Test", transport=transport)
    await inverter._fetch_energy()
    assert inverter.total_energy_today == 8
    await inverter._fetch_energy()
    assert inverter.total_energy_today is None
    assert inverter.energy_provenance == {}
    await inverter._fetch_energy()
    assert inverter.total_energy_today == 8.1


async def test_detach_requires_a_new_cloud_read_and_retains_bounded_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = Mock(return_value=100.0)
    monkeypatch.setattr("pylxpweb.devices.base.time", Mock(monotonic=clock))
    client = Mock()
    read = client.api.devices.get_inverter_energy = AsyncMock(return_value=_cloud(26))
    inverter = HybridInverter(client, "A", "Test")
    inverter._max_energy_delta = 15
    await inverter._fetch_energy_http()
    transport = Mock(is_connected=True, serial="A")
    transport.async_shutdown = AsyncMock()
    transport.disconnect = AsyncMock()
    transport.read_energy = AsyncMock(return_value=InverterEnergyData(pv_energy_total=100))
    inverter._transport = transport
    await inverter._fetch_energy()
    clock.return_value += 5 * 3600
    await inverter.detach_local_transport()
    assert inverter.total_energy_today is None
    read.return_value = _cloud(80).model_copy(update={"totalYielding": 1300})
    await inverter._fetch_energy_http()
    assert inverter.total_energy_lifetime == 130
    await inverter._attach_legacy_local_transport(transport)
    assert inverter.total_energy_today is None
    transport.read_energy.return_value = InverterEnergyData(pv_energy_total=99999)
    await inverter._fetch_energy()
    assert inverter.total_energy_lifetime is None
    transport.read_energy.return_value = InverterEnergyData(pv_energy_total=130)
    await inverter._fetch_energy()
    assert inverter.total_energy_lifetime == 130
