"""Canonical inverter holding register map.

The library's one table of inverter holding registers (function code 0x03), used
for every inverter family.  Addresses are shared, but one scale, limit or value
meaning does not fit every model.  Most here come from EG4 hybrids, e.g. registers
20 and 66, which differ off-grid.  Some come from a protocol table and are wrong on
hybrids: register 177 is in watts here, and hybrids use 0.1 kW.  See
docs/registers/FAMILIES.md.  A definition does not mean that a model accepts a
write.  A GridBOSS has its own registers.

Cross-validated against:
  - EG4-18KPV-12LV Modbus Protocol specification (holding registers 0-202)
  - Luxpower Modbus RTU Protocol (Table 8 Holding Register Mapping)
  - Live API testing on 18KPV hardware (REGISTER_TO_PARAM_KEYS, 2026-01-27)
  - EG4-Inverter-Modbus project (poldim) and eg4-modbus-monitor (galets)

Each HoldingRegisterDefinition carries:
  register address → scale/signed/min/max → canonical name → API param key → HA entity key

Two types of entries:
  - Value registers: bit_position=None, full 16-bit (or 32-bit) value with scale/min/max.
  - Bit-field entries: bit_position=0-15 and field_width=1-16 within a register.
    Multiple bit-field entries may share the same address.

The `api_param_key` field matches the HOLD_* or FUNC_* strings returned by the
cloud API and local Modbus parameter reads.  These are the keys used by pylxpweb's
parameter dict and the HA integration's number/switch entities.

Verified API param keys are from live 18KPV testing.  Unverified keys are derived
from documentation and follow the same HOLD_* naming convention.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from pylxpweb._limits import (
    ONGRID_DISCHARGE_CUTOFF_SOC_MAX,
    ONGRID_DISCHARGE_CUTOFF_SOC_MIN,
)
from pylxpweb.registers.inverter_input import ALL, ScaleFactor


class HoldingCategory(StrEnum):
    """Logical grouping for holding register parameters."""

    SYSTEM = "system"
    FUNCTION = "function"
    GRID = "grid"
    POWER = "power"
    BATTERY = "battery"
    SCHEDULE = "schedule"
    GENERATOR = "generator"
    REACTIVE = "reactive"
    OUTPUT = "output"


@dataclass(frozen=True)
class HoldingRegisterDefinition:
    """Single holding register parameter definition.

    For value registers: bit_position is None, address is the Modbus register.
    For bit-field entries: bit_position is 0-15 within the register at address
      and field_width is the number of occupied bits. Multiple entries may
      share the same address.

    Attributes:
        address: Modbus holding register address (function code 0x03).
        canonical_name: Stable API name.  Once published, MUST NOT change.
        api_param_key: The HOLD_* or FUNC_* key used by the cloud/local API.
            This is the key in pylxpweb's parameter dict.
        ha_entity_key: Home Assistant entity key (number/switch/select).
            None if not exposed as an HA entity.
        bit_position: For bitfield entries, the bit index (0-15).
            None for value registers.
        bit_width: 16 (single register) or 32 (register pair, low word first).
        scale: Divisor to convert raw value to engineering units.
        signed: True for two's-complement signed values.
        unit: Engineering unit string.
        min_value: Minimum allowed value (after scaling).  None if unconstrained.
        max_value: Maximum allowed value (after scaling).  None if unconstrained.
        writable: False for read-only holding registers (versions, serial).
        category: Logical grouping for UI organisation and read scheduling.
        models: Which InverterFamily values support this register.
        description: Human-readable description.
        field_width: Number of bits occupied by a bit-field entry. Defaults to
            one for boolean fields; compound selectors use a wider value.
    """

    address: int
    canonical_name: str
    api_param_key: str
    ha_entity_key: str | None = None
    bit_position: int | None = None
    bit_width: int = 16
    scale: ScaleFactor = ScaleFactor.NONE
    signed: bool = False
    unit: str = ""
    min_value: float | None = None
    max_value: float | None = None
    writable: bool = True
    category: HoldingCategory = HoldingCategory.POWER
    models: frozenset[str] = ALL
    description: str = ""
    field_width: int = 1


# =============================================================================
# INVERTER HOLDING REGISTERS (Function Code 0x03, Read/Write)
# =============================================================================
# Organised by logical section.  Bitfield registers list every verified bit.
# API param keys marked (verified) were confirmed via live 18KPV testing.

INVERTER_HOLDING_REGISTERS: tuple[HoldingRegisterDefinition, ...] = (
    # =========================================================================
    # SYSTEM INFORMATION (regs 9-10, read-only)
    # =========================================================================
    HoldingRegisterDefinition(
        address=9,
        canonical_name="com_protocol_version",
        api_param_key="HOLD_COM_VERSION",
        writable=False,
        category=HoldingCategory.SYSTEM,
        description="Communication protocol version.",
    ),
    HoldingRegisterDefinition(
        address=10,
        canonical_name="controller_version",
        api_param_key="HOLD_CONTROLLER_VERSION",
        writable=False,
        category=HoldingCategory.SYSTEM,
        description="Controller firmware version.",
    ),
    # =========================================================================
    # COMMUNICATION (regs 15-16, 19)
    # =========================================================================
    HoldingRegisterDefinition(
        address=15,
        canonical_name="modbus_address",
        api_param_key="HOLD_COM_ADDR",  # verified
        min_value=1,
        max_value=247,
        category=HoldingCategory.SYSTEM,
        description="Modbus RTU slave address.",
    ),
    HoldingRegisterDefinition(
        address=16,
        canonical_name="language",
        api_param_key="HOLD_LANGUAGE",  # verified
        min_value=0,
        max_value=1,
        category=HoldingCategory.SYSTEM,
        description="Display language. 0=English, 1=German/Chinese.",
    ),
    HoldingRegisterDefinition(
        address=19,
        canonical_name="device_type_code",
        api_param_key="HOLD_DEVICE_TYPE_CODE",  # verified
        writable=False,
        category=HoldingCategory.SYSTEM,
        description="Device type identification code. MID/GridBOSS=50.",
    ),
    # =========================================================================
    # PV CONFIGURATION (reg 20, reg 22 value interpretation)
    # =========================================================================
    HoldingRegisterDefinition(
        address=20,
        canonical_name="pv_input_mode",
        api_param_key="HOLD_PV_INPUT_MODE",  # verified
        min_value=0,
        max_value=7,
        category=HoldingCategory.OUTPUT,
        description="PV input connection model (0-7, model-dependent).",
    ),
    # lxp_modbus has StartPVVolt in bits 0-14 and FeedInGridEn in bit 15, but on EG4
    # hardware FeedInGridEn is register 21 bit 15 (live Modbus read). The portal also
    # returns FUNC_LSP_* names for this register: it decodes the same bits again. They
    # are not bit fields that a local write could use.
    HoldingRegisterDefinition(
        address=22,
        canonical_name="pv_start_voltage",
        api_param_key="HOLD_START_PV_VOLT",
        scale=ScaleFactor.DIV_10,
        unit="V",
        min_value=90.0,
        max_value=500.0,
        category=HoldingCategory.OUTPUT,
        description="PV start-up voltage.  Note: reg 22 also carries LSP function bits.",
    ),
    # =========================================================================
    # FUNCTION ENABLE BITFIELD — Register 21 (16 bits, verified 100%)
    # =========================================================================
    # Critical control register for EPS, AC charge, forced charge/discharge.
    HoldingRegisterDefinition(
        address=21,
        bit_position=0,
        canonical_name="eps_enable",
        api_param_key="FUNC_EPS_EN",  # verified
        ha_entity_key="battery_backup",
        category=HoldingCategory.FUNCTION,
        description="EPS/off-grid mode enable (Battery Backup).",
    ),
    HoldingRegisterDefinition(
        address=21,
        bit_position=1,
        canonical_name="overload_derate_enable",
        api_param_key="FUNC_OVF_LOAD_DERATE_EN",  # verified
        category=HoldingCategory.FUNCTION,
        description="Overload/overfrequency load derate enable.",
    ),
    HoldingRegisterDefinition(
        address=21,
        bit_position=2,
        canonical_name="drms_enable",
        api_param_key="FUNC_DRMS_EN",  # verified
        category=HoldingCategory.FUNCTION,
        description="Demand Response Management System enable.",
    ),
    HoldingRegisterDefinition(
        address=21,
        bit_position=3,
        canonical_name="lvrt_enable",
        api_param_key="FUNC_LVRT_EN",  # verified
        category=HoldingCategory.FUNCTION,
        description="Low voltage ride-through enable.",
    ),
    HoldingRegisterDefinition(
        address=21,
        bit_position=4,
        canonical_name="anti_island_enable",
        api_param_key="FUNC_ANTI_ISLAND_EN",  # verified
        category=HoldingCategory.FUNCTION,
        description="Anti-islanding protection enable.",
    ),
    HoldingRegisterDefinition(
        address=21,
        bit_position=5,
        canonical_name="neutral_detect_enable",
        api_param_key="FUNC_NEUTRAL_DETECT_EN",  # verified
        category=HoldingCategory.FUNCTION,
        description="Neutral line detection enable.",
    ),
    HoldingRegisterDefinition(
        address=21,
        bit_position=6,
        canonical_name="grid_on_power_soft_start",
        api_param_key="FUNC_GRID_ON_POWER_SS_EN",  # verified
        category=HoldingCategory.FUNCTION,
        description="Grid-on power soft start enable.",
    ),
    HoldingRegisterDefinition(
        address=21,
        bit_position=7,
        canonical_name="ac_charge_enable",
        api_param_key="FUNC_AC_CHARGE",  # verified
        ha_entity_key="ac_charge",
        category=HoldingCategory.FUNCTION,
        description="AC (grid) charging enable.",
    ),
    HoldingRegisterDefinition(
        address=21,
        bit_position=8,
        canonical_name="seamless_switching_enable",
        api_param_key="FUNC_SW_SEAMLESSLY_EN",  # verified
        category=HoldingCategory.FUNCTION,
        description="Seamless grid/off-grid switching enable.",
    ),
    HoldingRegisterDefinition(
        address=21,
        bit_position=9,
        canonical_name="power_on",
        api_param_key="FUNC_SET_TO_STANDBY",  # verified
        category=HoldingCategory.FUNCTION,
        description="Power on control. 0=Standby, 1=Power On.",
    ),
    HoldingRegisterDefinition(
        address=21,
        bit_position=10,
        canonical_name="forced_discharge_enable",
        api_param_key="FUNC_FORCED_DISCHG_EN",  # verified
        ha_entity_key="forced_discharge",
        category=HoldingCategory.FUNCTION,
        description="Forced battery discharge enable.",
    ),
    HoldingRegisterDefinition(
        address=21,
        bit_position=11,
        canonical_name="forced_charge_enable",
        api_param_key="FUNC_FORCED_CHG_EN",  # verified
        ha_entity_key="pv_charge_priority",
        category=HoldingCategory.FUNCTION,
        description="Forced PV charge enable (PV Charge Priority in HA).",
    ),
    HoldingRegisterDefinition(
        address=21,
        bit_position=12,
        canonical_name="isolation_detect_enable",
        api_param_key="FUNC_ISO_EN",  # verified
        category=HoldingCategory.FUNCTION,
        description="PV isolation detection enable.",
    ),
    HoldingRegisterDefinition(
        address=21,
        bit_position=13,
        canonical_name="gfci_enable",
        api_param_key="FUNC_GFCI_EN",  # verified
        category=HoldingCategory.FUNCTION,
        description="Ground fault circuit interrupter enable.",
    ),
    HoldingRegisterDefinition(
        address=21,
        bit_position=14,
        canonical_name="dci_enable",
        api_param_key="FUNC_DCI_EN",  # verified
        category=HoldingCategory.FUNCTION,
        description="DC injection detection enable.",
    ),
    HoldingRegisterDefinition(
        address=21,
        bit_position=15,
        canonical_name="feed_in_grid_enable",
        api_param_key="FUNC_FEED_IN_GRID_EN",  # verified
        category=HoldingCategory.FUNCTION,
        description="Feed-in (export) to grid enable.",
    ),
    # NOTE: Register 22 was previously mapped as 11 FUNC_LSP_* bit fields.
    # Live Modbus reads confirm reg 22 is a scalar PV start voltage (decivolts).
    # The cloud API returns FUNC_LSP_* by reinterpreting reg 22 bits server-side;
    # those are NOT real Modbus bit fields for local reads/writes.
    # The scalar HoldingRegisterDefinition for reg 22 is above (pv_start_voltage).
    # =========================================================================
    # GRID CONNECTION TIMING (regs 23-24)
    # =========================================================================
    HoldingRegisterDefinition(
        address=23,
        canonical_name="grid_connection_wait_time",
        api_param_key="HOLD_CONNECT_TIME",  # verified
        unit="s",
        min_value=30,
        max_value=600,
        category=HoldingCategory.GRID,
        description="Grid connection wait time after power-up.",
    ),
    HoldingRegisterDefinition(
        address=24,
        canonical_name="grid_reconnection_wait_time",
        api_param_key="HOLD_RECONNECT_TIME",  # verified
        unit="s",
        min_value=0,
        max_value=900,
        category=HoldingCategory.GRID,
        description="Grid reconnection wait time after fault.",
    ),
    # =========================================================================
    # GRID VOLTAGE / FREQUENCY PROTECTION (regs 25, 27-28)
    # =========================================================================
    HoldingRegisterDefinition(
        address=25,
        canonical_name="grid_voltage_connection_low",
        api_param_key="HOLD_GRID_VOLT_CONN_LOW",  # verified
        scale=ScaleFactor.DIV_10,
        unit="V",
        category=HoldingCategory.GRID,
        description="Grid voltage connection low limit.",
    ),
    HoldingRegisterDefinition(
        address=27,
        canonical_name="grid_frequency_connection_low",
        api_param_key="HOLD_GRID_FREQ_CONN_LOW",  # verified
        scale=ScaleFactor.DIV_100,
        unit="Hz",
        category=HoldingCategory.GRID,
        description="Grid frequency connection low limit.",
    ),
    HoldingRegisterDefinition(
        address=28,
        canonical_name="grid_frequency_connection_high",
        api_param_key="HOLD_GRID_FREQ_CONN_HIGH",  # verified
        scale=ScaleFactor.DIV_100,
        unit="Hz",
        category=HoldingCategory.GRID,
        description="Grid frequency connection high limit.",
    ),
    # =========================================================================
    # LSP WHOLE-DAY SCHEDULE BITFIELD — Register 26 (10 bits, verified)
    # =========================================================================
    HoldingRegisterDefinition(
        address=26,
        bit_position=0,
        canonical_name="lsp_whole_bypass_1_enable",
        api_param_key="FUNC_LSP_WHOLE_BYPASS_1_EN",  # verified
        category=HoldingCategory.FUNCTION,
        description="LSP whole-day bypass period 1 enable.",
    ),
    HoldingRegisterDefinition(
        address=26,
        bit_position=1,
        canonical_name="lsp_whole_bypass_2_enable",
        api_param_key="FUNC_LSP_WHOLE_BYPASS_2_EN",  # verified
        category=HoldingCategory.FUNCTION,
        description="LSP whole-day bypass period 2 enable.",
    ),
    HoldingRegisterDefinition(
        address=26,
        bit_position=2,
        canonical_name="lsp_whole_bypass_3_enable",
        api_param_key="FUNC_LSP_WHOLE_BYPASS_3_EN",  # verified
        category=HoldingCategory.FUNCTION,
        description="LSP whole-day bypass period 3 enable.",
    ),
    HoldingRegisterDefinition(
        address=26,
        bit_position=3,
        canonical_name="lsp_whole_battery_first_1_enable",
        api_param_key="FUNC_LSP_WHOLE_BAT_FIRST_1_EN",  # verified
        category=HoldingCategory.FUNCTION,
        description="LSP whole-day battery-first period 1 enable.",
    ),
    HoldingRegisterDefinition(
        address=26,
        bit_position=4,
        canonical_name="lsp_whole_battery_first_2_enable",
        api_param_key="FUNC_LSP_WHOLE_BAT_FIRST_2_EN",  # verified
        category=HoldingCategory.FUNCTION,
        description="LSP whole-day battery-first period 2 enable.",
    ),
    HoldingRegisterDefinition(
        address=26,
        bit_position=5,
        canonical_name="lsp_whole_battery_first_3_enable",
        api_param_key="FUNC_LSP_WHOLE_BAT_FIRST_3_EN",  # verified
        category=HoldingCategory.FUNCTION,
        description="LSP whole-day battery-first period 3 enable.",
    ),
    HoldingRegisterDefinition(
        address=26,
        bit_position=6,
        canonical_name="lsp_whole_self_consumption_1_enable",
        api_param_key="FUNC_LSP_WHOLE_SELF_CONSUMPTION_1_EN",  # verified
        category=HoldingCategory.FUNCTION,
        description="LSP whole-day self-consumption period 1 enable.",
    ),
    HoldingRegisterDefinition(
        address=26,
        bit_position=7,
        canonical_name="lsp_whole_self_consumption_2_enable",
        api_param_key="FUNC_LSP_WHOLE_SELF_CONSUMPTION_2_EN",  # verified
        category=HoldingCategory.FUNCTION,
        description="LSP whole-day self-consumption period 2 enable.",
    ),
    HoldingRegisterDefinition(
        address=26,
        bit_position=8,
        canonical_name="lsp_whole_self_consumption_3_enable",
        api_param_key="FUNC_LSP_WHOLE_SELF_CONSUMPTION_3_EN",  # verified
        category=HoldingCategory.FUNCTION,
        description="LSP whole-day self-consumption period 3 enable.",
    ),
    HoldingRegisterDefinition(
        address=26,
        bit_position=9,
        canonical_name="lsp_battery_volt_or_soc",
        api_param_key="FUNC_LSP_BATT_VOLT_OR_SOC",  # verified
        category=HoldingCategory.FUNCTION,
        description="LSP battery control mode. 0=voltage, 1=SOC.",
    ),
    # =========================================================================
    # REACTIVE POWER CONTROL (regs 59-62)
    # =========================================================================
    HoldingRegisterDefinition(
        address=59,
        canonical_name="reactive_power_mode",
        api_param_key="HOLD_Q_MODE",
        min_value=0,
        max_value=4,
        category=HoldingCategory.REACTIVE,
        description="Reactive power control mode (0-4).",
    ),
    HoldingRegisterDefinition(
        address=60,
        canonical_name="reactive_power_pv_mode",
        api_param_key="HOLD_Q_PV_MODE",
        min_value=0,
        max_value=4,
        category=HoldingCategory.REACTIVE,
        description="PV reactive power control mode (0-4).",
    ),
    HoldingRegisterDefinition(
        address=61,
        canonical_name="reactive_power_setting",
        api_param_key="HOLD_Q_POWER",
        signed=True,
        unit="%",
        min_value=-100,
        max_value=100,
        category=HoldingCategory.REACTIVE,
        description="Reactive power percentage setting.",
    ),
    HoldingRegisterDefinition(
        address=62,
        canonical_name="reactive_power_pv_setting",
        api_param_key="HOLD_Q_PV_POWER",
        signed=True,
        unit="%",
        min_value=-100,
        max_value=100,
        category=HoldingCategory.REACTIVE,
        description="PV reactive power percentage setting.",
    ),
    # =========================================================================
    # POWER CONTROL (regs 64-67)
    # =========================================================================
    HoldingRegisterDefinition(
        address=64,
        canonical_name="charge_power_percent",
        api_param_key="HOLD_CHG_POWER_PERCENT_CMD",  # verified
        ha_entity_key="pv_charge_power",
        unit="%",
        min_value=0,
        max_value=100,
        category=HoldingCategory.POWER,
        description="PV/battery charge power percentage.",
    ),
    HoldingRegisterDefinition(
        address=65,
        canonical_name="discharge_power_percent",
        api_param_key="HOLD_DISCHG_POWER_PERCENT_CMD",  # verified
        unit="%",
        min_value=0,
        max_value=100,
        category=HoldingCategory.POWER,
        description="Battery discharge power percentage.",
    ),
    # Scaling metadata note (regs 66/74/82/103, the "100W-unit" family): scale
    # stays NONE here on purpose. LOCAL reads want the raw 100W/decivolt value;
    # only the CLOUD named-write path divides by 10 to reach engineering units,
    # and that ÷10 is recorded once in constants.registers.CLOUD_WRITE_DIV10_
    # REGISTERS (keyed by address). min_value/max_value are the post-scaling
    # engineering bounds (0-10000 W for reg 66; other family members differ).
    # Do NOT fold the ÷10 into `scale` — it would wrongly divide local reads too.
    HoldingRegisterDefinition(
        address=66,
        canonical_name="ac_charge_power",
        api_param_key="HOLD_AC_CHARGE_POWER_CMD",  # verified
        ha_entity_key="ac_charge_power",
        unit="W",
        min_value=0,
        max_value=10000,
        category=HoldingCategory.POWER,
        description="AC charge power. Raw value in 100W units (0-100 = 0-10kW).",
    ),
    HoldingRegisterDefinition(
        address=67,
        canonical_name="ac_charge_soc_limit",
        api_param_key="HOLD_AC_CHARGE_SOC_LIMIT",  # verified
        ha_entity_key="ac_charge_soc_limit",
        unit="%",
        min_value=0,
        # 101% = "never stop AC charging" (SOC can't reach 101, so the stop
        # threshold is never met) — used for battery cell balancing. The
        # inverter accepts and reports 101; bounding at 100 made a live-101
        # value read back as out-of-range. GH eg4_web_monitor#158.
        max_value=101,
        category=HoldingCategory.POWER,
        description="AC charge SOC limit — stop charging at this SOC (0-101%; 101 = never stop).",
    ),
    # =========================================================================
    # AC CHARGE SCHEDULE (regs 68-73)
    # Three windows, start then end, each word packed as hour | minute << 8 like
    # regs 76-81.  canonical_name and api_param_key keep their historic flat
    # hour/minute/enable wording because consumers key on them; the names do
    # NOT describe the content (reg 72 is a start time, not an enable flag).
    # =========================================================================
    # Registers 68-73 were checked against local Modbus entities.
    HoldingRegisterDefinition(
        address=68,
        canonical_name="ac_charge_start_hour_1",
        api_param_key="HOLD_AC_CHARGE_START_HOUR_1",
        category=HoldingCategory.SCHEDULE,
        description="AC charge window 1 start (packed hour|minute).",
    ),
    HoldingRegisterDefinition(
        address=69,
        canonical_name="ac_charge_start_minute_1",
        api_param_key="HOLD_AC_CHARGE_START_MINUTE_1",
        category=HoldingCategory.SCHEDULE,
        description="AC charge window 1 end (packed hour|minute).",
    ),
    HoldingRegisterDefinition(
        address=70,
        canonical_name="ac_charge_end_hour_1",
        api_param_key="HOLD_AC_CHARGE_END_HOUR_1",
        category=HoldingCategory.SCHEDULE,
        description="AC charge window 2 start (packed hour|minute).",
    ),
    HoldingRegisterDefinition(
        address=71,
        canonical_name="ac_charge_end_minute_1",
        api_param_key="HOLD_AC_CHARGE_END_MINUTE_1",
        category=HoldingCategory.SCHEDULE,
        description="AC charge window 2 end (packed hour|minute).",
    ),
    HoldingRegisterDefinition(
        address=72,
        canonical_name="ac_charge_enable_period_1",
        api_param_key="HOLD_AC_CHARGE_ENABLE_1",
        category=HoldingCategory.SCHEDULE,
        description="AC charge window 3 start (packed hour|minute).",
    ),
    HoldingRegisterDefinition(
        address=73,
        canonical_name="ac_charge_enable_period_2",
        api_param_key="HOLD_AC_CHARGE_ENABLE_2",
        category=HoldingCategory.SCHEDULE,
        description="AC charge window 3 end (packed hour|minute).",
    ),
    # =========================================================================
    # FORCED CHARGE (ChgFirst / PV Charge Priority) (regs 74-81)
    # Per EG4-18KPV Modbus PDF, regs 74-81 are "Charging Priority" (ChgFirst).
    # =========================================================================
    # Hardware-verified: FlexBOSS raw 20 -> 2.0 kW, 18kPV raw 120 -> 12.0 kW.
    HoldingRegisterDefinition(
        address=74,
        canonical_name="forced_charge_power_command",
        api_param_key="HOLD_FORCED_CHG_POWER_CMD",
        unit="W",
        min_value=0,
        max_value=15000,
        category=HoldingCategory.SCHEDULE,
        description=(
            "Forced/PV charge (ChgFirst) power command. Raw value in 100W units "
            "(0-150 = 0-15kW); encoding matches AC charge power (reg 66), but "
            "the valid ranges differ."
        ),
    ),
    HoldingRegisterDefinition(
        address=75,
        canonical_name="forced_charge_soc_limit",
        api_param_key="HOLD_FORCED_CHG_SOC_LIMIT",
        unit="%",
        min_value=0,
        max_value=100,
        category=HoldingCategory.SCHEDULE,
        description="Forced charge SOC limit.",
    ),
    HoldingRegisterDefinition(
        address=76,
        canonical_name="forced_charge_time_0_start",
        api_param_key="HOLD_FORCED_CHARGE_TIME_0_START",
        category=HoldingCategory.SCHEDULE,
        description="Forced charge period 0 start (packed hour|minute).",
    ),
    HoldingRegisterDefinition(
        address=77,
        canonical_name="forced_charge_time_0_end",
        api_param_key="HOLD_FORCED_CHARGE_TIME_0_END",
        category=HoldingCategory.SCHEDULE,
        description="Forced charge period 0 end (packed hour|minute).",
    ),
    HoldingRegisterDefinition(
        address=78,
        canonical_name="forced_charge_time_1_start",
        api_param_key="HOLD_FORCED_CHARGE_TIME_1_START",
        category=HoldingCategory.SCHEDULE,
        description="Forced charge period 1 start (packed hour|minute).",
    ),
    HoldingRegisterDefinition(
        address=79,
        canonical_name="forced_charge_time_1_end",
        api_param_key="HOLD_FORCED_CHARGE_TIME_1_END",
        category=HoldingCategory.SCHEDULE,
        description="Forced charge period 1 end (packed hour|minute).",
    ),
    HoldingRegisterDefinition(
        address=80,
        canonical_name="forced_charge_time_2_start",
        api_param_key="HOLD_FORCED_CHARGE_TIME_2_START",
        category=HoldingCategory.SCHEDULE,
        description="Forced charge period 2 start (packed hour|minute).",
    ),
    HoldingRegisterDefinition(
        address=81,
        canonical_name="forced_charge_time_2_end",
        api_param_key="HOLD_FORCED_CHARGE_TIME_2_END",
        category=HoldingCategory.SCHEDULE,
        description="Forced charge period 2 end (packed hour|minute).",
    ),
    # =========================================================================
    # FORCED DISCHARGE (regs 82-89)
    # =========================================================================
    HoldingRegisterDefinition(
        address=82,
        canonical_name="forced_discharge_power_command",
        api_param_key="HOLD_FORCED_DISCHG_POWER_CMD",
        unit="W",
        min_value=0,
        max_value=25500,
        category=HoldingCategory.SCHEDULE,
        description=(
            "Forced discharge power command. Raw value in 100W units "
            "(0-255 = 0-25.5kW), same encoding as AC charge power (reg 66) and "
            "forced charge power (reg 74). Hardware-verified in eg4_web_monitor "
            "PR #249: panel entry 2.5kW reads back raw 25. Cloud UI 'Forced "
            "Discharge Power 1(kW)' accepts float kW in [0, 25.5] (the 18KPV "
            "PDF's percent claim is wrong for this register)."
        ),
    ),
    # Hardware-verified on an EG4 hybrid in eg4_web_monitor PR #249: 18 % reads back raw
    # 18. The portal takes a whole percentage from 0 to 100.
    HoldingRegisterDefinition(
        address=83,
        canonical_name="forced_discharge_soc_limit",
        api_param_key="HOLD_FORCED_DISCHG_SOC_LIMIT",
        unit="%",
        min_value=0,
        max_value=100,
        category=HoldingCategory.SCHEDULE,
        description="Forced discharge SOC limit.",
    ),
    HoldingRegisterDefinition(
        address=84,
        canonical_name="forced_discharge_time_0_start",
        api_param_key="HOLD_FORCED_DISCHARGE_TIME_0_START",
        category=HoldingCategory.SCHEDULE,
        description="Forced discharge period 0 start (packed hour|minute).",
    ),
    HoldingRegisterDefinition(
        address=85,
        canonical_name="forced_discharge_time_0_end",
        api_param_key="HOLD_FORCED_DISCHARGE_TIME_0_END",
        category=HoldingCategory.SCHEDULE,
        description="Forced discharge period 0 end (packed hour|minute).",
    ),
    HoldingRegisterDefinition(
        address=86,
        canonical_name="forced_discharge_time_1_start",
        api_param_key="HOLD_FORCED_DISCHARGE_TIME_1_START",
        category=HoldingCategory.SCHEDULE,
        description="Forced discharge period 1 start (packed hour|minute).",
    ),
    HoldingRegisterDefinition(
        address=87,
        canonical_name="forced_discharge_time_1_end",
        api_param_key="HOLD_FORCED_DISCHARGE_TIME_1_END",
        category=HoldingCategory.SCHEDULE,
        description="Forced discharge period 1 end (packed hour|minute).",
    ),
    HoldingRegisterDefinition(
        address=88,
        canonical_name="forced_discharge_time_2_start",
        api_param_key="HOLD_FORCED_DISCHARGE_TIME_2_START",
        category=HoldingCategory.SCHEDULE,
        description="Forced discharge period 2 start (packed hour|minute).",
    ),
    HoldingRegisterDefinition(
        address=89,
        canonical_name="forced_discharge_time_2_end",
        api_param_key="HOLD_FORCED_DISCHARGE_TIME_2_END",
        category=HoldingCategory.SCHEDULE,
        description="Forced discharge period 2 end (packed hour|minute).",
    ),
    # =========================================================================
    # INVERTER OUTPUT CONFIGURATION (regs 90-91)
    # =========================================================================
    HoldingRegisterDefinition(
        address=90,
        canonical_name="output_voltage_select",
        api_param_key="HOLD_INVERTER_OUTPUT_VOLTAGE",
        min_value=0,
        max_value=3,
        category=HoldingCategory.OUTPUT,
        description="Inverter output voltage. 0=230V, 1=240V, 2=277V, 3=208V.",
    ),
    HoldingRegisterDefinition(
        address=91,
        canonical_name="output_frequency_select",
        api_param_key="HOLD_INVERTER_OUTPUT_FREQUENCY",
        min_value=0,
        max_value=1,
        category=HoldingCategory.OUTPUT,
        description="Inverter output frequency. 0=50Hz, 1=60Hz.",
    ),
    # =========================================================================
    # BATTERY VOLTAGE / CURRENT LIMITS (regs 99-102)
    # =========================================================================
    HoldingRegisterDefinition(
        address=99,
        canonical_name="charge_voltage_ref",
        api_param_key="HOLD_LEAD_ACID_CHARGE_VOLTAGE_REF",
        scale=ScaleFactor.DIV_10,
        unit="V",
        min_value=50.0,
        max_value=59.0,
        category=HoldingCategory.BATTERY,
        description="Battery charge voltage reference (max charge voltage).",
    ),
    HoldingRegisterDefinition(
        address=100,
        canonical_name="discharge_cutoff_voltage",
        api_param_key="HOLD_LEAD_ACID_DISCHARGE_CUT_OFF_VOLT",  # verified
        scale=ScaleFactor.DIV_10,
        unit="V",
        min_value=40.0,
        max_value=50.0,
        category=HoldingCategory.BATTERY,
        description="Battery discharge cutoff voltage.",
    ),
    HoldingRegisterDefinition(
        address=101,
        canonical_name="charge_current_limit",
        api_param_key="HOLD_LEAD_ACID_CHARGE_RATE",  # verified
        ha_entity_key="charge_current",
        unit="A",
        min_value=0,
        max_value=140,
        category=HoldingCategory.BATTERY,
        description="Maximum battery charge current.",
    ),
    HoldingRegisterDefinition(
        address=102,
        canonical_name="discharge_current_limit",
        api_param_key="HOLD_LEAD_ACID_DISCHARGE_RATE",  # verified
        ha_entity_key="discharge_current",
        unit="A",
        min_value=0,
        max_value=140,
        category=HoldingCategory.BATTERY,
        description="Maximum battery discharge current.",
    ),
    # =========================================================================
    # BACKFLOW / POWER SETTINGS (regs 103, 116, 118-119)
    # =========================================================================
    HoldingRegisterDefinition(
        address=103,
        canonical_name="max_backflow_power_percent",
        api_param_key="HOLD_FEED_IN_GRID_POWER_PERCENT",  # verified
        unit="W",
        min_value=0,
        max_value=25500,
        category=HoldingCategory.POWER,
        description=(
            "Maximum export (sell-back) power — 'Grid Sell Back Power(kW)' "
            "in BOTH the EG4 and Luxpower web UIs. Raw value in 100W units "
            "(the reg-66/74/82 encoding), NOT the percent the protocol PDF "
            "and the cloud key name claim: a 2026-04-13 live local probe "
            "read raw 160 on the 18kPV whose cloud named read returns '16' "
            "(= 16.0 kW), and the GH eg4_web_monitor#274 LXP-LB shows "
            "12.1 kW (raw 121) — impossible as a 0-100 percent. The cloud "
            "takes kW floats directly (server scales). The protocol spec "
            "calls reg 103 'MaxBackflowPower'; live single-register named "
            "reads (2026-06-12, 18kPV + FlexBOSS21, GH eg4_web_monitor#135) "
            "prove the cloud API key is HOLD_FEED_IN_GRID_POWER_PERCENT — "
            "HOLD_MAX_BACKFLOW_POWER_PERCENT does not exist on this "
            "hardware. canonical_name retained for API stability despite "
            "the misleading '_percent' suffix."
        ),
    ),
    # HOLD_EXPORT_LOCK_POWER is deliberately NOT mapped: its register is
    # MODEL-DEPENDENT — single-register named reads pin it at 268 on an
    # 18kPV (2026-06-12, value '25.5', plausibly kW with reg-66/74-style
    # 100W raw units), while the 12KPV scanner dump
    # (docs/inverters/12KPV_43XXXXXX39.json) shows it at 261, and it is
    # absent on FlexBOSS21.  Also outside the local parameter read span
    # (0-249) with unverified raw encoding — add only together with a
    # per-model local read/write verification (reg-202 precedent).
    HoldingRegisterDefinition(
        address=116,
        canonical_name="ptouser_start_discharge",
        api_param_key="HOLD_PTOUSER_START_DISCHARGE",
        unit="W",
        min_value=50,
        max_value=10000,
        category=HoldingCategory.POWER,
        description="Power-to-user threshold to start battery discharge.",
    ),
    HoldingRegisterDefinition(
        address=118,
        canonical_name="voltage_start_derating",
        api_param_key="HOLD_VOLTAGE_START_DERATING",
        scale=ScaleFactor.DIV_10,
        unit="V",
        category=HoldingCategory.POWER,
        description="Voltage threshold to start power derating.",
    ),
    HoldingRegisterDefinition(
        address=119,
        canonical_name="power_offset_wct",
        api_param_key="HOLD_POWER_OFFSET_WCT",
        signed=True,
        unit="W",
        min_value=-1000,
        max_value=1000,
        category=HoldingCategory.POWER,
        description="CT power offset calibration (signed).",
    ),
    # =========================================================================
    # SOC LIMITS (regs 105, 125)
    # =========================================================================
    HoldingRegisterDefinition(
        address=105,
        canonical_name="ongrid_discharge_cutoff_soc",
        api_param_key="HOLD_DISCHG_CUT_OFF_SOC_EOD",  # verified
        ha_entity_key="ongrid_discharge_soc",
        unit="%",
        # Shared client bounds; the device/portal may still reject a value.
        min_value=ONGRID_DISCHARGE_CUTOFF_SOC_MIN,
        max_value=ONGRID_DISCHARGE_CUTOFF_SOC_MAX,
        category=HoldingCategory.BATTERY,
        description="On-grid end-of-discharge SOC cutoff.",
    ),
    HoldingRegisterDefinition(
        address=125,
        canonical_name="offgrid_discharge_cutoff_soc",
        api_param_key="HOLD_SOC_LOW_LIMIT_EPS_DISCHG",  # verified
        ha_entity_key="offgrid_discharge_soc",
        unit="%",
        min_value=0,
        max_value=100,
        category=HoldingCategory.BATTERY,
        description="Off-grid/EPS discharge SOC low limit.",
    ),
    # =========================================================================
    # SYSTEM FUNCTION BITFIELD — Register 110 (lineage-wide layout)
    # =========================================================================
    # One layout for every family (eg4_web_monitor #476): both families ever
    # hardware-toggle-tested (12000XP PR #220: buzzer 7 / ECO 15; 18kPV
    # 2026-07-21: green 14) match the ant0nkr lxp_modbus H_FUNCTION_ENABLE_3
    # reference, and the historic 18kPV-specific upper-bit decode matched
    # neither.  See constants.registers.REGISTER_110_PARAM_KEYS for the
    # per-bit evidence trail; unproven slots carry no definition here.
    HoldingRegisterDefinition(
        address=110,
        bit_position=0,
        canonical_name="pv_grid_off_enable",
        api_param_key="FUNC_PV_GRID_OFF_EN",  # verified
        category=HoldingCategory.FUNCTION,
        description="PV grid-off enable (disconnect PV when grid lost).",
    ),
    HoldingRegisterDefinition(
        address=110,
        bit_position=1,
        canonical_name="run_without_grid",
        api_param_key="FUNC_RUN_WITHOUT_GRID",  # verified
        category=HoldingCategory.FUNCTION,
        description=(
            "Fast Zero Export — 'FunctionEn1.ubFastZeroExport' in the LXP "
            "protocol PDF; the EG4 and Luxpower web UIs both toggle this "
            "param from their Grid Sell tab's 'Fast Zero Export' button "
            "(GH eg4_web_monitor#135 + #274 screenshots). Speeds up the "
            "zero-export control loop (import control slows down); vendors "
            "advise selecting it as the opposite of Grid Sell Back. The "
            "canonical name mirrors the vendor param dictionary's literal "
            "'run without grid' wording (kept for API stability) — the bit "
            "does NOT make the inverter run without grid."
        ),
    ),
    HoldingRegisterDefinition(
        address=110,
        bit_position=2,
        canonical_name="micro_grid_enable",
        api_param_key="FUNC_MICRO_GRID_EN",  # verified
        category=HoldingCategory.FUNCTION,
        description="Micro-grid mode enable.",
    ),
    HoldingRegisterDefinition(
        address=110,
        bit_position=3,
        canonical_name="battery_shared",
        api_param_key="FUNC_BAT_SHARED",  # verified
        category=HoldingCategory.FUNCTION,
        description="Battery shared mode (parallel systems).",
    ),
    HoldingRegisterDefinition(
        address=110,
        bit_position=4,
        canonical_name="charge_last",
        api_param_key="FUNC_CHARGE_LAST",  # verified
        category=HoldingCategory.FUNCTION,
        description="Charge last mode — charge battery after loads satisfied.",
    ),
    # Register 110 upper-bit layout rewritten 2026-07-21 (eg4_web_monitor
    # #476): the historic 18kPV-derived positions (buzzer 6, go-to-offgrid
    # 7, green 8, ECO 9, working-mode 10, PVCT/CT sample 11-13) were an
    # unverified decode contradicted by every hardware toggle test.  Only
    # hardware-pinned bits keep definitions; unknown slots have none (they
    # decode as FUNC_110_BITn placeholders via REGISTER_110_PARAM_KEYS).
    HoldingRegisterDefinition(
        address=110,
        bit_position=7,
        canonical_name="buzzer_enable",
        api_param_key="FUNC_BUZZER_EN",  # hardware-verified (PR #220 + lxp_modbus)
        category=HoldingCategory.FUNCTION,
        description="Audible buzzer enable for alarms.",
    ),
    HoldingRegisterDefinition(
        address=110,
        bit_position=10,
        canonical_name="take_load_together",
        api_param_key="FUNC_TAKE_LOAD_TOGETHER",  # hardware toggle-verified 2026-08-01 (#242)
        category=HoldingCategory.FUNCTION,
        description="Take load together mode (parallel load sharing). Bit 10, "
        "toggle-verified on 18kPV via EG4's own cloud functionControl: raw "
        "1056 <-> 32, a single bit-10 delta, bit 5 unmoved (pylxpweb #242). "
        "The pre-2026-08-01 bit-5 mapping was wrong: a local write through it "
        "would have flipped bit 5, which the capture shows is some other "
        "setting (lxp_modbus assigns it to a CT-sample-ratio field, "
        "unconfirmed here).",
    ),
    HoldingRegisterDefinition(
        address=110,
        bit_position=14,
        canonical_name="green_mode_enable",
        api_param_key="FUNC_GREEN_EN",  # hardware-verified 2026-07-21 (#476)
        ha_entity_key="green_mode",
        category=HoldingCategory.FUNCTION,
        description="Green/off-grid mode enable (independent from EPS in reg "
        "21). Bit 14, toggle-verified on 18kPV (raw 1056 <-> 17440, "
        "eg4_web_monitor #476); the pre-2026-07-21 bit-8 mapping was wrong "
        "and wrote into the PVCT-sample region.",
    ),
    HoldingRegisterDefinition(
        address=110,
        bit_position=15,
        canonical_name="battery_eco_enable",
        api_param_key="FUNC_BATTERY_ECO_EN",  # hardware-verified (PR #220)
        category=HoldingCategory.FUNCTION,
        description="Battery eco mode — reduce battery cycling for longevity. "
        "Bit 15, toggle-verified on 12000XP (raw 0x0080 <-> 0x8080, "
        "eg4_web_monitor PR #220); lxp_modbus EcoModeEn agrees lineage-wide.",
    ),
    # =========================================================================
    # SYSTEM TYPE / PARALLEL CONFIGURATION (reg 112)
    # =========================================================================
    HoldingRegisterDefinition(
        address=112,
        canonical_name="system_type",
        api_param_key="HOLD_SYSTEM_TYPE",
        min_value=0,
        max_value=3,
        category=HoldingCategory.SYSTEM,
        description="Parallel system type. 0=Single, 1=Master, 2=Slave, 3=3-Phase Master.",
    ),
    # =========================================================================
    # SYSTEM ENABLE COMPOUND FIELD — Register 120 (bits 0-7)
    # =========================================================================
    # System enable 2 is NOT seven consecutive booleans.  The documented
    # LuxPower layout, independently corroborated by the dedicated AC charge
    # type API's 0x0e mask, is bit 0; compound fields at bits 1-3 and 4-5;
    # then bits 6 and 7.  constants.registers.BIT_FIELD_LAYOUT takes its offsets
    # from these definitions.
    # Do not restore FUNC_SNA_BAT_DISCHARGE_CONTROL or
    # FUNC_PHASE_INDEPEND_COMPENSATE_EN here: those legacy names overlap the
    # ACChargeType field and therefore cannot represent safe local controls.
    HoldingRegisterDefinition(
        address=120,
        bit_position=0,
        canonical_name="half_hour_ac_charge_start_enable",
        api_param_key="FUNC_HALF_HOUR_AC_CHG_START_EN",  # verified
        category=HoldingCategory.FUNCTION,
        description="Half-hour AC charge start enable.",
    ),
    HoldingRegisterDefinition(
        address=120,
        bit_position=1,
        field_width=3,
        canonical_name="ac_charge_type",
        api_param_key="BIT_AC_CHARGE_TYPE",  # verified
        min_value=0,
        max_value=7,
        category=HoldingCategory.FUNCTION,
        description="AC charge type selector (bits 1-3).",
    ),
    HoldingRegisterDefinition(
        address=120,
        bit_position=4,
        field_width=2,
        canonical_name="discharge_control_type",
        api_param_key="BIT_DISCHG_CONTROL_TYPE",  # verified
        min_value=0,
        max_value=3,
        category=HoldingCategory.FUNCTION,
        description="Discharge control type selector (bits 4-5).",
    ),
    HoldingRegisterDefinition(
        address=120,
        bit_position=6,
        canonical_name="ongrid_eod_type",
        api_param_key="BIT_ON_GRID_EOD_TYPE",  # verified
        category=HoldingCategory.FUNCTION,
        description="On-grid end-of-discharge type. 0=voltage, 1=SOC.",
    ),
    HoldingRegisterDefinition(
        address=120,
        bit_position=7,
        canonical_name="generator_charge_type",
        api_param_key="BIT_GENERATOR_CHARGE_TYPE",  # verified
        category=HoldingCategory.FUNCTION,
        description="Generator charge type selection bit.",
    ),
    # =========================================================================
    # FLOAT CHARGE / EQUALIZATION / BATTERY CAPACITY (regs 144, 147-151)
    # =========================================================================
    HoldingRegisterDefinition(
        address=144,
        canonical_name="float_charge_voltage",
        api_param_key="HOLD_FLOAT_CHARGE_VOLTAGE",
        scale=ScaleFactor.DIV_10,
        unit="V",
        min_value=50.0,
        max_value=56.0,
        category=HoldingCategory.BATTERY,
        description="Float (maintenance) charge voltage.",
    ),
    HoldingRegisterDefinition(
        address=147,
        canonical_name="battery_capacity",
        api_param_key="HOLD_BATTERY_CAPACITY",
        unit="Ah",
        min_value=0,
        max_value=10000,
        category=HoldingCategory.BATTERY,
        description="Battery bank total capacity.",
    ),
    HoldingRegisterDefinition(
        address=148,
        canonical_name="battery_nominal_voltage",
        api_param_key="HOLD_BATTERY_NOMINAL_VOLTAGE",
        scale=ScaleFactor.DIV_10,
        unit="V",
        min_value=40.0,
        max_value=59.0,
        category=HoldingCategory.BATTERY,
        description="Battery bank nominal voltage.",
    ),
    HoldingRegisterDefinition(
        address=149,
        canonical_name="equalization_voltage",
        api_param_key="HOLD_EQUALIZATION_VOLTAGE",
        scale=ScaleFactor.DIV_10,
        unit="V",
        min_value=50.0,
        max_value=59.0,
        category=HoldingCategory.BATTERY,
        description="Equalization charge voltage.",
    ),
    HoldingRegisterDefinition(
        address=150,
        canonical_name="equalization_interval",
        api_param_key="HOLD_EQUALIZATION_PERIOD",  # verified
        unit="days",
        min_value=0,
        max_value=365,
        category=HoldingCategory.BATTERY,
        description="Equalization charge interval in days. 0=disabled.",
    ),
    HoldingRegisterDefinition(
        address=151,
        canonical_name="equalization_time",
        api_param_key="HOLD_EQUALIZATION_TIME",
        unit="h",
        min_value=0,
        max_value=24,
        category=HoldingCategory.BATTERY,
        description="Equalization charge duration in hours.",
    ),
    # =========================================================================
    # OUTPUT PRIORITY / LINE MODE (regs 145-146)
    # =========================================================================
    HoldingRegisterDefinition(
        address=145,
        canonical_name="output_priority",
        api_param_key="HOLD_OUTPUT_PRIORITY",
        min_value=0,
        max_value=2,
        category=HoldingCategory.OUTPUT,
        description="Output source priority. 0=Battery First, 1=PV First, 2=AC First.",
    ),
    HoldingRegisterDefinition(
        address=146,
        canonical_name="line_mode",
        api_param_key="HOLD_LINE_MODE",
        min_value=0,
        max_value=2,
        category=HoldingCategory.OUTPUT,
        description="AC input line mode. 0=APL (normal), 1=UPS, 2=GEN (generator).",
    ),
    # =========================================================================
    # AC CHARGE VOLTAGE / SOC TRIGGERS (regs 158-161)
    # =========================================================================
    HoldingRegisterDefinition(
        address=158,
        canonical_name="ac_charge_start_voltage",
        # Write name is the READ name: the server rejects
        # "HOLD_AC_CHARGE_START_VOLTAGE" for writes with HTTP 400, but accepts
        # "HOLD_AC_CHARGE_START_BATTERY_VOLTAGE" (live-validated 2026-07-07 on
        # FlexBOSS21 52******81, delta write→readback→restore 40→40.5→40). The
        # legacy "_VOLTAGE" name stays reachable via PARAM_ALIASES.
        api_param_key="HOLD_AC_CHARGE_START_BATTERY_VOLTAGE",
        scale=ScaleFactor.DIV_10,
        unit="V",
        min_value=38.4,
        max_value=52.0,
        category=HoldingCategory.BATTERY,
        description="Battery voltage to start AC charging.",
    ),
    HoldingRegisterDefinition(
        address=159,
        canonical_name="ac_charge_end_voltage",
        # Write name is the READ name (see reg 158); the server rejects
        # "HOLD_AC_CHARGE_END_VOLTAGE" for writes with HTTP 400 but accepts
        # "HOLD_AC_CHARGE_END_BATTERY_VOLTAGE" (live-validated 2026-07-07).
        api_param_key="HOLD_AC_CHARGE_END_BATTERY_VOLTAGE",
        scale=ScaleFactor.DIV_10,
        unit="V",
        min_value=48.0,
        max_value=59.0,
        category=HoldingCategory.BATTERY,
        description="Battery voltage to stop AC charging.",
    ),
    HoldingRegisterDefinition(
        address=160,
        canonical_name="ac_charge_start_soc",
        api_param_key="HOLD_AC_CHARGE_START_BATTERY_SOC",  # verified
        ha_entity_key="ac_charge_start_soc",
        unit="%",
        min_value=1,
        max_value=90,
        category=HoldingCategory.BATTERY,
        description="Battery SOC to start AC charging.",
    ),
    # The portal value is raw 1:1, like register 160 (eg4_web_monitor#331/#332).
    #
    # Inverter AC-couple START/END SOC (_12K_HOLD_AC_COUPLE_{START,END}_SOC,
    # eg4_web_monitor#352) are DELIBERATELY not defined: they are CLOUD-ONLY
    # named params (ControlEndpoints.set_inverter_ac_couple_{start,end}_soc). The
    # SNA12K-US probe co-locates both onto the FUNC_LSP_BYPASS bitfield block
    # (regs 219-221 = the 48-bit LSP-bypass bitmap), a block-detection artifact
    # that cannot pin their true register; the clean sibling *_VOLT params sit at
    # regs 222/223. Add a row here only with a live LOCAL Modbus probe of the
    # SOC addresses (SCALE_NONE %, raw 1:1) — hardware-evidence follow-up.
    HoldingRegisterDefinition(
        address=161,
        canonical_name="ac_charge_end_soc",
        api_param_key="HOLD_AC_CHARGE_END_BATTERY_SOC",
        unit="%",
        min_value=20,
        max_value=100,
        category=HoldingCategory.BATTERY,
        description="Battery SOC to stop AC charging.",
    ),
    # =========================================================================
    # BATTERY LOW SETTINGS (regs 162-165, 167)
    # =========================================================================
    HoldingRegisterDefinition(
        address=162,
        canonical_name="battery_low_voltage",
        api_param_key="HOLD_BATTERY_LOW_VOLTAGE",
        scale=ScaleFactor.DIV_10,
        unit="V",
        min_value=40.0,
        max_value=50.0,
        category=HoldingCategory.BATTERY,
        description="Battery low voltage alarm threshold.",
    ),
    HoldingRegisterDefinition(
        address=163,
        canonical_name="battery_low_back_voltage",
        api_param_key="HOLD_BATTERY_LOW_BACK_VOLTAGE",
        scale=ScaleFactor.DIV_10,
        unit="V",
        min_value=42.0,
        max_value=52.0,
        category=HoldingCategory.BATTERY,
        description="Battery low-back (recovery) voltage.",
    ),
    HoldingRegisterDefinition(
        address=164,
        canonical_name="battery_low_soc",
        api_param_key="HOLD_BATTERY_LOW_SOC",
        unit="%",
        min_value=0,
        max_value=90,
        category=HoldingCategory.BATTERY,
        description="Battery low SOC alarm threshold.",
    ),
    HoldingRegisterDefinition(
        address=165,
        canonical_name="battery_low_back_soc",
        api_param_key="HOLD_BATTERY_LOW_BACK_SOC",
        unit="%",
        min_value=20,
        max_value=100,
        category=HoldingCategory.BATTERY,
        description="Battery low-back (recovery) SOC.",
    ),
    HoldingRegisterDefinition(
        address=167,
        canonical_name="battery_low_to_utility_soc",
        api_param_key="HOLD_BATTERY_LOW_TO_UTILITY_SOC",
        unit="%",
        min_value=0,
        max_value=100,
        category=HoldingCategory.BATTERY,
        description="Battery SOC to switch from battery to utility.",
    ),
    # =========================================================================
    # BATTERY LOW / EOD VOLTAGE (regs 166, 169)
    # =========================================================================
    HoldingRegisterDefinition(
        address=166,
        canonical_name="battery_low_to_utility_voltage",
        api_param_key="HOLD_BATTERY_LOW_TO_UTILITY_VOLTAGE",
        scale=ScaleFactor.DIV_10,
        unit="V",
        min_value=44.4,
        max_value=51.4,
        category=HoldingCategory.BATTERY,
        description="Battery voltage to switch from battery to utility.",
    ),
    HoldingRegisterDefinition(
        address=168,
        canonical_name="ac_charge_battery_current",
        api_param_key="HOLD_AC_CHARGE_BATTERY_CURRENT",
        unit="A",
        min_value=0,
        max_value=140,
        category=HoldingCategory.BATTERY,
        description="Maximum AC charge battery current.",
    ),
    HoldingRegisterDefinition(
        address=169,
        canonical_name="ongrid_eod_voltage",
        api_param_key="HOLD_ON_GRID_EOD_VOLTAGE",
        scale=ScaleFactor.DIV_10,
        unit="V",
        min_value=40.0,
        max_value=56.0,
        category=HoldingCategory.BATTERY,
        description="On-grid end-of-discharge voltage.",
    ),
    # =========================================================================
    # MAX GRID INPUT / GENERATOR RATED POWER (regs 176-177)
    # =========================================================================
    HoldingRegisterDefinition(
        address=176,
        canonical_name="max_grid_input_power",
        api_param_key="HOLD_MAX_GRID_INPUT_POWER",
        unit="W",
        category=HoldingCategory.GRID,
        description="Maximum grid input power limit.",
    ),
    HoldingRegisterDefinition(
        address=177,
        canonical_name="generator_rated_power",
        api_param_key="HOLD_GEN_RATED_POWER",
        unit="W",
        category=HoldingCategory.GENERATOR,
        description="Generator rated power for charge control.",
    ),
    # =========================================================================
    # HOLD_P2 (reg 190) — purpose unclear, may be parallel-related
    # =========================================================================
    HoldingRegisterDefinition(
        address=190,
        canonical_name="hold_p2",
        api_param_key="HOLD_P2",  # verified
        category=HoldingCategory.SYSTEM,
        description="Hold register P2 (purpose under investigation).",
    ),
    # =========================================================================
    # GENERATOR CHARGE SETTINGS (regs 194-198)
    # =========================================================================
    HoldingRegisterDefinition(
        address=194,
        canonical_name="gen_charge_start_voltage",
        api_param_key="HOLD_GEN_CHARGE_START_VOLTAGE",
        scale=ScaleFactor.DIV_10,
        unit="V",
        min_value=38.4,
        max_value=52.0,
        category=HoldingCategory.GENERATOR,
        description="Generator charge start voltage.",
    ),
    HoldingRegisterDefinition(
        address=195,
        canonical_name="gen_charge_end_voltage",
        api_param_key="HOLD_GEN_CHARGE_END_VOLTAGE",
        scale=ScaleFactor.DIV_10,
        unit="V",
        min_value=48.0,
        max_value=59.0,
        category=HoldingCategory.GENERATOR,
        description="Generator charge end voltage.",
    ),
    HoldingRegisterDefinition(
        address=196,
        canonical_name="gen_charge_start_soc",
        api_param_key="HOLD_GEN_CHARGE_START_SOC",
        unit="%",
        min_value=0,
        max_value=90,
        category=HoldingCategory.GENERATOR,
        description="Generator charge start SOC.",
    ),
    HoldingRegisterDefinition(
        address=197,
        canonical_name="gen_charge_end_soc",
        api_param_key="HOLD_GEN_CHARGE_END_SOC",
        unit="%",
        min_value=20,
        max_value=100,
        category=HoldingCategory.GENERATOR,
        description="Generator charge end SOC.",
    ),
    HoldingRegisterDefinition(
        address=198,
        canonical_name="max_gen_charge_battery_current",
        api_param_key="HOLD_MAX_GEN_CHARGE_BATTERY_CURRENT",
        unit="A",
        min_value=0,
        max_value=60,
        category=HoldingCategory.GENERATOR,
        description="Maximum generator charge battery current.",
    ),
    # =========================================================================
    # STOP DISCHARGE VOLTAGE (reg 202, live-verified 2026-06-11)
    # =========================================================================
    # Scale stays NONE (raw decivolts for LOCAL reads); the CLOUD named-write
    # ÷10 (decivolts→volts) lives in constants.registers.CLOUD_WRITE_DIV10_
    # REGISTERS. min_value/max_value are post-scaling volts [40, 56]. See the
    # reg-66 "100W-unit family" note for why the ÷10 is not in `scale`.
    HoldingRegisterDefinition(
        address=202,
        canonical_name="stop_discharge_voltage",
        api_param_key="_12K_HOLD_STOP_DISCHG_VOLT",
        unit="V",
        min_value=40,
        max_value=56,
        category=HoldingCategory.BATTERY,
        description=(
            "Forced-discharge stop voltage — the voltage-regime counterpart of "
            "the reg-83 stop SOC (cloud UI gates it with disChgVoltEnable). "
            "Register located by single-register cloud window bisection and "
            "confirmed by write/readback/revert on an 18kPV and a FlexBOSS21 "
            "(40 -> 41.5 -> 40 V). Cloud read/write uses float volts [40, 56]. "
            "Raw encoding verified DECIVOLTS 2026-06-11 (local read raw 400 vs "
            "cloud 40 V on an 18kPV), so the register is mapped in "
            "REGISTER_TO_PARAM_KEYS; local reads surface the raw decivolt "
            "value and callers normalize by magnitude (>=100 -> /10)."
        ),
    ),
    # =========================================================================
    # SYSTEM CHARGE SOC LIMIT (reg 227, verified)
    # =========================================================================
    HoldingRegisterDefinition(
        address=227,
        canonical_name="system_charge_soc_limit",
        api_param_key="HOLD_SYSTEM_CHARGE_SOC_LIMIT",  # verified
        ha_entity_key="system_charge_soc_limit",
        unit="%",
        min_value=0,
        # 101% = "never stop / top balancing" (the stop threshold is
        # unreachable since SOC can't exceed 100), the LiFePO4 cell-balance
        # trigger — same semantics as AC charge SOC (reg 67). The read
        # property, the cloud setter (set_system_charge_soc_limit), and the HA
        # entity already use 101; this metadata was the lone stale 100.
        # Cloud-confirmed accepting 101 on an 18kPV (2026-06-13, reg 227 write
        # 80->101->restore). GH eg4_web_monitor#158.
        max_value=101,
        category=HoldingCategory.BATTERY,
        description="System charge SOC limit (0-101%; 101 = top balancing / never stop).",
    ),
    # =========================================================================
    # SYSTEM CHARGE VOLTAGE LIMIT (reg 228, confirmed 2026-02-18)
    # =========================================================================
    HoldingRegisterDefinition(
        address=228,
        canonical_name="system_charge_volt_limit",
        api_param_key="HOLD_SYSTEM_CHARGE_VOLT_LIMIT",  # verified
        ha_entity_key="system_charge_volt_limit",
        scale=ScaleFactor.DIV_10,
        unit="V",
        min_value=48.0,
        max_value=60.0,
        category=HoldingCategory.BATTERY,
        description=(
            "System-level charge voltage limit (stops all charging at this "
            "voltage). Active when battery charge control is in Voltage mode "
            "(reg 179 bit 9 = 1)."
        ),
    ),
    # =========================================================================
    # GRID PEAK SHAVING (regs 206-208 / 218-219 / 232, located 2026-06-12)
    # =========================================================================
    # eg4-gfu5: the family was located by single-register cloud window reads
    # ((reg, 1) named-parameter reads) on an 18kPV AND a FlexBOSS21 — both
    # devices return identical name placements.  The previous row mapped PS1
    # to register 231 (claimed 32-bit) — WRONG on both counts: (231,1) returns
    # ZERO named parameters on either inverter, and 232 is the time-period-2
    # power (PS2), not a high word.  Register 231 itself is a real but UNKNOWN
    # field (raw 0; a past authorized raw write quantized 55 -> 54, i.e. even
    # values only) — deliberately left unmapped.
    #
    # The power (206/232, deci-kW) and voltage (208/219, decivolts) raw
    # encodings are now VERIFIED (pylxpweb#158 DoubleDoc local write raw 41 ->
    # 4.1 kW on portal/LCD; 2026-07-04 live cloud write "12" -> readback "12";
    # SOC/volt raw-vs-named cross-check in the 2026-06-12 sweep), so the whole
    # family is mapped in REGISTER_TO_PARAM_KEYS for local reads, with the four
    # power/voltage members scaled to cloud engineering units by
    # LOCAL_PARAM_SCALE_DIV10 (eg4_web_monitor#328).
    HoldingRegisterDefinition(
        address=206,
        canonical_name="grid_peak_shaving_power",
        api_param_key="_12K_HOLD_GRID_PEAK_SHAVING_POWER",  # verified at 206
        ha_entity_key="grid_peak_shaving_power",
        unit="kW",
        min_value=0,
        max_value=25.5,
        category=HoldingCategory.GRID,
        description=(
            "Grid peak shaving power limit, time period 1.  Cloud read/write "
            "uses float kW [0, 25.5].  Register located 2026-06-12 by "
            "single-register cloud window reads on an 18kPV and a FlexBOSS21 "
            "((206,1) names this key; (231,1) names nothing).  Raw encoding "
            "VERIFIED deci-kW (raw = kW * 10): pylxpweb#158 (DoubleDoc) wrote "
            "raw 41 to this register locally and the portal + LCD displayed "
            "4.1 kW, and a 2026-07-04 live cloud test wrote '12' and read back "
            "'12' (raw 120).  Now mapped in REGISTER_TO_PARAM_KEYS; the "
            "transport decode scales it to the cloud kW string via "
            "LOCAL_PARAM_SCALE_DIV10 (eg4_web_monitor#328).  Cloud NAK note: "
            "the cloud rejects writes (DATAFRAME_TIMEOUT) while "
            "FUNC_GRID_PEAK_SHAVING (reg 179 bit 7) is OFF, and firmware zeroes "
            "this setpoint when the mode deactivates — the integration gates "
            "the UX, not this row."
        ),
    ),
    HoldingRegisterDefinition(
        address=207,
        canonical_name="grid_peak_shaving_soc",
        api_param_key="_12K_HOLD_GRID_PEAK_SHAVING_SOC",  # verified at 207
        ha_entity_key="grid_peak_shaving_soc",
        unit="%",
        min_value=0,
        max_value=100,
        category=HoldingCategory.GRID,
        description=(
            "Grid peak shaving SOC threshold, time period 1.  Located "
            "2026-06-12 via (207,1) cloud reads on an 18kPV and a FlexBOSS21; "
            "raw 1:1 percent proven by raw-vs-named cross-check in the same "
            "responses (raw 80 -> '80').  Mapped in REGISTER_TO_PARAM_KEYS "
            "(eg4_web_monitor#328); raw 1:1, so the transport decode surfaces "
            "the value unscaled (not in LOCAL_PARAM_SCALE_DIV10)."
        ),
    ),
    HoldingRegisterDefinition(
        address=208,
        canonical_name="grid_peak_shaving_volt",
        api_param_key="_12K_HOLD_GRID_PEAK_SHAVING_VOLT",  # verified at 208
        ha_entity_key="grid_peak_shaving_volt",
        scale=ScaleFactor.DIV_10,
        unit="V",
        # min/max are a maintainer-chosen guard bracketing typical battery
        # operating voltages — no firmware/portal bound has been captured.
        min_value=40.0,
        max_value=64.0,
        category=HoldingCategory.GRID,
        description=(
            "Grid peak shaving battery voltage threshold, time period 1.  "
            "Located 2026-06-12 via (208,1) cloud reads on an 18kPV and a "
            "FlexBOSS21; decivolt raw encoding proven by raw-vs-named "
            "cross-check in the same responses (raw 520 -> '52' V).  Mapped in "
            "REGISTER_TO_PARAM_KEYS (eg4_web_monitor#328); the transport decode "
            "scales it to volts via LOCAL_PARAM_SCALE_DIV10."
        ),
    ),
    HoldingRegisterDefinition(
        address=218,
        canonical_name="grid_peak_shaving_soc_2",
        api_param_key="_12K_HOLD_GRID_PEAK_SHAVING_SOC_2",  # verified at 218
        ha_entity_key="grid_peak_shaving_soc_2",
        unit="%",
        min_value=0,
        max_value=100,
        category=HoldingCategory.GRID,
        description=(
            "Grid peak shaving SOC threshold, time period 2.  Located "
            "2026-06-12 via (218,1) cloud reads on an 18kPV and a FlexBOSS21; "
            "raw 1:1 percent proven by raw-vs-named cross-check (raw 50 -> "
            "'50').  Mapped in REGISTER_TO_PARAM_KEYS (eg4_web_monitor#328); "
            "raw 1:1, surfaced unscaled — see grid_peak_shaving_soc."
        ),
    ),
    HoldingRegisterDefinition(
        address=219,
        canonical_name="grid_peak_shaving_volt_2",
        api_param_key="_12K_HOLD_GRID_PEAK_SHAVING_VOLT_2",  # verified at 219
        ha_entity_key="grid_peak_shaving_volt_2",
        scale=ScaleFactor.DIV_10,
        unit="V",
        # min/max are a maintainer-chosen guard bracketing typical battery
        # operating voltages — no firmware/portal bound has been captured.
        min_value=40.0,
        max_value=64.0,
        category=HoldingCategory.GRID,
        description=(
            "Grid peak shaving battery voltage threshold, time period 2.  "
            "Located 2026-06-12 via (219,1) cloud reads on an 18kPV and a "
            "FlexBOSS21; decivolt raw encoding proven by raw-vs-named "
            "cross-check (raw 520 -> '52' V).  Mapped in REGISTER_TO_PARAM_KEYS "
            "(eg4_web_monitor#328); scaled to volts via LOCAL_PARAM_SCALE_DIV10 "
            "— see grid_peak_shaving_volt."
        ),
    ),
    HoldingRegisterDefinition(
        address=232,
        canonical_name="grid_peak_shaving_power_2",
        api_param_key="_12K_HOLD_GRID_PEAK_SHAVING_POWER_2",  # verified at 232
        ha_entity_key="grid_peak_shaving_power_2",
        unit="kW",
        min_value=0,
        max_value=25.5,
        category=HoldingCategory.GRID,
        description=(
            "Grid peak shaving power limit, time period 2.  Located "
            "2026-06-12 via (232,1) cloud reads on an 18kPV and a FlexBOSS21 "
            "(this single-register read naming PS2 also disproves the old "
            "'PS1 is 32-bit across 231-232' claim).  Raw encoding deci-kW like "
            "grid_peak_shaving_power (VERIFIED — see that row's pylxpweb#158 + "
            "2026-07-04 evidence; same family/firmware widget).  Mapped in "
            "REGISTER_TO_PARAM_KEYS (eg4_web_monitor#328); scaled to the cloud "
            "kW string via LOCAL_PARAM_SCALE_DIV10."
        ),
    ),
    # =========================================================================
    # EXTENDED FUNCTION ENABLE 4 (reg 179) — 16-bit bitfield
    # =========================================================================
    HoldingRegisterDefinition(
        address=179,
        bit_position=0,
        canonical_name="ac_ct_direction",
        api_param_key="FUNC_AC_CT_DIRECTION",
        category=HoldingCategory.FUNCTION,
        description="AC CT direction (0=Normal, 1=Reversed).",
    ),
    HoldingRegisterDefinition(
        address=179,
        bit_position=1,
        canonical_name="pv_ct_direction",
        api_param_key="FUNC_PV_CT_DIRECTION",
        category=HoldingCategory.FUNCTION,
        description="PV CT direction (0=Normal, 1=Reversed).",
    ),
    HoldingRegisterDefinition(
        address=179,
        bit_position=2,
        canonical_name="afci_alarm_clear",
        api_param_key="FUNC_AFCI_ALARM_CLR",
        category=HoldingCategory.FUNCTION,
        description="AFCI alarm clear.",
    ),
    HoldingRegisterDefinition(
        address=179,
        bit_position=3,
        canonical_name="battery_wakeup_enable",
        api_param_key="FUNC_BAT_WAKEUP_EN",
        category=HoldingCategory.FUNCTION,
        description=(
            "Battery wakeup / PV sell first enable.  The cloud names this "
            "bit FUNC_PV_SELL_TO_GRID_EN ('Export PV Only', GH "
            "eg4_web_monitor#135) — pinned to bit 3 by 2026-06-12 live "
            "cloud toggles raw-verified on both a FlexBOSS21 and an 18kPV "
            "(raw 0x104c <-> 0x1044, single bit 3); the transport map "
            "(REGISTER_TO_PARAM_KEYS) carries the cloud name."
        ),
    ),
    HoldingRegisterDefinition(
        address=179,
        bit_position=4,
        canonical_name="volt_watt_enable",
        api_param_key="FUNC_VOLT_WATT_EN",
        category=HoldingCategory.FUNCTION,
        description="Volt-Watt response mode enable.",
    ),
    HoldingRegisterDefinition(
        address=179,
        bit_position=5,
        canonical_name="trip_time_unit",
        api_param_key="FUNC_TRIP_TIME_UNIT",
        category=HoldingCategory.FUNCTION,
        description="Trip time unit selection.",
    ),
    HoldingRegisterDefinition(
        address=179,
        bit_position=6,
        canonical_name="active_power_cmd_enable",
        api_param_key="FUNC_ACT_POWER_CMD_EN",
        category=HoldingCategory.FUNCTION,
        description="Active power command enable.",
    ),
    HoldingRegisterDefinition(
        address=179,
        bit_position=7,
        canonical_name="grid_peak_shaving_enable",
        api_param_key="FUNC_GRID_PEAK_SHAVING",
        category=HoldingCategory.FUNCTION,
        description="Grid peak shaving enable.",
    ),
    HoldingRegisterDefinition(
        address=179,
        bit_position=8,
        canonical_name="gen_peak_shaving_enable",
        api_param_key="FUNC_GEN_PEAK_SHAVING",
        category=HoldingCategory.FUNCTION,
        description="Generator peak shaving enable.",
    ),
    HoldingRegisterDefinition(
        address=179,
        bit_position=9,
        canonical_name="battery_charge_control",
        api_param_key="FUNC_BAT_CHARGE_CONTROL",
        ha_entity_key="battery_charge_control",
        category=HoldingCategory.FUNCTION,
        description="Battery charge control mode (0=SOC, 1=Voltage).",
    ),
    HoldingRegisterDefinition(
        address=179,
        bit_position=10,
        canonical_name="battery_discharge_control",
        api_param_key="FUNC_BAT_DISCHARGE_CONTROL",
        ha_entity_key="battery_discharge_control",
        category=HoldingCategory.FUNCTION,
        description="Battery discharge control mode (0=SOC, 1=Voltage).",
    ),
    HoldingRegisterDefinition(
        address=179,
        bit_position=11,
        canonical_name="ac_coupling_enable",
        api_param_key="FUNC_AC_COUPLING",
        ha_entity_key="ac_coupling",
        category=HoldingCategory.FUNCTION,
        description=(
            "AC coupling enable. The transport map carries the cloud name "
            "FUNC_AC_COUPLING_FUNCTION; register 179 bit 11 comes from the "
            "matching Luxpower/lxp_modbus layouts plus reporter use and "
            "named-read correlation, while the strict raw-to-named lockstep "
            "toggle remains outstanding in eg4_web_monitor#472."
        ),
    ),
    HoldingRegisterDefinition(
        address=179,
        bit_position=12,
        canonical_name="pv_arc_enable",
        api_param_key="FUNC_PV_ARC_EN",
        category=HoldingCategory.FUNCTION,
        description="PV arc detection enable.",
    ),
    HoldingRegisterDefinition(
        address=179,
        bit_position=13,
        canonical_name="smart_load_enable",
        api_param_key="FUNC_SMART_LOAD_EN",
        ha_entity_key="smart_load",
        category=HoldingCategory.FUNCTION,
        description="Smart load enable (0=Generator, 1=Smart Load).",
    ),
    HoldingRegisterDefinition(
        address=179,
        bit_position=14,
        canonical_name="rsd_disable",
        api_param_key="FUNC_RSD_DISABLE",
        category=HoldingCategory.FUNCTION,
        description="Rapid shutdown disable (0=RSD enabled, 1=RSD disabled).",
    ),
    HoldingRegisterDefinition(
        address=179,
        bit_position=15,
        canonical_name="ongrid_always_on",
        api_param_key="FUNC_ONGRID_ALWAYS_ON",
        category=HoldingCategory.FUNCTION,
        description="On-grid always on.",
    ),
    # =========================================================================
    # EXTENDED FUNCTION ENABLE 5 (reg 233) — partial bitfield
    # =========================================================================
    HoldingRegisterDefinition(
        address=233,
        bit_position=0,
        canonical_name="quick_charge_start_enable",
        api_param_key="FUNC_QUICK_CHG_START_EN",  # confirmed
        category=HoldingCategory.FUNCTION,
        description="Quick charge start enable.",
    ),
    HoldingRegisterDefinition(
        address=233,
        bit_position=1,
        canonical_name="battery_backup_enable",
        # Live-verified API param name (toggle test): the cloud/local API key
        # for reg 233 bit 1 is FUNC_BATTERY_BACKUP_CTRL, matching the transport
        # REGISTER_TO_PARAM_KEYS table (eg4-6ag2; the earlier
        # FUNC_BATT_BACKUP_EN placeholder was a guess).
        api_param_key="FUNC_BATTERY_BACKUP_CTRL",
        category=HoldingCategory.FUNCTION,
        description="Battery backup control (distinct from EPS enable, reg 21 bit 0).",
    ),
    HoldingRegisterDefinition(
        address=233,
        bit_position=2,
        canonical_name="maintenance_enable",
        api_param_key="FUNC_MAINTENANCE_EN",
        category=HoldingCategory.FUNCTION,
        description="Maintenance mode enable.",
    ),
    HoldingRegisterDefinition(
        address=233,
        bit_position=3,
        canonical_name="weekly_schedule_enable",
        api_param_key="FUNC_ENERTEK_WORKING_MODE",
        ha_entity_key="weekly_schedule",
        category=HoldingCategory.FUNCTION,
        description="7-day scheduling mode (0=daily regs 68-89, 1=weekly regs 500-723).",
    ),
    HoldingRegisterDefinition(
        address=233,
        bit_position=10,
        canonical_name="over_freq_fast_stop",
        api_param_key="FUNC_OVER_FREQ_FSTOP",
        category=HoldingCategory.FUNCTION,
        description="Over-frequency fast stop enable.",
    ),
    HoldingRegisterDefinition(
        address=233,
        bit_position=12,
        canonical_name="sporadic_charge_enable",
        api_param_key="FUNC_SPORADIC_CHARGE",
        ha_entity_key="sporadic_charge",
        category=HoldingCategory.FUNCTION,
        description="Sporadic charge enable.",
    ),
    # =========================================================================
    # QUICK CHARGE DURATION (reg 234) — minutes setpoint + live countdown
    # =========================================================================
    # Confirmed on an 18kPV (portal register dump) and an LXP-LB (eg4_web_monitor#251).
    # The name makes local quick charge and the detection of quick_charge_minute in
    # _probe_optional_features work.
    HoldingRegisterDefinition(
        address=234,
        canonical_name="quick_charge_minute",
        api_param_key="SNA_HOLD_QUICK_CHARGE_MINUTE",
        unit="min",
        min_value=0,
        max_value=1440,
        category=HoldingCategory.BATTERY,
        description=(
            "Quick charge duration in minutes. Writable setpoint that also "
            "reads as the live remaining-minutes countdown while a quick "
            "charge is active (firmware sets it to 60 on enable; raise it to "
            "extend the charge)."
        ),
    ),
)


# =============================================================================
# LOOKUP INDEXES (built once at import time)
# =============================================================================

# canonical_name → HoldingRegisterDefinition
BY_NAME: dict[str, HoldingRegisterDefinition] = {
    r.canonical_name: r for r in INVERTER_HOLDING_REGISTERS
}

# address → tuple of HoldingRegisterDefinitions (multiple for bitfield registers)
BY_ADDRESS: dict[int, tuple[HoldingRegisterDefinition, ...]] = {}
for _reg in INVERTER_HOLDING_REGISTERS:
    BY_ADDRESS.setdefault(_reg.address, ())
    BY_ADDRESS[_reg.address] = (*BY_ADDRESS[_reg.address], _reg)

# api_param_key → HoldingRegisterDefinition
BY_API_KEY: dict[str, HoldingRegisterDefinition] = {
    r.api_param_key: r for r in INVERTER_HOLDING_REGISTERS
}

# ha_entity_key → HoldingRegisterDefinition (only entries with HA mapping)
BY_ENTITY_KEY: dict[str, HoldingRegisterDefinition] = {
    r.ha_entity_key: r for r in INVERTER_HOLDING_REGISTERS if r.ha_entity_key is not None
}

# Category → tuple of HoldingRegisterDefinitions
BY_CATEGORY: dict[HoldingCategory, tuple[HoldingRegisterDefinition, ...]] = {}
for _reg in INVERTER_HOLDING_REGISTERS:
    BY_CATEGORY.setdefault(_reg.category, ())
    BY_CATEGORY[_reg.category] = (*BY_CATEGORY[_reg.category], _reg)


# =============================================================================
# HELPER FUNCTIONS
# =============================================================================


def registers_for_model(family: str) -> tuple[HoldingRegisterDefinition, ...]:
    """Return only registers supported by the given InverterFamily value."""
    return tuple(r for r in INVERTER_HOLDING_REGISTERS if family in r.models)


def value_registers() -> tuple[HoldingRegisterDefinition, ...]:
    """Return only value registers (non-bitfield entries)."""
    return tuple(r for r in INVERTER_HOLDING_REGISTERS if r.bit_position is None)


def bitfield_registers() -> tuple[HoldingRegisterDefinition, ...]:
    """Return bit-field entries (boolean bits and compound fields)."""
    return tuple(r for r in INVERTER_HOLDING_REGISTERS if r.bit_position is not None)


def bitfield_entries_for_address(address: int) -> tuple[HoldingRegisterDefinition, ...]:
    """Return all bitfield entries for a specific register address."""
    return tuple(r for r in BY_ADDRESS.get(address, ()) if r.bit_position is not None)


def entity_keys_for_model(family: str) -> frozenset[str]:
    """Return the set of HA entity keys available for the given model family."""
    return frozenset(
        r.ha_entity_key
        for r in INVERTER_HOLDING_REGISTERS
        if r.ha_entity_key is not None and family in r.models
    )
