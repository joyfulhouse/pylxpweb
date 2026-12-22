"""Unit tests for inverter operating mode and quick charge/discharge control."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from pylxpweb.devices.inverters.generic import GenericInverter
from pylxpweb.exceptions import LuxpowerDeviceError
from pylxpweb.models import OperatingMode, QuickChargeStatus, SuccessResponse


@pytest.fixture
def mock_client():
    """Create a mock client for testing."""
    client = MagicMock()
    client.api = MagicMock()
    client.api.control = MagicMock()
    return client


@pytest.fixture
def inverter(mock_client):
    """Create a generic inverter for testing."""
    return GenericInverter(
        client=mock_client,
        serial_number="1234567890",
        model="18KPV",
    )


class TestOperatingModeControl:
    """Test operating mode control methods."""

    @pytest.mark.asyncio
    async def test_set_operating_mode_to_normal(self, inverter, mock_client):
        """Test setting operating mode to NORMAL."""
        # Mock set_standby_mode method
        inverter.set_standby_mode = AsyncMock(return_value=True)

        result = await inverter.set_operating_mode(OperatingMode.NORMAL)

        assert result is True
        inverter.set_standby_mode.assert_called_once_with(False)

    @pytest.mark.asyncio
    async def test_set_operating_mode_to_standby(self, inverter, mock_client):
        """Test setting operating mode to STANDBY."""
        # Mock set_standby_mode method
        inverter.set_standby_mode = AsyncMock(return_value=True)

        result = await inverter.set_operating_mode(OperatingMode.STANDBY)

        assert result is True
        inverter.set_standby_mode.assert_called_once_with(True)

    @pytest.mark.parametrize(
        ("bit", "mode"), [(True, OperatingMode.NORMAL), (False, OperatingMode.STANDBY)]
    )
    @pytest.mark.parametrize("route", ["local", "cloud"])
    async def test_get_operating_mode(self, inverter, mock_client, route, bit, mode):
        """Both routes name the bit, which is set in normal operation."""
        answer = {"FUNC_EPS_EN": not bit, "FUNC_SET_TO_STANDBY": bit}
        if route == "local":
            inverter._transport = MagicMock()
            inverter._transport.read_named_parameters = AsyncMock(return_value=answer)
        else:
            mock_client.api.control.read_parameters = AsyncMock(
                return_value=MagicMock(parameters=answer)
            )

        assert await inverter.get_operating_mode() == mode

    @pytest.mark.parametrize("route", ["local", "cloud"])
    async def test_get_operating_mode_missing(self, inverter, mock_client, route):
        """An answer without the bit is not reported as standby."""
        if route == "local":
            inverter._transport = MagicMock()
            inverter._transport.read_named_parameters = AsyncMock(return_value={})
        else:
            mock_client.api.control.read_parameters = AsyncMock(
                return_value=MagicMock(parameters={})
            )

        with pytest.raises(LuxpowerDeviceError, match="FUNC_SET_TO_STANDBY"):
            await inverter.get_operating_mode()


class TestQuickChargeControl:
    """Test quick charge control methods."""

    @pytest.mark.asyncio
    async def test_enable_quick_charge(self, inverter, mock_client):
        """Test enabling quick charge."""
        mock_client.api.control.start_quick_charge = AsyncMock(
            return_value=SuccessResponse(success=True)
        )

        result = await inverter.enable_quick_charge()

        assert result is True
        mock_client.api.control.start_quick_charge.assert_called_once_with(
            "1234567890", minute=None
        )

    @pytest.mark.asyncio
    async def test_enable_quick_charge_with_minute(self, inverter, mock_client):
        """Test enabling quick charge with a fixed duration."""
        mock_client.api.control.start_quick_charge = AsyncMock(
            return_value=SuccessResponse(success=True)
        )

        result = await inverter.enable_quick_charge(minute=30)

        assert result is True
        mock_client.api.control.start_quick_charge.assert_called_once_with("1234567890", minute=30)

    @pytest.mark.asyncio
    async def test_get_quick_charge_detail(self, inverter, mock_client):
        """Test get_quick_charge_detail returns the full status model."""
        status = QuickChargeStatus(
            success=True,
            hasUnclosedQuickChargeTask=True,
            remainTimeBeforeQuickChargeStop=598,
            unclosedQuickChargeTaskId=42,
            unclosedQuickChargeTaskStatus="WAIT_CHARGE",
        )
        mock_client.api.control.get_quick_charge_status = AsyncMock(return_value=status)

        result = await inverter.get_quick_charge_detail()

        assert result is status
        assert result.remaining_minutes == 10
        mock_client.api.control.get_quick_charge_status.assert_called_once_with("1234567890")

    @pytest.mark.asyncio
    async def test_disable_quick_charge(self, inverter, mock_client):
        """Test disabling quick charge."""
        mock_client.api.control.stop_quick_charge = AsyncMock(
            return_value=SuccessResponse(success=True)
        )

        result = await inverter.disable_quick_charge()

        assert result is True
        mock_client.api.control.stop_quick_charge.assert_called_once_with("1234567890")

    @pytest.mark.asyncio
    async def test_get_quick_charge_status_inactive(self, inverter, mock_client):
        """Test getting quick charge status when inactive."""
        mock_client.api.control.get_quick_charge_status = AsyncMock(
            return_value=QuickChargeStatus(
                success=True,
                hasUnclosedQuickChargeTask=False,
                hasUnclosedQuickDischargeTask=False,
            )
        )

        result = await inverter.get_quick_charge_status()

        assert result is False
        mock_client.api.control.get_quick_charge_status.assert_called_once_with("1234567890")

    @pytest.mark.asyncio
    async def test_get_quick_charge_status_active(self, inverter, mock_client):
        """Test getting quick charge status when active."""
        mock_client.api.control.get_quick_charge_status = AsyncMock(
            return_value=QuickChargeStatus(
                success=True,
                hasUnclosedQuickChargeTask=True,
                hasUnclosedQuickDischargeTask=False,
            )
        )

        result = await inverter.get_quick_charge_status()

        assert result is True

    @pytest.mark.asyncio
    async def test_enable_quick_charge_failure(self, inverter, mock_client):
        """Test enabling quick charge when operation fails."""
        mock_client.api.control.start_quick_charge = AsyncMock(
            return_value=SuccessResponse(success=False, message="Device offline")
        )

        result = await inverter.enable_quick_charge()

        assert result is False


class TestQuickDischargeControl:
    """Test quick discharge control methods."""

    @pytest.mark.asyncio
    async def test_enable_quick_discharge(self, inverter, mock_client):
        """Test enabling quick discharge."""
        mock_client.api.control.start_quick_discharge = AsyncMock(
            return_value=SuccessResponse(success=True)
        )

        result = await inverter.enable_quick_discharge()

        assert result is True
        mock_client.api.control.start_quick_discharge.assert_called_once_with("1234567890")

    @pytest.mark.asyncio
    async def test_disable_quick_discharge(self, inverter, mock_client):
        """Test disabling quick discharge."""
        mock_client.api.control.stop_quick_discharge = AsyncMock(
            return_value=SuccessResponse(success=True)
        )

        result = await inverter.disable_quick_discharge()

        assert result is True
        mock_client.api.control.stop_quick_discharge.assert_called_once_with("1234567890")

    @pytest.mark.asyncio
    async def test_get_quick_discharge_status_inactive(self, inverter, mock_client):
        """Test getting quick discharge status when inactive."""
        mock_client.api.control.get_quick_charge_status = AsyncMock(
            return_value=QuickChargeStatus(
                success=True,
                hasUnclosedQuickChargeTask=False,
                hasUnclosedQuickDischargeTask=False,
            )
        )

        result = await inverter.get_quick_discharge_status()

        assert result is False
        # Note: Uses quickCharge/getStatusInfo endpoint
        mock_client.api.control.get_quick_charge_status.assert_called_once_with("1234567890")

    @pytest.mark.asyncio
    async def test_get_quick_discharge_status_active(self, inverter, mock_client):
        """Test getting quick discharge status when active."""
        mock_client.api.control.get_quick_charge_status = AsyncMock(
            return_value=QuickChargeStatus(
                success=True,
                hasUnclosedQuickChargeTask=False,
                hasUnclosedQuickDischargeTask=True,
            )
        )

        result = await inverter.get_quick_discharge_status()

        assert result is True

    @pytest.mark.asyncio
    async def test_get_quick_discharge_status_uses_charge_endpoint(self, inverter, mock_client):
        """Test that discharge status uses the quickCharge/getStatusInfo endpoint."""
        mock_client.api.control.get_quick_charge_status = AsyncMock(
            return_value=QuickChargeStatus(
                success=True,
                hasUnclosedQuickChargeTask=False,
                hasUnclosedQuickDischargeTask=True,
            )
        )

        await inverter.get_quick_discharge_status()

        # Verify it calls get_quick_charge_status (not a separate discharge endpoint)
        mock_client.api.control.get_quick_charge_status.assert_called_once()

    @pytest.mark.asyncio
    async def test_enable_quick_discharge_failure(self, inverter, mock_client):
        """Test enabling quick discharge when operation fails."""
        mock_client.api.control.start_quick_discharge = AsyncMock(
            return_value=SuccessResponse(
                success=False, message="Success device: , Failure device: 1234567890"
            )
        )

        result = await inverter.enable_quick_discharge()

        assert result is False


class TestOperatingModeEnum:
    """Test OperatingMode enum."""

    def test_operating_mode_values(self):
        """Test OperatingMode enum has correct values."""
        assert OperatingMode.NORMAL.value == "normal"
        assert OperatingMode.STANDBY.value == "standby"

    def test_operating_mode_string_representation(self):
        """Test OperatingMode string representation."""
        assert str(OperatingMode.NORMAL) == "normal"
        assert str(OperatingMode.STANDBY) == "standby"

    def test_operating_mode_comparison(self):
        """Test OperatingMode comparison."""
        assert OperatingMode.NORMAL != OperatingMode.STANDBY
        assert OperatingMode.NORMAL == OperatingMode.NORMAL


class TestCombinedOperations:
    """Test combined operating mode and quick charge/discharge scenarios."""

    @pytest.mark.asyncio
    async def test_both_charge_and_discharge_active(self, inverter, mock_client):
        """Test scenario where both quick charge and discharge are active (unlikely but valid)."""
        mock_client.api.control.get_quick_charge_status = AsyncMock(
            return_value=QuickChargeStatus(
                success=True,
                hasUnclosedQuickChargeTask=True,
                hasUnclosedQuickDischargeTask=True,
            )
        )

        charge_status = await inverter.get_quick_charge_status()
        discharge_status = await inverter.get_quick_discharge_status()

        assert charge_status is True
        assert discharge_status is True

    @pytest.mark.asyncio
    async def test_operating_mode_independent_of_quick_charge(self, inverter, mock_client):
        """Test that operating mode and quick charge are independent."""
        # Set to normal mode
        inverter.set_standby_mode = AsyncMock(return_value=True)
        await inverter.set_operating_mode(OperatingMode.NORMAL)

        # Enable quick charge
        mock_client.api.control.start_quick_charge = AsyncMock(
            return_value=SuccessResponse(success=True)
        )
        await inverter.enable_quick_charge()

        # Both should succeed independently
        inverter.set_standby_mode.assert_called_once_with(False)
        mock_client.api.control.start_quick_charge.assert_called_once()
