"""Tests for HTTP transport implementation."""

from __future__ import annotations

import base64
import struct
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from pylxpweb.devices.inverters._features import InverterFamily
from pylxpweb.devices.inverters.hybrid import HybridInverter
from pylxpweb.exceptions import LuxpowerAPIError, LuxpowerAuthError
from pylxpweb.models import BatteryInfo, ParameterReadResponse, SuccessResponse
from pylxpweb.transports.exceptions import (
    TransportConnectionError,
    TransportReadError,
    TransportTimeoutError,
    TransportWriteError,
)
from pylxpweb.transports.http import HTTPTransport
from pylxpweb.transports.hybrid import HybridTransport


def portal_answer(start: int, words: list[int], **fields: Any) -> ParameterReadResponse:
    """A portal answer to a register read. *fields* are named values, or replace others."""
    frame = base64.b64encode(struct.pack(f"<{len(words)}H", *words)).decode()
    return ParameterReadResponse.model_validate(
        {
            "success": True,
            "inverterSn": "CE12345678",
            "deviceType": 6,
            "startRegister": start,
            "pointNumber": len(words),
            "valueFrame": frame,
        }
        | fields
    )


class TestHTTPTransport:
    """Tests for HTTPTransport class."""

    def test_init(self) -> None:
        """Test HTTP transport initialization."""
        client = MagicMock()
        transport = HTTPTransport(client, serial="CE12345678")

        assert transport.serial == "CE12345678"
        assert transport.is_connected is False
        assert transport._client is client

    def test_capabilities(self) -> None:
        """Test HTTP transport capabilities."""
        client = MagicMock()
        transport = HTTPTransport(client, serial="CE12345678")

        caps = transport.capabilities
        assert caps.can_read_runtime is True
        assert caps.can_read_energy is True
        assert caps.can_read_battery is True
        assert caps.is_local is False
        assert caps.requires_authentication is True

    @pytest.mark.asyncio
    async def test_connect_success(self) -> None:
        """Test successful connection."""
        client = MagicMock()
        client.login = AsyncMock()

        transport = HTTPTransport(client, serial="CE12345678")
        await transport.connect()

        assert transport.is_connected is True
        client.login.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_connect_failure(self) -> None:
        """Test connection failure."""
        client = MagicMock()
        client.login = AsyncMock(side_effect=LuxpowerAuthError("Auth failed"))

        transport = HTTPTransport(client, serial="CE12345678")

        with pytest.raises(TransportConnectionError, match="Authentication failed"):
            await transport.connect()

    @pytest.mark.asyncio
    async def test_disconnect(self) -> None:
        """Test disconnection."""
        client = MagicMock()
        client.login = AsyncMock()

        transport = HTTPTransport(client, serial="CE12345678")
        await transport.connect()
        assert transport.is_connected is True

        await transport.disconnect()
        assert transport.is_connected is False

    @pytest.mark.asyncio
    async def test_read_runtime_success(self) -> None:
        """Test successful runtime read."""
        client = MagicMock()
        client.login = AsyncMock()

        # Create mock runtime response
        mock_runtime = MagicMock()
        mock_runtime.vpv1 = 5100
        mock_runtime.vpv2 = 5050
        mock_runtime.vpv3 = None
        mock_runtime.ppv1 = 1000
        mock_runtime.ppv2 = 1500
        mock_runtime.ppv3 = None
        mock_runtime.ppv = 2500
        mock_runtime.vBat = 530
        mock_runtime.soc = 85
        mock_runtime.pCharge = 500
        mock_runtime.pDisCharge = 0
        mock_runtime.tBat = 25
        mock_runtime.vacr = 2410
        mock_runtime.vacs = 2415
        mock_runtime.vact = 2420
        mock_runtime.fac = 5998
        mock_runtime.prec = 100
        mock_runtime.pToGrid = 200
        mock_runtime.pinv = 2300
        mock_runtime.vepsr = 2400
        mock_runtime.vepss = 2405
        mock_runtime.vepst = 2410
        mock_runtime.feps = 5999
        mock_runtime.peps = 300
        mock_runtime.seps = 1
        mock_runtime.pToUser = 1500
        mock_runtime.vBus1 = 3700
        mock_runtime.vBus2 = 3650
        mock_runtime.tinner = 35
        mock_runtime.tradiator1 = 40
        mock_runtime.tradiator2 = 38
        mock_runtime.status = 0

        client.api.devices.get_inverter_runtime = AsyncMock(return_value=mock_runtime)

        transport = HTTPTransport(client, serial="CE12345678")
        await transport.connect()

        runtime = await transport.read_runtime()

        assert runtime.pv_total_power == 2500.0
        assert runtime.battery_soc == 85
        assert runtime.grid_frequency == pytest.approx(59.98, rel=0.01)

    @pytest.mark.asyncio
    async def test_read_runtime_not_connected(self) -> None:
        """Test runtime read when not connected."""
        client = MagicMock()
        transport = HTTPTransport(client, serial="CE12345678")

        with pytest.raises(TransportConnectionError, match="Transport not connected"):
            await transport.read_runtime()

    @pytest.mark.asyncio
    async def test_read_runtime_api_error(self) -> None:
        """Test runtime read with API error."""
        client = MagicMock()
        client.login = AsyncMock()
        client.api.devices.get_inverter_runtime = AsyncMock(
            side_effect=LuxpowerAPIError("API error")
        )

        transport = HTTPTransport(client, serial="CE12345678")
        await transport.connect()

        with pytest.raises(TransportReadError, match="Failed to read runtime"):
            await transport.read_runtime()

    @pytest.mark.asyncio
    async def test_read_energy_success(self) -> None:
        """Test successful energy read."""
        client = MagicMock()
        client.login = AsyncMock()

        # Create mock energy response
        mock_energy = MagicMock()
        mock_energy.todayYielding = 184
        mock_energy.todayCharging = 50
        mock_energy.todayDischarging = 30
        mock_energy.todayImport = 100
        mock_energy.todayExport = 150
        mock_energy.todayUsage = 200
        mock_energy.totalYielding = 50000
        mock_energy.totalCharging = 10000
        mock_energy.totalDischarging = 8000
        mock_energy.totalImport = 15000
        mock_energy.totalExport = 25000
        mock_energy.totalUsage = 40000

        client.api.devices.get_inverter_energy = AsyncMock(return_value=mock_energy)

        transport = HTTPTransport(client, serial="CE12345678")
        await transport.connect()

        energy = await transport.read_energy()

        assert energy.pv_energy_today == pytest.approx(18.4, rel=0.01)
        assert energy.charge_energy_today == pytest.approx(5.0, rel=0.01)

    @pytest.mark.asyncio
    async def test_read_battery_returns_none_when_no_battery(self) -> None:
        """Test battery read returns None when no battery info."""
        client = MagicMock()
        client.login = AsyncMock()
        client.api.devices.get_battery_info = AsyncMock(return_value=None)

        transport = HTTPTransport(client, serial="CE12345678")
        await transport.connect()

        battery = await transport.read_battery()

        assert battery is None

    @pytest.mark.asyncio
    async def test_read_battery_success(self) -> None:
        """Test successful battery read."""
        client = MagicMock()
        client.login = AsyncMock()

        # Create mock battery response
        mock_battery = MagicMock()
        mock_battery.vBat = 530  # 53.0V
        mock_battery.soc = 85
        mock_battery.pCharge = 500
        mock_battery.pDisCharge = 0
        mock_battery.maxBatteryCharge = 100
        mock_battery.currentBatteryCharge = 85.0
        mock_battery.totalNumber = 2
        mock_battery.batteryArray = []

        client.api.devices.get_battery_info = AsyncMock(return_value=mock_battery)

        transport = HTTPTransport(client, serial="CE12345678")
        await transport.connect()

        battery = await transport.read_battery()

        assert battery is not None
        assert battery.voltage == pytest.approx(53.0, rel=0.01)
        assert battery.soc == 85
        assert battery.charge_power == 500.0

    async def test_read_battery_scales_each_battery(self) -> None:
        """The portal's per-battery units: 0.01 V, 0.1 A, 0.1 degrees and mV."""
        sample = Path(__file__).parents[2] / "samples" / "battery_1234567890.json"
        info = BatteryInfo.model_validate_json(sample.read_text())
        raw = info.batteryArray[0]
        client = MagicMock()
        client.login = AsyncMock()
        client.api.devices.get_battery_info = AsyncMock(return_value=info)
        transport = HTTPTransport(client, serial="CE12345678")
        await transport.connect()

        bank = await transport.read_battery()

        assert bank is not None
        assert len(bank.batteries) == len(info.batteryArray)
        battery = bank.batteries[0]
        assert raw.current  # a zero would hide a wrong scale
        assert battery.current == pytest.approx(raw.current / 10)
        assert battery.voltage == pytest.approx(raw.totalVoltage / 100)
        assert battery.temperature == pytest.approx(raw.batMaxCellTemp / 10)
        assert battery.max_cell_voltage == pytest.approx(raw.batMaxCellVoltage / 1000)

    @pytest.mark.asyncio
    async def test_read_battery_offline_preserves_none(self) -> None:
        """Offline cloud battery → read_battery keeps omitted fields None, not 0.

        An offline battery (cloud ``lost: true``) returns a partial
        getBatteryInfo that omits vBat/soc/pCharge/pDisCharge. read_battery must
        surface them as None (unavailable), not a fake 0V/0%/0W reading.
        eg4_web_monitor#256.
        """
        import json
        from pathlib import Path

        from pylxpweb.models import BatteryInfo

        sample = Path(__file__).resolve().parents[2] / "samples" / "battery_offline.json"
        offline = BatteryInfo.model_validate(json.loads(sample.read_text()))

        client = MagicMock()
        client.login = AsyncMock()
        client.api.devices.get_battery_info = AsyncMock(return_value=offline)

        transport = HTTPTransport(client, serial="CE12345678")
        await transport.connect()

        battery = await transport.read_battery()

        assert battery is not None
        assert battery.voltage is None
        assert battery.soc is None
        assert battery.charge_power is None
        assert battery.discharge_power is None

    @pytest.mark.asyncio
    async def test_read_battery_uses_cached_bat_parallel_num(self) -> None:
        """Test battery count uses cached batParallelNum from runtime.

        For LXP-EU devices, getBatteryInfo.totalNumber can return 0 when
        CAN bus communication with battery BMS isn't established.
        The batParallelNum from runtime is always correct.
        """
        client = MagicMock()
        client.login = AsyncMock()

        # Mock runtime with batParallelNum=3
        mock_runtime = MagicMock()
        mock_runtime.batParallelNum = "3"  # String from API
        # Add required fields for InverterRuntimeData.from_http_response
        mock_runtime.vpv1 = 0
        mock_runtime.vpv2 = 0
        mock_runtime.vpv3 = None
        mock_runtime.vpv4 = None
        mock_runtime.ppv1 = 0
        mock_runtime.ppv2 = 0
        mock_runtime.ppv3 = None
        mock_runtime.ppv4 = None
        mock_runtime.ppv = 0
        mock_runtime.vBat = 0
        mock_runtime.soc = 50
        mock_runtime.pCharge = 0
        mock_runtime.pDisCharge = 0
        mock_runtime.vacr = 0
        mock_runtime.vacs = 0
        mock_runtime.vact = 0
        mock_runtime.fac = 0
        mock_runtime.vepsr = 0
        mock_runtime.vepss = 0
        mock_runtime.vepst = 0
        mock_runtime.feps = 0
        mock_runtime.seps = 0
        mock_runtime.pToGrid = 0
        mock_runtime.pToUser = 0
        mock_runtime.peps = 0
        mock_runtime.tinner = 25
        mock_runtime.tradiator1 = 25
        mock_runtime.tradiator2 = 25
        mock_runtime.vBus1 = 0
        mock_runtime.vBus2 = 0
        mock_runtime.status = 0
        mock_runtime.faultCode = 0
        mock_runtime.warningCode = 0
        mock_runtime.workMode = 0
        mock_runtime.masterOrSlave = 0
        mock_runtime.invBatV = 0
        mock_runtime.maxChgCurr = 0
        mock_runtime.maxDischgCurr = 0
        mock_runtime.acChargeEnergy = 0
        mock_runtime.chargePrior = 0
        client.api.devices.get_inverter_runtime = AsyncMock(return_value=mock_runtime)

        # Mock battery info with totalNumber=0 (simulating CAN bus issue)
        mock_battery = MagicMock()
        mock_battery.vBat = 530
        mock_battery.soc = 85
        mock_battery.pCharge = 0
        mock_battery.pDisCharge = 0
        mock_battery.maxBatteryCharge = 100
        mock_battery.currentBatteryCharge = 85.0
        mock_battery.totalNumber = 0  # BMS communication failed
        mock_battery.batteryArray = []
        client.api.devices.get_battery_info = AsyncMock(return_value=mock_battery)

        transport = HTTPTransport(client, serial="CE12345678")
        await transport.connect()

        # First read runtime to cache batParallelNum
        await transport.read_runtime()

        # Now read battery - should use cached value instead of totalNumber
        battery = await transport.read_battery()

        assert battery is not None
        assert battery.battery_count == 3  # From cached batParallelNum, not totalNumber

    @pytest.mark.asyncio
    async def test_read_battery_fallback_to_total_number(self) -> None:
        """Test battery count falls back to totalNumber when no cached value."""
        client = MagicMock()
        client.login = AsyncMock()

        # Mock battery info with totalNumber=2
        mock_battery = MagicMock()
        mock_battery.vBat = 530
        mock_battery.soc = 85
        mock_battery.pCharge = 0
        mock_battery.pDisCharge = 0
        mock_battery.maxBatteryCharge = 100
        mock_battery.currentBatteryCharge = 85.0
        mock_battery.totalNumber = 2
        mock_battery.batteryArray = []
        client.api.devices.get_battery_info = AsyncMock(return_value=mock_battery)

        transport = HTTPTransport(client, serial="CE12345678")
        await transport.connect()

        # Read battery without first reading runtime (no cached batParallelNum)
        battery = await transport.read_battery()

        assert battery is not None
        assert battery.battery_count == 2  # From totalNumber

    @pytest.mark.asyncio
    async def test_manual_connect_disconnect(self) -> None:
        """Test manual connect and disconnect."""
        client = MagicMock()
        client.login = AsyncMock()

        transport = HTTPTransport(client, serial="CE12345678")
        await transport.connect()
        assert transport.is_connected is True

        await transport.disconnect()
        assert transport.is_connected is False

    @pytest.mark.asyncio
    async def test_async_context_manager(self) -> None:
        """Test async context manager (async with)."""
        client = MagicMock()
        client.login = AsyncMock()

        transport = HTTPTransport(client, serial="CE12345678")

        async with transport as t:
            assert t is transport
            assert transport.is_connected is True

        assert transport.is_connected is False
        client.login.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_read_parameters_success(self) -> None:
        """Test successful parameter read."""
        client = MagicMock()
        client.login = AsyncMock()

        client.api.control.read_parameters = AsyncMock(
            return_value=portal_answer(0, [100, 200, 300])
        )

        transport = HTTPTransport(client, serial="CE12345678")
        await transport.connect()

        params = await transport.read_parameters(0, 3)

        assert params == {0: 100, 1: 200, 2: 300}
        client.api.control.read_parameters.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_read_parameters_named_by_the_portal(self) -> None:
        """The portal names and scales its values. The caller gets the words."""
        client = MagicMock(login=AsyncMock())
        client.api.control.read_parameters = AsyncMock(
            return_value=portal_answer(
                66, [55, 80], HOLD_AC_CHARGE_POWER_CMD="5.5", HOLD_AC_CHARGE_SOC_LIMIT="80"
            )
        )
        transport = HTTPTransport(client, serial="CE12345678")
        await transport.connect()

        assert await transport.read_parameters(66, 2) == {66: 55, 67: 80}

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("answer", "message"),
        [
            ({"start": 66, "words": [55, 80], "valueFrame": ""}, "Unusable register frame"),
            ({"start": 66, "words": [55, 80], "valueFrame": "NwA="}, "Unusable register frame"),
            ({"start": 66, "words": [55, 80], "valueFrame": "?"}, "Unusable register frame"),
            ({"start": 66, "words": [55]}, "Register 67 is missing"),
            ({"start": 67, "words": [80, 0]}, "Register 66 is missing"),
        ],
        ids=["empty", "too short", "not base64", "fewer registers", "other start"],
    )
    async def test_read_parameters_never_returns_a_partial_answer(
        self, answer: dict[str, Any], message: str
    ) -> None:
        client = MagicMock(login=AsyncMock())
        client.api.control.read_parameters = AsyncMock(return_value=portal_answer(**answer))
        transport = HTTPTransport(client, serial="CE12345678")
        await transport.connect()

        with pytest.raises(TransportReadError, match=message):
            await transport.read_parameters(66, 2)

    @pytest.mark.asyncio
    async def test_read_parameters_refuses_more_than_the_portal_returns(self) -> None:
        client = MagicMock(login=AsyncMock())
        client.api.control.read_parameters = AsyncMock()
        transport = HTTPTransport(client, serial="CE12345678")
        await transport.connect()

        with pytest.raises(TransportReadError, match="at most 127"):
            await transport.read_parameters(0, 128)
        client.api.control.read_parameters.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_inverter_created_over_the_portal_knows_its_model(self) -> None:
        """So the AC charge power can be set on an EG4 hybrid, in steps of 0.1 kW."""

        async def answer(_serial: str, start_register: int, point_number: int) -> Any:
            words = [2092 if start_register + i == 19 else 0 for i in range(point_number)]
            return portal_answer(start_register, words)

        client = MagicMock(login=AsyncMock())
        client.api.control.read_parameters = AsyncMock(side_effect=answer)
        client.api.control.write_parameters = AsyncMock(return_value=SuccessResponse(success=True))
        transport = HTTPTransport(client, serial="CE12345678")

        inverter = await HybridInverter.from_modbus_transport(transport)

        assert inverter.model_family is InverterFamily.EG4_HYBRID
        assert await inverter.set_ac_charge_power(5.0) is True
        client.api.control.write_parameters.assert_awaited_once_with(
            "CE12345678", parameters={66: 50}
        )

    @pytest.mark.asyncio
    async def test_getters_with_the_local_link_down(self) -> None:
        """A HybridTransport asks the portal then, and the getters get their values."""
        registers = {66: 55, 67: 80, 68: 21, 69: 16, 160: 5, 21: 1 << 7}

        async def answer(_serial: str, start_register: int, point_number: int) -> Any:
            addresses = range(start_register, start_register + point_number)
            words = [registers.get(address, 0) for address in addresses]
            return portal_answer(start_register, words, FUNC_AC_CHARGE=True)

        client = MagicMock(login=AsyncMock())
        client.api.control.read_parameters = AsyncMock(side_effect=answer)
        local = MagicMock(serial="CE12345678")
        local.read_parameters = AsyncMock(side_effect=TransportReadError("link down"))
        local.read_named_parameters = AsyncMock(side_effect=TransportReadError("link down"))
        transport = HybridTransport(local, HTTPTransport(client, serial="CE12345678"))
        transport._connected = transport._http._connected = True
        inverter = HybridInverter(
            client=client, serial_number="CE12345678", model="18KPV", transport=transport
        )
        inverter._features.model_family = InverterFamily.EG4_HYBRID

        assert await inverter.get_ac_charge_soc_limits() == {"start_soc": 5, "end_soc": 80}
        settings = await inverter.get_ac_charge_settings()
        assert (settings["power_percent"], settings["soc_limit"]) == (5.5, 80)
        schedule = await inverter.get_ac_charge_schedule(0)
        assert (schedule["start_hour"], schedule["end_hour"]) == (21, 16)

    @pytest.mark.asyncio
    async def test_read_parameters_not_connected(self) -> None:
        """Test parameter read when not connected."""
        client = MagicMock()
        transport = HTTPTransport(client, serial="CE12345678")

        with pytest.raises(TransportConnectionError, match="Transport not connected"):
            await transport.read_parameters(0, 10)

    @pytest.mark.asyncio
    async def test_read_parameters_api_error(self) -> None:
        """Test parameter read with API error."""
        client = MagicMock()
        client.login = AsyncMock()
        client.api.control.read_parameters = AsyncMock(side_effect=LuxpowerAPIError("API error"))

        transport = HTTPTransport(client, serial="CE12345678")
        await transport.connect()

        with pytest.raises(TransportReadError, match="Failed to read parameters"):
            await transport.read_parameters(0, 10)

    @pytest.mark.asyncio
    async def test_write_parameters_success(self) -> None:
        """Test successful parameter write."""
        client = MagicMock()
        client.login = AsyncMock()
        client.api.control.write_parameters = AsyncMock()

        transport = HTTPTransport(client, serial="CE12345678")
        await transport.connect()

        result = await transport.write_parameters({0: 100, 1: 200})

        assert result is True
        client.api.control.write_parameters.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_write_parameters_not_connected(self) -> None:
        """Test parameter write when not connected."""

        client = MagicMock()
        transport = HTTPTransport(client, serial="CE12345678")

        with pytest.raises(TransportConnectionError, match="Transport not connected"):
            await transport.write_parameters({0: 100})

    @pytest.mark.asyncio
    async def test_write_parameters_api_error(self) -> None:
        """Test parameter write with API error."""
        from pylxpweb.transports.exceptions import TransportWriteError

        client = MagicMock()
        client.login = AsyncMock()
        client.api.control.write_parameters = AsyncMock(side_effect=LuxpowerAPIError("API error"))

        transport = HTTPTransport(client, serial="CE12345678")
        await transport.connect()

        with pytest.raises(TransportWriteError, match="Failed to write parameters"):
            await transport.write_parameters({0: 100})

    @pytest.mark.asyncio
    async def test_write_parameters_success_false_raises(self) -> None:
        """A cloud success=false reply raises instead of returning True."""
        from pylxpweb.models import SuccessResponse
        from pylxpweb.transports.exceptions import TransportWriteError

        client = MagicMock()
        client.login = AsyncMock()
        client.api.control.write_parameters = AsyncMock(
            return_value=SuccessResponse(success=False, message="REMOTE_SET_ERROR")
        )

        transport = HTTPTransport(client, serial="CE12345678")
        await transport.connect()

        with pytest.raises(TransportWriteError, match="REMOTE_SET_ERROR"):
            await transport.write_parameters({228: 595})

    @pytest.mark.asyncio
    async def test_write_parameters_value_error_wrapped(self) -> None:
        """A bitfield/unmapped-register ValueError surfaces as TransportWriteError."""
        client = MagicMock()
        client.login = AsyncMock()
        client.api.control.write_parameters = AsyncMock(
            side_effect=ValueError("Register 21 is a bitfield")
        )

        transport = HTTPTransport(client, serial="CE12345678")
        await transport.connect()

        with pytest.raises(TransportWriteError, match="Register 21 is a bitfield"):
            await transport.write_parameters({21: 512})

    @pytest.mark.asyncio
    async def test_write_named_parameters_uses_direct_cloud_operations(self) -> None:
        """Named writes call function/value cloud APIs without a raw RMW."""
        client = MagicMock()
        client.api.control.control_function = AsyncMock(return_value=SuccessResponse(success=True))
        client.api.control.write_parameter = AsyncMock(return_value=SuccessResponse(success=True))
        transport = HTTPTransport(client, serial="CE12345678")
        transport._connected = True

        result = await transport.write_named_parameters(
            {"FUNC_EPS_EN": True, "HOLD_AC_CHARGE_POWER_CMD": 75}
        )

        assert result is True
        client.api.control.control_function.assert_awaited_once_with(
            "CE12345678", "FUNC_EPS_EN", True
        )
        client.api.control.write_parameter.assert_awaited_once_with(
            "CE12345678", "HOLD_AC_CHARGE_POWER_CMD", "75"
        )
        client.api.control.write_parameters.assert_not_called()

    @pytest.mark.asyncio
    async def test_write_named_parameters_rejection_names_parameter(self) -> None:
        """A cloud rejection raises a transport error naming its exact write."""
        client = MagicMock()
        client.api.control.control_function = AsyncMock(
            return_value=SuccessResponse(success=False, message="REMOTE_SET_ERROR")
        )
        transport = HTTPTransport(client, serial="CE12345678")
        transport._connected = True

        with pytest.raises(
            TransportWriteError,
            match=r"CE12345678.*FUNC_EPS_EN.*REMOTE_SET_ERROR",
        ):
            await transport.write_named_parameters({"FUNC_EPS_EN": True})

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("error", "expected_type"),
        [
            pytest.param(ValueError("bad value"), TransportWriteError, id="value"),
            pytest.param(TimeoutError(), TransportTimeoutError, id="timeout"),
            pytest.param(LuxpowerAPIError("API error"), TransportWriteError, id="api"),
        ],
    )
    async def test_write_named_parameters_wraps_cloud_errors(
        self,
        error: Exception,
        expected_type: type[Exception],
    ) -> None:
        """Named writes retain the HTTP transport's timeout/write contract."""
        client = MagicMock()
        client.api.control.write_parameter = AsyncMock(side_effect=error)
        transport = HTTPTransport(client, serial="CE12345678")
        transport._connected = True

        with pytest.raises(expected_type, match="CE12345678"):
            await transport.write_named_parameters({"HOLD_AC_CHARGE_POWER_CMD": 75})


class TestCloudSohUnreportedIsNone:
    """Cloud batteryArray SOH 0/absent surfaces as None, not a fabricated 100.

    Regression tests for issue #309 on the HTTP transport path: hybrid mode
    must not report a fabricated 100 from the cloud baseline where the local
    transport reports the same battery as unreported.
    """

    @staticmethod
    def _mock_battery_module(soh: int | None) -> MagicMock:
        bat = MagicMock()
        bat.batIndex = 0
        bat.batterySn = "BAT001"
        bat.totalVoltage = 5305  # /100 -> 53.05 V
        bat.current = 155  # /10 -> 15.5 A
        bat.soc = 85
        bat.soh = soh
        bat.batMaxCellTemp = 250  # /10 -> 25.0 C
        bat.batMinCellTemp = 240
        bat.currentFullCapacity = 100
        bat.currentRemainCapacity = 85
        bat.cycleCnt = 150
        bat.batMinCellVoltage = 3317  # /1000
        bat.batMaxCellVoltage = 3364
        return bat

    @pytest.mark.parametrize(
        ("cloud_soh", "expected_soh"),
        [(0, None), (None, None), (100, 100), (1, 1)],
    )
    @pytest.mark.asyncio
    @pytest.mark.parametrize("soc,remaining", [(None, None), (0, 0), (85, 85)])
    async def test_battery_array_soh(
        self,
        cloud_soh: int | None,
        expected_soh: int | None,
        soc: int | None,
        remaining: int | None,
    ) -> None:
        client = MagicMock()
        client.login = AsyncMock()

        mock_battery = MagicMock()
        mock_battery.vBat = 530
        mock_battery.soc = 85
        mock_battery.pCharge = 500
        mock_battery.pDisCharge = 0
        mock_battery.maxBatteryCharge = 100
        mock_battery.currentBatteryCharge = 85.0
        mock_battery.totalNumber = 1
        module = self._mock_battery_module(cloud_soh)
        module.soc = soc
        module.currentRemainCapacity = remaining
        mock_battery.batteryArray = [module]

        client.api.devices.get_battery_info = AsyncMock(return_value=mock_battery)

        transport = HTTPTransport(client, serial="CE12345678")
        await transport.connect()

        bank = await transport.read_battery()

        assert bank is not None
        assert len(bank.batteries) == 1
        assert bank.batteries[0].soc == soc
        assert bank.batteries[0].current_capacity == remaining
        assert bank.batteries[0].soh == expected_soh
