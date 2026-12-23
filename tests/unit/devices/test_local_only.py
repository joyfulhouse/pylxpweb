"""A device without a cloud client says so when an operation needs the cloud."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

from pylxpweb.devices.inverters.hybrid import HybridInverter
from pylxpweb.devices.mid_device import MIDDevice
from pylxpweb.exceptions import LuxpowerDeviceError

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
    with pytest.raises(LuxpowerDeviceError, match="1234567890 has only a local connection"):
        await getattr(inverter(), method)(*arguments)


async def test_gridboss() -> None:
    gridboss = MIDDevice(client=NO_CLIENT, serial_number="1234567890", model="GridBOSS")
    with pytest.raises(LuxpowerDeviceError, match="1234567890 has only a local connection"):
        await gridboss.set_smart_port_mode(1, 0)


@pytest.mark.parametrize(
    ("client", "expected"),
    [(NO_CLIENT, True), (Mock(username=""), True), (Mock(username="user"), False)],
    ids=["no client", "no credentials", "cloud"],
)
def test_is_local_only(client: Any, expected: bool) -> None:
    assert inverter(client).is_local_only is expected
