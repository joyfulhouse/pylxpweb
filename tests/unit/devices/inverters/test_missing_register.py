"""A setting that is not in the answer must raise, not read as off or 0."""

from __future__ import annotations

from unittest.mock import AsyncMock, Mock

import pytest

from pylxpweb import LuxpowerClient
from pylxpweb.devices.inverters.hybrid import HybridInverter
from pylxpweb.exceptions import LuxpowerDeviceError
from pylxpweb.transports.exceptions import TransportReadError
from pylxpweb.transports.modbus import ModbusTransport


def cloud(parameters: dict[str, object]) -> HybridInverter:
    client = Mock(spec=LuxpowerClient)
    client.api = Mock()
    client.api.control.read_parameters = AsyncMock(return_value=Mock(parameters=parameters))
    return HybridInverter(client=client, serial_number="1234567890", model="FlexBOSS21")


def local(words: dict[int, int]) -> HybridInverter:
    inverter = cloud({})
    inverter._transport = Mock()
    inverter._transport.read_parameters = AsyncMock(return_value=words)
    return inverter


@pytest.mark.parametrize(
    "answer",
    [{}, {"FUNC_CHARGE_LAST": None}, {"FUNC_CHARGE_LAST": ""}],
    ids=["absent", "null", "empty"],
)
async def test_cloud_bit_missing(answer: dict[str, object]) -> None:
    with pytest.raises(LuxpowerDeviceError, match="FUNC_CHARGE_LAST .* missing"):
        await cloud(answer).get_charge_last()


@pytest.mark.parametrize("value", [True, False])
async def test_cloud_bit_present(value: bool) -> None:
    assert await cloud({"FUNC_CHARGE_LAST": value}).get_charge_last() is value


@pytest.mark.parametrize(
    "answer",
    [{}, {"HOLD_LEAD_ACID_CHARGE_RATE": None}, {"HOLD_LEAD_ACID_CHARGE_RATE": ""}],
    ids=["absent", "null", "empty"],
)
async def test_cloud_value_missing(answer: dict[str, object]) -> None:
    with pytest.raises(LuxpowerDeviceError, match="HOLD_LEAD_ACID_CHARGE_RATE .* missing"):
        await cloud(answer).get_charge_current_limit()


@pytest.mark.parametrize("value", [0, "0", "140"])
async def test_cloud_value_present(value: int | str) -> None:
    """A real 0 stays 0."""
    limit = await cloud({"HOLD_LEAD_ACID_CHARGE_RATE": value}).get_charge_current_limit()
    assert limit == int(value)


async def test_cloud_value_under_the_portal_name() -> None:
    """The portal has its own name for register 116, so this used to read 0."""
    inverter = cloud({"HOLD_P_TO_USER_START_DISCHG": "100"})
    assert await inverter.get_start_discharge_power() == 100


@pytest.mark.parametrize("words", [{}, {68: 0x1E15}], ids=["both", "end only"])
async def test_local_schedule_missing(words: dict[int, int]) -> None:
    """00:00 is a valid time, so it must not stand in for a missing one."""
    with pytest.raises(LuxpowerDeviceError, match="68-69 were missing"):
        await local(words).get_ac_charge_schedule(0)


async def test_local_schedule_midnight() -> None:
    schedule = await local({68: 0, 69: 0}).get_ac_charge_schedule(0)
    assert set(schedule.values()) == {0}


async def test_bit_write_without_the_current_value() -> None:
    """0 in its place would switch off the other 15 settings of the register."""
    transport = ModbusTransport(host="127.0.0.1", serial="1234567890")
    transport.read_parameters = AsyncMock(return_value={})
    transport.write_parameters = AsyncMock(return_value=True)
    with pytest.raises(TransportReadError, match="Register 21 was missing"):
        await transport.write_named_parameters({"FUNC_EPS_EN": True})
    inverter = cloud({})
    inverter._transport = transport
    with pytest.raises(LuxpowerDeviceError):
        await inverter.set_charge_last(True)
    transport.write_parameters.assert_not_awaited()
