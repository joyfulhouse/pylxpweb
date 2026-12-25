"""Transport-agnostic data models.

This module provides data classes that represent inverter data
in a transport-agnostic way. Both HTTP and Modbus transports
produce these same data structures with scaling already applied.

All values are in standard units:
- Voltage: Volts (V)
- Current: Amperes (A)
- Power: Watts (W)
- Energy: Watt-hours (Wh) or Kilowatt-hours (kWh) as noted
- Temperature: Celsius (°C)
- Frequency: Hertz (Hz)
- Percentage: 0-100 (%)

Data classes include validation in __post_init__ to clamp percentage
values (SOC, SOH) to valid 0-100 range and log warnings for out-of-range values.
"""

from __future__ import annotations

import logging
import warnings
from copy import copy
from dataclasses import dataclass, field, fields
from datetime import datetime
from functools import cache
from typing import TYPE_CHECKING, Any

from pylxpweb.provenance import EnergyProvenance
from pylxpweb.transports._canonical_reader import (
    clamp_percentage as _clamp_percentage,
)
from pylxpweb.transports._canonical_reader import (
    read_raw,
    read_scaled,
    unpack_parallel_config,
)
from pylxpweb.transports._canonical_reader import (
    sum_optional as _sum_optional,
)
from pylxpweb.transports._field_mappings import (
    BATTERY_FIELD,
    ENERGY_CATEGORIES,
    ENERGY_FIELD,
    GRIDBOSS_FIELD,
    RUNTIME_CATEGORIES,
    RUNTIME_FIELD,
)
from pylxpweb.validation import MAX_LIFETIME_KWH

if TYPE_CHECKING:
    from pylxpweb.models import EnergyInfo, InverterRuntime, MidboxData

_LOGGER = logging.getLogger(__name__)

# Keep the provenance mapping identical to the numeric HTTP conversion.
HTTP_ENERGY_FIELDS: dict[str, str] = {
    "pv_energy_today": "todayYielding",
    "charge_energy_today": "todayCharging",
    "discharge_energy_today": "todayDischarging",
    "grid_import_today": "todayImport",
    "grid_export_today": "todayExport",
    "load_energy_today": "todayUsage",
    "pv_energy_total": "totalYielding",
    "charge_energy_total": "totalCharging",
    "discharge_energy_total": "totalDischarging",
    "grid_import_total": "totalImport",
    "grid_export_total": "totalExport",
    "load_energy_total": "totalUsage",
}

MID_ENERGY_FIELDS: dict[str, str] = {
    f"{transport}_energy_{period}_{leg.lower()}": f"e{http}{period.title()}{leg}"
    for transport, http in (
        ("load", "Load"),
        ("ups", "Ups"),
        ("to_grid", "ToGrid"),
        ("to_user", "ToUser"),
        *((f"ac_couple_{port}", f"ACcouple{port}") for port in range(1, 5)),
        *((f"smart_load_{port}", f"SmartLoad{port}") for port in range(1, 5)),
    )
    for period in ("today", "total")
    for leg in ("L1", "L2")
}

# Absolute ceiling for any single lifetime energy counter (kWh).  Values above
# this indicate 32-bit register corruption (e.g. a high-word bit flip).  A
# 21 kW inverter running continuously for 50 years accumulates ~9.2 GWh total,
# so 1 GWh per individual counter is unreachable in any realistic service life.
# Aliases validation.MAX_LIFETIME_KWH so the monotonicity self-heal ceiling
# and this canary agree on what "absurd" means.
_MAX_LIFETIME_ENERGY_KWH = MAX_LIFETIME_KWH

# Battery temperature "no reading" sentinel (input reg 67, unscaled °C).  An
# inverter without a local battery temperature sensor (e.g. a shared-battery
# secondary, reg 96 = 0) reports 0x7F (127) as an int8 placeholder rather than a
# real reading.  Normalized to None on construction so the sensor reads unknown
# and the value never trips the runtime temperature canary and rejects the whole
# payload (eg4_web_monitor#348).  Only the EXACT sentinel is treated this way —
# any other out-of-range temperature is left intact so is_corrupt() still
# catches genuine register corruption (e.g. a 0xFFFF frame shift).
BATTERY_TEMPERATURE_SENTINEL_C = 127.0

# Fields on InverterRuntimeData that store raw int values (no ÷10/÷100 scaling).
# Used by from_modbus_registers() to decide between read_raw() and read_scaled().
_RUNTIME_INT_FIELDS: frozenset[str] = frozenset(
    {
        "device_status",
        "eps_apparent_power",
        "bms_cycle_count",
        "battery_parallel_num",
        "inverter_on_time",
        "ac_input_type",
        # EPS per-leg power (regs 129-132)
        "eps_l1_power",
        "eps_l2_power",
        "eps_l1_apparent_power",
        "eps_l2_apparent_power",
        # Split-phase per-leg grid power (regs 197-204)
        "inverter_power_l1",
        "inverter_power_l2",
        "rectifier_power_l1",
        "rectifier_power_l2",
        "grid_export_power_l1",
        "grid_export_power_l2",
        "grid_import_power_l1",
        "grid_import_power_l2",
    }
)


def _merge_status_code(inverter_code: int | None, bms_code: int | None) -> int | None:
    """Merge an inverter fault/warning code with its BMS fallback.

    The inverter code (regs 60-63) and the BMS fallback (regs 99-100) are read
    from different input-register groups — ``status_energy`` (32-63, always
    read) and ``bms_data`` (80-112, the one group allowed to fail non-fatally).
    A transient bms_data-group drop therefore leaves ``bms_code`` None while the
    inverter code still reads a healthy 0.

    Prefer an active (non-zero) code from either source, inverter first.  When
    neither is active, return 0 if *either* register was actually read (a
    known-healthy 0) and None only when *both* are absent (genuinely unread), so
    a dropped BMS read never turns a known-healthy 0 into None — which blanked
    the Home Assistant Fault Code sensor to "unknown" even though the inverter
    reported no fault (eg4_web_monitor#261).
    """
    if inverter_code:
        return inverter_code
    if bms_code:
        return bms_code
    if inverter_code is not None or bms_code is not None:
        return 0
    return None


# Input registers 80-112: the ``bms_data`` group, the one input-register group
# whose read is allowed to fail non-fatally (#261, #441).
_BMS_INPUT_ADDRESSES = range(80, 113)

# Runtime fields decoded from packed registers inside 80-112 (no RUNTIME_FIELD
# entry of their own).  The fault/warning BMS halves are merged separately.
_BMS_PACKED_RUNTIME_FIELDS: dict[str, tuple[str, ...]] = {
    "battery_status_inv": ("bms_allow_charge", "bms_allow_discharge", "bms_force_charge"),
}
_BMS_MERGED_STATUS_REGISTERS = frozenset({"bms_fault_code", "bms_warning_code"})


@cache
def _bms_runtime_field_names() -> tuple[str, ...]:
    """Runtime fields sourced only from input registers 80-112 (any family)."""
    from pylxpweb.registers.inverter_input import INVERTER_INPUT_REGISTERS

    names: list[str] = []
    for reg in INVERTER_INPUT_REGISTERS:
        if reg.address not in _BMS_INPUT_ADDRESSES:
            continue
        if reg.category.value not in RUNTIME_CATEGORIES:
            continue
        if reg.canonical_name in _BMS_MERGED_STATUS_REGISTERS:
            continue
        mapped = RUNTIME_FIELD.get(reg.canonical_name)
        # Registers with no runtime field (RUNTIME_FIELD maps them to None) are
        # skipped unless from_modbus_registers decodes them specially.
        targets = (mapped,) if mapped else _BMS_PACKED_RUNTIME_FIELDS.get(reg.canonical_name, ())
        names.extend(name for name in targets if name not in names)
    return tuple(names)


@dataclass
class InverterRuntimeData:
    """Real-time inverter operating data.

    All values are already scaled to proper units.
    This is the transport-agnostic representation of runtime data.

    Field values:
        - None: Data unavailable (Modbus read failed, register not present)
        - Numeric value: Actual measured/calculated value

    Returning None for unavailable data allows Home Assistant to show
    "unavailable" state rather than recording false zero values in history.
    See: eg4_web_monitor issue #91

    Validation:
        - battery_soc and battery_soh are clamped to 0-100 range when not None
    """

    # Timestamp
    timestamp: datetime = field(default_factory=datetime.now)

    # PV Input
    pv1_voltage: float | None = None  # V
    pv1_current: float | None = None  # A
    pv1_power: float | None = None  # W
    pv2_voltage: float | None = None  # V
    pv2_current: float | None = None  # A
    pv2_power: float | None = None  # W
    pv3_voltage: float | None = None  # V
    pv3_current: float | None = None  # A
    pv3_power: float | None = None  # W
    pv4_voltage: float | None = None  # V (V23 extended)
    pv4_current: float | None = None  # A (V23 extended, derived)
    pv4_power: float | None = None  # W (V23 extended)
    pv5_voltage: float | None = None  # V (V23 extended)
    pv5_current: float | None = None  # A (V23 extended, derived)
    pv5_power: float | None = None  # W (V23 extended)
    pv6_voltage: float | None = None  # V (V23 extended)
    pv6_current: float | None = None  # A (V23 extended, derived)
    pv6_power: float | None = None  # W (V23 extended)
    pv_total_power: float | None = None  # W

    # Battery
    battery_voltage: float | None = None  # V
    battery_current: float | None = None  # A
    battery_soc: int | None = None  # %
    battery_soh: int | None = None  # %
    battery_charge_power: float | None = None  # W
    battery_discharge_power: float | None = None  # W
    battery_temperature: float | None = None  # °C

    # Grid (AC Input)
    grid_voltage_r: float | None = None  # V (Phase R/L1)
    grid_voltage_s: float | None = None  # V (Phase S/L2)
    grid_voltage_t: float | None = None  # V (Phase T/L3)
    grid_l1_voltage: float | None = None  # V (Split-phase L1, ~120V)
    grid_l2_voltage: float | None = None  # V (Split-phase L2, ~120V)
    grid_current_r: float | None = None  # A
    grid_current_s: float | None = None  # A
    grid_current_t: float | None = None  # A
    grid_frequency: float | None = None  # Hz
    # Reg 17 (Prec) — AC-charging RECTIFIER power (grid-to-battery), NOT net
    # grid flow.  Renamed from the misleading ``grid_power`` (eg4-9wf); compute
    # net grid power as ``power_from_grid - power_to_grid``.
    rectifier_power: float | None = None  # W (reg 17 Prec)
    power_to_grid: float | None = None  # W (export)
    power_from_grid: float | None = None  # W (import)

    # Inverter Output
    inverter_power: float | None = None  # W
    inverter_current_r: float | None = None  # A
    inverter_current_s: float | None = None  # A
    inverter_current_t: float | None = None  # A
    power_factor: float | None = None  # 0.0-1.0

    # EPS/Off-Grid Output
    eps_voltage_r: float | None = None  # V
    eps_voltage_s: float | None = None  # V
    eps_voltage_t: float | None = None  # V
    eps_l1_voltage: float | None = None  # V (Split-phase L1, ~120V)
    eps_l2_voltage: float | None = None  # V (Split-phase L2, ~120V)
    eps_frequency: float | None = None  # Hz
    eps_power: float | None = None  # W
    eps_apparent_power: int | None = None  # VA
    # EPS per-leg power (split-phase, regs 129-132)
    eps_l1_power: int | None = None  # W
    eps_l2_power: int | None = None  # W
    eps_l1_apparent_power: int | None = None  # VA
    eps_l2_apparent_power: int | None = None  # VA

    # Load
    load_power: float | None = None  # W
    output_power: float | None = None  # W (Total output, split-phase systems)

    # Internal
    bus_voltage_1: float | None = None  # V
    bus_voltage_2: float | None = None  # V

    # Temperatures
    internal_temperature: float | None = None  # °C
    radiator_temperature_1: float | None = None  # °C
    radiator_temperature_2: float | None = None  # °C

    # Status
    device_status: int | None = None  # Status code
    fault_code: int | None = None  # Fault code
    warning_code: int | None = None  # Warning code

    # -------------------------------------------------------------------------
    # Extended Sensors - Inverter RMS Current & Power (3-phase R/S/T)
    # -------------------------------------------------------------------------
    inverter_rms_current_r: float | None = None  # A (Inverter RMS current R-phase)
    inverter_rms_current_s: float | None = None  # A (Inverter RMS current S-phase)
    inverter_rms_current_t: float | None = None  # A (Inverter RMS current T-phase)
    inverter_apparent_power: float | None = None  # VA (Inverter apparent power)

    # -------------------------------------------------------------------------
    # Generator Input (if connected)
    # -------------------------------------------------------------------------
    generator_voltage: float | None = None  # V
    generator_frequency: float | None = None  # Hz
    generator_power: float | None = None  # W
    ac_couple_power: float | None = None  # W — register 153

    # -------------------------------------------------------------------------
    # US Split-Phase Per-Leg Power (regs 195-204)
    # -------------------------------------------------------------------------
    generator_l1_voltage: float | None = None  # V
    generator_l2_voltage: float | None = None  # V
    inverter_power_l1: int | None = None  # W
    inverter_power_l2: int | None = None  # W
    rectifier_power_l1: int | None = None  # W
    rectifier_power_l2: int | None = None  # W
    grid_export_power_l1: int | None = None  # W
    grid_export_power_l2: int | None = None  # W
    grid_import_power_l1: int | None = None  # W
    grid_import_power_l2: int | None = None  # W

    # -------------------------------------------------------------------------
    # BMS Limits and Cell Data
    # -------------------------------------------------------------------------
    bms_charge_current_limit: float | None = None  # A (Max charge current from BMS)
    bms_discharge_current_limit: float | None = None  # A (Max discharge current from BMS)
    bms_charge_voltage_ref: float | None = None  # V (BMS charge voltage reference)
    bms_discharge_cutoff: float | None = None  # V (BMS discharge cutoff voltage)
    bms_max_cell_voltage: float | None = None  # V (Highest cell voltage)
    bms_min_cell_voltage: float | None = None  # V (Lowest cell voltage)
    bms_max_cell_temperature: float | None = None  # °C (Highest cell temp)
    bms_min_cell_temperature: float | None = None  # °C (Lowest cell temp)
    bms_cycle_count: int | None = None  # Charge/discharge cycle count
    battery_parallel_num: int | None = None  # Number of parallel battery units
    battery_capacity_ah: float | None = None  # Ah (Battery capacity)

    # BMS permission/request flags (reg 95 bitmap, issue #232).  Decoded from
    # input register 95 in from_modbus_registers(); None for cloud-built
    # instances (the cloud path reads RuntimeInfo.bmsCharge/... directly).
    bms_allow_charge: bool | None = None  # reg 95 bit 0x01 (cloud bmsCharge)
    bms_allow_discharge: bool | None = None  # reg 95 bit 0x02 (cloud bmsDischarge)
    bms_force_charge: bool | None = None  # reg 95 bit 0x20 (cloud bmsForceCharge)

    # -------------------------------------------------------------------------
    # Additional Temperatures
    # -------------------------------------------------------------------------
    temperature_t1: float | None = None  # °C
    temperature_t2: float | None = None  # °C
    temperature_t3: float | None = None  # °C
    temperature_t4: float | None = None  # °C
    temperature_t5: float | None = None  # °C

    # -------------------------------------------------------------------------
    # Inverter Operational
    # -------------------------------------------------------------------------
    inverter_on_time: int | None = None  # hours (total on time)
    ac_input_type: int | None = None  # AC input type code

    # -------------------------------------------------------------------------
    # Parallel Configuration (decoded from register 113)
    # -------------------------------------------------------------------------
    parallel_master_slave: int | None = None  # 0=no parallel, 1=master, 2=slave, 3=3-phase master
    parallel_phase: int | None = None  # 0=R, 1=S, 2=T
    parallel_number: int | None = None  # unit ID in parallel system (0-255)

    _single_phase_eps: bool = field(default=False, init=False, repr=False)

    def with_single_phase_eps(self) -> InverterRuntimeData:
        """Keep only EPS R voltage on the #760 layout, before validation."""
        # replace() re-runs __post_init__ and loses raw SOC/SOH canaries.
        frame = copy(self)
        frame._single_phase_eps = True
        frame.eps_voltage_s = frame.eps_voltage_t = None
        frame.eps_l1_voltage = frame.eps_l2_voltage = None
        frame.eps_l1_power = frame.eps_l2_power = None
        frame.eps_l1_apparent_power = frame.eps_l2_apparent_power = None
        return frame

    # Pre-clamp raw values for corruption detection (populated by __post_init__)
    _raw_soc: int | None = field(default=None, repr=False)
    _raw_soh: int | None = field(default=None, repr=False)

    # BMS passthrough bookkeeping (#441), populated by from_modbus_registers:
    # whether input registers 80-112 were absent from the frame, and the raw
    # inverter/BMS halves of fault_code / warning_code before merging.
    _bms_data_missing: bool = field(default=False, init=False, repr=False, compare=False)
    _inverter_fault_code: int | None = field(default=None, init=False, repr=False, compare=False)
    _inverter_warning_code: int | None = field(default=None, init=False, repr=False, compare=False)
    _bms_fault_code: int | None = field(default=None, init=False, repr=False, compare=False)
    _bms_warning_code: int | None = field(default=None, init=False, repr=False, compare=False)

    @property
    def bms_data_missing(self) -> bool:
        """True when this Modbus frame was built without input registers 80-112.

        The ``bms_data`` group read is non-fatal, so a combined local read can
        return a runtime whose BMS-derived fields (``battery_current``,
        ``temperature_t1``..``t5``, BMS limits, the BMS half of
        ``fault_code`` / ``warning_code``) are unread rather than measured.
        """
        return self._bms_data_missing

    def with_bms_fields_from(self, previous: InverterRuntimeData) -> InverterRuntimeData:
        """Return a copy that takes its 80-112-derived fields from ``previous``.

        Used when this frame's ``bms_data`` read dropped (#441): every field
        sourced from input registers 80-112 is copied from ``previous`` (the
        last accepted runtime), and ``fault_code`` / ``warning_code`` are
        re-merged from *this* frame's inverter code with ``previous``'s raw
        BMS code, so a cleared inverter fault is never resurrected.  Fields
        ``previous`` never read stay None.  All other fields keep this frame's
        values.
        """
        # copy(), not replace(): replace() re-runs __post_init__ and loses the
        # raw SOC/SOH canaries (see with_single_phase_eps).
        frame = copy(self)
        for name in _bms_runtime_field_names():
            setattr(frame, name, getattr(previous, name))
        frame._bms_fault_code = previous._bms_fault_code
        frame._bms_warning_code = previous._bms_warning_code
        frame.fault_code = _merge_status_code(frame._inverter_fault_code, frame._bms_fault_code)
        frame.warning_code = _merge_status_code(
            frame._inverter_warning_code, frame._bms_warning_code
        )
        return frame

    def __post_init__(self) -> None:
        """Validate and clamp percentage values (if not None)."""
        self._raw_soc = self.battery_soc
        self._raw_soh = self.battery_soh
        self.battery_soc = _clamp_percentage(self.battery_soc, "battery_soc")
        self.battery_soh = _clamp_percentage(self.battery_soh, "battery_soh")
        # Normalize the battery-temperature "no reading" sentinel for every
        # construction path (Modbus, cloud, direct) — see the constant above.
        if self.battery_temperature == BATTERY_TEMPERATURE_SENTINEL_C:
            self.battery_temperature = None

    @property
    def grid_power(self) -> float | None:
        """Deprecated read-only alias for :attr:`rectifier_power`.

        Register 17 (Prec) is the AC-charging rectifier power, not net grid
        flow, so the field was renamed (eg4-9wf).  Compute net grid power as
        ``power_from_grid - power_to_grid`` (positive = import).
        """
        warnings.warn(
            "InverterRuntimeData.grid_power is deprecated; use rectifier_power "
            "(reg 17 Prec is rectifier power, not net grid flow)",
            DeprecationWarning,
            stacklevel=2,
        )
        return self.rectifier_power

    def is_corrupt(self, max_power_watts: float = 0.0) -> bool:
        """Check if runtime data contains physically impossible values.

        Returns True if any canary field indicates corrupted register data.
        Canaries are deliberately conservative to avoid false positives:
        - SoC/SoH > 100 (pre-clamp raw value)
        - Grid frequency > 0 but outside 30-90 Hz (0 is valid in off-grid/EPS mode)
        - Power fields exceeding max_power_watts (when > 0, i.e. rated power known)

        Args:
            max_power_watts: Maximum plausible power in watts, computed as
                ``rated_power_kw * 2000`` (2x margin).  When 0, power checks
                are skipped (rated power not yet known).
        """
        if self._raw_soc is not None and self._raw_soc > 100:
            _LOGGER.warning("Canary: raw_soc=%d > 100", self._raw_soc)
            return True
        if self._raw_soh is not None and self._raw_soh > 100:
            _LOGGER.warning("Canary: raw_soh=%d > 100", self._raw_soh)
            return True
        # Allow frequency=0 (off-grid/EPS mode) and None (not read yet).
        # Wide 30-90 Hz band: corrupt reads produce wildly wrong values (e.g.
        # 6553 Hz from 0xFFFF), not borderline deviations.
        if (
            self.grid_frequency is not None
            and self.grid_frequency > 0
            and (self.grid_frequency < 30 or self.grid_frequency > 90)
        ):
            _LOGGER.warning("Canary: grid_frequency=%.1f outside 30-90", self.grid_frequency)
            return True
        # Power bounds: only checked when rated power is known (max_power_watts > 0).
        # Corrupt 16-bit reads produce 0xFFFF = 65535W, which exceeds 2x rated
        # for all EG4 models (6-21 kW → 12000-42000W threshold).
        if max_power_watts > 0:
            for label, val in (
                ("pv_total_power", self.pv_total_power),
                ("battery_charge_power", self.battery_charge_power),
                ("battery_discharge_power", self.battery_discharge_power),
                ("inverter_power", self.inverter_power),
                ("eps_power", self.eps_power),
            ):
                if val is not None and abs(val) > max_power_watts:
                    _LOGGER.warning(
                        "Canary: %s=%.0f exceeds max %.0fW",
                        label,
                        val,
                        max_power_watts,
                    )
                    return True
        # PV voltage: 0-600V generous range.  Corrupt 0xFFFF/10 = 6553.5V.
        for label, v in (
            ("pv1_voltage", self.pv1_voltage),
            ("pv2_voltage", self.pv2_voltage),
            ("pv3_voltage", self.pv3_voltage),
            ("pv4_voltage", self.pv4_voltage),
            ("pv5_voltage", self.pv5_voltage),
            ("pv6_voltage", self.pv6_voltage),
        ):
            if v is not None and v > 600:
                _LOGGER.warning("Canary: %s=%.1f > 600V", label, v)
                return True
        # AC/EPS voltage — L1/L2 only (0-300V).  R/S/T registers contain
        # garbage on US split-phase inverters (_features.py:174) and cannot
        # be validated without phase awareness.
        for label, v in (
            ("grid_l1_voltage", self.grid_l1_voltage),
            ("grid_l2_voltage", self.grid_l2_voltage),
            ("eps_voltage_r", self.eps_voltage_r if self._single_phase_eps else None),
            ("eps_l1_voltage", self.eps_l1_voltage),
            ("eps_l2_voltage", self.eps_l2_voltage),
        ):
            if v is not None and v > 300:
                _LOGGER.warning("Canary: %s=%.1f > 300V", label, v)
                return True
        # Temperatures: -40 to 100°C covers all operating conditions.  The
        # battery-temperature "no reading" sentinel (127 °C) is already None by
        # this point (normalized in __post_init__, eg4_web_monitor#348), so it
        # never trips this check — but a genuinely corrupt out-of-range read on
        # any of the temperature registers below still rejects the frame.
        for label, t in (
            ("internal_temperature", self.internal_temperature),
            ("radiator_temperature_1", self.radiator_temperature_1),
            ("radiator_temperature_2", self.radiator_temperature_2),
            ("battery_temperature", self.battery_temperature),
            ("bms_max_cell_temperature", self.bms_max_cell_temperature),
            ("bms_min_cell_temperature", self.bms_min_cell_temperature),
        ):
            if t is not None and (t < -40 or t > 100):
                _LOGGER.warning("Canary: %s=%.1f outside -40..100C", label, t)
                return True
        # PV current: 0-100A per string (most panels <= 50A).
        # abs() catches signed corruption (e.g. -655.35A from 0xFFFF).
        for label, i in (
            ("pv1_current", self.pv1_current),
            ("pv2_current", self.pv2_current),
            ("pv3_current", self.pv3_current),
        ):
            if i is not None and abs(i) > 100:
                _LOGGER.warning("Canary: %s=%.1f > 100A", label, i)
                return True
        return False

    @property
    def fault_messages(self) -> list[str]:
        """Active inverter fault descriptions decoded from bitfield."""
        from pylxpweb.constants.fault_codes import INVERTER_FAULT_CODES, decode_fault_bits

        if self.fault_code is None or self.fault_code == 0:
            return []
        return decode_fault_bits(self.fault_code, INVERTER_FAULT_CODES)

    @property
    def warning_messages(self) -> list[str]:
        """Active inverter warning descriptions decoded from bitfield."""
        from pylxpweb.constants.fault_codes import INVERTER_WARNING_CODES, decode_fault_bits

        if self.warning_code is None or self.warning_code == 0:
            return []
        return decode_fault_bits(self.warning_code, INVERTER_WARNING_CODES)

    @classmethod
    def from_http_response(cls, runtime: InverterRuntime) -> InverterRuntimeData:
        """Create from HTTP API InverterRuntime response.

        Args:
            runtime: Pydantic model from HTTP API

        Returns:
            Transport-agnostic runtime data with scaling applied
        """
        # Import scaling functions
        from pylxpweb.constants.scaling import derive_pv_current, scale_runtime_value

        def _opt_voltage(field: str, raw: int | None) -> float | None:
            """Scale an optional cloud PV voltage, preserving None when absent."""
            return scale_runtime_value(field, raw) if raw is not None else None

        def _opt_power(raw: int | None) -> float | None:
            """Cast an optional cloud PV power (W, no scaling), preserving None."""
            return float(raw) if raw is not None else None

        runtime_data = cls(
            timestamp=datetime.now(),
            # PV - API returns values needing /10 scaling
            pv1_voltage=scale_runtime_value("vpv1", runtime.vpv1),
            pv1_power=float(runtime.ppv1 or 0),
            pv2_voltage=scale_runtime_value("vpv2", runtime.vpv2),
            pv2_power=float(runtime.ppv2 or 0),
            # vpv3/ppv3 are Optional (absent on 2-string models, or omitted for an
            # offline device) — preserve None like pv4-6 rather than a fake 0.
            pv3_voltage=_opt_voltage("vpv3", runtime.vpv3),
            pv3_power=_opt_power(runtime.ppv3),
            # PV4-6 (V23 extended, >3-string models).  Same SCALE_10 voltage /
            # SCALE_NONE power handling as pv1-3, but preserve None when the
            # cloud omits the field so a 3-string inverter's output (pv4-6 =
            # None) is unchanged.  pv_total_power below comes from the cloud's
            # own ``ppv`` aggregate, which already includes every PV string.
            pv4_voltage=_opt_voltage("vpv4", runtime.vpv4),
            pv4_power=_opt_power(runtime.ppv4),
            pv5_voltage=_opt_voltage("vpv5", runtime.vpv5),
            pv5_power=_opt_power(runtime.ppv5),
            pv6_voltage=_opt_voltage("vpv6", runtime.vpv6),
            pv6_power=_opt_power(runtime.ppv6),
            pv_total_power=_opt_power(runtime.ppv),
            # Battery — the cloud omits these for an offline device
            # (eg4_web_monitor#256); preserve None rather than collapsing to a
            # fake 0 reading (an offline inverter is "unknown", not "0%/0W").
            battery_voltage=_opt_voltage("vBat", runtime.vBat),
            battery_soc=runtime.soc,
            battery_charge_power=_opt_power(runtime.pCharge),
            battery_discharge_power=_opt_power(runtime.pDisCharge),
            # Preserve None for an offline device (see comment above); the 0x7F
            # sentinel is normalized to None in __post_init__ (eg4_web_monitor#348).
            battery_temperature=_opt_power(runtime.tBat),
            # Grid
            grid_voltage_r=scale_runtime_value("vacr", runtime.vacr),
            grid_voltage_s=scale_runtime_value("vacs", runtime.vacs),
            grid_voltage_t=scale_runtime_value("vact", runtime.vact),
            grid_frequency=scale_runtime_value("fac", runtime.fac),
            rectifier_power=_opt_power(runtime.prec),
            power_to_grid=float(runtime.pToGrid or 0),
            # Grid import is pToUser (reg 27 mirror) — the old prec assignment
            # here was the same reg-17 misnaming as grid_power (eg4-9wf); the
            # Modbus path has always fed power_from_grid from reg 27.
            power_from_grid=float(runtime.pToUser or 0),
            # Inverter
            inverter_power=_opt_power(runtime.pinv),
            # EPS
            eps_voltage_r=scale_runtime_value("vepsr", runtime.vepsr),
            eps_voltage_s=scale_runtime_value("vepss", runtime.vepss),
            eps_voltage_t=scale_runtime_value("vepst", runtime.vepst),
            eps_frequency=scale_runtime_value("feps", runtime.feps),
            eps_power=_opt_power(runtime.peps),
            eps_apparent_power=runtime.seps or 0,
            # Load
            load_power=float(runtime.pToUser or 0),
            # Reg-170 mirror (canonical output_power ↔ cloud pLoad170,
            # eg4-9e4).  Preserve None when the payload omits the field so
            # HTTP-sourced data matches a Modbus snapshot without reg 170.
            output_power=(float(runtime.pLoad170) if runtime.pLoad170 is not None else None),
            # Internal
            bus_voltage_1=scale_runtime_value("vBus1", runtime.vBus1),
            bus_voltage_2=scale_runtime_value("vBus2", runtime.vBus2),
            # Temperatures
            internal_temperature=float(runtime.tinner or 0),
            radiator_temperature_1=float(runtime.tradiator1 or 0),
            radiator_temperature_2=float(runtime.tradiator2 or 0),
            # Status — code 0 = "normal" on EG4, so an offline device (cloud
            # omits `status`) must stay None here, not collapse to a fake
            # "normal" reading (eg4_web_monitor#256).
            device_status=runtime.status,
            # Note: InverterRuntime doesn't have faultCode/warningCode fields
        )

        # Derive per-string PV current (I = P / V).  The cloud API exposes no
        # PV-current field, mirroring the Modbus path; derive it here so an
        # HTTP-sourced InverterRuntimeData carries the same pvN_current as a
        # Modbus-sourced one.
        for n in range(1, 7):
            setattr(
                runtime_data,
                f"pv{n}_current",
                derive_pv_current(
                    getattr(runtime_data, f"pv{n}_power"),
                    getattr(runtime_data, f"pv{n}_voltage"),
                ),
            )
        return runtime_data

    @classmethod
    def from_modbus_registers(
        cls,
        input_registers: dict[int, int],
        model_family: str = "EG4_HYBRID",
        *,
        split_phase: bool = False,
        pv_string_count: int = 3,
    ) -> InverterRuntimeData:
        """Create from Modbus input register values.

        Uses canonical register definitions from ``registers/inverter_input.py``
        to read and scale values.  The ``model_family`` parameter controls
        which registers are included (e.g. ``"EG4_HYBRID"`` vs ``"LXP"``).

        Args:
            input_registers: Dict mapping register address to raw value
            model_family: Inverter family string (``"EG4_HYBRID"``,
                ``"EG4_OFFGRID"``, or ``"LXP"``).
            split_phase: If True, compute combined power from per-leg values
                when the combined register reads 0 (split-phase firmware gap).
            pv_string_count: Number of PV (MPPT) strings the inverter MODEL
                exposes (0..n).  The V23-extended pv4-6 registers are only
                parsed when their index is ``<= pv_string_count``.  Defaults to
                3 (the residential norm), so a 3-string model never picks up
                pv4-6 even if those addresses happen to be present in
                ``input_registers``.

        Returns:
            Transport-agnostic runtime data with scaling applied
        """
        from pylxpweb.constants.registers import decode_bms_permissions
        from pylxpweb.registers.inverter_input import (
            BY_NAME,
            PV4_6_EXTENDED_NAMES,
            registers_for_model,
        )

        # Get registers applicable to this model, filtered to runtime categories
        model_regs = registers_for_model(model_family)
        runtime_regs = [r for r in model_regs if r.category.value in RUNTIME_CATEGORIES]

        # Build kwargs dict from canonical definitions
        kwargs: dict[str, Any] = {}
        # Track special values for post-processing
        inverter_fault_code: int | None = None
        bms_fault_code: int | None = None
        inverter_warning_code: int | None = None
        bms_warning_code: int | None = None

        for reg in runtime_regs:
            # V23-extended pv4-6: only parse when the MODEL exposes that string
            # index.  A 3-string model (pv_string_count=3) leaves pv4-6 None
            # even if regs 217-222 are present in the raw snapshot.
            if reg.canonical_name in PV4_6_EXTENDED_NAMES:
                # Runtime regs here are pv4_voltage/pv4_power/... -> index at [2]
                pv_index = int(reg.canonical_name[2])
                if pv_index > pv_string_count:
                    continue

            field_name = RUNTIME_FIELD.get(reg.canonical_name)
            if field_name is None:
                # Special handling: packed registers, fault/warning codes
                if reg.canonical_name == "soc_soh_packed":
                    raw = read_raw(input_registers, reg)
                    if raw is not None:
                        soc = raw & 0xFF
                        soh: int | None = (raw >> 8) & 0xFF
                        if soh == 0:
                            soh = None  # not reported; absent, not perfect health
                        kwargs["battery_soc"] = soc
                        kwargs["battery_soh"] = soh
                elif reg.canonical_name == "parallel_config":
                    ms, phase, number = unpack_parallel_config(input_registers, reg)
                    kwargs["parallel_master_slave"] = ms
                    kwargs["parallel_phase"] = phase
                    kwargs["parallel_number"] = number
                elif reg.canonical_name == "fault_code":
                    inverter_fault_code = read_raw(input_registers, reg)
                elif reg.canonical_name == "bms_fault_code":
                    bms_fault_code = read_raw(input_registers, reg)
                elif reg.canonical_name == "warning_code":
                    inverter_warning_code = read_raw(input_registers, reg)
                elif reg.canonical_name == "bms_warning_code":
                    bms_warning_code = read_raw(input_registers, reg)
                elif reg.canonical_name == "battery_status_inv":
                    # Reg 95 is a BMS permission/request bitmap (issue #232),
                    # NOT just the idle/standby/active enum.
                    raw = read_raw(input_registers, reg)
                    if raw is not None:
                        allow_charge, allow_discharge, force_charge = decode_bms_permissions(raw)
                        kwargs["bms_allow_charge"] = allow_charge
                        kwargs["bms_allow_discharge"] = allow_discharge
                        kwargs["bms_force_charge"] = force_charge
                continue

            if field_name in _RUNTIME_INT_FIELDS:
                kwargs[field_name] = read_raw(input_registers, reg)
            else:
                kwargs[field_name] = read_scaled(input_registers, reg)

        # Combine fault/warning codes (inverter + BMS).  Prefer an active
        # (non-zero) code; preserve a known-healthy 0 when only the BMS read
        # dropped instead of collapsing it to None (eg4_web_monitor#261).
        kwargs["fault_code"] = _merge_status_code(inverter_fault_code, bms_fault_code)
        kwargs["warning_code"] = _merge_status_code(inverter_warning_code, bms_warning_code)

        # Compute derived fields.  Sum all non-None pvN_power across pv1..pv6
        # so the total is count-agnostic: a 3-string inverter has pv4-6=None
        # (excluded by _sum_optional), so its total is unchanged; a >3-string
        # inverter includes the extra strings.
        kwargs["pv_total_power"] = _sum_optional(
            kwargs.get("pv1_power"),
            kwargs.get("pv2_power"),
            kwargs.get("pv3_power"),
            kwargs.get("pv4_power"),
            kwargs.get("pv5_power"),
            kwargs.get("pv6_power"),
        )

        # Derive per-string PV current (I = P / V).  The firmware exposes no
        # PV-current register (regs 72-74 read 0 while producing), so compute it
        # from the power/voltage already parsed above.  A string the model does
        # not have (pvN_power/voltage None) yields None and stays absent.
        from pylxpweb.constants.scaling import derive_pv_current

        for n in range(1, 7):
            kwargs[f"pv{n}_current"] = derive_pv_current(
                kwargs.get(f"pv{n}_power"), kwargs.get(f"pv{n}_voltage")
            )

        # load_power comes from power_to_user (reg 27), power_from_grid also
        # maps to the same register in the legacy code
        load_power_reg = BY_NAME.get("power_to_user")
        if load_power_reg is not None:
            load_val = read_scaled(input_registers, load_power_reg)
            kwargs.setdefault("load_power", load_val)
            kwargs.setdefault("power_from_grid", load_val)

        # Split-phase firmware gap: combined power registers (original
        # three-phase block, regs 0-79) may read 0 while per-leg registers
        # (extended block, regs 127+) have correct values.  Compute combined
        # from L1+L2 when the combined register is 0 on split-phase systems.
        if split_phase:
            eps_l1 = kwargs.get("eps_l1_power") or 0
            eps_l2 = kwargs.get("eps_l2_power") or 0
            if not kwargs.get("eps_power") and (eps_l1 or eps_l2):
                kwargs["eps_power"] = float(eps_l1 + eps_l2)

            eps_va_l1 = kwargs.get("eps_l1_apparent_power") or 0
            eps_va_l2 = kwargs.get("eps_l2_apparent_power") or 0
            if not kwargs.get("eps_apparent_power") and (eps_va_l1 or eps_va_l2):
                kwargs["eps_apparent_power"] = eps_va_l1 + eps_va_l2

        # The battery-temperature "no reading" sentinel (reg 67 = 0x7F) is
        # normalized to None in __post_init__, shared with every construction
        # path — no per-factory handling needed here (eg4_web_monitor#348).
        frame = cls(timestamp=datetime.now(), **kwargs)
        frame._bms_data_missing = any(
            address not in input_registers for address in _BMS_INPUT_ADDRESSES
        )
        frame._inverter_fault_code = inverter_fault_code
        frame._inverter_warning_code = inverter_warning_code
        frame._bms_fault_code = bms_fault_code
        frame._bms_warning_code = bms_warning_code
        return frame


@dataclass
class InverterEnergyData:
    """Energy production and consumption statistics.

    All values are already scaled to proper units.

    Field values:
        - None: Data unavailable (Modbus read failed, register not present)
        - Numeric value: Actual measured/calculated value

    See: eg4_web_monitor issue #91
    """

    # Timestamp
    timestamp: datetime = field(default_factory=datetime.now)

    # Missing entries mean unknown provenance; construction is not acquisition.
    provenance: dict[str, EnergyProvenance] = field(default_factory=dict, kw_only=True)

    from_cloud: bool = field(default=False, kw_only=True)

    # Daily energy (kWh)
    pv_energy_today: float | None = None
    pv1_energy_today: float | None = None
    pv2_energy_today: float | None = None
    pv3_energy_today: float | None = None
    # PV4-6 (V23 extended, >3-string models).  Populated only when the model's
    # pv_string_count >= N; a 3-string inverter leaves these None (excluded from
    # the pv_energy_today aggregate by _sum_optional).
    pv4_energy_today: float | None = None
    pv5_energy_today: float | None = None
    pv6_energy_today: float | None = None
    charge_energy_today: float | None = None
    discharge_energy_today: float | None = None
    grid_import_today: float | None = None
    grid_export_today: float | None = None
    load_energy_today: float | None = None
    eps_energy_today: float | None = None
    # AC-charge rectifier energy (Erec, reg 32) — energy drawn FROM the grid to
    # charge the battery.  A distinct quantity from load_energy (Eload, reg 171);
    # it previously masqueraded as load_energy via an alias (eg4-8oq).
    ac_charge_energy_today: float | None = None

    # Lifetime energy (kWh)
    pv_energy_total: float | None = None
    pv1_energy_total: float | None = None
    pv2_energy_total: float | None = None
    pv3_energy_total: float | None = None
    # PV4-6 lifetime (V23 extended); see pv4_energy_today note above.
    pv4_energy_total: float | None = None
    pv5_energy_total: float | None = None
    pv6_energy_total: float | None = None
    charge_energy_total: float | None = None
    discharge_energy_total: float | None = None
    grid_import_total: float | None = None
    grid_export_total: float | None = None
    load_energy_total: float | None = None
    eps_energy_total: float | None = None
    # AC-charge rectifier lifetime energy (Erec_all, regs 48-49, 32-bit); see
    # ac_charge_energy_today note above (eg4-8oq).
    ac_charge_energy_total: float | None = None

    # Inverter output energy
    inverter_energy_today: float | None = None
    inverter_energy_total: float | None = None

    # Generator energy (if connected)
    generator_energy_today: float | None = None  # kWh
    generator_energy_total: float | None = None  # kWh

    # EPS per-leg energy (split-phase, regs 133-138)
    eps_l1_energy_today: float | None = None  # kWh
    eps_l2_energy_today: float | None = None  # kWh
    eps_l1_energy_total: float | None = None  # kWh
    eps_l2_energy_total: float | None = None  # kWh

    def daily_energy_values(self) -> dict[str, float | None]:
        """Return all daily energy fields as a dict for bounds validation.

        Only includes ``*_today`` fields (not per-string or lifetime totals).
        Daily counters reset at midnight and can legitimately decrease.
        """
        return {
            "pv_energy_today": self.pv_energy_today,
            "charge_energy_today": self.charge_energy_today,
            "discharge_energy_today": self.discharge_energy_today,
            "grid_import_today": self.grid_import_today,
            "grid_export_today": self.grid_export_today,
            "load_energy_today": self.load_energy_today,
            "inverter_energy_today": self.inverter_energy_today,
            "eps_energy_today": self.eps_energy_today,
            "eps_l1_energy_today": self.eps_l1_energy_today,
            "eps_l2_energy_today": self.eps_l2_energy_today,
            "ac_charge_energy_today": self.ac_charge_energy_today,
        }

    def lifetime_energy_values(self) -> dict[str, float | None]:
        """Return all lifetime energy fields as a dict for monotonicity validation.

        Only includes ``*_total`` fields (not daily or per-string totals)
        that should never decrease between poll cycles.
        """
        return {
            "pv_energy_total": self.pv_energy_total,
            "charge_energy_total": self.charge_energy_total,
            "discharge_energy_total": self.discharge_energy_total,
            "grid_import_total": self.grid_import_total,
            "grid_export_total": self.grid_export_total,
            "load_energy_total": self.load_energy_total,
            "inverter_energy_total": self.inverter_energy_total,
            "eps_energy_total": self.eps_energy_total,
            "eps_l1_energy_total": self.eps_l1_energy_total,
            "eps_l2_energy_total": self.eps_l2_energy_total,
            "ac_charge_energy_total": self.ac_charge_energy_total,
        }

    def is_corrupt(self) -> bool:
        """Check if energy data contains physically impossible values.

        Applies an absolute ceiling to lifetime energy counters to catch
        32-bit register corruption (e.g. a high-word bit flip producing
        hundreds of MWh on first read before monotonicity has a baseline).

        The ceiling of 999,999 kWh (1 GWh) per counter is physically
        unreachable for a single residential or commercial inverter within
        any realistic service life.  A corrupted 32-bit high word produces
        values in the millions of kWh range and will be caught here.

        Note: This check does NOT catch subtle first-read deltas (e.g. a
        single high-word unit flip = ~6,553 kWh).  Those are handled by
        the monotonicity check on subsequent refreshes.  This method is
        gated by ``validate_data`` at the call site in ``base.py``.
        """
        for key, value in self.lifetime_energy_values().items():
            if value is not None and value > _MAX_LIFETIME_ENERGY_KWH:
                _LOGGER.debug(
                    "Energy counter %s value %.1f kWh exceeds absolute ceiling %.0f kWh",
                    key,
                    value,
                    _MAX_LIFETIME_ENERGY_KWH,
                )
                return True
        return False

    @classmethod
    def from_http_response(cls, energy: EnergyInfo) -> InverterEnergyData:
        """Create from HTTP API EnergyInfo response.

        Args:
            energy: Pydantic model from HTTP API

        Returns:
            Transport-agnostic energy data with scaling applied

        Note:
            EnergyInfo uses naming convention like todayYielding, todayCharging, etc.
            Values from API are in 0.1 kWh units, need /10 for kWh.
        """
        from pylxpweb.constants.scaling import scale_energy_value

        return cls(
            timestamp=datetime.now(),
            from_cloud=True,
            # Daily - API returns 0.1 kWh units, scale to kWh
            provenance={
                target: energy.provenance[source]
                for target, source in HTTP_ENERGY_FIELDS.items()
                if source in energy.provenance
            },
            pv_energy_today=scale_energy_value("todayYielding", energy.todayYielding),
            charge_energy_today=scale_energy_value("todayCharging", energy.todayCharging),
            discharge_energy_today=scale_energy_value("todayDischarging", energy.todayDischarging),
            grid_import_today=scale_energy_value("todayImport", energy.todayImport),
            grid_export_today=scale_energy_value("todayExport", energy.todayExport),
            load_energy_today=scale_energy_value("todayUsage", energy.todayUsage),
            # Lifetime - API returns 0.1 kWh units, scale to kWh
            pv_energy_total=scale_energy_value("totalYielding", energy.totalYielding),
            charge_energy_total=scale_energy_value("totalCharging", energy.totalCharging),
            discharge_energy_total=scale_energy_value("totalDischarging", energy.totalDischarging),
            grid_import_total=scale_energy_value("totalImport", energy.totalImport),
            grid_export_total=scale_energy_value("totalExport", energy.totalExport),
            load_energy_total=scale_energy_value("totalUsage", energy.totalUsage),
            # Note: EnergyInfo doesn't have per-PV-string or inverter/EPS energy
            # fields - those would require different API endpoints
        )

    @classmethod
    def from_modbus_registers(
        cls,
        input_registers: dict[int, int],
        model_family: str = "EG4_HYBRID",
        *,
        pv_string_count: int = 3,
    ) -> InverterEnergyData:
        """Create from Modbus input register values.

        Uses canonical register definitions from ``registers/inverter_input.py``.

        Args:
            input_registers: Dict mapping register address to raw value
            model_family: Inverter family string for model filtering.
            pv_string_count: Number of PV (MPPT) strings the inverter MODEL
                exposes (0..n).  The V23-extended pv4-6 energy registers
                (223-231) are only parsed when their index is
                ``<= pv_string_count``.  Defaults to 3 (the residential norm),
                so a 3-string model never picks up pv4-6 energy even if those
                addresses happen to be present in ``input_registers`` (mirrors
                the runtime parse).

        Returns:
            Transport-agnostic energy data with scaling applied
        """
        from pylxpweb.registers.inverter_input import (
            PV4_6_EXTENDED_NAMES,
            registers_for_model,
        )

        model_regs = registers_for_model(model_family)
        energy_regs = [r for r in model_regs if r.category.value in ENERGY_CATEGORIES]

        kwargs: dict[str, float | None] = {}
        for reg in energy_regs:
            # V23-extended pv4-6 energy: only parse when the MODEL exposes that
            # string index.  A 3-string model (pv_string_count=3) leaves pv4-6
            # None even if regs 223-231 are present in the raw snapshot.  The
            # energy canonical names are ``epvN_day``/``epvN_all`` (digit at [3]).
            if reg.canonical_name in PV4_6_EXTENDED_NAMES:
                pv_index = int(reg.canonical_name[3])
                if pv_index > pv_string_count:
                    continue

            field_name = ENERGY_FIELD.get(reg.canonical_name)
            if field_name is None:
                continue
            kwargs[field_name] = read_scaled(input_registers, reg)

        # Compute PV totals from per-string values.  Sum is count-agnostic: a
        # 3-string inverter has pv4-6=None (excluded by _sum_optional), so its
        # total is unchanged; a >3-string inverter includes the extra strings.
        kwargs["pv_energy_today"] = _sum_optional(
            kwargs.get("pv1_energy_today"),
            kwargs.get("pv2_energy_today"),
            kwargs.get("pv3_energy_today"),
            kwargs.get("pv4_energy_today"),
            kwargs.get("pv5_energy_today"),
            kwargs.get("pv6_energy_today"),
        )
        kwargs["pv_energy_total"] = _sum_optional(
            kwargs.get("pv1_energy_total"),
            kwargs.get("pv2_energy_total"),
            kwargs.get("pv3_energy_total"),
            kwargs.get("pv4_energy_total"),
            kwargs.get("pv5_energy_total"),
            kwargs.get("pv6_energy_total"),
        )

        return cls(timestamp=datetime.now(), provenance={}, from_cloud=False, **kwargs)


@dataclass
class BatteryData:
    """Individual battery module data.

    All values are already scaled to proper units.

    Validation:
        - soc and soh are clamped to 0-100 range; unavailable values stay None
    """

    # Identity
    battery_index: int = 0  # 0-based index in bank
    serial_number: str = ""

    # State
    voltage: float = 0.0  # V
    current: float = 0.0  # A
    soc: int | None = 0  # % (None = individual SOC unavailable)
    soh: int | None = None  # % (None = not reported by BMS)
    temperature: float = 0.0  # °C

    # Capacity
    max_capacity: float = 0.0  # Ah
    current_capacity: float | None = None  # Ah (computed from max_capacity * soc / 100)
    cycle_count: int = 0

    # Cell data (optional, if available)
    cell_count: int = 0
    cell_voltages: list[float] = field(default_factory=list)  # V per cell
    cell_temperatures: list[float] = field(default_factory=list)  # °C per cell
    min_cell_voltage: float = 0.0  # V
    max_cell_voltage: float = 0.0  # V
    min_cell_temperature: float = 0.0  # °C
    max_cell_temperature: float = 0.0  # °C
    # Cell numbers (1-indexed, which cell has the max/min value)
    max_cell_num_voltage: int = 0  # Cell number with max voltage
    min_cell_num_voltage: int = 0  # Cell number with min voltage
    max_cell_num_temp: int = 0  # Cell number with max temperature
    min_cell_num_temp: int = 0  # Cell number with min temperature

    # BMS limits (optional, from extended Modbus registers)
    charge_voltage_ref: float = 0.0  # V (BMS charge voltage reference)
    charge_current_limit: float = 0.0  # A (Max charge current from BMS)
    discharge_current_limit: float = 0.0  # A (Max discharge current from BMS)
    discharge_voltage_cutoff: float = 0.0  # V (BMS discharge cutoff voltage)

    # Model/firmware info
    # Note: Model and battery type are only available via Web API.
    # Not accessible via direct Modbus - the BMS sends this info via CAN bus
    # which the dongle forwards to the cloud, but doesn't expose via Modbus.
    # In hybrid mode, these are supplemented from cloud API with hourly TTL.
    model: str = ""  # Battery model (e.g., "WP-16/280-1AWLL") - Web API only
    battery_type: str = ""  # Battery type code (e.g., "LITHIUM") - Web API only
    battery_type_text: str = ""  # Battery type display (e.g., "Lithium") - Web API only
    firmware_version: str = ""  # Firmware version string (e.g., "2.17") - Modbus available

    # Status
    status: int = 0
    fault_code: int = 0
    warning_code: int = 0

    # Staleness tracking (round-robin accumulator sets this)
    last_seen: datetime | None = None  # When this battery's data was last read

    # Pre-clamp raw values for corruption detection (populated by __post_init__)
    _raw_soc: int | None = field(default=0, repr=False)
    _raw_soh: int | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        """Validate and clamp percentage values."""
        self._raw_soc = self.soc
        self._raw_soh = self.soh
        self.soc = _clamp_percentage(self.soc, "battery_soc")
        self.soh = _clamp_percentage(self.soh, "battery_soh")

    def is_corrupt(self) -> bool:
        """Check if battery data contains physically impossible values.

        Returns True if any canary field indicates corrupted register data.
        Canaries: SoC/SoH > 100 (raw pre-clamp), voltage > 100V (scaled;
        catches catastrophic corruption like 0xFFFF → ~6553V).
        Batteries with voltage=0 (no CAN data) are NOT corrupt — just absent.
        """
        if self._raw_soc is not None and self._raw_soc > 100:
            _LOGGER.warning(
                "Battery %d canary: raw_soc=%d > 100",
                self.battery_index,
                self._raw_soc,
            )
            return True
        if self._raw_soh is not None and self._raw_soh > 100:
            _LOGGER.warning(
                "Battery %d canary: raw_soh=%d > 100",
                self.battery_index,
                self._raw_soh,
            )
            return True
        if self.voltage > 100.0:
            _LOGGER.warning(
                "Battery %d canary: voltage=%.1f > 100V",
                self.battery_index,
                self.voltage,
            )
            return True
        # Cell voltage bounds: LFP cells operate 2.5-3.65V, generous range
        # 1.0-5.0V.  Zero means no data (valid).  Corrupt reads produce
        # 65.535V (0xFFFF/1000) or sub-1V partial register values.
        for label, v in (
            ("max_cell_voltage", self.max_cell_voltage),
            ("min_cell_voltage", self.min_cell_voltage),
        ):
            if v > 0 and (v < 1.0 or v > 5.0):
                _LOGGER.warning(
                    "Battery %d canary: %s=%.3f outside 1.0-5.0V",
                    self.battery_index,
                    label,
                    v,
                )
                return True
        # Inversion: min_cell_voltage must not exceed max_cell_voltage.
        # Skip when either is 0.0 (no data from BMS).
        if (
            self.max_cell_voltage > 0
            and self.min_cell_voltage > 0
            and self.min_cell_voltage > self.max_cell_voltage
        ):
            _LOGGER.warning(
                "Battery %d canary: min_cell_voltage=%.3f > max_cell_voltage=%.3f",
                self.battery_index,
                self.min_cell_voltage,
                self.max_cell_voltage,
            )
            return True
        # Individual battery current: 0-250A.
        if abs(self.current) > 250:
            _LOGGER.warning(
                "Battery %d canary: current=%.1f exceeds 250A",
                self.battery_index,
                self.current,
            )
            return True
        return False

    def is_absent(self) -> bool:
        """Return whether this row is an empty battery register slot.

        A zero voltage and zero SOC alone are insufficient: the EG4 master can
        lose its cell block while still carrying live current, temperature, or
        topology data. Such a row is present-but-degraded and must remain in the
        bank. Empty 5002+ slots carry none of these signals (#249/#248).

        Returns:
            True only when voltage, SOC, and every independent live signal are
            zero or empty.
        """
        return (
            self.voltage <= 0
            and self.soc == 0
            and self.current == 0
            and self.temperature == 0
            and self.cycle_count == 0
            and self.cell_count == 0
            and not self.cell_voltages
            and not self.cell_temperatures
        )

    @property
    def remaining_capacity(self) -> float | None:
        """Return measured remaining Ah, or derive it from known capacity and SOC.

        Returns:
            Remaining capacity in Ah (max_capacity * soc / 100), or None if unavailable
        """
        if self.current_capacity is not None:
            return self.current_capacity
        if self.max_capacity > 0 and self.soc is not None:
            return self.max_capacity * self.soc / 100
        return None

    @property
    def power(self) -> float | None:
        """Calculate battery power in watts (V * I).

        Positive = charging, Negative = discharging.
        The protocol uses zero volts as its honest absent encoding. Multiplying
        that sentinel by a live current would report plausible zero watts, so
        power is unavailable until voltage is usable (#249).

        Returns:
            Battery power in watts rounded to 2 decimal places, or None when
            voltage is absent.
        """
        if self.voltage <= 0:
            return None
        return round(self.voltage * self.current, 2)

    @property
    def capacity_percent(self) -> int | None:
        """Calculate capacity percentage (remaining / full * 100).

        This is different from SOC - it represents the battery's actual
        capacity relative to its rated full capacity.

        Returns:
            Capacity percentage (0-100), or SOC if current_capacity unavailable.
        """
        current_cap = self.current_capacity
        if self.max_capacity > 0 and current_cap is not None and current_cap >= 0:
            return round((current_cap / self.max_capacity) * 100)
        # Fall back to SOC if current_capacity not available
        return self.soc

    @property
    def cell_voltage_delta(self) -> float:
        """Calculate cell voltage delta (max - min).

        A healthy battery pack should have a small delta (<0.05V).
        Large deltas may indicate cell imbalance.

        Returns:
            Voltage difference in volts, rounded to 3 decimal places (mV precision).
        """
        return round(self.max_cell_voltage - self.min_cell_voltage, 3)

    @property
    def cell_temp_delta(self) -> float:
        """Calculate cell temperature delta (max - min).

        A healthy battery pack should have minimal temperature variation.
        Large deltas may indicate cooling issues or cell problems.

        Returns:
            Temperature difference in °C, rounded to 1 decimal place.
        """
        return round(self.max_cell_temperature - self.min_cell_temperature, 1)

    @classmethod
    def from_modbus_registers(
        cls,
        battery_index: int,
        registers: dict[int, int],
    ) -> BatteryData | None:
        """Create BatteryData from Modbus registers for a single battery.

        Uses canonical definitions from ``registers/battery.py``.  The
        *registers* dict should contain the 30-register block for this
        battery with keys as absolute register addresses (5002-5031 for
        battery 0, etc.).

        Args:
            battery_index: 0-based battery index
            registers: Dict mapping register address to raw value

        Returns:
            BatteryData with all values properly scaled, or None if battery not present
        """
        from pylxpweb.registers.battery import (
            BATTERY_BASE_ADDRESS,
            BATTERY_REGISTER_COUNT,
            BATTERY_REGISTERS,
        )
        from pylxpweb.registers.battery import (
            BY_NAME as BAT_BY_NAME,
        )
        from pylxpweb.transports._canonical_reader import (
            read_battery_firmware,
            read_battery_serial,
        )

        base = BATTERY_BASE_ADDRESS + (battery_index * BATTERY_REGISTER_COUNT)

        # Check if battery is present via status header (offset 0)
        status_reg = BAT_BY_NAME["battery_status_header"]
        status_raw = read_raw(registers, status_reg, base_address=base)
        if not status_raw:
            return None  # Battery slot is empty

        # Build kwargs from canonical definitions using BATTERY_FIELD mapping
        kwargs: dict[str, float | int] = {}
        soc: int = 0
        soh: int = 0

        for reg in BATTERY_REGISTERS:
            cname = reg.canonical_name

            # Handle packed SOC/SOH
            if cname == "battery_soc":
                raw = read_raw(registers, reg, base_address=base)
                soc = raw if raw is not None else 0
                continue
            if cname == "battery_soh":
                raw = read_raw(registers, reg, base_address=base)
                soh = raw if raw is not None else 0
                continue

            # Handle packed cell number registers
            if cname in (
                "battery_max_cell_num_voltage",
                "battery_min_cell_num_voltage",
                "battery_max_cell_num_temp",
                "battery_min_cell_num_temp",
            ):
                field_name = BATTERY_FIELD.get(cname)
                if field_name is not None:
                    raw = read_raw(registers, reg, base_address=base)
                    kwargs[field_name] = raw if raw is not None else 0
                continue

            # Handle firmware and serial (special multi-register reads)
            if cname == "battery_firmware_version":
                continue  # handled below
            if cname == "battery_serial_number":
                continue  # handled below
            if cname == "battery_status_header":
                continue  # already checked

            field_name = BATTERY_FIELD.get(cname)
            if field_name is None:
                continue

            # Cycle count is an int field (no scaling)
            if cname == "battery_cycle_count":
                raw = read_raw(registers, reg, base_address=base)
                kwargs[field_name] = raw if raw is not None else 0
            else:
                val = read_scaled(registers, reg, base_address=base)
                kwargs[field_name] = val if val is not None else 0.0

        # Firmware version (packed: high byte = major, low byte = minor)
        fw_reg = BAT_BY_NAME["battery_firmware_version"]
        firmware_version = read_battery_firmware(registers, fw_reg, base_address=base)

        # Serial number (7 consecutive registers, 2 ASCII chars each)
        serial_number = read_battery_serial(registers, base_address=base)

        # Compute current_capacity from max_capacity and SOC
        max_capacity = float(kwargs.get("max_capacity", 0.0))
        current_capacity = max_capacity * soc / 100 if max_capacity and soc else None

        # Temperature: use max_cell_temperature as the primary temperature
        max_cell_temp = float(kwargs.get("max_cell_temperature", 0.0))

        return cls(
            battery_index=battery_index,
            serial_number=serial_number,
            voltage=float(kwargs.get("voltage", 0.0)),
            current=float(kwargs.get("current", 0.0)),
            soc=soc,
            soh=soh if soh > 0 else None,
            temperature=max_cell_temp,
            max_capacity=max_capacity,
            current_capacity=current_capacity,
            cycle_count=int(kwargs.get("cycle_count", 0)),
            min_cell_voltage=float(kwargs.get("min_cell_voltage", 0.0)),
            max_cell_voltage=float(kwargs.get("max_cell_voltage", 0.0)),
            min_cell_temperature=float(kwargs.get("min_cell_temperature", 0.0)),
            max_cell_temperature=max_cell_temp,
            max_cell_num_voltage=int(kwargs.get("max_cell_num_voltage", 0)),
            min_cell_num_voltage=int(kwargs.get("min_cell_num_voltage", 0)),
            max_cell_num_temp=int(kwargs.get("max_cell_num_temp", 0)),
            min_cell_num_temp=int(kwargs.get("min_cell_num_temp", 0)),
            charge_voltage_ref=float(kwargs.get("charge_voltage_ref", 0.0)),
            charge_current_limit=float(kwargs.get("charge_current_limit", 0.0)),
            discharge_current_limit=float(kwargs.get("discharge_current_limit", 0.0)),
            discharge_voltage_cutoff=float(kwargs.get("discharge_voltage_cutoff", 0.0)),
            firmware_version=firmware_version,
            status=status_raw,
        )


@dataclass
class BatteryBankData:
    """Aggregate battery bank data.

    All values are already scaled to proper units.

    Field values:
        - None: Data unavailable (Modbus read failed, register not present)
        - Numeric value: Actual measured/calculated value

    Validation:
        - soc and soh are clamped to 0-100 range when non-None

    Note:
        battery_count reflects the API-reported count and may differ from
        len(batteries) if the API returns a different count than battery array size.
        See: eg4_web_monitor issue #91 for None/unavailable handling rationale.
    """

    # Timestamp
    timestamp: datetime = field(default_factory=datetime.now)

    # Aggregate state
    voltage: float | None = None  # V
    current: float | None = None  # A
    soc: int | None = None  # %
    soh: int | None = None  # %
    temperature: float | None = None  # °C

    # Power
    charge_power: float | None = None  # W
    discharge_power: float | None = None  # W

    # Capacity
    max_capacity: float | None = None  # Ah
    current_capacity: float | None = None  # Ah

    # BMS settings (Modbus input registers 80-84)
    bms_battery_type: int | None = None  # Battery type/brand code (reg 80)
    bms_charge_current_limit: float | None = None  # A (max charge current, reg 81)
    bms_discharge_current_limit: float | None = None  # A (max discharge current, reg 82)
    bms_charge_voltage_ref: float | None = None  # V (charge voltage reference, reg 83)
    bms_discharge_cutoff: float | None = None  # V (discharge cutoff voltage, reg 84)

    # Cell data (from BMS, Modbus registers 101-106)
    # Source: Yippy's documentation - https://github.com/joyfulhouse/pylxpweb/issues/97
    max_cell_voltage: float | None = None  # V (highest cell voltage)
    min_cell_voltage: float | None = None  # V (lowest cell voltage)
    max_cell_temperature: float | None = None  # °C (highest cell temp)
    min_cell_temperature: float | None = None  # °C (lowest cell temp)
    cycle_count: int | None = None  # Charge/discharge cycle count

    # Inverter battery voltage sample (reg 107)
    battery_voltage_inv_sample: float | None = None  # V

    # BMS permission/request flags (reg 95 bitmap, issue #232).  Same three
    # flags the cloud API exposes as bmsCharge/bmsDischarge/bmsForceCharge.
    allow_charge: bool | None = None  # reg 95 bit 0x01 (cloud bmsCharge)
    allow_discharge: bool | None = None  # reg 95 bit 0x02 (cloud bmsDischarge)
    force_charge: bool | None = None  # reg 95 bit 0x20 (cloud bmsForceCharge)

    # Status
    status: str | None = None  # "Idle", "Charging", "StandBy", "Discharging"
    fault_code: int | None = None
    warning_code: int | None = None

    # Individual batteries
    battery_count: int | None = None
    batteries: list[BatteryData] = field(default_factory=list)

    # Pre-clamp raw values for corruption detection (populated by __post_init__)
    _raw_soc: int | None = field(default=None, repr=False)
    _raw_soh: int | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        """Validate and clamp percentage values."""
        self._raw_soc = self.soc
        self._raw_soh = self.soh
        if self.soc is not None:
            self.soc = _clamp_percentage(self.soc, "battery_bank_soc")
        if self.soh is not None:
            self.soh = _clamp_percentage(self.soh, "battery_bank_soh")
        # Battery temperature "no reading" sentinel (reg 67 = 0x7F), same as the
        # inverter runtime path (eg4_web_monitor#348).
        if self.temperature == BATTERY_TEMPERATURE_SENTINEL_C:
            self.temperature = None

    def is_corrupt(self) -> bool:
        """Check if battery bank data contains physically impossible values.

        Returns True if aggregate SoC/SoH > 100, battery count exceeds
        physical maximum, current is impossibly high, or any *present*
        individual battery is corrupt.  Batteries with voltage=0 (no CAN
        bus data) are skipped — they have no real data to validate.
        """
        if self._raw_soc is not None and self._raw_soc > 100:
            _LOGGER.warning("Bank canary: raw_soc=%d > 100", self._raw_soc)
            return True
        if self._raw_soh is not None and self._raw_soh > 100:
            _LOGGER.warning("Bank canary: raw_soh=%d > 100", self._raw_soh)
            return True
        # Battery count: register 96 can return garbage (e.g. 5421) on
        # Modbus desync.  Physical max is BATTERY_MAX_COUNT (4 slots).
        # Use a generous upper bound of 20 to allow for future hardware.
        if self.battery_count is not None and self.battery_count > 20:
            _LOGGER.warning("Bank canary: battery_count=%d > 20", self.battery_count)
            return True
        # Battery current: corrupt reads produce values like 2996A from
        # register desync.  A flat 500A cap falsely rejected a 9-battery
        # bank's genuine ~750A solar-noon charging current, staling the
        # bank sensors exactly at peak (eg4_web_monitor#367).  The bound
        # scales at 150A per battery (~1.5x a 100A-class battery's max,
        # 500A floor) using the larger of reg 96 and the batteries actually
        # present in this read — reg 96 shares the BMS block with the
        # current register, so a correlated desync can garble both, and it
        # under-reports on some rotating firmware (#258).  A hard 2000A
        # ceiling (20-battery count canary x 100A physical max) keeps the
        # canonical 2996A desync value rejected even when a garbled-but-
        # plausible count inflates the scaled cap.
        if self.current is not None:
            # A degraded zero-voltage master can now count as present. That only
            # widens this current bound; it cannot make a reading corrupt.
            present = sum(1 for b in self.batteries if not b.is_absent())
            count = max(self.battery_count or 0, present)
            max_amps = min(max(500.0, count * 150.0), 2000.0)
            if abs(self.current) > max_amps:
                _LOGGER.warning(
                    "Bank canary: current=%.1f exceeds %.0fA (battery_count=%s, present=%d)",
                    self.current,
                    max_amps,
                    self.battery_count,
                    present,
                )
                return True
        # Skip only truly empty 5002+ slots. A degraded master now reaches the
        # cascade, which is safe because BatteryData.is_corrupt() deliberately
        # treats zero voltage as absent rather than corrupt (#249).
        for b in self.batteries:
            if b.is_absent():
                continue
            if b.is_corrupt():
                return True
        return False

    @property
    def battery_power(self) -> float | None:
        """Calculate net battery power in watts (V * I).

        Positive = charging, Negative = discharging.

        Returns:
            Battery power in watts, or None if voltage/current unavailable.
        """
        if self.voltage is not None and self.voltage > 0 and self.current is not None:
            return round(self.voltage * self.current, 1)
        return None

    @property
    def full_capacity(self) -> float | None:
        """Alias for max_capacity, matching BatteryBank API property name."""
        return self.max_capacity

    @property
    def remain_capacity(self) -> float | None:
        """Alias for current_capacity, matching BatteryBank API property name."""
        return self.current_capacity

    @property
    def capacity_percent(self) -> float | None:
        """Calculate capacity percentage (current / max * 100).

        Returns:
            Capacity percentage (0-100), or None if data unavailable.
        """
        if self.max_capacity and self.current_capacity is not None:
            return round(self.current_capacity / self.max_capacity * 100, 1)
        return None

    # ── Cross-battery diagnostics (mirrors BatteryBank OOP properties) ──

    @property
    def min_soh(self) -> int | None:
        """Minimum SOH across all batteries.

        Falls back to bank-level SOH (input register 5 high byte) when
        individual battery data is not available from CAN bus registers.
        """
        vals = [b.soh for b in self.batteries if b.soh is not None]
        if vals:
            return min(vals)
        # Fallback to bank-level BMS SOH when individual batteries absent
        return self.soh

    @property
    def soc_delta(self) -> int | None:
        """SOC spread across batteries (max - min)."""
        vals = [b.soc for b in self.batteries if b.soc is not None]
        if len(vals) != len(self.batteries):
            return None
        return max(vals) - min(vals) if len(vals) >= 2 else None

    @property
    def soh_delta(self) -> int | None:
        """SOH spread across batteries (max - min)."""
        vals = [b.soh for b in self.batteries if b.soh is not None]
        return max(vals) - min(vals) if len(vals) >= 2 else None

    @property
    def voltage_delta(self) -> float | None:
        """Voltage spread across batteries (max - min)."""
        vals = [b.voltage for b in self.batteries if b.voltage > 0]
        return round(max(vals) - min(vals), 2) if len(vals) >= 2 else None

    @property
    def cell_voltage_delta_max(self) -> float | None:
        """Worst-case cell imbalance across all batteries."""
        deltas = []
        for b in self.batteries:
            if b.max_cell_voltage and b.min_cell_voltage:
                deltas.append(round(b.max_cell_voltage - b.min_cell_voltage, 3))
        if deltas:
            return max(deltas)
        # Fallback to bank-level BMS registers when individual batteries absent
        if self.max_cell_voltage is not None and self.min_cell_voltage is not None:
            return round(self.max_cell_voltage - self.min_cell_voltage, 3)
        return None

    @property
    def cycle_count_delta(self) -> int | None:
        """Cycle count spread across batteries (max - min)."""
        vals = [b.cycle_count for b in self.batteries if b.cycle_count is not None]
        return max(vals) - min(vals) if len(vals) >= 2 else None

    @property
    def max_cell_temp(self) -> float | None:
        """Highest cell temperature across all batteries."""
        vals = [
            b.max_cell_temperature for b in self.batteries if b.max_cell_temperature is not None
        ]
        if vals:
            return max(vals)
        # Fallback to bank-level BMS register when individual batteries absent
        return self.max_cell_temperature

    @property
    def temp_delta(self) -> float | None:
        """Temperature spread across all batteries (max_cell - min_cell)."""
        max_temps = [
            b.max_cell_temperature for b in self.batteries if b.max_cell_temperature is not None
        ]
        min_temps = [
            b.min_cell_temperature for b in self.batteries if b.min_cell_temperature is not None
        ]
        if max_temps and min_temps:
            return round(max(max_temps) - min(min_temps), 1)
        # Fallback to bank-level BMS registers when individual batteries absent
        if self.max_cell_temperature is not None and self.min_cell_temperature is not None:
            return round(self.max_cell_temperature - self.min_cell_temperature, 1)
        return None

    @classmethod
    def from_modbus_registers(
        cls,
        input_registers: dict[int, int],
        individual_battery_registers: dict[int, int] | None = None,
    ) -> BatteryBankData | None:
        """Create from Modbus input register values.

        Uses canonical register definitions from ``registers/inverter_input.py``
        for the aggregate battery data read from the main input register space,
        and ``registers/battery.py`` for individual battery modules in the
        5000+ range.

        Args:
            input_registers: Dict mapping register address to raw value (0-127)
            individual_battery_registers: Optional dict with extended register
                range (5000+) containing individual battery data. If provided,
                individual batteries will be populated in the batteries list.

        Returns:
            BatteryBankData with all values properly scaled, or None if no battery
        """
        from pylxpweb.constants.registers import decode_bms_permissions
        from pylxpweb.registers.battery import (
            BATTERY_BASE_ADDRESS,
            BATTERY_MAX_COUNT,
            BATTERY_REGISTER_COUNT,
        )
        from pylxpweb.registers.inverter_input import BY_NAME

        # Battery voltage from canonical register def
        bat_volt_reg = BY_NAME["battery_voltage"]
        battery_voltage = read_scaled(input_registers, bat_volt_reg)

        # If voltage is too low or None, assume no battery present
        if battery_voltage is None or battery_voltage < 1.0:
            return None

        # SOC/SOH from packed register (low byte = SOC, high byte = SOH)
        soc_soh_reg = BY_NAME["soc_soh_packed"]
        soc_soh_raw = read_raw(input_registers, soc_soh_reg)
        battery_soc: int | None = None
        battery_soh: int | None = None
        if soc_soh_raw is not None:
            battery_soc = soc_soh_raw & 0xFF
            battery_soh = (soc_soh_raw >> 8) & 0xFF

        # Charge/discharge power
        charge_power = read_scaled(input_registers, BY_NAME["charge_power"])
        discharge_power = read_scaled(input_registers, BY_NAME["discharge_power"])

        # Battery current
        battery_current = read_scaled(input_registers, BY_NAME["battery_current_bms"])

        # Battery temperature
        battery_temp = read_scaled(input_registers, BY_NAME["battery_temperature"])

        # BMS data
        bms_fault_code = read_raw(input_registers, BY_NAME["bms_fault_code"])
        bms_warning_code = read_raw(input_registers, BY_NAME["bms_warning_code"])
        battery_count = read_raw(input_registers, BY_NAME["battery_parallel_count"])

        # BMS settings (regs 80-84)
        bms_battery_type = read_raw(input_registers, BY_NAME["bms_battery_type"])
        bms_charge_current_limit = read_scaled(input_registers, BY_NAME["bms_charge_current_limit"])
        bms_discharge_current_limit = read_scaled(
            input_registers, BY_NAME["bms_discharge_current_limit"]
        )
        bms_charge_voltage_ref = read_scaled(input_registers, BY_NAME["bms_charge_voltage_ref"])
        bms_discharge_cutoff = read_scaled(input_registers, BY_NAME["bms_discharge_cutoff"])

        # Derive battery status from charge/discharge power
        battery_status: str | None = None
        if discharge_power is not None and discharge_power > 0:
            battery_status = "Discharging"
        elif charge_power is not None and charge_power > 0:
            battery_status = "Charging"
        elif charge_power is not None or discharge_power is not None:
            battery_status = "Idle"

        # Cell data
        max_cell_voltage = read_scaled(input_registers, BY_NAME["bms_max_cell_voltage"])
        min_cell_voltage = read_scaled(input_registers, BY_NAME["bms_min_cell_voltage"])
        max_cell_temp = read_scaled(input_registers, BY_NAME["bms_max_cell_temperature"])
        min_cell_temp = read_scaled(input_registers, BY_NAME["bms_min_cell_temperature"])
        cycle_count = read_raw(input_registers, BY_NAME["bms_cycle_count"])
        bat_volt_inv_sample = read_scaled(input_registers, BY_NAME["battery_voltage_inv_sample"])
        max_capacity = read_scaled(input_registers, BY_NAME["battery_capacity_ah"])

        # BMS permission/request flags (reg 95 bitmap, issue #232)
        allow_charge: bool | None = None
        allow_discharge: bool | None = None
        force_charge: bool | None = None
        battery_status_inv_raw = read_raw(input_registers, BY_NAME["battery_status_inv"])
        if battery_status_inv_raw is not None:
            allow_charge, allow_discharge, force_charge = decode_bms_permissions(
                battery_status_inv_raw
            )

        # Compute current capacity from max_capacity and SOC
        current_capacity: float | None = None
        if max_capacity is not None and battery_soc is not None:
            current_capacity = round(max_capacity * battery_soc / 100)

        # Parse individual battery data if extended registers provided.
        # The round-robin accumulator presents every battery it has seen in a
        # contiguous virtual slot range, which may hold MORE batteries than
        # reg 96 reports (battery_parallel_count under-reports on parallel
        # systems, #170/#258).  Derive the slot count directly from the
        # populated register map rather than trusting reg 96; empty slots parse
        # to None and are skipped.
        batteries: list[BatteryData] = []
        if individual_battery_registers:
            max_slot = -1
            for addr in individual_battery_registers:
                if addr < BATTERY_BASE_ADDRESS:
                    continue
                slot = (addr - BATTERY_BASE_ADDRESS) // BATTERY_REGISTER_COUNT
                max_slot = max(max_slot, slot)
            count_to_use = max_slot + 1 if max_slot >= 0 else BATTERY_MAX_COUNT
            for idx in range(count_to_use):
                battery_data = BatteryData.from_modbus_registers(
                    battery_index=idx,
                    registers=individual_battery_registers,
                )
                if battery_data is not None:
                    batteries.append(battery_data)

        # Sensible defaults
        actual_battery_count: int | None = None
        if battery_count is not None and battery_count > 0:
            actual_battery_count = battery_count
        elif batteries:
            actual_battery_count = len(batteries)

        actual_soh: int | None = battery_soh
        if battery_soh is not None and battery_soh == 0:
            actual_soh = None  # not reported; absent, not perfect health

        return cls(
            timestamp=datetime.now(),
            voltage=battery_voltage,
            current=battery_current,
            soc=battery_soc,
            soh=actual_soh,
            temperature=battery_temp,
            charge_power=charge_power,
            discharge_power=discharge_power,
            max_capacity=max_capacity,
            current_capacity=current_capacity,
            status=battery_status,
            fault_code=bms_fault_code,
            warning_code=bms_warning_code,
            battery_count=actual_battery_count,
            bms_battery_type=bms_battery_type,
            bms_charge_current_limit=bms_charge_current_limit,
            bms_discharge_current_limit=bms_discharge_current_limit,
            bms_charge_voltage_ref=bms_charge_voltage_ref,
            bms_discharge_cutoff=bms_discharge_cutoff,
            max_cell_voltage=max_cell_voltage,
            min_cell_voltage=min_cell_voltage,
            max_cell_temperature=max_cell_temp,
            min_cell_temperature=min_cell_temp,
            cycle_count=cycle_count,
            battery_voltage_inv_sample=bat_volt_inv_sample,
            allow_charge=allow_charge,
            allow_discharge=allow_discharge,
            force_charge=force_charge,
            batteries=batteries,
        )


@dataclass
class MidboxRuntimeData:
    """Real-time GridBOSS/MID device operating data.

    All values are already scaled to proper units.
    This is the transport-agnostic representation of MID device runtime data.

    Field values:
        - None: Data unavailable (Modbus read failed, register not present)
        - Numeric value: Actual measured/calculated value

    See: eg4_web_monitor issue #91

    Note: MID devices use HOLDING registers (function 0x03) for runtime data,
    unlike inverters which use INPUT registers (function 0x04).
    """

    # Timestamp
    timestamp: datetime = field(default_factory=datetime.now)

    provenance: dict[str, EnergyProvenance] = field(default_factory=dict, kw_only=True)

    # -------------------------------------------------------------------------
    # Voltage (V)
    # -------------------------------------------------------------------------
    grid_voltage: float | None = None  # gridRmsVolt
    ups_voltage: float | None = None  # upsRmsVolt
    gen_voltage: float | None = None  # genRmsVolt
    grid_l1_voltage: float | None = None  # gridL1RmsVolt
    grid_l2_voltage: float | None = None  # gridL2RmsVolt
    ups_l1_voltage: float | None = None  # upsL1RmsVolt
    ups_l2_voltage: float | None = None  # upsL2RmsVolt
    gen_l1_voltage: float | None = None  # genL1RmsVolt
    gen_l2_voltage: float | None = None  # genL2RmsVolt

    # -------------------------------------------------------------------------
    # Current (A)
    # -------------------------------------------------------------------------
    grid_l1_current: float | None = None  # gridL1RmsCurr
    grid_l2_current: float | None = None  # gridL2RmsCurr
    load_l1_current: float | None = None  # loadL1RmsCurr
    load_l2_current: float | None = None  # loadL2RmsCurr
    gen_l1_current: float | None = None  # genL1RmsCurr
    gen_l2_current: float | None = None  # genL2RmsCurr
    ups_l1_current: float | None = None  # upsL1RmsCurr
    ups_l2_current: float | None = None  # upsL2RmsCurr

    # -------------------------------------------------------------------------
    # Power (W, signed)
    # -------------------------------------------------------------------------
    grid_l1_power: float | None = None  # gridL1ActivePower
    grid_l2_power: float | None = None  # gridL2ActivePower
    load_l1_power: float | None = None  # loadL1ActivePower
    load_l2_power: float | None = None  # loadL2ActivePower
    gen_l1_power: float | None = None  # genL1ActivePower
    gen_l2_power: float | None = None  # genL2ActivePower
    ups_l1_power: float | None = None  # upsL1ActivePower
    ups_l2_power: float | None = None  # upsL2ActivePower
    hybrid_power: float | None = None  # hybridPower (total AC couple power flow)

    # -------------------------------------------------------------------------
    # Smart Port Current (A, unsigned)
    # Per-port L1/L2 current for all 4 smart ports.
    # When port is in AC Couple mode (status=2), these show AC couple current.
    # Modbus-only: no corresponding cloud API fields.
    # -------------------------------------------------------------------------
    smart_port_1_l1_current: float | None = None
    smart_port_1_l2_current: float | None = None
    smart_port_2_l1_current: float | None = None
    smart_port_2_l2_current: float | None = None
    smart_port_3_l1_current: float | None = None
    smart_port_3_l2_current: float | None = None
    smart_port_4_l1_current: float | None = None
    smart_port_4_l2_current: float | None = None

    # -------------------------------------------------------------------------
    # Smart Load Power (W, signed)
    # When port is in AC Couple mode (status=2), these show AC Couple power
    # -------------------------------------------------------------------------
    smart_load_1_l1_power: float | None = None  # smartLoad1L1ActivePower
    smart_load_1_l2_power: float | None = None  # smartLoad1L2ActivePower
    smart_load_2_l1_power: float | None = None  # smartLoad2L1ActivePower
    smart_load_2_l2_power: float | None = None  # smartLoad2L2ActivePower
    smart_load_3_l1_power: float | None = None  # smartLoad3L1ActivePower
    smart_load_3_l2_power: float | None = None  # smartLoad3L2ActivePower
    smart_load_4_l1_power: float | None = None  # smartLoad4L1ActivePower
    smart_load_4_l2_power: float | None = None  # smartLoad4L2ActivePower

    # -------------------------------------------------------------------------
    # Smart Port Status (0=off, 1=smart load, 2=ac_couple)
    # HTTP: individual API fields (smartPort1Status, etc.)
    # Modbus: bit-packed in HOLDING register 20 (2 bits per port, LSB-first)
    # -------------------------------------------------------------------------
    smart_port_1_status: int | None = None  # smartPort1Status
    smart_port_2_status: int | None = None  # smartPort2Status
    smart_port_3_status: int | None = None  # smartPort3Status
    smart_port_4_status: int | None = None  # smartPort4Status

    # -------------------------------------------------------------------------
    # System Status
    # HTTP: deviceData.isOffGrid (NOT in midboxData — separate dict)
    # Modbus: no confirmed register; fallback uses grid_freq=0 + grid_voltage<5
    # -------------------------------------------------------------------------
    off_grid: bool | None = None

    # -------------------------------------------------------------------------
    # Frequency (Hz)
    # -------------------------------------------------------------------------
    phase_lock_freq: float | None = None  # phaseLockFreq
    grid_frequency: float | None = None  # gridFreq
    gen_frequency: float | None = None  # genFreq

    # -------------------------------------------------------------------------
    # Energy Today (kWh) - Daily accumulated energy
    # -------------------------------------------------------------------------
    load_energy_today_l1: float | None = None  # eLoadTodayL1
    load_energy_today_l2: float | None = None  # eLoadTodayL2
    ups_energy_today_l1: float | None = None  # eUpsTodayL1
    ups_energy_today_l2: float | None = None  # eUpsTodayL2
    to_grid_energy_today_l1: float | None = None  # eToGridTodayL1
    to_grid_energy_today_l2: float | None = None  # eToGridTodayL2
    to_user_energy_today_l1: float | None = None  # eToUserTodayL1
    to_user_energy_today_l2: float | None = None  # eToUserTodayL2
    ac_couple_1_energy_today_l1: float | None = None  # eACcouple1TodayL1
    ac_couple_1_energy_today_l2: float | None = None  # eACcouple1TodayL2
    ac_couple_2_energy_today_l1: float | None = None  # eACcouple2TodayL1
    ac_couple_2_energy_today_l2: float | None = None  # eACcouple2TodayL2
    ac_couple_3_energy_today_l1: float | None = None  # eACcouple3TodayL1
    ac_couple_3_energy_today_l2: float | None = None  # eACcouple3TodayL2
    ac_couple_4_energy_today_l1: float | None = None  # eACcouple4TodayL1
    ac_couple_4_energy_today_l2: float | None = None  # eACcouple4TodayL2
    smart_load_1_energy_today_l1: float | None = None  # eSmartLoad1TodayL1
    smart_load_1_energy_today_l2: float | None = None  # eSmartLoad1TodayL2
    smart_load_2_energy_today_l1: float | None = None  # eSmartLoad2TodayL1
    smart_load_2_energy_today_l2: float | None = None  # eSmartLoad2TodayL2
    smart_load_3_energy_today_l1: float | None = None  # eSmartLoad3TodayL1
    smart_load_3_energy_today_l2: float | None = None  # eSmartLoad3TodayL2
    smart_load_4_energy_today_l1: float | None = None  # eSmartLoad4TodayL1
    smart_load_4_energy_today_l2: float | None = None  # eSmartLoad4TodayL2

    # -------------------------------------------------------------------------
    # Energy Total (kWh) - Lifetime accumulated energy
    # -------------------------------------------------------------------------
    load_energy_total_l1: float | None = None  # eLoadTotalL1
    load_energy_total_l2: float | None = None  # eLoadTotalL2
    ups_energy_total_l1: float | None = None  # eUpsTotalL1
    ups_energy_total_l2: float | None = None  # eUpsTotalL2
    to_grid_energy_total_l1: float | None = None  # eToGridTotalL1
    to_grid_energy_total_l2: float | None = None  # eToGridTotalL2
    to_user_energy_total_l1: float | None = None  # eToUserTotalL1
    to_user_energy_total_l2: float | None = None  # eToUserTotalL2
    ac_couple_1_energy_total_l1: float | None = None  # eACcouple1TotalL1
    ac_couple_1_energy_total_l2: float | None = None  # eACcouple1TotalL2
    ac_couple_2_energy_total_l1: float | None = None  # eACcouple2TotalL1
    ac_couple_2_energy_total_l2: float | None = None  # eACcouple2TotalL2
    ac_couple_3_energy_total_l1: float | None = None  # eACcouple3TotalL1
    ac_couple_3_energy_total_l2: float | None = None  # eACcouple3TotalL2
    ac_couple_4_energy_total_l1: float | None = None  # eACcouple4TotalL1
    ac_couple_4_energy_total_l2: float | None = None  # eACcouple4TotalL2
    smart_load_1_energy_total_l1: float | None = None  # eSmartLoad1TotalL1
    smart_load_1_energy_total_l2: float | None = None  # eSmartLoad1TotalL2
    smart_load_2_energy_total_l1: float | None = None  # eSmartLoad2TotalL1
    smart_load_2_energy_total_l2: float | None = None  # eSmartLoad2TotalL2
    smart_load_3_energy_total_l1: float | None = None  # eSmartLoad3TotalL1
    smart_load_3_energy_total_l2: float | None = None  # eSmartLoad3TotalL2
    smart_load_4_energy_total_l1: float | None = None  # eSmartLoad4TotalL1
    smart_load_4_energy_total_l2: float | None = None  # eSmartLoad4TotalL2

    def daily_energy_values(self) -> dict[str, float | None]:
        """Return all daily energy fields as a dict for bounds validation.

        Auto-discovers fields matching ``*_energy_today_*``.
        Daily counters reset at midnight and can legitimately decrease.
        """
        return {f.name: getattr(self, f.name) for f in fields(self) if "energy_today" in f.name}

    def lifetime_energy_values(self) -> dict[str, float | None]:
        """Return all lifetime energy fields as a dict for monotonicity validation.

        Auto-discovers fields matching ``*_energy_total_*`` (not daily)
        that should never decrease between poll cycles.
        """
        return {f.name: getattr(self, f.name) for f in fields(self) if "energy_total" in f.name}

    def is_corrupt(self, max_power_watts: float = 0.0) -> bool:
        """Check if MID runtime data contains physically impossible values.

        Returns True if any canary field indicates corrupted register data.
        Canaries:
        - Grid frequency > 0 but outside 30-90 Hz
        - Smart port status > 2
        - Grid voltage per leg > 300V (register corruption gives ~6553V)
        - Per-leg power fields exceeding max_power_watts (when > 0)

        Args:
            max_power_watts: Maximum plausible power in watts, computed as
                ``system_total_kw * 2000`` (2x margin).  When 0, power checks
                are skipped (system power not yet known).
        """
        if (
            self.grid_frequency is not None
            and self.grid_frequency > 0
            and (self.grid_frequency < 30 or self.grid_frequency > 90)
        ):
            _LOGGER.warning("MID canary: grid_frequency=%.1f outside 30-90", self.grid_frequency)
            return True
        for i, sp in enumerate(
            (
                self.smart_port_1_status,
                self.smart_port_2_status,
                self.smart_port_3_status,
                self.smart_port_4_status,
            ),
            start=1,
        ):
            if sp is not None and sp > 2:
                _LOGGER.warning("MID canary: smart_port_%d_status=%d > 2", i, sp)
                return True
        # Grid voltage: 0V is valid (grid down) and ghost/leakage voltages
        # up to ~2V are normal on disconnected CT inputs (#162).  Values
        # between 5-50V or above 300V indicate register corruption.
        # Corrupt reads produce 6553.5V (0xFFFF/10) or mid-range garbage.
        for label, v in (
            ("grid_l1_voltage", self.grid_l1_voltage),
            ("grid_l2_voltage", self.grid_l2_voltage),
        ):
            if v is not None and ((5 < v < 50) or v > 300):
                _LOGGER.warning("MID canary: %s=%.1f outside valid range", label, v)
                return True
        # Per-leg power bounds: only checked when system power is known.
        # GridBOSS per-leg max = system_total / 2 (split-phase), so
        # max_power_watts already accounts for the full system with margin.
        if max_power_watts > 0:
            for label, val in (
                ("grid_l1_power", self.grid_l1_power),
                ("grid_l2_power", self.grid_l2_power),
                ("load_l1_power", self.load_l1_power),
                ("load_l2_power", self.load_l2_power),
                ("ups_l1_power", self.ups_l1_power),
                ("ups_l2_power", self.ups_l2_power),
            ):
                if val is not None and abs(val) > max_power_watts:
                    _LOGGER.warning(
                        "MID canary: %s=%.0f exceeds max %.0fW",
                        label,
                        val,
                        max_power_watts,
                    )
                    return True
        return False

    # -------------------------------------------------------------------------
    # Computed totals (convenience) - returns None if any component is None
    # -------------------------------------------------------------------------
    @property
    def grid_power(self) -> float | None:
        """Total grid power (L1 + L2). Returns None if any component unavailable."""
        if self.grid_l1_power is None or self.grid_l2_power is None:
            return None
        return self.grid_l1_power + self.grid_l2_power

    @property
    def load_power(self) -> float | None:
        """Total load power (L1 + L2). Returns None if any component unavailable."""
        if self.load_l1_power is None or self.load_l2_power is None:
            return None
        return self.load_l1_power + self.load_l2_power

    @property
    def gen_power(self) -> float | None:
        """Total generator power (L1 + L2). Returns None if any component unavailable."""
        if self.gen_l1_power is None or self.gen_l2_power is None:
            return None
        return self.gen_l1_power + self.gen_l2_power

    @property
    def ups_power(self) -> float | None:
        """Total UPS power (L1 + L2). Returns None if any component unavailable."""
        if self.ups_l1_power is None or self.ups_l2_power is None:
            return None
        return self.ups_l1_power + self.ups_l2_power

    @property
    def smart_load_total_power(self) -> float | None:
        """Total smart load power across all ports. Returns None if any unavailable."""
        values = [
            self.smart_load_1_l1_power,
            self.smart_load_1_l2_power,
            self.smart_load_2_l1_power,
            self.smart_load_2_l2_power,
            self.smart_load_3_l1_power,
            self.smart_load_3_l2_power,
            self.smart_load_4_l1_power,
            self.smart_load_4_l2_power,
        ]
        if any(v is None for v in values):
            return None
        return sum(v for v in values if v is not None)

    @property
    def computed_hybrid_power(self) -> float | None:
        """Computed hybrid power when not available from registers.

        Live-validated formula (3 samples, diff=0):
            hybridPower = ups_power - grid_power + smart_load_total_power

        smart_load_total_power is signed: negative when ports in AC couple
        mode are feeding power into the system from external inverters.

        Returns the HTTP-sourced hybrid_power when non-None/non-zero (cloud
        path already has the correct value), otherwise computes from
        component values (Modbus/dongle path).

        Returns None if UPS power is unavailable.
        """
        if self.hybrid_power is not None and self.hybrid_power != 0.0:
            return self.hybrid_power
        if self.ups_power is None:
            return None
        grid = self.grid_power if self.grid_power is not None else 0.0
        smart = self.smart_load_total_power if self.smart_load_total_power is not None else 0.0
        return self.ups_power - grid + smart

    @classmethod
    def from_http_response(cls, midbox_data: MidboxData) -> MidboxRuntimeData:
        """Create from HTTP API MidboxData response.

        Args:
            midbox_data: Pydantic model from HTTP API (nested in MidboxRuntime)

        Returns:
            Transport-agnostic runtime data with scaling applied
        """

        def _f(v: int | None) -> float | None:
            return float(v) if v is not None else None

        def _f_div(v: int | None, divisor: float) -> float | None:
            return float(v) / divisor if v is not None else None

        return cls(
            timestamp=datetime.now(),
            provenance={
                target: midbox_data.provenance[source]
                for target, source in MID_ENERGY_FIELDS.items()
                if source in midbox_data.provenance
            },
            # Voltages (API returns decivolts, divide by 10)
            grid_voltage=_f_div(midbox_data.gridRmsVolt, 10.0),
            ups_voltage=_f_div(midbox_data.upsRmsVolt, 10.0),
            gen_voltage=_f_div(midbox_data.genRmsVolt, 10.0),
            grid_l1_voltage=_f_div(midbox_data.gridL1RmsVolt, 10.0),
            grid_l2_voltage=_f_div(midbox_data.gridL2RmsVolt, 10.0),
            ups_l1_voltage=_f_div(midbox_data.upsL1RmsVolt, 10.0),
            ups_l2_voltage=_f_div(midbox_data.upsL2RmsVolt, 10.0),
            gen_l1_voltage=_f_div(midbox_data.genL1RmsVolt, 10.0),
            gen_l2_voltage=_f_div(midbox_data.genL2RmsVolt, 10.0),
            # Currents (API returns deciamps, divide by 10)
            grid_l1_current=_f_div(midbox_data.gridL1RmsCurr, 10.0),
            grid_l2_current=_f_div(midbox_data.gridL2RmsCurr, 10.0),
            load_l1_current=_f_div(midbox_data.loadL1RmsCurr, 10.0),
            load_l2_current=_f_div(midbox_data.loadL2RmsCurr, 10.0),
            gen_l1_current=_f_div(midbox_data.genL1RmsCurr, 10.0),
            gen_l2_current=_f_div(midbox_data.genL2RmsCurr, 10.0),
            ups_l1_current=_f_div(midbox_data.upsL1RmsCurr, 10.0),
            ups_l2_current=_f_div(midbox_data.upsL2RmsCurr, 10.0),
            # Power (raw watts, no scaling)
            grid_l1_power=_f(midbox_data.gridL1ActivePower),
            grid_l2_power=_f(midbox_data.gridL2ActivePower),
            load_l1_power=_f(midbox_data.loadL1ActivePower),
            load_l2_power=_f(midbox_data.loadL2ActivePower),
            gen_l1_power=_f(midbox_data.genL1ActivePower),
            gen_l2_power=_f(midbox_data.genL2ActivePower),
            ups_l1_power=_f(midbox_data.upsL1ActivePower),
            ups_l2_power=_f(midbox_data.upsL2ActivePower),
            hybrid_power=_f(midbox_data.hybridPower),
            # Smart Load Power
            smart_load_1_l1_power=_f(midbox_data.smartLoad1L1ActivePower),
            smart_load_1_l2_power=_f(midbox_data.smartLoad1L2ActivePower),
            smart_load_2_l1_power=_f(midbox_data.smartLoad2L1ActivePower),
            smart_load_2_l2_power=_f(midbox_data.smartLoad2L2ActivePower),
            smart_load_3_l1_power=_f(midbox_data.smartLoad3L1ActivePower),
            smart_load_3_l2_power=_f(midbox_data.smartLoad3L2ActivePower),
            smart_load_4_l1_power=_f(midbox_data.smartLoad4L1ActivePower),
            smart_load_4_l2_power=_f(midbox_data.smartLoad4L2ActivePower),
            # Smart Port current (API returns deci-amps, divide by 10 — same
            # scale as grid/load/gen/ups currents above).  Surfaces the smart
            # load per-leg current in pure-cloud mode (#243).
            smart_port_1_l1_current=_f_div(midbox_data.smartLoad1L1RmsCurr, 10.0),
            smart_port_1_l2_current=_f_div(midbox_data.smartLoad1L2RmsCurr, 10.0),
            smart_port_2_l1_current=_f_div(midbox_data.smartLoad2L1RmsCurr, 10.0),
            smart_port_2_l2_current=_f_div(midbox_data.smartLoad2L2RmsCurr, 10.0),
            smart_port_3_l1_current=_f_div(midbox_data.smartLoad3L1RmsCurr, 10.0),
            smart_port_3_l2_current=_f_div(midbox_data.smartLoad3L2RmsCurr, 10.0),
            smart_port_4_l1_current=_f_div(midbox_data.smartLoad4L1RmsCurr, 10.0),
            smart_port_4_l2_current=_f_div(midbox_data.smartLoad4L2RmsCurr, 10.0),
            # Smart Port Status (only available via HTTP API)
            smart_port_1_status=midbox_data.smartPort1Status,
            smart_port_2_status=midbox_data.smartPort2Status,
            smart_port_3_status=midbox_data.smartPort3Status,
            smart_port_4_status=midbox_data.smartPort4Status,
            # Frequency (API returns centihertz, divide by 100)
            phase_lock_freq=_f_div(midbox_data.phaseLockFreq, 100.0),
            grid_frequency=_f_div(midbox_data.gridFreq, 100.0),
            gen_frequency=_f_div(midbox_data.genFreq, 100.0),
            # Energy Today (API returns 0.1 kWh units, scale to kWh)
            load_energy_today_l1=_f_div(midbox_data.eLoadTodayL1, 10.0),
            load_energy_today_l2=_f_div(midbox_data.eLoadTodayL2, 10.0),
            ups_energy_today_l1=_f_div(midbox_data.eUpsTodayL1, 10.0),
            ups_energy_today_l2=_f_div(midbox_data.eUpsTodayL2, 10.0),
            to_grid_energy_today_l1=_f_div(midbox_data.eToGridTodayL1, 10.0),
            to_grid_energy_today_l2=_f_div(midbox_data.eToGridTodayL2, 10.0),
            to_user_energy_today_l1=_f_div(midbox_data.eToUserTodayL1, 10.0),
            to_user_energy_today_l2=_f_div(midbox_data.eToUserTodayL2, 10.0),
            ac_couple_1_energy_today_l1=_f_div(midbox_data.eACcouple1TodayL1, 10.0),
            ac_couple_1_energy_today_l2=_f_div(midbox_data.eACcouple1TodayL2, 10.0),
            ac_couple_2_energy_today_l1=_f_div(midbox_data.eACcouple2TodayL1, 10.0),
            ac_couple_2_energy_today_l2=_f_div(midbox_data.eACcouple2TodayL2, 10.0),
            ac_couple_3_energy_today_l1=_f_div(midbox_data.eACcouple3TodayL1, 10.0),
            ac_couple_3_energy_today_l2=_f_div(midbox_data.eACcouple3TodayL2, 10.0),
            ac_couple_4_energy_today_l1=_f_div(midbox_data.eACcouple4TodayL1, 10.0),
            ac_couple_4_energy_today_l2=_f_div(midbox_data.eACcouple4TodayL2, 10.0),
            smart_load_1_energy_today_l1=_f_div(midbox_data.eSmartLoad1TodayL1, 10.0),
            smart_load_1_energy_today_l2=_f_div(midbox_data.eSmartLoad1TodayL2, 10.0),
            smart_load_2_energy_today_l1=_f_div(midbox_data.eSmartLoad2TodayL1, 10.0),
            smart_load_2_energy_today_l2=_f_div(midbox_data.eSmartLoad2TodayL2, 10.0),
            smart_load_3_energy_today_l1=_f_div(midbox_data.eSmartLoad3TodayL1, 10.0),
            smart_load_3_energy_today_l2=_f_div(midbox_data.eSmartLoad3TodayL2, 10.0),
            smart_load_4_energy_today_l1=_f_div(midbox_data.eSmartLoad4TodayL1, 10.0),
            smart_load_4_energy_today_l2=_f_div(midbox_data.eSmartLoad4TodayL2, 10.0),
            # Energy Total (API returns 0.1 kWh units, scale to kWh)
            load_energy_total_l1=_f_div(midbox_data.eLoadTotalL1, 10.0),
            load_energy_total_l2=_f_div(midbox_data.eLoadTotalL2, 10.0),
            ups_energy_total_l1=_f_div(midbox_data.eUpsTotalL1, 10.0),
            ups_energy_total_l2=_f_div(midbox_data.eUpsTotalL2, 10.0),
            to_grid_energy_total_l1=_f_div(midbox_data.eToGridTotalL1, 10.0),
            to_grid_energy_total_l2=_f_div(midbox_data.eToGridTotalL2, 10.0),
            to_user_energy_total_l1=_f_div(midbox_data.eToUserTotalL1, 10.0),
            to_user_energy_total_l2=_f_div(midbox_data.eToUserTotalL2, 10.0),
            ac_couple_1_energy_total_l1=_f_div(midbox_data.eACcouple1TotalL1, 10.0),
            ac_couple_1_energy_total_l2=_f_div(midbox_data.eACcouple1TotalL2, 10.0),
            ac_couple_2_energy_total_l1=_f_div(midbox_data.eACcouple2TotalL1, 10.0),
            ac_couple_2_energy_total_l2=_f_div(midbox_data.eACcouple2TotalL2, 10.0),
            ac_couple_3_energy_total_l1=_f_div(midbox_data.eACcouple3TotalL1, 10.0),
            ac_couple_3_energy_total_l2=_f_div(midbox_data.eACcouple3TotalL2, 10.0),
            ac_couple_4_energy_total_l1=_f_div(midbox_data.eACcouple4TotalL1, 10.0),
            ac_couple_4_energy_total_l2=_f_div(midbox_data.eACcouple4TotalL2, 10.0),
            smart_load_1_energy_total_l1=_f_div(midbox_data.eSmartLoad1TotalL1, 10.0),
            smart_load_1_energy_total_l2=_f_div(midbox_data.eSmartLoad1TotalL2, 10.0),
            smart_load_2_energy_total_l1=_f_div(midbox_data.eSmartLoad2TotalL1, 10.0),
            smart_load_2_energy_total_l2=_f_div(midbox_data.eSmartLoad2TotalL2, 10.0),
            smart_load_3_energy_total_l1=_f_div(midbox_data.eSmartLoad3TotalL1, 10.0),
            smart_load_3_energy_total_l2=_f_div(midbox_data.eSmartLoad3TotalL2, 10.0),
            smart_load_4_energy_total_l1=_f_div(midbox_data.eSmartLoad4TotalL1, 10.0),
            smart_load_4_energy_total_l2=_f_div(midbox_data.eSmartLoad4TotalL2, 10.0),
        )

    @classmethod
    def from_modbus_registers(
        cls,
        input_registers: dict[int, int],
        *,
        smart_port_mode_reg: int | None = None,
    ) -> MidboxRuntimeData:
        """Create from Modbus input register values.

        Uses canonical register definitions from ``registers/gridboss.py``.
        GridBOSS only has one register layout so no model filtering is needed.

        Args:
            input_registers: Dict mapping register address to raw value
            smart_port_mode_reg: Raw value of holding register 20, which
                contains all 4 smart port modes bit-packed (2 bits each,
                LSB-first). ``None`` if the read failed.

        Returns:
            Transport-agnostic runtime data with scaling applied
        """
        from pylxpweb.registers.gridboss import GRIDBOSS_REGISTERS

        kwargs: dict[str, Any] = {}

        for reg in GRIDBOSS_REGISTERS:
            field_name = GRIDBOSS_FIELD.get(reg.canonical_name)
            if field_name is None:
                continue

            kwargs[field_name] = read_scaled(input_registers, reg)

        # Decode smart port modes from holding register 20 (bit-packed).
        # Each port uses 2 bits: 0=off, 1=smart_load, 2=ac_couple.
        # Bits 0-1 = port 1, bits 2-3 = port 2, bits 4-5 = port 3, bits 6-7 = port 4.
        if smart_port_mode_reg is not None:
            for port in range(1, 5):
                mode = (smart_port_mode_reg >> ((port - 1) * 2)) & 0x03
                kwargs[f"smart_port_{port}_status"] = mode

        return cls(timestamp=datetime.now(), **kwargs)

    def to_dict(self) -> dict[str, float | int | None]:
        """Convert to dictionary with MidboxData-compatible field names.

        This provides backward compatibility with code expecting the old
        dict[str, float | int] return type from read_midbox_runtime().

        Note:
            Values may be None if the corresponding register read failed.
            This allows Home Assistant to show "unavailable" state.
            See: eg4_web_monitor issue #91

        Returns:
            Dictionary with camelCase field names matching MidboxData model
        """
        return {
            # Voltages
            "gridRmsVolt": self.grid_voltage,
            "upsRmsVolt": self.ups_voltage,
            "genRmsVolt": self.gen_voltage,
            "gridL1RmsVolt": self.grid_l1_voltage,
            "gridL2RmsVolt": self.grid_l2_voltage,
            "upsL1RmsVolt": self.ups_l1_voltage,
            "upsL2RmsVolt": self.ups_l2_voltage,
            "genL1RmsVolt": self.gen_l1_voltage,
            "genL2RmsVolt": self.gen_l2_voltage,
            # Currents
            "gridL1RmsCurr": self.grid_l1_current,
            "gridL2RmsCurr": self.grid_l2_current,
            "loadL1RmsCurr": self.load_l1_current,
            "loadL2RmsCurr": self.load_l2_current,
            "genL1RmsCurr": self.gen_l1_current,
            "genL2RmsCurr": self.gen_l2_current,
            "upsL1RmsCurr": self.ups_l1_current,
            "upsL2RmsCurr": self.ups_l2_current,
            # Power
            "gridL1ActivePower": self.grid_l1_power,
            "gridL2ActivePower": self.grid_l2_power,
            "loadL1ActivePower": self.load_l1_power,
            "loadL2ActivePower": self.load_l2_power,
            "genL1ActivePower": self.gen_l1_power,
            "genL2ActivePower": self.gen_l2_power,
            "upsL1ActivePower": self.ups_l1_power,
            "upsL2ActivePower": self.ups_l2_power,
            "hybridPower": self.computed_hybrid_power,
            # Smart Load Power
            "smartLoad1L1ActivePower": self.smart_load_1_l1_power,
            "smartLoad1L2ActivePower": self.smart_load_1_l2_power,
            "smartLoad2L1ActivePower": self.smart_load_2_l1_power,
            "smartLoad2L2ActivePower": self.smart_load_2_l2_power,
            "smartLoad3L1ActivePower": self.smart_load_3_l1_power,
            "smartLoad3L2ActivePower": self.smart_load_3_l2_power,
            "smartLoad4L1ActivePower": self.smart_load_4_l1_power,
            "smartLoad4L2ActivePower": self.smart_load_4_l2_power,
            # Smart Port Status
            "smartPort1Status": self.smart_port_1_status,
            "smartPort2Status": self.smart_port_2_status,
            "smartPort3Status": self.smart_port_3_status,
            "smartPort4Status": self.smart_port_4_status,
            # Frequency
            "phaseLockFreq": self.phase_lock_freq,
            "gridFreq": self.grid_frequency,
            "genFreq": self.gen_frequency,
            # Energy Today (kWh)
            "eLoadTodayL1": self.load_energy_today_l1,
            "eLoadTodayL2": self.load_energy_today_l2,
            "eUpsTodayL1": self.ups_energy_today_l1,
            "eUpsTodayL2": self.ups_energy_today_l2,
            "eToGridTodayL1": self.to_grid_energy_today_l1,
            "eToGridTodayL2": self.to_grid_energy_today_l2,
            "eToUserTodayL1": self.to_user_energy_today_l1,
            "eToUserTodayL2": self.to_user_energy_today_l2,
            "eACcouple1TodayL1": self.ac_couple_1_energy_today_l1,
            "eACcouple1TodayL2": self.ac_couple_1_energy_today_l2,
            "eACcouple2TodayL1": self.ac_couple_2_energy_today_l1,
            "eACcouple2TodayL2": self.ac_couple_2_energy_today_l2,
            "eACcouple3TodayL1": self.ac_couple_3_energy_today_l1,
            "eACcouple3TodayL2": self.ac_couple_3_energy_today_l2,
            "eACcouple4TodayL1": self.ac_couple_4_energy_today_l1,
            "eACcouple4TodayL2": self.ac_couple_4_energy_today_l2,
            "eSmartLoad1TodayL1": self.smart_load_1_energy_today_l1,
            "eSmartLoad1TodayL2": self.smart_load_1_energy_today_l2,
            "eSmartLoad2TodayL1": self.smart_load_2_energy_today_l1,
            "eSmartLoad2TodayL2": self.smart_load_2_energy_today_l2,
            "eSmartLoad3TodayL1": self.smart_load_3_energy_today_l1,
            "eSmartLoad3TodayL2": self.smart_load_3_energy_today_l2,
            "eSmartLoad4TodayL1": self.smart_load_4_energy_today_l1,
            "eSmartLoad4TodayL2": self.smart_load_4_energy_today_l2,
            # Energy Total (kWh)
            "eLoadTotalL1": self.load_energy_total_l1,
            "eLoadTotalL2": self.load_energy_total_l2,
            "eUpsTotalL1": self.ups_energy_total_l1,
            "eUpsTotalL2": self.ups_energy_total_l2,
            "eToGridTotalL1": self.to_grid_energy_total_l1,
            "eToGridTotalL2": self.to_grid_energy_total_l2,
            "eToUserTotalL1": self.to_user_energy_total_l1,
            "eToUserTotalL2": self.to_user_energy_total_l2,
            "eACcouple1TotalL1": self.ac_couple_1_energy_total_l1,
            "eACcouple1TotalL2": self.ac_couple_1_energy_total_l2,
            "eACcouple2TotalL1": self.ac_couple_2_energy_total_l1,
            "eACcouple2TotalL2": self.ac_couple_2_energy_total_l2,
            "eACcouple3TotalL1": self.ac_couple_3_energy_total_l1,
            "eACcouple3TotalL2": self.ac_couple_3_energy_total_l2,
            "eACcouple4TotalL1": self.ac_couple_4_energy_total_l1,
            "eACcouple4TotalL2": self.ac_couple_4_energy_total_l2,
            "eSmartLoad1TotalL1": self.smart_load_1_energy_total_l1,
            "eSmartLoad1TotalL2": self.smart_load_1_energy_total_l2,
            "eSmartLoad2TotalL1": self.smart_load_2_energy_total_l1,
            "eSmartLoad2TotalL2": self.smart_load_2_energy_total_l2,
            "eSmartLoad3TotalL1": self.smart_load_3_energy_total_l1,
            "eSmartLoad3TotalL2": self.smart_load_3_energy_total_l2,
            "eSmartLoad4TotalL1": self.smart_load_4_energy_total_l1,
            "eSmartLoad4TotalL2": self.smart_load_4_energy_total_l2,
        }
