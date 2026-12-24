"""Data models for Luxpower/EG4 API client.

All models use Pydantic for validation and serialization.
Field names match the API response format for easier parsing.
"""

from __future__ import annotations

import base64
import math
import struct
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field, field_serializer

from .provenance import EnergyProvenance


class OperatingMode(StrEnum):
    """Inverter operating modes.

    These are the two valid operating states for an inverter:
    - NORMAL: Normal operation (power on)
    - STANDBY: Standby mode (power off)

    Note: Quick Charge and Quick Discharge are not operating modes,
    they are function controls (enable/disable) that work alongside
    the operating mode.
    """

    NORMAL = "normal"
    STANDBY = "standby"


class BatteryControlMode(StrEnum):
    """Battery charge/discharge control regime.

    EG4/LuxPower inverters decide whether the battery charge and discharge
    limits are governed by State-of-Charge (closed-loop, BMS/lithium) or by
    battery Voltage (open-loop, lead-acid or no BMS comms). The regime is held
    in register 179 (``FUNC_EXT_REGISTER``) — bit 9 for charge, bit 10 for
    discharge. ``0`` = SOC, ``1`` = Voltage.

    - SOC: charge/discharge limits use the SOC registers (e.g. on-grid SOC
      cutoff, AC charge SOC limit). The voltage limit registers are ignored.
    - VOLTAGE: charge/discharge limits use the voltage registers (e.g. on-grid
      end-of-discharge voltage). The SOC limit registers are ignored.
    """

    SOC = "soc"
    VOLTAGE = "voltage"

    @classmethod
    def from_voltage_flag(cls, voltage_mode: bool) -> BatteryControlMode:
        """Map the raw reg-179 bit (True=Voltage) to the enum."""
        return cls.VOLTAGE if voltage_mode else cls.SOC

    @property
    def is_voltage(self) -> bool:
        """True when this is the Voltage (open-loop) regime."""
        return self is BatteryControlMode.VOLTAGE


def _obfuscate_serial(serial: str) -> str:
    """Obfuscate serial number, showing only first 2 and last 2 digits."""
    if len(serial) <= 4:
        return "****"
    return f"{serial[:2]}{'*' * (len(serial) - 4)}{serial[-2:]}"


def _obfuscate_email(email: str) -> str:
    """Obfuscate email address."""
    if "@" not in email:
        return "***@***"
    local, domain = email.split("@", 1)
    if len(local) <= 2:
        return f"**@{domain}"
    return f"{local[0]}{'*' * (len(local) - 1)}@{domain}"


class BatteryType(StrEnum):
    """Battery type enumeration."""

    LITHIUM = "LITHIUM"
    LEAD_ACID = "LEAD_ACID"
    NO_BATTERY = "NO_BATTERY"


class UserRole(StrEnum):
    """User role enumeration."""

    VIEWER = "VIEWER"
    INSTALLER = "INSTALLER"
    I_ASSISTANT = "I_ASSISTANT"  # Installer Assistant
    ADMIN = "ADMIN"


# Login Response Models


class RegionInfo(BaseModel):
    """Region information."""

    value: str
    text: str


class CountryInfo(BaseModel):
    """Country information."""

    value: str
    text: str


class UserVisitRecord(BaseModel):
    """User visit record (the last device the user opened in the portal).

    Only ``plantId`` and ``serialNum`` are guaranteed. When the last-visited
    entity is a parallel GROUP (``serialNum`` like ``"Parallel_A"``) rather than
    an individual inverter, the cloud omits every device-specific field. They
    are therefore all optional. This record is informational only and is not
    consumed anywhere — keeping login parsing tolerant avoids breaking the whole
    cloud session over unused metadata (GitHub issue #258).
    """

    plantId: int
    serialNum: str
    phase: int | None = None
    phaseValue: int | None = None
    deviceType: int | None = None
    deviceTypeValue: int | None = None
    subDeviceTypeValue: int | None = None
    dtc: int | None = None
    dtcValue: int | None = None
    powerRating: int | None = None
    batteryType: BatteryType | None = None
    protocolVersion: int | None = None

    @field_serializer("serialNum")
    def serialize_serial(self, value: str) -> str:
        """Obfuscate serial number in serialized output."""
        return _obfuscate_serial(value)


class InverterBasic(BaseModel):
    """Basic inverter information from login response."""

    serialNum: str
    phase: int
    lost: bool
    dtc: int
    deviceType: int
    subDeviceType: int | None = None
    allowExport2Grid: bool | None = None
    powerRating: int
    deviceTypeText4APP: str
    deviceTypeText: str
    batteryType: BatteryType
    batteryTypeText: str
    standard: str
    slaveVersion: int
    fwVersion: int
    allowGenExercise: bool
    withbatteryData: bool
    hardwareVersion: int
    voltClass: int
    machineType: int
    odm: int
    protocolVersion: int
    parallelMidboxSn: str | None = None
    parallelMidboxDeviceText: str | None = None
    parallelMidboxLost: bool | None = None

    @field_serializer("serialNum", "parallelMidboxSn")
    def serialize_serial(self, value: str | None) -> str | None:
        """Obfuscate serial numbers in serialized output."""
        return _obfuscate_serial(value) if value else value


class ParallelGroupBasic(BaseModel):
    """Parallel group information."""

    parallelGroup: str
    parallelFirstDeviceSn: str


class PlantBasic(BaseModel):
    """Plant information from login response.

    Note: parallelGroups may not be present for all device types (e.g., 12000XP).
    """

    plantId: int
    name: str
    timezoneHourOffset: int
    timezoneMinuteOffset: int
    inverters: list[InverterBasic]
    parallelGroups: list[ParallelGroupBasic] = []


class TechInfo(BaseModel):
    """Technical support information.

    Note: All techInfo fields are optional as regional APIs vary:
    - EU Luxpower may return only techInfoCount=0 with no other fields
    - US EG4 returns techInfoType1/techInfo1 even when techInfoCount=0
    - techInfoType2/techInfo2 are only present when techInfoCount >= 2
    """

    techInfoType1: str | None = None
    techInfo1: str | None = None
    techInfoType2: str | None = None
    techInfo2: str | None = None
    techInfoCount: int


class LoginResponse(BaseModel):
    """Login API response."""

    success: bool
    userId: int
    parentUserId: int | None = None
    username: str
    readonly: bool
    role: UserRole
    realName: str
    email: str
    countryText: str
    currentContinentIndex: int
    currentRegionIndex: int
    regions: list[RegionInfo]
    currentCountryIndex: int
    countrys: list[CountryInfo]
    timezone: str
    timezoneText: str
    language: str
    telNumber: str
    address: str
    platform: str
    userVisitRecord: UserVisitRecord | None = None
    plants: list[PlantBasic]
    clusterId: int
    needHideDisChgEnergy: bool
    allowRemoteSupport: bool
    allowViewerVisitOptimalSet: bool
    allowViewerVisitWeatherSet: bool
    chartColorValues: str
    tempUnit: str
    tempUnitText: str
    dateFormat: str
    userChartRecord: str | None = None
    firewallNotificationEnable: str
    userCreateDate: str
    userCreatedDays: int
    techInfo: TechInfo | None = None

    @field_serializer("email")
    def serialize_email(self, value: str) -> str:
        """Obfuscate email address in serialized output."""
        return _obfuscate_email(value)

    @field_serializer("telNumber")
    def serialize_phone(self, value: str) -> str:
        """Obfuscate phone number in serialized output."""
        return "***-***-" + value[-4:] if len(value) >= 4 else "***"

    @field_serializer("address")
    def serialize_address(self, _value: str) -> str:
        """Obfuscate address in serialized output."""
        return "***"


# Plant List Response Models


class PlantInfo(BaseModel):
    """Detailed plant information."""

    id: int
    plantId: int
    name: str
    nominalPower: int
    country: str
    currentTimezoneWithMinute: int
    timezone: str
    daylightSavingTime: bool
    createDate: str
    noticeFault: bool
    noticeWarn: bool
    noticeEmail: str
    noticeEmail2: str
    contactPerson: str
    contactPhone: str
    address: str

    @field_serializer("noticeEmail", "noticeEmail2")
    def serialize_email(self, value: str) -> str:
        """Obfuscate email addresses in serialized output."""
        return _obfuscate_email(value) if value else value

    @field_serializer("contactPhone")
    def serialize_phone(self, value: str) -> str:
        """Obfuscate phone number in serialized output."""
        return "***-***-" + value[-4:] if len(value) >= 4 else "***"

    @field_serializer("address")
    def serialize_address(self, _value: str) -> str:
        """Obfuscate address in serialized output."""
        return "***"


class PlantListResponse(BaseModel):
    """Plant list API response."""

    total: int
    rows: list[PlantInfo]


# Device Discovery Models


class InverterDevice(BaseModel):
    """Detailed inverter device information."""

    serialNum: str
    phase: int
    lost: bool
    deviceType: int
    subDeviceType: int | None = None
    deviceTypeText4APP: str
    powerRating: int
    batteryType: BatteryType
    allowGenExercise: bool
    withbatteryData: bool

    @field_serializer("serialNum")
    def serialize_serial(self, value: str) -> str:
        """Obfuscate serial number in serialized output."""
        return _obfuscate_serial(value)


class ParallelGroupDeviceItem(BaseModel):
    """Device in a parallel group from getParallelGroupDetails endpoint."""

    serialNum: str
    deviceType: int
    subDeviceType: int
    phase: int
    dtc: int
    machineType: int
    parallelIndex: str
    parallelNumText: str
    lost: bool
    roleText: str
    # Optional runtime data fields (present for inverters, not for GridBOSS)
    vpv1: int | None = None
    ppv1: int | None = None
    vpv2: int | None = None
    ppv2: int | None = None
    vpv3: int | None = None
    ppv3: int | None = None
    soc: int | None = None
    vBat: int | None = None
    pCharge: int | None = None
    pDisCharge: int | None = None
    peps: int | None = None

    @field_serializer("serialNum")
    def serialize_serial(self, value: str) -> str:
        """Obfuscate serial number in serialized output."""
        return _obfuscate_serial(value)


class ParallelGroupDetailsResponse(BaseModel):
    """Parallel group details API response.

    Returns devices in a parallel group including GridBOSS (if present) and inverters.
    """

    success: bool
    deviceType: int
    parallelMidboxSn: str | None = None
    total: int
    devices: list[ParallelGroupDeviceItem]


class InverterListResponse(BaseModel):
    """Inverter list API response (deprecated - use login response instead)."""

    success: bool
    rows: list[InverterDevice]


class InverterOverviewItem(BaseModel):
    """Inverter overview/status from inverterOverview/list endpoint."""

    serialNum: str
    statusText: str
    deviceType: int
    deviceTypeText: str
    phase: int
    plantId: int
    plantName: str
    ppv: int  # PV power in watts
    ppvText: str
    pCharge: int  # Charge power in watts
    pChargeText: str
    pDisCharge: int  # Discharge power in watts
    pDisChargeText: str
    pConsumption: int  # Consumption power in watts
    pConsumptionText: str
    soc: str  # State of charge (e.g., "58 %")
    vBat: int  # Battery voltage (scaled: divide by 10 for actual volts)
    vBatText: str
    totalYielding: int  # Total energy generated (raw: divide by 10 for kWh)
    totalYieldingText: str
    totalDischarging: int  # Total energy discharged (raw: divide by 10 for kWh)
    totalDischargingText: str
    totalExport: int  # Total energy exported (raw: divide by 10 for kWh)
    totalExportText: str
    totalUsage: int  # Total energy consumed (raw: divide by 10 for kWh)
    totalUsageText: str
    parallelGroup: str
    parallelIndex: str
    parallelInfo: str
    parallelModel: str
    endUser: str | None = None  # Account type: "guest", owner username, or installer name

    @field_serializer("serialNum")
    def serialize_serial(self, value: str) -> str:
        """Obfuscate serial number in serialized output."""
        return _obfuscate_serial(value)


class InverterOverviewResponse(BaseModel):
    """Response from inverterOverview/list endpoint."""

    success: bool
    total: int
    rows: list[InverterOverviewItem]


# Runtime Data Models


class InverterRuntime(BaseModel):
    """Inverter runtime data.

    Raw values from API. Use property methods for scaled values.

    Scaling applied by property methods:
    - Most voltages: ÷10 (vpv1-3, vacr/s/t, vepsr/s/t, vBat)
    - Bus voltages: ÷100 (vBus1, vBus2)
    - Frequency: ÷100 (fac, feps, genFreq)
    - BMS current limits: ÷10 (maxChgCurr, maxDischgCurr); the *Value fields are amps
    - Power: no scaling (direct watts)
    - Temperature: no scaling (direct Celsius)

    See: constants.INVERTER_RUNTIME_SCALING for complete mapping

    Offline tolerance: when an inverter is offline (``lost=true``) the cloud
    ``getInverterRuntime`` response omits the live/aggregate measurement fields
    (``status``, ``ppv``, ``soc``, ``vBat``, ``pCharge``, ``pDisCharge``,
    ``batPower``, ``batteryColor``, ``pinv``, ``prec``, ``peps``).  Those fields
    are therefore Optional so the partial payload still validates — keeping the
    fields the device *does* report (statusText="offline", per-string PV,
    voltages, temperatures).  Marking them required made one offline inverter
    take down all of its Home Assistant entities (eg4_web_monitor#256).
    """

    success: bool
    serialNum: str
    fwCode: str
    powerRatingText: str
    lost: bool
    hasRuntimeData: bool = True
    statusText: str
    batShared: bool = False
    isParallelEnabled: bool = False
    allowGenExercise: bool = False
    batteryType: BatteryType
    batParallelNum: str | None = None
    batCapacity: str | None = None
    model: int | None = None
    modelText: str | None = None
    serverTime: str
    deviceTime: str
    deviceTimeText: str | None = None  # Formatted device time (e.g., "2025/12/24")
    # PV inputs (voltage requires �100)
    vpv1: int
    vpv2: int
    vpv3: int | None = None
    vpv4: int | None = None  # Some models have 4 PV inputs
    vpv5: int | None = None  # >4-string models (V23 extended)
    vpv6: int | None = None  # >5-string models (V23 extended)
    remainTime: int = 0
    # PV power (watts, no scaling)
    ppv1: int
    ppv2: int
    ppv3: int | None = None
    ppv4: int | None = None  # Some models have 4 PV inputs
    ppv5: int | None = None  # >4-string models (V23 extended)
    ppv6: int | None = None  # >5-string models (V23 extended)
    # Optional: an offline inverter (``lost=true``) returns a partial payload
    # that omits the aggregate/live measurement fields below — see the class
    # note on offline tolerance.  Required-field validation would otherwise
    # reject the whole response and strip every sensor.
    ppv: int | None = None
    ppvpCharge: int | None = None  # PV charge power (alternate field name on some models)
    # AC voltages (�100 for volts)
    vacr: int
    vacs: int
    vact: int
    # AC frequency (�100 for Hz)
    fac: int
    pf: str
    # EPS voltages and frequency
    vepsr: int
    vepss: int
    vepst: int
    feps: int
    seps: int
    # Grid and user power (watts)
    pToGrid: int
    pToUser: int
    # Temperatures (Celsius, no scaling)
    tinner: int
    tradiator1: int
    tradiator2: int
    tBat: int
    # Bus voltages
    vBus1: int
    vBus2: int
    # Optional: omitted by the cloud for an offline inverter (``lost=true``).
    status: int | None = None
    # Battery data — omitted entirely when the inverter is offline.
    pCharge: int | None = None
    pDisCharge: int | None = None
    batPower: int | None = None
    batteryColor: str | None = None
    soc: int | None = None
    vBat: int | None = None
    # Inverter/rectifier power — omitted when offline.
    pinv: int | None = None
    prec: int | None = None
    peps: int | None = None
    # AC couple
    _12KAcCoupleInverterFlow: bool = False
    _12KAcCoupleInverterData: bool = False
    acCouplePower: int = 0
    batteryCapacity: int | None = None  # Battery capacity in Ah (int version of batCapacity)
    # Other fields
    hasEpsOverloadRecoveryTime: bool = False
    # Note: These fields are optional as some models (e.g., 12000XP) don't return them
    maxChgCurr: int = 0
    maxDischgCurr: int = 0
    maxChgCurrValue: int | None = None
    maxDischgCurrValue: int | None = None
    # BMS fields - optional as some models don't support BMS communication
    bmsCharge: bool = False
    bmsDischarge: bool = False
    bmsForceCharge: bool = False
    # Generator
    _12KUsingGenerator: bool = False
    genVolt: int = 0
    genFreq: int = 0
    genPower: int = 0
    genDryContact: str = "OFF"
    # Consumption
    consumptionPower114: int = 0
    consumptionPower: int = 0
    # Load output power — cloud mirror of input register 170 (Pload).  Reliable
    # on both 18kPV and FlexBOSS21, unlike consumptionPower114 which reads 0 on
    # FlexBOSS21 (live capture 2026-06-10, eg4-9e4).  Optional: older payloads
    # may omit it.
    pLoad170: int | None = None
    pEpsL1N: int = 0
    pEpsL2N: int = 0
    haspEpsLNValue: bool = False
    # Smart Load (12000XP and similar models)
    smartLoadInverterFlow: bool = False
    smartLoadInverterEnable: bool = False
    epsLoadPowerShow: bool = False
    gridLoadPowerShow: bool = False
    pLoadPowerShow: bool = False
    epsLoadPower: int = 0
    gridLoadPower: int = 0
    smartLoadPower: int = 0
    # Directions
    directions: dict[str, str] = Field(default_factory=dict)

    @property
    def pac(self) -> int:
        """AC output power (alias for pToUser for convenience).

        Returns:
            Power in watts flowing to user loads
        """
        return self.pToUser

    # Quick charge/discharge status
    hasUnclosedQuickChargeTask: bool = False
    hasUnclosedQuickDischargeTask: bool = False


# Energy Statistics Models


class EnergyInfo(BaseModel):
    """Energy statistics data.

    Raw energy values from API are in units of 0.1 kWh:
    - Divide by 10 to get kWh directly
    - Example: 184 → 18.4 kWh

    Note: serialNum and soc are not present in parallel group energy responses.
    """

    provenance: dict[str, EnergyProvenance] = Field(default_factory=dict)
    success: bool
    serialNum: str | None = None
    soc: int | None = None
    # Today's energy
    todayYielding: int
    todayCharging: int
    todayDischarging: int
    todayImport: int
    todayExport: int
    todayUsage: int
    # Lifetime energy
    totalYielding: int
    totalCharging: int
    totalDischarging: int
    totalImport: int
    totalExport: int
    totalUsage: int


# Battery Information Models


class BatteryModule(BaseModel):
    """Individual battery module information.

    Raw values from API. Use Battery class properties for scaled values.

    Scaling (applied by Battery class):
    - totalVoltage: ÷100 (5305 → 53.05V)
    - current: ÷10 (60 → 6.0A) **CRITICAL: Not ÷100**
    - batMaxCellVoltage/batMinCellVoltage: ÷1000 (3317 → 3.317V)
    - batMaxCellTemp/batMinCellTemp: ÷10 (240 → 24.0°C)

    See: constants.BATTERY_MODULE_SCALING for complete mapping
    """

    # Identification
    batteryKey: str
    batterySn: str
    batIndex: int
    batteryType: str | None = None
    batteryTypeText: str | None = None
    batBmsModelText: str | None = None

    # Status
    lost: bool
    lastUpdateTime: str | None = None

    # Voltage and Current (÷100 for volts, ÷10 for amps)
    totalVoltage: int
    current: int

    # State of Charge/Health
    soc: int | None
    soh: int

    # Capacity
    currentRemainCapacity: int | None
    currentFullCapacity: int
    currentCapacityPercent: int | None = None
    maxBatteryCharge: int | None = None

    # Temperatures (÷10 for Celsius)
    batMaxCellTemp: int
    batMinCellTemp: int
    batMaxCellNumTemp: int | None = None
    batMinCellNumTemp: int | None = None

    # Cell Voltages (÷1000 for volts)
    batMaxCellVoltage: int
    batMinCellVoltage: int
    batMaxCellNumVolt: int | None = None
    batMinCellNumVolt: int | None = None

    # Charge Parameters
    batChargeMaxCur: int | None = None
    batChargeVoltRef: int | None = None

    # Cycle Count and Firmware
    cycleCnt: int
    fwVersionText: str

    # Additional Metrics (may be empty strings)
    chgCapacity: str | None = None
    disChgCapacity: str | None = None
    ambientTemp: str | None = None
    mosTemp: str | None = None
    noticeInfo: str | None = None


class BatteryInfo(BaseModel):
    """Battery information including individual modules.

    This represents the aggregate battery system data from getBatteryInfo endpoint.
    """

    success: bool
    serialNum: str

    # Status
    lost: bool | None = None
    hasRuntimeData: bool | None = None
    statusText: str | None = None
    # Optional: an offline battery (``lost=true``) returns a partial payload
    # that omits batStatus/soc/vBat/pCharge/pDisCharge.  Keeping them required
    # rejected the whole response and stripped the battery-bank entities
    # (eg4_web_monitor#256).
    batStatus: str | None = None

    # State of Charge
    soc: int | None = None

    # Voltage (÷10 for volts at aggregate level)
    vBat: int | None = None
    totalVoltageText: str | None = None

    # Power (direct watts)
    ppv: int | None = None  # PV power
    pCharge: int | None = None
    pDisCharge: int | None = None
    batPower: int | None = None  # Battery power
    pinv: int | None = None  # Inverter power
    prec: int | None = None  # Grid power
    peps: int | None = None  # EPS/backup power

    # Capacity (Ah) - optional for inverters without batteries
    maxBatteryCharge: int | None = None
    currentBatteryCharge: float | None = None
    remainCapacity: int | None = None
    fullCapacity: int | None = None
    capacityPercent: int | None = None

    # Current
    currentText: str | None = None
    currentType: str | None = None  # "charge" or "discharge"

    # Individual Battery Modules
    # Optional - API may not return this field for some configurations (e.g., no batteries)
    batteryArray: list[BatteryModule] = []
    totalNumber: int | None = None  # Total battery count


class BatteryListItem(BaseModel):
    """Simplified battery item from getBatteryInfoForSet endpoint."""

    batteryKey: str
    batterySn: str
    batIndex: int
    lost: bool


class BatteryListResponse(BaseModel):
    """Response from getBatteryInfoForSet endpoint.

    This endpoint returns a simplified list of batteries without detailed metrics.
    Use get_battery_info() for full battery metrics.
    """

    success: bool
    serialNum: str
    totalNumber: int
    batteryArray: list[BatteryListItem]


class InverterDetail(BaseModel):
    """Inverter detail information."""

    deviceText: str
    fwCode: str
    fwCodeText: str


class InverterInfo(BaseModel):
    """Detailed inverter configuration and device information.

    This endpoint returns static device configuration details,
    not runtime data. Use get_inverter_runtime() for real-time metrics.
    """

    success: bool
    lost: bool
    datalogSn: str
    serialNum: str
    deviceType: int
    phase: int
    dtc: int
    voltClass: int
    fwVersion: int
    hardwareVersion: int
    subDeviceType: int
    allowExport2Grid: bool
    powerRating: int
    machineType: int
    deviceTypeText: str
    inverterDetail: InverterDetail
    deviceInfo: str
    address: int
    powerRatingText: str
    batteryType: BatteryType
    status: int
    statusText: str

    @field_serializer("serialNum", "datalogSn")
    def serialize_serial(self, value: str) -> str:
        """Obfuscate serial numbers in serialized output."""
        return _obfuscate_serial(value)


# GridBOSS/MID Device Models


class MidboxData(BaseModel):
    """GridBOSS/MID device runtime data.

    Note: Voltages are in decivolts (÷10), currents in centiamps (÷100),
    frequency in centihertz (÷100). Power values are in watts (no scaling).
    Energy values are in deciwatt-hours (÷10 for kWh).
    """

    provenance: dict[str, EnergyProvenance] = Field(default_factory=dict)
    # All numeric fields are int | None — None means register read failed / unavailable
    status: int | None
    serverTime: str
    deviceTime: str
    # Grid voltages (÷10 for volts, e.g., 2418 = 241.8V)
    gridRmsVolt: int | None
    upsRmsVolt: int | None
    genRmsVolt: int | None
    gridL1RmsVolt: int | None
    gridL2RmsVolt: int | None
    upsL1RmsVolt: int | None
    upsL2RmsVolt: int | None
    genL1RmsVolt: int | None
    genL2RmsVolt: int | None
    # Currents (÷100 for amps)
    gridL1RmsCurr: int | None
    gridL2RmsCurr: int | None
    loadL1RmsCurr: int | None
    loadL2RmsCurr: int | None
    genL1RmsCurr: int | None
    genL2RmsCurr: int | None
    upsL1RmsCurr: int | None
    upsL2RmsCurr: int | None
    # Power (watts, no scaling)
    gridL1ActivePower: int | None
    gridL2ActivePower: int | None
    loadL1ActivePower: int | None
    loadL2ActivePower: int | None
    genL1ActivePower: int | None
    genL2ActivePower: int | None
    upsL1ActivePower: int | None
    upsL2ActivePower: int | None
    hybridPower: int | None
    # Smart port status
    smartPort1Status: int | None
    smartPort2Status: int | None
    smartPort3Status: int | None
    smartPort4Status: int | None
    # Frequency (÷100 for Hz)
    phaseLockFreq: int | None
    gridFreq: int | None
    genFreq: int | None

    # ===========================================
    # Smart Load Power Fields (watts, no scaling)
    # Optional - not all devices report all fields
    # ===========================================

    # Smart Load 1 Power (per-phase)
    smartLoad1L1ActivePower: int | None = None
    smartLoad1L2ActivePower: int | None = None

    # Smart Load 2 Power (per-phase)
    smartLoad2L1ActivePower: int | None = None
    smartLoad2L2ActivePower: int | None = None

    # Smart Load 3 Power (per-phase)
    smartLoad3L1ActivePower: int | None = None
    smartLoad3L2ActivePower: int | None = None

    # Smart Load 4 Power (per-phase)
    smartLoad4L1ActivePower: int | None = None
    smartLoad4L2ActivePower: int | None = None

    # Smart Load RMS current, per-phase (÷10 for amps, like grid/load/gen/ups).
    # These carry the same data as GridBOSS Modbus regs 18-25 (smart-port
    # current) — the dongle reads those registers and the cloud relays them
    # here. LOCAL reads regs 18-25 directly; mapping these cloud fields lets
    # pure-cloud mode read the identical values (#243).
    smartLoad1L1RmsCurr: int | None = None
    smartLoad1L2RmsCurr: int | None = None
    smartLoad2L1RmsCurr: int | None = None
    smartLoad2L2RmsCurr: int | None = None
    smartLoad3L1RmsCurr: int | None = None
    smartLoad3L2RmsCurr: int | None = None
    smartLoad4L1RmsCurr: int | None = None
    smartLoad4L2RmsCurr: int | None = None

    # ===========================================
    # AC Couple Power Fields (watts, no scaling)
    # Optional - not all devices report all fields
    # ===========================================

    # AC Couple 1 Power (per-phase)
    acCouple1L1ActivePower: int | None = None
    acCouple1L2ActivePower: int | None = None

    # AC Couple 2 Power (per-phase)
    acCouple2L1ActivePower: int | None = None
    acCouple2L2ActivePower: int | None = None

    # AC Couple 3 Power (per-phase)
    acCouple3L1ActivePower: int | None = None
    acCouple3L2ActivePower: int | None = None

    # AC Couple 4 Power (per-phase)
    acCouple4L1ActivePower: int | None = None
    acCouple4L2ActivePower: int | None = None

    # ===========================================
    # Energy Fields (÷10 for kWh)
    # Optional - not all devices report all fields
    # ===========================================

    # UPS Energy (Today and Lifetime)
    eUpsTodayL1: int | None = None
    eUpsTodayL2: int | None = None
    eUpsTotalL1: int | None = None
    eUpsTotalL2: int | None = None

    # Grid Export Energy (Today and Lifetime)
    eToGridTodayL1: int | None = None
    eToGridTodayL2: int | None = None
    eToGridTotalL1: int | None = None
    eToGridTotalL2: int | None = None

    # Grid Import Energy (Today and Lifetime)
    eToUserTodayL1: int | None = None
    eToUserTodayL2: int | None = None
    eToUserTotalL1: int | None = None
    eToUserTotalL2: int | None = None

    # Load Energy (Today and Lifetime)
    eLoadTodayL1: int | None = None
    eLoadTodayL2: int | None = None
    eLoadTotalL1: int | None = None
    eLoadTotalL2: int | None = None

    # AC Couple 1 Energy (Today and Lifetime)
    eACcouple1TodayL1: int | None = None
    eACcouple1TodayL2: int | None = None
    eACcouple1TotalL1: int | None = None
    eACcouple1TotalL2: int | None = None

    # AC Couple 2 Energy (Today and Lifetime)
    eACcouple2TodayL1: int | None = None
    eACcouple2TodayL2: int | None = None
    eACcouple2TotalL1: int | None = None
    eACcouple2TotalL2: int | None = None

    # AC Couple 3 Energy (Today and Lifetime)
    eACcouple3TodayL1: int | None = None
    eACcouple3TodayL2: int | None = None
    eACcouple3TotalL1: int | None = None
    eACcouple3TotalL2: int | None = None

    # AC Couple 4 Energy (Today and Lifetime)
    eACcouple4TodayL1: int | None = None
    eACcouple4TodayL2: int | None = None
    eACcouple4TotalL1: int | None = None
    eACcouple4TotalL2: int | None = None

    # Smart Load 1 Energy (Today and Lifetime)
    eSmartLoad1TodayL1: int | None = None
    eSmartLoad1TodayL2: int | None = None
    eSmartLoad1TotalL1: int | None = None
    eSmartLoad1TotalL2: int | None = None

    # Smart Load 2 Energy (Today and Lifetime)
    eSmartLoad2TodayL1: int | None = None
    eSmartLoad2TodayL2: int | None = None
    eSmartLoad2TotalL1: int | None = None
    eSmartLoad2TotalL2: int | None = None

    # Smart Load 3 Energy (Today and Lifetime)
    eSmartLoad3TodayL1: int | None = None
    eSmartLoad3TodayL2: int | None = None
    eSmartLoad3TotalL1: int | None = None
    eSmartLoad3TotalL2: int | None = None

    # Smart Load 4 Energy (Today and Lifetime)
    eSmartLoad4TodayL1: int | None = None
    eSmartLoad4TodayL2: int | None = None
    eSmartLoad4TotalL1: int | None = None
    eSmartLoad4TotalL2: int | None = None


class MidboxDeviceData(BaseModel):
    """Subset of deviceData from getMidboxRuntime — primary inverter summary.

    The getMidboxRuntime response includes a ``deviceData`` dict with ~45 keys
    representing the primary inverter's status.  We only extract the fields
    needed by MID device properties.
    """

    isOffGrid: bool | None = None


class MidboxRuntime(BaseModel):
    """GridBOSS/MID device runtime response."""

    success: bool
    serialNum: str
    fwCode: str
    # True when the dongle is offline from the portal and the cloud is
    # serving its last register mirror frozen — same semantics as
    # InverterRuntime.lost (present in live captures; previously dropped by
    # pydantic, which hid the outage signal from consumers — #479).
    lost: bool | None = None
    midboxData: MidboxData
    deviceData: MidboxDeviceData | None = None


# Parameter Control Models


class ParameterReadResponse(BaseModel):
    """Parameter read response.

    The API returns parameter keys directly in the response dict,
    not nested under a 'parameters' or 'valueFields' key.
    """

    success: bool
    inverterSn: str
    deviceType: int
    startRegister: int
    pointNumber: int
    valueFrame: str
    inverterRuntimeDeviceTime: str | None = None

    # Allow extra fields for all the parameter keys
    model_config = {"extra": "allow"}

    @property
    def serialNum(self) -> str:
        """Alias for inverterSn for backwards compatibility."""
        return self.inverterSn

    @property
    def parameters(self) -> dict[str, Any]:
        """Extract all parameter fields (excluding metadata fields)."""
        metadata_fields = {
            "success",
            "inverterSn",
            "deviceType",
            "startRegister",
            "pointNumber",
            "valueFrame",
            "inverterRuntimeDeviceTime",
        }
        return {k: v for k, v in self.model_dump().items() if k not in metadata_fields}

    @property
    def raw_registers(self) -> dict[int, int]:
        """The register words the inverter returned, by address.

        ``valueFrame`` is base64 of the words, low byte first. The named
        parameters are the portal's decoding of the same words, which can hide
        bits it does not know.

        Raises:
            ValueError: The frame does not hold exactly ``pointNumber`` words,
                or they are not valid register addresses.
        """
        if self.pointNumber < 1 or not 0 <= self.startRegister <= 0x10000 - self.pointNumber:
            raise ValueError(f"Not a register range: {self.pointNumber} from {self.startRegister}")
        frame = base64.b64decode(self.valueFrame, validate=True)
        if len(frame) != 2 * self.pointNumber:
            raise ValueError(
                f"valueFrame holds {len(frame)} bytes, expected {2 * self.pointNumber} "
                f"for {self.pointNumber} registers at {self.startRegister}"
            )
        words = struct.unpack(f"<{self.pointNumber}H", frame)
        return dict(enumerate(words, self.startRegister))


class QuickChargeStatus(BaseModel):
    """Quick charge/discharge status response.

    Note: The quickCharge/getStatusInfo endpoint returns status for BOTH
    quick charge and quick discharge operations.

    The newer firmware (minute-based Quick Charge) also reports the remaining
    time and task metadata. Older API versions omit these fields, so they
    default to safe values.
    """

    success: bool
    hasUnclosedQuickChargeTask: bool
    hasUnclosedQuickDischargeTask: bool = False  # May not be present in older API versions
    # Seconds remaining before quick charge stops (0 when idle/unknown). Unknown
    # on a local route: active, 0 here, and ``quickChargeMinute`` is None.
    remainTimeBeforeQuickChargeStop: int = 0
    unclosedQuickChargeTaskId: int | None = None
    unclosedQuickChargeTaskStatus: str | None = None
    lowVoltProtect: bool = False
    # Holding register 234 value in minutes — the writable duration setpoint,
    # which also reads back as the live remaining-minutes countdown while a
    # charge runs. Populated only when read from a local transport
    # (LOCAL/HYBRID); ``None`` on the cloud path, which has no equivalent
    # register, or if the local answer lacked it. Distinct from
    # ``remainTimeBeforeQuickChargeStop`` (seconds, which prefers input register
    # 210). Lets a consumer mirror the register faithfully rather than retain a
    # stale preference.
    quickChargeMinute: int | None = None

    @property
    def remaining_minutes(self) -> int:
        """Remaining quick-charge time rounded up to whole minutes.

        Returns 0 when no time remains. ``remainTimeBeforeQuickChargeStop`` is
        reported in seconds by the cloud API, so e.g. 598s -> 10, 61s -> 2.
        """
        return math.ceil(self.remainTimeBeforeQuickChargeStop / 60)


class SuccessResponse(BaseModel):
    """Generic success response."""

    success: bool
    message: str | None = None


class ErrorResponse(BaseModel):
    """Error response."""

    success: bool
    message: str


# Scaling Helper Functions


def scale_voltage(value: int) -> float:
    """Scale voltage value (�100)."""
    return value / 100.0


def scale_current(value: int) -> float:
    """Scale current value (�100)."""
    return value / 100.0


def scale_frequency(value: int) -> float:
    """Scale frequency value (�100)."""
    return value / 100.0


def scale_cell_voltage(value: int) -> float:
    """Scale cell voltage value (�1000)."""
    return value / 1000.0


def scale_temperature(value: int, divisor: int = 10) -> float:
    """Scale temperature value (�10 or �1 depending on field)."""
    return value / divisor


def energy_to_kwh(value: int) -> float:
    """Convert energy from Wh to kWh."""
    return value / 1000.0


# Firmware Update Models


class UpdateStatus(StrEnum):
    """Firmware update status enumeration."""

    READY = "READY"
    UPLOADING = "UPLOADING"
    WAITING = "WAITING"
    COMPLETE = "COMPLETE"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    UNKNOWN = "UNKNOWN"

    @classmethod
    def _missing_(cls, _value: object) -> UpdateStatus:
        return cls.UNKNOWN


class UpdateEligibilityMessage(StrEnum):
    """Update eligibility status messages."""

    ALLOW_TO_UPDATE = "allowToUpdate"
    DEVICE_UPDATING = "deviceUpdating"
    PARALLEL_GROUP_UPDATING = "parallelGroupUpdating"
    NOT_ALLOWED_IN_PARALLEL = "notAllowedInParallel"
    WARN_PARALLEL = "warnParallel"
    UNKNOWN = "unknown"

    @classmethod
    def _missing_(cls, _value: object) -> UpdateEligibilityMessage:
        # The firmware API emits undocumented eligibility strings on some
        # devices (e.g. a literal ``deviceBusy`` observed on the 6000XP during
        # a multi-step update, eg4_web_monitor#353). Fall back to UNKNOWN so an
        # unrecognized value never crashes a live update via ValidationError;
        # UNKNOWN is not ALLOW_TO_UPDATE, so ``is_allowed`` stays False (the
        # device is treated as not-yet-eligible, the safe default).
        return cls.UNKNOWN


class FirmwareUpdateDetails(BaseModel):
    """Detailed firmware update information."""

    serialNum: str
    deviceType: int
    standard: str
    firmwareType: str
    fwCodeBeforeUpload: str
    # Current firmware versions
    v1: int  # Application firmware version
    v2: int  # Parameter firmware version
    v3Value: int
    # Latest available versions (optional - only present when updates are available)
    lastV1: int | None = None
    lastV1FileName: str | None = None
    lastV2: int | None = None
    lastV2FileName: str | None = None
    # Master controller version
    m3Version: int
    # Update compatibility flags
    pcs1UpdateMatch: bool
    pcs2UpdateMatch: bool
    pcs3UpdateMatch: bool
    # Multi-step update flags
    needRunStep2: bool
    needRunStep3: bool
    needRunStep4: bool
    needRunStep5: bool
    # Device type flags
    midbox: bool
    lowVoltBattery: bool
    type6: bool

    @field_serializer("serialNum")
    def serialize_serial(self, value: str) -> str:
        """Obfuscate serial number in serialized output."""
        return _obfuscate_serial(value)

    @property
    def has_app_update(self) -> bool:
        """Check if application firmware update is available."""
        return self.lastV1 is not None and self.v1 < self.lastV1 and self.pcs1UpdateMatch

    @property
    def has_parameter_update(self) -> bool:
        """Check if parameter firmware update is available."""
        return self.lastV2 is not None and self.v2 < self.lastV2 and self.pcs2UpdateMatch

    @property
    def has_update(self) -> bool:
        """Check if any firmware update is available."""
        return self.has_app_update or self.has_parameter_update


class FirmwareUpdateCheck(BaseModel):
    """Firmware update check response."""

    success: bool
    details: FirmwareUpdateDetails
    infoForwardUrl: str | None = None

    @classmethod
    def create_up_to_date(cls, serial_num: str) -> FirmwareUpdateCheck:
        """Create a FirmwareUpdateCheck indicating firmware is already up to date.

        This is used when the API returns a "firmware is already the latest version"
        message, which should be treated as a successful check with no update available.

        Args:
            serial_num: Device serial number

        Returns:
            FirmwareUpdateCheck with details indicating no update is available
        """
        # Create minimal details with no update available
        # All version fields set to 0, no latest versions, compatibility flags False
        details = FirmwareUpdateDetails(
            serialNum=serial_num,
            deviceType=0,
            standard="",
            firmwareType="",
            fwCodeBeforeUpload="",
            v1=0,  # Current version unknown
            v2=0,
            v3Value=0,
            lastV1=None,  # No update available
            lastV1FileName=None,
            lastV2=None,
            lastV2FileName=None,
            m3Version=0,
            pcs1UpdateMatch=False,  # No update match
            pcs2UpdateMatch=False,
            pcs3UpdateMatch=False,
            needRunStep2=False,
            needRunStep3=False,
            needRunStep4=False,
            needRunStep5=False,
            midbox=False,
            lowVoltBattery=False,
            type6=False,
        )
        return cls(success=True, details=details, infoForwardUrl=None)


class FirmwareDeviceInfo(BaseModel):
    """Individual device firmware update information."""

    inverterSn: str
    startTime: str
    stopTime: str
    standardUpdate: bool
    firmware: str
    firmwareType: str
    updateStatus: UpdateStatus
    isSendStartUpdate: bool
    isSendEndUpdate: bool
    packageIndex: int
    updateRate: str

    @field_serializer("inverterSn")
    def serialize_serial(self, value: str) -> str:
        """Obfuscate serial number in serialized output."""
        return _obfuscate_serial(value)

    @property
    def is_in_progress(self) -> bool:
        """Check if update is currently in progress.

        Uses multiple indicators for reliable detection:
        - updateStatus must be UPLOADING, READY, or WAITING
        - isSendEndUpdate must be False (not completed yet)
        - isSendStartUpdate must be True for UPLOADING/READY
        - WAITING is busy even before the start flag is visible

        This ensures we accurately detect active updates and avoid
        false positives from completed or failed updates.

        Returns:
            True if update is actively in progress, False otherwise
        """
        return not self.isSendEndUpdate and (
            (
                self.updateStatus in (UpdateStatus.UPLOADING, UpdateStatus.READY)
                and self.isSendStartUpdate
            )
            or self.updateStatus == UpdateStatus.WAITING
        )

    @property
    def is_complete(self) -> bool:
        """Check if update completed successfully.

        Uses multiple indicators for reliable detection:
        - updateStatus is SUCCESS or COMPLETE
        - isSendEndUpdate is True (end notification sent)
        - stopTime is populated (not empty string)

        Returns:
            True if update completed successfully, False otherwise
        """
        return (
            (
                self.updateStatus == UpdateStatus.SUCCESS
                or self.updateStatus == UpdateStatus.COMPLETE
            )
            and self.isSendEndUpdate
            and bool(self.stopTime.strip())
        )

    @property
    def is_failed(self) -> bool:
        """Check if update failed.

        Returns:
            True if update failed, False otherwise
        """
        return self.updateStatus == UpdateStatus.FAILED


class FirmwareUpdateStatus(BaseModel):
    """Firmware update status response."""

    receiving: bool
    progressing: bool
    fileReady: bool
    deviceInfos: list[FirmwareDeviceInfo]

    @property
    def has_active_updates(self) -> bool:
        """Check if any device has an active update."""
        return any(device.is_in_progress for device in self.deviceInfos)


class UpdateEligibilityStatus(BaseModel):
    """Update eligibility status response."""

    success: bool
    msg: UpdateEligibilityMessage

    @property
    def is_allowed(self) -> bool:
        """Check if device is allowed to update."""
        return self.success and self.msg == UpdateEligibilityMessage.ALLOW_TO_UPDATE


class FirmwareUpdateInfo(BaseModel):
    """Home Assistant-friendly firmware update information.

    This model provides all fields needed to create an Update entity in Home Assistant,
    including required properties (installed_version, latest_version, title) and
    optional properties (release_summary, release_url, in_progress, etc.).

    Example:
        ```python
        update_info = await inverter.get_firmware_update_info()
        if update_info.update_available:
            print(f"Update: {update_info.installed_version} → {update_info.latest_version}")
            print(f"Release notes: {update_info.release_url}")
            print(f"Summary: {update_info.release_summary}")
        ```
    """

    # Required HA Update Entity properties
    installed_version: str  # Current firmware version (e.g., "IAAB-1300")
    latest_version: str  # Latest available version
    title: str  # Software title (e.g., "Inverter Firmware", "GridBOSS Firmware")

    # Optional HA Update Entity properties
    release_summary: str | None = None  # Brief changelog (max 255 chars)
    release_url: str | None = None  # URL to full release notes
    in_progress: bool = False  # Whether update is currently installing
    update_percentage: int | None = None  # Installation progress (0-100)

    # Additional metadata for HA entity configuration
    device_class: str = "firmware"  # UpdateDeviceClass.FIRMWARE
    supported_features: list[str] = []  # e.g., ["install", "progress", "release_notes"]

    # Raw API data for advanced use
    app_version_current: int | None = None  # v1 from API
    app_version_latest: int | None = None  # lastV1 from API
    param_version_current: int | None = None  # v2 from API
    param_version_latest: int | None = None  # lastV2 from API
    app_filename: str | None = None  # lastV1FileName from API
    param_filename: str | None = None  # lastV2FileName from API
    # Multi-step chain advertisement (needRunStep2..5 from API). Diagnostic:
    # the orchestrator's re-run decision is driven by the post-step re-check
    # (an update remaining available), not these flags — their exact firmware
    # semantics are unverified, so they must not gate writes either way.
    needs_run_steps: list[int] = []

    @property
    def update_available(self) -> bool:
        """Check if firmware update is available.

        Returns:
            True if latest_version is newer than installed_version.
        """
        return self.installed_version != self.latest_version

    @property
    def has_app_update(self) -> bool:
        """Check if application firmware update is available.

        Returns:
            True if app firmware update is available.
        """
        return (
            self.app_version_current is not None
            and self.app_version_latest is not None
            and self.app_version_current < self.app_version_latest
        )

    @property
    def has_parameter_update(self) -> bool:
        """Check if parameter firmware update is available.

        Returns:
            True if parameter firmware update is available.
        """
        return (
            self.param_version_current is not None
            and self.param_version_latest is not None
            and self.param_version_current < self.param_version_latest
        )

    @classmethod
    def from_api_response(
        cls,
        check: FirmwareUpdateCheck,
        title: str,
        in_progress: bool = False,
        update_percentage: int | None = None,
    ) -> FirmwareUpdateInfo:
        """Create FirmwareUpdateInfo from API response.

        Args:
            check: FirmwareUpdateCheck from API
            title: Device title (e.g., "FlexBOSS21 Firmware", "GridBOSS Firmware")
            in_progress: Whether update is currently installing
            update_percentage: Installation progress (0-100)

        Returns:
            FirmwareUpdateInfo instance with HA-compatible fields.

        Example:
            ```python
            api_check = await client.firmware.check_firmware_updates(serial)
            update_info = FirmwareUpdateInfo.from_api_response(
                api_check,
                title="FlexBOSS21 Firmware"
            )
            ```
        """
        details = check.details

        # Construct latest version from lastV1/lastV2 (or use current if no updates)
        # Format: {prefix}{v1_hex}{v2_hex} where v1/v2 are always the LAST two
        # bytes of the displayed code and the prefix is everything before them.
        # The prefix is NOT always "{code}-": 6000XP-class devices carry a third
        # leading version byte inside it (e.g. "ccaa-1E1415" -> prefix "ccaa-1E",
        # v1=0x14, v2=0x15), while 18KPV-class codes are plain "fAAB-2122"
        # (prefix "fAAB-"). Splitting on "-" dropped the extra byte and showed
        # "ccaa-1515" as the update target (eg4_web_monitor#353).
        # Note: API returns decimal values, but firmware versions use hexadecimal
        if details.has_app_update or details.has_parameter_update:
            # Use lastV1/lastV2 if there's an actual update, otherwise use current
            latest_v1 = details.lastV1 if details.has_app_update else details.v1
            latest_v2 = details.lastV2 if details.has_parameter_update else details.v2
            code = details.fwCodeBeforeUpload
            current_suffix = f"{details.v1:02X}{details.v2:02X}"
            if len(code) > 4 and code[-4:].upper() == current_suffix:
                # Verified layout: current v1/v2 occupy the trailing 4 hex
                # chars, so replacing exactly those preserves any prefix bytes.
                latest_version = f"{code[:-4]}{latest_v1:02X}{latest_v2:02X}"
            else:
                # Unverified layout — legacy fallback (2-byte suffix assumed).
                fw_code = code.split("-")[0] if "-" in code else code[:4]
                latest_version = f"{fw_code}-{latest_v1:02X}{latest_v2:02X}"
        else:
            # No updates available
            latest_version = details.fwCodeBeforeUpload

        # Generate release summary (max 255 chars for HA)
        # Format as hex to match firmware version format (e.g., IAAB-1300 means v1=0x13)
        summary_parts = []
        if details.has_app_update:
            summary_parts.append(f"App firmware: v{details.v1:02X} → v{details.lastV1:02X}")
        if details.has_parameter_update:
            summary_parts.append(f"Parameter firmware: v{details.v2:02X} → v{details.lastV2:02X}")
        release_summary = "; ".join(summary_parts) if summary_parts else None

        # Determine supported features based on API capabilities
        supported_features = ["install"]  # All devices support install
        if update_percentage is not None:
            supported_features.append("progress")
        if check.infoForwardUrl:
            supported_features.append("release_notes")

        return cls(
            # Required HA properties
            installed_version=details.fwCodeBeforeUpload,
            latest_version=latest_version,
            title=title,
            # Optional HA properties
            release_summary=release_summary,
            release_url=check.infoForwardUrl,
            in_progress=in_progress,
            update_percentage=update_percentage,
            # Metadata
            device_class="firmware",
            supported_features=supported_features,
            # Raw API data
            app_version_current=details.v1,
            app_version_latest=details.lastV1,
            param_version_current=details.v2,
            param_version_latest=details.lastV2,
            app_filename=details.lastV1FileName,
            param_filename=details.lastV2FileName,
            needs_run_steps=[
                step
                for step, needed in (
                    (2, details.needRunStep2),
                    (3, details.needRunStep3),
                    (4, details.needRunStep4),
                    (5, details.needRunStep5),
                )
                if needed
            ],
        )


class ParallelFirmwareWarning(BaseModel, frozen=True):
    """Device and offer requiring an operator decision about backup power."""

    serial_number: str = Field(min_length=1, repr=False, exclude=True)
    installed_version: str = Field(min_length=1)
    target_version: str = Field(min_length=1)


class FirmwareUpdateRunResult(BaseModel):
    """Outcome of a run-to-completion firmware update orchestration.

    Some devices (e.g. 6000XP) require the ``standardUpdate/run`` call to be
    issued once per firmware component — the portal/mobile app chains these
    automatically, but a single call leaves the device on a partial version
    (eg4_web_monitor#353). ``run_firmware_update_to_completion()`` re-checks
    and re-runs until the device converges on the latest version, and reports
    the outcome here.

    Attributes:
        success: True only if the device converged on the latest firmware
            (no update remains available after the final step).
        converged: Same signal as success for completed runs; False when the
            run stopped early (start refused, timeout, no progress, or step
            budget exhausted).
        steps_run: Number of update steps the server accepted (refused
            busy retries are not counted).
        message: Human-readable outcome summary (safe to surface in UI/logs).
        final_version: The device's firmware code after the run, when known.
    """

    success: bool
    converged: bool
    steps_run: int
    message: str
    final_version: str | None = None
    parallel_warning: ParallelFirmwareWarning | None = None


# Dongle Connection Status Models


class DongleStatus(BaseModel):
    """Dongle connection status from findOnlineDatalog endpoint.

    The dongle (datalog) is the communication module that connects
    inverters to the cloud monitoring service. This model represents
    its current online/offline status.

    The API returns:
    - msg: "current" when dongle is actively communicating
    - msg: "" (empty) when dongle is offline/not communicating

    Example:
        ```python
        status = await client.devices.get_dongle_status("BC34000380")
        if status.is_online:
            print("Dongle is online and communicating")
        else:
            print("Dongle is offline - inverter data may be stale")
        ```
    """

    success: bool
    msg: str = ""

    @property
    def is_online(self) -> bool:
        """Check if the dongle is currently online.

        Returns:
            True if dongle is actively communicating, False otherwise.
        """
        return self.msg == "current"

    @property
    def status_text(self) -> str:
        """Get human-readable status text.

        Returns:
            "Online" or "Offline" based on dongle status.
        """
        return "Online" if self.is_online else "Offline"


class DatalogListItem(BaseModel):
    """Individual datalog (dongle) information from datalog/list endpoint.

    The datalog is the communication module (dongle) that connects inverters
    to the cloud monitoring service. This endpoint provides all datalogs
    for a plant with their connection status.

    Note: The `lost` field indicates disconnection (true = disconnected/offline,
    false = connected/online). This is the inverse of typical "online" semantics.
    """

    datalogSn: str
    plantId: int
    plantName: str
    endUserAccount: str
    datalogType: str  # e.g., "WLAN"
    datalogTypeText: str  # e.g., "WLAN"
    createDate: str  # e.g., "2025-06-19"
    lost: bool  # true = disconnected, false = connected
    serverId: int
    lastUpdateTime: str  # e.g., "2026-01-14 17:35:16"

    @property
    def is_online(self) -> bool:
        """Check if the datalog is currently online.

        Returns:
            True if datalog is connected, False if disconnected.
        """
        return not self.lost

    @property
    def status_text(self) -> str:
        """Get human-readable status text.

        Returns:
            "Online" or "Offline" based on connection status.
        """
        return "Online" if self.is_online else "Offline"


class DatalogListResponse(BaseModel):
    """Response from datalog/list endpoint.

    Returns all datalogs (dongles) for a plant or all plants accessible
    to the user. Use plantId=-1 to get all datalogs across all plants.

    Example:
        ```python
        # Get all datalogs for a specific plant
        response = await client.devices.get_datalog_list(plant_id=19147)
        for datalog in response.rows:
            status = "online" if datalog.is_online else "offline"
            print(f"Datalog {datalog.datalogSn}: {status}")
        ```
    """

    total: int
    rows: list[DatalogListItem]

    def get_status_by_serial(self, datalog_sn: str) -> bool | None:
        """Get online status for a specific datalog serial.

        Args:
            datalog_sn: Datalog serial number

        Returns:
            True if online, False if offline, None if not found
        """
        for item in self.rows:
            if item.datalogSn == datalog_sn:
                return item.is_online
        return None


# Historical Energy Models (inverterChart endpoints)


class DailyEnergyHistoryEntry(BaseModel):
    """One day of historical energy totals.

    Source: rows of ``/WManage/api/inverterChart/monthColumn`` (single
    inverter) or ``/WManage/api/inverterChart/monthColumnParallel``
    (parallel-group aggregate) — the endpoints the EG4 mobile app uses for
    its daily energy bar charts.

    Raw fields use the cloud convention of 0.1 kWh units, consistent with
    :class:`EnergyInfo` (confirmed by the EG4 app, which divides these
    values by 10 before plotting them on kWh axes). Use the ``*_kwh``
    properties for scaled values.

    Field availability differs between the two endpoint variants:

    - Single inverter rows carry per-string PV (``ePv1Day``..``ePv3Day``)
      and ``eToGridDay``.
    - Parallel rows carry aggregated ``ePvDay`` and ``eExportDay``, plus
      ``eImportDay`` (grid import) and ``eGenDay`` (generator-port energy —
      AC-coupled PV on gen-port sites).  Live-verified 2026-06-11 on plant
      19147: ``eGenDay`` matched the GridBOSS AC-couple daily exactly.
    - ``eDisChgDay`` and ``eConsumptionDay`` appear in both variants.
    - The remaining fields mirror the standard daily energy family and may
      be absent depending on server/firmware version; absent fields are
      ``None`` and the corresponding ``*_kwh`` property returns ``None``.
    """

    day: int
    """1-based day of month."""

    ePvDay: float | None = None
    ePv1Day: float | None = None
    ePv2Day: float | None = None
    ePv3Day: float | None = None
    eInvDay: float | None = None
    eRecDay: float | None = None
    eChgDay: float | None = None
    eDisChgDay: float | None = None
    eEpsDay: float | None = None
    eToGridDay: float | None = None
    eExportDay: float | None = None
    eToUserDay: float | None = None
    eImportDay: float | None = None
    eConsumptionDay: float | None = None
    eGenDay: float | None = None

    @staticmethod
    def _scaled(value: float | None) -> float | None:
        """Convert a raw 0.1 kWh value to kWh (None-safe)."""
        return None if value is None else value / 10.0

    @property
    def pv_kwh(self) -> float | None:
        """PV generation in kWh (aggregate field or sum of PV strings)."""
        if self.ePvDay is not None:
            return self._scaled(self.ePvDay)
        strings = [v for v in (self.ePv1Day, self.ePv2Day, self.ePv3Day) if v is not None]
        if not strings:
            return None
        return self._scaled(sum(strings))

    @property
    def inverter_kwh(self) -> float | None:
        """Inverter output energy (yield) in kWh."""
        return self._scaled(self.eInvDay)

    @property
    def ac_charge_kwh(self) -> float | None:
        """AC charge (rectifier) energy in kWh."""
        return self._scaled(self.eRecDay)

    @property
    def charge_kwh(self) -> float | None:
        """Battery charge energy in kWh."""
        return self._scaled(self.eChgDay)

    @property
    def discharge_kwh(self) -> float | None:
        """Battery discharge energy in kWh."""
        return self._scaled(self.eDisChgDay)

    @property
    def eps_kwh(self) -> float | None:
        """EPS/backup output energy in kWh."""
        return self._scaled(self.eEpsDay)

    @property
    def export_kwh(self) -> float | None:
        """Grid export energy in kWh (``eToGridDay``, else ``eExportDay``)."""
        if self.eToGridDay is not None:
            return self._scaled(self.eToGridDay)
        return self._scaled(self.eExportDay)

    @property
    def import_kwh(self) -> float | None:
        """Grid import energy in kWh (``eImportDay``, else ``eToUserDay``).

        The parallel endpoint names this field ``eImportDay`` while the
        single-inverter endpoint uses ``eToUserDay`` — same dual-name
        situation as :attr:`export_kwh`.
        """
        if self.eImportDay is not None:
            return self._scaled(self.eImportDay)
        return self._scaled(self.eToUserDay)

    @property
    def consumption_kwh(self) -> float | None:
        """Load consumption energy in kWh."""
        return self._scaled(self.eConsumptionDay)

    @property
    def generator_kwh(self) -> float | None:
        """Generator-port energy in kWh (``eGenDay``, parallel endpoint).

        On systems with AC-coupled PV wired to the generator port this is
        the daily AC-couple production.
        """
        return self._scaled(self.eGenDay)


class MonthlyEnergyHistory(BaseModel):
    """Daily energy history for one calendar month.

    Returned by
    :meth:`pylxpweb.endpoints.analytics.AnalyticsEndpoints.get_month_daily_energy`.
    ``days`` is ordered by day of month; for the current month the server
    may return fewer rows than calendar days, or zero-filled trailing rows.
    """

    success: bool
    year: int
    month: int
    days: list[DailyEnergyHistoryEntry]
