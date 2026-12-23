"""Python client library for Luxpower/EG4 inverter web monitoring API.

Usage:
    Basic client usage:
        from pylxpweb import LuxpowerClient

        async with LuxpowerClient(username, password) as client:
            # Use low-level API endpoints
            plants = await client.api.plants.get_plants()

    High-level device hierarchy:
        from pylxpweb import LuxpowerClient
        from pylxpweb.devices import Station

        async with LuxpowerClient(username, password) as client:
            # Load stations with auto-discovery
            stations = await Station.load_all(client)
            for station in stations:
                for inverter in station.all_inverters:
                    await inverter.refresh()

    DST auto-correction (optional):
        from pylxpweb import LuxpowerClient
        from pylxpweb.devices import Station

        # Configure with IANA timezone for DST detection
        async with LuxpowerClient(
            username,
            password,
            iana_timezone="America/Los_Angeles"
        ) as client:
            station = await Station.load(client, plant_id)

            # Optionally sync DST setting (convenience method)
            # This does NOT run automatically - you must call it explicitly
            if user_wants_dst_sync:
                await station.sync_dst_setting()
"""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

from .client import LuxpowerClient
from .devices import (
    BaseInverter,
    Battery,
    BatteryBank,
    MIDDevice,
    ParallelGroup,
    Station,
)
from .devices.inverters import (
    GridType,
    InverterFamily,
    InverterFeatures,
    InverterModelInfo,
)
from .endpoints import (
    AnalyticsEndpoints,
    ControlEndpoints,
    DeviceEndpoints,
    ExportDaySheet,
    ExportEndpoints,
    FirmwareEndpoints,
    ForecastingEndpoints,
    PlantEndpoints,
    parse_export,
)
from .exceptions import (
    LuxpowerAPIBlockedError,
    LuxpowerAPIError,
    LuxpowerAuthError,
    LuxpowerConnectionError,
    LuxpowerDeviceError,
    LuxpowerDeviceOfflineError,
    LuxpowerError,
    LuxpowerSessionClosedError,
    WrongDeviceKindError,
)
from .models import (
    BatteryControlMode,
    DailyEnergyHistoryEntry,
    DatalogListItem,
    DatalogListResponse,
    DongleStatus,
    FirmwareUpdateInfo,
    FirmwareUpdateRunResult,
    MonthlyEnergyHistory,
    OperatingMode,
)
from .parameter_freshness import (
    ParameterFreshness,
    ParameterKeyObservation,
    ParameterReadResult,
    ParameterSource,
    parameter_keys_for_register,
    parameter_register,
)
from .transports.data import (
    BatteryBankData,
    BatteryData,
    InverterEnergyData,
    InverterRuntimeData,
    MidboxRuntimeData,
)

try:
    __version__ = version("pylxpweb")
except PackageNotFoundError:
    __version__ = "0.0.0-dev"
__all__ = [
    "LuxpowerClient",
    "LuxpowerError",
    "LuxpowerAPIBlockedError",
    "LuxpowerAPIError",
    "LuxpowerAuthError",
    "LuxpowerConnectionError",
    "LuxpowerDeviceError",
    "LuxpowerDeviceOfflineError",
    "LuxpowerSessionClosedError",
    "WrongDeviceKindError",
    # Endpoint modules
    "PlantEndpoints",
    "DeviceEndpoints",
    "ControlEndpoints",
    "AnalyticsEndpoints",
    "ForecastingEndpoints",
    "ExportEndpoints",
    "ExportDaySheet",
    "parse_export",
    "FirmwareEndpoints",
    # Models
    "DailyEnergyHistoryEntry",
    "DatalogListItem",
    "DatalogListResponse",
    "DongleStatus",
    "FirmwareUpdateInfo",
    "FirmwareUpdateRunResult",
    "MonthlyEnergyHistory",
    # Enums
    "OperatingMode",
    "BatteryControlMode",
    # Device hierarchy (consumed-surface public API)
    "Station",
    "ParallelGroup",
    "BaseInverter",
    "MIDDevice",
    "Battery",
    "BatteryBank",
    # Transport data classes (consumed-surface public API)
    "InverterRuntimeData",
    "InverterEnergyData",
    "BatteryData",
    "BatteryBankData",
    "MidboxRuntimeData",
    # Feature detection (consumed-surface public API)
    "InverterFeatures",
    "InverterModelInfo",
    "InverterFamily",
    "GridType",
    # Parameter-cache freshness / provenance (eg4_web_monitor#724)
    "ParameterFreshness",
    "ParameterKeyObservation",
    "ParameterReadResult",
    "ParameterSource",
    "parameter_keys_for_register",
    "parameter_register",
]
