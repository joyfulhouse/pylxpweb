"""The setting getters give the same value on both routes, and never invent one.

Each route is faked with the keys it really returns: raw words by address from a
local transport, named values, mostly strings, from the portal.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

from pylxpweb import LuxpowerClient
from pylxpweb.devices.inverters._features import InverterFamily
from pylxpweb.devices.inverters.hybrid import HybridInverter
from pylxpweb.exceptions import LuxpowerDeviceError

WORDS = {
    19: 2092, 21: 1 << 7, 66: 55, 67: 101, 74: 20,
    158: 405, 159: 580, 160: 0, 161: 85, 233: 1 << 12,
}  # fmt: skip
PORTAL = {
    19: {"HOLD_DEVICE_TYPE_CODE": "2092"},
    21: {"FUNC_AC_CHARGE": True},
    66: {"HOLD_AC_CHARGE_POWER_CMD": "5.5"},
    67: {"HOLD_AC_CHARGE_SOC_LIMIT": "101"},
    74: {"HOLD_FORCED_CHG_POWER_CMD": "2"},
    158: {"HOLD_AC_CHARGE_START_BATTERY_VOLTAGE": "40.5"},
    159: {"HOLD_AC_CHARGE_END_BATTERY_VOLTAGE": "58"},
    160: {"HOLD_AC_CHARGE_START_BATTERY_SOC": "0"},
    161: {"HOLD_AC_CHARGE_END_BATTERY_SOC": "85"},
    233: {"FUNC_SPORADIC_CHARGE": True},
}


def make(
    route: str, family: InverterFamily = InverterFamily.EG4_HYBRID, missing: tuple[int, ...] = ()
) -> HybridInverter:
    """An inverter on one route, whose answers lack the *missing* registers."""

    def portal(_serial: str, start: int, count: int) -> Mock:
        found: dict[str, Any] = {}
        for register, named in PORTAL.items():
            if start <= register < start + count and register not in missing:
                found |= named
        return Mock(parameters=found)

    def words(start: int, count: int) -> dict[int, int]:
        return {r: w for r, w in WORDS.items() if start <= r < start + count and r not in missing}

    def bits(start: int, count: int) -> dict[str, bool]:
        return portal("", start, count).parameters

    client = Mock(spec=LuxpowerClient)
    client.api = Mock()
    client.api.control.read_parameters = AsyncMock(side_effect=portal)
    inverter = HybridInverter(client=client, serial_number="1234567890", model="Test")
    inverter._features.model_family = family
    if route == "local":
        inverter._transport = Mock()
        inverter._transport.read_parameters = AsyncMock(side_effect=words)
        inverter._transport.read_named_parameters = AsyncMock(side_effect=bits)
    return inverter


@pytest.mark.parametrize("route", ["local", "cloud"])
async def test_both_routes_agree(route: str) -> None:
    inverter = make(route)

    settings = await inverter.get_ac_charge_settings()
    assert {k: settings[k] for k in ("enabled", "power_percent", "soc_limit")} == {
        "enabled": True,
        "power_percent": 5.5,
        "soc_limit": 101,
    }
    assert await inverter.get_charge_discharge_power() == {
        "charge_power_percent": 5.5,
        "forced_charge_power_percent": 2.0,
    }
    assert await inverter.get_ac_charge_soc_limits() == {"start_soc": 0, "end_soc": 101}
    assert await inverter.get_ac_charge_voltage_limits() == {
        "start_voltage": 40.5,
        "end_voltage": 58.0,
    }
    assert await inverter.get_sporadic_charge() is True


@pytest.mark.parametrize("route", ["local", "cloud"])
async def test_missing_values(route: str) -> None:
    """The value that is missing is None. The other one stays."""
    settings = await make(route, missing=(66, 67)).get_ac_charge_settings()
    assert settings["power_percent"] is None
    assert settings["soc_limit"] is None
    assert await make(route, missing=(74,)).get_charge_discharge_power() == {
        "charge_power_percent": 5.5,
        "forced_charge_power_percent": None,
    }
    assert await make(route, missing=(160,)).get_ac_charge_soc_limits() == {
        "start_soc": None,
        "end_soc": 101,
    }
    assert await make(route, missing=(159,)).get_ac_charge_voltage_limits() == {
        "start_voltage": 40.5,
        "end_voltage": None,
    }
    with pytest.raises(LuxpowerDeviceError, match="FUNC_SPORADIC_CHARGE"):
        await make(route, missing=(233,)).get_sporadic_charge()


@pytest.mark.parametrize("route", ["local", "cloud"])
@pytest.mark.parametrize(
    ("family", "stop"),
    [
        (InverterFamily.EG4_OFFGRID, 85),
        (InverterFamily.EG4_HYBRID, 101),
        (InverterFamily.LXP, 101),
    ],
)
async def test_off_grid_models_stop_ac_charging_at_register_161(
    route: str, family: InverterFamily, stop: int
) -> None:
    """On the 12000XP and 6000XP register 67 does nothing."""
    inverter = make(route, family)

    assert (await inverter.get_ac_charge_soc_limits())["end_soc"] == stop
    assert (await inverter.get_ac_charge_settings())["soc_limit"] == stop


@pytest.mark.parametrize("route", ["local", "cloud"])
@pytest.mark.parametrize(
    ("code", "stop"), [(54, 85), (38, 85), (2102, 85), (2092, 101), (0x4006, 101), (0, 101)]
)
async def test_stop_limit_before_the_model_is_detected(
    monkeypatch: pytest.MonkeyPatch, route: str, code: int, stop: int
) -> None:
    """A new object doesn't know its model yet. The type code tells."""
    monkeypatch.setitem(WORDS, 19, code)
    monkeypatch.setitem(PORTAL, 19, {"HOLD_DEVICE_TYPE_CODE": str(code)})
    inverter = make(route, InverterFamily.UNKNOWN)

    assert (await inverter.get_ac_charge_soc_limits())["end_soc"] == stop
    assert (await inverter.get_ac_charge_settings())["soc_limit"] == stop
    assert inverter._features_detected is False


@pytest.mark.parametrize("route", ["local", "cloud"])
async def test_stop_limit_without_a_type_code_is_none(route: str) -> None:
    inverter = make(route, InverterFamily.UNKNOWN, missing=(19,))

    assert (await inverter.get_ac_charge_soc_limits())["end_soc"] is None
    assert (await inverter.get_ac_charge_settings())["soc_limit"] is None


@pytest.mark.parametrize("route", ["local", "cloud"])
async def test_detected_unknown_model_uses_register_67(route: str) -> None:
    """No second read of the type code, which is missing here."""
    inverter = make(route, InverterFamily.UNKNOWN, missing=(19,))
    inverter._features_detected = True

    assert (await inverter.get_ac_charge_soc_limits())["end_soc"] == 101


@pytest.mark.parametrize("route", ["local", "cloud"])
async def test_missing_off_grid_stop_limit_is_none(route: str) -> None:
    """Register 67 is no substitute."""
    inverter = make(route, InverterFamily.EG4_OFFGRID, missing=(161,))

    assert (await inverter.get_ac_charge_soc_limits())["end_soc"] is None
    assert (await inverter.get_ac_charge_settings())["soc_limit"] is None


@pytest.mark.parametrize(
    ("family", "charge", "forced"),
    [
        (InverterFamily.EG4_HYBRID, 5.5, 2.0),
        (InverterFamily.EG4_OFFGRID, 55, None),
        (InverterFamily.LXP, None, None),
        (InverterFamily.UNKNOWN, None, None),
    ],
)
async def test_local_power_needs_a_known_unit(
    family: InverterFamily, charge: float | None, forced: float | None
) -> None:
    """Registers 66 and 74 hold 0.1 kW steps on EG4 hybrids, but not on every family."""
    assert await make("local", family).get_charge_discharge_power() == {
        "charge_power_percent": charge,
        "forced_charge_power_percent": forced,
    }
    assert (await make("local", family).get_ac_charge_settings())["power_percent"] == charge


@pytest.mark.parametrize("family", [InverterFamily.EG4_OFFGRID, InverterFamily.LXP])
async def test_portal_power_is_passed_on(family: InverterFamily) -> None:
    """The portal scales the value itself, so the unit need not be known."""
    assert await make("cloud", family).get_charge_discharge_power() == {
        "charge_power_percent": 5.5,
        "forced_charge_power_percent": 2.0,
    }
