"""Standalone, inverter-agnostic battery BMS access for EG4/Luxpower battery banks.

Enables battery-only local monitoring (direct RS485 Modbus TCP / serial) with no
inverter or cloud dependency, while sharing the exact data models used by
inverter-attached battery banks.
"""

from pylxpweb.batteries.validation import (
    CapacityConsistencyResult,
    check_bank_capacity_consistency,
    sanitize_bank_serials,
    validate_battery_serial,
)
from pylxpweb.battery_protocols.base import BatteryProtocol
from pylxpweb.battery_protocols.detection import detect_protocol
from pylxpweb.battery_protocols.eg4_master import EG4MasterProtocol, MasterReconstruction
from pylxpweb.battery_protocols.eg4_slave import EG4SlaveProtocol
from pylxpweb.transports.battery_modbus import BatteryModbusTransport, BusMasterReconstruction
from pylxpweb.transports.data import BatteryBankData, BatteryData

__all__ = [
    "BatteryBankData",
    "BatteryData",
    "BatteryModbusTransport",
    "BatteryProtocol",
    "BusMasterReconstruction",
    "CapacityConsistencyResult",
    "EG4MasterProtocol",
    "EG4SlaveProtocol",
    "MasterReconstruction",
    "check_bank_capacity_consistency",
    "detect_protocol",
    "sanitize_bank_serials",
    "validate_battery_serial",
]
