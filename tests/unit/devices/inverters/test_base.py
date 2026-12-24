"""Unit tests for BaseInverter abstract class."""

from __future__ import annotations

import asyncio
from datetime import datetime
from unittest.mock import AsyncMock, Mock, patch

import pytest

from pylxpweb import LuxpowerClient
from pylxpweb.devices.inverters.base import BaseInverter
from pylxpweb.devices.inverters.hybrid import HybridInverter
from pylxpweb.devices.models import DeviceInfo, Entity
from pylxpweb.exceptions import LuxpowerAPIError, LuxpowerConnectionError, LuxpowerDeviceError
from pylxpweb.models import EnergyInfo, InverterRuntime, SuccessResponse
from pylxpweb.transports.http import HTTPTransport
from pylxpweb.transports.hybrid import HybridTransport
from pylxpweb.transports.modbus import ModbusTransport


class ConcreteInverter(BaseInverter):
    """Concrete implementation for testing."""

    def to_entities(self) -> list[Entity]:
        """Generate test entities."""
        return [
            Entity(
                unique_id=f"{self.serial_number}_test",
                name=f"{self.model} Test",
                value=42,
            )
        ]


@pytest.fixture
def mock_client() -> LuxpowerClient:
    """Create a mock client for testing."""
    client = Mock(spec=LuxpowerClient)
    client.api = Mock()
    client.api.inverters = Mock()
    client.api.batteries = Mock()
    return client


@pytest.fixture
def sample_runtime() -> InverterRuntime:
    """Create sample runtime data from actual API response."""
    import json
    from pathlib import Path

    # Load sample runtime data from test samples
    sample_path = Path(__file__).parent / "samples" / "runtime_1234E56789.json"
    with open(sample_path) as f:
        data = json.load(f)
    return InverterRuntime.model_validate(data)


@pytest.fixture
def sample_energy() -> EnergyInfo:
    """Create sample energy data."""
    return EnergyInfo(
        success=True,
        serialNum="1234567890",
        soc=85,
        todayYielding=255,  # 25.5 kWh (raw API value in 0.1 kWh units)
        todayCharging=100,
        todayDischarging=80,
        todayImport=50,
        todayExport=30,
        todayUsage=150,
        totalYielding=50000,  # 5000 kWh (raw API value in 0.1 kWh units)
        totalCharging=20000,
        totalDischarging=18000,
        totalImport=10000,
        totalExport=8000,
        totalUsage=30000,
    )


@pytest.fixture
def sample_battery_info():
    """Load sample battery info data."""
    import json
    from pathlib import Path

    from pylxpweb.models import BatteryInfo

    sample_path = Path(__file__).parents[1] / "batteries" / "samples" / "battery_1234E56789.json"
    with open(sample_path) as f:
        data = json.load(f)
    return BatteryInfo.model_validate(data)


class TestBaseInverterInitialization:
    """Test BaseInverter initialization."""

    def test_inverter_initialization(self, mock_client: LuxpowerClient) -> None:
        """Test inverter constructor."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        assert inverter.serial_number == "1234567890"
        assert inverter.model == "TestModel"
        assert inverter._client is mock_client
        assert inverter._runtime is None
        assert inverter._energy is None
        assert inverter._battery_bank is None

    def test_cannot_instantiate_base_inverter_directly(self, mock_client: LuxpowerClient) -> None:
        """Test that BaseInverter cannot be instantiated directly."""
        with pytest.raises(TypeError, match="Can't instantiate abstract class"):
            BaseInverter(  # type: ignore
                client=mock_client, serial_number="1234567890", model="TestModel"
            )


class TestInverterRefresh:
    """Test inverter refresh functionality."""

    @pytest.mark.asyncio
    async def test_refresh_fetches_runtime_and_energy(
        self,
        mock_client: LuxpowerClient,
        sample_runtime: InverterRuntime,
        sample_energy: EnergyInfo,
        sample_battery_info,
    ) -> None:
        """Test refresh fetches runtime, energy, and battery data."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        # Mock API responses
        mock_client.api.devices.get_inverter_runtime = AsyncMock(return_value=sample_runtime)
        mock_client.api.devices.get_inverter_energy = AsyncMock(return_value=sample_energy)
        mock_client.api.devices.get_battery_info = AsyncMock(return_value=sample_battery_info)

        # Refresh
        await inverter.refresh()

        # Verify API calls
        mock_client.api.devices.get_inverter_runtime.assert_called_once_with("1234567890")
        mock_client.api.devices.get_inverter_energy.assert_called_once_with("1234567890")
        mock_client.api.devices.get_battery_info.assert_called_once_with("1234567890")

        # Verify data stored
        assert inverter._runtime is sample_runtime
        assert inverter._energy is sample_energy
        assert inverter._battery_bank is not None
        assert len(inverter._battery_bank.batteries) == 3  # Sample has 3 batteries
        assert inverter._last_refresh is not None

    @pytest.mark.asyncio
    async def test_refresh_handles_runtime_error(
        self, mock_client: LuxpowerClient, sample_energy: EnergyInfo, sample_battery_info
    ) -> None:
        """Test refresh handles runtime API error gracefully."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        # Mock runtime error, energy and battery success
        mock_client.api.devices.get_inverter_runtime = AsyncMock(side_effect=Exception("API Error"))
        mock_client.api.devices.get_inverter_energy = AsyncMock(return_value=sample_energy)
        mock_client.api.devices.get_battery_info = AsyncMock(return_value=sample_battery_info)

        await inverter.refresh()

        # Runtime should be None (error), energy and batteries should be set
        assert inverter._runtime is None
        assert inverter._energy is sample_energy
        assert inverter._battery_bank is not None
        assert len(inverter._battery_bank.batteries) == 3

    @pytest.mark.asyncio
    async def test_refresh_handles_energy_error(
        self, mock_client: LuxpowerClient, sample_runtime: InverterRuntime, sample_battery_info
    ) -> None:
        """Test refresh handles energy API error gracefully."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        # Mock runtime success, energy error, battery success
        mock_client.api.devices.get_inverter_runtime = AsyncMock(return_value=sample_runtime)
        mock_client.api.devices.get_inverter_energy = AsyncMock(side_effect=Exception("API Error"))
        mock_client.api.devices.get_battery_info = AsyncMock(return_value=sample_battery_info)

        await inverter.refresh()

        # Runtime and batteries should be set, energy should be None (error)
        assert inverter._runtime is sample_runtime
        assert inverter._energy is None
        assert inverter._battery_bank is not None
        assert len(inverter._battery_bank.batteries) == 3


class TestCombinedTransportRefresh:
    """Test combined transport refresh path (read_all_input_data)."""

    @pytest.mark.asyncio
    async def test_refresh_uses_combined_read_when_transport_supports_it(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Test that refresh uses read_all_input_data when available on transport."""
        from pylxpweb.transports.data import (
            BatteryBankData,
            InverterEnergyData,
            InverterRuntimeData,
        )

        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        mock_runtime = Mock(spec=InverterRuntimeData)
        mock_energy = Mock(spec=InverterEnergyData)
        mock_energy.lifetime_energy_values.return_value = {}
        mock_energy.daily_energy_values.return_value = {}
        mock_battery = Mock(spec=BatteryBankData)
        mock_battery.battery_count = 2

        # Create a transport mock with read_all_input_data
        mock_transport = AsyncMock()
        mock_transport.read_all_input_data = AsyncMock(
            return_value=(mock_runtime, mock_energy, mock_battery)
        )
        inverter._transport = mock_transport

        await inverter.refresh(force=True)

        # Should use combined read, not individual reads
        mock_transport.read_all_input_data.assert_awaited_once()
        mock_transport.read_runtime.assert_not_awaited()
        mock_transport.read_energy.assert_not_awaited()
        mock_transport.read_battery.assert_not_awaited()

        # All data should be stored
        assert inverter._transport_runtime is mock_runtime
        assert inverter._transport_energy is mock_energy
        assert inverter._transport_battery is mock_battery

    @pytest.mark.asyncio
    async def test_refresh_falls_back_when_transport_lacks_combined_read(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Test that refresh uses individual reads when transport lacks read_all_input_data."""
        from pylxpweb.transports.data import InverterEnergyData, InverterRuntimeData

        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        mock_runtime = Mock(spec=InverterRuntimeData)
        mock_energy = Mock(spec=InverterEnergyData)

        # Create a transport mock WITHOUT read_all_input_data
        mock_transport = AsyncMock(spec=["read_runtime", "read_energy", "read_battery"])
        mock_transport.read_runtime = AsyncMock(return_value=mock_runtime)
        mock_transport.read_energy = AsyncMock(return_value=mock_energy)
        mock_transport.read_battery = AsyncMock(return_value=None)
        inverter._transport = mock_transport

        await inverter.refresh(force=True)

        # Should fall back to individual reads
        mock_transport.read_runtime.assert_awaited_once()
        mock_transport.read_energy.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_combined_read_error_handled_gracefully(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Test that combined read errors are handled without crashing."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        mock_transport = AsyncMock()
        mock_transport.read_all_input_data = AsyncMock(side_effect=Exception("Modbus timeout"))
        inverter._transport = mock_transport

        # Should not raise
        await inverter.refresh(force=True)

        # Data should remain None (no crash)
        assert inverter._transport_runtime is None

    @pytest.mark.asyncio
    async def test_combined_read_still_fetches_parameters_separately(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Test that parameters are fetched separately even with combined input read."""
        from pylxpweb.transports.data import (
            BatteryBankData,
            InverterEnergyData,
            InverterRuntimeData,
        )

        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        mock_runtime = Mock(spec=InverterRuntimeData)
        mock_energy = Mock(spec=InverterEnergyData)
        mock_battery = Mock(spec=BatteryBankData)
        mock_battery.battery_count = 0

        mock_transport = AsyncMock()
        mock_transport.read_all_input_data = AsyncMock(
            return_value=(mock_runtime, mock_energy, mock_battery)
        )
        mock_transport.read_parameters = AsyncMock(return_value={0: 100})
        mock_transport.read_named_parameters = AsyncMock(return_value={"param": 42})
        inverter._transport = mock_transport

        await inverter.refresh(force=True, include_parameters=True)

        # Combined read for input data
        mock_transport.read_all_input_data.assert_awaited_once()
        # Parameters fetched separately (via _fetch_parameters which calls read_parameters)
        # The _fetch_parameters path uses read_named_parameters for transport
        assert inverter._transport_runtime is mock_runtime


class TestTransportBatterySuccessStamp:
    """_battery_cache_time is a success signal, not an attempt log.

    read_battery() deliberately returns None on a failed/short BMS block read
    (eg4_web_monitor#261).  eg4_web_monitor's device-removal completeness
    check (its PR #489) reads _battery_cache_time as "a battery fetch has
    genuinely succeeded" — an attempt-stamped clock would let a cold-restart
    battery-read outage masquerade as a confirmed empty bank and authorize
    deleting live battery module devices.  The TTL gate rides the separate
    attempt stamp so polling cadence is unchanged.
    """

    def _inverter_with_battery_read(
        self, mock_client: LuxpowerClient, read_battery: AsyncMock
    ) -> ConcreteInverter:
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )
        mock_transport = AsyncMock(spec=["read_runtime", "read_energy", "read_battery"])
        mock_transport.read_runtime = AsyncMock(return_value=None)
        mock_transport.read_energy = AsyncMock(return_value=None)
        mock_transport.read_battery = read_battery
        inverter._transport = mock_transport
        return inverter

    @pytest.mark.asyncio
    async def test_none_read_stamps_attempt_but_not_success(
        self, mock_client: LuxpowerClient
    ) -> None:
        """A None battery read must not stamp the success clock."""
        inverter = self._inverter_with_battery_read(mock_client, AsyncMock(return_value=None))

        await inverter._fetch_battery()

        assert inverter._battery_cache_time is None
        assert inverter._battery_read_attempt_time is not None

    @pytest.mark.asyncio
    async def test_none_read_keeps_polling_cadence(self, mock_client: LuxpowerClient) -> None:
        """A perpetually-None bank (no-BMS secondary) is still TTL-gated."""
        read_battery = AsyncMock(return_value=None)
        inverter = self._inverter_with_battery_read(mock_client, read_battery)

        await inverter.refresh(force=True)
        assert read_battery.await_count == 1

        # Immediately after, the attempt stamp is fresh: an unforced refresh
        # must not re-read the battery block even though no success was ever
        # recorded.
        await inverter.refresh()
        assert read_battery.await_count == 1

    @pytest.mark.asyncio
    async def test_successful_read_stamps_success(self, mock_client: LuxpowerClient) -> None:
        """A delivered battery bank stamps the success clock."""
        from pylxpweb.transports.data import BatteryBankData

        mock_battery = Mock(spec=BatteryBankData)
        mock_battery.is_corrupt = Mock(return_value=False)
        mock_battery.battery_count = 2
        inverter = self._inverter_with_battery_read(
            mock_client, AsyncMock(return_value=mock_battery)
        )

        with (
            patch.object(inverter, "_fetch_battery_metadata", AsyncMock()),
            patch.object(inverter, "_apply_battery_metadata", Mock()),
        ):
            await inverter._fetch_battery()

        assert inverter._transport_battery is mock_battery
        assert inverter._battery_cache_time is not None
        assert inverter._battery_read_attempt_time is not None

    @pytest.mark.asyncio
    async def test_corrupt_read_stamps_neither(self, mock_client: LuxpowerClient) -> None:
        """A corrupt read keeps both clocks unset so the next cycle retries."""
        from pylxpweb.transports.data import BatteryBankData

        mock_battery = Mock(spec=BatteryBankData)
        mock_battery.is_corrupt = Mock(return_value=True)
        inverter = self._inverter_with_battery_read(
            mock_client, AsyncMock(return_value=mock_battery)
        )
        inverter.validate_data = True

        await inverter._fetch_battery()

        assert inverter._battery_cache_time is None
        assert inverter._battery_read_attempt_time is None
        assert inverter._transport_battery is None


class TestInverterDeviceInfo:
    """Test inverter device info generation."""

    def test_to_device_info(
        self, mock_client: LuxpowerClient, sample_runtime: InverterRuntime
    ) -> None:
        """Test device info generation."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )
        inverter._runtime = sample_runtime

        device_info = inverter.to_device_info()

        assert isinstance(device_info, DeviceInfo)
        assert device_info.name == "TestModel 1234567890"
        assert device_info.manufacturer == "EG4/Luxpower"
        assert device_info.model == "TestModel"
        # Sample data has fwCode="FAAB-2122"
        assert device_info.sw_version == "FAAB-2122"
        assert ("pylxpweb", "inverter_1234567890") in device_info.identifiers

    def test_to_device_info_without_runtime(self, mock_client: LuxpowerClient) -> None:
        """Test device info without runtime data."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        device_info = inverter.to_device_info()

        assert device_info.sw_version is None


class TestInverterProperties:
    """Test inverter convenience properties."""

    def test_model_property_with_valid_model(self, mock_client: LuxpowerClient) -> None:
        """Test model property returns the model set during initialization."""
        inverter = ConcreteInverter(client=mock_client, serial_number="1234567890", model="18KPV")
        assert inverter.model == "18KPV"

    def test_model_property_with_flexboss_model(self, mock_client: LuxpowerClient) -> None:
        """Test model property with FlexBOSS model name."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="FlexBOSS21"
        )
        assert inverter.model == "FlexBOSS21"

    def test_model_property_with_empty_string(self, mock_client: LuxpowerClient) -> None:
        """Test model property returns 'Unknown' when model is empty string."""
        inverter = ConcreteInverter(client=mock_client, serial_number="1234567890", model="")
        assert inverter.model == "Unknown"

    def test_model_property_with_unknown(self, mock_client: LuxpowerClient) -> None:
        """Test model property with 'Unknown' model."""
        inverter = ConcreteInverter(client=mock_client, serial_number="1234567890", model="Unknown")
        # Should return "Unknown" as-is since it's a valid string
        assert inverter.model == "Unknown"

    def test_model_property_not_affected_by_runtime(
        self, mock_client: LuxpowerClient, sample_runtime: InverterRuntime
    ) -> None:
        """Test model property is not affected by runtime.modelText (which is hex code)."""
        inverter = ConcreteInverter(client=mock_client, serial_number="1234567890", model="18KPV")
        inverter._runtime = sample_runtime

        # Model should remain "18KPV" regardless of runtime.modelText (which is "0x1098600")
        assert inverter.model == "18KPV"
        # Verify runtime has modelText (just to confirm test setup)
        assert sample_runtime.modelText == "0x1098600"

    def test_has_data_with_runtime(
        self, mock_client: LuxpowerClient, sample_runtime: InverterRuntime
    ) -> None:
        """Test has_data returns True when runtime available."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )
        inverter._runtime = sample_runtime

        assert inverter.has_data is True

    def test_has_data_without_runtime(self, mock_client: LuxpowerClient) -> None:
        """Test has_data returns False when no runtime."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        assert inverter.has_data is False

    def test_power_output_cloud_reads_pload170(
        self, mock_client: LuxpowerClient, sample_runtime: InverterRuntime
    ) -> None:
        """Cloud-only power_output reads pLoad170 (reg 170 mirror), not pinv."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )
        sample_runtime.pLoad170 = 2365
        inverter._runtime = sample_runtime

        # Sample has pinv=0; pLoad170 must win (eg4-9e4 load-output semantics)
        assert inverter.power_output == 2365.0

    def test_power_output_cloud_none_when_pload170_absent(
        self, mock_client: LuxpowerClient, sample_runtime: InverterRuntime
    ) -> None:
        """Older cloud payloads without pLoad170 yield None (not pinv)."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )
        inverter._runtime = sample_runtime

        # runtime_1234E56789.json predates pLoad170 — field defaults to None
        assert sample_runtime.pLoad170 is None
        assert inverter.power_output is None

    def test_power_output_transport_reads_reg170(self, mock_client: LuxpowerClient) -> None:
        """Transport-attached power_output reads output_power (reg 170)."""
        from pylxpweb.transports.data import InverterRuntimeData

        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )
        inverter._transport_runtime = InverterRuntimeData(
            inverter_power=2453.0, output_power=2395.0
        )

        # Must be reg 170 Pload, NOT reg 16 Pinv (eg4-9e4)
        assert inverter.power_output == 2395.0

    def test_power_output_without_data(self, mock_client: LuxpowerClient) -> None:
        """Test power_output returns None without data."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        assert inverter.power_output is None

    def test_total_energy_today(
        self, mock_client: LuxpowerClient, sample_energy: EnergyInfo
    ) -> None:
        """Test total_energy_today property."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )
        inverter._energy = sample_energy

        assert inverter.total_energy_today == 25.5

    def test_total_energy_today_without_data(self, mock_client: LuxpowerClient) -> None:
        """Test total_energy_today returns None without data."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        assert inverter.total_energy_today is None

    def test_total_energy_lifetime(
        self, mock_client: LuxpowerClient, sample_energy: EnergyInfo
    ) -> None:
        """Test total_energy_lifetime property."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )
        inverter._energy = sample_energy

        assert inverter.total_energy_lifetime == 5000.0

    def test_total_energy_lifetime_without_data(self, mock_client: LuxpowerClient) -> None:
        """Test total_energy_lifetime returns None without data."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        assert inverter.total_energy_lifetime is None

    def test_battery_soc(
        self, mock_client: LuxpowerClient, sample_runtime: InverterRuntime
    ) -> None:
        """Test battery_soc property."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )
        inverter._runtime = sample_runtime

        # Sample data has soc=73
        assert inverter.battery_soc == 73

    def test_battery_soc_without_data(self, mock_client: LuxpowerClient) -> None:
        """Test battery_soc returns None without data."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        assert inverter.battery_soc is None

    def test_energy_today_charging(
        self, mock_client: LuxpowerClient, sample_energy: EnergyInfo
    ) -> None:
        """Test energy_today_charging property."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )
        inverter._energy = sample_energy

        # todayCharging=100 → 10.0 kWh (÷10)
        assert inverter.energy_today_charging == 10.0

    def test_energy_today_discharging(
        self, mock_client: LuxpowerClient, sample_energy: EnergyInfo
    ) -> None:
        """Test energy_today_discharging property."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )
        inverter._energy = sample_energy

        # todayDischarging=80 → 8.0 kWh (÷10)
        assert inverter.energy_today_discharging == 8.0

    def test_energy_today_import(
        self, mock_client: LuxpowerClient, sample_energy: EnergyInfo
    ) -> None:
        """Test energy_today_import property."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )
        inverter._energy = sample_energy

        # todayImport=50 → 5.0 kWh (÷10)
        assert inverter.energy_today_import == 5.0

    def test_energy_today_export(
        self, mock_client: LuxpowerClient, sample_energy: EnergyInfo
    ) -> None:
        """Test energy_today_export property."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )
        inverter._energy = sample_energy

        # todayExport=30 → 3.0 kWh (÷10)
        assert inverter.energy_today_export == 3.0

    def test_energy_today_usage(
        self, mock_client: LuxpowerClient, sample_energy: EnergyInfo
    ) -> None:
        """Test energy_today_usage property."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )
        inverter._energy = sample_energy

        # todayUsage=150 → 15.0 kWh (÷10)
        assert inverter.energy_today_usage == 15.0

    def test_energy_lifetime_charging(
        self, mock_client: LuxpowerClient, sample_energy: EnergyInfo
    ) -> None:
        """Test energy_lifetime_charging property."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )
        inverter._energy = sample_energy

        # totalCharging=20000 → 2000.0 kWh (÷10)
        assert inverter.energy_lifetime_charging == 2000.0

    def test_energy_lifetime_discharging(
        self, mock_client: LuxpowerClient, sample_energy: EnergyInfo
    ) -> None:
        """Test energy_lifetime_discharging property."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )
        inverter._energy = sample_energy

        # totalDischarging=18000 → 1800.0 kWh (÷10)
        assert inverter.energy_lifetime_discharging == 1800.0

    def test_energy_lifetime_import(
        self, mock_client: LuxpowerClient, sample_energy: EnergyInfo
    ) -> None:
        """Test energy_lifetime_import property."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )
        inverter._energy = sample_energy

        # totalImport=10000 → 1000.0 kWh (÷10)
        assert inverter.energy_lifetime_import == 1000.0

    def test_energy_lifetime_export(
        self, mock_client: LuxpowerClient, sample_energy: EnergyInfo
    ) -> None:
        """Test energy_lifetime_export property."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )
        inverter._energy = sample_energy

        # totalExport=8000 → 800.0 kWh (÷10)
        assert inverter.energy_lifetime_export == 800.0

    def test_energy_lifetime_usage(
        self, mock_client: LuxpowerClient, sample_energy: EnergyInfo
    ) -> None:
        """Test energy_lifetime_usage property."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )
        inverter._energy = sample_energy

        # totalUsage=30000 → 3000.0 kWh (÷10)
        assert inverter.energy_lifetime_usage == 3000.0

    def test_all_energy_properties_without_data(self, mock_client: LuxpowerClient) -> None:
        """Test all energy properties return None without data."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        # Today's energy
        assert inverter.energy_today_charging is None
        assert inverter.energy_today_discharging is None
        assert inverter.energy_today_import is None
        assert inverter.energy_today_export is None
        assert inverter.energy_today_usage is None

        # Lifetime energy
        assert inverter.energy_lifetime_charging is None
        assert inverter.energy_lifetime_discharging is None
        assert inverter.energy_lifetime_import is None
        assert inverter.energy_lifetime_export is None
        assert inverter.energy_lifetime_usage is None


class TestInverterBatteries:
    """Test inverter battery bank management."""

    def test_battery_bank_initialization(self, mock_client: LuxpowerClient) -> None:
        """Test battery_bank is initialized as None."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        assert inverter._battery_bank is None

    def test_battery_bank_can_be_populated(self, mock_client: LuxpowerClient) -> None:
        """Test battery_bank can be populated."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        # Add mock battery bank
        battery_bank = Mock()
        battery_bank.batteries = [Mock(), Mock()]
        inverter._battery_bank = battery_bank

        assert inverter._battery_bank is battery_bank
        assert len(inverter._battery_bank.batteries) == 2


class TestInverterControlOperations:
    """Test inverter control operations (universal controls)."""

    @pytest.mark.asyncio
    async def test_read_parameters(self, mock_client: LuxpowerClient) -> None:
        """Test reading inverter parameters."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        # Mock control API
        mock_client.api.control = Mock()
        mock_response = Mock()
        mock_response.parameters = {"reg_21": 512, "FUNC_SET_TO_STANDBY": True}
        mock_client.api.control.read_parameters = AsyncMock(return_value=mock_response)

        # Read parameters
        params = await inverter.read_parameters(21, 1)

        # Verify API call
        mock_client.api.control.read_parameters.assert_called_once_with("1234567890", 21, 1)

        # Verify returned data
        assert params == {"reg_21": 512, "FUNC_SET_TO_STANDBY": True}

    @pytest.mark.asyncio
    async def test_write_parameters(self, mock_client: LuxpowerClient) -> None:
        """Test writing inverter parameters."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        # Mock control API
        mock_client.api.control = Mock()
        mock_response = Mock()
        mock_response.success = True
        mock_client.api.control.write_parameters = AsyncMock(return_value=mock_response)

        # Write parameters
        result = await inverter.write_parameters({21: 512})

        # Verify API call
        mock_client.api.control.write_parameters.assert_called_once_with("1234567890", {21: 512})

        # Verify success
        assert result is True

    @pytest.mark.asyncio
    async def test_write_parameters_cloud_value_error_returns_false(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Bitfield/unmapped ValueError from the cloud endpoint degrades to
        False (the method's bool contract, mirroring the transport branch)
        instead of crashing callers like set_standby_mode."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        mock_client.api.control = Mock()
        mock_client.api.control.write_parameters = AsyncMock(
            side_effect=ValueError("Register 21 is a bitfield")
        )

        result = await inverter.write_parameters({21: 512})

        assert result is False

    @pytest.mark.asyncio
    async def test_set_standby_mode_to_standby(self, mock_client: LuxpowerClient) -> None:
        """Test setting inverter to standby mode."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        # Mock control API - cloud mode drives the named function-control bit
        mock_client.api.control = Mock()
        mock_response = Mock()
        mock_response.success = True
        mock_client.api.control.control_function = AsyncMock(return_value=mock_response)

        # Set to standby (bit 9 → 0, i.e. disable the "power on" named bit)
        result = await inverter.set_standby_mode(True)

        mock_client.api.control.control_function.assert_called_once_with(
            "1234567890", "FUNC_SET_TO_STANDBY", False
        )

        assert result is True

    @pytest.mark.asyncio
    async def test_set_standby_mode_to_power_on(self, mock_client: LuxpowerClient) -> None:
        """Test powering on inverter from standby."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        # Mock control API - cloud mode drives the named function-control bit
        mock_client.api.control = Mock()
        mock_response = Mock()
        mock_response.success = True
        mock_client.api.control.control_function = AsyncMock(return_value=mock_response)

        # Power on (bit 9 → 1, i.e. enable the "power on" named bit)
        result = await inverter.set_standby_mode(False)

        mock_client.api.control.control_function.assert_called_once_with(
            "1234567890", "FUNC_SET_TO_STANDBY", True
        )

        assert result is True

    @pytest.mark.asyncio
    async def test_set_standby_mode_transport_write_failure_raises(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Transport-mode Modbus write failure raises LuxpowerDeviceError.

        Consistent with every other register-bit control operation (which go
        through the same _write_modbus_register helper). The pre-refactor
        deprecated write path returned False here; the loud failure is the
        library's control-op convention.
        """
        transport = Mock()
        transport.write_named_parameters = AsyncMock(return_value=False)
        inverter = ConcreteInverter(
            client=mock_client,
            serial_number="1234567890",
            model="TestModel",
            transport=transport,
        )

        with pytest.raises(LuxpowerDeviceError, match="requires a successful Modbus write"):
            await inverter.set_standby_mode(True)

        transport.write_named_parameters.assert_awaited_once_with({"FUNC_SET_TO_STANDBY": False})

    @pytest.mark.asyncio
    async def test_get_battery_soc_limits(self, mock_client: LuxpowerClient) -> None:
        """Test reading battery SOC limits."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        # Set cached parameters
        inverter.parameters = {
            "HOLD_DISCHG_CUT_OFF_SOC_EOD": 15,
            "HOLD_SOC_LOW_LIMIT_EPS_DISCHG": 20,
        }

        # Get SOC limits from property
        limits = inverter.battery_soc_limits

        # Verify returned data
        assert limits == {"on_grid_limit": 15, "off_grid_limit": 20}

        # One of them missing: the other one is still there
        inverter.parameters = {"HOLD_SOC_LOW_LIMIT_EPS_DISCHG": 0}
        assert inverter.battery_soc_limits == {"on_grid_limit": None, "off_grid_limit": 0}

        inverter.parameters = None
        assert inverter.battery_soc_limits is None

    @pytest.mark.parametrize(
        ("name", "key"),
        [
            ("ac_charge_power_limit", "HOLD_AC_CHARGE_POWER_CMD"),
            ("pv_charge_power_limit", "HOLD_FORCED_CHG_POWER_CMD"),
            ("battery_charge_current_limit", "HOLD_LEAD_ACID_CHARGE_RATE"),
            ("battery_discharge_current_limit", "HOLD_LEAD_ACID_DISCHARGE_RATE"),
            ("discharge_recovery_lag_soc", "HOLD_DISCHG_RECOVERY_LAG_SOC"),
            ("discharge_recovery_lag_volt", "HOLD_DISCHG_RECOVERY_LAG_VOLT"),
            ("quick_charge_minute", "SNA_HOLD_QUICK_CHARGE_MINUTE"),
        ],
    )
    def test_missing_parameter_is_none_and_not_zero(
        self, mock_client: LuxpowerClient, name: str, key: str
    ) -> None:
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )
        inverter._features.discharge_recovery_hysteresis = True
        inverter._features.quick_charge_minute = True

        inverter.parameters = {"HOLD_OTHER": 1}
        assert getattr(inverter, name) is None
        inverter.parameters = {key: 0}
        assert getattr(inverter, name) == 0
        inverter.parameters = {key: "20"}
        assert getattr(inverter, name) == (2.0 if name.endswith("lag_volt") else 20)

    @pytest.mark.asyncio
    async def test_set_battery_soc_limits_both(self, mock_client: LuxpowerClient) -> None:
        """Test setting both SOC limits."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        # Mock control API
        mock_client.api.control = Mock()
        mock_response = Mock()
        mock_response.success = True
        mock_client.api.control.write_parameter = AsyncMock(return_value=mock_response)

        # Set both limits
        result = await inverter.set_battery_soc_limits(on_grid_limit=20, off_grid_limit=15)

        # Verify API calls (two separate calls for two parameters)
        assert mock_client.api.control.write_parameter.call_count == 2
        calls = mock_client.api.control.write_parameter.call_args_list
        assert calls[0][0] == ("1234567890", "HOLD_DISCHG_CUT_OFF_SOC_EOD", "20")
        assert calls[1][0] == ("1234567890", "HOLD_SOC_LOW_LIMIT_EPS_DISCHG", "15")

        assert result is True
        mock_client.invalidate_cache_for_device.assert_called_once_with("1234567890")

    @pytest.mark.asyncio
    async def test_set_battery_soc_limits_invalid_off_grid_writes_nothing(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Both inputs are validated BEFORE any I/O: an invalid off-grid value
        must not let the (valid) on-grid write land first."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )
        mock_client.api.control = Mock()
        mock_client.api.control.write_parameter = AsyncMock()

        with pytest.raises(ValueError, match="off_grid_limit"):
            await inverter.set_battery_soc_limits(on_grid_limit=95, off_grid_limit=101)

        mock_client.api.control.write_parameter.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_set_battery_soc_limits_partial_failure_still_invalidates_cache(
        self, mock_client: LuxpowerClient
    ) -> None:
        """A pair where one write fails returns False but still marks the
        parameter cache stale, so the next refresh re-reads the applied half."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )
        ok, failed = Mock(), Mock()
        ok.success, failed.success = True, False
        mock_client.api.control = Mock()
        mock_client.api.control.write_parameter = AsyncMock(side_effect=[ok, failed])
        with patch.object(inverter, "_invalidate_parameters_cache") as invalidate:
            result = await inverter.set_battery_soc_limits(on_grid_limit=20, off_grid_limit=15)

        assert result is False
        invalidate.assert_called_once()
        mock_client.invalidate_cache_for_device.assert_called_once_with("1234567890")

    @pytest.mark.asyncio
    async def test_set_battery_soc_limits_no_args_writes_nothing_and_keeps_cache(
        self, mock_client: LuxpowerClient
    ) -> None:
        """No limits requested -> no write attempted -> the cache is NOT marked
        stale (it used to be, as a side effect of the unconditional call)."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )
        mock_client.api.control = Mock()
        mock_client.api.control.write_parameter = AsyncMock()

        with patch.object(inverter, "_invalidate_parameters_cache") as invalidate:
            assert await inverter.set_battery_soc_limits() is True

        mock_client.api.control.write_parameter.assert_not_awaited()
        invalidate.assert_not_called()
        mock_client.invalidate_cache_for_device.assert_not_called()

    @pytest.mark.asyncio
    async def test_set_battery_soc_limits_first_write_raising_still_invalidates_cache(
        self, mock_client: LuxpowerClient
    ) -> None:
        """A write whose response is lost (timeout/disconnect/cancel) may have
        been applied by the device, so the cache is marked stale on ANY
        attempted write, not only on an acknowledged one."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )
        mock_client.api.control = Mock()
        mock_client.api.control.write_parameter = AsyncMock(
            side_effect=LuxpowerConnectionError("lost")
        )

        with (
            patch.object(inverter, "_invalidate_parameters_cache") as invalidate,
            pytest.raises(LuxpowerConnectionError),
        ):
            await inverter.set_battery_soc_limits(on_grid_limit=20)

        invalidate.assert_called_once()
        mock_client.invalidate_cache_for_device.assert_called_once_with("1234567890")

    @pytest.mark.asyncio
    async def test_set_battery_soc_limits_second_write_raising_still_invalidates_cache(
        self, mock_client: LuxpowerClient
    ) -> None:
        """A second write that RAISES still leaves the cache marked stale, so
        the next refresh re-reads the half that landed."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )
        ok = Mock()
        ok.success = True
        mock_client.api.control = Mock()
        mock_client.api.control.write_parameter = AsyncMock(
            side_effect=[ok, LuxpowerAPIError("boom")]
        )

        with (
            patch.object(inverter, "_invalidate_parameters_cache") as invalidate,
            pytest.raises(LuxpowerAPIError),
        ):
            await inverter.set_battery_soc_limits(on_grid_limit=20, off_grid_limit=15)

        invalidate.assert_called_once()
        mock_client.invalidate_cache_for_device.assert_called_once_with("1234567890")

    @pytest.mark.asyncio
    async def test_set_battery_soc_limits_on_grid_only(self, mock_client: LuxpowerClient) -> None:
        """Test setting only on-grid SOC limit."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        # Mock control API
        mock_client.api.control = Mock()
        mock_response = Mock()
        mock_response.success = True
        mock_client.api.control.write_parameter = AsyncMock(return_value=mock_response)

        # Set only on-grid limit
        result = await inverter.set_battery_soc_limits(on_grid_limit=25)

        # Verify API call with parameter name and string value
        mock_client.api.control.write_parameter.assert_called_once_with(
            "1234567890", "HOLD_DISCHG_CUT_OFF_SOC_EOD", "25"
        )

        assert result is True

    @pytest.mark.asyncio
    async def test_set_battery_soc_limits_off_grid_only(self, mock_client: LuxpowerClient) -> None:
        """Test setting only off-grid SOC limit."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        # Mock control API
        mock_client.api.control = Mock()
        mock_response = Mock()
        mock_response.success = True
        mock_client.api.control.write_parameter = AsyncMock(return_value=mock_response)

        # Set only off-grid limit
        result = await inverter.set_battery_soc_limits(off_grid_limit=10)

        # Verify API call with parameter name and string value
        mock_client.api.control.write_parameter.assert_called_once_with(
            "1234567890", "HOLD_SOC_LOW_LIMIT_EPS_DISCHG", "10"
        )

        assert result is True

    @pytest.mark.asyncio
    async def test_set_battery_soc_limits_validation_on_grid_too_low(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Test on-grid SOC limit validation - too low."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        mock_client.api.control.write_parameter = AsyncMock()

        with pytest.raises(ValueError, match="on_grid_limit must be between 0 and 100%"):
            await inverter.set_battery_soc_limits(on_grid_limit=-1)

        mock_client.api.control.write_parameter.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_set_battery_soc_limits_validation_on_grid_too_high(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Test on-grid SOC limit validation - too high."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        mock_client.api.control.write_parameter = AsyncMock()

        with pytest.raises(ValueError, match="on_grid_limit must be between 0 and 100%"):
            await inverter.set_battery_soc_limits(on_grid_limit=101)

        mock_client.api.control.write_parameter.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("limit", [0, 5, 9, 91, 95, 100])
    async def test_set_battery_soc_limits_on_grid_accepts_range(
        self, mock_client: LuxpowerClient, limit: int
    ) -> None:
        """Forward client-accepted bounds to the cloud; device acceptance may differ."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )
        mock_client.api.control = Mock()
        mock_response = Mock()
        mock_response.success = True
        mock_client.api.control.write_parameter = AsyncMock(return_value=mock_response)

        assert await inverter.set_battery_soc_limits(on_grid_limit=limit) is True
        mock_client.api.control.write_parameter.assert_awaited_once_with(
            "1234567890", "HOLD_DISCHG_CUT_OFF_SOC_EOD", str(limit)
        )

    @pytest.mark.asyncio
    async def test_set_battery_soc_limits_validation_off_grid_too_low(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Test off-grid SOC limit validation - too low."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        # Try to set off-grid limit below 0%
        with pytest.raises(ValueError, match="off_grid_limit must be between 0 and 100%"):
            await inverter.set_battery_soc_limits(off_grid_limit=-5)

    @pytest.mark.asyncio
    async def test_set_battery_soc_limits_validation_off_grid_too_high(
        self, mock_client: LuxpowerClient
    ) -> None:
        """Test off-grid SOC limit validation - too high."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        # Try to set off-grid limit above 100%
        with pytest.raises(ValueError, match="off_grid_limit must be between 0 and 100%"):
            await inverter.set_battery_soc_limits(off_grid_limit=105)

    @pytest.mark.asyncio
    async def test_set_ac_charge_soc_limit_accepts_101(self, mock_client: LuxpowerClient) -> None:
        """101% AC charge SOC limit writes reg 67 = 101 (GH eg4_web_monitor#158).

        101 = never stop AC charging (SOC cannot reach 101), used for cell
        balancing. It must be accepted, not rejected as out of range.
        """
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        mock_client.api.control = Mock()
        mock_response = Mock()
        mock_response.success = True
        mock_client.api.control.write_parameter = AsyncMock(return_value=mock_response)

        result = await inverter.set_ac_charge_soc_limit(101)

        mock_client.api.control.write_parameter.assert_called_once_with(
            "1234567890", "HOLD_AC_CHARGE_SOC_LIMIT", "101"
        )
        assert result is True

    @pytest.mark.asyncio
    async def test_set_ac_charge_soc_limit_rejects_102(self, mock_client: LuxpowerClient) -> None:
        """102% is past the 101 cap and must raise (GH eg4_web_monitor#158)."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        with pytest.raises(ValueError, match="must be between 0 and 101%"):
            await inverter.set_ac_charge_soc_limit(102)

    def test_ac_charge_soc_limit_register_max_is_101(self) -> None:
        """Reg 67 metadata allows 101 so a live-101 reading is not out-of-range.

        GH eg4_web_monitor#158: bounding at 100 made the integration read a
        live 101% value back as None (unavailable).
        """
        from pylxpweb.registers.inverter_holding import BY_NAME

        reg = BY_NAME["ac_charge_soc_limit"]
        assert reg.address == 67
        assert reg.min_value == 0
        assert reg.max_value == 101


class TestWorkingModeControls:
    """Test working mode control methods (Issue #16)."""

    @pytest.mark.asyncio
    async def test_enable_ac_charge_mode(self, mock_client: LuxpowerClient) -> None:
        """Test enable_ac_charge_mode method."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        # Mock the control endpoint method
        mock_response = Mock(spec=SuccessResponse)
        mock_response.success = True
        mock_client.api.control.enable_ac_charge_mode = AsyncMock(return_value=mock_response)

        # Enable AC charge mode
        result = await inverter.enable_ac_charge_mode()

        # Verify correct endpoint call
        mock_client.api.control.enable_ac_charge_mode.assert_called_once_with("1234567890")
        assert result is True

    @pytest.mark.asyncio
    async def test_disable_ac_charge_mode(self, mock_client: LuxpowerClient) -> None:
        """Test disable_ac_charge_mode method."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        # Mock the control endpoint method
        mock_response = Mock(spec=SuccessResponse)
        mock_response.success = True
        mock_client.api.control.disable_ac_charge_mode = AsyncMock(return_value=mock_response)

        # Disable AC charge mode
        result = await inverter.disable_ac_charge_mode()

        # Verify correct endpoint call
        mock_client.api.control.disable_ac_charge_mode.assert_called_once_with("1234567890")
        assert result is True

    @pytest.mark.asyncio
    async def test_get_ac_charge_mode_status(self, mock_client: LuxpowerClient) -> None:
        """Test get_ac_charge_mode_status method."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        # Mock the control endpoint method
        mock_client.api.control.get_ac_charge_mode_status = AsyncMock(return_value=True)

        # Get AC charge mode status
        status = await inverter.get_ac_charge_mode_status()

        # Verify correct endpoint call
        mock_client.api.control.get_ac_charge_mode_status.assert_called_once_with("1234567890")
        assert status is True

    @pytest.mark.asyncio
    async def test_enable_pv_charge_priority(self, mock_client: LuxpowerClient) -> None:
        """Test enable_pv_charge_priority method."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        # Mock the control endpoint method
        mock_response = Mock(spec=SuccessResponse)
        mock_response.success = True
        mock_client.api.control.enable_pv_charge_priority = AsyncMock(return_value=mock_response)

        # Enable PV charge priority
        result = await inverter.enable_pv_charge_priority()

        # Verify correct endpoint call
        mock_client.api.control.enable_pv_charge_priority.assert_called_once_with("1234567890")
        assert result is True

    @pytest.mark.asyncio
    async def test_disable_pv_charge_priority(self, mock_client: LuxpowerClient) -> None:
        """Test disable_pv_charge_priority method."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        # Mock the control endpoint method
        mock_response = Mock(spec=SuccessResponse)
        mock_response.success = True
        mock_client.api.control.disable_pv_charge_priority = AsyncMock(return_value=mock_response)

        # Disable PV charge priority
        result = await inverter.disable_pv_charge_priority()

        # Verify correct endpoint call
        mock_client.api.control.disable_pv_charge_priority.assert_called_once_with("1234567890")
        assert result is True

    @pytest.mark.asyncio
    async def test_get_pv_charge_priority_status(self, mock_client: LuxpowerClient) -> None:
        """Test get_pv_charge_priority_status method."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        # Mock the control endpoint method
        mock_client.api.control.get_pv_charge_priority_status = AsyncMock(return_value=True)

        # Get PV charge priority status
        status = await inverter.get_pv_charge_priority_status()

        # Verify correct endpoint call
        mock_client.api.control.get_pv_charge_priority_status.assert_called_once_with("1234567890")
        assert status is True

    @pytest.mark.asyncio
    async def test_enable_forced_discharge(self, mock_client: LuxpowerClient) -> None:
        """Test enable_forced_discharge method."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        # Mock the control endpoint method
        mock_response = Mock(spec=SuccessResponse)
        mock_response.success = True
        mock_client.api.control.enable_forced_discharge = AsyncMock(return_value=mock_response)

        # Enable forced discharge
        result = await inverter.enable_forced_discharge()

        # Verify correct endpoint call
        mock_client.api.control.enable_forced_discharge.assert_called_once_with("1234567890")
        assert result is True

    @pytest.mark.asyncio
    async def test_disable_forced_discharge(self, mock_client: LuxpowerClient) -> None:
        """Test disable_forced_discharge method."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        # Mock the control endpoint method
        mock_response = Mock(spec=SuccessResponse)
        mock_response.success = True
        mock_client.api.control.disable_forced_discharge = AsyncMock(return_value=mock_response)

        # Disable forced discharge
        result = await inverter.disable_forced_discharge()

        # Verify correct endpoint call
        mock_client.api.control.disable_forced_discharge.assert_called_once_with("1234567890")
        assert result is True

    @pytest.mark.asyncio
    async def test_get_forced_discharge_status(self, mock_client: LuxpowerClient) -> None:
        """Test get_forced_discharge_status method."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        # Mock the control endpoint method
        mock_client.api.control.get_forced_discharge_status = AsyncMock(return_value=True)

        # Get forced discharge status
        status = await inverter.get_forced_discharge_status()

        # Verify correct endpoint call
        mock_client.api.control.get_forced_discharge_status.assert_called_once_with("1234567890")
        assert status is True

    @pytest.mark.asyncio
    async def test_enable_peak_shaving_mode(self, mock_client: LuxpowerClient) -> None:
        """Test enable_peak_shaving_mode method."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        # Mock the control endpoint method
        mock_response = Mock(spec=SuccessResponse)
        mock_response.success = True
        mock_client.api.control.enable_peak_shaving_mode = AsyncMock(return_value=mock_response)

        # Enable peak shaving mode
        result = await inverter.enable_peak_shaving_mode()

        # Verify correct endpoint call
        mock_client.api.control.enable_peak_shaving_mode.assert_called_once_with("1234567890")
        assert result is True

    @pytest.mark.asyncio
    async def test_disable_peak_shaving_mode(self, mock_client: LuxpowerClient) -> None:
        """Test disable_peak_shaving_mode method."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        # Mock the control endpoint method
        mock_response = Mock(spec=SuccessResponse)
        mock_response.success = True
        mock_client.api.control.disable_peak_shaving_mode = AsyncMock(return_value=mock_response)

        # Disable peak shaving mode
        result = await inverter.disable_peak_shaving_mode()

        # Verify correct endpoint call
        mock_client.api.control.disable_peak_shaving_mode.assert_called_once_with("1234567890")
        assert result is True

    @pytest.mark.asyncio
    async def test_get_peak_shaving_mode_status(self, mock_client: LuxpowerClient) -> None:
        """Test get_peak_shaving_mode_status method."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )

        # Mock the control endpoint method
        mock_client.api.control.get_peak_shaving_mode_status = AsyncMock(return_value=True)

        # Get peak shaving mode status
        status = await inverter.get_peak_shaving_mode_status()

        # Verify correct endpoint call
        mock_client.api.control.get_peak_shaving_mode_status.assert_called_once_with("1234567890")
        assert status is True


class TestGreenModeEnabledProperty:
    """green_mode_enabled distinguishes absent (unknown) from disabled.

    An absent FUNC_GREEN_EN key (e.g. a partial local read that missed
    register 110) means the status is UNKNOWN — returning False for it
    would report a cloud-enabled inverter as "disabled" after any
    successful partial parameter refresh (eg4_web_monitor #310 review
    round 2). Local reads decode the hardware-verified register 110
    bit 14 on every family (eg4_web_monitor #476).
    """

    def test_none_when_parameters_not_loaded(self, mock_client: LuxpowerClient) -> None:
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )
        assert inverter.parameters is None
        assert inverter.green_mode_enabled is None

    def test_none_when_key_absent_from_loaded_parameters(self, mock_client: LuxpowerClient) -> None:
        """Params loaded but FUNC_GREEN_EN absent (partial read) -> None."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )
        inverter.parameters = {"FUNC_BUZZER_EN": True, "FUNC_CHARGE_LAST": False}
        assert inverter.green_mode_enabled is None

    def test_true_when_enabled(self, mock_client: LuxpowerClient) -> None:
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )
        inverter.parameters = {"FUNC_GREEN_EN": True}
        assert inverter.green_mode_enabled is True

    def test_false_when_disabled(self, mock_client: LuxpowerClient) -> None:
        """A present falsy value (bool or raw int 0) is a real 'disabled'."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )
        inverter.parameters = {"FUNC_GREEN_EN": False}
        assert inverter.green_mode_enabled is False
        inverter.parameters = {"FUNC_GREEN_EN": 0}
        assert inverter.green_mode_enabled is False


class TestGreenModeControls:
    """Green mode helpers preserve cloud routing and support clientless LOCAL.

    Regression tests for #243: the helpers used to dereference
    ``self._client.api`` unconditionally, so transport-created LOCAL
    instances (``client=None``) crashed with AttributeError even though
    register 110 bit 14 (FUNC_GREEN_EN) reads/writes work locally
    (hardware-verified 2026-07-21, eg4_web_monitor #476).

    The fixture extends the #476 hardware capture with the hardware-backed
    buzzer and battery-ECO bits so a green write must preserve bits 7 and 15
    as well as the capture's pre-existing bits 5 and 10.
    """

    GREEN_OFF_RAW = 0x84A0  # Bits 5, 7, 10, and 15 set; bit 14 clear
    GREEN_ON_RAW = 0xC4A0  # Same bits plus green mode at bit 14

    def _local_inverter(
        self, raw_value: int, *, write_success: bool = True
    ) -> tuple[ConcreteInverter, ModbusTransport]:
        """Create a transport-only inverter backed by the real named RMW."""
        transport = ModbusTransport(host="192.0.2.1", serial="1234567890")
        transport._connected = True
        transport.read_parameters = AsyncMock(return_value={110: raw_value})
        transport.write_parameters = AsyncMock(return_value=write_success)
        inverter = ConcreteInverter(
            client=None,
            serial_number="1234567890",
            model="TestModel",
            transport=transport,
        )
        return inverter, transport

    @pytest.mark.asyncio
    async def test_enable_green_mode_transport_without_client(self) -> None:
        """LOCAL enable sets bit 14 and preserves bits 7 and 15."""
        inverter, transport = self._local_inverter(self.GREEN_OFF_RAW)
        inverter._parameters_cache_time = datetime.now()

        result = await inverter.enable_green_mode()

        assert result is True
        transport.read_parameters.assert_awaited_once_with(110, 1)
        transport.write_parameters.assert_awaited_once_with({110: self.GREEN_ON_RAW})
        written = transport.write_parameters.await_args.args[0][110]
        assert written & (1 << 7)
        assert written & (1 << 15)
        assert written & (1 << 8) == 0
        # Successful write invalidates the parameter cache
        assert inverter._parameters_cache_time is None

    @pytest.mark.asyncio
    async def test_disable_green_mode_transport_without_client(self) -> None:
        """LOCAL disable clears bit 14 and preserves bits 7 and 15."""
        inverter, transport = self._local_inverter(self.GREEN_ON_RAW)
        inverter._parameters_cache_time = datetime.now()

        result = await inverter.disable_green_mode()

        assert result is True
        transport.write_parameters.assert_awaited_once_with({110: self.GREEN_OFF_RAW})
        written = transport.write_parameters.await_args.args[0][110]
        assert written & (1 << 7)
        assert written & (1 << 15)
        assert written & (1 << 14) == 0
        assert inverter._parameters_cache_time is None

    @pytest.mark.asyncio
    async def test_get_green_mode_status_transport_without_client(self) -> None:
        """LOCAL status reads register 110 and extracts bit 14."""
        inverter, transport = self._local_inverter(self.GREEN_ON_RAW)

        assert await inverter.get_green_mode_status() is True

        transport.read_parameters = AsyncMock(return_value={110: self.GREEN_OFF_RAW})

        assert await inverter.get_green_mode_status() is False

    @pytest.mark.asyncio
    async def test_transport_write_failure_leaves_cache_intact(self) -> None:
        """A failed Modbus write raises and must NOT invalidate the cache."""
        inverter, _ = self._local_inverter(self.GREEN_OFF_RAW, write_success=False)
        cache_time = datetime.now()
        inverter._parameters_cache_time = cache_time

        with pytest.raises(LuxpowerDeviceError, match="requires a successful Modbus write"):
            await inverter.enable_green_mode()

        assert inverter._parameters_cache_time is cache_time

    @pytest.mark.asyncio
    async def test_local_green_write_is_atomic_with_concurrent_eco_update(self) -> None:
        """The transport lock spans green mode's complete register-110 RMW."""
        register_110 = 0x0080  # Pre-existing buzzer bit 7
        transport = ModbusTransport(host="192.0.2.1", serial="1234567890")
        transport._connected = True
        inverter = ConcreteInverter(
            client=None,
            serial_number="1234567890",
            model="TestModel",
            transport=transport,
        )
        first_read_started = asyncio.Event()
        release_first_read = asyncio.Event()
        other_write_started = asyncio.Event()
        first_read = True

        async def read_holding(address: int, count: int) -> list[int]:
            nonlocal first_read
            assert (address, count) == (110, 1)
            snapshot = register_110
            if first_read:
                first_read = False
                first_read_started.set()
                await release_first_read.wait()
            return [snapshot]

        async def write_holding(address: int, values: list[int]) -> bool:
            nonlocal register_110
            assert address == 110
            register_110 = values[0]
            return True

        async def enable_eco_mode() -> bool:
            other_write_started.set()
            return await transport.write_named_parameters({"FUNC_BATTERY_ECO_EN": True})

        with (
            patch.object(transport, "_read_holding_registers", side_effect=read_holding),
            patch.object(transport, "_write_holding_registers", side_effect=write_holding),
        ):
            green_task = asyncio.create_task(inverter.enable_green_mode())
            await asyncio.wait_for(first_read_started.wait(), timeout=1)
            eco_task = asyncio.create_task(enable_eco_mode())
            await asyncio.wait_for(other_write_started.wait(), timeout=1)
            release_first_read.set()
            results = await asyncio.wait_for(
                asyncio.gather(green_task, eco_task),
                timeout=1,
            )

        assert results == [True, True]
        assert register_110 == 0xC080
        assert register_110 & (1 << 7)
        assert register_110 & (1 << 14)
        assert register_110 & (1 << 15)
        assert register_110 & (1 << 8) == 0

    @pytest.mark.asyncio
    async def test_enable_green_mode_cloud(self, mock_client: LuxpowerClient) -> None:
        """Cloud enable preserves the historical dedicated endpoint."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )
        mock_client.api.control = Mock()
        mock_client.api.control.enable_green_mode = AsyncMock(
            return_value=SuccessResponse(success=True)
        )
        inverter._parameters_cache_time = datetime.now()

        result = await inverter.enable_green_mode()

        assert result is True
        mock_client.api.control.enable_green_mode.assert_awaited_once_with("1234567890")
        assert inverter._parameters_cache_time is None

    @pytest.mark.asyncio
    async def test_disable_green_mode_cloud(self, mock_client: LuxpowerClient) -> None:
        """Cloud disable preserves the historical dedicated endpoint."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )
        mock_client.api.control = Mock()
        mock_client.api.control.disable_green_mode = AsyncMock(
            return_value=SuccessResponse(success=True)
        )

        result = await inverter.disable_green_mode()

        assert result is True
        mock_client.api.control.disable_green_mode.assert_awaited_once_with("1234567890")

    @pytest.mark.asyncio
    async def test_enable_green_mode_cloud_rejection_keeps_cache(
        self, mock_client: LuxpowerClient
    ) -> None:
        """A cloud-rejected write returns False and keeps the cache."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )
        mock_client.api.control = Mock()
        mock_client.api.control.enable_green_mode = AsyncMock(
            return_value=SuccessResponse(success=False)
        )
        cache_time = datetime.now()
        inverter._parameters_cache_time = cache_time
        write_seq = inverter._parameters_write_seq

        result = await inverter.enable_green_mode()

        assert result is False
        assert inverter._parameters_cache_time is cache_time
        assert inverter._parameters_write_seq == write_seq

    @pytest.mark.asyncio
    async def test_get_green_mode_status_cloud(self, mock_client: LuxpowerClient) -> None:
        """Cloud status preserves the historical dedicated endpoint."""
        inverter = ConcreteInverter(
            client=mock_client, serial_number="1234567890", model="TestModel"
        )
        mock_client.api.control = Mock()
        mock_client.api.control.get_green_mode_status = AsyncMock(return_value=True)

        assert await inverter.get_green_mode_status() is True
        mock_client.api.control.get_green_mode_status.assert_awaited_once_with("1234567890")

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("method_name", "endpoint_name"),
        [
            pytest.param("enable_green_mode", "enable_green_mode", id="enable"),
            pytest.param("disable_green_mode", "disable_green_mode", id="disable"),
        ],
    )
    async def test_green_mode_write_with_client_and_transport_uses_cloud(
        self,
        mock_client: LuxpowerClient,
        method_name: str,
        endpoint_name: str,
    ) -> None:
        """A HYBRID bare call remains the cloud route used by HA fallback."""
        transport = Mock()
        transport.read_parameters = AsyncMock(return_value={110: self.GREEN_OFF_RAW})
        transport.write_parameters = AsyncMock(return_value=True)
        transport.write_named_parameters = AsyncMock(return_value=True)
        inverter = ConcreteInverter(
            client=mock_client,
            serial_number="1234567890",
            model="TestModel",
            transport=transport,
        )
        mock_client.api.control = Mock()
        endpoint = AsyncMock(return_value=SuccessResponse(success=True))
        setattr(mock_client.api.control, endpoint_name, endpoint)

        assert await getattr(inverter, method_name)() is True

        endpoint.assert_awaited_once_with("1234567890")
        transport.read_parameters.assert_not_awaited()
        transport.write_parameters.assert_not_awaited()
        transport.write_named_parameters.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_green_mode_status_with_client_and_transport_uses_cloud(
        self, mock_client: LuxpowerClient
    ) -> None:
        """A HYBRID status call ignores the attached local transport."""
        transport = Mock()
        transport.read_parameters = AsyncMock(return_value={110: self.GREEN_OFF_RAW})
        inverter = ConcreteInverter(
            client=mock_client,
            serial_number="1234567890",
            model="TestModel",
            transport=transport,
        )
        mock_client.api.control = Mock()
        mock_client.api.control.get_green_mode_status = AsyncMock(return_value=True)

        assert await inverter.get_green_mode_status() is True

        mock_client.api.control.get_green_mode_status.assert_awaited_once_with("1234567890")
        transport.read_parameters.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_green_mode_no_transport_no_client_raises_device_error(self) -> None:
        """Neither transport nor client -> clear LuxpowerDeviceError, not AttributeError."""
        inverter = ConcreteInverter(
            client=None,
            serial_number="1234567890",
            model="TestModel",
        )

        with pytest.raises(LuxpowerDeviceError, match="transport or a cloud client"):
            await inverter.enable_green_mode()
        with pytest.raises(LuxpowerDeviceError, match="transport or a cloud client"):
            await inverter.disable_green_mode()
        with pytest.raises(LuxpowerDeviceError, match="transport or a cloud client"):
            await inverter.get_green_mode_status()


_CLIENT_FIRST_FUNCTION_BITS = [
    pytest.param("battery_backup", 21, 0, "FUNC_EPS_EN", id="battery-backup"),
    pytest.param(
        "battery_backup_ctrl",
        233,
        1,
        "FUNC_BATTERY_BACKUP_CTRL",
        id="battery-backup-ctrl",
    ),
    pytest.param("feed_in_grid", 21, 15, "FUNC_FEED_IN_GRID_EN", id="feed-in-grid"),
    pytest.param(
        "pv_sell_to_grid",
        179,
        3,
        "FUNC_PV_SELL_TO_GRID_EN",
        id="pv-sell-to-grid",
    ),
    pytest.param(
        "fast_zero_export",
        110,
        1,
        "FUNC_RUN_WITHOUT_GRID",
        id="fast-zero-export",
    ),
    pytest.param("ac_charge_mode", 21, 7, "FUNC_AC_CHARGE", id="ac-charge-mode"),
    pytest.param(
        "pv_charge_priority",
        21,
        11,
        "FUNC_FORCED_CHG_EN",
        id="pv-charge-priority",
    ),
    pytest.param(
        "forced_discharge",
        21,
        10,
        "FUNC_FORCED_DISCHG_EN",
        id="forced-discharge",
    ),
    pytest.param(
        "peak_shaving_mode",
        179,
        7,
        "FUNC_GRID_PEAK_SHAVING",
        id="peak-shaving-mode",
    ),
]


class TestClientFirstFunctionBitControls:
    """Named function bits support LOCAL without changing cloud routing."""

    def _local_inverter(
        self,
        register: int,
        raw_value: int,
        *,
        write_success: bool = True,
    ) -> tuple[ConcreteInverter, ModbusTransport]:
        """Create a clientless inverter backed by the real named RMW."""
        transport = ModbusTransport(host="192.0.2.1", serial="1234567890")
        transport._connected = True
        transport.read_parameters = AsyncMock(return_value={register: raw_value})
        transport.write_parameters = AsyncMock(return_value=write_success)
        inverter = ConcreteInverter(
            client=None,
            serial_number="1234567890",
            model="TestModel",
            transport=transport,
        )
        return inverter, transport

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("helper_base", "register", "bit", "cloud_param_key"),
        _CLIENT_FIRST_FUNCTION_BITS,
    )
    @pytest.mark.parametrize("enabled", [True, False], ids=["enable", "disable"])
    async def test_clientless_transport_write_preserves_other_bits(
        self,
        helper_base: str,
        register: int,
        bit: int,
        cloud_param_key: str,
        enabled: bool,
    ) -> None:
        """LOCAL writes use the named atomic RMW and invalidate the cache."""
        unrelated_mask = 1 << 5
        original = unrelated_mask | (0 if enabled else 1 << bit)
        expected = original | (1 << bit) if enabled else original & ~(1 << bit)
        inverter, transport = self._local_inverter(register, original)
        inverter._parameters_cache_time = datetime.now()

        method = getattr(inverter, f"{'enable' if enabled else 'disable'}_{helper_base}")
        assert await method() is True

        assert inverter._cloud_param_key(register, bit) == cloud_param_key
        transport.read_parameters.assert_awaited_once_with(register, 1)
        transport.write_parameters.assert_awaited_once_with({register: expected})
        written = transport.write_parameters.await_args.args[0][register]
        assert written & unrelated_mask
        assert bool(written & (1 << bit)) is enabled
        assert inverter._parameters_cache_time is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("helper_base", "register", "bit", "cloud_param_key"),
        _CLIENT_FIRST_FUNCTION_BITS,
    )
    async def test_clientless_transport_status_reads_named_bit(
        self,
        helper_base: str,
        register: int,
        bit: int,
        cloud_param_key: str,
    ) -> None:
        """LOCAL status getters read their verified register bit."""
        inverter, transport = self._local_inverter(register, 1 << bit)

        assert inverter._cloud_param_key(register, bit) == cloud_param_key
        assert await getattr(inverter, f"get_{helper_base}_status")() is True
        transport.read_parameters.assert_awaited_once_with(register, 1)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("helper_base", "register", "bit", "cloud_param_key"),
        _CLIENT_FIRST_FUNCTION_BITS,
    )
    async def test_clientless_without_transport_raises_device_error(
        self,
        helper_base: str,
        register: int,
        bit: int,
        cloud_param_key: str,
    ) -> None:
        """No route raises LuxpowerDeviceError for every available operation."""
        inverter = ConcreteInverter(
            client=None,
            serial_number="1234567890",
            model="TestModel",
        )

        assert inverter._cloud_param_key(register, bit) == cloud_param_key
        method_names = [
            f"enable_{helper_base}",
            f"disable_{helper_base}",
            f"get_{helper_base}_status",
        ]
        for method_name in method_names:
            with pytest.raises(
                LuxpowerDeviceError,
                match=rf"Register {register} .* requires a transport or a cloud client",
            ):
                await getattr(inverter, method_name)()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("helper_base", "register", "bit", "cloud_param_key"),
        _CLIENT_FIRST_FUNCTION_BITS,
    )
    async def test_client_and_transport_use_cloud_first(
        self,
        mock_client: LuxpowerClient,
        helper_base: str,
        register: int,
        bit: int,
        cloud_param_key: str,
    ) -> None:
        """Base helpers keep dedicated cloud endpoints when both routes exist."""
        transport = Mock()
        transport.read_parameters = AsyncMock(return_value={register: 0})
        transport.write_parameters = AsyncMock(return_value=True)
        transport.write_named_parameters = AsyncMock(return_value=True)
        inverter = ConcreteInverter(
            client=mock_client,
            serial_number="1234567890",
            model="TestModel",
            transport=transport,
        )
        mock_client.api.control = Mock()

        assert inverter._cloud_param_key(register, bit) == cloud_param_key
        for action in ("enable", "disable"):
            endpoint = AsyncMock(return_value=SuccessResponse(success=True))
            setattr(mock_client.api.control, f"{action}_{helper_base}", endpoint)
            inverter._parameters_cache_time = datetime.now()

            assert await getattr(inverter, f"{action}_{helper_base}")() is True

            endpoint.assert_awaited_once_with("1234567890")
            assert inverter._parameters_cache_time is None

        status_endpoint = AsyncMock(return_value=True)
        setattr(mock_client.api.control, f"get_{helper_base}_status", status_endpoint)
        assert await getattr(inverter, f"get_{helper_base}_status")() is True
        status_endpoint.assert_awaited_once_with("1234567890")

        transport.read_parameters.assert_not_awaited()
        transport.write_parameters.assert_not_awaited()
        transport.write_named_parameters.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("helper_base", "register", "bit", "cloud_param_key"),
        _CLIENT_FIRST_FUNCTION_BITS,
    )
    async def test_clientless_transport_write_failure_keeps_cache(
        self,
        helper_base: str,
        register: int,
        bit: int,
        cloud_param_key: str,
    ) -> None:
        """A rejected LOCAL write raises without invalidating the cache."""
        inverter, _ = self._local_inverter(register, 0, write_success=False)
        cache_time = datetime.now()
        inverter._parameters_cache_time = cache_time
        write_seq = inverter._parameters_write_seq

        assert inverter._cloud_param_key(register, bit) == cloud_param_key
        with pytest.raises(LuxpowerDeviceError, match="requires a successful Modbus write"):
            await getattr(inverter, f"enable_{helper_base}")()

        assert inverter._parameters_cache_time is cache_time
        assert inverter._parameters_write_seq == write_seq

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        (
            "register",
            "helper_name",
            "helper_bit",
            "concurrent_param",
            "concurrent_bit",
            "initial_bit",
            "inverter_type",
        ),
        [
            pytest.param(
                21,
                "enable_battery_backup",
                0,
                "FUNC_AC_CHARGE",
                7,
                10,
                ConcreteInverter,
                id="reg-21-battery-backup",
            ),
            pytest.param(
                110,
                "enable_fast_zero_export",
                1,
                "FUNC_BATTERY_ECO_EN",
                15,
                7,
                ConcreteInverter,
                id="reg-110-fast-zero-export",
            ),
            pytest.param(
                179,
                "enable_pv_sell_to_grid",
                3,
                "FUNC_GRID_PEAK_SHAVING",
                7,
                9,
                HybridInverter,
                id="reg-179-pv-sell-to-grid",
            ),
            pytest.param(
                233,
                "enable_battery_backup_ctrl",
                1,
                "FUNC_SPORADIC_CHARGE",
                12,
                0,
                ConcreteInverter,
                id="reg-233-battery-backup-ctrl",
            ),
        ],
    )
    async def test_function_bit_write_is_atomic_with_concurrent_named_update(
        self,
        register: int,
        helper_name: str,
        helper_bit: int,
        concurrent_param: str,
        concurrent_bit: int,
        initial_bit: int,
        inverter_type: type[BaseInverter],
    ) -> None:
        """Every touched register uses the real transport's lock-held RMW."""
        register_value = 1 << initial_bit
        transport = ModbusTransport(host="192.0.2.1", serial="1234567890")
        transport._connected = True
        inverter = inverter_type(
            client=None,
            serial_number="1234567890",
            model="TestModel",
            transport=transport,
        )
        first_read_started = asyncio.Event()
        release_first_read = asyncio.Event()
        other_write_started = asyncio.Event()
        first_read = True

        async def read_holding(address: int, count: int) -> list[int]:
            nonlocal first_read
            assert (address, count) == (register, 1)
            snapshot = register_value
            if first_read:
                first_read = False
                first_read_started.set()
                await release_first_read.wait()
            return [snapshot]

        async def write_holding(address: int, values: list[int]) -> bool:
            nonlocal register_value
            assert address == register
            register_value = values[0]
            return True

        async def concurrent_update() -> bool:
            other_write_started.set()
            return await transport.write_named_parameters({concurrent_param: True})

        with (
            patch.object(transport, "_read_holding_registers", side_effect=read_holding),
            patch.object(transport, "_write_holding_registers", side_effect=write_holding),
        ):
            helper_task = asyncio.create_task(getattr(inverter, helper_name)())
            await asyncio.wait_for(first_read_started.wait(), timeout=1)
            concurrent_task = asyncio.create_task(concurrent_update())
            await asyncio.wait_for(other_write_started.wait(), timeout=1)
            release_first_read.set()
            results = await asyncio.wait_for(
                asyncio.gather(helper_task, concurrent_task),
                timeout=1,
            )

        assert results == [True, True]
        assert register_value == (1 << initial_bit) | (1 << helper_bit) | (1 << concurrent_bit)

    @pytest.mark.asyncio
    async def test_disputed_named_write_is_wrapped_as_device_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A blocked local param cannot escape the helper as plain ValueError."""
        from pylxpweb.constants import registers

        inverter, _ = self._local_inverter(110, 0)
        monkeypatch.setattr(
            registers,
            "DISPUTED_WRITE_BLOCKED_PARAMS",
            frozenset({"FUNC_RUN_WITHOUT_GRID"}),
        )

        with pytest.raises(
            LuxpowerDeviceError,
            match=r"FUNC_RUN_WITHOUT_GRID.*register 110",
        ) as exc_info:
            await inverter.enable_fast_zero_export()

        assert isinstance(exc_info.value.__cause__, ValueError)

    @pytest.mark.asyncio
    async def test_clientless_hybrid_status_falls_back_to_http_named_read(self) -> None:
        """A local read failure falls back to the cloud's named bit value."""
        from pylxpweb.transports.exceptions import TransportReadError

        local = Mock()
        local.serial = "1234567890"
        local.is_connected = True
        local.capabilities = Mock()
        local.read_parameters = AsyncMock(side_effect=TransportReadError("local down"))
        local.read_named_parameters = AsyncMock(side_effect=TransportReadError("local down"))
        client = Mock(spec=LuxpowerClient)
        client.api = Mock()
        client.api.control = Mock()
        response = Mock()
        response.parameters = {"FUNC_EPS_EN": True}
        client.api.control.read_parameters = AsyncMock(return_value=response)
        http = HTTPTransport(client, "1234567890")
        http._connected = True
        transport = HybridTransport(local, http)
        transport._connected = True
        inverter = ConcreteInverter(
            client=None,
            serial_number="1234567890",
            model="TestModel",
            transport=transport,
        )

        assert await inverter.get_battery_backup_status() is True

        client.api.control.read_parameters.assert_awaited_once_with(
            "1234567890", start_register=21, point_number=1
        )

    @pytest.mark.asyncio
    async def test_clientless_hybrid_write_falls_back_to_real_http_transport(self) -> None:
        """A local write failure reaches HTTPTransport's direct named API."""
        from pylxpweb.transports.exceptions import TransportWriteError

        local = Mock()
        local.serial = "1234567890"
        local.is_connected = True
        local.capabilities = Mock()
        local.write_named_parameters = AsyncMock(side_effect=TransportWriteError("local down"))
        client = Mock(spec=LuxpowerClient)
        client.api = Mock()
        client.api.control = Mock()
        client.api.control.control_function = AsyncMock(return_value=SuccessResponse(success=True))
        http = HTTPTransport(client, "1234567890")
        http._connected = True
        transport = HybridTransport(local, http)
        transport._connected = True
        inverter = ConcreteInverter(
            client=None,
            serial_number="1234567890",
            model="TestModel",
            transport=transport,
        )

        assert await inverter.enable_battery_backup() is True

        client.api.control.control_function.assert_awaited_once_with(
            "1234567890", "FUNC_EPS_EN", True
        )

    @pytest.mark.asyncio
    async def test_write_during_parameter_refresh_prevents_fresh_cache_stamp(self) -> None:
        """An in-flight pre-write snapshot is installed only as stale data."""
        first_range_started = asyncio.Event()
        release_first_range = asyncio.Event()
        read_count = 0

        async def read_named_parameters(start: int, count: int) -> dict[str, bool]:
            nonlocal read_count
            read_count += 1
            assert count == 125
            if start == 0:
                stale_snapshot = {"FUNC_EPS_EN": False}
                first_range_started.set()
                await release_first_range.wait()
                return stale_snapshot
            return {}

        transport = Mock()
        transport.read_named_parameters = AsyncMock(side_effect=read_named_parameters)
        transport.write_named_parameters = AsyncMock(return_value=True)
        inverter = ConcreteInverter(
            client=None,
            serial_number="1234567890",
            model="TestModel",
            transport=transport,
        )
        inverter._parameters_cache_time = datetime.now()

        refresh_task = asyncio.create_task(inverter._fetch_parameters())
        await asyncio.wait_for(first_range_started.wait(), timeout=1)
        assert await inverter.enable_battery_backup() is True
        release_first_range.set()
        await asyncio.wait_for(refresh_task, timeout=1)

        assert read_count == 2
        assert inverter.parameters == {"FUNC_EPS_EN": False}
        assert inverter._parameters_cache_time is None

    @pytest.mark.asyncio
    async def test_cloud_write_during_parameter_refresh_prevents_fresh_cache_stamp(
        self,
    ) -> None:
        """The cloud refresh branch observes the same write generation guard."""
        first_range_started = asyncio.Event()
        release_first_range = asyncio.Event()

        async def read_parameters(serial: str, start_register: int, point_number: int) -> Mock:
            assert serial == "1234567890"
            assert point_number == 127
            response = Mock()
            response.parameters = {"FUNC_EPS_EN": False} if start_register == 0 else {}
            if start_register == 0:
                first_range_started.set()
                await release_first_range.wait()
            return response

        client = Mock(spec=LuxpowerClient)
        client.api = Mock()
        client.api.control = Mock()
        client.api.control.read_parameters = AsyncMock(side_effect=read_parameters)
        client.api.control.enable_battery_backup = AsyncMock(
            return_value=SuccessResponse(success=True)
        )
        inverter = ConcreteInverter(
            client=client,
            serial_number="1234567890",
            model="TestModel",
        )
        inverter._parameters_cache_time = datetime.now()

        refresh_task = asyncio.create_task(inverter._fetch_parameters())
        await asyncio.wait_for(first_range_started.wait(), timeout=1)
        assert await inverter.enable_battery_backup() is True
        release_first_range.set()
        await asyncio.wait_for(refresh_task, timeout=1)

        assert client.api.control.read_parameters.await_count == 3
        assert inverter.parameters == {"FUNC_EPS_EN": False}
        assert inverter._parameters_cache_time is None
