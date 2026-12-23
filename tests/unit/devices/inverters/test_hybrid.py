"""Unit tests for HybridInverter class."""

from __future__ import annotations

from datetime import datetime
from unittest.mock import AsyncMock, Mock, patch

import pytest

from pylxpweb import BatteryControlMode, LuxpowerClient
from pylxpweb.constants import ScheduleType
from pylxpweb.devices.inverters.hybrid import HybridInverter
from pylxpweb.endpoints.control import ControlEndpoints
from pylxpweb.exceptions import LuxpowerDeviceError
from pylxpweb.models import SuccessResponse


@pytest.fixture
def mock_client() -> LuxpowerClient:
    """Create a mock client for testing."""
    client = Mock(spec=LuxpowerClient)
    client.api = Mock()
    client.api.control = Mock()
    return client


class TestHybridInverterInitialization:
    """Test HybridInverter initialization."""

    def test_hybrid_inverter_initialization(self, mock_client: LuxpowerClient) -> None:
        """Test HybridInverter can be instantiated."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        assert inverter.serial_number == "1234567890"
        assert inverter.model == "FlexBOSS21"
        assert inverter._runtime is None
        assert inverter._energy is None
        assert inverter._battery_bank is None


class TestACChargeOperations:
    """Test AC charge control operations."""

    @pytest.mark.asyncio
    async def test_get_ac_charge_settings(self, mock_client: LuxpowerClient) -> None:
        """Test reading AC charge configuration."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        # Mock function enable register read — the REAL cloud shape is a named
        # boolean (FUNC_AC_CHARGE), not a raw "reg_21" mask. The old fabricated
        # local-shaped value masked a bug where cloud reads always returned
        # enabled=False (post-beta.1 scan).
        mock_func_response = Mock()
        mock_func_response.parameters = {"FUNC_AC_CHARGE": True}

        # Mock AC charge parameters read
        mock_ac_response = Mock()
        mock_ac_response.parameters = {
            "HOLD_AC_CHARGE_POWER_CMD": 50,
            "HOLD_AC_CHARGE_SOC_LIMIT": 100,
            "HOLD_AC_CHARGE_ENABLE_1": 1,
            "HOLD_AC_CHARGE_ENABLE_2": 0,
        }

        mock_client.api.control.read_parameters = AsyncMock(
            side_effect=[mock_func_response, mock_ac_response]
        )

        # Get AC charge settings
        settings = await inverter.get_ac_charge_settings()

        # Verify both API calls
        assert mock_client.api.control.read_parameters.call_count == 2
        mock_client.api.control.read_parameters.assert_any_call("1234567890", 21, 1)
        mock_client.api.control.read_parameters.assert_any_call("1234567890", 66, 8)

        # Verify returned data
        assert settings == {
            "enabled": True,
            "power_percent": 50,
            "soc_limit": 100,
            "schedule1_enabled": True,
            "schedule2_enabled": False,
        }

    @pytest.mark.asyncio
    async def test_deprecated_schedule_flags_are_false_on_local_transport(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Local reads use "reg_N" keys, so set window 3 times leave both flags False."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        words = {72: 0x1E15, 73: 0x0017}  # 21:30 to 23:00

        async def read(start: int, count: int) -> dict[int, int]:
            return {addr: words.get(addr, 0) for addr in range(start, start + count)}

        inverter._transport = Mock()
        inverter._transport.read_parameters = AsyncMock(side_effect=read)
        inverter._transport.read_named_parameters = AsyncMock(return_value={"FUNC_AC_CHARGE": True})

        settings = await inverter.get_ac_charge_settings()

        inverter._transport.read_parameters.assert_any_await(66, 8)
        assert settings["schedule1_enabled"] is False
        assert settings["schedule2_enabled"] is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("portal_reply", "expected"),
        [
            # The names the portal returned for registers 72 and 73 on real units
            (
                {
                    "HOLD_AC_CHARGE_START_HOUR_2": "21",
                    "HOLD_AC_CHARGE_START_MINUTE_2": "00",
                    "HOLD_AC_CHARGE_END_HOUR_2": "23",
                    "HOLD_AC_CHARGE_END_MINUTE_2": "00",
                },
                (False, False),
            ),
            ({"HOLD_AC_CHARGE_ENABLE_1": 21, "HOLD_AC_CHARGE_ENABLE_2": 0}, (True, False)),
            ({"HOLD_AC_CHARGE_ENABLE_1": 0, "HOLD_AC_CHARGE_ENABLE_2": 23}, (False, True)),
            # bool() of a string: "0" is True, unlike the number 0
            ({"HOLD_AC_CHARGE_ENABLE_1": "0", "HOLD_AC_CHARGE_ENABLE_2": 0}, (True, False)),
        ],
    )
    async def test_deprecated_schedule_flags_follow_the_named_portal_keys(
        self,
        mock_client: LuxpowerClient,
        portal_reply: dict[str, int | str],
        expected: tuple[bool, bool],
    ) -> None:
        """Without the two named keys both flags are False, whatever the window says."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        mock_client.api.control.read_parameters = AsyncMock(
            side_effect=[Mock(parameters={"FUNC_AC_CHARGE": True}), Mock(parameters=portal_reply)]
        )

        settings = await inverter.get_ac_charge_settings()

        assert (settings["schedule1_enabled"], settings["schedule2_enabled"]) == expected

    @pytest.mark.asyncio
    async def test_set_ac_charge_enable(self, mock_client: LuxpowerClient) -> None:
        """Enabling AC charge (cloud) → control_function(FUNC_AC_CHARGE, True)."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        mock_client.api.control.control_function = AsyncMock(return_value=_cloud_success())

        result = await inverter.set_ac_charge(enabled=True)

        mock_client.api.control.control_function.assert_awaited_once_with(
            "1234567890", "FUNC_AC_CHARGE", True
        )
        assert result is True

    @pytest.mark.asyncio
    async def test_set_ac_charge_disable(self, mock_client: LuxpowerClient) -> None:
        """Disabling AC charge (cloud) → control_function(FUNC_AC_CHARGE, False)."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        mock_client.api.control.control_function = AsyncMock(return_value=_cloud_success())

        result = await inverter.set_ac_charge(enabled=False)

        mock_client.api.control.control_function.assert_awaited_once_with(
            "1234567890", "FUNC_AC_CHARGE", False
        )
        assert result is True

    @pytest.mark.asyncio
    async def test_set_ac_charge_enable_transport_uses_named_write(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Transport mode delegates bit 7 to the lock-held named RMW."""
        transport = Mock()
        transport.write_named_parameters = AsyncMock(return_value=True)
        inverter = HybridInverter(
            client=mock_client,
            serial_number="1234567890",
            model="FlexBOSS21",
            transport=transport,
        )

        result = await inverter.set_ac_charge(enabled=True)

        transport.write_named_parameters.assert_awaited_once_with({"FUNC_AC_CHARGE": True})
        assert result is True

    @pytest.mark.asyncio
    async def test_set_ac_charge_with_power_and_soc(self, mock_client: LuxpowerClient) -> None:
        """Cloud AC charge with power+SOC: named bit, then value-register writes."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        mock_client.api.control.control_function = AsyncMock(return_value=_cloud_success())
        mock_client.api.control.write_parameters = AsyncMock(return_value=_cloud_success())

        # Enable AC charge with power and SOC
        result = await inverter.set_ac_charge(enabled=True, power_percent=75, soc_limit=95)

        # Enable bit via named function control; power (reg 66) and SOC (reg 67)
        # written as value registers.
        mock_client.api.control.control_function.assert_awaited_once_with(
            "1234567890", "FUNC_AC_CHARGE", True
        )
        mock_client.api.control.write_parameters.assert_any_await("1234567890", {66: 75})
        mock_client.api.control.write_parameters.assert_any_await("1234567890", {67: 95})
        assert mock_client.api.control.write_parameters.await_count == 2
        assert result is True

    @pytest.mark.asyncio
    async def test_set_ac_charge_power_validation_too_low(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Test AC charge power validation - too low."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        # Try to set power below 0%
        with pytest.raises(ValueError, match="power_percent must be between 0 and 100"):
            await inverter.set_ac_charge(enabled=True, power_percent=-5)

    @pytest.mark.asyncio
    async def test_set_ac_charge_power_validation_too_high(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Test AC charge power validation - too high."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        # Try to set power above 100%
        with pytest.raises(ValueError, match="power_percent must be between 0 and 100"):
            await inverter.set_ac_charge(enabled=True, power_percent=105)

    @pytest.mark.asyncio
    async def test_set_ac_charge_soc_validation_too_low(self, mock_client: LuxpowerClient) -> None:
        """Test AC charge SOC validation - too low."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        # Try to set SOC below 0%
        with pytest.raises(ValueError, match="soc_limit must be between 0 and 101"):
            await inverter.set_ac_charge(enabled=True, soc_limit=-5)

    @pytest.mark.asyncio
    async def test_set_ac_charge_soc_validation_too_high(self, mock_client: LuxpowerClient) -> None:
        """Test AC charge SOC validation - too high (102 is past the 101 cap)."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        # Try to set SOC above 101%
        with pytest.raises(ValueError, match="soc_limit must be between 0 and 101"):
            await inverter.set_ac_charge(enabled=True, soc_limit=102)

    @pytest.mark.asyncio
    async def test_set_ac_charge_soc_101_accepted(self, mock_client: LuxpowerClient) -> None:
        """101% AC charge SOC limit is accepted (never-stop / cell-balancing).

        GH eg4_web_monitor#158: the inverter accepts 101 (= never stop AC
        charging, since SOC cannot reach 101). It must write reg 67 = 101,
        not raise.
        """
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        mock_client.api.control.control_function = AsyncMock(return_value=_cloud_success())
        mock_client.api.control.write_parameters = AsyncMock(return_value=_cloud_success())

        result = await inverter.set_ac_charge(enabled=True, soc_limit=101)

        mock_client.api.control.control_function.assert_awaited_once_with(
            "1234567890", "FUNC_AC_CHARGE", True
        )
        mock_client.api.control.write_parameters.assert_awaited_once_with("1234567890", {67: 101})
        assert result is True

    @pytest.mark.asyncio
    async def test_set_ac_charge_transport_write_failure_raises(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Transport-mode Modbus write failure raises (control-op convention)."""
        transport = Mock()
        transport.write_named_parameters = AsyncMock(return_value=False)
        inverter = HybridInverter(
            client=mock_client,
            serial_number="1234567890",
            model="FlexBOSS21",
            transport=transport,
        )

        with pytest.raises(LuxpowerDeviceError, match="requires a successful Modbus write"):
            await inverter.set_ac_charge(enabled=True)

    @pytest.mark.asyncio
    async def test_set_ac_charge_partial_cloud_failure_invalidates_cache(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Enable bit succeeds, value write fails → cache still invalidated.

        The enable bit mutated device state, so refresh() must not keep serving
        the stale reg-21 even though the overall call returns False.
        """
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        inverter._parameters_cache_time = 12345.0  # pretend the cache is fresh
        mock_client.api.control.control_function = AsyncMock(return_value=_cloud_success())
        mock_client.api.control.write_parameters = AsyncMock(return_value=_cloud_success(False))

        result = await inverter.set_ac_charge(enabled=True, power_percent=50)

        assert result is False
        assert inverter._parameters_cache_time is None


class TestEPSOperations:
    """Test EPS (backup) mode operations.

    In CLOUD mode these route through the atomic ``control_function`` API
    (server-side bit update preserving other bits), not a client-side
    read-modify-write. In TRANSPORT mode they do an on-device RMW.
    """

    @pytest.mark.asyncio
    async def test_set_eps_enabled_cloud(self, mock_client: LuxpowerClient) -> None:
        """Enabling EPS in cloud mode uses control_function(FUNC_EPS_EN, True)."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        mock_client.api.control.control_function = AsyncMock(return_value=_cloud_success())

        result = await inverter.set_eps_enabled(True)

        mock_client.api.control.control_function.assert_awaited_once_with(
            "1234567890", "FUNC_EPS_EN", True
        )
        assert result is True

    @pytest.mark.asyncio
    async def test_set_eps_disabled_cloud(self, mock_client: LuxpowerClient) -> None:
        """Disabling EPS in cloud mode uses control_function(FUNC_EPS_EN, False)."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        mock_client.api.control.control_function = AsyncMock(return_value=_cloud_success())

        result = await inverter.set_eps_enabled(False)

        mock_client.api.control.control_function.assert_awaited_once_with(
            "1234567890", "FUNC_EPS_EN", False
        )
        assert result is True

    @pytest.mark.asyncio
    async def test_set_eps_enabled_transport_uses_named_write(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Transport mode delegates bit 0 to the lock-held named RMW."""
        transport = Mock()
        transport.write_named_parameters = AsyncMock(return_value=True)
        inverter = HybridInverter(
            client=mock_client,
            serial_number="1234567890",
            model="FlexBOSS21",
            transport=transport,
        )

        result = await inverter.set_eps_enabled(True)

        transport.write_named_parameters.assert_awaited_once_with({"FUNC_EPS_EN": True})
        assert result is True


class TestForcedChargeDischargeOperations:
    """Test forced charge/discharge operations (cloud control_function path)."""

    @pytest.mark.asyncio
    async def test_set_forced_charge_enable(self, mock_client: LuxpowerClient) -> None:
        """Enable forced charge → control_function(FUNC_FORCED_CHG_EN, True)."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        mock_client.api.control.control_function = AsyncMock(return_value=_cloud_success())

        result = await inverter.set_forced_charge(True)

        mock_client.api.control.control_function.assert_awaited_once_with(
            "1234567890", "FUNC_FORCED_CHG_EN", True
        )
        assert result is True

    @pytest.mark.asyncio
    async def test_set_forced_charge_disable(self, mock_client: LuxpowerClient) -> None:
        """Disable forced charge → control_function(FUNC_FORCED_CHG_EN, False)."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        mock_client.api.control.control_function = AsyncMock(return_value=_cloud_success())

        result = await inverter.set_forced_charge(False)

        mock_client.api.control.control_function.assert_awaited_once_with(
            "1234567890", "FUNC_FORCED_CHG_EN", False
        )
        assert result is True

    @pytest.mark.asyncio
    async def test_set_forced_discharge_enable(self, mock_client: LuxpowerClient) -> None:
        """Enable forced discharge → control_function(FUNC_FORCED_DISCHG_EN, True)."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        mock_client.api.control.control_function = AsyncMock(return_value=_cloud_success())

        result = await inverter.set_forced_discharge(True)

        mock_client.api.control.control_function.assert_awaited_once_with(
            "1234567890", "FUNC_FORCED_DISCHG_EN", True
        )
        assert result is True

    @pytest.mark.asyncio
    async def test_set_forced_discharge_disable(self, mock_client: LuxpowerClient) -> None:
        """Disable forced discharge → control_function(FUNC_FORCED_DISCHG_EN, False)."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        mock_client.api.control.control_function = AsyncMock(return_value=_cloud_success())

        result = await inverter.set_forced_discharge(False)

        mock_client.api.control.control_function.assert_awaited_once_with(
            "1234567890", "FUNC_FORCED_DISCHG_EN", False
        )
        assert result is True


class TestChargeDischargePowerOperations:
    """Test charge/discharge power operations."""

    @pytest.mark.asyncio
    async def test_get_charge_discharge_power(self, mock_client: LuxpowerClient) -> None:
        """Test reading charge/discharge power settings."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        # Mock parameters read — impl reads HOLD_AC_CHARGE_POWER_CMD and
        # HOLD_FORCED_CHG_POWER_CMD (register 74)
        mock_response = Mock()
        mock_response.parameters = {
            "HOLD_AC_CHARGE_POWER_CMD": 60,
            "HOLD_FORCED_CHG_POWER_CMD": 80,
        }
        mock_client.api.control.read_parameters = AsyncMock(return_value=mock_response)

        # Get power settings
        power = await inverter.get_charge_discharge_power()

        # Verify API call
        mock_client.api.control.read_parameters.assert_called_once_with("1234567890", 66, 9)

        # Verify returned data
        assert power == {"charge_power_percent": 60, "forced_charge_power_percent": 80}

    @pytest.mark.asyncio
    async def test_set_forced_charge_power(self, mock_client: LuxpowerClient) -> None:
        """Test setting forced charge power limit."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        # Mock write response
        mock_write_response = Mock()
        mock_write_response.success = True
        mock_client.api.control.write_parameters = AsyncMock(return_value=mock_write_response)

        # Set forced charge power (register 74 = HOLD_FORCED_CHG_POWER_CMD)
        result = await inverter.set_forced_charge_power(75)

        # Verify write call
        mock_client.api.control.write_parameters.assert_called_once_with("1234567890", {74: 75})

        assert result is True

    @pytest.mark.asyncio
    async def test_set_forced_charge_power_validation_too_low(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Test forced charge power validation - too low."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        with pytest.raises(ValueError, match="power_100w must be between 0 and 150"):
            await inverter.set_forced_charge_power(-5)

    @pytest.mark.asyncio
    async def test_set_forced_charge_power_validation_too_high(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Test forced charge power validation - too high (>150 = >15kW)."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        with pytest.raises(ValueError, match="power_100w must be between 0 and 150"):
            await inverter.set_forced_charge_power(151)


class TestACChargeScheduleOperations:
    """Test AC charge time schedule operations."""

    @staticmethod
    def _transport_inverter(mock_client: LuxpowerClient) -> tuple[HybridInverter, Mock]:
        """A transport-backed hybrid inverter (LOCAL packed-register write path)."""
        transport = Mock()
        transport.write_parameters = AsyncMock(return_value=True)
        inverter = HybridInverter(
            client=mock_client,
            serial_number="1234567890",
            model="FlexBOSS21",
            transport=transport,
        )
        return inverter, transport

    @pytest.mark.asyncio
    async def test_set_ac_charge_schedule_period_0(self, mock_client: LuxpowerClient) -> None:
        """LOCAL: two packed FC06 register writes; cloud raw-write not used."""
        inverter, transport = self._transport_inverter(mock_client)

        result = await inverter.set_ac_charge_schedule(0, 23, 0, 7, 0)

        # Two individual writes (FC06) — inverter rejects FC16 for schedule regs
        assert transport.write_parameters.await_count == 2
        transport.write_parameters.assert_any_await({68: 23})
        transport.write_parameters.assert_any_await({69: 7})
        assert not mock_client.api.control.write_parameters.called
        assert result is True

    @pytest.mark.asyncio
    async def test_set_ac_charge_schedule_period_1(self, mock_client: LuxpowerClient) -> None:
        """Test setting AC charge schedule period 1."""
        inverter, transport = self._transport_inverter(mock_client)

        result = await inverter.set_ac_charge_schedule(1, 12, 30, 14, 45)

        # Reg 70 = pack_time(12, 30) = 12|(30<<8) = 7692
        # Reg 71 = pack_time(14, 45) = 14|(45<<8) = 11534
        assert transport.write_parameters.await_count == 2
        transport.write_parameters.assert_any_await({70: 7692})
        transport.write_parameters.assert_any_await({71: 11534})
        assert result is True

    @pytest.mark.asyncio
    async def test_set_ac_charge_schedule_period_2(self, mock_client: LuxpowerClient) -> None:
        """Test setting AC charge schedule period 2."""
        inverter, transport = self._transport_inverter(mock_client)

        result = await inverter.set_ac_charge_schedule(2, 0, 0, 6, 0)

        # Reg 72 = pack_time(0, 0) = 0, Reg 73 = pack_time(6, 0) = 6
        assert transport.write_parameters.await_count == 2
        transport.write_parameters.assert_any_await({72: 0})
        transport.write_parameters.assert_any_await({73: 6})
        assert result is True

    @pytest.mark.asyncio
    async def test_set_ac_charge_schedule_cloud_delegates_to_named_setter(
        self, mock_client: LuxpowerClient
    ) -> None:
        """CLOUD (transport-less): delegate to the named cloud setter, not a raw
        register write (mirror of the PR #205 read-side fix)."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        mock_client.api.control._set_schedule = AsyncMock(
            return_value=SuccessResponse(success=True)
        )
        mock_client.api.control.write_parameters = AsyncMock()

        result = await inverter.set_ac_charge_schedule(1, 8, 30, 16, 0)

        mock_client.api.control._set_schedule.assert_awaited_once_with(
            "1234567890", ScheduleType.AC_CHARGE, 1, 8, 30, 16, 0
        )
        assert not mock_client.api.control.write_parameters.called
        assert result is True

    @pytest.mark.asyncio
    async def test_set_ac_charge_schedule_invalid_period(self, mock_client: LuxpowerClient) -> None:
        """Test invalid period raises ValueError."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        with pytest.raises(ValueError, match="period must be 0-2"):
            await inverter.set_ac_charge_schedule(3, 0, 0, 6, 0)

    @pytest.mark.asyncio
    async def test_set_ac_charge_schedule_invalid_hour(self, mock_client: LuxpowerClient) -> None:
        """Test invalid hour raises ValueError via pack_time (LOCAL path)."""
        inverter, _transport = self._transport_inverter(mock_client)

        with pytest.raises(ValueError, match="Hour must be 0-23"):
            await inverter.set_ac_charge_schedule(0, 24, 0, 7, 0)

    @pytest.mark.asyncio
    async def test_get_ac_charge_schedule_local(self, mock_client: LuxpowerClient) -> None:
        """LOCAL mode reads the packed-time registers via the transport."""
        transport = Mock()
        # Transport read_parameters returns {addr: value}; reg 68 = pack_time(23, 0)
        # = 23, reg 69 = pack_time(7, 0) = 7.
        transport.read_parameters = AsyncMock(return_value={68: 23, 69: 7})
        inverter = HybridInverter(
            client=mock_client,
            serial_number="1234567890",
            model="FlexBOSS21",
            transport=transport,
        )

        schedule = await inverter.get_ac_charge_schedule(0)

        transport.read_parameters.assert_awaited_once_with(68, 2)
        assert schedule == {
            "start_hour": 23,
            "start_minute": 0,
            "end_hour": 7,
            "end_minute": 0,
        }

    @pytest.mark.asyncio
    async def test_get_ac_charge_schedule_local_with_minutes(
        self, mock_client: LuxpowerClient
    ) -> None:
        """LOCAL mode unpacks non-zero minutes from the packed-time registers."""
        transport = Mock()
        # pack_time(22, 30) = 22 | (30 << 8) = 7702
        # pack_time(6, 45) = 6 | (45 << 8) = 11526
        transport.read_parameters = AsyncMock(return_value={68: 7702, 69: 11526})
        inverter = HybridInverter(
            client=mock_client,
            serial_number="1234567890",
            model="FlexBOSS21",
            transport=transport,
        )

        schedule = await inverter.get_ac_charge_schedule(0)

        assert schedule == {
            "start_hour": 22,
            "start_minute": 30,
            "end_hour": 6,
            "end_minute": 45,
        }

    @pytest.mark.asyncio
    async def test_get_ac_charge_schedule_cloud(self, mock_client: LuxpowerClient) -> None:
        """CLOUD mode resolves the schedule from named params, not reg_<n> keys.

        Regression: the getter used to read reg_<n> keys, which the cloud
        read_parameters never returns — so every cloud schedule read came back
        00:00-00:00 regardless of the actual configuration.
        """
        control = ControlEndpoints(mock_client)
        control.read_device_parameters_ranges = AsyncMock(
            return_value={
                "HOLD_AC_CHARGE_START_HOUR": 23,
                "HOLD_AC_CHARGE_START_MINUTE": 30,
                "HOLD_AC_CHARGE_END_HOUR": 7,
                "HOLD_AC_CHARGE_END_MINUTE": 15,
            }
        )
        mock_client.api.control = control
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        schedule = await inverter.get_ac_charge_schedule(0)

        assert schedule == {
            "start_hour": 23,
            "start_minute": 30,
            "end_hour": 7,
            "end_minute": 15,
        }

    @pytest.mark.asyncio
    async def test_get_forced_discharge_schedule_cloud(self, mock_client: LuxpowerClient) -> None:
        """CLOUD mode resolves a non-AC-charge schedule from its named params."""
        control = ControlEndpoints(mock_client)
        # Period 1 uses the _1 suffix on the HOLD_FORCED_DISCHARGE prefix.
        control.read_device_parameters_ranges = AsyncMock(
            return_value={
                "HOLD_FORCED_DISCHARGE_START_HOUR_1": 18,
                "HOLD_FORCED_DISCHARGE_START_MINUTE_1": 0,
                "HOLD_FORCED_DISCHARGE_END_HOUR_1": 21,
                "HOLD_FORCED_DISCHARGE_END_MINUTE_1": 45,
            }
        )
        mock_client.api.control = control
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        schedule = await inverter.get_forced_discharge_schedule(1)

        assert schedule == {
            "start_hour": 18,
            "start_minute": 0,
            "end_hour": 21,
            "end_minute": 45,
        }

    @pytest.mark.asyncio
    async def test_get_ac_first_schedule_cloud(self, mock_client: LuxpowerClient) -> None:
        """CLOUD mode resolves the AC First schedule from its named params."""
        control = ControlEndpoints(mock_client)
        control.read_device_parameters_ranges = AsyncMock(
            return_value={
                "HOLD_AC_FIRST_START_HOUR": 9,
                "HOLD_AC_FIRST_START_MINUTE": 5,
                "HOLD_AC_FIRST_END_HOUR": 17,
                "HOLD_AC_FIRST_END_MINUTE": 55,
            }
        )
        mock_client.api.control = control
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        schedule = await inverter.get_ac_first_schedule(0)

        assert schedule == {
            "start_hour": 9,
            "start_minute": 5,
            "end_hour": 17,
            "end_minute": 55,
        }

    @pytest.mark.asyncio
    async def test_get_schedule_cloud_requires_client(self) -> None:
        """CLOUD mode with neither transport nor client raises a clear error."""
        inverter = HybridInverter(client=None, serial_number="1234567890", model="FlexBOSS21")

        with pytest.raises(LuxpowerDeviceError, match="transport or a cloud client"):
            await inverter.get_ac_charge_schedule(0)

    @pytest.mark.asyncio
    async def test_get_ac_charge_schedule_invalid_period(self, mock_client: LuxpowerClient) -> None:
        """Test invalid period on get raises ValueError."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        with pytest.raises(ValueError, match="period must be 0-2"):
            await inverter.get_ac_charge_schedule(3)


class TestACChargeTypeOperations:
    """Test AC charge type (Time / SOC-Volt / Time+SOC-Volt) operations."""

    @pytest.mark.asyncio
    async def test_get_ac_charge_type_time(self, mock_client: LuxpowerClient) -> None:
        """Cloud read delegates to the named BIT_AC_CHARGE_TYPE param."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        mock_client.api.control.get_ac_charge_type = AsyncMock(return_value=0)

        result = await inverter.get_ac_charge_type()

        mock_client.api.control.get_ac_charge_type.assert_awaited_once_with("1234567890")
        assert result == 0

    @pytest.mark.asyncio
    async def test_get_ac_charge_type_soc_volt(self, mock_client: LuxpowerClient) -> None:
        """Cloud read returns the SOC/Volt type value from the API."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        mock_client.api.control.get_ac_charge_type = AsyncMock(return_value=1)

        result = await inverter.get_ac_charge_type()
        assert result == 1

    @pytest.mark.asyncio
    async def test_get_ac_charge_type_time_soc_volt(self, mock_client: LuxpowerClient) -> None:
        """Cloud read returns the Time+SOC/Volt type value from the API."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        mock_client.api.control.get_ac_charge_type = AsyncMock(return_value=2)

        result = await inverter.get_ac_charge_type()
        assert result == 2

    @pytest.mark.asyncio
    async def test_get_ac_charge_type_transport_extracts_field(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Transport read masks bits 1-3 out of the raw reg-120 value."""
        inverter = HybridInverter(
            client=mock_client,
            serial_number="1234567890",
            model="FlexBOSS21",
            transport=Mock(),
        )
        # Bit 0 and bit 4 set, plus SOC/Volt (bit 1) = 0b00010011 = 19
        inverter.read_transport_register = AsyncMock(return_value=19)

        result = await inverter.get_ac_charge_type()

        inverter.read_transport_register.assert_awaited_once_with(120)
        assert result == 1  # Only bits 1-3 extracted

    @pytest.mark.asyncio
    async def test_set_ac_charge_type_time(self, mock_client: LuxpowerClient) -> None:
        """Cloud set delegates to control.set_ac_charge_type (Time)."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        mock_client.api.control.set_ac_charge_type = AsyncMock(return_value=_cloud_success())

        result = await inverter.set_ac_charge_type(0)

        mock_client.api.control.set_ac_charge_type.assert_awaited_once_with("1234567890", 0)
        assert result is True

    @pytest.mark.asyncio
    async def test_set_ac_charge_type_soc_volt(self, mock_client: LuxpowerClient) -> None:
        """Cloud set delegates to control.set_ac_charge_type (SOC/Volt)."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        mock_client.api.control.set_ac_charge_type = AsyncMock(return_value=_cloud_success())

        result = await inverter.set_ac_charge_type(1)

        mock_client.api.control.set_ac_charge_type.assert_awaited_once_with("1234567890", 1)
        assert result is True

    @pytest.mark.asyncio
    async def test_set_ac_charge_type_time_soc_volt(self, mock_client: LuxpowerClient) -> None:
        """Cloud set delegates to control.set_ac_charge_type (Time+SOC/Volt)."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        mock_client.api.control.set_ac_charge_type = AsyncMock(return_value=_cloud_success())

        result = await inverter.set_ac_charge_type(2)

        mock_client.api.control.set_ac_charge_type.assert_awaited_once_with("1234567890", 2)
        assert result is True

    @pytest.mark.asyncio
    async def test_set_ac_charge_type_transport_uses_lock_held_named_rmw(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Transport set routes through the named, lock-held H120 RMW.

        A device-level read + raw write here would release the operation
        lock between the two calls, so a concurrent sibling-field write
        (e.g. BIT_GENERATOR_CHARGE_TYPE) could be silently reverted. The
        named path performs the whole RMW under the transport lock; this
        test pins that routing.
        """
        transport = Mock()
        transport.write_named_parameters = AsyncMock(return_value=True)
        inverter = HybridInverter(
            client=mock_client,
            serial_number="1234567890",
            model="FlexBOSS21",
            transport=transport,
        )
        inverter.read_transport_register = AsyncMock()
        inverter.write_transport_register = AsyncMock()

        result = await inverter.set_ac_charge_type(1)  # SOC/Volt

        transport.write_named_parameters.assert_awaited_once_with({"BIT_AC_CHARGE_TYPE": 1})
        inverter.read_transport_register.assert_not_awaited()
        inverter.write_transport_register.assert_not_awaited()
        assert result is True

    @pytest.mark.asyncio
    async def test_set_ac_charge_type_transport_write_failure_raises(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Transport-mode Modbus write failure raises (control-op convention)."""
        transport = Mock()
        transport.write_named_parameters = AsyncMock(return_value=False)
        inverter = HybridInverter(
            client=mock_client,
            serial_number="1234567890",
            model="FlexBOSS21",
            transport=transport,
        )

        with pytest.raises(LuxpowerDeviceError, match="requires a successful Modbus write"):
            await inverter.set_ac_charge_type(1)

    @pytest.mark.asyncio
    async def test_set_ac_charge_type_invalid_value(self, mock_client: LuxpowerClient) -> None:
        """Test invalid charge type raises ValueError."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        with pytest.raises(ValueError, match="charge_type must be 0, 1, or 2"):
            await inverter.set_ac_charge_type(3)

    @pytest.mark.asyncio
    async def test_set_ac_charge_type_invalid_negative(self, mock_client: LuxpowerClient) -> None:
        """Test negative charge type raises ValueError."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        with pytest.raises(ValueError, match="charge_type must be 0, 1, or 2"):
            await inverter.set_ac_charge_type(-1)


class TestACChargeSocLimitOperations:
    """Test AC charge SOC threshold operations."""

    @pytest.mark.asyncio
    async def test_get_ac_charge_soc_limits(self, mock_client: LuxpowerClient) -> None:
        """Test reading AC charge SOC limits."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        # Start SOC from reg 160, End SOC from reg 67
        mock_start_response = Mock()
        mock_start_response.parameters = {"reg_160": 20}
        mock_end_response = Mock()
        mock_end_response.parameters = {"reg_67": 100}
        mock_client.api.control.read_parameters = AsyncMock(
            side_effect=[mock_start_response, mock_end_response]
        )

        result = await inverter.get_ac_charge_soc_limits()

        assert mock_client.api.control.read_parameters.call_count == 2
        mock_client.api.control.read_parameters.assert_any_call("1234567890", 160, 1)
        mock_client.api.control.read_parameters.assert_any_call("1234567890", 67, 1)
        assert result == {"start_soc": 20, "end_soc": 100}

    @pytest.mark.asyncio
    async def test_get_ac_charge_soc_limits_defaults(self, mock_client: LuxpowerClient) -> None:
        """Test reading AC charge SOC limits returns 0 for missing keys."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        mock_response = Mock()
        mock_response.parameters = {}
        mock_client.api.control.read_parameters = AsyncMock(return_value=mock_response)

        result = await inverter.get_ac_charge_soc_limits()
        assert result == {"start_soc": 0, "end_soc": 0}

    @pytest.mark.asyncio
    async def test_set_ac_charge_soc_limits(self, mock_client: LuxpowerClient) -> None:
        """Test setting AC charge SOC limits (start=reg 160, end=reg 67)."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        mock_write_response = Mock()
        mock_write_response.success = True
        mock_client.api.control.write_parameters = AsyncMock(return_value=mock_write_response)

        result = await inverter.set_ac_charge_soc_limits(start_soc=20, end_soc=100)

        mock_client.api.control.write_parameters.assert_called_once_with(
            "1234567890", {160: 20, 67: 100}
        )
        assert result is True

    @pytest.mark.asyncio
    async def test_set_ac_charge_soc_limits_start_too_high(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Test start_soc > 90 raises ValueError."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        with pytest.raises(ValueError, match="start_soc must be 0-90"):
            await inverter.set_ac_charge_soc_limits(start_soc=91, end_soc=100)

    @pytest.mark.asyncio
    async def test_set_ac_charge_soc_limits_start_negative(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Test start_soc < 0 raises ValueError."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        with pytest.raises(ValueError, match="start_soc must be 0-90"):
            await inverter.set_ac_charge_soc_limits(start_soc=-1, end_soc=100)

    @pytest.mark.asyncio
    async def test_set_ac_charge_soc_limits_end_negative(self, mock_client: LuxpowerClient) -> None:
        """Test end_soc < 0 raises ValueError."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        with pytest.raises(ValueError, match="end_soc must be 0-101"):
            await inverter.set_ac_charge_soc_limits(start_soc=10, end_soc=-1)

    @pytest.mark.asyncio
    async def test_set_ac_charge_soc_limits_end_too_high(self, mock_client: LuxpowerClient) -> None:
        """Test end_soc > 101 raises ValueError (102 is past the cap)."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        with pytest.raises(ValueError, match="end_soc must be 0-101"):
            await inverter.set_ac_charge_soc_limits(start_soc=10, end_soc=102)

    @pytest.mark.asyncio
    async def test_set_ac_charge_soc_limits_end_101_accepted(
        self, mock_client: LuxpowerClient
    ) -> None:
        """end_soc=101 is accepted and writes reg 67 = 101 (GH eg4_web_monitor#158).

        101 = never stop AC charging (cell balancing); only the stop SOC (reg 67)
        is widened, the start SOC stays 0-90.
        """
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        mock_write_response = Mock()
        mock_write_response.success = True
        mock_client.api.control.write_parameters = AsyncMock(return_value=mock_write_response)

        result = await inverter.set_ac_charge_soc_limits(start_soc=20, end_soc=101)

        # reg 67 = HOLD_AC_CHARGE_SOC_LIMIT (end), reg 160 = start
        mock_client.api.control.write_parameters.assert_called_once_with(
            "1234567890", {160: 20, 67: 101}
        )
        assert result is True


class TestACChargeVoltageLimitOperations:
    """Test AC charge voltage threshold operations."""

    @pytest.mark.asyncio
    async def test_get_ac_charge_voltage_limits(self, mock_client: LuxpowerClient) -> None:
        """Test reading AC charge voltage limits."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        # Raw register values: 400 = 40V, 580 = 58V
        mock_response = Mock()
        mock_response.parameters = {"reg_158": 400, "reg_159": 580}
        mock_client.api.control.read_parameters = AsyncMock(return_value=mock_response)

        result = await inverter.get_ac_charge_voltage_limits()

        mock_client.api.control.read_parameters.assert_called_once_with("1234567890", 158, 2)
        assert result == {"start_voltage": 40, "end_voltage": 58}

    @pytest.mark.asyncio
    async def test_get_ac_charge_voltage_limits_defaults(self, mock_client: LuxpowerClient) -> None:
        """Test reading AC charge voltage limits returns 0 for missing keys."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        mock_response = Mock()
        mock_response.parameters = {}
        mock_client.api.control.read_parameters = AsyncMock(return_value=mock_response)

        result = await inverter.get_ac_charge_voltage_limits()
        assert result == {"start_voltage": 0, "end_voltage": 0}

    @pytest.mark.asyncio
    async def test_set_ac_charge_voltage_limits(self, mock_client: LuxpowerClient) -> None:
        """Test setting AC charge voltage limits."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        mock_write_response = Mock()
        mock_write_response.success = True
        mock_client.api.control.write_parameters = AsyncMock(return_value=mock_write_response)

        result = await inverter.set_ac_charge_voltage_limits(start_voltage=40, end_voltage=58)

        # 40 * 10 = 400, 58 * 10 = 580
        mock_client.api.control.write_parameters.assert_called_once_with(
            "1234567890", {158: 400, 159: 580}
        )
        assert result is True

    @pytest.mark.asyncio
    async def test_set_ac_charge_voltage_limits_rejects_fractional(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Test fractional volts are rejected."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        with pytest.raises(ValueError, match="start_voltage must be a whole number"):
            await inverter.set_ac_charge_voltage_limits(start_voltage=40.5, end_voltage=58)

    @pytest.mark.asyncio
    async def test_set_ac_charge_voltage_limits_rejects_fractional_end(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Test fractional end volts are rejected."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        with pytest.raises(ValueError, match="end_voltage must be a whole number"):
            await inverter.set_ac_charge_voltage_limits(start_voltage=40, end_voltage=58.5)

    @pytest.mark.asyncio
    async def test_set_ac_charge_voltage_limits_start_too_low(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Test start_voltage < 39 raises ValueError."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        with pytest.raises(ValueError, match="start_voltage must be 39-52V"):
            await inverter.set_ac_charge_voltage_limits(start_voltage=38, end_voltage=58)

    @pytest.mark.asyncio
    async def test_set_ac_charge_voltage_limits_start_too_high(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Test start_voltage > 52 raises ValueError."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        with pytest.raises(ValueError, match="start_voltage must be 39-52V"):
            await inverter.set_ac_charge_voltage_limits(start_voltage=53, end_voltage=58)

    @pytest.mark.asyncio
    async def test_set_ac_charge_voltage_limits_end_too_low(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Test end_voltage < 48 raises ValueError."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        with pytest.raises(ValueError, match="end_voltage must be 48-59V"):
            await inverter.set_ac_charge_voltage_limits(start_voltage=40, end_voltage=47)

    @pytest.mark.asyncio
    async def test_set_ac_charge_voltage_limits_end_too_high(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Test end_voltage > 59 raises ValueError."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        with pytest.raises(ValueError, match="end_voltage must be 48-59V"):
            await inverter.set_ac_charge_voltage_limits(start_voltage=40, end_voltage=60)


class TestSporadicChargeOperations:
    """Test sporadic charge operations (register 233, bit 12)."""

    @pytest.mark.asyncio
    async def test_get_sporadic_charge_enabled(self, mock_client: LuxpowerClient) -> None:
        """Test reading sporadic charge when enabled (bit 12 set)."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        mock_response = Mock()
        mock_response.parameters = {"reg_233": 4096}  # Bit 12 = 4096
        mock_client.api.control.read_parameters = AsyncMock(return_value=mock_response)

        result = await inverter.get_sporadic_charge()

        mock_client.api.control.read_parameters.assert_called_once_with("1234567890", 233, 1)
        assert result is True

    @pytest.mark.asyncio
    async def test_get_sporadic_charge_disabled(self, mock_client: LuxpowerClient) -> None:
        """Test reading sporadic charge when disabled (bit 12 clear)."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        mock_response = Mock()
        mock_response.parameters = {"reg_233": 0}
        mock_client.api.control.read_parameters = AsyncMock(return_value=mock_response)

        result = await inverter.get_sporadic_charge()

        assert result is False

    @pytest.mark.asyncio
    async def test_set_sporadic_charge_enable_cloud(self, mock_client: LuxpowerClient) -> None:
        """Cloud enable → control_function(FUNC_SPORADIC_CHARGE, True)."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        mock_client.api.control.control_function = AsyncMock(return_value=_cloud_success())

        result = await inverter.set_sporadic_charge(True)

        mock_client.api.control.control_function.assert_awaited_once_with(
            "1234567890", "FUNC_SPORADIC_CHARGE", True
        )
        assert result is True

    @pytest.mark.asyncio
    async def test_set_sporadic_charge_disable_cloud(self, mock_client: LuxpowerClient) -> None:
        """Cloud disable → control_function(FUNC_SPORADIC_CHARGE, False)."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        mock_client.api.control.control_function = AsyncMock(return_value=_cloud_success())

        result = await inverter.set_sporadic_charge(False)

        mock_client.api.control.control_function.assert_awaited_once_with(
            "1234567890", "FUNC_SPORADIC_CHARGE", False
        )
        assert result is True

    @pytest.mark.asyncio
    async def test_set_sporadic_charge_transport_uses_named_write(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Transport delegates bit 12 enable to the lock-held named RMW."""
        transport = Mock()
        transport.write_named_parameters = AsyncMock(return_value=True)
        inverter = HybridInverter(
            client=mock_client,
            serial_number="1234567890",
            model="FlexBOSS21",
            transport=transport,
        )

        result = await inverter.set_sporadic_charge(True)

        transport.write_named_parameters.assert_awaited_once_with({"FUNC_SPORADIC_CHARGE": True})
        assert result is True

    @pytest.mark.asyncio
    async def test_set_sporadic_charge_transport_disable_uses_named_write(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Transport delegates bit 12 disable to the lock-held named RMW."""
        transport = Mock()
        transport.write_named_parameters = AsyncMock(return_value=True)
        inverter = HybridInverter(
            client=mock_client,
            serial_number="1234567890",
            model="FlexBOSS21",
            transport=transport,
        )

        result = await inverter.set_sporadic_charge(False)

        transport.write_named_parameters.assert_awaited_once_with({"FUNC_SPORADIC_CHARGE": False})
        assert result is True


def _cloud_read_response(**parameters: object) -> Mock:
    """Build a mock cloud ParameterReadResponse exposing ``.parameters``."""
    response = Mock()
    response.parameters = dict(parameters)
    return response


def _cloud_success(success: bool = True) -> Mock:
    """Build a mock cloud SuccessResponse exposing ``.success``."""
    response = Mock()
    response.success = success
    return response


class TestModbusOnlyChargeDischargeOperations:
    """Charge/discharge convenience operations over the TRANSPORT (Modbus) path.

    These now go through the dual-path helpers, so the inverter is constructed
    with a transport sentinel to exercise the transport branch.
    """

    def _inverter(self, client: LuxpowerClient) -> HybridInverter:
        return HybridInverter(
            client=client,
            serial_number="1234567890",
            model="FlexBOSS21",
            transport=Mock(),  # non-None → dual-path helpers take the transport branch
        )

    @pytest.mark.asyncio
    async def test_get_off_grid_cutoff_voltage(self, mock_client: LuxpowerClient) -> None:
        inverter = self._inverter(mock_client)
        inverter.read_transport_register = AsyncMock(return_value=415)

        result = await inverter.get_off_grid_cutoff_voltage()

        inverter.read_transport_register.assert_awaited_once_with(100)
        assert result == 41.5

    @pytest.mark.asyncio
    async def test_set_off_grid_cutoff_voltage(self, mock_client: LuxpowerClient) -> None:
        inverter = self._inverter(mock_client)
        inverter.write_transport_register = AsyncMock(return_value=True)

        result = await inverter.set_off_grid_cutoff_voltage(42.0)

        inverter.write_transport_register.assert_awaited_once_with(100, 420)
        assert result is True

    @pytest.mark.asyncio
    async def test_get_charge_last_enabled(self, mock_client: LuxpowerClient) -> None:
        inverter = self._inverter(mock_client)
        transport = inverter._transport
        assert transport is not None
        transport.read_named_parameters = AsyncMock(return_value={"FUNC_CHARGE_LAST": True})

        result = await inverter.get_charge_last()

        transport.read_named_parameters.assert_awaited_once_with(110, 1)
        assert result is True

    @pytest.mark.asyncio
    async def test_set_charge_last_uses_named_write(self, mock_client: LuxpowerClient) -> None:
        inverter = self._inverter(mock_client)
        transport = inverter._transport
        assert transport is not None
        transport.write_named_parameters = AsyncMock(return_value=True)

        result = await inverter.set_charge_last(True)

        transport.write_named_parameters.assert_awaited_once_with({"FUNC_CHARGE_LAST": True})
        assert result is True

    @pytest.mark.asyncio
    async def test_get_battery_charge_control_voltage_mode(
        self, mock_client: LuxpowerClient
    ) -> None:
        inverter = self._inverter(mock_client)
        transport = inverter._transport
        assert transport is not None
        transport.read_named_parameters = AsyncMock(return_value={"FUNC_BAT_CHARGE_CONTROL": True})

        result = await inverter.get_battery_charge_control()

        transport.read_named_parameters.assert_awaited_once_with(179, 1)
        assert result is True

    @pytest.mark.asyncio
    async def test_set_battery_discharge_control_uses_named_write(
        self, mock_client: LuxpowerClient
    ) -> None:
        inverter = self._inverter(mock_client)
        transport = inverter._transport
        assert transport is not None
        transport.write_named_parameters = AsyncMock(return_value=True)

        result = await inverter.set_battery_discharge_control(voltage_mode=True)

        transport.write_named_parameters.assert_awaited_once_with(
            {"FUNC_BAT_DISCHARGE_CONTROL": True}
        )
        assert result is True

    @pytest.mark.asyncio
    async def test_get_charge_current_limit(self, mock_client: LuxpowerClient) -> None:
        inverter = self._inverter(mock_client)
        inverter.read_transport_register = AsyncMock(return_value=249)

        result = await inverter.get_charge_current_limit()

        inverter.read_transport_register.assert_awaited_once_with(101)
        assert result == 249

    @pytest.mark.asyncio
    async def test_set_discharge_current_limit(self, mock_client: LuxpowerClient) -> None:
        inverter = self._inverter(mock_client)
        inverter.write_transport_register = AsyncMock(return_value=True)

        result = await inverter.set_discharge_current_limit(140)

        inverter.write_transport_register.assert_awaited_once_with(102, 140)
        assert result is True

    @pytest.mark.asyncio
    async def test_set_charge_current_limit_rejects_negative(
        self, mock_client: LuxpowerClient
    ) -> None:
        inverter = self._inverter(mock_client)

        with pytest.raises(ValueError, match="current_amps must be non-negative"):
            await inverter.set_charge_current_limit(-1)

    @pytest.mark.asyncio
    async def test_get_system_charge_soc_limit(self, mock_client: LuxpowerClient) -> None:
        inverter = self._inverter(mock_client)
        inverter.read_transport_register = AsyncMock(return_value=98)

        result = await inverter.get_system_charge_soc_limit()

        inverter.read_transport_register.assert_awaited_once_with(227)
        assert result == 98

    @pytest.mark.asyncio
    async def test_set_system_charge_soc_limit_allows_101(
        self, mock_client: LuxpowerClient
    ) -> None:
        inverter = self._inverter(mock_client)
        inverter.write_transport_register = AsyncMock(return_value=True)

        result = await inverter.set_system_charge_soc_limit(101)

        inverter.write_transport_register.assert_awaited_once_with(227, 101)
        assert result is True

    @pytest.mark.asyncio
    async def test_set_system_charge_soc_limit_rejects_out_of_range(
        self, mock_client: LuxpowerClient
    ) -> None:
        inverter = self._inverter(mock_client)

        with pytest.raises(ValueError, match="soc_percent must be 0-101"):
            await inverter.set_system_charge_soc_limit(102)

        with pytest.raises(ValueError, match="soc_percent must be 0-101"):
            await inverter.set_system_charge_soc_limit(-1)

    @pytest.mark.asyncio
    async def test_get_system_charge_volt_limit(self, mock_client: LuxpowerClient) -> None:
        inverter = self._inverter(mock_client)
        inverter.read_transport_register = AsyncMock(return_value=580)

        result = await inverter.get_system_charge_volt_limit()

        inverter.read_transport_register.assert_awaited_once_with(228)
        assert result == 58.0

    @pytest.mark.asyncio
    async def test_set_system_charge_volt_limit_rejects_zero(
        self, mock_client: LuxpowerClient
    ) -> None:
        inverter = self._inverter(mock_client)

        with pytest.raises(ValueError, match="voltage must be positive"):
            await inverter.set_system_charge_volt_limit(0)

    @pytest.mark.asyncio
    async def test_get_on_grid_cutoff_soc(self, mock_client: LuxpowerClient) -> None:
        inverter = self._inverter(mock_client)
        inverter.read_transport_register = AsyncMock(return_value=20)

        result = await inverter.get_on_grid_cutoff_soc()

        inverter.read_transport_register.assert_awaited_once_with(105)
        assert result == 20

    @pytest.mark.asyncio
    async def test_set_off_grid_cutoff_soc(self, mock_client: LuxpowerClient) -> None:
        inverter = self._inverter(mock_client)
        inverter.write_transport_register = AsyncMock(return_value=True)

        result = await inverter.set_off_grid_cutoff_soc(20)

        inverter.write_transport_register.assert_awaited_once_with(125, 20)
        assert result is True

    @pytest.mark.asyncio
    async def test_set_on_grid_cutoff_soc_rejects_out_of_range(
        self, mock_client: LuxpowerClient
    ) -> None:
        inverter = self._inverter(mock_client)
        inverter.write_transport_register = AsyncMock()

        with pytest.raises(ValueError, match="soc_percent must be 0-100"):
            await inverter.set_on_grid_cutoff_soc(-1)

        with pytest.raises(ValueError, match="soc_percent must be 0-100"):
            await inverter.set_on_grid_cutoff_soc(101)

        inverter.write_transport_register.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("soc", [0, 5, 9, 91, 95, 100])
    async def test_set_on_grid_cutoff_soc_forwards_range(
        self, mock_client: LuxpowerClient, soc: int
    ) -> None:
        """Forward client-accepted bounds to register 105; acceptance may differ."""
        inverter = self._inverter(mock_client)
        inverter.write_transport_register = AsyncMock(return_value=True)

        assert await inverter.set_on_grid_cutoff_soc(soc) is True

        inverter.write_transport_register.assert_awaited_once_with(105, soc)

    @pytest.mark.asyncio
    async def test_get_on_grid_cutoff_voltage(self, mock_client: LuxpowerClient) -> None:
        inverter = self._inverter(mock_client)
        inverter.read_transport_register = AsyncMock(return_value=400)

        result = await inverter.get_on_grid_cutoff_voltage()

        inverter.read_transport_register.assert_awaited_once_with(169)
        assert result == 40.0

    @pytest.mark.asyncio
    async def test_set_on_grid_cutoff_voltage(self, mock_client: LuxpowerClient) -> None:
        inverter = self._inverter(mock_client)
        inverter.write_transport_register = AsyncMock(return_value=True)

        result = await inverter.set_on_grid_cutoff_voltage(42.0)

        inverter.write_transport_register.assert_awaited_once_with(169, 420)
        assert result is True

    @pytest.mark.asyncio
    async def test_get_start_discharge_power(self, mock_client: LuxpowerClient) -> None:
        inverter = self._inverter(mock_client)
        inverter.read_transport_register = AsyncMock(return_value=100)

        result = await inverter.get_start_discharge_power()

        inverter.read_transport_register.assert_awaited_once_with(116)
        assert result == 100

    @pytest.mark.asyncio
    async def test_set_start_discharge_power_rejects_negative(
        self, mock_client: LuxpowerClient
    ) -> None:
        inverter = self._inverter(mock_client)

        with pytest.raises(ValueError, match="watts must be non-negative"):
            await inverter.set_start_discharge_power(-1)

    @pytest.mark.asyncio
    async def test_no_transport_no_client_raises(self, mock_client: LuxpowerClient) -> None:
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        inverter._transport = None
        inverter._client = None  # type: ignore[assignment]

        with pytest.raises(LuxpowerDeviceError, match="requires a transport or a cloud client"):
            await inverter.get_off_grid_cutoff_voltage()
        with pytest.raises(LuxpowerDeviceError, match="requires a transport or a cloud client"):
            await inverter.set_off_grid_cutoff_voltage(42.0)


class TestCloudChargeDischargeOperations:
    """Charge/discharge convenience operations over the CLOUD (HTTP) path.

    With no transport, the dual-path helpers route through the control endpoint:
    value reads via ``read_parameters``, value writes via ``write_parameters``
    (raw register dict), and bit writes via the atomic ``control_function`` API.
    """

    def _inverter(self, mock_client: LuxpowerClient) -> HybridInverter:
        # No transport → cloud branch. mock_client.api.control is a Mock.
        return HybridInverter(client=mock_client, serial_number="1234567890", model="FlexBOSS21")

    @pytest.mark.asyncio
    async def test_cloud_get_off_grid_cutoff_voltage(self, mock_client: LuxpowerClient) -> None:
        inverter = self._inverter(mock_client)
        # Cloud returns the already-scaled value in volts (DIV_10 register 100).
        mock_client.api.control.read_parameters = AsyncMock(
            return_value=_cloud_read_response(HOLD_LEAD_ACID_DISCHARGE_CUT_OFF_VOLT=41.5)
        )

        result = await inverter.get_off_grid_cutoff_voltage()

        mock_client.api.control.read_parameters.assert_awaited_once_with("1234567890", 100, 1)
        assert result == 41.5

    @pytest.mark.asyncio
    async def test_cloud_set_off_grid_cutoff_voltage_writes_raw_register(
        self, mock_client: LuxpowerClient
    ) -> None:
        inverter = self._inverter(mock_client)
        mock_client.api.control.write_parameters = AsyncMock(return_value=_cloud_success())

        result = await inverter.set_off_grid_cutoff_voltage(42.0)

        mock_client.api.control.write_parameters.assert_awaited_once_with("1234567890", {100: 420})
        assert result is True

    @pytest.mark.asyncio
    async def test_cloud_get_battery_charge_control(self, mock_client: LuxpowerClient) -> None:
        inverter = self._inverter(mock_client)
        mock_client.api.control.read_parameters = AsyncMock(
            return_value=_cloud_read_response(FUNC_BAT_CHARGE_CONTROL=True)
        )

        result = await inverter.get_battery_charge_control()

        mock_client.api.control.read_parameters.assert_awaited_once_with("1234567890", 179, 1)
        assert result is True

    @pytest.mark.asyncio
    async def test_cloud_set_battery_charge_control_uses_function_control(
        self, mock_client: LuxpowerClient
    ) -> None:
        inverter = self._inverter(mock_client)
        mock_client.api.control.control_function = AsyncMock(return_value=_cloud_success())

        result = await inverter.set_battery_charge_control(voltage_mode=True)

        # Atomic server-side bit update preserves the other reg-179 bits.
        mock_client.api.control.control_function.assert_awaited_once_with(
            "1234567890", "FUNC_BAT_CHARGE_CONTROL", True
        )
        assert result is True

    @pytest.mark.asyncio
    async def test_cloud_set_battery_discharge_control_uses_function_control(
        self, mock_client: LuxpowerClient
    ) -> None:
        inverter = self._inverter(mock_client)
        mock_client.api.control.control_function = AsyncMock(return_value=_cloud_success())

        result = await inverter.set_battery_discharge_control(voltage_mode=False)

        mock_client.api.control.control_function.assert_awaited_once_with(
            "1234567890", "FUNC_BAT_DISCHARGE_CONTROL", False
        )
        assert result is True

    @pytest.mark.asyncio
    async def test_cloud_get_system_charge_volt_limit(self, mock_client: LuxpowerClient) -> None:
        inverter = self._inverter(mock_client)
        # Cloud returns the already-scaled value in volts (DIV_10 register 228).
        mock_client.api.control.read_parameters = AsyncMock(
            return_value=_cloud_read_response(HOLD_SYSTEM_CHARGE_VOLT_LIMIT=58.0)
        )

        result = await inverter.get_system_charge_volt_limit()

        mock_client.api.control.read_parameters.assert_awaited_once_with("1234567890", 228, 1)
        assert result == 58.0

    @pytest.mark.asyncio
    async def test_cloud_get_volt_limit_float_string(self, mock_client: LuxpowerClient) -> None:
        # Cloud may return a fractional value as a string ("59.5"); must not crash
        # and must round-trip through the raw reconstruction back to 59.5 V.
        inverter = self._inverter(mock_client)
        mock_client.api.control.read_parameters = AsyncMock(
            return_value=_cloud_read_response(HOLD_SYSTEM_CHARGE_VOLT_LIMIT="59.5")
        )

        result = await inverter.get_system_charge_volt_limit()

        assert result == 59.5

    @pytest.mark.asyncio
    async def test_cloud_get_off_grid_cutoff_soc_unscaled(
        self, mock_client: LuxpowerClient
    ) -> None:
        # Unscaled register (SOC %, scale NONE): cloud value passes through as-is.
        inverter = self._inverter(mock_client)
        mock_client.api.control.read_parameters = AsyncMock(
            return_value=_cloud_read_response(HOLD_SOC_LOW_LIMIT_EPS_DISCHG=20)
        )

        result = await inverter.get_off_grid_cutoff_soc()

        assert result == 20


class TestBatteryControlModeHelpers:
    """Friendly BatteryControlMode wrappers + derive-from-active-mode accessors."""

    def _inverter(self, mock_client: LuxpowerClient) -> HybridInverter:
        return HybridInverter(
            client=mock_client,
            serial_number="1234567890",
            model="FlexBOSS21",
            transport=Mock(),
        )

    @pytest.mark.asyncio
    async def test_get_charge_control_mode_soc(self, mock_client: LuxpowerClient) -> None:
        inverter = self._inverter(mock_client)
        transport = inverter._transport
        assert transport is not None
        transport.read_named_parameters = AsyncMock(return_value={"FUNC_BAT_CHARGE_CONTROL": False})

        assert await inverter.get_battery_charge_control_mode() is BatteryControlMode.SOC

    @pytest.mark.asyncio
    async def test_get_charge_control_mode_voltage(self, mock_client: LuxpowerClient) -> None:
        inverter = self._inverter(mock_client)
        transport = inverter._transport
        assert transport is not None
        transport.read_named_parameters = AsyncMock(return_value={"FUNC_BAT_CHARGE_CONTROL": True})

        assert await inverter.get_battery_charge_control_mode() is BatteryControlMode.VOLTAGE

    @pytest.mark.asyncio
    async def test_set_discharge_control_mode_voltage(self, mock_client: LuxpowerClient) -> None:
        inverter = self._inverter(mock_client)
        transport = inverter._transport
        assert transport is not None
        transport.write_named_parameters = AsyncMock(return_value=True)

        result = await inverter.set_battery_discharge_control_mode(BatteryControlMode.VOLTAGE)

        transport.write_named_parameters.assert_awaited_once_with(
            {"FUNC_BAT_DISCHARGE_CONTROL": True}
        )
        assert result is True

    @pytest.mark.asyncio
    async def test_active_charge_limit_voltage_mode(self, mock_client: LuxpowerClient) -> None:
        inverter = self._inverter(mock_client)
        transport = inverter._transport
        assert transport is not None
        transport.read_named_parameters = AsyncMock(return_value={"FUNC_BAT_CHARGE_CONTROL": True})
        inverter.read_transport_register = AsyncMock(return_value=580)

        result = await inverter.get_active_charge_limit()

        assert result == {"mode": BatteryControlMode.VOLTAGE, "value": 58.0, "unit": "V"}

    @pytest.mark.asyncio
    async def test_active_discharge_cutoff_soc_mode_on_grid(
        self, mock_client: LuxpowerClient
    ) -> None:
        inverter = self._inverter(mock_client)
        transport = inverter._transport
        assert transport is not None
        transport.read_named_parameters = AsyncMock(
            return_value={"FUNC_BAT_DISCHARGE_CONTROL": False}
        )
        inverter.read_transport_register = AsyncMock(return_value=20)

        result = await inverter.get_active_discharge_cutoff()

        assert result == {"mode": BatteryControlMode.SOC, "value": 20, "unit": "%"}


class TestForcedDischargeOperations:
    """Forced discharge power/SOC controls (regs 82/83, GH #207 / PR #249)."""

    @pytest.mark.asyncio
    async def test_set_forced_discharge_power(self, mock_client: LuxpowerClient) -> None:
        """Setter writes HOLD_FORCED_DISCHG_POWER_CMD as a kW string.

        Fractional kW is real hardware behavior: PR #249 verified panel
        entry 2.5 kW reads back raw 25 (100W units, the reg-74 encoding).
        """
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        inverter._parameters_cache_time = datetime.now()

        mock_write_response = Mock()
        mock_write_response.success = True
        mock_client.api.control.write_parameter = AsyncMock(return_value=mock_write_response)

        result = await inverter.set_forced_discharge_power(2.5)

        mock_client.api.control.write_parameter.assert_called_once_with(
            "1234567890", "HOLD_FORCED_DISCHG_POWER_CMD", "2.5"
        )
        assert result is True
        # Successful write invalidates the parameter cache
        assert inverter._parameters_cache_time is None

    @pytest.mark.asyncio
    async def test_set_forced_discharge_power_out_of_range(
        self, mock_client: LuxpowerClient
    ) -> None:
        """kW outside 0.0-25.5 raises ValueError (both directions)."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        with pytest.raises(ValueError, match="between 0.0 and 25.5"):
            await inverter.set_forced_discharge_power(25.6)
        with pytest.raises(ValueError, match="between 0.0 and 25.5"):
            await inverter.set_forced_discharge_power(-0.1)

    @pytest.mark.asyncio
    async def test_set_forced_discharge_power_failure_keeps_cache(
        self, mock_client: LuxpowerClient
    ) -> None:
        """A failed write returns False and does NOT invalidate the cache."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        stamp = datetime.now()
        inverter._parameters_cache_time = stamp

        mock_write_response = Mock()
        mock_write_response.success = False
        mock_client.api.control.write_parameter = AsyncMock(return_value=mock_write_response)

        assert await inverter.set_forced_discharge_power(4.0) is False
        assert inverter._parameters_cache_time == stamp

    @pytest.mark.asyncio
    async def test_set_forced_discharge_soc_limit(self, mock_client: LuxpowerClient) -> None:
        """Setter writes HOLD_FORCED_DISCHG_SOC_LIMIT as percent string."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        mock_write_response = Mock()
        mock_write_response.success = True
        mock_client.api.control.write_parameter = AsyncMock(return_value=mock_write_response)

        result = await inverter.set_forced_discharge_soc_limit(20)

        mock_client.api.control.write_parameter.assert_called_once_with(
            "1234567890", "HOLD_FORCED_DISCHG_SOC_LIMIT", "20"
        )
        assert result is True

    @pytest.mark.asyncio
    async def test_set_forced_discharge_soc_limit_out_of_range(
        self, mock_client: LuxpowerClient
    ) -> None:
        """SOC outside 0-100 raises ValueError."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        with pytest.raises(ValueError, match="between 0 and 100"):
            await inverter.set_forced_discharge_soc_limit(101)

    def test_properties_none_before_parameter_load(self, mock_client: LuxpowerClient) -> None:
        """Both getters return None until parameters are loaded."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        assert inverter.parameters is None
        assert inverter.forced_discharge_power is None
        assert inverter.forced_discharge_soc_limit is None

    def test_properties_read_cached_parameters(self, mock_client: LuxpowerClient) -> None:
        """Power getter returns cloud kW as float; SOC getter validates 0-100."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        inverter.parameters = {
            "HOLD_FORCED_DISCHG_POWER_CMD": 2.5,
            "HOLD_FORCED_DISCHG_SOC_LIMIT": 20,
        }

        assert inverter.forced_discharge_power == 2.5
        assert inverter.forced_discharge_soc_limit == 20

    def test_properties_reject_garbage_cache_values(self, mock_client: LuxpowerClient) -> None:
        """Unparseable power and out-of-range SOC read as None, not numbers."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        inverter.parameters = {
            "HOLD_FORCED_DISCHG_POWER_CMD": "garbage",
            "HOLD_FORCED_DISCHG_SOC_LIMIT": 250,
        }

        assert inverter.forced_discharge_power is None
        assert inverter.forced_discharge_soc_limit is None

    def test_register_map_carries_forced_discharge_params(self) -> None:
        """REGISTER_TO_PARAM_KEYS resolves regs 82/83 to the canonical names
        so transport read_named_parameters() populates the param cache."""
        from pylxpweb.constants import REGISTER_TO_PARAM_KEYS

        assert REGISTER_TO_PARAM_KEYS[82] == ["HOLD_FORCED_DISCHG_POWER_CMD"]
        assert REGISTER_TO_PARAM_KEYS[83] == ["HOLD_FORCED_DISCHG_SOC_LIMIT"]

    def test_register_map_names_full_64_to_83_window(self) -> None:
        """Every register in the 64-83 block resolves to an API name that
        matches the canonical holding table — no raw numeric keys can leak
        into parameter caches and no single-value name can drift from
        canonical (codex r1 LOW: leakage; r2 LOW: per-register pinning)."""
        from pylxpweb.constants import REGISTER_TO_PARAM_KEYS
        from pylxpweb.registers.inverter_holding import BY_ADDRESS

        for reg in range(64, 84):
            assert reg in REGISTER_TO_PARAM_KEYS, f"unnamed register {reg}"
            names = REGISTER_TO_PARAM_KEYS[reg]
            if len(names) != 1:
                continue  # bitfield registers are pinned elsewhere
            canonical = BY_ADDRESS.get(reg)
            if not canonical:
                continue  # no canonical definition to compare against
            assert names[0] == canonical[0].api_param_key, (
                f"reg {reg}: map name {names[0]!r} != canonical {canonical[0].api_param_key!r}"
            )


class TestGridSellBackOperations:
    """Grid Sell Back / Export PV Only controls (reg 21 bit 15, reg 103,
    reg-179-family FUNC_PV_SELL_TO_GRID_EN — GH eg4_web_monitor#135)."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("inverter_method", "control_method"),
        [
            ("enable_feed_in_grid", "enable_feed_in_grid"),
            ("disable_feed_in_grid", "disable_feed_in_grid"),
            # Fast Zero Export (GH eg4_web_monitor#274, reg 110 bit 1)
            ("enable_fast_zero_export", "enable_fast_zero_export"),
            ("disable_fast_zero_export", "disable_fast_zero_export"),
        ],
    )
    async def test_toggle_delegates_to_control_endpoint(
        self, mock_client: LuxpowerClient, inverter_method: str, control_method: str
    ) -> None:
        """Device-level toggles delegate to the control endpoint by serial.

        Export PV Only is no longer in this list: HybridInverter overrides
        it with the reg-179 bit-3 dual-path (see TestPVSellToGridDualPath).
        """
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        mock_response = Mock()
        mock_response.success = True
        setattr(mock_client.api.control, control_method, AsyncMock(return_value=mock_response))

        assert await getattr(inverter, inverter_method)() is True
        getattr(mock_client.api.control, control_method).assert_called_once_with("1234567890")

    @pytest.mark.asyncio
    async def test_status_delegates_to_control_endpoint(self, mock_client: LuxpowerClient) -> None:
        """Device-level status getters delegate to the control endpoint."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        mock_client.api.control.get_feed_in_grid_status = AsyncMock(return_value=True)

        assert await inverter.get_feed_in_grid_status() is True
        mock_client.api.control.get_feed_in_grid_status.assert_called_once_with("1234567890")

    @pytest.mark.asyncio
    async def test_set_feed_in_grid_power_percent(self, mock_client: LuxpowerClient) -> None:
        """Setter writes HOLD_FEED_IN_GRID_POWER_PERCENT as a percent string."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        inverter._parameters_cache_time = datetime.now()

        mock_write_response = Mock()
        mock_write_response.success = True
        mock_client.api.control.write_parameter = AsyncMock(return_value=mock_write_response)

        result = await inverter.set_feed_in_grid_power_percent(50)

        mock_client.api.control.write_parameter.assert_called_once_with(
            "1234567890", "HOLD_FEED_IN_GRID_POWER_PERCENT", "50"
        )
        assert result is True
        # Successful write invalidates the parameter cache
        assert inverter._parameters_cache_time is None

    @pytest.mark.asyncio
    async def test_set_feed_in_grid_power_percent_out_of_range(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Percent outside 0-100 raises ValueError (both directions)."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        with pytest.raises(ValueError, match="between 0 and 100"):
            await inverter.set_feed_in_grid_power_percent(101)
        with pytest.raises(ValueError, match="between 0 and 100"):
            await inverter.set_feed_in_grid_power_percent(-1)

    @pytest.mark.asyncio
    async def test_set_feed_in_grid_power_percent_failure_keeps_cache(
        self, mock_client: LuxpowerClient
    ) -> None:
        """A failed write returns False and does NOT invalidate the cache."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        stamp = datetime.now()
        inverter._parameters_cache_time = stamp

        mock_write_response = Mock()
        mock_write_response.success = False
        mock_client.api.control.write_parameter = AsyncMock(return_value=mock_write_response)

        assert await inverter.set_feed_in_grid_power_percent(40) is False
        assert inverter._parameters_cache_time == stamp

    def test_property_none_before_parameter_load(self, mock_client: LuxpowerClient) -> None:
        """Percent getter returns None until parameters are loaded."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        assert inverter.parameters is None
        assert inverter.feed_in_grid_power_percent is None

    def test_property_reads_cached_parameters(self, mock_client: LuxpowerClient) -> None:
        """Percent getter returns the cached value (whole percent both paths)."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        inverter.parameters = {"HOLD_FEED_IN_GRID_POWER_PERCENT": "16"}

        assert inverter.feed_in_grid_power_percent == 16

    def test_property_rejects_garbage_cache_values(self, mock_client: LuxpowerClient) -> None:
        """Unparseable or out-of-range percent reads as None, not a number."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        inverter.parameters = {"HOLD_FEED_IN_GRID_POWER_PERCENT": "garbage"}
        assert inverter.feed_in_grid_power_percent is None

        inverter.parameters = {"HOLD_FEED_IN_GRID_POWER_PERCENT": 250}
        assert inverter.feed_in_grid_power_percent is None

    def test_register_map_carries_feed_in_grid_power_percent(self) -> None:
        """REGISTER_TO_PARAM_KEYS resolves reg 103 to the cloud-pinned name
        (single-register named reads, 18kPV + FlexBOSS21, 2026-06-12) and it
        agrees with the canonical holding table."""
        from pylxpweb.constants import REGISTER_TO_PARAM_KEYS
        from pylxpweb.registers.inverter_holding import BY_ADDRESS

        assert REGISTER_TO_PARAM_KEYS[103] == ["HOLD_FEED_IN_GRID_POWER_PERCENT"]
        canonical = BY_ADDRESS[103]
        assert canonical[0].api_param_key == "HOLD_FEED_IN_GRID_POWER_PERCENT"
        # kW pin (GH eg4_web_monitor#274): raw 100 W units like regs
        # 66/74/82 — live probe raw 160 == cloud named read "16" == the web
        # UIs' 16 kW; NOT the 0-100 percent the PDF and the key name claim.
        assert canonical[0].min_value == 0
        assert canonical[0].max_value == 25500
        assert canonical[0].unit == "W"

    @pytest.mark.asyncio
    async def test_fast_zero_export_status_delegates(self, mock_client: LuxpowerClient) -> None:
        """Fast Zero Export status delegates to the control endpoint."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        mock_client.api.control.get_fast_zero_export_status = AsyncMock(return_value=True)

        assert await inverter.get_fast_zero_export_status() is True
        mock_client.api.control.get_fast_zero_export_status.assert_called_once_with("1234567890")

    @pytest.mark.asyncio
    async def test_set_feed_in_grid_power_kw(self, mock_client: LuxpowerClient) -> None:
        """kW setter writes HOLD_FEED_IN_GRID_POWER_PERCENT as a kW string.

        The cloud takes kW floats for this register (server scales to the
        raw 100 W units) — the GH eg4_web_monitor#274 LXP-LB shows 12.1 kW.
        """
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        inverter._parameters_cache_time = datetime.now()

        mock_write_response = Mock()
        mock_write_response.success = True
        mock_client.api.control.write_parameter = AsyncMock(return_value=mock_write_response)

        result = await inverter.set_feed_in_grid_power_kw(12.1)

        mock_client.api.control.write_parameter.assert_called_once_with(
            "1234567890", "HOLD_FEED_IN_GRID_POWER_PERCENT", "12.1"
        )
        assert result is True
        assert inverter._parameters_cache_time is None

    @pytest.mark.asyncio
    async def test_set_feed_in_grid_power_kw_whole_kw_string(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Whole kilowatts serialize without a trailing .0 (cloud form value)."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        mock_write_response = Mock()
        mock_write_response.success = True
        mock_client.api.control.write_parameter = AsyncMock(return_value=mock_write_response)

        assert await inverter.set_feed_in_grid_power_kw(16.0) is True
        mock_client.api.control.write_parameter.assert_called_once_with(
            "1234567890", "HOLD_FEED_IN_GRID_POWER_PERCENT", "16"
        )

    @pytest.mark.asyncio
    async def test_set_feed_in_grid_power_kw_out_of_range(
        self, mock_client: LuxpowerClient
    ) -> None:
        """kW outside 0-25.5 raises ValueError (both directions)."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        with pytest.raises(ValueError, match="between 0.0 and 25.5"):
            await inverter.set_feed_in_grid_power_kw(25.6)
        with pytest.raises(ValueError, match="between 0.0 and 25.5"):
            await inverter.set_feed_in_grid_power_kw(-0.1)

    @pytest.mark.asyncio
    async def test_set_feed_in_grid_power_kw_failure_keeps_cache(
        self, mock_client: LuxpowerClient
    ) -> None:
        """A failed kW write returns False and does NOT invalidate the cache."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        stamp = datetime.now()
        inverter._parameters_cache_time = stamp

        mock_write_response = Mock()
        mock_write_response.success = False
        mock_client.api.control.write_parameter = AsyncMock(return_value=mock_write_response)

        assert await inverter.set_feed_in_grid_power_kw(4.0) is False
        assert inverter._parameters_cache_time == stamp

    def test_feed_in_grid_power_kw_property(self, mock_client: LuxpowerClient) -> None:
        """kW getter mirrors forced_discharge_power: float of the cached
        value (cloud kW float; local transports surface raw 100 W units —
        callers scale by 0.1, same caveat as forced_discharge_power)."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        assert inverter.parameters is None
        assert inverter.feed_in_grid_power_kw is None

        inverter.parameters = {"HOLD_FEED_IN_GRID_POWER_PERCENT": "12.1"}
        assert inverter.feed_in_grid_power_kw == 12.1

        inverter.parameters = {"HOLD_FEED_IN_GRID_POWER_PERCENT": "16"}
        assert inverter.feed_in_grid_power_kw == 16.0

        inverter.parameters = {"HOLD_FEED_IN_GRID_POWER_PERCENT": "garbage"}
        assert inverter.feed_in_grid_power_kw is None

        inverter.parameters = {}
        assert inverter.feed_in_grid_power_kw is None

    def test_run_without_grid_is_reg110_bit1_in_both_tables(self) -> None:
        """FUNC_RUN_WITHOUT_GRID (Fast Zero Export, GH eg4_web_monitor#274)
        sits at register 110 bit 1 in the base AND SNA tables, matching the
        LXP protocol PDF's FunctionEn1.ubFastZeroExport."""
        from pylxpweb.constants.registers import (
            OFFGRID_REGISTER_110_PARAM_KEYS,
            REGISTER_TO_PARAM_KEYS,
        )

        assert REGISTER_TO_PARAM_KEYS[110][1] == "FUNC_RUN_WITHOUT_GRID"
        assert OFFGRID_REGISTER_110_PARAM_KEYS[1] == "FUNC_RUN_WITHOUT_GRID"

    def test_pv_sell_to_grid_bit_pinned_at_bit3(self) -> None:
        """FUNC_PV_SELL_TO_GRID_EN is register 179 bit 3.

        Pinned 2026-06-12 ~16:05-16:07 PT via authorized live cloud toggles
        with raw verification (remoteRead (179,1) valueFrame, base64 LE
        uint16) on BOTH 12K-hybrid models: FlexBOSS21 52842P0581 and 18kPV
        4512670118 each toggled raw 0x104c <-> 0x1044 (XOR 0x0008 = single
        bit 3) in lockstep with the named param; restores verified by
        re-read.  The list index in REGISTER_TO_PARAM_KEYS IS the bit
        position, and the FUNC_EXT_BIT constant must agree.
        """
        from pylxpweb.constants import (
            FUNC_EXT_BIT_PV_SELL_TO_GRID,
            FUNC_EXT_REGISTER,
            REGISTER_TO_PARAM_KEYS,
        )

        assert FUNC_EXT_REGISTER == 179
        assert FUNC_EXT_BIT_PV_SELL_TO_GRID == 3
        assert (
            REGISTER_TO_PARAM_KEYS[179].index("FUNC_PV_SELL_TO_GRID_EN")
            == FUNC_EXT_BIT_PV_SELL_TO_GRID
        )

    def test_pv_sell_to_grid_canonical_table_agrees_on_bit3(self) -> None:
        """The canonical holding table's bit-3 entry (spec name
        FUNC_BAT_WAKEUP_EN, "Battery wakeup / PV sell first enable") sits at
        the same (address, bit) the live pin established for the cloud name
        — the two tables must never drift apart on this bit."""
        from pylxpweb.registers.inverter_holding import BY_API_KEY

        canonical = BY_API_KEY["FUNC_BAT_WAKEUP_EN"]
        assert canonical.address == 179
        assert canonical.bit_position == 3


class TestPVSellToGridDualPath:
    """Export PV Only (FUNC_PV_SELL_TO_GRID_EN) — reg 179 bit 3 dual-path.

    Bit pinned 2026-06-12 ~16:05-16:07 PT via authorized live cloud toggles
    raw-verified on BOTH 12K-hybrid models — FlexBOSS21 52842P0581 and
    18kPV 4512670118 each toggled reg-179 raw 0x104c <-> 0x1044 (XOR 0x0008
    = single bit 3), restores verified by re-read.  The transport tests
    below use those exact live frames as vectors.
    """

    def _transport_inverter(self, client: LuxpowerClient) -> HybridInverter:
        return HybridInverter(
            client=client,
            serial_number="52842P0581",
            model="FlexBOSS21",
            transport=Mock(),  # non-None → dual-path helpers take the transport branch
        )

    @pytest.mark.asyncio
    async def test_cloud_value_write_invalidates_parameter_cache(
        self, mock_client: LuxpowerClient
    ) -> None:
        """A pure-CLOUD VALUE-register write must invalidate too, not just bits.

        The bit and value branches invalidate through different helpers
        (``_set_modbus_register_bit`` vs ``_write_modbus_register``), so the
        value path needs its own pin — nine Hybrid setters route through it.
        """
        inverter = HybridInverter(
            client=mock_client,
            serial_number="52842P0581",
            model="FlexBOSS21",
        )
        mock_client.api.control.write_parameters = AsyncMock(return_value=_cloud_success())
        inverter._parameters_cache_time = datetime.now()

        assert await inverter.set_system_charge_soc_limit(80) is True

        assert inverter._parameters_cache_time is None

    @pytest.mark.asyncio
    async def test_cloud_value_write_rejection_keeps_parameter_cache(
        self, mock_client: LuxpowerClient
    ) -> None:
        """A rejected cloud value write changed nothing, so the cache stands."""
        inverter = HybridInverter(
            client=mock_client,
            serial_number="52842P0581",
            model="FlexBOSS21",
        )
        mock_client.api.control.write_parameters = AsyncMock(
            return_value=SuccessResponse(success=False)
        )
        cache_time = datetime.now()
        inverter._parameters_cache_time = cache_time

        assert await inverter.set_system_charge_soc_limit(80) is False

        assert inverter._parameters_cache_time is cache_time

    @pytest.mark.asyncio
    async def test_cloud_write_invalidates_parameter_cache(
        self, mock_client: LuxpowerClient
    ) -> None:
        """A pure-CLOUD bit write must not leave the old bit cached as fresh."""
        inverter = HybridInverter(
            client=mock_client,
            serial_number="52842P0581",
            model="FlexBOSS21",
        )
        mock_client.api.control.control_function = AsyncMock(return_value=_cloud_success())
        inverter._parameters_cache_time = datetime.now()

        assert await inverter.enable_pv_sell_to_grid() is True

        mock_client.api.control.control_function.assert_awaited_once_with(
            "52842P0581", "FUNC_PV_SELL_TO_GRID_EN", True
        )
        assert inverter._parameters_cache_time is None

    @pytest.mark.asyncio
    async def test_cloud_rejection_keeps_parameter_cache(self, mock_client: LuxpowerClient) -> None:
        """A rejected cloud write leaves the cache stamped — nothing changed."""
        inverter = HybridInverter(
            client=mock_client,
            serial_number="52842P0581",
            model="FlexBOSS21",
        )
        mock_client.api.control.control_function = AsyncMock(
            return_value=SuccessResponse(success=False)
        )
        cache_time = datetime.now()
        inverter._parameters_cache_time = cache_time

        assert await inverter.enable_pv_sell_to_grid() is False

        assert inverter._parameters_cache_time is cache_time

    @pytest.mark.asyncio
    async def test_transport_enable_uses_named_write(self, mock_client: LuxpowerClient) -> None:
        """Enable stays transport-first and uses the named atomic RMW."""
        inverter = self._transport_inverter(mock_client)
        transport = inverter._transport
        assert transport is not None
        transport.write_named_parameters = AsyncMock(return_value=True)

        assert await inverter.enable_pv_sell_to_grid() is True

        transport.write_named_parameters.assert_awaited_once_with({"FUNC_PV_SELL_TO_GRID_EN": True})

    @pytest.mark.asyncio
    async def test_client_and_transport_keep_transport_first_override(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Hybrid PV sell-to-grid ignores cloud when both routes exist."""
        inverter = self._transport_inverter(mock_client)
        transport = inverter._transport
        assert transport is not None
        transport.write_named_parameters = AsyncMock(return_value=True)
        mock_client.api.control.enable_pv_sell_to_grid = AsyncMock(return_value=_cloud_success())

        assert await inverter.enable_pv_sell_to_grid() is True

        transport.write_named_parameters.assert_awaited_once_with({"FUNC_PV_SELL_TO_GRID_EN": True})
        mock_client.api.control.enable_pv_sell_to_grid.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_transport_disable_uses_named_write(self, mock_client: LuxpowerClient) -> None:
        """Disable stays transport-first and uses the named atomic RMW."""
        inverter = self._transport_inverter(mock_client)
        transport = inverter._transport
        assert transport is not None
        transport.write_named_parameters = AsyncMock(return_value=True)

        assert await inverter.disable_pv_sell_to_grid() is True

        transport.write_named_parameters.assert_awaited_once_with(
            {"FUNC_PV_SELL_TO_GRID_EN": False}
        )

    @pytest.mark.asyncio
    async def test_transport_status_reads_bit3(self, mock_client: LuxpowerClient) -> None:
        """Status over Modbus reads bit 3 of register 179."""
        inverter = self._transport_inverter(mock_client)
        transport = inverter._transport
        assert transport is not None

        transport.read_named_parameters = AsyncMock(return_value={"FUNC_PV_SELL_TO_GRID_EN": True})
        assert await inverter.get_pv_sell_to_grid_status() is True

        transport.read_named_parameters = AsyncMock(return_value={"FUNC_PV_SELL_TO_GRID_EN": False})
        assert await inverter.get_pv_sell_to_grid_status() is False

    @pytest.mark.asyncio
    async def test_cloud_enable_uses_function_control(self, mock_client: LuxpowerClient) -> None:
        """Without a transport, enable routes through the atomic
        function-control API with the named parameter (same server-side
        update the cloud-only BaseInverter wrapper performs)."""
        inverter = HybridInverter(
            client=mock_client, serial_number="52842P0581", model="FlexBOSS21"
        )
        mock_client.api.control.control_function = AsyncMock(return_value=_cloud_success())

        assert await inverter.enable_pv_sell_to_grid() is True

        mock_client.api.control.control_function.assert_awaited_once_with(
            "52842P0581", "FUNC_PV_SELL_TO_GRID_EN", True
        )

    @pytest.mark.asyncio
    async def test_cloud_disable_uses_function_control(self, mock_client: LuxpowerClient) -> None:
        inverter = HybridInverter(
            client=mock_client, serial_number="52842P0581", model="FlexBOSS21"
        )
        mock_client.api.control.control_function = AsyncMock(return_value=_cloud_success())

        assert await inverter.disable_pv_sell_to_grid() is True

        mock_client.api.control.control_function.assert_awaited_once_with(
            "52842P0581", "FUNC_PV_SELL_TO_GRID_EN", False
        )

    @pytest.mark.asyncio
    async def test_cloud_status_reads_named_parameter(self, mock_client: LuxpowerClient) -> None:
        """Without a transport, status reads the named param from reg 179."""
        inverter = HybridInverter(
            client=mock_client, serial_number="52842P0581", model="FlexBOSS21"
        )
        mock_client.api.control.read_parameters = AsyncMock(
            return_value=_cloud_read_response(FUNC_PV_SELL_TO_GRID_EN=True)
        )

        assert await inverter.get_pv_sell_to_grid_status() is True

        mock_client.api.control.read_parameters.assert_awaited_once_with("52842P0581", 179, 1)

    @pytest.mark.asyncio
    async def test_generic_inverter_keeps_cloud_endpoint_delegation(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Station discovery instantiates GenericInverter (not Hybrid) — its
        inherited BaseInverter methods must keep delegating to the dedicated
        cloud endpoint helpers so the HTTP flow is unchanged."""
        from pylxpweb.devices.inverters.generic import GenericInverter

        inverter = GenericInverter(
            client=mock_client, serial_number="52842P0581", model="FlexBOSS21"
        )
        mock_client.api.control.enable_pv_sell_to_grid = AsyncMock(return_value=_cloud_success())

        assert await inverter.enable_pv_sell_to_grid() is True

        mock_client.api.control.enable_pv_sell_to_grid.assert_called_once_with("52842P0581")


class TestACCoupleDualPath:
    """Inverter AC coupling — register 179 bit 11 dual-path control."""

    def _transport_inverter(self, client: LuxpowerClient | None) -> HybridInverter:
        return HybridInverter(
            client=client,
            serial_number="52842P0581",
            model="FlexBOSS21",
            transport=Mock(),
        )

    @pytest.mark.asyncio
    async def test_transport_status_reads_bit11(self, mock_client: LuxpowerClient) -> None:
        """Both polarities through the transport's NAMED read (#254)."""
        inverter = self._transport_inverter(mock_client)
        transport = inverter._transport
        assert transport is not None

        transport.read_named_parameters = AsyncMock(
            return_value={"FUNC_AC_COUPLING_FUNCTION": True}
        )
        assert await inverter.get_ac_couple_status() is True
        transport.read_named_parameters.assert_awaited_once_with(179, 1)

        transport.read_named_parameters = AsyncMock(
            return_value={"FUNC_AC_COUPLING_FUNCTION": False}
        )
        assert await inverter.get_ac_couple_status() is False

    @pytest.mark.asyncio
    async def test_transport_set_uses_lock_held_named_write(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Transport-first, and through the NAMED write.

        The named write is what holds the transport lock across the whole
        read-modify-write; the raw _set_modbus_register_bit sequence does
        not, and register 179 has a second local writer (bit 7).
        """
        inverter = self._transport_inverter(mock_client)
        inverter._transport.write_named_parameters = AsyncMock(return_value=True)

        assert await inverter.set_ac_couple(True) is True

        inverter._transport.write_named_parameters.assert_awaited_once_with(
            {"FUNC_AC_COUPLING_FUNCTION": True}
        )
        # HYBRID prefers the transport: the cloud endpoint stays untouched.
        mock_client.api.control.set_inverter_ac_couple_enabled.assert_not_called()

    @pytest.mark.asyncio
    async def test_clientless_transport_write_needs_no_client(self) -> None:
        """A CLIENTLESS LOCAL inverter writes without touching self._client.

        The pylxpweb#247 failure class: dereferencing ``self._client.api``
        on a clientless instance is an AttributeError, not a routing choice.
        """
        inverter = self._transport_inverter(None)
        inverter._transport.write_named_parameters = AsyncMock(return_value=True)

        assert await inverter.set_ac_couple(False) is True

        inverter._transport.write_named_parameters.assert_awaited_once_with(
            {"FUNC_AC_COUPLING_FUNCTION": False}
        )

    @pytest.mark.asyncio
    async def test_clientless_transport_read_needs_no_client(self) -> None:
        """Same for the status read on a clientless instance."""
        inverter = self._transport_inverter(None)
        transport = inverter._transport
        assert transport is not None
        transport.read_named_parameters = AsyncMock(
            return_value={"FUNC_AC_COUPLING_FUNCTION": True}
        )

        assert await inverter.get_ac_couple_status() is True

    @pytest.mark.asyncio
    async def test_failed_transport_write_raises_device_error(self) -> None:
        """A rejected local write raises rather than reporting success."""
        inverter = self._transport_inverter(None)
        inverter._transport.write_named_parameters = AsyncMock(return_value=False)

        with pytest.raises(LuxpowerDeviceError, match="requires a successful Modbus write"):
            await inverter.set_ac_couple(True)

    @pytest.mark.asyncio
    async def test_no_transport_and_no_client_raises_device_error(self) -> None:
        """Neither route attached is a device error, never an AttributeError."""
        inverter = HybridInverter(client=None, serial_number="52842P0581", model="FlexBOSS21")

        with pytest.raises(LuxpowerDeviceError, match="requires a transport or a cloud client"):
            await inverter.set_ac_couple(True)

    @pytest.mark.asyncio
    async def test_cloud_status_reads_named_parameter(self, mock_client: LuxpowerClient) -> None:
        inverter = HybridInverter(
            client=mock_client, serial_number="52842P0581", model="FlexBOSS21"
        )
        mock_client.api.control.read_parameters = AsyncMock(
            return_value=_cloud_read_response(FUNC_AC_COUPLING_FUNCTION=True)
        )

        assert await inverter.get_ac_couple_status() is True

        mock_client.api.control.read_parameters.assert_awaited_once_with("52842P0581", 179, 1)

    @pytest.mark.asyncio
    async def test_cloud_set_uses_dedicated_endpoint(self, mock_client: LuxpowerClient) -> None:
        """No transport attached: fall back to the dedicated cloud endpoint."""
        inverter = HybridInverter(
            client=mock_client, serial_number="52842P0581", model="FlexBOSS21"
        )
        mock_client.api.control.set_inverter_ac_couple_enabled = AsyncMock(
            return_value=_cloud_success()
        )

        assert await inverter.set_ac_couple(False) is True

        mock_client.api.control.set_inverter_ac_couple_enabled.assert_awaited_once_with(
            "52842P0581", enabled=False
        )

    @pytest.mark.asyncio
    async def test_bit11_write_is_atomic_with_concurrent_reg179_update(self) -> None:
        """Register 179's two local writers must not lose each other's bit.

        Bit 11 (AC couple) and bit 7 (Grid Peak Shaving) are both written
        locally. With a raw read-modify-write, a write landing between the
        other writer's read and its write is silently dropped — reproduced
        as a lost bit 7 (pylxpweb#254). This drives the REAL ModbusTransport
        so the lock, not a mock, is what serialises the two.

        Mirrors #254's parametrised harness; kept on this branch so bit 11
        is covered regardless of which PR merges first.
        """
        import asyncio

        from pylxpweb.transports.modbus import ModbusTransport

        register_value = 1 << 9  # an unrelated sibling bit already set
        transport = ModbusTransport(host="192.0.2.1", serial="1234567890")
        transport._connected = True
        inverter = HybridInverter(
            client=None,
            serial_number="1234567890",
            model="FlexBOSS21",
            transport=transport,
        )
        first_read_started = asyncio.Event()
        release_first_read = asyncio.Event()
        other_write_started = asyncio.Event()
        first_read = True

        async def read_holding(address: int, count: int) -> list[int]:
            nonlocal first_read
            assert (address, count) == (179, 1)
            snapshot = register_value
            if first_read:
                first_read = False
                first_read_started.set()
                await release_first_read.wait()
            return [snapshot]

        async def write_holding(address: int, values: list[int]) -> bool:
            nonlocal register_value
            assert address == 179
            register_value = values[0]
            return True

        async def concurrent_peak_shaving_write() -> bool:
            other_write_started.set()
            return await transport.write_named_parameters({"FUNC_GRID_PEAK_SHAVING": True})

        with (
            patch.object(transport, "_read_holding_registers", side_effect=read_holding),
            patch.object(transport, "_write_holding_registers", side_effect=write_holding),
        ):
            ac_couple_task = asyncio.create_task(inverter.set_ac_couple(True))
            await asyncio.wait_for(first_read_started.wait(), timeout=1)
            peak_shaving_task = asyncio.create_task(concurrent_peak_shaving_write())
            await asyncio.wait_for(other_write_started.wait(), timeout=1)
            release_first_read.set()
            results = await asyncio.wait_for(
                asyncio.gather(ac_couple_task, peak_shaving_task), timeout=1
            )

        assert results == [True, True]
        # All three bits survive: the pre-existing sibling, AC couple (11)
        # and the racing peak-shaving write (7).
        assert register_value == (1 << 9) | (1 << 11) | (1 << 7)

    @pytest.mark.asyncio
    async def test_ac_couple_write_during_refresh_cannot_stamp_a_stale_cache(self) -> None:
        """The AC-couple write uses the GENERATION-COUNTER invalidation.

        pylxpweb#254's ``_set_client_first_function_bit`` bumps
        ``_parameters_write_seq`` so a refresh already in flight cannot stamp
        a pre-write snapshot as fresh. The #472 branch briefly carried its
        own copy of that helper whose invalidation only cleared the cache
        timestamp — no counter — because the mainline helper did not exist
        yet. This pins that the rebase kept the RIGHT copy: a plain
        timestamp-clearing implementation leaves ``_parameters_cache_time``
        stamped by the racing refresh and fails here.
        """
        import asyncio

        first_range_started = asyncio.Event()
        release_first_range = asyncio.Event()

        async def read_named_parameters(start: int, count: int) -> dict[str, bool]:
            if start == 0:
                first_range_started.set()
                await release_first_range.wait()
                return {"FUNC_AC_COUPLING_FUNCTION": False}
            return {}

        transport = Mock()
        transport.read_named_parameters = AsyncMock(side_effect=read_named_parameters)
        transport.write_named_parameters = AsyncMock(return_value=True)
        inverter = HybridInverter(
            client=None,
            serial_number="1234567890",
            model="FlexBOSS21",
            transport=transport,
        )
        inverter._parameters_cache_time = datetime.now()
        seq_before = inverter._parameters_write_seq

        refresh_task = asyncio.create_task(inverter._fetch_parameters())
        await asyncio.wait_for(first_range_started.wait(), timeout=1)
        assert await inverter.set_ac_couple(True) is True
        release_first_range.set()
        await asyncio.wait_for(refresh_task, timeout=1)

        assert inverter._parameters_write_seq > seq_before
        assert inverter._parameters_cache_time is None

    @pytest.mark.asyncio
    async def test_generic_inverter_uses_existing_cloud_helpers(
        self, mock_client: LuxpowerClient
    ) -> None:
        from pylxpweb.devices.inverters.generic import GenericInverter

        inverter = GenericInverter(
            client=mock_client, serial_number="52842P0581", model="FlexBOSS21"
        )
        mock_client.api.control.set_inverter_ac_couple_enabled = AsyncMock(
            return_value=_cloud_success()
        )
        mock_client.api.control.get_inverter_ac_couple_status = AsyncMock(return_value=True)

        assert await inverter.set_ac_couple(True) is True
        assert await inverter.get_ac_couple_status() is True

        mock_client.api.control.set_inverter_ac_couple_enabled.assert_awaited_once_with(
            "52842P0581", enabled=True
        )
        # The single-register function getter, NOT the three-range SOC-window
        # read: one bool must not cost three HTTP range reads.
        mock_client.api.control.get_inverter_ac_couple_status.assert_awaited_once_with("52842P0581")


class TestStopDischargeVoltageOperations:
    """Forced-discharge stop voltage (reg 202, eg4-aa3t).

    The voltage-regime counterpart of the reg-83 stop SOC. Cloud accepts
    float volts in [40, 56] (live round-trip 40 -> 41.5 -> 40 V on an 18kPV
    and a FlexBOSS21); the register stores decivolts (raw 400 == 40 V,
    raw-verified 2026-06-11).
    """

    @pytest.mark.asyncio
    async def test_set_stop_discharge_voltage(self, mock_client: LuxpowerClient) -> None:
        """Setter writes _12K_HOLD_STOP_DISCHG_VOLT as a float-volt string
        and invalidates the parameter cache on success."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        inverter._parameters_cache_time = datetime.now()

        mock_write_response = Mock()
        mock_write_response.success = True
        mock_client.api.control.write_parameter = AsyncMock(return_value=mock_write_response)

        result = await inverter.set_stop_discharge_voltage(41.5)

        mock_client.api.control.write_parameter.assert_called_once_with(
            "1234567890", "_12K_HOLD_STOP_DISCHG_VOLT", "41.5"
        )
        assert result is True
        # Successful write invalidates the parameter cache
        assert inverter._parameters_cache_time is None

    @pytest.mark.asyncio
    async def test_set_stop_discharge_voltage_out_of_range(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Volts outside 40.0-56.0 raise ValueError (both directions)."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        with pytest.raises(ValueError, match="between 40.0 and 56.0"):
            await inverter.set_stop_discharge_voltage(39.9)
        with pytest.raises(ValueError, match="between 40.0 and 56.0"):
            await inverter.set_stop_discharge_voltage(56.1)

    @pytest.mark.asyncio
    async def test_set_stop_discharge_voltage_failure_keeps_cache(
        self, mock_client: LuxpowerClient
    ) -> None:
        """A failed write returns False and does NOT invalidate the cache."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        stamp = datetime.now()
        inverter._parameters_cache_time = stamp

        mock_write_response = Mock()
        mock_write_response.success = False
        mock_client.api.control.write_parameter = AsyncMock(return_value=mock_write_response)

        assert await inverter.set_stop_discharge_voltage(41.5) is False
        assert inverter._parameters_cache_time == stamp

    def test_property_none_before_parameter_load(self, mock_client: LuxpowerClient) -> None:
        """Getter returns None until parameters are loaded."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )

        assert inverter.parameters is None
        assert inverter.stop_discharge_voltage is None

    def test_property_reads_cached_parameters(self, mock_client: LuxpowerClient) -> None:
        """Getter passes the cached value through unscaled: cloud volts read
        as volts; a local-transport cache surfaces raw decivolts (415) and
        the caller normalizes — mirroring forced_discharge_power."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        inverter.parameters = {"_12K_HOLD_STOP_DISCHG_VOLT": 41.5}
        assert inverter.stop_discharge_voltage == 41.5

        inverter.parameters = {"_12K_HOLD_STOP_DISCHG_VOLT": 415}
        assert inverter.stop_discharge_voltage == 415.0

    def test_property_rejects_garbage_cache_values(self, mock_client: LuxpowerClient) -> None:
        """Unparseable values read as None, not numbers."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        inverter.parameters = {"_12K_HOLD_STOP_DISCHG_VOLT": "garbage"}

        assert inverter.stop_discharge_voltage is None

    def test_register_map_carries_stop_discharge_voltage(self) -> None:
        """REGISTER_TO_PARAM_KEYS resolves reg 202 to the canonical name so
        transport read_named_parameters() populates the param cache and
        write_named_parameters() can target the register by name."""
        from pylxpweb.constants import REGISTER_TO_PARAM_KEYS
        from pylxpweb.registers.inverter_holding import BY_ADDRESS

        assert REGISTER_TO_PARAM_KEYS[202] == ["_12K_HOLD_STOP_DISCHG_VOLT"]
        # And the transport map agrees with the canonical holding table.
        canonical = BY_ADDRESS[202]
        assert canonical[0].api_param_key == "_12K_HOLD_STOP_DISCHG_VOLT"


class TestACChargeSettingsCloudShape:
    """Regression pins for the cloud named-boolean enable read (post-beta.1 scan P2)."""

    @pytest.mark.asyncio
    async def test_cloud_disabled_reads_false(self, mock_client: LuxpowerClient) -> None:
        """Cloud FUNC_AC_CHARGE=False reads enabled=False (and not via raw mask)."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        func_resp = Mock()
        func_resp.parameters = {"FUNC_AC_CHARGE": False}
        ac_resp = Mock()
        ac_resp.parameters = {
            "HOLD_AC_CHARGE_POWER_CMD": 50,
            "HOLD_AC_CHARGE_SOC_LIMIT": 100,
            "HOLD_AC_CHARGE_ENABLE_1": 0,
            "HOLD_AC_CHARGE_ENABLE_2": 0,
        }
        mock_client.api.control.read_parameters = AsyncMock(side_effect=[func_resp, ac_resp])

        settings = await inverter.get_ac_charge_settings()

        assert settings["enabled"] is False

    @pytest.mark.asyncio
    async def test_cloud_missing_key_raises(self, mock_client: LuxpowerClient) -> None:
        """An absent FUNC_AC_CHARGE key is not reported as off."""
        inverter = HybridInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        func_resp = Mock()
        func_resp.parameters = {}
        ac_resp = Mock()
        ac_resp.parameters = {"HOLD_AC_CHARGE_POWER_CMD": 0}
        mock_client.api.control.read_parameters = AsyncMock(side_effect=[func_resp, ac_resp])

        with pytest.raises(LuxpowerDeviceError, match="FUNC_AC_CHARGE .* missing"):
            await inverter.get_ac_charge_settings()
