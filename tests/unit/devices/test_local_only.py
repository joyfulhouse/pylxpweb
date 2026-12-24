"""A device without a cloud client says so when an operation needs the cloud."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

from pylxpweb.devices.inverters._features import InverterFeatures
from pylxpweb.devices.inverters.hybrid import HybridInverter
from pylxpweb.devices.mid_device import MIDDevice
from pylxpweb.devices.parallel_group import ParallelGroup
from pylxpweb.devices.station import Location, Station
from pylxpweb.exceptions import LuxpowerDeviceError
from pylxpweb.transports.exceptions import TransportReadError

NO_CLIENT: Any = None


def inverter(client: Any = NO_CLIENT) -> HybridInverter:
    return HybridInverter(
        client=client, serial_number="1234567890", model="18KPV", transport=AsyncMock()
    )


@pytest.mark.parametrize(
    ("method", "arguments"),
    [
        ("set_ac_charge_power", (4.5,)),
        ("set_battery_soc_limits", (20, 20)),
        ("enable_quick_discharge", ()),
        ("check_firmware_updates", ()),
        ("get_firmware_update_progress", ()),
        ("start_firmware_update", ()),
    ],
)
async def test_inverter(method: str, arguments: tuple[Any, ...]) -> None:
    with pytest.raises(LuxpowerDeviceError, match="1234567890 has no cloud connection"):
        await getattr(inverter(), method)(*arguments)


@pytest.mark.parametrize("code", [2092, 10284])
@pytest.mark.parametrize(("power_kw", "raw"), [(6, 60), (4.5, 45), (0.0, 0), (15.0, 150)])
async def test_ac_charge_power_of_a_hybrid_goes_to_the_device(
    code: int, power_kw: float, raw: int
) -> None:
    device = inverter()
    device._features = InverterFeatures.from_device_type_code(code)
    device._transport.write_parameters.return_value = True

    assert await device.set_ac_charge_power(power_kw) is True

    device._transport.write_parameters.assert_awaited_once_with({66: raw})


@pytest.mark.parametrize("code", [54, 38, 2102, 44, 12, 0x4006, 9999])
async def test_ac_charge_power_of_other_models_needs_the_portal(code: int) -> None:
    """Their unit in register 66 is another one, or not known."""
    device = inverter()
    device._features = InverterFeatures.from_device_type_code(code)

    with pytest.raises(LuxpowerDeviceError, match="1234567890 has no cloud connection"):
        await device.set_ac_charge_power(4.5)

    device._transport.write_parameters.assert_not_awaited()


async def test_ac_charge_power_goes_to_the_portal_if_there_is_one() -> None:
    client = Mock(username="user")
    client.api.control.write_parameter = AsyncMock(return_value=Mock(success=True))
    device = inverter(client)
    device._features = InverterFeatures.from_device_type_code(2092)

    assert await device.set_ac_charge_power(4.5) is True

    client.api.control.write_parameter.assert_awaited_once_with(
        "1234567890", "HOLD_AC_CHARGE_POWER_CMD", "4.5"
    )
    device._transport.write_parameters.assert_not_awaited()


async def test_gridboss() -> None:
    gridboss = MIDDevice(client=NO_CLIENT, serial_number="1234567890", model="GridBOSS")
    with pytest.raises(LuxpowerDeviceError, match="1234567890 has no cloud connection"):
        await gridboss.set_smart_port_mode(1, 0)


@pytest.mark.parametrize(
    ("client", "expected"),
    [(NO_CLIENT, True), (Mock(username=""), True), (Mock(username="user"), False)],
    ids=["no client", "no credentials", "cloud"],
)
def test_is_local_only(client: Any, expected: bool) -> None:
    assert inverter(client).is_local_only is expected


def gridboss_with(client: Any) -> MIDDevice:
    return MIDDevice(client=client, serial_number="1234567890", model="GridBOSS")


@pytest.mark.parametrize("build", [inverter, gridboss_with], ids=["inverter", "gridboss"])
@pytest.mark.parametrize(
    ("client", "expected"),
    [(NO_CLIENT, False), (Mock(username=""), False), (Mock(username="user"), True)],
    ids=["no client", "no credentials", "cloud"],
)
def test_cloud_fallback_available(
    build: Callable[[Any], HybridInverter | MIDDevice], client: Any, expected: bool
) -> None:
    device = build(client)

    assert device.cloud_fallback_available is expected
    # Released versions of EG4 Web Monitor read the private name.
    assert device._cloud_fallback_available is expected


def test_cloud_fallback_available_is_read_only() -> None:
    with pytest.raises(AttributeError):
        inverter().cloud_fallback_available = True  # type: ignore[misc]


def test_private_cloud_fallback_name_follows_the_public_one() -> None:
    class NeverCloud(HybridInverter):
        @property
        def cloud_fallback_available(self) -> bool:
            return False

    device = NeverCloud(client=Mock(username="user"), serial_number="1234567890", model="18KPV")

    assert device._cloud_fallback_available is False


def dead_transport() -> AsyncMock:
    transport = AsyncMock()
    transport.check_link.return_value = False
    for name in (
        "read_all_input_data",
        "read_runtime",
        "read_energy",
        "read_battery",
        "read_midbox_runtime",
        "read_named_parameters",
    ):
        getattr(transport, name).side_effect = TransportReadError("dead link")
    return transport


async def test_inverter_data_is_not_fresh_after_failed_local_reads() -> None:
    """There is no portal to fall back on, so the old data must age and then go."""
    device = inverter()
    device._local_transport = dead_transport()
    old = datetime(2026, 1, 1)
    device._transport_runtime = Mock()
    device._runtime_cache_time = device._energy_cache_time = old
    device._battery_cache_time = device._parameters_cache_time = old
    device.parameters = {"HOLD_AC_CHARGE_SOC_LIMIT": 90}

    for _ in range(5):
        await device.refresh(force=True, include_parameters=True)

    assert device.transport_link_down
    assert not device.has_data
    assert not device.parameters_complete
    assert device._parameters_cache_time == old
    for stamp in ("_runtime_cache_time", "_energy_cache_time", "_battery_cache_time"):
        assert getattr(device, stamp) in (None, old), stamp


async def test_gridboss_data_is_not_fresh_after_failed_local_reads() -> None:
    device = MIDDevice(client=NO_CLIENT, serial_number="1234567890", model="GridBOSS")
    device._local_transport = dead_transport()
    old = datetime(2026, 1, 1)
    device._transport_runtime = Mock()
    device._runtime_cache_time = device._last_refresh = old

    for _ in range(5):
        await device.refresh()

    assert device.transport_link_down
    assert not device.has_data
    assert device._runtime_cache_time in (None, old)
    assert device._last_refresh == old


async def test_an_inverter_without_any_connection_still_warns(
    caplog: pytest.LogCaptureFixture,
) -> None:
    device = HybridInverter(client=NO_CLIENT, serial_number="1234567890", model="18KPV")
    with caplog.at_level(logging.WARNING, logger="pylxpweb"):
        await device.refresh(force=True, include_parameters=True)
    assert "Unexpected error fetching battery data for 1234567890" in caplog.text
    assert not device.has_data
    assert not device.parameters_complete
    with pytest.raises(LuxpowerDeviceError, match="no cloud connection"):
        await device.write_parameters({67: 50})


async def test_station_and_parallel_group() -> None:
    station = Station(
        client=NO_CLIENT,
        plant_id=7,
        name="Local",
        location=Location(address="", country=""),
        timezone="UTC",
        created_date=datetime.now(),
    )
    group = ParallelGroup(
        client=NO_CLIENT, station=station, name="A", first_device_serial="1234567890"
    )
    assert await group.get_combined_energy() == {"today_kwh": 0.0, "lifetime_kwh": 0.0}
    group.inverters = [inverter()]

    with pytest.raises(LuxpowerDeviceError, match="^Station 7 has no cloud connection"):
        await station.set_daylight_saving_time(True)
    assert station.daylight_saving_time is False
    with pytest.raises(LuxpowerDeviceError, match="^Station 7 has no cloud connection"):
        await station.get_daylight_saving_time_enabled()
    with pytest.raises(LuxpowerDeviceError, match="^Parallel group A has no cloud connection"):
        await group.get_combined_energy()
    # It needs the client's time zone, so it stops before the portal.
    assert await station.sync_dst_setting() is False


async def test_firmware_progress_comes_from_the_cache_first() -> None:
    device = inverter()
    device._firmware_update_info = known = Mock(in_progress=False)
    device._firmware_update_cache_time = datetime.now()
    assert await device.get_firmware_update_progress() is known
    with pytest.raises(LuxpowerDeviceError, match="has no cloud connection"):
        await device.get_firmware_update_progress(force=True)
