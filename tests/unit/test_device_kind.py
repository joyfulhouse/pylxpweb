"""A named write for the other kind of device is refused before it is sent."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from pylxpweb.device_kind import (
    GRIDBOSS_OWN_HOLDING_REGISTERS,
    DeviceKind,
    device_kind_from_api_type,
    device_kind_from_type_code,
)
from pylxpweb.devices.inverters._features import DEVICE_TYPE_CODE_TO_FAMILY
from pylxpweb.transports import DongleTransport, HTTPTransport, HybridTransport, ModbusTransport
from pylxpweb.transports._register_readers import is_midbox_device
from pylxpweb.transports.discovery import is_gridboss_device

SMART_PORT = {"BIT_MIDBOX_SP_MODE_1": 2}
PV_INPUT = {"HOLD_PV_INPUT_MODE": 4}


def local(kind: type, words: dict[int, int]) -> ModbusTransport | DongleTransport:
    """A local transport whose device holds the given words. Writes are recorded."""
    if kind is ModbusTransport:
        transport = ModbusTransport(host="127.0.0.1", serial="TEST000001")
        transport._inter_register_delay = 0
    else:
        transport = DongleTransport(
            host="127.0.0.1", dongle_serial="DONGLE0001", inverter_serial="TEST000001"
        )
        transport._inter_register_delay = 0
        transport._write_step_delay = 0
        transport._verify_writes = False
    transport._connected = True

    async def read(address: int, count: int) -> list[int]:
        return [words.get(address + i, 0) for i in range(count)]

    transport._read_holding_registers = AsyncMock(side_effect=read)
    transport._write_holding_registers = AsyncMock(return_value=True)
    return transport


def cloud(device_type: int) -> HTTPTransport:
    client = MagicMock()
    control = client.api.control
    control.read_parameters = AsyncMock(
        return_value=SimpleNamespace(deviceType=device_type, parameters={})
    )
    control.write_parameter = AsyncMock(return_value=SimpleNamespace(success=True))
    control.control_function = AsyncMock(return_value=SimpleNamespace(success=True))
    transport = HTTPTransport(client, "TEST000001")
    transport._connected = True
    return transport


def test_kind_of_every_type_code() -> None:
    known = {code: device_kind_from_type_code(code) for code in range(65536)}
    assert {c for c, kind in known.items() if kind is DeviceKind.GRIDBOSS} == {50}
    inverters = {c for c, kind in known.items() if kind is DeviceKind.INVERTER}
    assert inverters == {*DEVICE_TYPE_CODE_TO_FAMILY, 16390}
    assert known[0] is DeviceKind.UNKNOWN


def test_the_other_checks_agree() -> None:
    for code in (0, 12, 50, 54, 2092, 9999, 16390):
        gridboss = device_kind_from_type_code(code) is DeviceKind.GRIDBOSS
        assert is_gridboss_device(code) is is_midbox_device(code) is gridboss


def test_kind_of_portal_types() -> None:
    assert device_kind_from_api_type(9) is DeviceKind.GRIDBOSS
    assert device_kind_from_api_type(6) is DeviceKind.INVERTER
    assert device_kind_from_api_type(3) is DeviceKind.UNKNOWN
    assert device_kind_from_api_type(None) is DeviceKind.UNKNOWN


@pytest.mark.parametrize("kind", [ModbusTransport, DongleTransport])
@pytest.mark.parametrize(
    ("code", "wrong", "right"), [(50, PV_INPUT, SMART_PORT), (2092, SMART_PORT, PV_INPUT)]
)
async def test_local_write_for_the_other_kind(
    kind: type, code: int, wrong: dict[str, int], right: dict[str, int]
) -> None:
    transport = local(kind, {19: code})
    await transport.read_parameters(19, 1)

    with pytest.raises(ValueError, match="belongs to"):
        await transport.write_named_parameters(wrong)
    # One wrong name stops the right one too.
    with pytest.raises(ValueError, match="belongs to"):
        await transport.write_named_parameters(right | wrong)
    transport._write_holding_registers.assert_not_awaited()

    assert await transport.write_named_parameters(right)
    transport._write_holding_registers.assert_awaited_once()


@pytest.mark.parametrize("kind", [ModbusTransport, DongleTransport])
@pytest.mark.parametrize("words", [None, {19: 0}, {19: 9999}])
async def test_unknown_kind_writes_as_before(kind: type, words: dict[int, int] | None) -> None:
    """Smart port modes are written before H19 is read, and some inverters report 0."""
    transport = local(kind, words or {})
    if words is not None:
        await transport.read_parameters(0, 40)
    assert transport.device_kind is DeviceKind.UNKNOWN
    assert await transport.write_named_parameters(SMART_PORT)
    assert await transport.write_named_parameters(PV_INPUT)
    assert transport._write_holding_registers.await_count == 2


@pytest.mark.parametrize("code", [50, 2092])
async def test_shared_names_stay_writable(code: int) -> None:
    transport = local(ModbusTransport, {19: code})
    assert await transport.read_device_type() == code
    for name in ("HOLD_COM_ADDR", "HOLD_MODBUS_ADDRESS", "HOLD_LANGUAGE"):
        assert await transport.write_named_parameters({name: 1})


async def test_unknown_name_is_reported_as_before() -> None:
    transport = local(ModbusTransport, {19: 50})
    await transport.read_device_type()
    with pytest.raises(ValueError, match="Unknown parameter name: FUNC_AC_COUPLE_EN_1"):
        await transport.write_named_parameters({"FUNC_AC_COUPLE_EN_1": True})


async def test_failed_type_read_leaves_the_kind_unknown() -> None:
    transport = local(ModbusTransport, {})
    transport._read_holding_registers = AsyncMock(side_effect=OSError("no reply"))
    with pytest.raises(OSError, match="no reply"):
        await transport.read_parameters(19, 1)
    assert transport.device_kind is DeviceKind.UNKNOWN


async def test_named_reads_on_a_gridboss() -> None:
    transport = local(ModbusTransport, {15: 1, 19: 50, 20: 0b10_01, 227: 30, 233: 80})
    before = await transport.read_named_parameters(20, 1)
    assert before == {"HOLD_PV_INPUT_MODE": 0b10_01}

    await transport.read_device_type()
    ports = await transport.read_named_parameters(20, 1)
    assert ports == {
        f"BIT_MIDBOX_SP_MODE_{port}": mode for port, mode in enumerate((1, 2, 0, 0), 1)
    }
    assert await transport.read_named_parameters(15, 1) == {"HOLD_COM_ADDR": 1}
    # Settings of the GridBOSS that the library has no name for keep their address.
    assert {227, 233} <= GRIDBOSS_OWN_HOLDING_REGISTERS
    assert await transport.read_named_parameters(227, 1) == {"227": 30}
    assert await transport.read_named_parameters(233, 1) == {"233": 80}


@pytest.mark.parametrize(
    ("device_type", "wrong", "right"), [(9, PV_INPUT, SMART_PORT), (6, SMART_PORT, PV_INPUT)]
)
async def test_cloud_write_for_the_other_kind(
    device_type: int, wrong: dict[str, int], right: dict[str, int]
) -> None:
    transport = cloud(device_type)
    control = transport._client.api.control
    assert await transport.write_named_parameters(wrong)  # kind not known yet
    control.write_parameter.reset_mock()

    await transport.read_named_parameters(0, 1)
    with pytest.raises(ValueError, match="Nothing was sent"):
        await transport.write_named_parameters(wrong)
    control.write_parameter.assert_not_awaited()
    assert await transport.write_named_parameters(right)
    # The portal knows many GridBOSS names that the library does not.
    assert await transport.write_named_parameters({"FUNC_AC_COUPLE_EN_1": True})


async def test_hybrid_does_not_fall_back_to_the_portal() -> None:
    http = cloud(9)
    hybrid = HybridTransport(local(ModbusTransport, {19: 50}), http)
    hybrid._connected = True
    assert hybrid.device_kind is DeviceKind.UNKNOWN
    await http.read_named_parameters(0, 1)
    assert hybrid.device_kind is DeviceKind.GRIDBOSS

    with pytest.raises(ValueError, match="belongs to"):
        await hybrid.write_named_parameters(PV_INPUT)
    hybrid.local_transport._write_holding_registers.assert_not_awaited()
    http._client.api.control.write_parameter.assert_not_awaited()
