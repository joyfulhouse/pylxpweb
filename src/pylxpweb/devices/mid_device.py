"""MID Device (GridBOSS) module for grid management and load control.

This module provides the MIDDevice class for GridBOSS devices that handle
grid interconnection, UPS functionality, smart loads, and AC coupling.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING, Any

from pylxpweb.constants import DEVICE_TYPE_CODE_GRIDBOSS
from pylxpweb.exceptions import LuxpowerDeviceError

from ._firmware_update_mixin import FirmwareUpdateMixin
from ._mid_runtime_properties import MIDRuntimePropertiesMixin
from .base import BaseDevice
from .models import DeviceClass, DeviceInfo, Entity, StateClass

_LOGGER = logging.getLogger(__name__)

if TYPE_CHECKING:
    from pylxpweb import LuxpowerClient
    from pylxpweb.models import MidboxRuntime
    from pylxpweb.transports.data import MidboxRuntimeData
    from pylxpweb.transports.protocol import InverterTransport


class MIDDevice(FirmwareUpdateMixin, MIDRuntimePropertiesMixin, BaseDevice):
    """Represents a GridBOSS/MID device for grid management.

    GridBOSS devices handle:
    - Grid interconnection and UPS functionality
    - Smart load management (4 configurable outputs)
    - AC coupling for additional inverters/generators
    - Load monitoring and control

    Example:
        ```python
        # MIDDevice is typically created from parallel group data
        mid_device = MIDDevice(
            client=client,
            serial_number="1234567890",
            model="GridBOSS"
        )
        await mid_device.refresh()
        print(f"Grid Power: {mid_device.grid_power}W")
        print(f"UPS Power: {mid_device.ups_power}W")
        ```
    """

    def __init__(
        self,
        client: LuxpowerClient,
        serial_number: str,
        model: str = "GridBOSS",
    ) -> None:
        """Initialize MID device.

        Args:
            client: LuxpowerClient instance for API access
            serial_number: MID device serial number (10-digit)
            model: Device model name (default: "GridBOSS")
        """
        super().__init__(client, serial_number, model)

        # Runtime data (private - use properties for access)
        self._runtime: MidboxRuntime | None = None
        self._transport_runtime: MidboxRuntimeData | None = None
        self._fallback_voltages: MidboxRuntimeData | None = None
        self._runtime_from_http = False

        # Timestamp of last accepted runtime data (for daily energy bounds).
        self._runtime_cache_time: datetime | None = None

        # Max power for the system behind this GridBOSS (kW).
        # Set by the coordinator once inverter count and ratings are known.
        self._max_system_power_kw: float = 0.0

        # Initialize firmware update detection (from FirmwareUpdateMixin)
        self._init_firmware_update_cache()
        self._device_override: Any | None = None

    @property
    def transport_runtime(self) -> MidboxRuntimeData | None:
        """Return runtime without borrowing cloud counters for a local stream."""
        snapshot = self._transport_runtime
        if snapshot is None:
            return self._fallback_voltages
        if snapshot is not None and self.has_local_transport and self._runtime_from_http:
            from pylxpweb.transports.data import MID_ENERGY_FIELDS

            hidden: dict[str, Any] = dict.fromkeys(MID_ENERGY_FIELDS)
            return replace(snapshot, **hidden, provenance={})
        return snapshot

    def set_max_system_power(self, total_kw: float) -> None:
        """Set the max system power behind this GridBOSS.

        Called by the coordinator once inverter ratings are known.
        Computes ``_max_energy_delta`` as ``total_kw * 1.5`` (50% margin)
        and ``_max_power_watts`` as ``total_kw * 2000`` (2x margin).
        """
        self._max_system_power_kw = total_kw
        if total_kw > 0:
            self._rated_power_kw = total_kw
            self._max_energy_delta = total_kw * 1.5
            self._max_power_watts = total_kw * 2000
            _LOGGER.debug(
                "GridBOSS %s: system power=%dkW, max_energy_delta=%.0f kWh, max_power=%.0fW",
                self.serial_number,
                total_kw,
                self._max_energy_delta,
                self._max_power_watts,
            )

    @classmethod
    async def from_transport(
        cls,
        transport: InverterTransport,
        model: str = "GridBOSS",
    ) -> MIDDevice:
        """Create a MIDDevice from a Modbus or Dongle transport.

        This factory method creates a MIDDevice that uses the local transport
        for data fetching instead of HTTP API. Used for local-only or hybrid
        mode operation.

        The method:
        1. Connects to the transport (if not already connected)
        2. Reads device type code from register 19 to verify it's a GridBOSS
        3. Creates MIDDevice with transport attached

        Args:
            transport: Modbus TCP or WiFi dongle transport (must implement
                InverterTransport protocol)
            model: Model name (default: "GridBOSS")

        Returns:
            Configured MIDDevice with transport-backed data

        Raises:
            LuxpowerDeviceError: If device is not a GridBOSS/MIDbox
            TransportConnectionError: If transport fails to connect

        Example:
            >>> from pylxpweb.transports import create_dongle_transport
            >>> transport = create_dongle_transport(
            ...     host="192.168.1.100",
            ...     dongle_serial="DJ12345678",
            ...     inverter_serial="GB12345678",
            ... )
            >>> mid_device = await MIDDevice.from_transport(transport)
            >>> print(f"GridBOSS serial: {mid_device.serial_number}")
        """
        # Ensure transport is connected
        if not transport.is_connected:
            await transport.connect()

        # Read device type code to verify it's a GridBOSS
        device_type_code = 0
        try:
            params = await transport.read_parameters(19, 1)
            if 19 in params:
                device_type_code = params[19]
        except Exception as err:
            _LOGGER.warning(
                "Failed to read device type code for %s: %s, assuming GridBOSS",
                transport.serial,
                err,
            )

        # Verify device is a GridBOSS
        if device_type_code != 0 and device_type_code != DEVICE_TYPE_CODE_GRIDBOSS:
            raise LuxpowerDeviceError(
                f"Device {transport.serial} is not a GridBOSS/MIDbox "
                f"(device type code {device_type_code}, expected {DEVICE_TYPE_CODE_GRIDBOSS}). "
                "Use BaseInverter.from_modbus_transport() for inverters."
            )

        # Create placeholder client (not used for transport mode)
        placeholder_client: Any = None

        # Create MIDDevice with transport
        mid_device = cls(
            client=placeholder_client,
            serial_number=transport.serial,
            model=model,
        )
        mid_device._transport = transport

        _LOGGER.info(
            "Created MIDDevice from transport: serial=%s, model=%s",
            transport.serial,
            model,
        )

        return mid_device

    def _validate_runtime_energy(self, new_runtime: MidboxRuntimeData) -> bool:
        """Validate a converted HTTP read against the last cloud counters only."""
        return self._accept_energy_snapshot(new_runtime, self._http_energy_history)

    def _on_local_transport_detached(self) -> None:
        """Drop transport-derived MID data after detachment."""
        super()._on_local_transport_detached()
        self._transport_runtime = None
        self._fallback_voltages = None
        self._runtime = None
        self._runtime_cache_time = None

    async def refresh(self) -> None:
        """Refresh MID device runtime data from API or transport.

        Uses transport if available, otherwise falls back to HTTP API.
        Transport data is stored directly in ``_transport_runtime`` as a
        pre-scaled ``MidboxRuntimeData`` dataclass — no conversion needed.

        Transport read failures are counted (see ``transport_link_down``);
        once the link is declared down AND cloud credentials exist, each
        refresh still probes the transport but falls back to the HTTP API
        so values keep moving instead of freezing (eg4-57g).  Probes are
        rate-limited to one per LINK_PROBE_MIN_INTERVAL_SECONDS so
        same-tick duplicate refresh() calls don't double-hit the dead
        endpoint; within the interval the call goes straight to the HTTP
        fallback (when available).
        """
        transport = self._transport
        if transport is not None and hasattr(transport, "read_midbox_runtime"):
            if self.transport_link_down and not self._link_probe_due():
                # Same-tick duplicate while down: skip the dead-link probe
                # but keep the HTTP fallback serving data (client-level
                # response caches bound the actual cloud call rate).
                if self._cloud_fallback_available:
                    await self._refresh_via_http()
                return
            check_link = getattr(transport, "check_link", None)
            # Cheap single-attempt, short-timeout probe: a dead endpoint
            # must not cost the full read timeout chain inside every
            # coordinator refresh (eg4_web_monitor#587).  Only a passing
            # probe pays for the full data read below.
            if self.transport_link_down and check_link is not None and not await check_link():
                self._record_transport_read_failure()
                if self._cloud_fallback_available:
                    await self._refresh_via_http()
                return
            try:
                runtime_data = await self._tracked_transport_read(transport.read_midbox_runtime())
                if self.validate_data and runtime_data.is_corrupt(
                    max_power_watts=self._max_power_watts,
                ):
                    _LOGGER.warning(
                        "Corrupt MID runtime for %s, keeping cached",
                        self.serial_number,
                    )
                    return
                if not self._accept_energy_snapshot(runtime_data, self._local_energy_history):
                    return
                self._runtime_from_http = False
                self._fallback_voltages = None
                now = datetime.now()
                self._transport_runtime = runtime_data
                self._runtime_cache_time = now
                self._last_refresh = now
                _LOGGER.debug(
                    "Refreshed MID device %s via transport",
                    self.serial_number,
                )
                return
            except Exception as err:
                # Debug level: this fires every poll during a link outage.
                # The link-down transition itself logs one warning (BaseDevice).
                _LOGGER.debug(
                    "Failed to fetch MID device runtime for %s via transport: %s",
                    self.serial_number,
                    err,
                )
                if not (self.transport_link_down and self._cloud_fallback_available):
                    return  # keep cached runtime (transient blip or local-only)
                # Link down with cloud credentials: fall through to HTTP.

        if self._client is not None:
            await self._refresh_via_http()
        else:
            _LOGGER.warning(
                "No transport or client available for MID device %s",
                self.serial_number,
            )

    async def _refresh_via_http(self) -> None:
        """Refresh runtime data from the cloud API.

        Used in cloud-only mode and as the degraded fallback while an
        attached local transport link is down.  Stores the converted data
        in ``_transport_runtime`` (the canonical runtime slot for MID
        devices regardless of source).
        """
        try:
            from pylxpweb.transports.data import MidboxRuntimeData

            runtime = await self._client.api.devices.get_midbox_runtime(self.serial_number)
            if (
                self.has_local_transport
                and not self._runtime_from_http
                and self._transport_runtime is not None
            ):
                return
            if runtime.lost:
                # The portal says the dongle is offline and is serving a
                # frozen register mirror — arm the energy catch-up widening
                # for the eventual reconnect delta (#479), mirroring the
                # inverter _fetch_runtime_http path.
                self._note_energy_source_stale()
            new_runtime = MidboxRuntimeData.from_http_response(runtime.midboxData)
            # Extract isOffGrid from deviceData (primary inverter's data)
            if runtime.deviceData is not None:
                new_runtime.off_grid = runtime.deviceData.isOffGrid
            self._fallback_voltages = None
            if not self._validate_runtime_energy(new_runtime):
                # A rejected frame must not advance the accepted read identity
                # or replace Smart Port modes. Keep only voltage telemetry
                # during a local outage with no accepted runtime to serve.
                if (
                    self.has_local_transport
                    and self._transport_runtime is None
                    and not runtime.lost
                ):
                    self._fallback_voltages = MidboxRuntimeData(
                        timestamp=new_runtime.timestamp,
                        grid_voltage=new_runtime.grid_voltage,
                        grid_l1_voltage=new_runtime.grid_l1_voltage,
                        grid_l2_voltage=new_runtime.grid_l2_voltage,
                        ups_voltage=new_runtime.ups_voltage,
                        ups_l1_voltage=new_runtime.ups_l1_voltage,
                        ups_l2_voltage=new_runtime.ups_l2_voltage,
                        gen_voltage=new_runtime.gen_voltage,
                        gen_l1_voltage=new_runtime.gen_l1_voltage,
                        gen_l2_voltage=new_runtime.gen_l2_voltage,
                    )
                return
            now = datetime.now()
            self._runtime_from_http = True
            self._runtime = runtime
            self._transport_runtime = new_runtime
            self._runtime_cache_time = now
            self._last_refresh = now
        except Exception as err:
            _LOGGER.warning(
                "Failed to fetch MID device runtime for %s: %s",
                self.serial_number,
                err,
            )

    def _on_transport_link_down(self) -> None:
        """Stop serving cached transport data once the link is declared down.

        MID properties read ``_transport_runtime`` for both transport and
        HTTP data; clearing it prevents a dead link from serving the last
        local read forever.  In hybrid mode the HTTP fallback repopulates
        it; in local-only mode ``has_data`` turns False so the consumer
        marks the device unavailable (eg4-57g / integration #226).
        """
        self._transport_runtime = None
        self._fallback_voltages = None

    # All properties are provided by MIDRuntimePropertiesMixin

    # ============================================================================
    # Smart Port Controls
    # ============================================================================

    async def set_smart_port_mode(self, port: int, mode: int) -> bool:
        """Set a smart port mode.

        Args:
            port: Smart port number (1-4)
            mode: Port mode (0=Off, 1=Smart Load, 2=AC Couple)

        Returns:
            True if successful
        """
        result = await self._cloud.api.control.set_smart_port_mode(self.serial_number, port, mode)
        return result.success

    async def _set_generator_parameter(self, name: str, value: int) -> bool:
        """Write a validated GridBOSS generator parameter through the cloud API."""
        result = await self._cloud.api.control.write_parameter(self.serial_number, name, str(value))
        return result.success

    async def set_generator_charge_start_voltage(self, volts: int) -> bool:
        """Set generator charge start voltage (40-57 V)."""
        if not 40 <= volts <= 57:
            raise ValueError("Generator charge start voltage must be between 40 and 57 V")
        return await self._set_generator_parameter("OFF_GRID_HOLD_GEN_CHG_START_VOLT", volts)

    async def set_generator_charge_end_voltage(self, volts: int) -> bool:
        """Set generator charge end voltage (42-59 V)."""
        if not 42 <= volts <= 59:
            raise ValueError("Generator charge end voltage must be between 42 and 59 V")
        return await self._set_generator_parameter("OFF_GRID_HOLD_GEN_CHG_END_VOLT", volts)

    async def set_generator_charge_start_soc(self, percent: int) -> bool:
        """Set generator charge start SOC (0-100%)."""
        if not 0 <= percent <= 100:
            raise ValueError("Generator charge start SOC must be between 0 and 100 percent")
        return await self._set_generator_parameter("OFF_GRID_HOLD_GEN_CHG_START_SOC", percent)

    async def set_generator_charge_end_soc(self, percent: int) -> bool:
        """Set generator charge end SOC (0-100%)."""
        if not 0 <= percent <= 100:
            raise ValueError("Generator charge end SOC must be between 0 and 100 percent")
        return await self._set_generator_parameter("OFF_GRID_HOLD_GEN_CHG_END_SOC", percent)

    async def set_generator_remote_auto_turn_off_time(self, minutes: int) -> bool:
        """Set remote auto turn-off time (5-20 minutes)."""
        if not 5 <= minutes <= 20:
            raise ValueError("Generator remote auto turn-off time must be between 5 and 20 minutes")
        return await self._set_generator_parameter("MIDBOX_HOLD_GEN_REMOTE_TURN_OFF_TIME", minutes)

    # Generator remote control (register 225) is intentionally not writable:
    # enabling it can physically start a generator.

    async def enable_smart_load(self, port: int) -> bool:
        """Enable a smart load on the specified port.

        Args:
            port: Smart port number (1-4)

        Returns:
            True if successful
        """
        result = await self._cloud.api.control.enable_smart_load(self.serial_number, port)
        return result.success

    async def disable_smart_load(self, port: int) -> bool:
        """Disable a smart load on the specified port.

        Args:
            port: Smart port number (1-4)

        Returns:
            True if successful
        """
        result = await self._cloud.api.control.disable_smart_load(self.serial_number, port)
        return result.success

    async def enable_ac_couple(self, port: int) -> bool:
        """Enable AC coupling on the specified port.

        Args:
            port: Smart port number (1-4)

        Returns:
            True if successful
        """
        result = await self._cloud.api.control.enable_ac_couple(self.serial_number, port)
        return result.success

    async def disable_ac_couple(self, port: int) -> bool:
        """Disable AC coupling on the specified port.

        Args:
            port: Smart port number (1-4)

        Returns:
            True if successful
        """
        result = await self._cloud.api.control.disable_ac_couple(self.serial_number, port)
        return result.success

    async def set_smart_load_start_soc(self, port: int, percent: int) -> bool:
        """Set the Smart Load start SOC threshold for a smart port.

        Args:
            port: Smart port number (1-4)
            percent: SOC percentage threshold (0-100)

        Returns:
            True if successful
        """
        result = await self._cloud.api.control.set_smart_load_start_soc(
            self.serial_number, port, percent
        )
        return result.success

    async def set_smart_load_end_soc(self, port: int, percent: int) -> bool:
        """Set the Smart Load end SOC threshold for a smart port.

        Args:
            port: Smart port number (1-4)
            percent: SOC percentage threshold (0-100)

        Returns:
            True if successful
        """
        result = await self._cloud.api.control.set_smart_load_end_soc(
            self.serial_number, port, percent
        )
        return result.success

    async def set_ac_couple_start_soc(self, port: int, percent: int) -> bool:
        """Set the AC Couple start SOC threshold for a smart port.

        Args:
            port: Smart port number (1-4)
            percent: SOC percentage threshold (0-100)

        Returns:
            True if successful
        """
        result = await self._cloud.api.control.set_ac_couple_start_soc(
            self.serial_number, port, percent
        )
        return result.success

    async def set_ac_couple_end_soc(self, port: int, percent: int) -> bool:
        """Set the AC Couple end SOC threshold for a smart port.

        Args:
            port: Smart port number (1-4)
            percent: SOC percentage threshold (0-100)

        Returns:
            True if successful
        """
        result = await self._cloud.api.control.set_ac_couple_end_soc(
            self.serial_number, port, percent
        )
        return result.success

    async def set_smart_load_grid_on(self, port: int, enable: bool) -> bool:
        """Set whether a smart load stays powered when grid is available.

        Args:
            port: Smart port number (1-4)
            enable: True to keep load on when grid is up

        Returns:
            True if successful
        """
        result = await self._cloud.api.control.set_smart_load_grid_on(
            self.serial_number, port, enable
        )
        return result.success

    def to_device_info(self) -> DeviceInfo:
        """Convert to device info model.

        Returns:
            DeviceInfo with MID device metadata.
        """
        return DeviceInfo(
            identifiers={("pylxpweb", f"mid_{self.serial_number}")},
            name=f"GridBOSS {self.serial_number}",
            manufacturer="EG4/Luxpower",
            model=self.model,
            sw_version=self.firmware_version,
        )

    def to_entities(self) -> list[Entity]:
        """Generate entities for this MID device.

        Returns:
            List of Entity objects for GridBOSS monitoring.

        Note: This implementation focuses on core grid/UPS monitoring.
        Future versions will add smart loads, AC coupling, and generator sensors.
        """
        if self._runtime is None:
            return []

        entities = []

        # Grid Voltage
        entities.append(
            Entity(
                unique_id=f"{self.serial_number}_grid_voltage",
                name=f"{self.model} {self.serial_number} Grid Voltage",
                device_class=DeviceClass.VOLTAGE,
                state_class=StateClass.MEASUREMENT,
                unit_of_measurement="V",
                value=self.grid_voltage,
            )
        )

        # Grid Power
        entities.append(
            Entity(
                unique_id=f"{self.serial_number}_grid_power",
                name=f"{self.model} {self.serial_number} Grid Power",
                device_class=DeviceClass.POWER,
                state_class=StateClass.MEASUREMENT,
                unit_of_measurement="W",
                value=self.grid_power,
            )
        )

        # UPS Voltage
        entities.append(
            Entity(
                unique_id=f"{self.serial_number}_ups_voltage",
                name=f"{self.model} {self.serial_number} UPS Voltage",
                device_class=DeviceClass.VOLTAGE,
                state_class=StateClass.MEASUREMENT,
                unit_of_measurement="V",
                value=self.ups_voltage,
            )
        )

        # UPS Power
        entities.append(
            Entity(
                unique_id=f"{self.serial_number}_ups_power",
                name=f"{self.model} {self.serial_number} UPS Power",
                device_class=DeviceClass.POWER,
                state_class=StateClass.MEASUREMENT,
                unit_of_measurement="W",
                value=self.ups_power,
            )
        )

        # Hybrid Power
        entities.append(
            Entity(
                unique_id=f"{self.serial_number}_hybrid_power",
                name=f"{self.model} {self.serial_number} Hybrid Power",
                device_class=DeviceClass.POWER,
                state_class=StateClass.MEASUREMENT,
                unit_of_measurement="W",
                value=self.hybrid_power,
            )
        )

        # Grid Frequency
        entities.append(
            Entity(
                unique_id=f"{self.serial_number}_grid_frequency",
                name=f"{self.model} {self.serial_number} Grid Frequency",
                device_class=DeviceClass.FREQUENCY,
                state_class=StateClass.MEASUREMENT,
                unit_of_measurement="Hz",
                value=self.grid_frequency,
            )
        )

        return entities

    def apply_device_override(self, override: Any | None) -> Any:
        """Apply a user-configured ``DeviceOverride`` and return the resolved MID profile."""
        self._device_override = override
        return self.get_profile()

    def get_profile(self) -> Any:
        """Resolve the brand-agnostic MID ``DeviceProfile`` (GridBOSS / PowerHub)."""
        from pylxpweb.schema import DeviceKind, resolve_profile

        return resolve_profile(
            kind=DeviceKind.MID,
            type_code=DEVICE_TYPE_CODE_GRIDBOSS,
            firmware_version=self.firmware_version or None,
            model_name=self.model or "MID Device (GridBOSS / PowerHub)",
            override=self._device_override,
        )

    def authorize_write(
        self,
        key: str,
        value: Any,
        *,
        current_raw: int | None = None,
        allow_opt_in: bool = False,
    ) -> Any:
        """Authorize a MID write against the resolved v4 ``DeviceProfile``."""
        has_local = self.has_local_transport
        has_cloud = self._client is not None
        return self.get_profile().authorize_write(
            key,
            value,
            current_raw=current_raw,
            allow_opt_in=allow_opt_in,
            has_local=has_local,
            has_cloud=has_cloud,
        )
