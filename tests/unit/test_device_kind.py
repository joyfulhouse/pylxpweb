"""A named write for the other kind of device is refused before it is sent."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from pylxpweb import WrongDeviceKindError
from pylxpweb.constants.registers import MIDBOX_BIT_FIELD_LAYOUT, get_param_to_register_mapping
from pylxpweb.device_kind import (
    GRIDBOSS_OWN_HOLDING_REGISTERS,
    DeviceKind,
    check_parameters_fit,
    combine_device_kinds,
    device_kind_from_portal_parameters,
    device_kind_from_type_code,
)
from pylxpweb.devices.inverters._features import DEVICE_TYPE_CODE_TO_FAMILY
from pylxpweb.devices.inverters.generic import GenericInverter
from pylxpweb.parameter_freshness import parameter_keys_for_register
from pylxpweb.registers import HOLDING_BY_API_KEY
from pylxpweb.transports import DongleTransport, HTTPTransport, HybridTransport, ModbusTransport
from pylxpweb.transports._register_readers import is_midbox_device
from pylxpweb.transports.discovery import is_gridboss_device
from pylxpweb.transports.exceptions import TransportWriteError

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


def cloud(code: str | None) -> HTTPTransport:
    """A portal transport whose replies hold this type code. Writes are recorded."""
    client = MagicMock()
    control = client.api.control
    named = {} if code is None else {"HOLD_DEVICE_TYPE_CODE": code}
    words = {19: int(code or 0)}
    reply = SimpleNamespace(parameters=named, raw_registers=words)
    control.read_parameters = AsyncMock(return_value=reply)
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


@pytest.mark.parametrize(
    ("code", "kind"),
    [
        ("50", DeviceKind.GRIDBOSS),
        *((str(code), DeviceKind.INVERTER) for code in (12, 44, 54, 2092, 10284, 16390)),
        *((code, DeviceKind.UNKNOWN) for code in ("0", "9999", "", "abc", None)),
    ],
)
def test_kind_of_portal_replies(code: str | None, kind: DeviceKind) -> None:
    """The known codes are as recorded portal replies hold them: as text."""
    assert device_kind_from_portal_parameters({"HOLD_DEVICE_TYPE_CODE": code}) is kind
    assert device_kind_from_portal_parameters({"HOLD_COM_ADDR": 1}) is DeviceKind.UNKNOWN


def test_combining_two_readings() -> None:
    for first in DeviceKind:
        assert combine_device_kinds(first, first) is first
        assert combine_device_kinds(first, DeviceKind.UNKNOWN) is first
        assert combine_device_kinds(DeviceKind.UNKNOWN, first) is first
    one, other = DeviceKind.INVERTER, DeviceKind.GRIDBOSS
    assert combine_device_kinds(one, other) is DeviceKind.UNKNOWN
    assert combine_device_kinds(other, one) is DeviceKind.UNKNOWN


async def read_code(transport: ModbusTransport | HTTPTransport, code: int, method: str) -> None:
    """Let the device report this type code once."""
    if isinstance(transport, HTTPTransport):
        reply = SimpleNamespace(
            parameters={"HOLD_DEVICE_TYPE_CODE": str(code)}, raw_registers={19: code}
        )
        transport._client.api.control.read_parameters.return_value = reply
    else:
        transport._read_holding_registers = AsyncMock(return_value=[code])
    if method == "read_device_type":
        await transport.read_device_type()
    else:
        await getattr(transport, method)(19, 1)


@pytest.mark.parametrize(
    ("make", "method"),
    [
        (lambda: local(ModbusTransport, {}), "read_device_type"),
        (lambda: local(ModbusTransport, {}), "read_parameters"),
        (lambda: cloud(None), "read_parameters"),
        (lambda: cloud(None), "read_named_parameters"),
    ],
)
@pytest.mark.parametrize(
    ("code", "misread", "wrong", "right"),
    [(2092, 50, SMART_PORT, PV_INPUT), (50, 2092, PV_INPUT, SMART_PORT)],
)
async def test_one_misread_type_code(
    make: Callable[[], ModbusTransport | HTTPTransport],
    method: str,
    code: int,
    misread: int,
    wrong: dict[str, int],
    right: dict[str, int],
) -> None:
    """It must not turn the check around: then only wrong writes would pass."""
    transport = make()
    kind = device_kind_from_type_code(code)
    await read_code(transport, code, method)
    assert transport.device_kind is kind

    for nothing in (0, 9999):
        await read_code(transport, nothing, method)
        assert transport.device_kind is kind

    await read_code(transport, misread, method)
    assert transport.device_kind is DeviceKind.UNKNOWN
    transport._read_holding_registers = AsyncMock(return_value=[0])
    assert await transport.write_named_parameters(right)
    assert await transport.write_named_parameters(wrong)  # as without the check

    await read_code(transport, 0, method)
    assert transport.device_kind is DeviceKind.UNKNOWN
    await read_code(transport, code, method)
    assert transport.device_kind is kind
    with pytest.raises(WrongDeviceKindError, match="belongs to"):
        await transport.write_named_parameters(wrong)


@pytest.mark.parametrize("kind", [ModbusTransport, DongleTransport])
@pytest.mark.parametrize(
    ("code", "wrong", "right"), [(50, PV_INPUT, SMART_PORT), (2092, SMART_PORT, PV_INPUT)]
)
async def test_local_write_for_the_other_kind(
    kind: type, code: int, wrong: dict[str, int], right: dict[str, int]
) -> None:
    transport = local(kind, {19: code})
    await transport.read_parameters(19, 1)

    with pytest.raises(WrongDeviceKindError, match="belongs to"):
        await transport.write_named_parameters(wrong)
    # One wrong name stops the right one too.
    with pytest.raises(WrongDeviceKindError, match="belongs to"):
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
async def test_other_names_stay_writable(code: int) -> None:
    """The effect on a GridBOSS of most of them is not known, so they pass as before."""
    transport = local(ModbusTransport, {19: code})
    assert await transport.read_device_type() == code
    for name in ("HOLD_COM_ADDR", "HOLD_MODBUS_ADDRESS", "HOLD_AC_CHARGE_POWER_CMD"):
        assert await transport.write_named_parameters({name: 1})
    assert await transport.write_named_parameters({"FUNC_BUZZER_EN": True})


def refused_on_a_gridboss(names: Iterable[str]) -> set[str]:
    refused = set()
    for name in names:
        try:
            check_parameters_fit(DeviceKind.GRIDBOSS, [name])
        except WrongDeviceKindError:
            refused.add(name)
    return refused


def test_which_inverter_names_a_gridboss_refuses() -> None:
    """In every table of inverter names: local, portal and register definitions."""
    own = GRIDBOSS_OWN_HOLDING_REGISTERS
    assert len(own) == 51
    local_names = get_param_to_register_mapping()
    assert refused_on_a_gridboss(local_names) == {n for n, r in local_names.items() if r in own}
    portal = {n: r for r in range(400) for n in parameter_keys_for_register(r, "cloud")}
    assert refused_on_a_gridboss(portal) == {n for n, r in portal.items() if r in own}
    defined = {n: entry.address for n, entry in HOLDING_BY_API_KEY.items()}
    assert refused_on_a_gridboss(defined) == {n for n, r in defined.items() if r in own}

    everything = local_names | portal | defined
    refused = refused_on_a_gridboss(everything)
    assert len(refused) == 54
    registers = {everything[name] for name in refused}
    assert registers == {20, 227, 228, 232, 233, 234, *range(256, 260), *range(269, 275)}
    assert not refused_on_a_gridboss(MIDBOX_BIT_FIELD_LAYOUT)


@pytest.mark.parametrize("name", ["FUNC_ENERTEK_WORKING_MODE", "HOLD_GEN_START_HOUR_1"])
async def test_names_that_only_the_portal_knows(name: str) -> None:
    http = cloud("50")
    control = http._client.api.control
    value = False if name.startswith("FUNC") else 1
    await http.read_named_parameters(0, 127)
    with pytest.raises(WrongDeviceKindError, match=name):
        await http.write_named_parameters({name: value})
    control.write_parameter.assert_not_awaited()
    control.control_function.assert_not_awaited()

    inverter = cloud("2092")
    await inverter.read_named_parameters(0, 127)
    assert await inverter.write_named_parameters({name: value})


@pytest.mark.parametrize("name", ["FUNC_BATTERY_BACKUP_CTRL", "FUNC_SPORADIC_CHARGE"])
async def test_inverter_bits_in_a_gridboss_soc_register(name: str) -> None:
    """H233 holds the end SOC (high byte) and start SOC of smart load 4 on a GridBOSS.

    The portal decodes the same word with the inverter's bit names. At 90 % and
    60 % (or 40 % and 90 %) some of these bits are set, so writing one by name
    would change a SOC limit.
    """
    for word in (0x3C5A, 0x285A):
        transport = local(ModbusTransport, {19: 50, 233: word})
        await transport.read_device_type()
        with pytest.raises(WrongDeviceKindError, match="belongs to an inverter"):
            await transport.write_named_parameters({name: False})
        transport._write_holding_registers.assert_not_awaited()

    http = cloud("50")
    await http.read_named_parameters(0, 127)
    with pytest.raises(WrongDeviceKindError, match="belongs to an inverter"):
        await http.write_named_parameters({name: False})
    http._client.api.control.control_function.assert_not_awaited()

    inverter = local(ModbusTransport, {19: 2092, 233: 0x0002})
    await inverter.read_device_type()
    assert await inverter.write_named_parameters({name: True})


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
    ("code", "wrong", "right"), [("50", PV_INPUT, SMART_PORT), ("54", SMART_PORT, PV_INPUT)]
)
async def test_cloud_write_for_the_other_kind(
    code: str, wrong: dict[str, int], right: dict[str, int]
) -> None:
    transport = cloud(code)
    control = transport._client.api.control
    assert await transport.write_named_parameters(wrong)  # kind not known yet
    control.write_parameter.reset_mock()

    await transport.read_named_parameters(0, 127)
    with pytest.raises(WrongDeviceKindError, match="Nothing was sent"):
        await transport.write_named_parameters(wrong)
    control.write_parameter.assert_not_awaited()
    assert await transport.write_named_parameters(right)
    # The portal knows many GridBOSS names that the library does not.
    assert await transport.write_named_parameters({"FUNC_AC_COUPLE_EN_1": True})


async def test_hybrid_does_not_fall_back_to_the_portal() -> None:
    http = cloud("50")
    hybrid = HybridTransport(local(ModbusTransport, {19: 50}), http)
    hybrid._connected = True
    assert hybrid.device_kind is DeviceKind.UNKNOWN
    await http.read_named_parameters(0, 127)
    assert hybrid.device_kind is DeviceKind.GRIDBOSS

    with pytest.raises(WrongDeviceKindError, match="belongs to"):
        await hybrid.write_named_parameters(PV_INPUT)
    hybrid.local_transport._write_holding_registers.assert_not_awaited()
    http._client.api.control.write_parameter.assert_not_awaited()


@pytest.mark.parametrize(("local_code", "portal_code"), [(50, "2092"), (2092, "50")])
@pytest.mark.parametrize("local_works", [True, False])
async def test_hybrid_whose_transports_disagree(
    local_code: int, portal_code: str, local_works: bool
) -> None:
    """Neither is preferred, and neither refuses a write on its own."""
    modbus, http = local(ModbusTransport, {19: local_code}), cloud(portal_code)
    hybrid = HybridTransport(modbus, http)
    hybrid._connected = True
    await modbus.read_device_type()
    assert hybrid.device_kind is device_kind_from_type_code(local_code)
    await http.read_named_parameters(0, 127)
    assert hybrid.device_kind is DeviceKind.UNKNOWN

    if not local_works:
        modbus._write_holding_registers.side_effect = TransportWriteError("no reply")
    assert await hybrid.write_named_parameters(PV_INPUT)
    assert await hybrid.write_named_parameters(SMART_PORT)
    portal_writes = http._client.api.control.write_parameter.await_count
    assert portal_writes == (0 if local_works else 2)


async def test_hybrid_never_retries_a_refused_name() -> None:
    """Even if only the local side refuses it, the portal must not get it."""
    http = cloud(None)
    hybrid = HybridTransport(local(ModbusTransport, {}), http)
    hybrid._connected = True
    refusal = WrongDeviceKindError("Refusing to write HOLD_PV_INPUT_MODE")
    hybrid.local_transport.write_named_parameters = AsyncMock(side_effect=refusal)
    with pytest.raises(WrongDeviceKindError):
        await hybrid.write_named_parameters(PV_INPUT)
    assert issubclass(WrongDeviceKindError, ValueError)
    assert hybrid.is_using_local
    http._client.api.control.write_parameter.assert_not_awaited()


async def test_hybrid_with_one_old_and_one_new_misread() -> None:
    """The portal is rarely read, so its wrong reading can stay for long."""
    modbus, http = local(ModbusTransport, {}), cloud("2092")  # really a GridBOSS
    hybrid = HybridTransport(modbus, http)
    hybrid._connected = True
    await read_code(modbus, 50, "read_device_type")
    await http.read_named_parameters(0, 127)
    assert hybrid.device_kind is DeviceKind.UNKNOWN
    await read_code(modbus, 2092, "read_device_type")
    assert modbus.device_kind is http.device_kind is hybrid.device_kind is DeviceKind.UNKNOWN
    assert await hybrid.write_named_parameters(SMART_PORT)

    await read_code(modbus, 50, "read_device_type")
    await read_code(http, 50, "read_parameters")
    await read_code(http, 50, "read_parameters")
    assert hybrid.device_kind is DeviceKind.GRIDBOSS


async def test_the_read_that_tells_the_kind_uses_its_names() -> None:
    transport = local(ModbusTransport, {19: 50, 20: 0b10_01})
    first = await transport.read_named_parameters(0, 40)
    assert first == await transport.read_named_parameters(0, 40)
    assert first["BIT_MIDBOX_SP_MODE_1"] == 1
    assert "HOLD_PV_INPUT_MODE" not in first


async def test_quick_charge_does_not_go_to_the_cloud_after_a_refusal() -> None:
    client = MagicMock()
    client.api.control.start_quick_charge = AsyncMock(return_value=SimpleNamespace(success=True))
    inverter = GenericInverter(client=client, serial_number="TEST000001", model="18KPV")
    inverter._transport = local(ModbusTransport, {19: 50})
    await inverter._transport.read_device_type()
    with pytest.raises(WrongDeviceKindError):
        await inverter.enable_quick_charge(minute=30)
    client.api.control.start_quick_charge.assert_not_awaited()
