"""One divisor between the raw register value and the portal's number, both ways."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from pylxpweb._portal_scale import portal_divisor
from pylxpweb.constants.registers import REGISTER_TO_PARAM_KEYS
from pylxpweb.devices.inverters.hybrid import HybridInverter
from pylxpweb.endpoints.control import ControlEndpoints

# Written out, so that a changed scale in any table fails here.
DIVIDED_BY_100 = {27, 28}
DIVIDED_BY_10 = {22, 25, 66, 74, 82, 100, 103, 158, 159, 169, 202, 206, 208, 219, 228, 232}


def cloud_writable() -> list[int]:
    registers = []
    for register in REGISTER_TO_PARAM_KEYS:
        try:
            ControlEndpoints._resolve_named_write(register, 1)
        except ValueError:
            continue
        registers.append(register)
    return registers


def test_the_divisor_of_every_named_register() -> None:
    for register in REGISTER_TO_PARAM_KEYS:
        expected = 100 if register in DIVIDED_BY_100 else 10 if register in DIVIDED_BY_10 else 1
        assert portal_divisor(register) == expected, register


@pytest.mark.parametrize("raw", [0, 1, 41, 120, 595])
async def test_a_cloud_read_returns_what_a_cloud_write_sent(raw: int) -> None:
    client = Mock()
    inverter = HybridInverter(client=client, serial_number="1234567890", model="Test")
    registers = cloud_writable()
    assert len(registers) == 42
    for register in registers:
        name, shown = ControlEndpoints._resolve_named_write(register, raw)
        answer = SimpleNamespace(parameters={name: shown})
        client.api.control.read_parameters = AsyncMock(return_value=answer)
        assert await inverter._read_modbus_register(register) == raw, register
