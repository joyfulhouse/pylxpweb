"""Base inverter class for all inverter types.

This module provides the BaseInverter abstract class that all model-specific
inverter implementations must inherit from.
"""

from __future__ import annotations

import asyncio
import logging
import time
from abc import abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from pylxpweb._portal_scale import portal_divisor
from pylxpweb.constants import (
    DEVICE_TYPE_CODE_GRIDBOSS,
    DEVICE_TYPE_CODE_SNA_6000XP,
    DEVICE_TYPE_CODE_SNA_PRO_EU,
    HOLD_AC_CHARGE_POWER_CMD,
    MAX_REGISTERS_PER_READ,
    ONGRID_DISCHARGE_CUTOFF_SOC_MAX,
    ONGRID_DISCHARGE_CUTOFF_SOC_MIN,
    SOC_MAX_PERCENT,
    SOC_MIN_PERCENT,
)
from pylxpweb.exceptions import (
    LuxpowerAPIError,
    LuxpowerConnectionError,
    LuxpowerDeviceError,
    WrongDeviceKindError,
)
from pylxpweb.models import OperatingMode
from pylxpweb.parameter_freshness import (
    CLOUD_PARAM_REGISTERS,
    ParameterFreshness,
    ParameterSource,
)
from pylxpweb.provenance import EnergyProvenance, unknown_provenance
from pylxpweb.transports.data import (
    BatteryBankData,
    InverterEnergyData,
    InverterRuntimeData,
)

from .._firmware_update_mixin import FirmwareUpdateMixin
from ..base import BaseDevice
from ..models import DeviceInfo, Entity
from ._features import (
    DEVICE_TYPE_CODE_TO_FAMILY,
    GridType,
    InverterFamily,
    InverterFeatures,
    InverterModelInfo,
)
from ._runtime_properties import InverterRuntimePropertiesMixin

_LOGGER = logging.getLogger(__name__)

# What a faulty read of a register can give
_BLANK_REGISTER = 0xFFFF

# Cloud runtime of an inverter with a healthy local link: only a few fields have
# no local register (eg4_web_monitor#858), so it is read on its own
# slow clock, and not on the runtime TTL, to keep the number of portal requests low.
_HYBRID_CLOUD_RUNTIME_INTERVAL_SECONDS = 300.0

# Upper limit for one such read, including login, retries and backoff.  It must
# stay above the client's longest backoff (BACKOFF_MAX_DELAY_SECONDS, waited before
# the request is sent): only a successful request ends the backoff, so a shorter
# limit would cancel every read after a longer portal outage.
_HYBRID_CLOUD_RUNTIME_TIMEOUT_SECONDS = 120.0

# A never-evict battery accumulator (eg4_web_monitor#258) keeps re-presenting a
# battery the firmware stopped surfacing locally, with its last_seen frozen.  In
# the hybrid supplemental gate, a transport battery whose last_seen lags the
# freshest sibling by more than this window is treated as not currently surfaced,
# so the cloud supplement that keeps it live is not silenced.  Kept below the
# integration's 5-minute transport-freshness overlay so the cloud value is
# refreshed before the overlay switches to it.
#
# The same constant is the FLOOR of the whole-feed staleness backstop: the
# effective threshold there scales with the battery cache TTL (see
# _SUPPLEMENTAL_FEED_STALE_TTL_FACTOR) because consumers pin that TTL to their
# poll interval, which can legitimately exceed this window.
_SUPPLEMENTAL_BATTERY_STALE_AFTER = timedelta(minutes=2)

# How long the portal must report no battery at all before the known ones are dropped.
# The client serves an answer for up to a minute, so a count of answers would not do.
_NO_BATTERIES_AFTER_SECONDS = 300.0

# How often an inverter without batteries is asked again.  EG4 Web Monitor counts a
# battery read as current for 30 minutes, so one failed read must not exceed that.
_NO_BATTERIES_RECHECK = timedelta(minutes=10)

# Whole-feed staleness backstop scale factor.  The gate is evaluated while
# refresh() builds its task list — BEFORE this cycle's transport read — so the
# newest last_seen is always ~one poll interval old at evaluation time.  The
# backstop threshold is therefore max(floor, TTL x this factor): 2.5 intervals
# tolerates scheduling jitter and one missed poll on any configured interval,
# while a feed older than that is genuinely frozen.
_SUPPLEMENTAL_FEED_STALE_TTL_FACTOR = 2.5


if TYPE_CHECKING:
    from pylxpweb import LuxpowerClient
    from pylxpweb.clock.model import ClockReading
    from pylxpweb.models import EnergyInfo, InverterRuntime, QuickChargeStatus, SuccessResponse
    from pylxpweb.transports.protocol import InverterTransport


@dataclass
class _BatteryMetadata:
    """Cached battery metadata from cloud API.

    Stores fields only available via cloud (not Modbus).
    """

    battery_type: str = ""
    battery_type_text: str = ""
    model: str = ""


class BaseInverter(FirmwareUpdateMixin, InverterRuntimePropertiesMixin, BaseDevice):
    """Abstract base class for all inverter types.

    All model-specific inverter classes (FlexBOSS, 18KPV, etc.) must inherit
    from this class and implement its abstract methods.

    Attributes:
        runtime: Cached runtime data (power, voltage, current, temperature)
        energy: Cached energy data (daily, monthly, lifetime production)
        batteries: List of battery objects connected to this inverter
    """

    def __init__(
        self,
        client: LuxpowerClient,
        serial_number: str,
        model: str,
        transport: InverterTransport | None = None,
    ) -> None:
        """Initialize inverter.

        Args:
            client: LuxpowerClient instance for API access
            serial_number: Inverter serial number (10-digit)
            model: Inverter model name (e.g., "FlexBOSS21", "18KPV")
            transport: Optional transport for direct local communication
                (Modbus TCP, WiFi dongle). When provided, data fetching
                uses the transport instead of the HTTP API client.
        """
        super().__init__(client, serial_number, model)

        # Optional transport for direct local communication
        self._local_transport = transport

        # Runtime data (refreshed frequently) - PRIVATE: use properties for access
        # HTTP API returns InverterRuntime, transport returns InverterRuntimeData
        self._runtime: InverterRuntime | None = None
        self._transport_runtime: InverterRuntimeData | None = None

        # Energy data (refreshed less frequently) - PRIVATE: use properties for access
        # HTTP API returns EnergyInfo, transport returns InverterEnergyData
        self._energy: EnergyInfo | None = None
        self._transport_energy: InverterEnergyData | None = None

        # Battery bank (aggregate data and individual batteries) - PRIVATE: use properties
        self._battery_bank: Any | None = None  # Will be BatteryBank object
        self._transport_battery: BatteryBankData | None = None

        # Parameters (configuration registers, refreshed hourly)
        self.parameters: dict[str, Any] | None = None
        # True when the LAST parameter fetch read every register range.
        # After a partial/failed fetch this is False and ``parameters`` still
        # holds last-known values for the failed ranges (sticky carry-forward,
        # eg4_web_monitor#282).  Consumers — e.g. the HA integration's hourly
        # parameter throttle — can use this to retry sooner instead of serving
        # a degraded snapshot for the whole refresh interval.
        self.parameters_complete: bool = True
        # Per-setting freshness of ``parameters`` (eg4_web_monitor#724): which
        # read last returned each key, from which source, for which register.
        # Paired with the exact dict it describes; see parameter_freshness.
        self._parameter_read_generation = 0
        self._parameter_freshness: ParameterFreshness | None = None
        self._parameter_freshness_dict: dict[str, Any] | None = None

        # Battery metadata cache (cloud-supplemented for hybrid mode)
        # Stores battery_type, battery_type_text, model keyed by battery serial
        self._battery_metadata: dict[str, _BatteryMetadata] = {}
        self._battery_metadata_time: datetime | None = None
        self._battery_metadata_ttl = timedelta(hours=1)

        # ===== Cache Management =====
        # Parameters cache time tracking
        self._parameters_cache_time: datetime | None = None
        self._parameters_cache_ttl = timedelta(hours=1)  # 1-hour TTL for parameters
        self._parameters_cache_lock = asyncio.Lock()
        # Monotonic invalidation generation. Parameter refreshes snapshot this
        # before their reads so a write can invalidate an in-flight stale
        # snapshot without waiting for the (potentially slow) refresh lock.
        self._parameters_write_seq = 0

        # Runtime data cache
        self._runtime_cache_time: datetime | None = None
        self._runtime_cache_ttl = timedelta(seconds=30)  # 30-second TTL for runtime
        self._runtime_cache_lock = asyncio.Lock()
        # Last cloud read of _runtime with current values. _runtime_cache_time
        # can't tell, because local reads set it too.
        self._cloud_runtime_monotonic: float | None = None
        # Clock and running task of the slow cloud read with a local link
        self._hybrid_cloud_runtime_attempt: float | None = None
        self._hybrid_cloud_runtime_task: asyncio.Task[None] | None = None

        # Energy data cache
        self._energy_cache_time: datetime | None = None
        self._energy_cache_ttl = timedelta(minutes=5)  # 5-minute TTL for energy
        self._energy_cache_lock = asyncio.Lock()

        # Battery data cache.  _battery_cache_time is a SUCCESS signal: it is
        # stamped only when a battery fetch actually delivered data, so
        # consumers (eg4_web_monitor's device-removal completeness check) can
        # treat it as "a battery read has genuinely succeeded".  The transport
        # leg's read_battery() deliberately returns None on a failed/short BMS
        # block read (eg4_web_monitor#261) — that must NOT stamp it.
        self._battery_cache_time: datetime | None = None
        # TTL gate for the transport battery read.  Stamped on every attempt
        # (success or None) so a bank that legitimately reads None every time
        # (a no-BMS secondary) keeps its polling cadence instead of being
        # re-read every cycle.
        self._battery_read_attempt_time: datetime | None = None
        self._battery_cache_ttl = timedelta(seconds=30)  # 30-second TTL for battery
        self._battery_cache_lock = asyncio.Lock()
        # Dedicated clock for the hybrid supplemental cloud battery refresh
        # (eg4_web_monitor#258).  The combined read keeps _battery_cache_time
        # fresh on its own, so the supplemental needs its own TTL gate.
        self._supplemental_battery_http_time: datetime | None = None
        # Since when (monotonic) every read has reported no battery
        self._no_batteries_since: float | None = None

        # ===== Firmware Update Cache =====
        # Initialize firmware update detection (from FirmwareUpdateMixin)
        self._init_firmware_update_cache()

        # ===== Feature Detection =====
        # Detected inverter features and capabilities
        self._features: InverterFeatures = InverterFeatures()
        self._discovered_xp_rating_kw = 0
        self._features_detected: bool = False
        self._device_override: Any | None = None

    def _is_cache_expired(
        self,
        cache_time: datetime | None,
        ttl: timedelta,
        force: bool,
    ) -> bool:
        """Check if cache entry has expired.

        Args:
            cache_time: Timestamp of cached data
            ttl: Time-to-live for this cache
            force: If True, always return True (force refresh)

        Returns:
            True if cache is expired or missing
        """
        if force:
            return True
        if cache_time is None:
            return True
        return (datetime.now() - cache_time) > ttl

    def _invalidate_parameters_cache(self) -> None:
        """Mark cached parameters stale after a successful device write.

        This guarantees the next refresh RE-READS the device — it does not
        guarantee that the pre-write value is never served again. ``parameters``
        still holds the old snapshot, so :meth:`_get_parameter` and the cached
        properties built on it keep returning the pre-write value until that
        refresh lands. That is intentional (dropping the snapshot outright would
        blank every parameter on every control write) and is pinned by tests.

        The generation counter exists so a write that lands mid-refresh cannot
        be masked: the refresh compares generations and declines to stamp a
        snapshot that predates the write. Treat the counter as an ordering
        token only — it is not a write count and nothing should read it as one
        (some paths bump it more than once for a single logical write).
        """
        self._parameters_write_seq += 1
        self._parameters_cache_time = None

    def set_transport_cache_ttls(self) -> None:
        """Adjust cache TTLs based on attached transport type.

        Modbus TCP/Serial transports can be polled every 5s (local network).
        WiFi Dongle transports use 30s (slower protocol).
        Cloud (no transport) keeps defaults (runtime=30s, energy=5min, battery=30s).
        """
        if self._transport is None:
            return
        transport_type = getattr(self._transport, "transport_type", "")
        if transport_type in ("modbus_tcp", "modbus_serial"):
            ttl = timedelta(seconds=5)
        elif transport_type == "wifi_dongle":
            ttl = timedelta(seconds=30)
        else:
            return  # Keep defaults for unknown transport types
        self._runtime_cache_ttl = ttl
        self._energy_cache_ttl = ttl
        self._battery_cache_ttl = ttl
        _LOGGER.debug(
            "Set cache TTLs to %ss for %s (transport: %s)",
            ttl.total_seconds(),
            self.serial_number,
            transport_type,
        )

    def set_cache_ttls(
        self,
        *,
        runtime: timedelta | None = None,
        energy: timedelta | None = None,
        battery: timedelta | None = None,
    ) -> None:
        """Set explicit transport-data cache TTLs (public configuration API).

        Consumers that poll on a custom interval (e.g. Home Assistant) can pin
        the runtime/energy/battery caches to that interval instead of the
        transport-type defaults applied by :meth:`set_transport_cache_ttls`.
        Only the TTLs passed are changed; omitted ones keep their current value.

        Args:
            runtime: New TTL for runtime data, or None to leave unchanged.
            energy: New TTL for energy data, or None to leave unchanged.
            battery: New TTL for battery data, or None to leave unchanged.
        """
        if runtime is not None:
            self._runtime_cache_ttl = runtime
        if energy is not None:
            self._energy_cache_ttl = energy
        if battery is not None:
            self._battery_cache_ttl = battery

    # ============================================================================
    # Transport Accessors (public, read-only)
    # ============================================================================

    @property
    def transport_runtime(self) -> InverterRuntimeData | None:
        """Runtime data from the local transport, or None when not transport-backed."""
        return self._transport_runtime

    @property
    def transport_energy(self) -> InverterEnergyData | None:
        """Energy data from the local transport, or None when not transport-backed."""
        return self._transport_energy

    @property
    def transport_battery(self) -> BatteryBankData | None:
        """Battery-bank data from the local transport, or None when not transport-backed."""
        return self._transport_battery

    def _on_transport_link_down(self) -> None:
        """Stop serving cached transport data once the link is declared down.

        Runtime properties prefer ``_transport_*`` data whenever present, so
        a dead link would otherwise keep serving the last local read forever
        as if it were fresh (eg4-57g / integration #226).  Clearing the
        caches makes runtime fall back to HTTP data in hybrid mode. Energy
        remains unavailable until the local stream returns. The
        transport itself stays attached — reads keep being attempted every
        cycle and a successful probe repopulates these caches immediately.
        """
        self._transport_runtime = None
        self._transport_energy = None
        self._energy_cache_time = None
        self._transport_battery = None

    def _on_local_transport_attached(self) -> None:
        """Apply transport-specific cache TTLs after public attachment."""
        # Direct replacement skips detach. A dedicated HTTP transport may
        # have populated this slot before the local stream took ownership.
        if self._transport_energy is not None and self._transport_energy.from_cloud:
            self._transport_energy = None
        self._energy_cache_time = None
        self.set_transport_cache_ttls()

    def _on_local_transport_detached(self) -> None:
        """Drop local data and restore cloud cache TTLs after detachment."""
        super()._on_local_transport_detached()
        if self._hybrid_cloud_runtime_task is not None:
            self._hybrid_cloud_runtime_task.cancel()
        self._on_transport_link_down()
        self._energy = None
        self._runtime_cache_ttl = timedelta(seconds=30)
        self._energy_cache_ttl = timedelta(minutes=5)
        self._battery_cache_ttl = timedelta(seconds=30)

    # ============================================================================
    # Factory Methods
    # ============================================================================

    @classmethod
    async def from_transport(
        cls,
        transport_or_type: InverterTransport | str,
        *,
        model: str | None = None,
        **config: Any,
    ) -> BaseInverter:
        """Create an inverter from a transport or transport configuration.

        This is the unified factory method for creating transport-backed inverters.
        It accepts either an existing transport object or a connection type string
        with configuration parameters.

        Args:
            transport_or_type: Either an InverterTransport instance, or a connection
                type string ("modbus", "dongle", or "hybrid")
            model: Optional model name override. If not provided, will be
                determined from device type code.
            **config: Configuration parameters when transport_or_type is a string.
                See create_transport() for available options per connection type.

        Returns:
            Configured BaseInverter with transport-backed data

        Raises:
            TransportConnectionError: If transport fails to connect
            TransportReadError: If device type code cannot be read
            ValueError: If connection_type is invalid or required config is missing

        Examples:
            Using an existing transport:
                >>> transport = create_transport("modbus", host="192.168.1.100", ...)
                >>> inverter = await BaseInverter.from_transport(transport)

            Creating transport inline (recommended):
                >>> inverter = await BaseInverter.from_transport(
                ...     "modbus",
                ...     host="192.168.1.100",
                ...     serial="CE12345678",
                ...     port=502,
                ... )

            WiFi dongle:
                >>> inverter = await BaseInverter.from_transport(
                ...     "dongle",
                ...     host="192.168.1.100",
                ...     dongle_serial="BA12345678",
                ...     inverter_serial="CE12345678",
                ... )
        """
        # Import here to avoid circular dependency
        from pylxpweb.transports import create_transport

        # If given a string, create the transport from config
        if isinstance(transport_or_type, str):
            connection_type = transport_or_type
            if connection_type not in ("modbus", "serial", "dongle", "hybrid"):
                raise ValueError(
                    f"Invalid connection type '{connection_type}'. "
                    "Use 'modbus', 'serial', 'dongle', or 'hybrid'."
                )
            transport = create_transport(connection_type, **config)  # type: ignore[call-overload]
        else:
            transport = transport_or_type

        # Delegate to from_modbus_transport which handles the actual creation
        return await cls.from_modbus_transport(transport, model=model)

    @classmethod
    async def from_modbus_transport(
        cls,
        transport: InverterTransport,
        model: str | None = None,
    ) -> BaseInverter:
        """Create an inverter from a Modbus or Dongle transport.

        This factory method creates a BaseInverter (or appropriate subclass)
        that uses the transport for data fetching instead of HTTP API.

        The method:
        1. Connects to the transport (if not already connected)
        2. Reads device type code from register 19 to determine model family
        3. Creates appropriate inverter subclass based on family
        4. Reads initial runtime/energy data

        Args:
            transport: Modbus TCP or WiFi dongle transport (must implement
                InverterTransport protocol)
            model: Optional model name override. If not provided, will be
                determined from device type code.

        Returns:
            Configured BaseInverter (or subclass) with transport-backed data

        Raises:
            TransportConnectionError: If transport fails to connect
            TransportReadError: If device type code cannot be read

        Example:
            >>> from pylxpweb.transports import create_modbus_transport
            >>> transport = create_modbus_transport(
            ...     host="192.168.1.100",
            ...     serial="CE12345678",
            ... )
            >>> inverter = await BaseInverter.from_modbus_transport(transport)
            >>> await inverter.refresh()
            >>> print(f"SOC: {inverter.battery_soc}%")

        Note:
            Most control operations (e.g. set_ac_charge_power) require the
            HTTP API and are not available in transport mode. Quick charge is
            an exception — enable_quick_charge/disable_quick_charge/
            set_quick_charge_minute write registers 233/234 directly over the
            transport. Use transport mode primarily for monitoring.
        """
        # Import here to avoid circular dependency
        from pylxpweb.devices.inverters.generic import GenericInverter

        # Ensure transport is connected
        if not transport.is_connected:
            await transport.connect()

        # Read device type code from register 19 to determine model family
        device_type_code = 0
        type_code_read = False
        model_family = InverterFamily.UNKNOWN
        detected_model = model
        model_info = InverterModelInfo()

        try:
            # Read holding register 19 (HOLD_DEVICE_TYPE_CODE)
            params = await transport.read_parameters(19, 1)
            if params.get(19, _BLANK_REGISTER) != _BLANK_REGISTER:
                device_type_code = params[19]
                type_code_read = True

                # Check for GridBOSS/MIDbox - these are not inverters
                if device_type_code == DEVICE_TYPE_CODE_GRIDBOSS:
                    raise LuxpowerDeviceError(
                        f"Device {transport.serial} is a GridBOSS/MIDbox (device type code 50), "
                        "not an inverter. Use MIDDevice.from_transport() instead."
                    )

                model_family = DEVICE_TYPE_CODE_TO_FAMILY.get(
                    device_type_code, InverterFamily.UNKNOWN
                )
                _LOGGER.debug(
                    "Detected device type code %d -> family %s for %s",
                    device_type_code,
                    model_family.value,
                    transport.serial,
                )

                if device_type_code == DEVICE_TYPE_CODE_SNA_PRO_EU:
                    detected_model = model_info.get_model_name(device_type_code)

                # Read HOLD_MODEL (registers 0-1) for specific model name.
                # This differentiates e.g. FlexBOSS18 vs FlexBOSS21, 12KPV vs 18KPV.
                try:
                    model_params = await transport.read_parameters(0, 2)
                    if 0 in model_params and 1 in model_params:
                        model_info = InverterModelInfo.from_registers(
                            model_params[0], model_params[1]
                        )
                        specific = model_info.get_model_name(device_type_code)
                        if specific and "Unknown" not in specific:
                            detected_model = specific
                            _LOGGER.debug(
                                "HOLD_MODEL for %s: %s (power_rating=%d)",
                                transport.serial,
                                detected_model,
                                model_info.power_rating,
                            )
                except Exception as err:
                    _LOGGER.debug(
                        "Could not read HOLD_MODEL for %s: %s",
                        transport.serial,
                        err,
                    )

                # Fall back to family default if HOLD_MODEL didn't resolve
                if detected_model is None:
                    if model_family == InverterFamily.EG4_HYBRID:
                        detected_model = "18KPV"
                    elif model_family == InverterFamily.EG4_OFFGRID:
                        detected_model = (
                            "6000XP"
                            if device_type_code == DEVICE_TYPE_CODE_SNA_6000XP
                            else "12000XP"
                        )
                    elif model_family == InverterFamily.LXP:
                        detected_model = "LXP"
                    else:
                        detected_model = "Unknown"
        except LuxpowerDeviceError:
            # Re-raise device errors (e.g., GridBOSS detected)
            raise
        except Exception as err:
            _LOGGER.warning(
                "Failed to read device type code for %s: %s, using defaults",
                transport.serial,
                err,
            )
            if detected_model is None:
                detected_model = "Unknown"

        # Ensure model is always set
        if detected_model is None:
            detected_model = "Unknown"

        if device_type_code == DEVICE_TYPE_CODE_SNA_PRO_EU:
            # UNKNOWN selects an empty register set. None keeps the standard
            # input decoder without assigning a control family to this device.
            if hasattr(transport, "inverter_family"):
                transport.inverter_family = None
            if hasattr(transport, "split_phase"):
                transport.split_phase = False

        # Update transport's inverter_family to match detected family
        # This ensures the correct register map is used for read_runtime/read_energy
        # Even if the transport was created with a different/default family
        if (
            model_family != InverterFamily.UNKNOWN
            and hasattr(transport, "inverter_family")
            and transport.inverter_family != model_family
        ):
            _LOGGER.info(
                "Auto-correcting transport family from %s to %s for %s",
                transport.inverter_family,
                model_family.value,
                transport.serial,
            )
            transport.inverter_family = model_family

        # Create a placeholder client (not used for data, only required by init)
        # In transport mode, all data comes from transport, not client
        placeholder_client: Any = None

        # Create GenericInverter with transport
        # Note: We pass None as client since transport handles all data fetching
        inverter = GenericInverter(
            client=placeholder_client,
            serial_number=transport.serial,
            model=detected_model,
            transport=transport,
        )

        # Set detected features using from_device_type_code() which applies
        # all family defaults (split_phase, three_phase_capable, etc.)
        inverter._features = InverterFeatures.from_device_type_code(device_type_code)
        inverter._features.apply_power_rating(model_info)
        if device_type_code == DEVICE_TYPE_CODE_SNA_PRO_EU:
            inverter._features.model_info = model_info
        if model_family == InverterFamily.EG4_OFFGRID:
            inverter._discovered_xp_rating_kw = model_info.get_power_rating_kw(device_type_code)
        # After a failed read, detect_features() has to try again
        inverter._features_detected = type_code_read

        # Propagate the model's PV (MPPT) string count to the transport so it
        # reads/parses pv4-6 registers only for >3-string models.  Residential
        # 3-string models keep the transport default (3) and never read regs
        # 217-222.
        if hasattr(transport, "pv_string_count"):
            transport.pv_string_count = inverter._features.pv_string_count

        _LOGGER.info(
            "Created transport-backed inverter %s (model=%s, family=%s)",
            transport.serial,
            detected_model,
            model_family.value,
        )

        return inverter

    @classmethod
    async def from_dongle_transport(
        cls,
        transport: InverterTransport,
        model: str | None = None,
    ) -> BaseInverter:
        """Create an inverter from a WiFi dongle transport.

        This is an alias for from_modbus_transport() since both methods work
        identically with any transport implementing the InverterTransport protocol.

        Args:
            transport: WiFi dongle transport (DongleTransport instance)
            model: Optional model name override. If not provided, will be
                determined from device type code.

        Returns:
            Configured BaseInverter (or subclass) with transport-backed data

        Raises:
            TransportConnectionError: If transport fails to connect
            TransportReadError: If device type code cannot be read

        Example:
            >>> from pylxpweb.transports import create_dongle_transport
            >>> transport = create_dongle_transport(
            ...     host="192.168.1.100",
            ...     dongle_serial="BA12345678",
            ...     inverter_serial="CE12345678",
            ... )
            >>> inverter = await BaseInverter.from_dongle_transport(transport)
            >>> await inverter.refresh()
            >>> print(f"SOC: {inverter.battery_soc}%")
        """
        return await cls.from_modbus_transport(transport, model=model)

    @property
    def has_transport(self) -> bool:
        """Check if this inverter uses a local transport.

        Returns:
            True if transport mode is active (Modbus/Dongle),
            False if using HTTP API.
        """
        return self._transport is not None

    @property
    def _wants_hybrid_supplemental_runtime(self) -> bool:
        """True when cloud-only live runtime fields need HTTP refreshes in hybrid.

        The EG4 Off-Grid family carries live cloud-only runtime fields — the
        smart-load split (``smartLoadPower`` / ``gridLoadPower``, GH
        eg4_web_monitor#222) — that have no Modbus register, so a healthy
        transport-only refresh loop would freeze them at the setup-time
        ``_runtime`` snapshot.  Every other family reads them on a slower
        clock instead, see :meth:`_start_hybrid_cloud_runtime_read`.
        Extend this consciously if another family needs them more often.
        """
        features = getattr(self, "_features", None)
        if features is None:
            return False
        return features.model_family is InverterFamily.EG4_OFFGRID

    def _start_hybrid_cloud_runtime_read(self) -> None:
        """Start a cloud runtime read, at most every 5 minutes.

        Smart Load Power of an 18kPV or FlexBOSS exists only in the portal's
        answer (eg4_web_monitor#858).  The caller doesn't wait for the read, and
        it takes no lock that a local read needs, so a slow or failing portal
        cannot delay or fail local data.  ``force`` has no effect on the clock.

        This covers every family except EG4_OFFGRID, which has its own read (see
        :attr:`_wants_hybrid_supplemental_runtime`).  The type code can't narrow it
        down: some 18kPVs report code 44 and count as LXP.
        """
        if self._features.model_family is InverterFamily.EG4_OFFGRID:
            return
        if self._hybrid_cloud_runtime_task is not None:
            return
        now = time.monotonic()
        last = self._hybrid_cloud_runtime_attempt
        if last is not None and now - last < _HYBRID_CLOUD_RUNTIME_INTERVAL_SECONDS:
            return
        self._hybrid_cloud_runtime_attempt = now

        task = asyncio.create_task(self._read_hybrid_cloud_runtime())
        self._hybrid_cloud_runtime_task = task
        # The client cancels it on close(), detaching the transport does too
        owned = getattr(self._client, "_background_tasks", None)
        if isinstance(owned, set):
            owned.add(task)
            task.add_done_callback(owned.discard)
        task.add_done_callback(self._on_hybrid_cloud_runtime_done)

    def _on_hybrid_cloud_runtime_done(self, _task: asyncio.Task[None]) -> None:
        self._hybrid_cloud_runtime_task = None

    async def _read_hybrid_cloud_runtime(self) -> None:
        """Read the cloud runtime without touching the local read's lock or clock."""
        try:
            async with asyncio.timeout(_HYBRID_CLOUD_RUNTIME_TIMEOUT_SECONDS):
                runtime = await self._client.api.devices.get_inverter_runtime(self.serial_number)
        except Exception as err:
            _LOGGER.debug("Cloud runtime read failed for %s: %s", self.serial_number, err)
            return
        if runtime.lost:
            # The portal has no connection to the inverter and repeats old values
            _LOGGER.debug("Cloud runtime of %s is not current, ignored", self.serial_number)
            return
        self._runtime = runtime
        self._cloud_runtime_monotonic = time.monotonic()

    @property
    def _wants_hybrid_supplemental_battery(self) -> bool:
        """True when the cloud battery bank needs a supplemental refresh.

        Some firmware pins <=4 batteries to the 4 Modbus battery slots and never
        rotates the rest into view (eg4_web_monitor#258), so a healthy
        transport-only battery refresh leaves those extra batteries frozen at
        their setup-time ``_battery_bank`` snapshot.  When the cloud knows more
        batteries than the transport currently surfaces, a supplemental HTTP
        refresh keeps them live.  Also returns True when the local transport
        surfaces a fresh battery with a serial number not yet in the cached
        cloud bank (eg4_web_monitor#885), such as a battery connected or moved
        onto this inverter while running.  Returns False once the transport and
        cached cloud bank agree, so steady-state hybrid systems make no extra
        cloud call.
        """
        bank = self._battery_bank
        if bank is None:
            return False
        cloud_count = int(getattr(bank, "battery_count", 0) or 0)
        if cloud_count <= 0:
            return self._wants_empty_battery_bank(self._supplemental_battery_http_time)
        transport_battery = self._transport_battery
        if transport_battery is None:
            return True
        # Count non-ghost slots with the canonical predicate. A zero-voltage
        # master carrying another live signal is surfaced-but-degraded; only an
        # all-zero 5002+ slot is absent (#249/#248).
        candidates = [
            batt
            for batt in (getattr(transport_battery, "batteries", None) or [])
            if not batt.is_absent()
        ]
        if not candidates:
            return True
        # Exclude never-evict frozen batteries (eg4_web_monitor#258): on
        # non-rotating firmware the accumulator re-presents a battery the
        # firmware stopped surfacing locally, with its last_seen frozen.  If it
        # counted as surfaced, surfaced would reach cloud_count and silence this
        # very supplement — freezing that battery at its last value.  A battery
        # read in step with the freshest sibling is genuinely surfaced; one
        # materially older was not refreshed this cycle.  The comparison is
        # relative (newest sibling, not wall-clock), so it is poll-interval
        # agnostic and needs no clock read.
        seen = [
            batt.last_seen for batt in candidates if getattr(batt, "last_seen", None) is not None
        ]
        if not seen:
            # No timestamps (legacy transport): keep the count-only gate rather
            # than over-fetching cloud data.
            fresh_candidates = candidates
        elif datetime.now(UTC) - max(seen) > self._supplemental_feed_stale_after():
            # The WHOLE local battery feed is stale — block reads failing for a
            # stretch, or every page pinned/frozen.  The relative check below
            # cannot see this: co-frozen batteries all sit within the window of
            # each other (the newest stamp IS a frozen stamp), so they would all
            # count as "surfaced" and silence the cloud supplement during
            # exactly the outage it exists for (eg4_web_monitor#258, the
            # 2026-06-28 9-hour stall).  Nothing locally fresh, nothing surfaced.
            #
            # The threshold scales with the battery cache TTL (the consumer's
            # poll interval): this property runs BEFORE this cycle's read, so
            # the newest stamp is always ~one interval old — a fixed 2-minute
            # cutoff would fire on EVERY healthy cycle for the UI-supported
            # intervals above 2 minutes, silently turning the supplement into
            # an every-poll cloud fetch.
            fresh_candidates = []
        else:
            newest = max(seen)
            fresh_candidates = [
                batt
                for batt in candidates
                if getattr(batt, "last_seen", None) is not None
                and newest - batt.last_seen <= _SUPPLEMENTAL_BATTERY_STALE_AFTER
            ]
        if cloud_count > len(fresh_candidates):
            return True
        cloud_batteries = getattr(bank, "batteries", None)
        if isinstance(cloud_batteries, (list, tuple)):
            cloud_serials = {
                sn
                for batt in cloud_batteries
                if isinstance(
                    (
                        sn := getattr(batt, "battery_sn", None)
                        or getattr(batt, "serial_number", None)
                    ),
                    str,
                )
                and sn
            }
            if any(
                isinstance((sn := getattr(batt, "serial_number", None)), str)
                and sn
                and sn not in cloud_serials
                for batt in fresh_candidates
            ):
                return True
        return False

    def _supplemental_feed_stale_after(self) -> timedelta:
        """Whole-feed staleness threshold for the supplemental battery gate.

        ``max(floor, battery cache TTL x 2.5)``: default installs (30 s TTL)
        keep the 2-minute floor so a co-frozen feed still trips promptly; a
        user polling every 300 s gets a ~750 s threshold that a healthy
        cycle's one-interval-old stamps never cross.  Falls back to the bare
        floor if the TTL is unavailable.
        """
        ttl = getattr(self, "_battery_cache_ttl", None)
        if isinstance(ttl, timedelta):
            return max(
                _SUPPLEMENTAL_BATTERY_STALE_AFTER,
                ttl * _SUPPLEMENTAL_FEED_STALE_TTL_FACTOR,
            )
        return _SUPPLEMENTAL_BATTERY_STALE_AFTER

    async def refresh(self, force: bool = False, include_parameters: bool = False) -> None:
        """Refresh runtime, energy, battery, and optionally parameters from API.

        This method fetches data concurrently for optimal performance.
        Results are cached with different TTLs based on update frequency.

        When the local transport link is down (``transport_link_down``),
        the transport is still probed — bypassing the cache gate, since
        degraded HTTP fallback fetches stamp the same cache timestamps —
        so the link can recover.  Probes are rate-limited to one per
        LINK_PROBE_MIN_INTERVAL_SECONDS (coordinator paths can call
        refresh() twice per tick); within the interval the call behaves
        as if caches were fresh, and ``force`` cannot exceed the probe
        rate against a dead link.  After the reads, if the link is
        (still) down and cloud credentials exist, runtime, energy, and
        battery are fetched via the HTTP API so values keep moving
        instead of freezing on the last local read (eg4-57g).

        Args:
            force: If True, bypass cache and force fresh data from API
            include_parameters: If True, also refresh parameters (default: False)
        """
        # Prepare tasks to fetch only expired/missing data
        tasks: list[Awaitable[None]] = []

        link_down = self._transport is not None and self.transport_link_down
        if link_down:
            # Every transport read against a down link is a probe: collapse
            # same-tick duplicates to one and suppress the energy/battery
            # reads entirely (one read is enough to detect recovery; the
            # HTTP fallback below keeps data moving meanwhile).
            runtime_expired = self._link_probe_due()
            energy_expired = False
            battery_expired = False
        else:
            runtime_expired = self._is_cache_expired(
                self._runtime_cache_time, self._runtime_cache_ttl, force
            )
            energy_expired = self._is_cache_expired(
                self._energy_cache_time, self._energy_cache_ttl, force
            )
            battery_expired = self._is_cache_expired(
                self._battery_read_attempt_time or self._battery_cache_time,
                self._battery_cache_ttl,
                force,
            )

        # Combined read path: when transport supports read_all_input_data
        # and runtime is expired, read all input registers in one shot
        combined_fn = (
            getattr(self._transport, "read_all_input_data", None) if self._transport else None
        )

        if runtime_expired and combined_fn is not None and not link_down:
            tasks.append(self._fetch_combined_input_data())
        else:
            # Individual read path.  In link-down probe mode the combined
            # read is intentionally bypassed: energy/battery are already
            # gated off above, so this issues only the single cheap runtime
            # probe needed to detect link recovery — not the full
            # all-input-groups read.
            if runtime_expired:
                if link_down:
                    # Cheap check_link gate first (when the transport offers
                    # it): a dead endpoint must not cost the full runtime
                    # read timeout chain every refresh (eg4_web_monitor#587).
                    tasks.append(self._probe_link_then_fetch_runtime())
                else:
                    tasks.append(self._fetch_runtime())

            if energy_expired:
                # Cloud offline-device skip: when pure-HTTP and the portal
                # already reported lost=True (frozen dongle mirror) and we have
                # cached energy, skip redundant getInverterEnergyInfo calls
                # until getInverterRuntime observes lost=False again.
                cloud_offline = (
                    self._transport is None
                    and not force
                    and self._runtime is not None
                    and getattr(self._runtime, "lost", False) is True
                    and self._energy is not None
                )
                if not cloud_offline:
                    tasks.append(self._fetch_energy())

            if battery_expired:
                cloud_offline_bat = (
                    self._transport is None
                    and not force
                    and self._runtime is not None
                    and getattr(self._runtime, "lost", False) is True
                    and self._battery_bank is not None
                )
                should_fetch_battery = not cloud_offline_bat and (
                    self._battery_bank is None
                    or self._battery_bank.battery_count > 0
                    or self._wants_empty_battery_bank(self._battery_cache_time)
                )
                if should_fetch_battery:
                    tasks.append(self._fetch_battery())

        # Hybrid supplemental cloud runtime (GH eg4_web_monitor#222): with a
        # healthy transport attached the read paths above only ever touch
        # _transport_runtime, so cloud-only live fields (the EG4 Off-Grid
        # smart-load split: smartLoadPower / gridLoadPower) would freeze at
        # their setup-time _runtime snapshot.  Ride the same runtime TTL so
        # the cloud call rate matches pure-cloud mode (client-level response
        # caching bounds it further).  The link-down case is covered by
        # _refresh_http_fallback() below, and pure-cloud devices refresh
        # _runtime through _fetch_runtime() already.
        supplemental_http_runtime = (
            runtime_expired
            and self._transport is not None
            and not link_down
            and self._cloud_fallback_available
            and self._wants_hybrid_supplemental_runtime
        )
        if supplemental_http_runtime:
            tasks.append(self._fetch_runtime_http())
        elif self._transport is not None and not link_down and self._cloud_fallback_available:
            self._start_hybrid_cloud_runtime_read()

        # Hybrid supplemental cloud battery (eg4_web_monitor#258): mirror of the
        # supplemental runtime above.  Some firmware exposes only 4 batteries
        # through the 4 Modbus slots and never rotates the rest into view, so a
        # healthy transport-only refresh freezes the extra batteries at their
        # setup-time cloud snapshot.  When the cloud reports more batteries than
        # the transport surfaces, refresh the cloud battery bank so those stay
        # live.  Gated on a dedicated clock at the battery TTL — the combined
        # read keeps _battery_cache_time fresh, so it cannot gate this.  The
        # link-down case is covered by _refresh_http_fallback() below.
        supplemental_http_battery = (
            self._transport is not None
            and not link_down
            and self._cloud_fallback_available
            and self._wants_hybrid_supplemental_battery
            and self._is_cache_expired(
                self._supplemental_battery_http_time, self._battery_cache_ttl, force
            )
        )
        if supplemental_http_battery:
            tasks.append(self._fetch_supplemental_battery_http())

        # Parameters (1hr TTL) - only fetch if explicitly requested
        if include_parameters and self._is_cache_expired(
            self._parameters_cache_time, self._parameters_cache_ttl, force
        ):
            tasks.append(self._fetch_parameters())

        # Execute all needed fetches concurrently
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

        # Degraded cloud fallback (hybrid only): re-check AFTER the reads so
        # both an entry-time down link and a transition that happened during
        # this cycle get HTTP data in the same cycle.  A successful probe
        # above already reset the flag, in which case fresh local data was
        # just stored and no cloud call is made.
        if (
            self._transport is not None
            and self.transport_link_down
            and self._cloud_fallback_available
        ):
            # On the cycle that TRANSITIONS to link-down, the hybrid
            # supplemental fetch above already refreshed the cloud runtime —
            # skip the runtime leg so one cycle never fetches it twice
            # (codex r2 MEDIUM on eg4-1d0).
            await self._refresh_http_fallback(skip_runtime=supplemental_http_runtime)

        self._last_refresh = datetime.now()

    async def _refresh_http_fallback(self, skip_runtime: bool = False) -> None:
        """Fetch runtime/energy/battery from the cloud while the link is down.

        The transport data caches were cleared on the link-down transition
        (``_on_transport_link_down``), so the runtime properties fall back
        to the HTTP data refreshed here.  Client-level response caches keep
        the actual cloud call rate bounded regardless of how often this
        runs.

        Args:
            skip_runtime: Skip the runtime leg.  Set on the link-down
                TRANSITION cycle when the hybrid supplemental fetch already
                refreshed the cloud runtime this cycle (codex r2 MEDIUM).
        """
        fetches: list[Awaitable[None]] = [
            self._fetch_energy_http(),
            self._fetch_battery_http(),
        ]
        if not skip_runtime:
            fetches.append(self._fetch_runtime_http())
        await asyncio.gather(*fetches, return_exceptions=True)

    async def _probe_link_then_fetch_runtime(self) -> None:
        """Link-down probe: cheap ``check_link`` gate before the runtime read.

        When the transport offers ``check_link()`` (single-attempt, short
        timeout), a dead endpoint costs only that bounded probe instead of
        the full runtime-read timeout chain — which Home Assistant would
        otherwise absorb into every coordinator refresh, degrading the
        user-visible poll interval (eg4_web_monitor#587).  A failed probe
        counts as a failed read (growing the probe backoff window); a
        passing probe falls through to the normal runtime read.
        """
        check_link = getattr(self._transport, "check_link", None)
        if check_link is not None and not await check_link():
            self._record_transport_read_failure()
            return
        await self._fetch_runtime()

    async def _fetch_runtime(self) -> None:
        """Fetch runtime data with caching.

        Uses transport if available, otherwise falls back to HTTP API.
        """
        if self._transport is None:
            await self._fetch_runtime_http()
            return
        async with self._runtime_cache_lock:
            try:
                # Use transport for direct local communication
                transport_data = await self._tracked_transport_read(self._transport.read_runtime())
                if self.device_type_code == DEVICE_TYPE_CODE_SNA_PRO_EU:
                    transport_data = transport_data.with_single_phase_eps()
                if self.validate_data and transport_data.is_corrupt(
                    max_power_watts=self._max_power_watts,
                ):
                    _LOGGER.warning(
                        "Corrupt runtime data for %s, keeping cached",
                        self.serial_number,
                    )
                    return
                # Store transport data directly - we'll expose via properties
                self._transport_runtime = transport_data
                self._runtime_cache_time = datetime.now()
            except Exception as err:
                # Keep existing cached data on transport errors
                _LOGGER.debug("Failed to fetch runtime data for %s: %s", self.serial_number, err)

    async def _fetch_runtime_http(self) -> None:
        """Fetch runtime data from the HTTP API with caching."""
        async with self._runtime_cache_lock:
            try:
                runtime_data = await self._client.api.devices.get_inverter_runtime(
                    self.serial_number
                )
                self._runtime = runtime_data
                self._runtime_cache_time = datetime.now()
                if not runtime_data.lost:
                    self._cloud_runtime_monotonic = time.monotonic()
                else:
                    # The portal says the dongle is offline and is serving a
                    # frozen register mirror — arm the energy catch-up
                    # widening for the eventual reconnect delta (#479).
                    self._note_energy_source_stale()
            except Exception as err:
                # Keep existing cached data on API/connection errors
                _LOGGER.debug("Failed to fetch runtime data for %s: %s", self.serial_number, err)

    async def _fetch_energy(self) -> None:
        """Fetch energy data with caching.

        Uses transport if available, otherwise falls back to HTTP API.
        Validates both lifetime monotonicity and daily energy bounds.
        """
        if self._transport is None:
            await self._fetch_energy_http()
            return
        async with self._energy_cache_lock:
            try:
                # Use transport for direct local communication
                transport_data = await self._tracked_transport_read(self._transport.read_energy())
                if self.validate_data and transport_data.is_corrupt():
                    _LOGGER.warning(
                        "Corrupt energy data for %s, keeping cached",
                        self.serial_number,
                    )
                    return
                self._commit_transport_energy(transport_data)
            except Exception as err:
                # Keep existing cached data on transport errors
                _LOGGER.debug("Failed to fetch energy data for %s: %s", self.serial_number, err)

    def _commit_transport_energy(self, energy: InverterEnergyData) -> None:
        """Only a local observation can populate a locally configured counter stream."""
        if energy.from_cloud is True:
            from pylxpweb.transports.http import HTTPTransport

            if isinstance(self._transport, HTTPTransport):
                if self._accept_energy_snapshot(energy, self._http_energy_history):
                    self._transport_energy = energy
                    self._energy_cache_time = datetime.now()
                return
            self._transport_energy = None
            self._energy_cache_time = None
            self._local_energy_history.stale = True
            self._accept_energy_snapshot(energy, self._http_energy_history)
            return
        if self._accept_energy_snapshot(energy, self._local_energy_history):
            self._transport_energy = energy
            self._energy_cache_time = datetime.now()

    async def _fetch_energy_http(self) -> None:
        """Keep the HTTP baseline current, without refreshing an attached local cache."""
        async with self._energy_cache_lock:
            try:
                energy_data = await self._client.api.devices.get_inverter_energy(self.serial_number)
                curr = InverterEnergyData.from_http_response(energy_data)
                if self._accept_energy_snapshot(curr, self._http_energy_history):
                    self._energy = energy_data
                    if not self.has_local_transport:
                        self._energy_cache_time = datetime.now()
            except Exception as err:
                # Keep existing cached data on API/connection errors
                _LOGGER.debug("Failed to fetch energy data for %s: %s", self.serial_number, err)

    async def _fetch_battery(self) -> None:
        """Fetch battery data with caching.

        Uses transport if available, otherwise falls back to HTTP API.
        Note: Transport returns BatteryBankData with aggregate info only
        (individual battery data requires HTTP API).
        """
        if self._transport is None:
            await self._fetch_battery_http()
            return
        async with self._battery_cache_lock:
            try:
                # Use transport for direct local communication
                # Transport returns BatteryBankData with both aggregate and
                # individual battery data from Modbus registers (5000+)
                transport_battery = await self._tracked_transport_read(
                    self._transport.read_battery()
                )
                if transport_battery is not None:
                    if self.validate_data and transport_battery.is_corrupt():
                        _LOGGER.warning(
                            "Corrupt battery data for %s, keeping cached",
                            self.serial_number,
                        )
                        return
                    self._transport_battery = transport_battery
                    # Supplement with cloud metadata (battery type, model)
                    await self._fetch_battery_metadata()
                    self._apply_battery_metadata()
                    self._battery_cache_time = datetime.now()
                self._battery_read_attempt_time = datetime.now()
            except Exception as err:
                # Keep existing cached data on transport errors.  Debug level:
                # this fires every poll during a link outage.
                _LOGGER.debug("Failed to fetch battery data for %s: %s", self.serial_number, err)

    async def _fetch_battery_http(self) -> None:
        """Fetch full battery details from the HTTP API with caching."""
        async with self._battery_cache_lock:
            try:
                battery_data = await self._client.api.devices.get_battery_info(self.serial_number)

                # Create/update battery bank with aggregate data
                await self._update_battery_bank(battery_data)

                # Update individual batteries
                if battery_data.batteryArray:
                    self._no_batteries_since = None
                    await self._update_batteries(battery_data.batteryArray)
                else:
                    self._drop_batteries_when_gone(offline=bool(battery_data.lost))

                self._battery_cache_time = datetime.now()
            except (LuxpowerAPIError, LuxpowerConnectionError, LuxpowerDeviceError) as err:
                # Keep existing cached data on API/connection errors
                self._no_batteries_since = None
                _LOGGER.debug("Failed to fetch battery data for %s: %s", self.serial_number, err)
            except Exception as err:
                # Catch any other exceptions (e.g., ValidationError from unexpected API response)
                # Log at warning level since this indicates an unexpected issue
                self._no_batteries_since = None
                _LOGGER.warning(
                    "Unexpected error fetching battery data for %s: %s (%s)",
                    self.serial_number,
                    err,
                    type(err).__name__,
                )

    def _drop_batteries_when_gone(self, *, offline: bool) -> None:
        """Drop the known batteries when the portal has reported none for a while (#505).

        A list can also be empty although batteries are connected: while the inverter
        is offline, or when it can't talk to them, but then a count is still there.
        """
        bank = self._battery_bank
        if bank is None or offline or bank.battery_count > 0:
            self._no_batteries_since = None
            return
        now = time.monotonic()
        if self._no_batteries_since is None:
            self._no_batteries_since = now
        if bank.batteries and now - self._no_batteries_since >= _NO_BATTERIES_AFTER_SECONDS:
            _LOGGER.info(
                "The portal reports no batteries for %s any more; dropping %d",
                self.serial_number,
                len(bank.batteries),
            )
            bank.batteries = []

    def _wants_empty_battery_bank(self, last_read: datetime | None) -> bool:
        """Whether to read a battery bank whose count is 0.

        At the normal pace while batteries from earlier answers are still there,
        then only now and then, in case one is connected.
        """
        bank = self._battery_bank
        return bank is not None and (
            bool(bank.batteries)
            or self._is_cache_expired(last_read, _NO_BATTERIES_RECHECK, force=False)
        )

    async def _fetch_supplemental_battery_http(self) -> None:
        """Refresh the cloud battery bank in hybrid (eg4_web_monitor#258).

        Mirrors the supplemental cloud runtime fetch: with a healthy transport
        the battery read path only touches ``_transport_battery``, so batteries
        the local registers never surface freeze at their setup-time cloud
        snapshot.  ``_fetch_battery_http`` also stamps ``_battery_cache_time``,
        but the combined read keeps that fresh on its own clock; a dedicated
        timestamp gates this supplemental at the battery TTL.
        """
        await self._fetch_battery_http()
        self._supplemental_battery_http_time = datetime.now()

    async def _fetch_combined_input_data(self) -> None:
        """Fetch runtime, energy, and battery via a single combined read.

        Uses ``read_all_input_data()`` on the transport to read all input
        register groups once, then constructs all three data types from the
        shared snapshot.  Reduces Modbus transactions by ~33%.
        """
        try:
            # refresh() only schedules this path when the transport exposes
            # read_all_input_data — re-fetch via getattr for type narrowing
            # (the method is not part of the InverterTransport protocol).
            combined_fn = getattr(self._transport, "read_all_input_data", None)
            if combined_fn is None:
                return
            runtime, energy, battery = await self._tracked_transport_read(combined_fn())
            if runtime.bms_data_missing is True and self._transport_runtime is not None:
                # The non-fatal bms_data group (regs 80-112) dropped this cycle.
                # Keep the last accepted BMS-derived values instead of
                # installing None/0 for them (#441).  The source is a runtime
                # that already passed validation, from either read path.
                runtime = runtime.with_bms_fields_from(self._transport_runtime)
            if self.device_type_code == DEVICE_TYPE_CODE_SNA_PRO_EU:
                runtime = runtime.with_single_phase_eps()
            if self.validate_data:
                if runtime.is_corrupt(max_power_watts=self._max_power_watts):
                    _LOGGER.warning(
                        "Corrupt runtime in combined read for %s",
                        self.serial_number,
                    )
                    return  # Discard entire combined read
                if energy.is_corrupt():
                    _LOGGER.warning(
                        "Corrupt energy in combined read for %s "
                        "(lifetime counter exceeds absolute ceiling)",
                        self.serial_number,
                    )
                    return
            self._transport_runtime = runtime
            self._runtime_cache_time = datetime.now()
            async with self._energy_cache_lock:
                if not self.transport_link_down:
                    self._commit_transport_energy(energy)
            if battery is not None:
                # Accept battery data only if it passes canary checks.
                # Corrupt battery data is silently skipped, preserving the
                # previous cache while still accepting runtime + energy.
                battery_valid = True
                if self.validate_data and battery.is_corrupt():
                    _LOGGER.warning(
                        "Corrupt battery in combined read for %s",
                        self.serial_number,
                    )
                    battery_valid = False
                if battery_valid:
                    self._transport_battery = battery
                    self._battery_cache_time = datetime.now()
                    await self._fetch_battery_metadata()
                    self._apply_battery_metadata()
        except Exception as err:
            _LOGGER.debug("Combined input read failed for %s: %s", self.serial_number, err)

    async def _fetch_battery_metadata(self) -> None:
        """Fetch battery metadata from cloud API if stale or missing.

        In hybrid mode, Modbus provides runtime battery data but lacks metadata
        like battery_type, battery_type_text, and BMS model. This fetches that
        metadata from the cloud API and caches it with 1-hour TTL.

        No-op when client is None (local-only mode).
        """
        if self._client is None:
            return

        now = datetime.now()
        if (
            self._battery_metadata_time is not None
            and (now - self._battery_metadata_time) < self._battery_metadata_ttl
        ):
            return  # Cache still valid

        try:
            battery_info = await self._client.api.devices.get_battery_info(self.serial_number)
            for module in battery_info.batteryArray:
                self._battery_metadata[module.batterySn] = _BatteryMetadata(
                    battery_type=module.batteryType or "",
                    battery_type_text=module.batteryTypeText or "",
                    model=module.batBmsModelText or "",
                )
            self._battery_metadata_time = now
            _LOGGER.debug(
                "Refreshed battery metadata for %s: %d batteries",
                self.serial_number,
                len(battery_info.batteryArray),
            )
        except Exception as err:
            _LOGGER.debug(
                "Failed to fetch battery metadata for %s: %s",
                self.serial_number,
                err,
            )

    def _apply_battery_metadata(self) -> None:
        """Merge cached cloud metadata into transport BatteryData objects."""
        if not self._battery_metadata or self._transport_battery is None:
            return

        for batt in self._transport_battery.batteries:
            meta = self._battery_metadata.get(batt.serial_number)
            if meta is not None:
                batt.battery_type = meta.battery_type
                batt.battery_type_text = meta.battery_type_text
                if meta.model and not batt.model:
                    batt.model = meta.model

    async def _fetch_parameters(self) -> None:
        """Fetch all parameters with caching.

        Uses transport if available for direct Modbus register reads,
        otherwise fetches from HTTP API (3 concurrent register ranges).

        Register ranges (HTTP mode):
        - Range 1: Registers 0-126 (base parameters)
        - Range 2: Registers 127-253 (extended parameters 1)
        - Range 3: Registers 240-366 (extended parameters 2)
        """
        async with self._parameters_cache_lock:
            write_seq_at_read_start = self._parameters_write_seq
            try:
                # Link-down guard (#206): the runtime/energy/battery legs of
                # refresh() gate their transport reads behind
                # transport_link_down + a rate-limited probe, but parameters
                # walked straight into local Modbus reads.  Against a dead
                # RS485 link a pymodbus read can hang for minutes (Python 3.11
                # asyncio.wait_for cannot interrupt an in-flight read), so a
                # single include_parameters refresh could stall the whole
                # cycle.  While the link is down, skip the local read: fall
                # back to cloud named-parameter reads when a client is
                # available (the HTTP branch below), else skip entirely.
                # Recovery is detected by the runtime probe — a successful
                # transport read clears transport_link_down — so the next
                # parameter refresh reads locally again without a parameter-
                # side probe here.
                link_down = self._transport is not None and self.transport_link_down
                if self._transport is not None and not link_down:
                    # Use transport for direct register reads with named parameter mapping
                    # The read_named_parameters method handles:
                    # - Reading raw register values via Modbus/Dongle
                    # - Converting register addresses to named parameter keys
                    # - Decoding bit field registers (FUNC_*, BIT_*) into individual booleans
                    all_parameters: dict[str, Any] = {}

                    # Read the full holding register range to match HTTP mode
                    # coverage. Modbus reads are cheap and local, so there's
                    # no reason to limit to a subset of registers.
                    # Max 125 registers per Modbus read (protocol limit).
                    register_groups = [
                        (0, 125),  # Registers 0-124
                        (125, 125),  # Registers 125-249
                    ]

                    failed_ranges: list[str] = []
                    local_range_results: list[tuple[int, int, dict[str, Any]]] = []
                    for start, count in register_groups:
                        try:
                            # Use read_named_parameters to get properly decoded parameter names
                            # e.g., {"FUNC_EPS_EN": True, "FUNC_AC_CHARGE": False, ...}
                            named_params = await self._transport.read_named_parameters(start, count)
                            all_parameters.update(named_params)
                            local_range_results.append((start, count, named_params))
                        except Exception as err:
                            failed_ranges.append(f"{start}-{start + count - 1}")
                            _LOGGER.debug(
                                "Failed to read registers %d-%d for %s: %s",
                                start,
                                start + count,
                                self.serial_number,
                                err,
                            )

                    self.parameters_complete = not failed_ranges
                    if all_parameters:
                        if failed_ranges and self.parameters:
                            # Sticky carry-forward (eg4_web_monitor#282; the
                            # #261 fault/warning-code precedent): a dropped
                            # range must not blank previously-known values —
                            # one misrouted dongle response used to wipe every
                            # parameter in registers 125-249 (e.g. the
                            # reg-227 System Charge SOC Limit) for the whole
                            # parameter interval.  Merge the fresh partial
                            # read OVER the last-known parameters so only
                            # successfully re-read ranges change.
                            merged = dict(self.parameters)
                            merged.update(all_parameters)
                            all_parameters = merged
                            _LOGGER.info(
                                "Parameter read for %s incomplete (register "
                                "range(s) %s failed); serving last-known "
                                "values for the failed range(s) and retrying "
                                "on the next parameter refresh",
                                self.serial_number,
                                ", ".join(failed_ranges),
                            )
                        self._install_parameters(
                            all_parameters,
                            source="local",
                            range_results=local_range_results,
                            failed_ranges=failed_ranges,
                            write_during_read=(
                                self._parameters_write_seq != write_seq_at_read_start
                            ),
                        )
                        if (
                            not failed_ranges
                            and self._parameters_write_seq == write_seq_at_read_start
                        ):
                            # Stamp only a FULLY successful read: a partial
                            # one must retry on the next include_parameters
                            # refresh instead of serving a degraded snapshot
                            # for the whole parameter TTL.
                            self._parameters_cache_time = datetime.now()
                        elif not failed_ranges:
                            # A successful write landed after these reads
                            # began. Keep the installed snapshot explicitly
                            # stale so the next access re-reads the device.
                            self._parameters_cache_time = None
                    elif failed_ranges and self.parameters:
                        # Total failure with carried parameters: without this
                        # the staleness signal was silent (#282 review P2).
                        _LOGGER.info(
                            "Parameter read for %s failed entirely (register "
                            "range(s) %s); serving last-known parameters and "
                            "retrying on the next parameter refresh",
                            self.serial_number,
                            ", ".join(failed_ranges),
                        )
                elif link_down and not self._cloud_fallback_available:
                    # Link-down, local-only (no cloud fallback): skip the read.
                    # Preserve #282 sticky-merge semantics — leave
                    # self.parameters and _parameters_cache_time untouched so
                    # the read retries once the link recovers, and flag the
                    # read incomplete so consumers see the degraded state.
                    self.parameters_complete = False
                    _LOGGER.debug(
                        "Skipping local parameter read for %s: transport link "
                        "down and no cloud fallback available",
                        self.serial_number,
                    )
                    return
                else:
                    # Use HTTP API for full parameter access.  Reached by
                    # pure-cloud devices and, per the link-down guard above, by
                    # hybrid devices whose local link is down but which have a
                    # usable cloud client (degraded cloud fallback).
                    # Profile-aware range pruning: only fetch extended range 3
                    # (240..366) when the device profile actually defines
                    # holding registers >= 254 (or when family is unresolved),
                    # saving 33% of expensive cloud remoteRead/read calls on
                    # 2-range inverters.
                    range_starts_list: list[int] = [0, MAX_REGISTERS_PER_READ]
                    needs_extended_range = True
                    try:
                        profile = self.get_profile()
                        if profile.family is not None:
                            needs_extended_range = any(
                                spec.address >= 254
                                and not spec.absent
                                and spec.space.value == "holding"
                                for spec in profile.fields.values()
                            )
                    except Exception:  # noqa: BLE001
                        needs_extended_range = True
                    if needs_extended_range:
                        range_starts_list.append(240)

                    range_starts = tuple(range_starts_list)
                    range_tasks = [
                        self._client.api.control.read_parameters(
                            self.serial_number, start, MAX_REGISTERS_PER_READ
                        )
                        for start in range_starts
                    ]

                    responses = await asyncio.gather(*range_tasks, return_exceptions=True)

                    # Merge all parameter dictionaries.  Starts mirror the
                    # range_tasks list above so failures can be NAMED — "N of
                    # N ranges failed" hides which parameters went stale.
                    all_parameters = {}
                    failed_cloud_ranges: list[str] = []
                    cloud_range_results: list[tuple[int, int, dict[str, Any]]] = []
                    for start, response in zip(range_starts, responses, strict=True):
                        if isinstance(response, BaseException):
                            failed_cloud_ranges.append(
                                f"{start}-{start + MAX_REGISTERS_PER_READ - 1}"
                            )
                            _LOGGER.debug(
                                "Parameter range %d-%d read failed for %s: %s",
                                start,
                                start + MAX_REGISTERS_PER_READ - 1,
                                self.serial_number,
                                response,
                            )
                        else:
                            all_parameters.update(response.parameters)
                            cloud_range_results.append(
                                (start, MAX_REGISTERS_PER_READ, response.parameters)
                            )

                    self.parameters_complete = not failed_cloud_ranges
                    # Only update if we got at least some parameters
                    if all_parameters:
                        if failed_cloud_ranges and self.parameters:
                            # Sticky carry-forward (eg4_web_monitor#282): keep
                            # last-known values for the dropped range(s); only
                            # successfully re-read ranges change.
                            merged = dict(self.parameters)
                            merged.update(all_parameters)
                            all_parameters = merged
                            _LOGGER.info(
                                "Parameter read for %s incomplete (cloud "
                                "register range(s) %s failed); serving "
                                "last-known values for the failed range(s) "
                                "and retrying on the next parameter refresh",
                                self.serial_number,
                                ", ".join(failed_cloud_ranges),
                            )
                        self._install_parameters(
                            all_parameters,
                            source="cloud",
                            range_results=cloud_range_results,
                            failed_ranges=failed_cloud_ranges,
                            write_during_read=(
                                self._parameters_write_seq != write_seq_at_read_start
                            ),
                        )
                        if (
                            not failed_cloud_ranges
                            and self._parameters_write_seq == write_seq_at_read_start
                        ):
                            # Stamp only a FULLY successful read (see the
                            # transport path above).
                            self._parameters_cache_time = datetime.now()
                        elif not failed_cloud_ranges:
                            # Match the transport branch: a write concurrent
                            # with these cloud reads invalidates their snapshot.
                            self._parameters_cache_time = None
                    elif failed_cloud_ranges and self.parameters:
                        # Total failure with carried parameters: without this
                        # the staleness signal was silent (#282 review P2).
                        _LOGGER.info(
                            "Parameter read for %s failed entirely (cloud "
                            "register range(s) %s); serving last-known "
                            "parameters and retrying on the next parameter "
                            "refresh",
                            self.serial_number,
                            ", ".join(failed_cloud_ranges),
                        )
            except (LuxpowerAPIError, LuxpowerConnectionError, LuxpowerDeviceError) as err:
                # Keep existing cached data on API/connection errors
                self.parameters_complete = False
                _LOGGER.debug("Failed to fetch parameters for %s: %s", self.serial_number, err)
            except Exception as err:
                # Catch transport errors as well
                self.parameters_complete = False
                _LOGGER.debug("Failed to fetch parameters for %s: %s", self.serial_number, err)

    def _install_parameters(
        self,
        parameters: dict[str, Any],
        *,
        source: ParameterSource,
        range_results: list[tuple[int, int, dict[str, Any]]],
        failed_ranges: list[str],
        write_during_read: bool,
    ) -> None:
        """Install a read's parameter dict together with its freshness snapshot.

        Runs inside ``_parameters_cache_lock`` with no await, so
        ``parameters`` and ``parameter_freshness`` always change together.
        A carried-forward dict (#282) keeps the previous snapshot's
        observations for the keys this read did not return.
        """
        self._parameter_read_generation += 1
        self._parameter_freshness = ParameterFreshness.from_read(
            self.parameter_freshness,
            generation=self._parameter_read_generation,
            source=source,
            range_results=range_results,
            failed_ranges=failed_ranges,
            installed=parameters,
            write_during_read=write_during_read,
        )
        self._parameter_freshness_dict = parameters
        self.parameters = parameters

    @property
    def parameter_freshness(self) -> ParameterFreshness | None:
        """Per-setting freshness of :attr:`parameters` (eg4_web_monitor#724).

        Says, for each key in ``parameters``, which read last returned it
        (local raw registers or the cloud's named parameters), its read
        generation and the holding register it belongs to, and whether a
        newer read of that register superseded it — so consumers can tell a
        carried, stale alias from a fresh value after partial reads,
        cloud-fallback refills and link flaps. ``parameters`` itself is
        unchanged.

        Returns:
            The snapshot describing the current ``parameters`` dict, or None
            when there is none or ``parameters`` was replaced, or any of its
            keys or values was changed, outside the library's parameter fetch
            (a value the library did not read has no provenance). A read
            following such a change starts without history for the carried
            keys (:meth:`ParameterFreshness.unknown_keys`).
        """
        freshness = self._parameter_freshness
        if (
            freshness is None
            or self.parameters is None
            or self.parameters is not self._parameter_freshness_dict
            or not freshness.describes(self.parameters)
        ):
            return None
        return freshness

    def to_device_info(self) -> DeviceInfo:
        """Convert to device info model.

        Returns:
            DeviceInfo with inverter metadata.
        """
        return DeviceInfo(
            identifiers={("pylxpweb", f"inverter_{self.serial_number}")},
            name=f"{self.model} {self.serial_number}",
            manufacturer="EG4/Luxpower",
            model=self.model,
            sw_version=getattr(self._runtime, "fwCode", None) if self._runtime else None,
        )

    @abstractmethod
    def to_entities(self) -> list[Entity]:
        """Generate entities for this inverter.

        Each inverter model may have different available entities based on
        hardware capabilities. Subclasses must implement this method.

        Returns:
            List of Entity objects for this inverter model.
        """
        ...

    @property
    def model(self) -> str:
        """Get inverter model name.

        Returns the human-readable model name from deviceTypeText provided
        during initialization. This is set during Station.load() from the
        inverterOverview/list API response.

        Returns:
            Inverter model name (e.g., "18KPV", "FlexBOSS21"), or "Unknown" if unavailable.
        """
        return self._model if self._model else "Unknown"

    @property
    def has_data(self) -> bool:
        """Check if inverter has valid runtime data.

        Returns:
            True if runtime data is available (HTTP or transport), False otherwise.
        """
        return self._runtime is not None or self._transport_runtime is not None

    @property
    def power_output(self) -> float | None:
        """Get current load output power (Pload) in watts.

        Unified LOAD-OUTPUT semantics on both paths (eg4-9e4): the Modbus
        source is input register 170 (``output_power``) and the cloud source
        is its reliable mirror ``pLoad170``.  Previously the cloud path read
        ``pinv`` (reg 16), which duplicated :attr:`inverter_power` /
        the ``ac_power`` sensor.

        Returns:
            Load output power in watts, or None if unavailable.
        """
        # Check transport data first
        if self._transport_runtime is not None:
            val = self._transport_runtime.output_power
            return float(val) if val is not None else None

        # Fall back to HTTP data (pLoad170 — older payloads may omit it)
        if self._runtime is None:
            return None
        cloud_val = self._runtime.pLoad170
        return float(cloud_val) if cloud_val is not None else None

    @property
    def _published_http_energy(self) -> EnergyInfo | None:
        """Never substitute a delayed cloud counter for an attached local stream.

        The portal gives no counter day. Only the selected device stream can
        report its own daily reset; an HTTP receipt is not evidence of midnight.
        """
        return None if self.has_local_transport else self._energy

    @property
    def energy_provenance(self) -> dict[str, EnergyProvenance]:
        """Return provenance for the available public energy properties.

        Keys match the numeric property names. The transport snapshot takes
        precedence as a whole, just as those properties do; an unavailable
        transport field does not borrow cloud provenance. Legacy values without
        acquisition evidence have explicit unknown provenance. Access never
        refreshes a timestamp, and HTTP acquisition does not establish a counter day.
        """
        fields = {
            "total_energy_today": ("pv_energy_today", "todayYielding"),
            "total_energy_lifetime": ("pv_energy_total", "totalYielding"),
            "energy_today_charging": ("charge_energy_today", "todayCharging"),
            "energy_today_discharging": ("discharge_energy_today", "todayDischarging"),
            "energy_today_import": ("grid_import_today", "todayImport"),
            "energy_today_export": ("grid_export_today", "todayExport"),
            "energy_today_usage": ("load_energy_today", "todayUsage"),
            "energy_lifetime_charging": ("charge_energy_total", "totalCharging"),
            "energy_lifetime_discharging": ("discharge_energy_total", "totalDischarging"),
            "energy_lifetime_import": ("grid_import_total", "totalImport"),
            "energy_lifetime_export": ("grid_export_total", "totalExport"),
            "energy_lifetime_usage": ("load_energy_total", "totalUsage"),
        }
        result: dict[str, EnergyProvenance] = {}
        for public_name, (transport_field, http_field) in fields.items():
            if self._transport_energy is not None:
                if getattr(self._transport_energy, transport_field) is None:
                    continue
                provenance = self._transport_energy.provenance.get(transport_field)
                field_name = transport_field
            elif self._published_http_energy is not None:
                provenance = self._published_http_energy.provenance.get(http_field)
                field_name = http_field
            else:
                continue
            result[public_name] = provenance or unknown_provenance(
                f"inverter:{self.serial_number}", field_name=field_name
            )
        return result

    @property
    def total_energy_today(self) -> float | None:
        """Get total energy produced today in kWh.

        This is a daily value that resets at midnight (API server time).
        Home Assistant's SensorStateClass.TOTAL_INCREASING handles resets.

        Returns:
            Energy produced today in kWh, or None if unavailable.
        """
        # Check transport data first
        if self._transport_energy is not None:
            val = self._transport_energy.pv_energy_today
            return float(val) if val is not None else None

        # Fall back to HTTP data
        if self._published_http_energy is None:
            return None

        from pylxpweb.constants import scale_energy_value

        raw_value = getattr(self._published_http_energy, "todayYielding", 0)
        return scale_energy_value("todayYielding", raw_value, to_kwh=True)

    @property
    def total_energy_lifetime(self) -> float | None:
        """Get total energy produced lifetime in kWh.

        Returns:
            Total lifetime energy in kWh, or None if unavailable.
        """
        # Check transport data first
        if self._transport_energy is not None:
            val = self._transport_energy.pv_energy_total
            return float(val) if val is not None else None

        # Fall back to HTTP data
        if self._published_http_energy is None:
            return None

        from pylxpweb.constants import scale_energy_value

        raw_value = getattr(self._published_http_energy, "totalYielding", 0)
        return scale_energy_value("totalYielding", raw_value, to_kwh=True)

    @property
    def battery_soc(self) -> int | None:
        """Get battery state of charge percentage.

        Returns:
            Battery SOC (0-100), or None if no data.
        """
        # Check transport data first
        if self._transport_runtime is not None:
            val = self._transport_runtime.battery_soc
            return int(val) if val is not None else None

        # Fall back to HTTP data
        if self._runtime is None:
            return None
        return getattr(self._runtime, "soc", None)

    @property
    def battery_bank(self) -> Any | None:
        """Get battery bank with aggregate data and individual batteries.

        Returns:
            BatteryBank object with batteries list, or None if no battery data.
        """
        return self._battery_bank

    # ============================================================================
    # Additional Energy Statistics Properties
    # ============================================================================

    @property
    def energy_today_charging(self) -> float | None:
        """Get battery charging energy today in kWh.

        Returns:
            Energy charged to battery today in kWh, or None if unavailable.
        """
        if self._transport_energy is not None:
            val = self._transport_energy.charge_energy_today
            return float(val) if val is not None else None
        if self._published_http_energy is None:
            return None
        from pylxpweb.constants import scale_energy_value

        return scale_energy_value(
            "todayCharging", self._published_http_energy.todayCharging, to_kwh=True
        )

    @property
    def energy_today_discharging(self) -> float | None:
        """Get battery discharging energy today in kWh.

        Returns:
            Energy discharged from battery today in kWh, or None if unavailable.
        """
        if self._transport_energy is not None:
            val = self._transport_energy.discharge_energy_today
            return float(val) if val is not None else None
        if self._published_http_energy is None:
            return None
        from pylxpweb.constants import scale_energy_value

        return scale_energy_value(
            "todayDischarging", self._published_http_energy.todayDischarging, to_kwh=True
        )

    @property
    def energy_today_import(self) -> float | None:
        """Get grid import energy today in kWh.

        Returns:
            Energy imported from grid today in kWh, or None if unavailable.
        """
        if self._transport_energy is not None:
            val = self._transport_energy.grid_import_today
            return float(val) if val is not None else None
        if self._published_http_energy is None:
            return None
        from pylxpweb.constants import scale_energy_value

        return scale_energy_value(
            "todayImport", self._published_http_energy.todayImport, to_kwh=True
        )

    @property
    def energy_today_export(self) -> float | None:
        """Get grid export energy today in kWh.

        Returns:
            Energy exported to grid today in kWh, or None if unavailable.
        """
        if self._transport_energy is not None:
            val = self._transport_energy.grid_export_today
            return float(val) if val is not None else None
        if self._published_http_energy is None:
            return None
        from pylxpweb.constants import scale_energy_value

        return scale_energy_value(
            "todayExport", self._published_http_energy.todayExport, to_kwh=True
        )

    @property
    def energy_today_usage(self) -> float | None:
        """Get energy consumption today in kWh.

        Returns:
            Energy consumed by loads today in kWh, or None if unavailable.
        """
        if self._transport_energy is not None:
            val = self._transport_energy.load_energy_today
            return float(val) if val is not None else None
        if self._published_http_energy is None:
            return None
        from pylxpweb.constants import scale_energy_value

        return scale_energy_value("todayUsage", self._published_http_energy.todayUsage, to_kwh=True)

    @property
    def energy_lifetime_charging(self) -> float | None:
        """Get total battery charging energy lifetime in kWh.

        Returns:
            Total energy charged to battery lifetime in kWh, or None if unavailable.
        """
        if self._transport_energy is not None:
            val = self._transport_energy.charge_energy_total
            return float(val) if val is not None else None
        if self._published_http_energy is None:
            return None
        from pylxpweb.constants import scale_energy_value

        return scale_energy_value(
            "totalCharging", self._published_http_energy.totalCharging, to_kwh=True
        )

    @property
    def energy_lifetime_discharging(self) -> float | None:
        """Get total battery discharging energy lifetime in kWh.

        Returns:
            Total energy discharged from battery lifetime in kWh, or None if unavailable.
        """
        if self._transport_energy is not None:
            val = self._transport_energy.discharge_energy_total
            return float(val) if val is not None else None
        if self._published_http_energy is None:
            return None
        from pylxpweb.constants import scale_energy_value

        return scale_energy_value(
            "totalDischarging", self._published_http_energy.totalDischarging, to_kwh=True
        )

    @property
    def energy_lifetime_import(self) -> float | None:
        """Get total grid import energy lifetime in kWh.

        Returns:
            Total energy imported from grid lifetime in kWh, or None if unavailable.
        """
        if self._transport_energy is not None:
            val = self._transport_energy.grid_import_total
            return float(val) if val is not None else None
        if self._published_http_energy is None:
            return None
        from pylxpweb.constants import scale_energy_value

        return scale_energy_value(
            "totalImport", self._published_http_energy.totalImport, to_kwh=True
        )

    @property
    def energy_lifetime_export(self) -> float | None:
        """Get total grid export energy lifetime in kWh.

        Returns:
            Total energy exported to grid lifetime in kWh, or None if unavailable.
        """
        if self._transport_energy is not None:
            val = self._transport_energy.grid_export_total
            return float(val) if val is not None else None
        if self._published_http_energy is None:
            return None
        from pylxpweb.constants import scale_energy_value

        return scale_energy_value(
            "totalExport", self._published_http_energy.totalExport, to_kwh=True
        )

    @property
    def energy_lifetime_usage(self) -> float | None:
        """Get total energy consumption lifetime in kWh.

        Returns:
            Total energy consumed by loads lifetime in kWh, or None if unavailable.
        """
        if self._transport_energy is not None:
            val = self._transport_energy.load_energy_total
            return float(val) if val is not None else None
        if self._published_http_energy is None:
            return None
        from pylxpweb.constants import scale_energy_value

        return scale_energy_value("totalUsage", self._published_http_energy.totalUsage, to_kwh=True)

    async def _update_battery_bank(self, battery_info: Any) -> None:
        """Update battery bank object from API data.

        Args:
            battery_info: BatteryInfo object from API with aggregate data
        """
        from ..battery_bank import BatteryBank

        # Get batParallelNum from runtime data if available
        # This is more reliable than totalNumber for LXP-EU devices where
        # CAN bus BMS communication may fail and return 0
        bat_parallel_num: int | None = None
        if self._runtime is not None and hasattr(self._runtime, "batParallelNum"):
            try:
                if self._runtime.batParallelNum is not None:
                    bat_parallel_num = int(self._runtime.batParallelNum)
            except (ValueError, TypeError):
                pass

        # Create or update battery bank with aggregate data
        if self._battery_bank is None:
            self._battery_bank = BatteryBank(
                client=self._client,
                inverter_serial=self.serial_number,
                battery_info=battery_info,
                bat_parallel_num=bat_parallel_num,
                inverter=self,  # Pass inverter ref for transport runtime access
            )
        else:
            # Update existing battery bank data and bat_parallel_num
            self._battery_bank.data = battery_info
            if bat_parallel_num is not None:
                self._battery_bank._bat_parallel_num = bat_parallel_num
            # Ensure inverter reference is set (in case it was created before)
            if self._battery_bank._inverter is None:
                self._battery_bank._inverter = self

    async def _update_batteries(self, battery_modules: list[Any]) -> None:
        """Update battery objects from API data.

        Args:
            battery_modules: List of BatteryModule objects from API
        """
        from ..battery import Battery

        # Batteries are stored in battery_bank, not directly on inverter
        if self._battery_bank is None:
            return

        # Create Battery objects for each module
        # Use batteryKey to match existing batteries or create new ones
        battery_map = {b.battery_key: b for b in self._battery_bank.batteries}
        updated_batteries = []

        for module in battery_modules:
            battery_key = module.batteryKey

            # Reuse existing Battery object or create new one
            if battery_key in battery_map:
                battery = battery_map[battery_key]
                battery.data = module  # Update data
            else:
                battery = Battery(client=self._client, battery_data=module)

            updated_batteries.append(battery)

        self._battery_bank.batteries = updated_batteries

    # ============================================================================
    # Inverter clock (holding registers 12-14) - read only
    # ============================================================================

    async def read_clock(self) -> ClockReading:
        """Read the inverter's wall clock with one fresh local register read.

        Never served from the parameter cache: a clock value is only useful
        with the time it was read. Hybrid transports read through their local
        side; the cloud API is never used. There is no clock setter (see
        ``pylxpweb.clock``).

        Returns:
            The decoded, timestamped reading.

        Raises:
            ClockUnavailable: No local transport, or the response lacked the registers.
            ClockDecodeError: The registers do not hold a valid date and time.
            TransportError: The read failed.
        """
        from pylxpweb.clock.model import ClockReading as _ClockReading
        from pylxpweb.clock.port import TransportClockPort

        raw = await TransportClockPort(self._transport).read_words()
        return _ClockReading.from_raw(raw)

    # ============================================================================
    # Control Operations - Universal inverter controls
    # ============================================================================

    async def read_parameters(
        self, start_register: int = 0, point_number: int = 127
    ) -> dict[str, Any]:
        """Read configuration parameters from inverter.

        .. deprecated:: 0.3.0
            Use :meth:`refresh(include_parameters=True) <refresh>` to populate
            the :attr:`parameters` property, then access parameters directly
            from :attr:`parameters` or via property accessors like
            :attr:`ac_charge_power_limit`.

        Args:
            start_register: Starting register address
            point_number: Number of registers to read

        Returns:
            Dictionary of parameter name to value mappings

        Example:
            >>> # OLD (deprecated):
            >>> params = await inverter.read_parameters(21, 1)
            >>> params["FUNC_SET_TO_STANDBY"]
            True
            >>>
            >>> # NEW (recommended):
            >>> await inverter.refresh(include_parameters=True)
            >>> inverter.parameters["FUNC_SET_TO_STANDBY"]
            True
        """
        import warnings

        warnings.warn(
            "read_parameters() is deprecated. Use refresh(include_parameters=True) "
            "to populate the 'parameters' property, then access via inverter.parameters "
            "or property accessors like inverter.ac_charge_power_limit.",
            DeprecationWarning,
            stacklevel=2,
        )

        if self._transport is not None:
            # Use transport for direct register reads
            regs = await self._transport.read_parameters(start_register, point_number)
            # Convert to named parameters (simple mapping for now)
            return {f"reg_{addr}": value for addr, value in regs.items()}
        else:
            # Use HTTP API
            response = await self._cloud.api.control.read_parameters(
                self.serial_number, start_register, point_number
            )
            return response.parameters

    async def write_parameters(self, parameters: dict[int, int]) -> bool:
        """Write configuration parameters to inverter.

        Uses transport for direct Modbus register writes when available,
        otherwise falls back to HTTP API.

        Args:
            parameters: Dict of register address to value

        Returns:
            True if successful

        Example:
            >>> # Write a scalar holding register (e.g. on-grid SOC cutoff = 20%).
            >>> # WARNING: Never write raw integers to bitfield registers (21, 110,
            >>> # 179, 233) without read-modify-write — use named setters instead.
            >>> await inverter.write_parameters({105: 20})
        """
        if self._transport is not None:
            # Use transport for direct register writes
            try:
                success = await self._transport.write_parameters(parameters)
                if success:
                    self._invalidate_parameters_cache()
                return success
            except Exception as err:
                _LOGGER.warning(
                    "Failed to write parameters via transport for %s: %s",
                    self.serial_number,
                    err,
                )
                return False
        else:
            # Use HTTP API
            try:
                response = await self._cloud.api.control.write_parameters(
                    self.serial_number, parameters
                )
            except ValueError as err:
                # Bitfield/unmapped registers have no cloud parameter name to
                # write (control.write_parameters raises rather than sending a
                # malformed body). Keep this method's documented bool contract
                # — mirroring the transport branch's catch-and-False — so
                # callers like set_standby_mode degrade instead of crashing.
                _LOGGER.error(
                    "Cannot write parameters via cloud for %s: %s",
                    self.serial_number,
                    err,
                )
                return False

            # Invalidate parameter cache on successful write
            if response.success:
                self._invalidate_parameters_cache()

            return response.success

    # ============================================================================
    # Transport Control Operations - Modbus register-level control
    # ============================================================================

    async def write_transport_bit(
        self,
        register: int,
        bit: int,
        value: bool,
    ) -> bool:
        """Write a single bit in a register using read-modify-write.

        This resolves the bit's named parameter and delegates to the transport's
        operation-lock-held read-modify-write, so a concurrent sibling-bit update
        cannot land between this operation's read and write. Useful for FUNC_EN
        (register 21) and SYS_FUNC (register 110) bit field operations.

        Args:
            register: Register address (e.g., 21 for FUNC_EN)
            bit: Bit position (0-15)
            value: True to set bit, False to clear bit

        Returns:
            True if successful, False if the write failed at the transport
            layer (link down, device rejected the frame)

        Raises:
            LuxpowerDeviceError: If ``register`` is not a mapped bit-field
                register — a single-value register (e.g. holding 67) would be
                blind-overwritten with 0/1 rather than bit-modified, and a
                placeholder or disputed bit name is refused by the named
                write path because its function is not hardware-verified.
                These are caller errors, distinct from a runtime write
                failure, and are raised rather than reported as False.

        Example:
            >>> # Enable AC charge (register 21, bit 7)
            >>> await inverter.write_transport_bit(21, 7, True)
            >>> # Disable forced discharge (register 21, bit 10)
            >>> await inverter.write_transport_bit(21, 10, False)

        Note:
            Only available in transport mode (Modbus/Dongle).
            For HTTP mode, use the specific control methods like enable_ac_charge().
        """
        from pylxpweb.constants.registers import REGISTER_TO_PARAM_KEYS

        if self._transport is None:
            _LOGGER.warning(
                "write_transport_bit() only available in transport mode for %s",
                self.serial_number,
            )
            return False

        # A single-key entry names a VALUE register: the named write path
        # would classify it as a plain value and overwrite the whole 16-bit
        # setpoint with int(True/False). Refuse rather than corrupt (a
        # pre-#260 caller got a raw bit RMW here, never a blind overwrite).
        keys = REGISTER_TO_PARAM_KEYS.get(register)
        if keys is not None and not (
            len(keys) > 1 and all(k.startswith(("FUNC_", "BIT_")) for k in keys)
        ):
            raise LuxpowerDeviceError(
                f"Register {register} is not a bit-field register; "
                "write_transport_bit() would overwrite its value — use "
                "write_transport_register() instead"
            )

        param_key = self._cloud_param_key(register, bit)
        try:
            success = await self._transport.write_named_parameters({param_key: value})
            if success:
                _LOGGER.debug(
                    "Set register %d bit %d (%s) to %s for %s",
                    register,
                    bit,
                    param_key,
                    value,
                    self.serial_number,
                )
                self._invalidate_parameters_cache()
            return success

        except ValueError as err:
            # Named-path refusal (placeholder bit with unverified function,
            # disputed bit position): a caller error, not a runtime write
            # failure — surface it instead of an ambiguous False.
            raise LuxpowerDeviceError(
                f"Refused to write register {register} bit {bit} ({param_key}): {err}"
            ) from err
        except Exception as err:
            _LOGGER.warning(
                "Failed to write bit %d in register %d for %s: %s",
                bit,
                register,
                self.serial_number,
                err,
            )
            return False

    async def write_transport_register(
        self,
        register: int,
        value: int,
    ) -> bool:
        """Write a single register value via transport.

        Args:
            register: Register address
            value: Value to write (0-65535)

        Returns:
            True if successful

        Example:
            >>> # Set AC charge SOC limit to 95%
            >>> await inverter.write_transport_register(67, 95)
            >>> # Set on-grid SOC cutoff to 30%
            >>> await inverter.write_transport_register(105, 30)

        Note:
            Only available in transport mode (Modbus/Dongle).
        """
        if self._transport is None:
            _LOGGER.warning(
                "write_transport_register() only available in transport mode for %s",
                self.serial_number,
            )
            return False

        try:
            success = await self._transport.write_parameters({register: value})
            if success:
                _LOGGER.debug(
                    "Wrote register %d = %d (0x%04X) for %s",
                    register,
                    value,
                    value,
                    self.serial_number,
                )
                self._invalidate_parameters_cache()
            return success
        except Exception as err:
            _LOGGER.warning(
                "Failed to write register %d for %s: %s",
                register,
                self.serial_number,
                err,
            )
            return False

    async def read_transport_register(
        self,
        register: int,
    ) -> int | None:
        """Read a single register value via transport.

        Args:
            register: Register address

        Returns:
            Register value, or None if read failed

        Note:
            Only available in transport mode (Modbus/Dongle).
        """
        if self._transport is None:
            _LOGGER.warning(
                "read_transport_register() only available in transport mode for %s",
                self.serial_number,
            )
            return None

        try:
            values = await self._transport.read_parameters(register, 1)
            return values.get(register)
        except Exception as err:
            _LOGGER.warning(
                "Failed to read register %d for %s: %s",
                register,
                self.serial_number,
                err,
            )
            return None

    # ============================================================================
    # Register-bit helpers (transport ↔ cloud)
    # ============================================================================

    def _require_client(self, register: int, op: str) -> LuxpowerClient:
        """Return the cloud client for a register op, or raise if it is absent.

        Used by the register-bit helpers' cloud branches: with no transport and
        no client there is nowhere to send the read/write. ``op`` is ``"read"``
        or ``"write"`` to reproduce the exact message.
        """
        if self._client is None:
            raise LuxpowerDeviceError(
                f"Register {register} {op} requires a transport or a cloud client"
            )
        return self._client

    @staticmethod
    def _cloud_param_key(register: int, bit: int = 0) -> str:
        """Resolve the cloud API parameter name for a register value or bit.

        Uses ``REGISTER_TO_PARAM_KEYS`` so the cloud (HTTP) path can name the
        register the same way the EG4 API does. For a value register the bit
        index defaults to 0 (the single value key); for a bit field the index
        is the bit position.
        """
        from pylxpweb.constants.registers import REGISTER_TO_PARAM_KEYS

        keys = REGISTER_TO_PARAM_KEYS.get(register)
        if not keys or bit >= len(keys):
            raise LuxpowerDeviceError(
                f"No cloud parameter mapping for register {register} bit {bit}"
            )
        return keys[bit]

    async def _read_modbus_register(self, register: int) -> int:
        """Read a single value register, via transport (raw) or cloud (named param).

        Transport mode reads the raw register directly. Cloud mode reads the
        single named value parameter the API exposes for this register. Bit
        fields must use :meth:`_get_register_bit` instead — the cloud API does
        not return a raw 16-bit value for them.
        """
        if self._transport is not None:
            value = await self.read_transport_register(register)
            if value is None:
                raise LuxpowerDeviceError(
                    f"Register {register} read requires a successful Modbus read"
                )
            return int(value)
        client = self._require_client(register, "read")
        param_key = self._cloud_param_key(register)
        response = await client.api.control.read_parameters(self.serial_number, register, 1)
        # Cloud returns engineering units (possibly a float-like string, e.g.
        # "59.5"); reconstruct the raw register value so callers that re-apply
        # the register scale get the same result as the transport path.
        value = response.parameters.get(param_key)
        for name, address in CLOUD_PARAM_REGISTERS.items():
            if value is None and address == register:
                value = response.parameters.get(name)
        if value in (None, ""):
            raise LuxpowerDeviceError(
                f"Parameter {param_key} (register {register}) was missing from the cloud response"
            )
        raw = float(value)
        return int(round(raw * portal_divisor(register)))

    async def _write_modbus_register(self, register: int, value: int) -> bool:
        """Write a single raw register value, via transport or cloud.

        Cloud mode writes the raw register value directly (``write_parameters``
        keys by register address), so no name mapping or scaling translation is
        needed — the same raw value used by the transport path is written.

        Both routes invalidate the parameter cache on success (the transport
        route inside :meth:`write_transport_register`); see
        :meth:`_invalidate_parameters_cache` for what that does and does not
        guarantee.
        """
        if self._transport is not None:
            success = await self.write_transport_register(register, value)
            if not success:
                raise LuxpowerDeviceError(
                    f"Register {register} write requires a successful Modbus write"
                )
            return True
        client = self._require_client(register, "write")
        response = await client.api.control.write_parameters(self.serial_number, {register: value})
        if response.success:
            self._invalidate_parameters_cache()
        return bool(response.success)

    async def _get_register_bit(self, register: int, bit: int) -> bool:
        """Read a single bit through its named bool parameter on either route."""
        param_key = self._cloud_param_key(register, bit)
        if self._transport is not None:
            from pylxpweb.transports.exceptions import TransportError

            try:
                parameters = await self._transport.read_named_parameters(register, 1)
            except TransportError as err:
                raise LuxpowerDeviceError(
                    f"Named parameter {param_key} (register {register} bit {bit}) "
                    "read failed via transport"
                ) from err
            if param_key not in parameters:
                raise LuxpowerDeviceError(
                    f"Named parameter {param_key} (register {register} bit {bit}) "
                    "was missing from the transport response"
                )
            return bool(parameters[param_key])
        client = self._require_client(register, "read")
        response = await client.api.control.read_parameters(self.serial_number, register, 1)
        value = response.parameters.get(param_key)
        if value in (None, ""):
            raise LuxpowerDeviceError(
                f"Parameter {param_key} (register {register} bit {bit}) "
                "was missing from the cloud response"
            )
        return bool(value)

    async def _set_modbus_register_bit(self, register: int, bit: int, enabled: bool) -> bool:
        """Set/clear a single register bit, via transport or cloud.

        Transport mode writes the named bit through the transport's lock-held
        read-modify-write, preserving concurrent changes to other bits. Cloud
        mode uses the function-control API, which applies the named bit update
        server-side without a raw-register round trip.

        Both routes invalidate the parameter cache on success, so callers do
        not have to; see :meth:`_invalidate_parameters_cache` for what that
        invalidation does and does not guarantee.
        """
        if self._transport is not None:
            from pylxpweb.transports.exceptions import TransportError

            param_key = self._cloud_param_key(register, bit)
            try:
                success = await self._transport.write_named_parameters({param_key: enabled})
            except (TransportError, ValueError) as err:
                raise LuxpowerDeviceError(
                    f"Named parameter {param_key} (register {register} bit {bit}) "
                    "write requires a successful Modbus write"
                ) from err
            if not success:
                raise LuxpowerDeviceError(
                    f"Named parameter {param_key} (register {register} bit {bit}) "
                    "write requires a successful Modbus write"
                )
            self._invalidate_parameters_cache()
            return True
        client = self._require_client(register, "write")
        param_key = self._cloud_param_key(register, bit)
        response = await client.api.control.control_function(self.serial_number, param_key, enabled)
        if response.success:
            self._invalidate_parameters_cache()
        return bool(response.success)

    async def _set_client_first_function_bit(
        self,
        register: int,
        bit: int,
        enabled: bool,
        cloud_write: Callable[[str], Awaitable[SuccessResponse]] | None,
    ) -> bool:
        """Set a function bit through cloud first, or a clientless transport.

        A client-bearing inverter uses its historical dedicated endpoint.
        Otherwise the transport's named-parameter operation holds its lock
        across the complete read-modify-write.

        ``cloud_write`` is the caller's already-bound enable/disable endpoint,
        or None when the inverter carries no client — so it doubles as the
        route selector and there is no unbound-client case to guard against.
        """
        from pylxpweb.transports.exceptions import TransportError

        if cloud_write is not None:
            response = await cloud_write(self.serial_number)
            success = bool(response.success)
        else:
            transport = self._transport
            if transport is None:
                raise LuxpowerDeviceError(
                    f"Register {register} write requires a transport or a cloud client"
                )

            param_key = self._cloud_param_key(register, bit)
            try:
                success = await transport.write_named_parameters({param_key: enabled})
            except (TransportError, ValueError) as err:
                raise LuxpowerDeviceError(
                    f"Named parameter {param_key} (register {register} bit {bit}) "
                    "write requires a successful Modbus write"
                ) from err
            if not success:
                raise LuxpowerDeviceError(
                    f"Named parameter {param_key} (register {register} bit {bit}) "
                    "write requires a successful Modbus write"
                )

        if success:
            self._invalidate_parameters_cache()

        return success

    def _get_parameter(
        self,
        key: str,
        default: int | float | bool | None = 0,
        cast: type[int] | type[float] | type[bool] = int,
    ) -> int | float | bool | None:
        """Get parameter value from cache with default and type casting.

        This method reads from the cached `self.parameters` dictionary, which is
        populated by `refresh(include_parameters=True)` with a 1-hour TTL.

        **NO API CALLS ARE MADE** - this is purely a cache lookup.

        The cache is automatically invalidated on successful parameter writes.

        Helper method to:
        - Reduce code repetition in property accessors
        - Provide consistent default handling
        - Enable type-safe parameter access
        - Support model-specific overrides (for inverters with different mappings)

        Args:
            key: Parameter key name (e.g., "HOLD_AC_CHARGE_POWER_CMD")
            default: Value to return if the parameter is not found. None keeps
                a missing value apart from a real 0
            cast: Type to cast the value to (int, float, or bool)

        Returns:
            Parameter value cast to specified type, default if not found,
            or None if parameters haven't been loaded yet

        Note:
            Subclasses can override this method to map standard parameter names
            to model-specific names if needed for different inverter types.

        Example:
            >>> # Cache hit (no API call)
            >>> self._get_parameter("HOLD_AC_CHARGE_POWER_CMD", None, float)
            5.0
            >>> self._get_parameter("FUNC_EPS_EN", False, bool)
            True
        """
        if self.parameters is None:
            return None

        value = self.parameters.get(key, default)

        # Handle bool explicitly since bool(0) is False but we want the actual bool value
        if cast is bool and isinstance(value, bool):
            return value

        if value is None:
            value = default
        return None if value is None else cast(value)

    def _param_float(self, key: str) -> float | None:
        """Return a cached parameter as float, or None on miss.

        None-on-miss semantics (distinct from :meth:`_get_parameter`, which
        substitutes a default): returns None when parameters have not been
        loaded, or when the key is absent/None; otherwise ``float(value)``.
        """
        if self.parameters is None:
            return None
        value = self.parameters.get(key)
        if value is None:
            return None
        return float(value)

    def _param_int_in_range(self, key: str, low: int, high: int) -> int | None:
        """Return a cached parameter as a range-clamped int, or None on miss.

        None-on-miss semantics like :meth:`_param_float`, but casts to int and
        returns the value only when ``low <= v <= high``; anything outside the
        range, or a value that cannot be cast, yields None.
        """
        if self.parameters is None:
            return None
        value = self.parameters.get(key)
        if value is None:
            return None
        try:
            int_value = int(value)
            return int_value if low <= int_value <= high else None
        except (ValueError, TypeError):
            return None

    async def _write_named_parameter(self, param_key: str, value: object) -> bool:
        """Write a named parameter and invalidate the cache on success.

        Consolidates the common setter tail: write ``str(value)`` to
        ``param_key`` via the cloud control API, drop the parameter cache
        timestamp when the write succeeds, and return the success flag.
        """
        result = await self._cloud.api.control.write_parameter(
            self.serial_number, param_key, str(value)
        )
        if result.success:
            self._invalidate_parameters_cache()
        return result.success

    async def _write_peak_shaving_setpoint(
        self, register: int, raw: int, param_key: str, value: float, label: str
    ) -> bool:
        """Write a peak-shaving setpoint: local register first, cloud fallback.

        Transport-attached (LOCAL/HYBRID) devices write ``raw`` straight to
        ``register`` while the link is up (write_transport_register invalidates
        the parameter cache on success).  When no transport is attached, the
        link is down, or the local write fails, fall back to the cloud
        named-parameter write of ``value`` — the API accepts the engineering
        unit directly.  A failed local write with no client returns False.
        """
        if self._transport is not None and not self.transport_link_down:
            if await self.write_transport_register(register, raw):
                return True
            if self._client is None:
                return False

        if self._client is None:
            raise LuxpowerDeviceError(
                f"Grid peak shaving {label} write requires a transport or a cloud client"
            )

        return await self._write_named_parameter(param_key, value)

    async def set_standby_mode(self, standby: bool) -> bool:
        """Enable or disable standby mode.

        Universal control: All inverters support standby mode.

        Args:
            standby: True to enter standby (power off), False for normal operation

        Returns:
            True if successful; in cloud mode, False if the API rejected the write

        Raises:
            LuxpowerDeviceError: In transport mode, if the Modbus write fails
                (consistent with the other register-bit control operations).

        Example:
            >>> await inverter.set_standby_mode(False)  # Power on
            True
        """
        from pylxpweb.constants import FUNC_EN_BIT_SET_TO_STANDBY, FUNC_EN_REGISTER

        # Bit 9 semantics: 0=Standby, 1=Power On (inverse of the ``standby``
        # argument). Transport mode does an atomic read-modify-write; cloud mode
        # sets the named FUNC_SET_TO_STANDBY bit server-side via control_function
        # instead of the old raw-register RMW (which no-opped in cloud mode
        # because named reads never returned a ``reg_N`` key).
        result = await self._set_modbus_register_bit(
            FUNC_EN_REGISTER, FUNC_EN_BIT_SET_TO_STANDBY, enabled=not standby
        )

        # _set_modbus_register_bit already invalidated on both routes; this
        # re-invalidation is redundant but harmless (the generation counter is
        # an ordering token, not a write count) and is kept deliberately so the
        # invalidation survives any future change to that helper's contract.
        if result:
            self._invalidate_parameters_cache()

        return result

    @property
    def battery_soc_limits(self) -> dict[str, int | None] | None:
        """Get battery SOC discharge limits from cached parameters.

        Universal control: All inverters have SOC limits.

        Returns:
            Dictionary with on_grid_limit (0-100%) and off_grid_limit (0-100%),
            or None if parameters haven't been loaded yet. A limit missing from
            the loaded parameters is None.

        Example:
            >>> limits = inverter.battery_soc_limits
            >>> limits
            {'on_grid_limit': 10, 'off_grid_limit': 20}
        """
        if self.parameters is None:
            return None
        on_grid = self._get_parameter("HOLD_DISCHG_CUT_OFF_SOC_EOD", None, int)
        off_grid = self._get_parameter("HOLD_SOC_LOW_LIMIT_EPS_DISCHG", None, int)

        return {
            "on_grid_limit": None if on_grid is None else int(on_grid),
            "off_grid_limit": None if off_grid is None else int(off_grid),
        }

    async def set_battery_soc_limits(
        self, on_grid_limit: int | None = None, off_grid_limit: int | None = None
    ) -> bool:
        """Set battery SOC discharge limits.

        Universal control: All inverters have SOC protection.

        Args:
            on_grid_limit: On-grid discharge cutoff SOC (0-100%)
            off_grid_limit: Off-grid/EPS discharge cutoff SOC (0-100%)

        Returns:
            True if successful

        Example:
            >>> await inverter.set_battery_soc_limits(on_grid_limit=15, off_grid_limit=20)
            True
        """
        # Validate BOTH inputs before any I/O so an invalid pair never
        # half-applies (the on-grid write used to land before the off-grid
        # value was checked).
        if on_grid_limit is not None and not (
            ONGRID_DISCHARGE_CUTOFF_SOC_MIN <= on_grid_limit <= ONGRID_DISCHARGE_CUTOFF_SOC_MAX
        ):
            raise ValueError(
                "on_grid_limit must be between "
                f"{ONGRID_DISCHARGE_CUTOFF_SOC_MIN} and {ONGRID_DISCHARGE_CUTOFF_SOC_MAX}%"
            )
        if off_grid_limit is not None and not SOC_MIN_PERCENT <= off_grid_limit <= SOC_MAX_PERCENT:
            raise ValueError(
                f"off_grid_limit must be between {SOC_MIN_PERCENT} and {SOC_MAX_PERCENT}%"
            )

        # Write each parameter individually using parameter names. The cache
        # is marked stale as soon as a write has been ATTEMPTED — including
        # when the call raises, times out or is cancelled, since the device
        # may have applied the value before the response was lost — so the
        # next refresh re-reads the device whatever happened. Per
        # _invalidate_parameters_cache this does NOT drop the in-memory
        # snapshot — the pre-write value is served until that refresh lands.
        success = True
        attempted = False
        try:
            if on_grid_limit is not None:
                attempted = True
                result = await self._cloud.api.control.write_parameter(
                    self.serial_number,
                    "HOLD_DISCHG_CUT_OFF_SOC_EOD",
                    str(on_grid_limit),
                )
                success = success and result.success

            if off_grid_limit is not None:
                attempted = True
                result = await self._cloud.api.control.write_parameter(
                    self.serial_number,
                    "HOLD_SOC_LOW_LIMIT_EPS_DISCHG",
                    str(off_grid_limit),
                )
                success = success and result.success
        finally:
            if attempted:
                # Both cache layers: the inverter's parameter snapshot AND the
                # client's short-lived response cache. The control endpoint
                # clears the latter only on an acknowledged write; a write
                # that applied but whose response was lost would otherwise
                # let the next refresh promote the pre-write response. The
                # None guard keeps a local-only placeholder client from
                # masking the original error with a second AttributeError.
                if self._client is not None:
                    self._client.invalidate_cache_for_device(self.serial_number)
                self._invalidate_parameters_cache()

        return success

    # ============================================================================
    # Battery Backup Control (Issue #8)
    # ============================================================================

    async def _set_battery_backup(self, enabled: bool) -> bool:
        """Set battery backup through cloud, or LOCAL when clientless."""
        from pylxpweb.constants import FUNC_EN_BIT_EPS_EN, FUNC_EN_REGISTER

        client = self._client
        cloud_write: Callable[[str], Awaitable[SuccessResponse]] | None = None
        if client is not None:
            cloud_write = (
                client.api.control.enable_battery_backup
                if enabled
                else client.api.control.disable_battery_backup
            )
        return await self._set_client_first_function_bit(
            FUNC_EN_REGISTER,
            FUNC_EN_BIT_EPS_EN,
            enabled,
            cloud_write,
        )

    async def enable_battery_backup(self) -> bool:
        """Enable battery backup (EPS) mode.

        Register 21 bit 0 (FUNC_EPS_EN). Routing is client-first: cloud and
        HYBRID instances keep the dedicated cloud endpoint, while a clientless
        LOCAL instance uses the transport's lock-held named-parameter RMW.

        Universal control: All inverters support EPS mode.

        Returns:
            True if successful; in cloud mode, False if the API rejected the
            write

        Raises:
            LuxpowerDeviceError: If the transport write fails, or if neither
                a transport nor a cloud client is attached.

        Example:
            >>> await inverter.enable_battery_backup()
            True
        """
        return await self._set_battery_backup(enabled=True)

    async def disable_battery_backup(self) -> bool:
        """Disable battery backup (EPS) mode.

        Register 21 bit 0 (FUNC_EPS_EN). Routing is client-first: cloud and
        HYBRID instances keep the dedicated cloud endpoint, while a clientless
        LOCAL instance uses the transport's lock-held named-parameter RMW.

        Universal control: All inverters support EPS mode.

        Returns:
            True if successful; in cloud mode, False if the API rejected the
            write

        Raises:
            LuxpowerDeviceError: If the transport write fails, or if neither
                a transport nor a cloud client is attached.

        Example:
            >>> await inverter.disable_battery_backup()
            True
        """
        return await self._set_battery_backup(enabled=False)

    async def get_battery_backup_status(self) -> bool:
        """Get current battery backup (EPS) mode status.

        Routing is client-first: cloud and HYBRID instances keep the dedicated
        cloud endpoint; a clientless LOCAL instance reads register 21 bit 0
        (FUNC_EPS_EN).

        Universal control: All inverters support EPS mode.

        Returns:
            True if EPS mode is enabled, False otherwise

        Raises:
            LuxpowerDeviceError: If the transport read fails, or if neither a
                transport nor a cloud client is attached.

        Example:
            >>> is_enabled = await inverter.get_battery_backup_status()
            >>> is_enabled
            True
        """
        from pylxpweb.constants import FUNC_EN_BIT_EPS_EN, FUNC_EN_REGISTER

        if self._client is not None:
            return await self._client.api.control.get_battery_backup_status(self.serial_number)
        return await self._get_register_bit(FUNC_EN_REGISTER, FUNC_EN_BIT_EPS_EN)

    async def _set_battery_backup_ctrl(self, enabled: bool) -> bool:
        """Set battery backup control through cloud, or LOCAL when clientless."""
        from pylxpweb.constants import (
            FUNC_EN_2_BIT_BATTERY_BACKUP_CTRL,
            FUNC_EN_2_REGISTER,
        )

        client = self._client
        cloud_write: Callable[[str], Awaitable[SuccessResponse]] | None = None
        if client is not None:
            cloud_write = (
                client.api.control.enable_battery_backup_ctrl
                if enabled
                else client.api.control.disable_battery_backup_ctrl
            )
        return await self._set_client_first_function_bit(
            FUNC_EN_2_REGISTER,
            FUNC_EN_2_BIT_BATTERY_BACKUP_CTRL,
            enabled,
            cloud_write,
        )

    async def enable_battery_backup_ctrl(self) -> bool:
        """Enable battery backup control mode (working mode).

        This controls FUNC_BATTERY_BACKUP_CTRL, which is distinct from
        enable_battery_backup() which controls FUNC_EPS_EN (EPS/off-grid mode).

        Battery backup control is a working mode setting that affects how
        the inverter manages battery reserves for backup power.

        Universal control: All inverters support this working mode.

        Register 233 bit 1 (FUNC_BATTERY_BACKUP_CTRL). Routing is client-first:
        cloud and HYBRID instances keep the dedicated cloud endpoint, while a
        clientless LOCAL instance uses the transport's lock-held named RMW.

        Returns:
            True if successful; in cloud mode, False if the API rejected the
            write

        Raises:
            LuxpowerDeviceError: If the transport write fails, or if neither
                a transport nor a cloud client is attached.

        Example:
            >>> await inverter.enable_battery_backup_ctrl()
            True
        """
        return await self._set_battery_backup_ctrl(enabled=True)

    async def disable_battery_backup_ctrl(self) -> bool:
        """Disable battery backup control mode (working mode).

        This controls FUNC_BATTERY_BACKUP_CTRL, which is distinct from
        disable_battery_backup() which controls FUNC_EPS_EN (EPS/off-grid mode).

        Battery backup control is a working mode setting that affects how
        the inverter manages battery reserves for backup power.

        Universal control: All inverters support this working mode.

        Register 233 bit 1 (FUNC_BATTERY_BACKUP_CTRL). Routing is client-first:
        cloud and HYBRID instances keep the dedicated cloud endpoint, while a
        clientless LOCAL instance uses the transport's lock-held named RMW.

        Returns:
            True if successful; in cloud mode, False if the API rejected the
            write

        Raises:
            LuxpowerDeviceError: If the transport write fails, or if neither
                a transport nor a cloud client is attached.

        Example:
            >>> await inverter.disable_battery_backup_ctrl()
            True
        """
        return await self._set_battery_backup_ctrl(enabled=False)

    async def get_battery_backup_ctrl_status(self) -> bool:
        """Get current battery backup control status (register 233 bit 1).

        Routing is client-first: cloud and HYBRID instances use the dedicated
        cloud getter; a clientless LOCAL instance reads
        FUNC_BATTERY_BACKUP_CTRL through the attached transport.

        Returns:
            True if battery backup control is enabled, False otherwise.

        Raises:
            LuxpowerDeviceError: If the transport read fails, or if neither a
                transport nor a cloud client is attached.

        Example:
            >>> enabled = await inverter.get_battery_backup_ctrl_status()
            >>> enabled
            True
        """
        from pylxpweb.constants import (
            FUNC_EN_2_BIT_BATTERY_BACKUP_CTRL,
            FUNC_EN_2_REGISTER,
        )

        if self._client is not None:
            return await self._client.api.control.get_battery_backup_ctrl_status(self.serial_number)
        return await self._get_register_bit(FUNC_EN_2_REGISTER, FUNC_EN_2_BIT_BATTERY_BACKUP_CTRL)

    # ============================================================================
    # Green Mode Control (Off-Grid Mode in Web Monitor)
    # ============================================================================

    async def _set_green_mode(self, enabled: bool) -> bool:
        """Set green mode through cloud, or LOCAL when no client exists.

        Register 110 bit 14 (FUNC_GREEN_EN, hardware toggle-verified
        2026-07-21, eg4_web_monitor #476). A client-bearing inverter keeps
        the historical cloud route, even when a HYBRID local transport is
        attached. A clientless LOCAL inverter uses the transport's named
        parameter API, whose operation lock spans the full read-modify-write.
        """
        from pylxpweb.constants import FUNC_SYS_BIT_GREEN_EN, FUNC_SYS_REGISTER

        client = self._client
        cloud_write: Callable[[str], Awaitable[SuccessResponse]] | None = None
        if client is not None:
            cloud_write = (
                client.api.control.enable_green_mode
                if enabled
                else client.api.control.disable_green_mode
            )
        return await self._set_client_first_function_bit(
            FUNC_SYS_REGISTER,
            FUNC_SYS_BIT_GREEN_EN,
            enabled,
            cloud_write,
        )

    async def enable_green_mode(self) -> bool:
        """Enable green mode (off-grid mode in the web monitoring display).

        Green Mode controls the off-grid operating mode toggle visible in the
        EG4 web monitoring interface. When enabled, the inverter operates in
        an off-grid optimized configuration.

        Note: This is FUNC_GREEN_EN in register 110 (bit 14), distinct from
        FUNC_EPS_EN (battery backup/EPS mode) in register 21.

        Route selection is client-first for compatibility: cloud-created and
        HYBRID instances use the cloud function-control endpoint. A
        transport-created LOCAL instance with no cloud client uses the
        lock-held named-parameter RMW on its transport.

        Universal control: All inverters support green mode.

        Returns:
            True if successful; in cloud mode, False if the API rejected the
            write

        Raises:
            LuxpowerDeviceError: On the transport route, if the Modbus write
                fails; or, on any route, if the instance has neither a
                transport nor a cloud client attached.

        Example:
            >>> await inverter.enable_green_mode()
            True
        """
        return await self._set_green_mode(enabled=True)

    async def disable_green_mode(self) -> bool:
        """Disable green mode (off-grid mode in the web monitoring display).

        Green Mode controls the off-grid operating mode toggle visible in the
        EG4 web monitoring interface. When disabled, the inverter operates in
        standard grid-tied configuration.

        Note: This is FUNC_GREEN_EN in register 110 (bit 14), distinct from
        FUNC_EPS_EN (battery backup/EPS mode) in register 21.

        Route selection is client-first for compatibility: cloud-created and
        HYBRID instances use the cloud function-control endpoint. A
        transport-created LOCAL instance with no cloud client uses the
        lock-held named-parameter RMW on its transport.

        Universal control: All inverters support green mode.

        Returns:
            True if successful; in cloud mode, False if the API rejected the
            write

        Raises:
            LuxpowerDeviceError: On the transport route, if the Modbus write
                fails; or, on any route, if the instance has neither a
                transport nor a cloud client attached.

        Example:
            >>> await inverter.disable_green_mode()
            True
        """
        return await self._set_green_mode(enabled=False)

    async def get_green_mode_status(self) -> bool:
        """Get current green mode (off-grid mode) status.

        Green Mode controls the off-grid operating mode toggle visible in the
        EG4 web monitoring interface. Cloud-created and HYBRID instances keep
        the historical cloud status endpoint. A clientless LOCAL instance
        reads register 110 bit 14 directly.

        Universal control: All inverters support green mode.

        Returns:
            True if green mode is enabled, False otherwise

        Raises:
            LuxpowerDeviceError: On the transport route, if the Modbus read
                fails; or, on any route, if the instance has neither a
                transport nor a cloud client attached.

        Example:
            >>> is_enabled = await inverter.get_green_mode_status()
            >>> is_enabled
            True
        """
        from pylxpweb.constants import FUNC_SYS_BIT_GREEN_EN, FUNC_SYS_REGISTER

        if self._client is not None:
            return await self._client.api.control.get_green_mode_status(self.serial_number)
        return await self._get_register_bit(FUNC_SYS_REGISTER, FUNC_SYS_BIT_GREEN_EN)

    @property
    def green_mode_enabled(self) -> bool | None:
        """Get green mode status from cached parameters.

        Green Mode controls the off-grid operating mode toggle visible in the
        EG4 web monitoring interface.

        Returns:
            True if green mode is enabled, False if disabled, or None when
            the status is UNKNOWN: parameters not loaded, or the loaded
            parameters do not carry ``FUNC_GREEN_EN`` at all (e.g. a
            partial read that missed register 110) — absence must not
            masquerade as "disabled". Local reads decode bit 14 of register
            110 on every family (hardware-verified 2026-07-21,
            eg4_web_monitor #476).

        Example:
            >>> enabled = inverter.green_mode_enabled
            >>> enabled
            True
        """
        if self.parameters is None:
            return None
        value = self.parameters.get("FUNC_GREEN_EN")
        return bool(value) if value is not None else None

    # ============================================================================
    # AC Charge Power Control (Issue #9)
    # ============================================================================

    async def set_ac_charge_power(self, power_kw: float) -> bool:
        """Set AC charge power limit.

        The kW scale rests on EG4 hybrids only. Off-grid models use
        another unit in register 66 (docs/registers/FAMILIES.md).

        The portal writes the value. Without a cloud connection, an EG4 hybrid
        gets it through its local connection; other models raise.

        Args:
            power_kw: Power limit in kilowatts (0.0 to 15.0)

        Returns:
            True if successful

        Raises:
            ValueError: If power_kw is out of valid range
            LuxpowerDeviceError: Without a cloud connection, unless this is an
                EG4 hybrid with a local connection

        Example:
            >>> await inverter.set_ac_charge_power(5.0)
            True
        """
        if not 0.0 <= power_kw <= 15.0:
            raise ValueError(f"AC charge power must be between 0.0 and 15.0 kW, got {power_kw}")

        if (
            self._transport is not None
            and not self._cloud_fallback_available
            and self._features.model_family is InverterFamily.EG4_HYBRID
        ):
            # 0.1 kW steps, confirmed for this family only
            return await self.write_transport_register(
                HOLD_AC_CHARGE_POWER_CMD, round(power_kw * 10)
            )

        # API accepts kW values directly
        return await self._write_named_parameter("HOLD_AC_CHARGE_POWER_CMD", power_kw)

    @property
    def ac_charge_power_limit(self) -> float | None:
        """Get current AC charge power limit from cached parameters.

        The kW scale rests on EG4 hybrids only. Off-grid models use
        another unit in register 66 (docs/registers/FAMILIES.md).

        Returns:
            Current power limit in kilowatts, or None if not loaded or missing

        Example:
            >>> power = inverter.ac_charge_power_limit
            >>> power
            5.0
        """
        value = self._get_parameter("HOLD_AC_CHARGE_POWER_CMD", None, float)
        return float(value) if value is not None else None

    # ============================================================================
    # PV Charge Power Control (Issue #10)
    # ============================================================================

    async def set_pv_charge_power(self, power_kw: int) -> bool:
        """Set PV (forced) charge power limit.

        The kW scale rests on EG4 hybrids and an LXP-EU 12K. The unit in
        register 74 is unknown off-grid (docs/registers/FAMILIES.md).

        Args:
            power_kw: Power limit in kilowatts (0 to 15, integer values only)

        Returns:
            True if successful

        Raises:
            ValueError: If power_kw is out of valid range

        Example:
            >>> await inverter.set_pv_charge_power(10)
            True
        """
        if not 0 <= power_kw <= 15:
            raise ValueError(f"PV charge power must be between 0 and 15 kW, got {power_kw}")

        # API accepts integer kW values directly
        return await self._write_named_parameter("HOLD_FORCED_CHG_POWER_CMD", power_kw)

    @property
    def pv_charge_power_limit(self) -> int | None:
        """Get current PV (forced) charge power limit from cached parameters.

        The kW scale rests on EG4 hybrids and an LXP-EU 12K. The unit in
        register 74 is unknown off-grid (docs/registers/FAMILIES.md).

        Returns:
            Current power limit in kilowatts (integer), or None if not loaded or missing

        Example:
            >>> power = inverter.pv_charge_power_limit
            >>> power
            10
        """
        value = self._get_parameter("HOLD_FORCED_CHG_POWER_CMD", None, int)
        return int(value) if value is not None else None

    # ============================================================================
    # Grid Peak Shaving Control (Issue #11)
    # ============================================================================

    async def set_grid_peak_shaving_power(self, power_kw: float) -> bool:
        """Set grid peak shaving power limit, time period 1 (register 206).

        Universal control: Most inverters support peak shaving.

        Transport-attached (LOCAL/HYBRID) devices write the raw deci-kW value
        (``round(power_kw * 10)``) directly to holding register 206 while the
        local link is up, falling back to the cloud named-parameter write when
        no transport is attached, the link is down, or the local write fails.
        The raw encoding is VERIFIED deci-kW (pylxpweb#158 wrote raw 41 -> 4.1
        kW on the portal/LCD; a 2026-07-04 live cloud test wrote "12" -> read
        back "12"; eg4_web_monitor#328).

        Mode-off behavior (handled by the integration UX, NOT gated here):
        the firmware only accepts peak-shaving power writes while
        FUNC_GRID_PEAK_SHAVING (register 179 bit 7) is ON — the cloud NAKs a
        write with a param-specific DATAFRAME_TIMEOUT when the mode is OFF, and
        the firmware ZEROES this setpoint when the mode deactivates (live
        FlexBOSS21 test: write 12 with mode on -> readback 12 -> mode off ->
        readback 0).

        Args:
            power_kw: Power limit in kilowatts (0.0 to 25.5)

        Returns:
            True if successful

        Raises:
            ValueError: If power_kw is out of valid range

        Example:
            >>> await inverter.set_grid_peak_shaving_power(7.0)
            True
        """
        if not 0.0 <= power_kw <= 25.5:
            raise ValueError(
                f"Grid peak shaving power must be between 0.0 and 25.5 kW, got {power_kw}"
            )

        from pylxpweb.constants import HOLD_GRID_PEAK_SHAVING_POWER

        return await self._write_peak_shaving_setpoint(
            HOLD_GRID_PEAK_SHAVING_POWER,
            round(power_kw * 10),
            "_12K_HOLD_GRID_PEAK_SHAVING_POWER",
            power_kw,
            "power",
        )

    @property
    def grid_peak_shaving_power_limit(self) -> float | None:
        """Get current grid peak shaving power limit from cached parameters.

        Universal control: Most inverters support peak shaving.

        Works across all transports: the local name map now includes register
        206 (``_12K_HOLD_GRID_PEAK_SHAVING_POWER``, raw encoding VERIFIED
        deci-kW), and the transport decode scales the raw value to the cloud kW
        string (raw 120 -> "12"), so a LOCAL/HYBRID parameter refresh feeds this
        property the same kW value the cloud path does — ``float()`` then yields
        the correct kW either way (eg4_web_monitor#328).

        Returns None — never a fabricated 0.0 — when the parameter key is
        absent (parameters not yet loaded, or a partial read that missed the
        register), so a key-miss reads as "value unavailable", not "setpoint is
        0 kW" (eg4-gfu5 codex HIGH).

        Returns:
            Current power limit in kilowatts, or None if parameters are not
            loaded or do not contain the key.

        Example:
            >>> power = inverter.grid_peak_shaving_power_limit
            >>> power
            7.0
        """
        return self._param_float("_12K_HOLD_GRID_PEAK_SHAVING_POWER")

    async def set_grid_peak_shaving_power_2(self, power_kw: float) -> bool:
        """Set grid peak shaving power limit, time period 2 (register 232).

        Universal control: Most inverters support peak shaving.

        Transport-attached (LOCAL/HYBRID) devices write the raw deci-kW value
        (``round(power_kw * 10)``) directly to holding register 232 while the
        local link is up, falling back to the cloud named-parameter write when
        no transport is attached, the link is down, or the local write fails.
        The register location is portal-correlated (a 2026-06-12 two-device
        cloud window sweep named this key at (232,1)); the deci-kW raw
        encoding is same-family inference from register 206, whose encoding
        is VERIFIED (pylxpweb#158, eg4_web_monitor#328).

        Mode-off behavior (handled by the integration UX, NOT gated here):
        the NAK/zeroing behavior is proven only for register 206 — the
        firmware rejects writes (DATAFRAME_TIMEOUT) while
        FUNC_GRID_PEAK_SHAVING (register 179 bit 7) is OFF and zeroes that
        setpoint when the mode deactivates.  The same behaviour is expected
        for register 232 but has not been observed.

        Args:
            power_kw: Power limit in kilowatts (0.0 to 25.5)

        Returns:
            True if successful

        Raises:
            ValueError: If power_kw is out of valid range

        Example:
            >>> await inverter.set_grid_peak_shaving_power_2(4.5)
            True
        """
        if not 0.0 <= power_kw <= 25.5:
            raise ValueError(
                f"Grid peak shaving power must be between 0.0 and 25.5 kW, got {power_kw}"
            )

        from pylxpweb.constants import HOLD_GRID_PEAK_SHAVING_POWER_2

        return await self._write_peak_shaving_setpoint(
            HOLD_GRID_PEAK_SHAVING_POWER_2,
            round(power_kw * 10),
            "_12K_HOLD_GRID_PEAK_SHAVING_POWER_2",
            power_kw,
            "power",
        )

    @property
    def grid_peak_shaving_power_2_limit(self) -> float | None:
        """Get current grid peak shaving power 2 limit from cached parameters.

        Universal control: Most inverters support peak shaving.

        Works across all transports: the local name map includes register
        232 (``_12K_HOLD_GRID_PEAK_SHAVING_POWER_2``, portal-correlated
        location; deci-kW raw encoding is same-family inference from
        register 206), and the transport decode scales the raw value to the
        cloud kW string, so a LOCAL/HYBRID parameter refresh feeds this
        property the same kW value the cloud path does.

        Returns None — never a fabricated 0.0 — when the parameter key is
        absent (parameters not yet loaded, or a partial read that missed the
        register), so a key-miss reads as "value unavailable", not "setpoint is
        0 kW".

        Returns:
            Current power limit in kilowatts, or None if parameters are not
            loaded or do not contain the key.

        Example:
            >>> power = inverter.grid_peak_shaving_power_2_limit
            >>> power
            4.5
        """
        return self._param_float("_12K_HOLD_GRID_PEAK_SHAVING_POWER_2")

    async def set_grid_peak_shaving_soc(self, percent: int) -> bool:
        """Set grid peak shaving SOC threshold, time period 1 (register 207).

        Universal control: Most inverters support peak shaving.

        Transport-attached (LOCAL/HYBRID) devices write the raw 1:1 percent
        directly to holding register 207 while the local link is up, falling
        back to the cloud named-parameter write when no transport is attached,
        the link is down, or the local write fails.  The register location and
        raw 1:1 encoding are portal-correlated (2026-06-12 two-device cloud
        window sweep, raw-vs-named cross-check raw 80 -> "80").

        Mode-off behavior (handled by the integration UX, NOT gated here):
        whether the firmware rejects SOC writes while FUNC_GRID_PEAK_SHAVING
        (register 179 bit 7) is OFF is unverified — the NAK/zeroing behavior
        is proven only for the power register 206.

        Args:
            percent: SOC percentage (0 to 100)

        Returns:
            True if successful

        Raises:
            ValueError: If percent is out of valid range

        Example:
            >>> await inverter.set_grid_peak_shaving_soc(80)
            True
        """
        if not 0 <= percent <= 100:
            raise ValueError(f"Grid peak shaving SOC must be between 0 and 100%, got {percent}")

        from pylxpweb.constants import HOLD_GRID_PEAK_SHAVING_SOC

        return await self._write_peak_shaving_setpoint(
            HOLD_GRID_PEAK_SHAVING_SOC,
            percent,
            "_12K_HOLD_GRID_PEAK_SHAVING_SOC",
            percent,
            "SOC",
        )

    @property
    def grid_peak_shaving_soc(self) -> int | None:
        """Get current grid peak shaving SOC threshold from cached parameters.

        Universal control: Most inverters support peak shaving.

        Register 207 is raw 1:1 percent (portal-correlated, 2026-06-12
        sweep), so cloud and LOCAL/HYBRID reads feed this property the same
        value.

        Returns:
            Current SOC threshold percentage (0-100), or None if parameters
            are not loaded or do not contain the key.

        Example:
            >>> soc = inverter.grid_peak_shaving_soc
            >>> soc
            80
        """
        return self._param_int_in_range("_12K_HOLD_GRID_PEAK_SHAVING_SOC", 0, 100)

    async def set_grid_peak_shaving_soc_2(self, percent: int) -> bool:
        """Set grid peak shaving SOC threshold, time period 2 (register 218).

        Universal control: Most inverters support peak shaving.

        Transport-attached (LOCAL/HYBRID) devices write the raw 1:1 percent
        directly to holding register 218 while the local link is up, falling
        back to the cloud named-parameter write when no transport is attached,
        the link is down, or the local write fails.  The register location and
        raw 1:1 encoding are portal-correlated (2026-06-12 two-device cloud
        window sweep, raw-vs-named cross-check raw 50 -> "50").

        Mode-off behavior (handled by the integration UX, NOT gated here):
        whether the firmware rejects SOC writes while FUNC_GRID_PEAK_SHAVING
        (register 179 bit 7) is OFF is unverified — the NAK/zeroing behavior
        is proven only for the power register 206.

        Args:
            percent: SOC percentage (0 to 100)

        Returns:
            True if successful

        Raises:
            ValueError: If percent is out of valid range

        Example:
            >>> await inverter.set_grid_peak_shaving_soc_2(50)
            True
        """
        if not 0 <= percent <= 100:
            raise ValueError(f"Grid peak shaving SOC must be between 0 and 100%, got {percent}")

        from pylxpweb.constants import HOLD_GRID_PEAK_SHAVING_SOC_2

        return await self._write_peak_shaving_setpoint(
            HOLD_GRID_PEAK_SHAVING_SOC_2,
            percent,
            "_12K_HOLD_GRID_PEAK_SHAVING_SOC_2",
            percent,
            "SOC",
        )

    @property
    def grid_peak_shaving_soc_2(self) -> int | None:
        """Get current grid peak shaving SOC 2 threshold from cached parameters.

        Universal control: Most inverters support peak shaving.

        Register 218 is raw 1:1 percent (portal-correlated, 2026-06-12
        sweep), so cloud and LOCAL/HYBRID reads feed this property the same
        value.

        Returns:
            Current SOC threshold percentage (0-100), or None if parameters
            are not loaded or do not contain the key.

        Example:
            >>> soc = inverter.grid_peak_shaving_soc_2
            >>> soc
            50
        """
        return self._param_int_in_range("_12K_HOLD_GRID_PEAK_SHAVING_SOC_2", 0, 100)

    async def set_grid_peak_shaving_volt(self, volts: float) -> bool:
        """Set grid peak shaving voltage threshold, time period 1 (register 208).

        Universal control: Most inverters support peak shaving.

        Transport-attached (LOCAL/HYBRID) devices write the raw decivolt value
        (``round(volts * 10)``) directly to holding register 208 while the
        local link is up, falling back to the cloud named-parameter write when
        no transport is attached, the link is down, or the local write fails.
        The register location and decivolt encoding are portal-correlated
        (2026-06-12 two-device cloud window sweep, raw-vs-named cross-check
        raw 520 -> "52" V).

        The 40.0-64.0 V range is a maintainer-chosen guard bracketing typical
        battery operating voltages; the firmware/portal bound is unknown (no
        bound was captured in the sweep).

        Mode-off behavior (handled by the integration UX, NOT gated here):
        whether the firmware rejects voltage writes while
        FUNC_GRID_PEAK_SHAVING (register 179 bit 7) is OFF is unverified —
        the NAK/zeroing behavior is proven only for the power register 206.

        Args:
            volts: Voltage threshold in volts (40.0 to 64.0)

        Returns:
            True if successful

        Raises:
            ValueError: If volts is out of valid range

        Example:
            >>> await inverter.set_grid_peak_shaving_volt(52.3)
            True
        """
        if not 40.0 <= volts <= 64.0:
            raise ValueError(
                f"Grid peak shaving voltage must be between 40.0 and 64.0 V, got {volts}"
            )

        from pylxpweb.constants import HOLD_GRID_PEAK_SHAVING_VOLT

        return await self._write_peak_shaving_setpoint(
            HOLD_GRID_PEAK_SHAVING_VOLT,
            round(volts * 10),
            "_12K_HOLD_GRID_PEAK_SHAVING_VOLT",
            volts,
            "voltage",
        )

    @property
    def grid_peak_shaving_volt(self) -> float | None:
        """Get current grid peak shaving voltage threshold from cached parameters.

        Universal control: Most inverters support peak shaving.

        Register 208 is raw decivolts (portal-correlated, 2026-06-12 sweep)
        and the transport decode scales it to the cloud volt string, so
        cloud and LOCAL/HYBRID reads feed this property the same volt value.

        Returns:
            Current voltage threshold in volts, or None if parameters are
            not loaded or do not contain the key.

        Example:
            >>> volt = inverter.grid_peak_shaving_volt
            >>> volt
            52.3
        """
        return self._param_float("_12K_HOLD_GRID_PEAK_SHAVING_VOLT")

    async def set_grid_peak_shaving_volt_2(self, volts: float) -> bool:
        """Set grid peak shaving voltage threshold, time period 2 (register 219).

        Universal control: Most inverters support peak shaving.

        Transport-attached (LOCAL/HYBRID) devices write the raw decivolt value
        (``round(volts * 10)``) directly to holding register 219 while the
        local link is up, falling back to the cloud named-parameter write when
        no transport is attached, the link is down, or the local write fails.
        The register location and decivolt encoding are portal-correlated
        (2026-06-12 two-device cloud window sweep, raw-vs-named cross-check
        raw 520 -> "52" V).

        The 40.0-64.0 V range is a maintainer-chosen guard bracketing typical
        battery operating voltages; the firmware/portal bound is unknown (no
        bound was captured in the sweep).

        Mode-off behavior (handled by the integration UX, NOT gated here):
        whether the firmware rejects voltage writes while
        FUNC_GRID_PEAK_SHAVING (register 179 bit 7) is OFF is unverified —
        the NAK/zeroing behavior is proven only for the power register 206.

        Args:
            volts: Voltage threshold in volts (40.0 to 64.0)

        Returns:
            True if successful

        Raises:
            ValueError: If volts is out of valid range

        Example:
            >>> await inverter.set_grid_peak_shaving_volt_2(51.2)
            True
        """
        if not 40.0 <= volts <= 64.0:
            raise ValueError(
                f"Grid peak shaving voltage must be between 40.0 and 64.0 V, got {volts}"
            )

        from pylxpweb.constants import HOLD_GRID_PEAK_SHAVING_VOLT_2

        return await self._write_peak_shaving_setpoint(
            HOLD_GRID_PEAK_SHAVING_VOLT_2,
            round(volts * 10),
            "_12K_HOLD_GRID_PEAK_SHAVING_VOLT_2",
            volts,
            "voltage",
        )

    @property
    def grid_peak_shaving_volt_2(self) -> float | None:
        """Get current grid peak shaving voltage 2 threshold from cached parameters.

        Universal control: Most inverters support peak shaving.

        Register 219 is raw decivolts (portal-correlated, 2026-06-12 sweep)
        and the transport decode scales it to the cloud volt string, so
        cloud and LOCAL/HYBRID reads feed this property the same volt value.

        Returns:
            Current voltage threshold in volts, or None if parameters are
            not loaded or do not contain the key.

        Example:
            >>> volt = inverter.grid_peak_shaving_volt_2
            >>> volt
            51.2
        """
        return self._param_float("_12K_HOLD_GRID_PEAK_SHAVING_VOLT_2")

    # ============================================================================
    # AC Charge SOC Limit Control (Issue #12)
    # ============================================================================

    async def set_ac_charge_soc_limit(self, soc_percent: int) -> bool:
        """Set AC charge stop SOC limit (when to stop AC charging).

        Universal control: All inverters support AC charge SOC limits.

        Args:
            soc_percent: SOC percentage (0 to 101). 101 = never stop AC
                charging (the stop threshold is unreachable), used for
                battery cell balancing.

        Returns:
            True if successful

        Raises:
            ValueError: If soc_percent is out of valid range (0-101)

        Example:
            >>> await inverter.set_ac_charge_soc_limit(90)
            True
        """
        if not 0 <= soc_percent <= 101:
            raise ValueError(f"AC charge SOC limit must be between 0 and 101%, got {soc_percent}")

        return await self._write_named_parameter("HOLD_AC_CHARGE_SOC_LIMIT", soc_percent)

    @property
    def ac_charge_soc_limit(self) -> int | None:
        """Get current AC charge stop SOC limit from cached parameters.

        Universal control: All inverters support AC charge SOC limits.

        Returns:
            Current SOC limit percentage (0-101; 101 = never stop AC charging),
            or None if parameters not loaded or parameter not found

        Example:
            >>> limit = inverter.ac_charge_soc_limit
            >>> limit
            90
        """
        return self._param_int_in_range("HOLD_AC_CHARGE_SOC_LIMIT", 0, 101)

    async def set_forced_discharge_power(self, power_kw: float) -> bool:
        """Set forced discharge power command (register 82).

        Controls the discharge power level used while forced discharge
        (``FUNC_FORCED_DISCHG_EN``) is active.  The register stores 100W
        units (0-255 = 0-25.5 kW) — the same encoding as AC charge power
        (reg 66) and forced charge power (reg 74).  Hardware-verified via
        dongle in eg4_web_monitor PR #249: entering 2.5 kW on the inverter
        panel reads back raw 25.  The cloud "Forced Discharge Power 1(kW)"
        field accepts float kW in [0, 25.5].

        Args:
            power_kw: Power limit in kilowatts (0.0 to 25.5)

        Returns:
            True if successful

        Raises:
            ValueError: If power_kw is out of valid range

        Example:
            >>> await inverter.set_forced_discharge_power(2.5)
            True
        """
        if not 0.0 <= power_kw <= 25.5:
            raise ValueError(
                f"Forced discharge power must be between 0.0 and 25.5 kW, got {power_kw}"
            )

        # API accepts kW values directly
        return await self._write_named_parameter("HOLD_FORCED_DISCHG_POWER_CMD", power_kw)

    @property
    def forced_discharge_power(self) -> float | None:
        """Get current forced discharge power command from cached parameters.

        The value reflects however ``parameters`` was populated: the cloud
        API returns kilowatts, while a local transport surfaces the raw
        100W register value (25 = 2.5 kW). Callers reading through a local
        transport must scale by 0.1 themselves — the same caveat as
        :attr:`pv_charge_power_limit` / :attr:`ac_charge_power_limit`.

        Returns:
            Power limit in kilowatts when cloud-populated, or None if
            parameters not loaded or parameter not found

        Example:
            >>> inverter.forced_discharge_power
            2.5
        """
        if self.parameters is None:
            return None
        value = self.parameters.get("HOLD_FORCED_DISCHG_POWER_CMD")
        if value is None:
            return None
        try:
            return float(value)
        except (ValueError, TypeError):
            return None

    async def set_forced_discharge_soc_limit(self, soc_percent: int) -> bool:
        """Set forced discharge stop SOC limit (register 83).

        Forced discharge stops when the battery reaches this SOC.

        Args:
            soc_percent: SOC percentage (0 to 100)

        Returns:
            True if successful

        Raises:
            ValueError: If soc_percent is out of valid range (0-100)

        Example:
            >>> await inverter.set_forced_discharge_soc_limit(20)
            True
        """
        if not 0 <= soc_percent <= 100:
            raise ValueError(
                f"Forced discharge SOC limit must be between 0 and 100%, got {soc_percent}"
            )

        return await self._write_named_parameter("HOLD_FORCED_DISCHG_SOC_LIMIT", soc_percent)

    @property
    def forced_discharge_soc_limit(self) -> int | None:
        """Get current forced discharge stop SOC limit from cached parameters.

        Returns:
            SOC limit percentage (0-100), or None if parameters not loaded
            or parameter not found

        Example:
            >>> inverter.forced_discharge_soc_limit
            20
        """
        return self._param_int_in_range("HOLD_FORCED_DISCHG_SOC_LIMIT", 0, 100)

    async def set_stop_discharge_voltage(self, voltage: float) -> bool:
        """Set forced-discharge stop voltage (register 202).

        The voltage-regime counterpart of the reg-83 stop SOC: forced
        discharge stops when the battery voltage drops to this level while
        the discharge control mode is Voltage (the cloud maintain page
        gates "Stop Discharge Volt 1(V)" with ``disChgVoltEnable``).
        Register 202 stores decivolts — raw-verified live 2026-06-11
        (raw 400 vs cloud 40 V on an 18kPV). The cloud field accepts
        float volts in [40, 56] (live round-trip 40 -> 41.5 -> 40 V on an
        18kPV and a FlexBOSS21).

        Args:
            voltage: Stop voltage in volts (40.0 to 56.0)

        Returns:
            True if successful

        Raises:
            ValueError: If voltage is out of valid range

        Example:
            >>> await inverter.set_stop_discharge_voltage(41.5)
            True
        """
        if not 40.0 <= voltage <= 56.0:
            raise ValueError(
                f"Stop discharge voltage must be between 40.0 and 56.0 V, got {voltage}"
            )

        # API accepts volt values directly (fractional volts allowed)
        return await self._write_named_parameter("_12K_HOLD_STOP_DISCHG_VOLT", voltage)

    @property
    def stop_discharge_voltage(self) -> float | None:
        """Get current forced-discharge stop voltage from cached parameters.

        The value reflects however ``parameters`` was populated: the cloud
        API returns volts (41.5), while a local transport surfaces the raw
        decivolt register value (415 = 41.5 V). Callers reading through a
        local transport must scale by 0.1 themselves — the same caveat as
        :attr:`forced_discharge_power`.

        Returns:
            Stop voltage in volts when cloud-populated, or None if
            parameters not loaded or parameter not found

        Example:
            >>> inverter.stop_discharge_voltage
            41.5
        """
        if self.parameters is None:
            return None
        value = self.parameters.get("_12K_HOLD_STOP_DISCHG_VOLT")
        if value is None:
            return None
        try:
            return float(value)
        except (ValueError, TypeError):
            return None

    # ============================================================================
    # Inverter AC Couple Controls (GH eg4_web_monitor#472)
    # ============================================================================

    async def get_ac_couple_status(self) -> bool:
        """Get the inverter-level AC couple function status.

        Client-first: a client-bearing inverter uses the single-register
        named read (:meth:`ControlEndpoints.get_inverter_ac_couple_status`,
        mirroring :meth:`get_pv_sell_to_grid_status`). A CLIENTLESS inverter
        falls through to :meth:`_get_register_bit`, which reads register 179
        over the attached transport and raises
        :class:`LuxpowerDeviceError` when there is no transport either —
        never an AttributeError on an absent client (pylxpweb#247).

        Deliberately delegates rather than inlining a transport read: that
        one seam is where pylxpweb#254 put every bit read onto the named
        read path, so this getter stays converged with the rest of the
        library instead of carrying a second copy that fixes there would
        not reach.

        An absent parameter reads False here, as it does for every other
        boolean function getter; callers that must tell "absent" from a real
        False want ``control.get_inverter_ac_couple_soc_limits``, whose
        ``enabled`` is tri-state.

        Returns:
            True if the AC couple function is enabled, False otherwise

        Raises:
            LuxpowerDeviceError: If neither a transport nor a client is
                attached, or the transport read fails.
        """
        from pylxpweb.constants import FUNC_EXT_BIT_AC_COUPLING, FUNC_EXT_REGISTER

        client = self._client
        if client is not None:
            return await client.api.control.get_inverter_ac_couple_status(self.serial_number)
        return await self._get_register_bit(FUNC_EXT_REGISTER, FUNC_EXT_BIT_AC_COUPLING)

    async def set_ac_couple(self, enabled: bool) -> bool:
        """Enable or disable the inverter-level AC couple function.

        Client-first: a client-bearing inverter keeps the dedicated cloud
        endpoint, while a CLIENTLESS one writes the named bit through the
        transport's lock-held read-modify-write. Neither attached raises
        :class:`LuxpowerDeviceError` rather than an AttributeError on the
        absent client (pylxpweb#247).

        Args:
            enabled: True to enable AC coupling, False to disable it

        Returns:
            True if successful; in cloud mode, False if the API rejected the
            write

        Raises:
            LuxpowerDeviceError: If the transport write fails, or if neither
                a transport nor a cloud client is attached.
        """
        from functools import partial

        from pylxpweb.constants import FUNC_EXT_BIT_AC_COUPLING, FUNC_EXT_REGISTER

        client = self._client
        cloud_write: Callable[[str], Awaitable[SuccessResponse]] | None = None
        if client is not None:
            # Bound to the requested state so the callable takes only the
            # serial, matching the enable_/disable_ endpoint pairs the other
            # function bits pass here.
            cloud_write = partial(
                client.api.control.set_inverter_ac_couple_enabled, enabled=enabled
            )
        return await self._set_client_first_function_bit(
            FUNC_EXT_REGISTER,
            FUNC_EXT_BIT_AC_COUPLING,
            enabled,
            cloud_write,
        )

    # ============================================================================
    # Grid Sell Back / Export Controls (GH eg4_web_monitor#135)
    # ============================================================================

    async def _set_feed_in_grid(self, enabled: bool) -> bool:
        """Set grid feed-in through cloud, or LOCAL when clientless."""
        from pylxpweb.constants import FUNC_EN_BIT_FEED_IN_GRID_EN, FUNC_EN_REGISTER

        client = self._client
        cloud_write: Callable[[str], Awaitable[SuccessResponse]] | None = None
        if client is not None:
            cloud_write = (
                client.api.control.enable_feed_in_grid
                if enabled
                else client.api.control.disable_feed_in_grid
            )
        return await self._set_client_first_function_bit(
            FUNC_EN_REGISTER,
            FUNC_EN_BIT_FEED_IN_GRID_EN,
            enabled,
            cloud_write,
        )

    async def enable_feed_in_grid(self) -> bool:
        """Enable feed-in to grid ("Grid Sell Back" in the EG4 web UI).

        Register 21 bit 15 (FUNC_FEED_IN_GRID_EN), live-verified.
        Routing is client-first: cloud and HYBRID instances keep the dedicated
        cloud endpoint, while a clientless LOCAL instance uses the transport's
        lock-held named-parameter RMW.

        Returns:
            True if successful; in cloud mode, False if the API rejected the
            write

        Raises:
            LuxpowerDeviceError: If the transport write fails, or if neither
                a transport nor a cloud client is attached.

        Example:
            >>> await inverter.enable_feed_in_grid()
            True
        """
        return await self._set_feed_in_grid(enabled=True)

    async def disable_feed_in_grid(self) -> bool:
        """Disable feed-in to grid ("Grid Sell Back" in the EG4 web UI).

        Register 21 bit 15 (FUNC_FEED_IN_GRID_EN). Routing is client-first:
        cloud and HYBRID instances keep the dedicated cloud endpoint, while a
        clientless LOCAL instance uses the transport's lock-held named RMW.

        Returns:
            True if successful; in cloud mode, False if the API rejected the
            write

        Raises:
            LuxpowerDeviceError: If the transport write fails, or if neither
                a transport nor a cloud client is attached.

        Example:
            >>> await inverter.disable_feed_in_grid()
            True
        """
        return await self._set_feed_in_grid(enabled=False)

    async def get_feed_in_grid_status(self) -> bool:
        """Get current feed-in grid (Grid Sell Back) status.

        Routing is client-first: cloud and HYBRID instances keep the dedicated
        cloud endpoint; a clientless LOCAL instance reads register 21 bit 15
        (FUNC_FEED_IN_GRID_EN).

        Returns:
            True if feed-in to grid is enabled, False otherwise

        Raises:
            LuxpowerDeviceError: If the transport read fails, or if neither a
                transport nor a cloud client is attached.

        Example:
            >>> is_enabled = await inverter.get_feed_in_grid_status()
            >>> is_enabled
            True
        """
        from pylxpweb.constants import FUNC_EN_BIT_FEED_IN_GRID_EN, FUNC_EN_REGISTER

        if self._client is not None:
            return await self._client.api.control.get_feed_in_grid_status(self.serial_number)
        return await self._get_register_bit(FUNC_EN_REGISTER, FUNC_EN_BIT_FEED_IN_GRID_EN)

    async def _set_pv_sell_to_grid(self, enabled: bool) -> bool:
        """Set PV sell-to-grid through cloud, or LOCAL when clientless."""
        from pylxpweb.constants import FUNC_EXT_BIT_PV_SELL_TO_GRID, FUNC_EXT_REGISTER

        client = self._client
        cloud_write: Callable[[str], Awaitable[SuccessResponse]] | None = None
        if client is not None:
            cloud_write = (
                client.api.control.enable_pv_sell_to_grid
                if enabled
                else client.api.control.disable_pv_sell_to_grid
            )
        return await self._set_client_first_function_bit(
            FUNC_EXT_REGISTER,
            FUNC_EXT_BIT_PV_SELL_TO_GRID,
            enabled,
            cloud_write,
        )

    async def enable_pv_sell_to_grid(self) -> bool:
        """Enable PV sell to grid ("Export PV Only" in the EG4 web UI).

        Register 179 bit 3 (FUNC_PV_SELL_TO_GRID_EN), pinned by the existing
        live-toggle evidence. Base routing is client-first: cloud instances
        keep the dedicated endpoint, and a clientless LOCAL instance uses the
        transport's lock-held named RMW. :class:`HybridInverter` overrides this
        method and remains transport-first when both routes are attached.

        Returns:
            True if successful; in cloud mode, False if the API rejected the
            write

        Raises:
            LuxpowerDeviceError: If the transport write fails, or if neither
                a transport nor a cloud client is attached.

        Example:
            >>> await inverter.enable_pv_sell_to_grid()
            True
        """
        return await self._set_pv_sell_to_grid(enabled=True)

    async def disable_pv_sell_to_grid(self) -> bool:
        """Disable PV sell to grid ("Export PV Only" in the EG4 web UI).

        Register 179 bit 3 (FUNC_PV_SELL_TO_GRID_EN). Base routing is
        client-first: cloud instances keep the dedicated endpoint, and a
        clientless LOCAL instance uses the transport's lock-held named RMW.
        :class:`HybridInverter` keeps its transport-first override.

        Returns:
            True if successful; in cloud mode, False if the API rejected the
            write

        Raises:
            LuxpowerDeviceError: If the transport write fails, or if neither
                a transport nor a cloud client is attached.

        Example:
            >>> await inverter.disable_pv_sell_to_grid()
            True
        """
        return await self._set_pv_sell_to_grid(enabled=False)

    async def get_pv_sell_to_grid_status(self) -> bool:
        """Get current PV sell to grid (Export PV Only) status.

        Base routing is client-first: a cloud instance keeps the dedicated
        endpoint; a clientless LOCAL instance reads register 179 bit 3
        (FUNC_PV_SELL_TO_GRID_EN). :class:`HybridInverter` keeps its
        transport-first override.

        Returns:
            True if Export PV Only is enabled, False otherwise

        Raises:
            LuxpowerDeviceError: If the transport read fails, or if neither a
                transport nor a cloud client is attached.

        Example:
            >>> is_enabled = await inverter.get_pv_sell_to_grid_status()
            >>> is_enabled
            True
        """
        from pylxpweb.constants import FUNC_EXT_BIT_PV_SELL_TO_GRID, FUNC_EXT_REGISTER

        if self._client is not None:
            return await self._client.api.control.get_pv_sell_to_grid_status(self.serial_number)
        return await self._get_register_bit(FUNC_EXT_REGISTER, FUNC_EXT_BIT_PV_SELL_TO_GRID)

    async def _set_fast_zero_export(self, enabled: bool) -> bool:
        """Set Fast Zero Export through cloud, or LOCAL when clientless."""
        from pylxpweb.constants import FUNC_SYS_BIT_RUN_WITHOUT_GRID, FUNC_SYS_REGISTER

        client = self._client
        cloud_write: Callable[[str], Awaitable[SuccessResponse]] | None = None
        if client is not None:
            cloud_write = (
                client.api.control.enable_fast_zero_export
                if enabled
                else client.api.control.disable_fast_zero_export
            )
        return await self._set_client_first_function_bit(
            FUNC_SYS_REGISTER,
            FUNC_SYS_BIT_RUN_WITHOUT_GRID,
            enabled,
            cloud_write,
        )

    async def enable_fast_zero_export(self) -> bool:
        """Enable Fast Zero Export ("Fast Zero Export" in both web UIs).

        Register 110 bit 1 (FUNC_RUN_WITHOUT_GRID) —
        "FunctionEn1.ubFastZeroExport" in the LXP protocol PDF; the EG4 and
        Luxpower web UIs both flip this cloud param from their Grid Sell
        tab (GH eg4_web_monitor#135 + #274). Speeds up the zero-export
        control loop (import control slows down); the vendors advise
        selecting it as the opposite of Grid Sell Back.

        Routing is client-first: cloud and HYBRID instances keep the dedicated
        cloud endpoint, while a clientless LOCAL instance uses the transport's
        lock-held named-parameter RMW for register 110 bit 1.

        Returns:
            True if successful; in cloud mode, False if the API rejected the
            write

        Raises:
            LuxpowerDeviceError: If the transport write fails, or if neither
                a transport nor a cloud client is attached.

        Example:
            >>> await inverter.enable_fast_zero_export()
            True
        """
        return await self._set_fast_zero_export(enabled=True)

    async def disable_fast_zero_export(self) -> bool:
        """Disable Fast Zero Export.

        Register 110 bit 1 (FUNC_RUN_WITHOUT_GRID). Routing is client-first:
        cloud and HYBRID instances keep the dedicated cloud endpoint, while a
        clientless LOCAL instance uses the transport's lock-held named RMW.

        Returns:
            True if successful; in cloud mode, False if the API rejected the
            write

        Raises:
            LuxpowerDeviceError: If the transport write fails, or if neither
                a transport nor a cloud client is attached.

        Example:
            >>> await inverter.disable_fast_zero_export()
            True
        """
        return await self._set_fast_zero_export(enabled=False)

    async def get_fast_zero_export_status(self) -> bool:
        """Get current Fast Zero Export status (register 110 bit 1).

        Routing is client-first: cloud and HYBRID instances keep the dedicated
        cloud endpoint; a clientless LOCAL instance reads register 110 bit 1
        (FUNC_RUN_WITHOUT_GRID).

        Returns:
            True if Fast Zero Export is enabled, False otherwise

        Raises:
            LuxpowerDeviceError: If the transport read fails, or if neither a
                transport nor a cloud client is attached.

        Example:
            >>> is_enabled = await inverter.get_fast_zero_export_status()
            >>> is_enabled
            True
        """
        from pylxpweb.constants import FUNC_SYS_BIT_RUN_WITHOUT_GRID, FUNC_SYS_REGISTER

        if self._client is not None:
            return await self._client.api.control.get_fast_zero_export_status(self.serial_number)
        return await self._get_register_bit(FUNC_SYS_REGISTER, FUNC_SYS_BIT_RUN_WITHOUT_GRID)

    async def set_feed_in_grid_power_kw(self, power_kw: float) -> bool:
        """Set the maximum sell-back (feed-in) power in kilowatts (register 103).

        "Grid Sell Back Power(kW)" in BOTH the EG4 and Luxpower web UIs
        (GH eg4_web_monitor#135 + #274 screenshots). The register stores
        100 W units — the reg-66/74/82 encoding: the 2026-04-13 live local
        probe read raw 160 on the 18kPV whose cloud named read returns
        "16", and the #274 LXP-LB shows 12.1 kW (raw 121). The cloud
        accepts kW floats directly (the server scales), like
        :meth:`set_forced_discharge_power`.

        Args:
            power_kw: Maximum sell-back power in kilowatts (0.0 to 25.5)

        Returns:
            True if successful

        Raises:
            ValueError: If power_kw is out of valid range (0-25.5)

        Example:
            >>> await inverter.set_feed_in_grid_power_kw(12.1)
            True
        """
        if not 0.0 <= power_kw <= 25.5:
            raise ValueError(f"Feed-in grid power must be between 0.0 and 25.5 kW, got {power_kw}")

        # API accepts kW values directly; %g drops a trailing .0 (form value)
        result = await self._cloud.api.control.write_parameter(
            self.serial_number, "HOLD_FEED_IN_GRID_POWER_PERCENT", f"{power_kw:g}"
        )

        if result.success:
            self._invalidate_parameters_cache()

        return result.success

    @property
    def feed_in_grid_power_kw(self) -> float | None:
        """Get current maximum sell-back (feed-in) power from cached parameters.

        The value reflects however ``parameters`` was populated: the cloud
        API returns kilowatts, while a local transport surfaces the raw
        100 W register value (121 = 12.1 kW). Callers reading through a
        local transport must scale by 0.1 themselves — the same caveat as
        :attr:`forced_discharge_power`.

        Returns:
            Power cap in kilowatts when cloud-populated, or None if
            parameters not loaded or parameter not found

        Example:
            >>> inverter.feed_in_grid_power_kw
            12.1
        """
        if self.parameters is None:
            return None
        value = self.parameters.get("HOLD_FEED_IN_GRID_POWER_PERCENT")
        if value is None:
            return None
        try:
            return float(value)
        except (ValueError, TypeError):
            return None

    async def set_feed_in_grid_power_percent(self, percent: int) -> bool:
        """Set register 103 assuming percent semantics (DEPRECATED — it's kW).

        .. deprecated:: 0.9.37
            Register 103 is NOT a percent despite the cloud key name
            (``HOLD_FEED_IN_GRID_POWER_PERCENT``): it stores 100 W units and
            the cloud takes kilowatts (GH eg4_web_monitor#274 — live probe
            raw 160 == cloud "16" == the web UIs' 16 kW field). A value
            passed here is therefore interpreted by the server as
            KILOWATTS: ``set_feed_in_grid_power_percent(50)`` sets a 50 kW
            cap, not 50 %. Use :meth:`set_feed_in_grid_power_kw`.

        Args:
            percent: Historically documented as percent; the server treats
                the number as kilowatts.

        Returns:
            True if successful

        Raises:
            ValueError: If the value is outside 0-100
        """
        if not 0 <= percent <= 100:
            raise ValueError(
                f"Feed-in grid power percent must be between 0 and 100%, got {percent}"
            )

        return await self._write_named_parameter("HOLD_FEED_IN_GRID_POWER_PERCENT", percent)

    @property
    def feed_in_grid_power_percent(self) -> int | None:
        """Get register 103 assuming percent semantics (DEPRECATED — it's kW).

        .. deprecated:: 0.9.37
            Register 103 stores 100 W units and the cloud returns
            kilowatts (GH eg4_web_monitor#274), so this int-typed 0-100
            getter mis-reads the value: a cloud "12.1" (kW) fails int()
            and reads None, and a local raw 121 fails the 0-100 range
            check. Use :attr:`feed_in_grid_power_kw`.

        Returns:
            The cached value coerced to int when it happens to fall in
            0-100, or None otherwise
        """
        return self._param_int_in_range("HOLD_FEED_IN_GRID_POWER_PERCENT", 0, 100)

    @property
    def system_charge_soc_limit(self) -> int | None:
        """Get current system charge SOC limit from cached parameters.

        This controls when the battery stops charging:
        - 0-100%: Stop charging when battery reaches this SOC
        - 101%: Enable top balancing (full charge with cell balancing)

        Universal control: All inverters support system charge SOC limits.

        Returns:
            Current SOC limit percentage (0-101), or None if parameters not loaded
            or parameter not found

        Example:
            >>> limit = inverter.system_charge_soc_limit
            >>> limit
            80
        """
        return self._param_int_in_range("HOLD_SYSTEM_CHARGE_SOC_LIMIT", 0, 101)

    # ============================================================================
    # Battery Current Control (Issue #13)
    # ============================================================================

    async def set_battery_charge_current(self, current_amps: int) -> bool:
        """Set battery charge current limit.

        Universal control: All inverters support charge current limits.

        Args:
            current_amps: Current limit in amperes (0 to 250)

        Returns:
            True if successful

        Raises:
            ValueError: If current_amps is out of valid range

        Example:
            >>> await inverter.set_battery_charge_current(100)
            True
        """
        result = await self._cloud.api.control.set_battery_charge_current(
            self.serial_number, current_amps
        )

        # Invalidate parameter cache on successful write
        if result.success:
            self._invalidate_parameters_cache()

        return result.success

    async def set_battery_discharge_current(self, current_amps: int) -> bool:
        """Set battery discharge current limit.

        Universal control: All inverters support discharge current limits.

        Args:
            current_amps: Current limit in amperes (0 to 250)

        Returns:
            True if successful

        Raises:
            ValueError: If current_amps is out of valid range

        Example:
            >>> await inverter.set_battery_discharge_current(120)
            True
        """
        result = await self._cloud.api.control.set_battery_discharge_current(
            self.serial_number, current_amps
        )

        # Invalidate parameter cache on successful write
        if result.success:
            self._invalidate_parameters_cache()

        return result.success

    @property
    def battery_charge_current_limit(self) -> int | None:
        """Get current battery charge current limit from cached parameters.

        Universal control: All inverters support charge current limits.

        Returns:
            Current limit in amperes, or None if not loaded or missing

        Example:
            >>> current = inverter.battery_charge_current_limit
            >>> current
            100
        """
        value = self._get_parameter("HOLD_LEAD_ACID_CHARGE_RATE", None, int)
        return int(value) if value is not None else None

    @property
    def battery_discharge_current_limit(self) -> int | None:
        """Get current battery discharge current limit from cached parameters.

        Universal control: All inverters support discharge current limits.

        Returns:
            Current limit in amperes, or None if not loaded or missing

        Example:
            >>> current = inverter.battery_discharge_current_limit
            >>> current
            120
        """
        value = self._get_parameter("HOLD_LEAD_ACID_DISCHARGE_RATE", None, int)
        return int(value) if value is not None else None

    # ============================================================================
    # Discharge Power Control
    # ============================================================================

    @property
    def discharge_power_limit(self) -> int | None:
        """Get current discharge power limit from cached parameters.

        Universal control: All inverters support discharge power limits.

        Returns:
            Discharge power limit as percentage (0-100%), or None if not loaded
            or parameter not found

        Example:
            >>> power = inverter.discharge_power_limit
            >>> power
            100
        """
        return self._param_int_in_range("HOLD_DISCHG_POWER_PERCENT_CMD", 0, 100)

    # ============================================================================
    # Battery Voltage Limits
    # ============================================================================

    @property
    def battery_voltage_limits(self) -> dict[str, float] | None:
        """Get battery voltage limits from cached parameters.

        Universal control: All inverters have battery voltage protection.

        Returns:
            Dictionary with voltage limits in volts, or None if not loaded:
            - max_charge_voltage: Maximum charge voltage (V)
            - min_charge_voltage: Minimum charge voltage (V)
            - max_discharge_voltage: Maximum discharge voltage (V)
            - min_discharge_voltage: Minimum discharge voltage (V)

        Example:
            >>> limits = inverter.battery_voltage_limits
            >>> limits
            {'max_charge_voltage': 58.4, 'min_charge_voltage': 48.0,
             'max_discharge_voltage': 57.6, 'min_discharge_voltage': 46.0}
        """
        # Return None if parameters not loaded yet
        if self.parameters is None:
            return None

        # Check if all required params are present
        required_keys = [
            "HOLD_BAT_VOLT_MAX_CHG",
            "HOLD_BAT_VOLT_MIN_CHG",
            "HOLD_BAT_VOLT_MAX_DISCHG",
            "HOLD_BAT_VOLT_MIN_DISCHG",
        ]
        if not all(key in self.parameters for key in required_keys):
            return None

        # Get values directly from parameters dict (already validated as present)
        # Battery voltage values are stored as V * 100, so divide by 100
        max_chg = self.parameters.get("HOLD_BAT_VOLT_MAX_CHG", 0)
        min_chg = self.parameters.get("HOLD_BAT_VOLT_MIN_CHG", 0)
        max_dischg = self.parameters.get("HOLD_BAT_VOLT_MAX_DISCHG", 0)
        min_dischg = self.parameters.get("HOLD_BAT_VOLT_MIN_DISCHG", 0)

        return {
            "max_charge_voltage": float(max_chg) / 100.0,
            "min_charge_voltage": float(min_chg) / 100.0,
            "max_discharge_voltage": float(max_dischg) / 100.0,
            "min_discharge_voltage": float(min_dischg) / 100.0,
        }

    # ============================================================================
    # Operating Mode Control (Issue #14)
    # ============================================================================

    async def set_operating_mode(self, mode: OperatingMode) -> bool:
        """Set inverter operating mode.

        Valid operating modes:
        - NORMAL: Normal operation (power on)
        - STANDBY: Standby mode (power off)

        Note: Quick Charge and Quick Discharge are not operating modes,
        they are separate functions that can be enabled/disabled independently.

        Args:
            mode: Operating mode (NORMAL or STANDBY)

        Returns:
            True if successful

        Example:
            >>> from pylxpweb.models import OperatingMode
            >>> await inverter.set_operating_mode(OperatingMode.NORMAL)
            True
            >>> await inverter.set_operating_mode(OperatingMode.STANDBY)
            True
        """
        # Import here to avoid circular dependency
        from pylxpweb.models import OperatingMode as OM

        standby = mode == OM.STANDBY
        result = await self.set_standby_mode(standby)

        # Invalidate parameter cache on successful write
        if result:
            self._invalidate_parameters_cache()

        return result

    async def get_operating_mode(self) -> OperatingMode:
        """Get current operating mode.

        Returns:
            Current operating mode (NORMAL or STANDBY)

        Raises:
            LuxpowerDeviceError: If the answer lacks the setting

        Example:
            >>> from pylxpweb.models import OperatingMode
            >>> mode = await inverter.get_operating_mode()
            >>> mode
            <OperatingMode.NORMAL: 'normal'>
        """
        from pylxpweb.constants import FUNC_EN_BIT_SET_TO_STANDBY, FUNC_EN_REGISTER

        # Import here to avoid circular dependency
        from pylxpweb.models import OperatingMode as OM

        # Despite its name, the bit is set in normal operation and clear in standby
        running = await self._get_register_bit(FUNC_EN_REGISTER, FUNC_EN_BIT_SET_TO_STANDBY)
        return OM.NORMAL if running else OM.STANDBY

    # ============================================================================
    # Quick Charge Control (Issue #14)
    # ============================================================================

    async def enable_quick_charge(self, minute: int | None = None) -> bool:
        """Enable quick charge function.

        Quick charge is a function control (not an operating mode) that
        can be active alongside Normal or Standby operating modes.

        With a local transport (Modbus/Dongle, including HYBRID — which
        prefers local) this writes the quick-charge activation to holding
        register 233 bit 0. When ``minute`` is given, the duration (register
        234) is written together with the activation in one contiguous
        Modbus frame — the portal-equivalent start sequence (a live
        active-vs-idle register capture on FlexBOSS21 + 18kPV showed a
        portal-started session as reg 233 bit 0 + reg 234 = duration). The
        firmware rejects a reg-234 write that arrives ALONE while quick
        charge is off (eg4_web_monitor#251), so if the paired frame is
        rejected the start falls back to the proven bit-only write (firmware
        default length) followed by a best-effort live reg-234 write, which
        IS accepted while a charge runs. Without a transport it uses the
        cloud Quick Charge start endpoint.

        Args:
            minute: Optional charge duration in minutes. Newer EG4 firmware
                supports a fixed-duration quick charge; omitting it preserves
                the legacy behaviour (charge until manually stopped, or the
                firmware default length on the local path). Must be a
                positive integer when provided.

        Returns:
            True if successful

        Raises:
            ValueError: If minute is provided and is not a positive integer.
            WrongDeviceKindError: If ``minute`` is given and the device is known to
                be a GridBOSS. It is not tried through the cloud then.
            LuxpowerDeviceError: If ``minute`` is not given and the device is known
                to be a GridBOSS.

        Example:
            >>> await inverter.enable_quick_charge()
            True
            >>> await inverter.enable_quick_charge(minute=30)
            True
        """
        if minute is not None and (
            not isinstance(minute, int) or isinstance(minute, bool) or minute <= 0
        ):
            raise ValueError(f"minute must be a positive integer, got {minute!r}")

        if self._transport is not None:
            if await self._enable_quick_charge_local(minute):
                return True
            # Local write failed. HYBRID (real cloud client) falls back to the
            # cloud endpoint; local-only (client is None) fails honestly.
            if self._client is None:
                return False
            _LOGGER.warning(
                "Local quick charge enable failed for %s; falling back to cloud",
                self.serial_number,
            )

        result = await self._cloud.api.control.start_quick_charge(self.serial_number, minute=minute)
        return result.success

    async def _enable_quick_charge_local(self, minute: int | None) -> bool:
        """Start quick charge over the local transport.

        With a requested duration the activation bit (reg 233 bit 0, upper
        bits preserved via an operation-lock-held read-modify-write — the
        0x1000 flag observed live is sticky config of unconfirmed meaning) and
        the duration (reg 234) are written as ONE contiguous frame; the firmware
        rejects reg 234 alone while idle (eg4_web_monitor#251). If the paired
        frame fails, fall back to the bit-only start and then apply the duration
        live.
        """
        transport = self._transport
        if transport is None:
            return False
        if minute is None:
            return await self.write_transport_bit(233, 0, True)

        # A duration start must be all-local. On a HybridTransport the HTTP
        # leg applies named keys as SEPARATE cloud calls, so a silent
        # per-write fallback could start the charge (the enable-bit function
        # write succeeds server-side) while the reg-234 duration write fails
        # — reporting success with the wrong duration, and skipping the
        # dedicated start_quick_charge(minute) cloud endpoint that our
        # caller runs when this method returns False (review P2). Pin every
        # write in this path to the local leg; any local failure surfaces
        # here as False and the caller takes the correct cloud recovery.
        from pylxpweb.transports.hybrid import HybridTransport

        wire: InverterTransport = transport
        if isinstance(transport, HybridTransport):
            wire = transport.local_transport

        try:
            if await wire.write_named_parameters(
                {
                    self._cloud_param_key(233, 0): True,
                    self._cloud_param_key(234): minute,
                }
            ):
                self._invalidate_parameters_cache()
                return True
        except WrongDeviceKindError:
            raise  # wrong on every route, so no other one may be tried
        except Exception as err:
            _LOGGER.debug(
                "Paired quick-charge start frame (regs 233+234) rejected "
                "for %s (%s); falling back to the bit-only start",
                self.serial_number,
                err,
            )

        # Bit-only start (proven path), then apply the requested duration
        # live — reg 234 accepts writes while a charge is running. Same
        # local-leg pinning as the paired frame, for the same reason.
        try:
            if not await wire.write_named_parameters({self._cloud_param_key(233, 0): True}):
                return False
        except WrongDeviceKindError:
            raise
        except Exception as err:
            _LOGGER.debug(
                "Bit-only quick-charge start rejected for %s: %s",
                self.serial_number,
                err,
            )
            return False
        self._invalidate_parameters_cache()
        try:
            duration_applied = await wire.write_parameters({234: minute})
        except Exception as err:
            _LOGGER.debug(
                "Quick-charge duration write (reg 234) failed for %s: %s",
                self.serial_number,
                err,
            )
            duration_applied = False
        if not duration_applied:
            _LOGGER.warning(
                "Quick charge started for %s but the %d-minute duration could "
                "not be applied; the firmware default length is running",
                self.serial_number,
                minute,
            )
        return True

    async def disable_quick_charge(self) -> bool:
        """Disable quick charge function.

        Clears the quick-charge enable bit (register 233 bit 0) via the local
        transport when available (HYBRID falls back to the cloud stop endpoint
        if the local write fails), otherwise uses the cloud stop endpoint.

        Returns:
            True if successful

        Example:
            >>> await inverter.disable_quick_charge()
            True
        """
        if self._transport is not None:
            if await self.write_transport_bit(233, 0, False):
                return True
            if self._client is None:
                return False
            _LOGGER.warning(
                "Local quick charge disable failed for %s; falling back to cloud",
                self.serial_number,
            )
        result = await self._cloud.api.control.stop_quick_charge(self.serial_number)
        return result.success

    async def set_quick_charge_minute(self, minute: int) -> bool:
        """Set the quick charge duration (holding register 234, minutes).

        While a quick charge is running this register holds the remaining
        time, so raising it extends the charge (e.g. to keep cells balancing
        once SOC reaches 100%). LOCAL/HYBRID only — register 234 is not
        exposed by the cloud control API.

        Args:
            minute: Duration in minutes (positive integer).

        Returns:
            True if successful, False if no local transport is available.

        Raises:
            ValueError: If minute is not a positive integer.
        """
        if not isinstance(minute, int) or isinstance(minute, bool) or minute <= 0:
            raise ValueError(f"minute must be a positive integer, got {minute!r}")
        if self._transport is None:
            _LOGGER.warning(
                "set_quick_charge_minute() requires a local transport for %s",
                self.serial_number,
            )
            return False
        return await self.write_transport_register(234, minute)

    @staticmethod
    def _quick_charge_active(values: dict[int, int]) -> bool:
        """Read the enable bit from register 233 of a local answer."""
        enable = values.get(233)
        if enable is None:
            raise LuxpowerDeviceError("Register 233 was missing from the transport response")
        return bool(enable & 0x1)

    async def get_quick_charge_status(self) -> bool:
        """Get quick charge function status.

        Reads the enable bit (register 233 bit 0) via the local transport
        when available, otherwise queries the cloud getStatusInfo endpoint.

        Returns:
            True if quick charge is active, False otherwise

        Raises:
            LuxpowerDeviceError: The local answer lacks register 233

        Example:
            >>> is_active = await inverter.get_quick_charge_status()
            >>> is_active
            False
        """
        if self._transport is not None:
            return self._quick_charge_active(await self._transport.read_parameters(233, 1))
        status = await self._cloud.api.control.get_quick_charge_status(self.serial_number)
        return status.hasUnclosedQuickChargeTask

    async def get_quick_charge_detail(self) -> QuickChargeStatus:
        """Get the full quick charge status model.

        Unlike :meth:`get_quick_charge_status` (which returns only the boolean
        ``hasUnclosedQuickChargeTask`` for backwards compatibility), this returns
        the complete ``QuickChargeStatus`` model including remaining time.

        With a local transport the model is reconstructed from registers:
        register 233 bit 0 gives the active flag, and the remaining time prefers
        input register 210 (seconds, finer-grained, newer firmware) and falls
        back to holding register 234 (minutes × 60) when register 210 is
        unavailable (older firmware reports 0). The raw holding register 234
        value (minutes) is also surfaced as ``quickChargeMinute`` — idle or
        active — so a consumer can mirror the register faithfully. Otherwise it
        returns the cloud getStatusInfo model, whose remaining-time value comes
        from the API (``quickChargeMinute`` stays ``None``, no such register).

        If register 234 is missing from the local answer, ``quickChargeMinute`` is
        ``None``. If register 210 gives no time either, the remaining time of an
        active charge is unknown and stays 0.

        Returns:
            QuickChargeStatus: Full quick charge status

        Raises:
            LuxpowerDeviceError: The local answer lacks register 233

        Example:
            >>> detail = await inverter.get_quick_charge_detail()
            >>> detail.remaining_minutes
            10
        """
        if self._transport is not None:
            from pylxpweb.models import QuickChargeStatus

            # Read regs 233 (enable bit) + 234 (remaining minutes) LIVE in one
            # call — reg 234 is the live countdown, so reading it from the
            # cached parameter dict could report a stale/zero value right after
            # enable/set. Reg 234 doubles as the duration setpoint + remaining.
            values = await self._transport.read_parameters(233, 2)
            active = self._quick_charge_active(values)
            minutes = values.get(234)
            # Prefer input register 210 (remaining seconds, newer firmware) for
            # the live countdown; fall back to the minute-resolution holding
            # register 234 when it is unavailable. Read 210 only while a charge
            # is active (idle remaining is always 0).
            remaining_seconds = minutes * 60 if active and minutes is not None else 0
            if active:
                read_remaining = getattr(
                    self._transport, "read_quick_charge_remaining_seconds", None
                )
                if read_remaining is not None:
                    input_seconds = await read_remaining()
                    if input_seconds:
                        remaining_seconds = int(input_seconds)
            return QuickChargeStatus(
                success=True,
                hasUnclosedQuickChargeTask=active,
                remainTimeBeforeQuickChargeStop=remaining_seconds,
                quickChargeMinute=minutes,
            )
        return await self._cloud.api.control.get_quick_charge_status(self.serial_number)

    # ============================================================================
    # Quick Discharge Control (Issue #14)
    # ============================================================================

    async def enable_quick_discharge(self) -> bool:
        """Enable quick discharge function.

        Quick discharge is a function control (not an operating mode) that
        can be active alongside Normal or Standby operating modes.

        Note: There is no status endpoint for quick discharge, unlike quick charge.

        Returns:
            True if successful

        Example:
            >>> await inverter.enable_quick_discharge()
            True
        """
        result = await self._cloud.api.control.start_quick_discharge(self.serial_number)
        return result.success

    async def disable_quick_discharge(self) -> bool:
        """Disable quick discharge function.

        Returns:
            True if successful

        Example:
            >>> await inverter.disable_quick_discharge()
            True
        """
        result = await self._cloud.api.control.stop_quick_discharge(self.serial_number)
        return result.success

    async def get_quick_discharge_status(self) -> bool:
        """Get quick discharge function status.

        Note: Uses the quickCharge/getStatusInfo endpoint which returns status
        for both quick charge and quick discharge operations.

        Returns:
            True if quick discharge is active, False otherwise

        Example:
            >>> is_active = await inverter.get_quick_discharge_status()
            >>> is_active
            False
        """
        status = await self._cloud.api.control.get_quick_charge_status(self.serial_number)
        return status.hasUnclosedQuickDischargeTask

    # ============================================================================
    # Working Mode Controls (Issue #16)
    # ============================================================================

    async def _set_ac_charge_mode(self, enabled: bool) -> bool:
        """Set AC charge mode through cloud, or LOCAL when clientless."""
        from pylxpweb.constants import FUNC_EN_BIT_AC_CHARGE_EN, FUNC_EN_REGISTER

        client = self._client
        cloud_write: Callable[[str], Awaitable[SuccessResponse]] | None = None
        if client is not None:
            cloud_write = (
                client.api.control.enable_ac_charge_mode
                if enabled
                else client.api.control.disable_ac_charge_mode
            )
        return await self._set_client_first_function_bit(
            FUNC_EN_REGISTER,
            FUNC_EN_BIT_AC_CHARGE_EN,
            enabled,
            cloud_write,
        )

    async def enable_ac_charge_mode(self) -> bool:
        """Enable AC charge mode to allow battery charging from grid.

        Register 21 bit 7 (FUNC_AC_CHARGE). Routing is client-first: cloud and
        HYBRID instances keep the dedicated cloud endpoint, while a clientless
        LOCAL instance uses the transport's lock-held named-parameter RMW.

        Universal control: All inverters support AC charging.

        Returns:
            True if successful; in cloud mode, False if the API rejected the
            write

        Raises:
            LuxpowerDeviceError: If the transport write fails, or if neither
                a transport nor a cloud client is attached.

        Example:
            >>> await inverter.enable_ac_charge_mode()
            True
        """
        return await self._set_ac_charge_mode(enabled=True)

    async def disable_ac_charge_mode(self) -> bool:
        """Disable AC charge mode.

        Register 21 bit 7 (FUNC_AC_CHARGE). Routing is client-first: cloud and
        HYBRID instances keep the dedicated cloud endpoint, while a clientless
        LOCAL instance uses the transport's lock-held named-parameter RMW.

        Universal control: All inverters support AC charging.

        Returns:
            True if successful; in cloud mode, False if the API rejected the
            write

        Raises:
            LuxpowerDeviceError: If the transport write fails, or if neither
                a transport nor a cloud client is attached.

        Example:
            >>> await inverter.disable_ac_charge_mode()
            True
        """
        return await self._set_ac_charge_mode(enabled=False)

    async def get_ac_charge_mode_status(self) -> bool:
        """Get current AC charge mode status.

        Routing is client-first: cloud and HYBRID instances keep the dedicated
        cloud endpoint; a clientless LOCAL instance reads register 21 bit 7
        (FUNC_AC_CHARGE).

        Universal control: All inverters support AC charging.

        Returns:
            True if AC charge mode is enabled, False otherwise

        Raises:
            LuxpowerDeviceError: If the transport read fails, or if neither a
                transport nor a cloud client is attached.

        Example:
            >>> is_enabled = await inverter.get_ac_charge_mode_status()
            >>> is_enabled
            True
        """
        from pylxpweb.constants import FUNC_EN_BIT_AC_CHARGE_EN, FUNC_EN_REGISTER

        if self._client is not None:
            return await self._client.api.control.get_ac_charge_mode_status(self.serial_number)
        return await self._get_register_bit(FUNC_EN_REGISTER, FUNC_EN_BIT_AC_CHARGE_EN)

    async def _set_pv_charge_priority(self, enabled: bool) -> bool:
        """Set PV charge priority through cloud, or LOCAL when clientless."""
        from pylxpweb.constants import FUNC_EN_BIT_FORCED_CHG_EN, FUNC_EN_REGISTER

        client = self._client
        cloud_write: Callable[[str], Awaitable[SuccessResponse]] | None = None
        if client is not None:
            cloud_write = (
                client.api.control.enable_pv_charge_priority
                if enabled
                else client.api.control.disable_pv_charge_priority
            )
        return await self._set_client_first_function_bit(
            FUNC_EN_REGISTER,
            FUNC_EN_BIT_FORCED_CHG_EN,
            enabled,
            cloud_write,
        )

    async def enable_pv_charge_priority(self) -> bool:
        """Enable PV charge priority mode during specified hours.

        Register 21 bit 11 (FUNC_FORCED_CHG_EN). Routing is client-first:
        cloud and HYBRID instances keep the dedicated cloud endpoint, while a
        clientless LOCAL instance uses the transport's lock-held named RMW.

        Universal control: All inverters support forced charge.

        Returns:
            True if successful; in cloud mode, False if the API rejected the
            write

        Raises:
            LuxpowerDeviceError: If the transport write fails, or if neither
                a transport nor a cloud client is attached.

        Example:
            >>> await inverter.enable_pv_charge_priority()
            True
        """
        return await self._set_pv_charge_priority(enabled=True)

    async def disable_pv_charge_priority(self) -> bool:
        """Disable PV charge priority mode.

        Register 21 bit 11 (FUNC_FORCED_CHG_EN). Routing is client-first:
        cloud and HYBRID instances keep the dedicated cloud endpoint, while a
        clientless LOCAL instance uses the transport's lock-held named RMW.

        Universal control: All inverters support forced charge.

        Returns:
            True if successful; in cloud mode, False if the API rejected the
            write

        Raises:
            LuxpowerDeviceError: If the transport write fails, or if neither
                a transport nor a cloud client is attached.

        Example:
            >>> await inverter.disable_pv_charge_priority()
            True
        """
        return await self._set_pv_charge_priority(enabled=False)

    async def get_pv_charge_priority_status(self) -> bool:
        """Get current PV charge priority status.

        Routing is client-first: cloud and HYBRID instances keep the dedicated
        cloud endpoint; a clientless LOCAL instance reads register 21 bit 11
        (FUNC_FORCED_CHG_EN).

        Universal control: All inverters support forced charge.

        Returns:
            True if PV charge priority is enabled, False otherwise

        Raises:
            LuxpowerDeviceError: If the transport read fails, or if neither a
                transport nor a cloud client is attached.

        Example:
            >>> is_enabled = await inverter.get_pv_charge_priority_status()
            >>> is_enabled
            True
        """
        from pylxpweb.constants import FUNC_EN_BIT_FORCED_CHG_EN, FUNC_EN_REGISTER

        if self._client is not None:
            return await self._client.api.control.get_pv_charge_priority_status(self.serial_number)
        return await self._get_register_bit(FUNC_EN_REGISTER, FUNC_EN_BIT_FORCED_CHG_EN)

    async def _set_forced_discharge(self, enabled: bool) -> bool:
        """Set forced discharge through cloud, or LOCAL when clientless."""
        from pylxpweb.constants import FUNC_EN_BIT_FORCED_DISCHG_EN, FUNC_EN_REGISTER

        client = self._client
        cloud_write: Callable[[str], Awaitable[SuccessResponse]] | None = None
        if client is not None:
            cloud_write = (
                client.api.control.enable_forced_discharge
                if enabled
                else client.api.control.disable_forced_discharge
            )
        return await self._set_client_first_function_bit(
            FUNC_EN_REGISTER,
            FUNC_EN_BIT_FORCED_DISCHG_EN,
            enabled,
            cloud_write,
        )

    async def enable_forced_discharge(self) -> bool:
        """Enable forced discharge mode for grid export.

        Register 21 bit 10 (FUNC_FORCED_DISCHG_EN). Routing is client-first:
        cloud and HYBRID instances keep the dedicated cloud endpoint, while a
        clientless LOCAL instance uses the transport's lock-held named RMW.

        Universal control: All inverters support forced discharge.

        Returns:
            True if successful; in cloud mode, False if the API rejected the
            write

        Raises:
            LuxpowerDeviceError: If the transport write fails, or if neither
                a transport nor a cloud client is attached.

        Example:
            >>> await inverter.enable_forced_discharge()
            True
        """
        return await self._set_forced_discharge(enabled=True)

    async def disable_forced_discharge(self) -> bool:
        """Disable forced discharge mode.

        Register 21 bit 10 (FUNC_FORCED_DISCHG_EN). Routing is client-first:
        cloud and HYBRID instances keep the dedicated cloud endpoint, while a
        clientless LOCAL instance uses the transport's lock-held named RMW.

        Universal control: All inverters support forced discharge.

        Returns:
            True if successful; in cloud mode, False if the API rejected the
            write

        Raises:
            LuxpowerDeviceError: If the transport write fails, or if neither
                a transport nor a cloud client is attached.

        Example:
            >>> await inverter.disable_forced_discharge()
            True
        """
        return await self._set_forced_discharge(enabled=False)

    async def get_forced_discharge_status(self) -> bool:
        """Get current forced discharge status.

        Routing is client-first: cloud and HYBRID instances keep the dedicated
        cloud endpoint; a clientless LOCAL instance reads register 21 bit 10
        (FUNC_FORCED_DISCHG_EN).

        Universal control: All inverters support forced discharge.

        Returns:
            True if forced discharge is enabled, False otherwise

        Raises:
            LuxpowerDeviceError: If the transport read fails, or if neither a
                transport nor a cloud client is attached.

        Example:
            >>> is_enabled = await inverter.get_forced_discharge_status()
            >>> is_enabled
            True
        """
        from pylxpweb.constants import FUNC_EN_BIT_FORCED_DISCHG_EN, FUNC_EN_REGISTER

        if self._client is not None:
            return await self._client.api.control.get_forced_discharge_status(self.serial_number)
        return await self._get_register_bit(FUNC_EN_REGISTER, FUNC_EN_BIT_FORCED_DISCHG_EN)

    async def _set_peak_shaving_mode(self, enabled: bool) -> bool:
        """Set peak shaving through cloud, or LOCAL when clientless."""
        from pylxpweb.constants import FUNC_EXT_BIT_GRID_PEAK_SHAVING, FUNC_EXT_REGISTER

        client = self._client
        cloud_write: Callable[[str], Awaitable[SuccessResponse]] | None = None
        if client is not None:
            cloud_write = (
                client.api.control.enable_peak_shaving_mode
                if enabled
                else client.api.control.disable_peak_shaving_mode
            )
        return await self._set_client_first_function_bit(
            FUNC_EXT_REGISTER,
            FUNC_EXT_BIT_GRID_PEAK_SHAVING,
            enabled,
            cloud_write,
        )

    async def enable_peak_shaving_mode(self) -> bool:
        """Enable grid peak shaving mode.

        Register 179 bit 7 (FUNC_GRID_PEAK_SHAVING). Routing is client-first:
        cloud and HYBRID instances keep the dedicated cloud endpoint, while a
        clientless LOCAL instance uses the transport's lock-held named RMW.

        Universal control: Most inverters support peak shaving.

        Returns:
            True if successful; in cloud mode, False if the API rejected the
            write

        Raises:
            LuxpowerDeviceError: If the transport write fails, or if neither
                a transport nor a cloud client is attached.

        Example:
            >>> await inverter.enable_peak_shaving_mode()
            True
        """
        return await self._set_peak_shaving_mode(enabled=True)

    async def disable_peak_shaving_mode(self) -> bool:
        """Disable grid peak shaving mode.

        Register 179 bit 7 (FUNC_GRID_PEAK_SHAVING). Routing is client-first:
        cloud and HYBRID instances keep the dedicated cloud endpoint, while a
        clientless LOCAL instance uses the transport's lock-held named RMW.

        Universal control: Most inverters support peak shaving.

        Returns:
            True if successful; in cloud mode, False if the API rejected the
            write

        Raises:
            LuxpowerDeviceError: If the transport write fails, or if neither
                a transport nor a cloud client is attached.

        Example:
            >>> await inverter.disable_peak_shaving_mode()
            True
        """
        return await self._set_peak_shaving_mode(enabled=False)

    async def get_peak_shaving_mode_status(self) -> bool:
        """Get current peak shaving mode status.

        Routing is client-first: cloud and HYBRID instances keep the dedicated
        cloud endpoint; a clientless LOCAL instance reads register 179 bit 7
        (FUNC_GRID_PEAK_SHAVING).

        Universal control: Most inverters support peak shaving.

        Returns:
            True if peak shaving mode is enabled, False otherwise

        Raises:
            LuxpowerDeviceError: If the transport read fails, or if neither a
                transport nor a cloud client is attached.

        Example:
            >>> is_enabled = await inverter.get_peak_shaving_mode_status()
            >>> is_enabled
            True
        """
        from pylxpweb.constants import FUNC_EXT_BIT_GRID_PEAK_SHAVING, FUNC_EXT_REGISTER

        if self._client is not None:
            return await self._client.api.control.get_peak_shaving_mode_status(self.serial_number)
        return await self._get_register_bit(FUNC_EXT_REGISTER, FUNC_EXT_BIT_GRID_PEAK_SHAVING)

    # ============================================================================
    # Feature Detection (Model-Based Capabilities)
    # ============================================================================

    async def detect_features(self, force: bool = False) -> InverterFeatures:
        """Detect inverter features and capabilities.

        This method uses a multi-layer approach to determine what features
        are available on this specific inverter:

        1. **Device Type Code**: Read HOLD_DEVICE_TYPE_CODE (register 19) to
           identify the model family (SNA, PV Series, LXP-EU, etc.)

        2. **Model Info**: Decode HOLD_MODEL (registers 0-1) for hardware
           configuration (power rating, battery type, US/EU version)

        3. **Family Defaults**: Apply known feature sets for the model family

        4. **Runtime Probing**: Check for optional registers that may or may
           not exist on specific firmware versions

        Feature detection results are cached. Use `force=True` to re-detect.
        Without a usable device type code in the parameters (its read failed, or gave
        65535 or the code of a GridBOSS), nothing is cached: the features known before
        stay, and a call after the next parameter refresh tries again.

        Args:
            force: If True, re-detect features even if already cached

        Returns:
            InverterFeatures with all detected capabilities

        Example:
            >>> features = await inverter.detect_features()
            >>> features.model_family
            <InverterFamily.EG4_OFFGRID: 'EG4_OFFGRID'>
            >>> features.split_phase
            True
            >>> features.supports_volt_watt_curve
            False
        """
        if self._features_detected and not force:
            return self._features

        # Ensure parameters are loaded (needed for feature detection)
        if self.parameters is None:
            await self._fetch_parameters()

        if self.parameters is None:
            _LOGGER.warning(
                "Cannot detect features for %s: parameters not available",
                self.serial_number,
            )
            return self._features

        # Layer 1: Get device type code
        raw_type_code: Any = self.parameters.get("HOLD_DEVICE_TYPE_CODE")
        device_type_code = 0 if raw_type_code in (None, "") else int(raw_type_code)
        type_code_read = raw_type_code not in (None, "")
        if device_type_code in (_BLANK_REGISTER, DEVICE_TYPE_CODE_GRIDBOSS):
            # A faulty answer: no inverter has these
            device_type_code, type_code_read = 0, False
        if not type_code_read and self.device_type_code:
            return self._features

        if not device_type_code and self.device_type_code == DEVICE_TYPE_CODE_SNA_PRO_EU:
            return self._features
        previous = self._features
        # Create features from device type code (applies family defaults)
        self._features = InverterFeatures.from_device_type_code(device_type_code)

        # Layer 2: Decode model info from HOLD_MODEL_* parameters
        # The API returns individual decoded fields like HOLD_MODEL_lithiumType
        self._features.model_info = InverterModelInfo.from_parameters(self.parameters)
        if self._features.model_info.raw_value:
            self._features.apply_power_rating(self._features.model_info)
        elif previous.device_type_code == device_type_code:
            # Parameters read locally have no HOLD_MODEL; keep what it told before
            self._features.pv_string_count = previous.pv_string_count

        # Shared parameter names cannot demonstrate support on this layout.
        if device_type_code == DEVICE_TYPE_CODE_SNA_PRO_EU:
            if previous.device_type_code == device_type_code and previous.model_info.raw_value:
                self._features.model_info = previous.model_info
        else:
            await self._probe_optional_features()

        self._features_detected = type_code_read

        # Keep the transport's PV string count in sync so pv4-6 registers are
        # read/parsed only for >3-string models (residential keeps default 3).
        if self._transport is not None and hasattr(self._transport, "pv_string_count"):
            self._transport.pv_string_count = self._features.pv_string_count

        # Compute dynamic thresholds from rated power.
        rated_kw = self._features.model_info.get_power_rating_kw(device_type_code)
        if rated_kw > 0:
            self._rated_power_kw = rated_kw
            self._max_energy_delta = rated_kw * 1.5  # 50% margin (kWh)
            self._max_power_watts = rated_kw * 2000  # 2x margin (watts)

        _LOGGER.debug(
            "Detected features for %s: family=%s, grid_type=%s, "
            "rated_kw=%s, max_energy_delta=%.0f kWh, max_power=%.0fW",
            self.serial_number,
            self._features.model_family.value,
            self._features.grid_type.value,
            rated_kw if rated_kw > 0 else "unknown",
            self._max_energy_delta,
            self._max_power_watts,
        )

        return self._features

    async def _probe_optional_features(self) -> None:
        """Probe for optional features by checking for specific registers.

        This method checks for registers that may or may not be present
        depending on firmware version or hardware variant.
        """
        if self.parameters is None:
            return

        # Check for SNA-specific registers
        # SNA models have discharge recovery hysteresis parameters
        has_recovery_lag = "HOLD_DISCHG_RECOVERY_LAG_SOC" in self.parameters
        has_quick_charge = "SNA_HOLD_QUICK_CHARGE_MINUTE" in self.parameters
        if has_recovery_lag or has_quick_charge:
            self._features.has_sna_registers = True
            self._features.discharge_recovery_hysteresis = True
        if has_quick_charge:
            # Minute-based quick charge (reg 234) is detected by register
            # presence, not just the SNA family default — it is also present
            # on EG4_HYBRID (18kPV/FlexBOSS) and LXP firmware, enabling the
            # LOCAL/HYBRID quick-charge control + remaining-time sensor.
            self._features.quick_charge_minute = True

        # Check for PV series registers (volt-watt curve parameters)
        has_ps1 = "_12K_HOLD_GRID_PEAK_SHAVING_POWER" in self.parameters
        if has_ps1:
            self._features.has_pv_series_registers = True
        # A device exposing only the time-period-2 register still supports
        # grid peak shaving; has_pv_series_registers stays keyed on PS1.
        if has_ps1 or "_12K_HOLD_GRID_PEAK_SHAVING_POWER_2" in self.parameters:
            self._features.grid_peak_shaving = True

        # Check for volt-watt curve support
        if "HOLD_VW_V1" in self.parameters or "HOLD_VOLT_WATT_V1" in self.parameters:
            self._features.volt_watt_curve = True

        # Check for DRMS support
        if "FUNC_DRMS_EN" in self.parameters:
            drms_val = self.parameters.get("FUNC_DRMS_EN")
            # DRMS is available if the parameter exists (regardless of value)
            self._features.drms_support = drms_val is not None

    # ============================================================================
    # Feature Properties (Read-Only Capability Flags)
    # ============================================================================

    @property
    def features(self) -> InverterFeatures:
        """Get detected inverter features.

        Note: Call `detect_features()` first to populate feature data.
        If features haven't been detected yet, returns default features.

        Returns:
            InverterFeatures instance with capability flags

        Example:
            >>> await inverter.detect_features()
            >>> inverter.features.split_phase
            True
        """
        return self._features

    @property
    def model_family(self) -> InverterFamily:
        """Get the inverter model family.

        Returns:
            InverterFamily enum value (EG4_OFFGRID, EG4_HYBRID, LXP, etc.)

        Example:
            >>> await inverter.detect_features()
            >>> inverter.model_family
            <InverterFamily.EG4_OFFGRID: 'EG4_OFFGRID'>
        """
        return self._features.model_family

    @property
    def device_type_code(self) -> int:
        """Get the device type code from HOLD_DEVICE_TYPE_CODE register.

        This is the firmware-level model identifier that varies per model:
        - SNA12K-US: 54
        - 18KPV: 2092
        - LXP-EU 12K: 12

        Returns:
            Device type code integer

        Example:
            >>> await inverter.detect_features()
            >>> inverter.device_type_code
            54
        """
        return self._features.device_type_code

    @property
    def grid_type(self) -> GridType:
        """Get the grid configuration type.

        Returns:
            GridType enum value (SPLIT_PHASE, SINGLE_PHASE, THREE_PHASE)

        Example:
            >>> await inverter.detect_features()
            >>> inverter.grid_type
            <GridType.SPLIT_PHASE: 'split_phase'>
        """
        if self._device_override is not None and self._device_override.grid_type is not None:
            override_grid: GridType = self._device_override.grid_type
            return override_grid
        return self._features.grid_type

    def apply_device_override(self, override: Any | None) -> Any:
        """Apply a user-configured ``DeviceOverride`` and return the resolved ``DeviceProfile``."""
        self._device_override = override
        return self.get_profile()

    def get_profile(self) -> Any:
        """Resolve the executable v4 ``DeviceProfile`` (baseline + overlays + user override)."""
        from pylxpweb.schema import DeviceKind, resolve_profile

        hold_words: tuple[int, int] | None = None
        if isinstance(self.parameters, dict):
            h0 = self.parameters.get("HOLD_MODEL_0")
            h1 = self.parameters.get("HOLD_MODEL_1")
            if isinstance(h0, int) and isinstance(h1, int):
                hold_words = (h0, h1)

        family = (
            self._features.model_family
            if self._features.model_family != InverterFamily.UNKNOWN
            else None
        )
        type_code = self._features.device_type_code if self._features_detected else None
        if type_code is None and self._features.device_type_code != 0:
            type_code = self._features.device_type_code

        return resolve_profile(
            kind=DeviceKind.INVERTER,
            family=family,
            type_code=type_code,
            firmware_version=self.firmware_version or None,
            hold_model_words=hold_words,
            model_name=self.model or None,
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
        """Authorize a write against the resolved v4 ``DeviceProfile``."""
        has_local = self._local_transport is not None
        has_cloud = self._client is not None
        return self.get_profile().authorize_write(
            key,
            value,
            current_raw=current_raw,
            allow_opt_in=allow_opt_in,
            has_local=has_local,
            has_cloud=has_cloud,
        )

    @property
    def power_rating_kw(self) -> int:
        """Get the nominal power rating in kilowatts.

        Decoded from HOLD_MODEL register.

        Returns:
            Power rating in kW, or 0 if unknown

        Example:
            >>> await inverter.detect_features()
            >>> inverter.power_rating_kw
            12
        """
        rating = self._features.model_info.get_power_rating_kw(self.device_type_code)
        if self.model_family == InverterFamily.EG4_OFFGRID:
            return rating or self._discovered_xp_rating_kw
        return rating

    @property
    def is_us_version(self) -> bool:
        """Check if this is a US market version.

        Decoded from HOLD_MODEL register.

        Returns:
            True if US version, False for EU/other

        Example:
            >>> await inverter.detect_features()
            >>> inverter.is_us_version
            True
        """
        return self._features.model_info.us_version

    @property
    def supports_split_phase(self) -> bool:
        """Check if inverter supports split-phase grid configuration.

        Split-phase is the standard US residential configuration (120V/240V).

        Returns:
            True if split-phase is supported

        Example:
            >>> await inverter.detect_features()
            >>> inverter.supports_split_phase
            True
        """
        return self._features.split_phase

    @property
    def supports_three_phase(self) -> bool:
        """Check if inverter supports three-phase grid configuration.

        Returns:
            True if three-phase is supported

        Example:
            >>> await inverter.detect_features()
            >>> inverter.supports_three_phase
            False
        """
        return self._features.three_phase_capable

    @property
    def supports_off_grid(self) -> bool:
        """Check if inverter supports off-grid (EPS) mode.

        Returns:
            True if off-grid/EPS mode is supported

        Example:
            >>> await inverter.detect_features()
            >>> inverter.supports_off_grid
            True
        """
        return self._features.off_grid_capable

    @property
    def supports_parallel(self) -> bool:
        """Check if inverter supports parallel operation with other inverters.

        Returns:
            True if parallel operation is supported

        Example:
            >>> await inverter.detect_features()
            >>> inverter.supports_parallel
            False
        """
        return self._features.parallel_support

    @property
    def supports_volt_watt_curve(self) -> bool:
        """Check if inverter supports volt-watt curve settings.

        Returns:
            True if volt-watt curve is supported

        Example:
            >>> await inverter.detect_features()
            >>> inverter.supports_volt_watt_curve
            False
        """
        return self._features.volt_watt_curve

    @property
    def pv_string_count(self) -> int:
        """Number of PV (MPPT) input strings this inverter model exposes.

        Explicit, per-model value (0..n) that drives PV sensor creation.
        Declared in ``DEVICE_TYPE_CODE_PV_STRING_COUNT``; unconfirmed models
        fall back to the count implied by their Modbus register set.

        Returns:
            String count (3 for residential models by default)

        Example:
            >>> await inverter.detect_features()
            >>> inverter.pv_string_count
            3
        """
        return self._features.pv_string_count

    @property
    def supports_grid_peak_shaving(self) -> bool:
        """Check if inverter supports grid peak shaving.

        Returns:
            True if grid peak shaving is supported

        Example:
            >>> await inverter.detect_features()
            >>> inverter.supports_grid_peak_shaving
            True
        """
        return self._features.grid_peak_shaving

    @property
    def supports_drms(self) -> bool:
        """Check if inverter supports DRMS (Demand Response Management).

        Returns:
            True if DRMS is supported

        Example:
            >>> await inverter.detect_features()
            >>> inverter.supports_drms
            False
        """
        return self._features.drms_support

    @property
    def supports_discharge_recovery_hysteresis(self) -> bool:
        """Check if inverter supports discharge recovery hysteresis settings.

        This feature allows setting SOC/voltage lag values for discharge
        recovery, preventing oscillation when SOC is near the cutoff threshold.

        SNA series inverters have this feature.

        Returns:
            True if discharge recovery hysteresis is supported

        Example:
            >>> await inverter.detect_features()
            >>> inverter.supports_discharge_recovery_hysteresis
            True
        """
        return self._features.discharge_recovery_hysteresis

    # ============================================================================
    # Model-Specific Parameter Access
    # ============================================================================

    @property
    def discharge_recovery_lag_soc(self) -> int | None:
        """Get discharge recovery SOC hysteresis value (SNA models only).

        This setting prevents rapid on/off cycling when battery SOC is near
        the discharge cutoff threshold. The inverter waits until SOC rises
        by this amount before resuming discharge.

        Returns:
            SOC hysteresis percentage, or None if not supported/loaded

        Example:
            >>> await inverter.detect_features()
            >>> if inverter.supports_discharge_recovery_hysteresis:
            ...     print(f"Lag SOC: {inverter.discharge_recovery_lag_soc}%")
        """
        if not self._features.discharge_recovery_hysteresis:
            return None
        value = self._get_parameter("HOLD_DISCHG_RECOVERY_LAG_SOC", None, int)
        return int(value) if value is not None else None

    @property
    def discharge_recovery_lag_volt(self) -> float | None:
        """Get discharge recovery voltage hysteresis value (SNA models only).

        This setting prevents rapid on/off cycling when battery voltage is
        near the discharge cutoff threshold. The inverter waits until voltage
        rises by this amount before resuming discharge.

        Returns:
            Voltage hysteresis in volts, or None if not supported/loaded

        Example:
            >>> await inverter.detect_features()
            >>> if inverter.supports_discharge_recovery_hysteresis:
            ...     print(f"Lag Voltage: {inverter.discharge_recovery_lag_volt}V")
        """
        if not self._features.discharge_recovery_hysteresis:
            return None
        value = self._get_parameter("HOLD_DISCHG_RECOVERY_LAG_VOLT", None, float)
        return float(value) / 10.0 if value is not None else None  # Scaled by 10

    @property
    def quick_charge_minute(self) -> int | None:
        """Get quick charge duration in minutes (SNA models only).

        This setting controls how long quick charge runs when activated.

        Returns:
            Quick charge duration in minutes, or None if not supported/loaded

        Example:
            >>> await inverter.detect_features()
            >>> if inverter.features.quick_charge_minute:
            ...     print(f"Quick charge: {inverter.quick_charge_minute} min")
        """
        if not self._features.quick_charge_minute:
            return None
        value = self._get_parameter("SNA_HOLD_QUICK_CHARGE_MINUTE", None, int)
        return int(value) if value is not None else None
