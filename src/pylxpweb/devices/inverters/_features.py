"""Inverter feature detection and model identification.

This module provides dataclasses and utilities for detecting inverter capabilities
based on device type codes, HOLD_MODEL register values, and runtime parameter probing.

Feature detection uses a multi-layer approach:
1. Model decoding from HOLD_MODEL register (hardware configuration)
2. Device type code mapping to known model families
3. Runtime parameter probing for optional features
4. Clean property-based API for capability checking
"""

from __future__ import annotations

import warnings
from dataclasses import dataclass, field
from enum import StrEnum

from pylxpweb.constants import (
    DEVICE_TYPE_CODE_FLEXBOSS,
    DEVICE_TYPE_CODE_GRIDBOSS,
    DEVICE_TYPE_CODE_LXP_EU,
    DEVICE_TYPE_CODE_LXP_GEN2,
    DEVICE_TYPE_CODE_LXP_LB,
    DEVICE_TYPE_CODE_LXP_LB_EU_12K,
    DEVICE_TYPE_CODE_PV_SERIES,
    DEVICE_TYPE_CODE_SNA,
    DEVICE_TYPE_CODE_SNA_6000XP,
    DEVICE_TYPE_CODE_SNA_12000XP,
    DEVICE_TYPE_CODE_SNA_PRO_EU,
)
from pylxpweb.registers.inverter_input import pv_string_count_for_model

# Mapping of deprecated family names to their replacements
_DEPRECATED_FAMILY_NAMES: dict[str, str] = {
    "SNA": "EG4_OFFGRID",
    "PV_SERIES": "EG4_HYBRID",
    "LXP_EU": "LXP",
    "LXP_LV": "LXP",
}


class InverterFamily(StrEnum):
    """Inverter model family classification.

    Each family has distinct hardware capabilities and parameter sets.
    The family is determined by the HOLD_DEVICE_TYPE_CODE register value.

    Family naming convention:
    - EG4_* families: EG4 Electronics branded inverters (US market)
    - LXP: Luxpower branded inverters (EU, Brazil, low-voltage - all use same registers)
    """

    # EG4 Off-Grid Series - Off-grid capable, no grid sellback
    # Models: 12000XP, 6000XP
    # Device type codes: 54, 38 (6000XP variant, GH eg4_web_monitor#222)
    EG4_OFFGRID = "EG4_OFFGRID"

    # EG4 Hybrid Series - Grid-tied hybrid with sellback capability
    # Models: 18kPV, 12kPV, FlexBOSS21, FlexBOSS18
    # Device type codes: 2092, 10284
    EG4_HYBRID = "EG4_HYBRID"

    # Luxpower Series - All Luxpower branded inverters (same register maps)
    # Models: LXP-EU 12K, LXP-LB-EU 12K, LXP-LB-BR 10K, LXP-LV 6048
    # Device type codes: 12, 20, 44, 2060, and others
    LXP = "LXP"

    # Unknown model family
    UNKNOWN = "UNKNOWN"

    # -------------------------------------------------------------------------
    # DEPRECATED ALIASES - Will be removed in a future version
    # These allow existing config entries using old names to still work
    # -------------------------------------------------------------------------
    SNA = "EG4_OFFGRID"  # Deprecated since v0.8.0: use EG4_OFFGRID
    PV_SERIES = "EG4_HYBRID"  # Deprecated since v0.8.0: use EG4_HYBRID
    LXP_EU = "LXP"  # Deprecated since v0.8.0: use LXP
    LXP_LV = "LXP"  # Deprecated since v0.8.0: use LXP (same register maps)


class GridType(StrEnum):
    """Grid configuration type."""

    # Split-phase (US residential: 120V/240V)
    SPLIT_PHASE = "split_phase"

    # Single-phase (EU: 230V)
    SINGLE_PHASE = "single_phase"

    # Three-phase (commercial/industrial)
    THREE_PHASE = "three_phase"

    # Unknown grid type
    UNKNOWN = "unknown"


def resolve_family(name: str | InverterFamily) -> InverterFamily:
    """Resolve an inverter family name to its canonical InverterFamily enum.

    This function handles both current and deprecated family names, emitting
    a DeprecationWarning when a deprecated name is used.

    Args:
        name: Family name string or InverterFamily enum value

    Returns:
        The canonical InverterFamily enum value

    Raises:
        ValueError: If the name is not a valid family name

    Example:
        >>> resolve_family("EG4_HYBRID")  # Current name - no warning
        <InverterFamily.EG4_HYBRID: 'EG4_HYBRID'>

        >>> resolve_family("PV_SERIES")  # Deprecated - emits warning
        DeprecationWarning: InverterFamily 'PV_SERIES' is deprecated...
        <InverterFamily.EG4_HYBRID: 'EG4_HYBRID'>
    """
    # If already an enum, return as-is
    if isinstance(name, InverterFamily):
        return name

    # Check if it's a deprecated name
    if name in _DEPRECATED_FAMILY_NAMES:
        new_name = _DEPRECATED_FAMILY_NAMES[name]
        warnings.warn(
            f"InverterFamily '{name}' is deprecated since v0.8.0. Use '{new_name}' instead.",
            DeprecationWarning,
            stacklevel=2,
        )
        return InverterFamily(new_name)

    # Try to resolve as a current name
    try:
        return InverterFamily(name)
    except ValueError as e:
        raise ValueError(
            f"Unknown inverter family: '{name}'. "
            f"Valid families: {[f.value for f in InverterFamily if f.value == f.name]}"
        ) from e


# Device type code to family mapping
# These values come from HOLD_DEVICE_TYPE_CODE (register 19)
DEVICE_TYPE_CODE_TO_FAMILY: dict[int, InverterFamily] = {
    # EG4 Off-Grid Series (12000XP, 6000XP)
    DEVICE_TYPE_CODE_SNA: InverterFamily.EG4_OFFGRID,
    # 6000XP variant reporting type code 38 (field-confirmed, GH eg4_web_monitor#222)
    DEVICE_TYPE_CODE_SNA_6000XP: InverterFamily.EG4_OFFGRID,
    DEVICE_TYPE_CODE_SNA_12000XP: InverterFamily.EG4_OFFGRID,
    # EG4 Hybrid Series (18kPV, 12kPV, FlexBOSS21, FlexBOSS18)
    DEVICE_TYPE_CODE_PV_SERIES: InverterFamily.EG4_HYBRID,  # 18KPV, 12kPV
    DEVICE_TYPE_CODE_FLEXBOSS: InverterFamily.EG4_HYBRID,  # FlexBOSS21, FlexBOSS18
    # Luxpower Series (LXP-EU, LXP-LB-BR, LXP-LV - all use same register maps)
    DEVICE_TYPE_CODE_LXP_GEN2: InverterFamily.LXP,  # GEN-LB-EU (GH #612)
    DEVICE_TYPE_CODE_LXP_EU: InverterFamily.LXP,  # LXP-EU 12K
    DEVICE_TYPE_CODE_LXP_LB: InverterFamily.LXP,  # LXP-LB Series (US, Brazil)
    DEVICE_TYPE_CODE_LXP_LB_EU_12K: InverterFamily.LXP,  # LXP-LB-EU 12K (FAAB-2A2B)
    # Add more mappings as devices are discovered
    # Note: GridBOSS (DEVICE_TYPE_CODE_GRIDBOSS=50) uses API deviceType=9 and is
    # handled separately as a MID (Main Interconnect Device) controller
}


# Representative device type code per family, used by ``InverterFeatures.from_family``
# when a caller has only a family name (for example a stored configuration that
# predates device-type-code capture).  Only families whose capabilities are
# unambiguous from the family alone are listed here.  Families that require the
# device type code to disambiguate — notably ``LXP`` (EU is three-phase, LB is
# split-phase) — are intentionally absent, so ``from_family`` returns ``None`` for
# them and the caller applies a conservative fallback.
_FAMILY_REPRESENTATIVE_DEVICE_TYPE_CODE: dict[InverterFamily, int] = {
    InverterFamily.EG4_OFFGRID: DEVICE_TYPE_CODE_SNA,
    InverterFamily.EG4_HYBRID: DEVICE_TYPE_CODE_PV_SERIES,
}


# Known feature sets by model family
# These represent the default capabilities for each family
FAMILY_DEFAULT_FEATURES: dict[InverterFamily, dict[str, bool]] = {
    InverterFamily.EG4_OFFGRID: {
        # EG4 Off-Grid Series (12000XP, 6000XP) - no grid sellback
        "split_phase": True,
        "off_grid_capable": True,
        "discharge_recovery_hysteresis": True,  # HOLD_DISCHG_RECOVERY_LAG_SOC/VOLT
        "quick_charge_minute": True,  # SNA_HOLD_QUICK_CHARGE_MINUTE
        "three_phase_capable": False,
        "parallel_support": False,  # Single inverter typically
        "volt_watt_curve": False,
        # GRID peak shaving needs grid-parallel operation (cap grid import by
        # blending battery output) — the SNA platform is bypass-or-invert with
        # no sellback/blending.  Field data agrees: stock SNA12K-US cloud dump
        # has FUNC_GEN_PEAK_SHAVING=True (the generator-overload variant the
        # platform actually uses) with FUNC_GRID_PEAK_SHAVING=False, and the
        # 6000XP capture in eg4_web_monitor #222 also reads False.  The True
        # default here dated to the original v0.4.0 feature-table bulk fill,
        # not hardware evidence (adjudicated in eg4_web_monitor PR #220 /
        # issue #197 follow-up).
        "grid_peak_shaving": False,
        "drms_support": False,
    },
    InverterFamily.EG4_HYBRID: {
        # EG4 Hybrid Series (18kPV, 12kPV, FlexBOSS) - grid-tied with sellback
        # US markets use split-phase L1/L2 registers (127-128, 140-141)
        # R/S/T registers (17-19, 20-22) contain garbage on US split-phase installations
        "split_phase": True,
        "off_grid_capable": True,
        "discharge_recovery_hysteresis": False,
        "quick_charge_minute": False,
        "three_phase_capable": False,
        "parallel_support": True,
        "volt_watt_curve": True,
        "grid_peak_shaving": True,
        "drms_support": True,
    },
    InverterFamily.LXP: {
        # Luxpower Series (LXP-EU, LXP-LB-BR, LXP-LV) - all use same register maps
        # Feature availability varies by model but register layout is identical
        "split_phase": False,
        "off_grid_capable": True,
        "discharge_recovery_hysteresis": False,
        "quick_charge_minute": False,
        "three_phase_capable": True,  # Some models support 3-phase
        "parallel_support": True,
        "volt_watt_curve": True,  # Some models support volt-watt
        "grid_peak_shaving": True,
        "drms_support": True,  # Some models support DRMS
        "eu_grid_compliance": True,
    },
    InverterFamily.UNKNOWN: {
        # Conservative defaults for unknown models
        "split_phase": False,
        "off_grid_capable": True,
        "discharge_recovery_hysteresis": False,
        "quick_charge_minute": False,
        "three_phase_capable": False,
        "parallel_support": False,
        "volt_watt_curve": False,
        "grid_peak_shaving": False,
        "drms_support": False,
    },
}


# Explicit, declarative PV (MPPT) string count per inverter model.
#
# This is the single, obvious source of truth: each inverter MODEL — keyed by
# its HOLD_DEVICE_TYPE_CODE — declares how many PV strings it has (0..n).
# Sensor/register creation is driven by this count: a 3-string model exposes
# pv1-3 only, a 0-string model (battery-only / AC-coupled-only) exposes none,
# and a hypothetical 5-string model would expose pv1-5.
#
# To support a new model's string count, add ONE line here.
#
# Values below are LIVE-CONFIRMED from production hardware:
#   - 18kPV          (DEVICE_TYPE_CODE_PV_SERIES) -> 3 strings
#   - FlexBOSS21/18  (DEVICE_TYPE_CODE_FLEXBOSS)   -> 3 strings
#
# Models WITHOUT an explicit entry here fall back to the count implied by their
# Modbus register set (``pv_string_count_for_model`` counts pvN_voltage
# registers present in ``registers_for_model``).  This guarantees existing
# pv1-3 behavior never regresses for any unconfirmed model.  When a model's
# real string count is confirmed, add it here (see TODOs) — that is the
# maintainable, no-guessing path.
DEVICE_TYPE_CODE_PV_STRING_COUNT: dict[int, int] = {
    DEVICE_TYPE_CODE_PV_SERIES: 3,  # 18kPV (live-confirmed); 12kPV: see below
    DEVICE_TYPE_CODE_FLEXBOSS: 3,  # FlexBOSS21, FlexBOSS18 (live-confirmed)
    DEVICE_TYPE_CODE_LXP_LB_EU_12K: 3,  # PV_STRING_COUNT from portal and Modbus data
    # TODO(confirm): DEVICE_TYPE_CODE_SNA pv_string_count (EG4 12000XP/6000XP).
    # TODO(confirm): DEVICE_TYPE_CODE_LXP_EU / DEVICE_TYPE_CODE_LXP_LB counts.
    # Until confirmed, these use the register-derived fallback (currently 3).
}

# Models whose count differs from others with the same device type code, by
# device type code and power rating (HOLD_MODEL).
POWER_RATING_PV_STRING_COUNT: dict[tuple[int, int], int] = {
    (DEVICE_TYPE_CODE_PV_SERIES, 2): 2,  # 12kPV (EG4 spec sheet: 2 MPPTs, 2 inputs each)
}


@dataclass
class InverterModelInfo:
    """Model information from HOLD_MODEL register and API-decoded fields.

    The HOLD_MODEL register (registers 0-1) contains a bitfield with
    hardware configuration information. The API decodes this bitfield
    and returns individual fields like HOLD_MODEL_lithiumType, etc.

    This class stores either:
    1. API-decoded fields (preferred, from parameters like HOLD_MODEL_*)
    2. Raw value for reference (bit layout varies by firmware)

    Example raw values:
        - SNA12K-US: 0x90AC1 (592577)
        - 18KPV: 0x986C0 (624320)
        - LXP-EU 12K: 0x19AC0 (105152)
    """

    # Raw model value (32-bit from registers 0-1)
    raw_value: int = 0

    # Decoded fields (from API HOLD_MODEL_* parameters)
    battery_type: int = 0  # 0=Lead-acid, 1=Lithium primary, 2=Hybrid
    lead_acid_type: int = 0  # Lead-acid battery subtype
    lithium_type: int = 0  # Lithium battery protocol (1-6+)
    measurement: int = 0  # Measurement unit type
    meter_brand: int = 0  # CT meter brand
    meter_type: int = 0  # CT meter type
    power_rating: int = 0  # Power rating code from bits 5-7 of low byte or Cloud API
    rule: int = 0  # Grid compliance rule
    rule_mask: int = 0  # Grid compliance mask
    us_version: bool = False  # True for US market, False for EU/other
    wireless_meter: bool = False  # True if wireless CT meter

    @classmethod
    def from_raw(cls, raw_value: int) -> InverterModelInfo:
        """Create InverterModelInfo with just the raw value.

        Note: The raw value bit layout varies by firmware version, so
        individual fields will remain at defaults. Use from_parameters()
        when API-decoded fields are available.

        Args:
            raw_value: Raw 32-bit value from HOLD_MODEL register

        Returns:
            InverterModelInfo with raw_value set
        """
        return cls(raw_value=raw_value)

    @classmethod
    def from_registers(cls, reg0: int, reg1: int) -> InverterModelInfo:
        """Create InverterModelInfo from raw Modbus holding registers 0-1.

        Extracts power_rating from the register bitfield to match the Cloud
        API's HOLD_MODEL_powerRating decomposition. The base rating occupies
        bits 5-7 of the low byte of reg0; bit 8 of reg1 adds an offset of 8
        (set for FlexBOSS family: FB21=8, FB18=9).

        Verified against 13 devices across all families (18kPV, 12kPV,
        FlexBOSS21, FlexBOSS18, SNA 12KUS, LXP-EU, LXP-US, GridBOSS).

        Args:
            reg0: Holding register 0 (HOLD_MODEL low word).
            reg1: Holding register 1 (HOLD_MODEL high word).

        Returns:
            InverterModelInfo with raw_value and power_rating populated.
        """
        raw_value = (reg1 << 16) | reg0
        # Base rating from bits 5-7 of the low byte of reg0.
        # Must mask to low byte first — higher bits encode other fields.
        power_rating = ((reg0 & 0xFF) >> 5) & 0x7
        # Bit 8 of reg1 adds 8 (FlexBOSS family offset).
        if reg1 & 0x100:
            power_rating += 8
        return cls(raw_value=raw_value, power_rating=power_rating)

    @classmethod
    def from_parameters(cls, params: dict[str, int | str | bool]) -> InverterModelInfo:
        """Create InverterModelInfo from API-decoded parameters.

        The API returns individual HOLD_MODEL_* fields that are already
        decoded from the raw register value.

        Args:
            params: Dictionary containing HOLD_MODEL_* parameters

        Returns:
            InverterModelInfo with all fields populated
        """

        def get_int(key: str, default: int = 0) -> int:
            val = params.get(key, default)
            if isinstance(val, str):
                try:
                    return int(val)
                except ValueError:
                    return default
            return int(val) if val is not None else default

        def get_bool(key: str, default: bool = False) -> bool:
            val = params.get(key, default)
            if isinstance(val, str):
                return val.lower() in ("1", "true", "yes")
            return bool(val) if val is not None else default

        # Parse raw HOLD_MODEL value
        hold_model = params.get("HOLD_MODEL", "0x0")
        if isinstance(hold_model, str) and hold_model.startswith("0x"):
            raw_value = int(hold_model, 16)
        elif isinstance(hold_model, str) and hold_model.isdigit():
            raw_value = int(hold_model)
        else:
            raw_value = int(hold_model) if hold_model else 0

        return cls(
            raw_value=raw_value,
            battery_type=get_int("HOLD_MODEL_batteryType"),
            lead_acid_type=get_int("HOLD_MODEL_leadAcidType"),
            lithium_type=get_int("HOLD_MODEL_lithiumType"),
            measurement=get_int("HOLD_MODEL_measurement"),
            meter_brand=get_int("HOLD_MODEL_meterBrand"),
            meter_type=get_int("HOLD_MODEL_meterType"),
            power_rating=get_int("HOLD_MODEL_powerRating"),
            rule=get_int("HOLD_MODEL_rule"),
            rule_mask=get_int("HOLD_MODEL_ruleMask"),
            us_version=get_bool("HOLD_MODEL_usVersion"),
            wireless_meter=get_bool("HOLD_MODEL_wirelessMeter"),
        )

    @property
    def power_rating_kw(self) -> int:
        """Get power rating in kilowatts (legacy mapping for EG4 Off-Grid series).

        Returns:
            Nominal power rating in kW, or 0 if unknown

        Note:
            Power rating codes are family-specific. This property uses the
            original EG4 Off-Grid (SNA) series mapping. For accurate power
            ratings across all families, use get_power_rating_kw() with
            the device type code.
        """
        # Original mapping for EG4 Off-Grid (SNA) series
        rating_map = {
            4: 6,  # 6kW
            5: 8,  # 8kW
            6: 12,  # 12kW
            7: 15,  # 15kW
            8: 18,  # 18kW
            9: 21,  # 21kW
        }
        return rating_map.get(self.power_rating, 0)

    def get_power_rating_kw(self, device_type_code: int) -> int:
        """Get power rating in kilowatts based on device family.

        Args:
            device_type_code: Value from HOLD_DEVICE_TYPE_CODE register

        Returns:
            Nominal power rating in kW, or 0 if unknown

        Note:
            Power rating codes are interpreted differently by device family:
            - EG4 Off-Grid (DEVICE_TYPE_CODE_SNA=54): 6=12kW, 8=18kW
            - EG4 6000XP (DEVICE_TYPE_CODE_SNA_6000XP=38): 6=6kW
            - PV Series (DEVICE_TYPE_CODE_PV_SERIES=2092): 2=12kW, 6=18kW
            - FlexBOSS (DEVICE_TYPE_CODE_FLEXBOSS=10284): 8=21kW, 9=18kW
            - LXP-LB (DEVICE_TYPE_CODE_LXP_LB=44): 4=10kW
        """
        if device_type_code == DEVICE_TYPE_CODE_LXP_GEN2:
            # No verified powerRating encoding for the reported 3.6K model.
            return 0

        if device_type_code == DEVICE_TYPE_CODE_LXP_LB_EU_12K:
            # EG4 portal reports 16 kW for code 8; this conflicts with the
            # owner's identification of the unit as an EG4 18kPV.
            return 16 if self.power_rating == 8 else 0

        # EG4 PV Series (12KPV, 18KPV)
        if device_type_code == DEVICE_TYPE_CODE_PV_SERIES:
            pv_rating_map = {2: 12, 6: 18}
            return pv_rating_map.get(self.power_rating, 0)

        # EG4 FlexBOSS Series
        if device_type_code == DEVICE_TYPE_CODE_FLEXBOSS:
            flexboss_rating_map = {8: 21, 9: 18}
            return flexboss_rating_map.get(self.power_rating, 0)

        # LXP-LB Series (LXP-US 8-10K, LXP-LB-BR)
        # power_rating=4 confirmed as 10kW from real device data (HOLD_MODEL=0x99A85)
        if device_type_code == DEVICE_TYPE_CODE_LXP_LB:
            lxp_lb_rating_map = {4: 10}
            return lxp_lb_rating_map.get(self.power_rating, 0)

        if device_type_code == DEVICE_TYPE_CODE_SNA_PRO_EU:
            # A single nameplate cannot establish a rating table or power limits.
            return 0

        if device_type_code == DEVICE_TYPE_CODE_SNA_6000XP and self.power_rating == 6:
            return 6

        # EG4 Off-Grid Series (SNA) and others - use default mapping
        return self.power_rating_kw

    @property
    def lithium_protocol_name(self) -> str:
        """Get lithium battery protocol name.

        Returns:
            Protocol name string
        """
        # Lithium type codes observed:
        # 1 = Standard lithium, 2 = EG4 protocol, 6 = EU protocol
        protocol_map = {
            0: "None",
            1: "Standard",
            2: "EG4",
            3: "Pylontech",
            4: "Growatt",
            5: "BYD",
            6: "EU Standard",
        }
        return protocol_map.get(self.lithium_type, f"Unknown ({self.lithium_type})")

    def get_model_name(self, device_type_code: int) -> str:
        """Get the specific model name based on device type code and power rating.

        Args:
            device_type_code: Value from HOLD_DEVICE_TYPE_CODE register

        Returns:
            Model name string (e.g., "12KPV", "18KPV", "FlexBOSS21")
        """
        if device_type_code == DEVICE_TYPE_CODE_SNA_PRO_EU:
            return "SNA PRO-EU 6.5K" if self.power_rating == 7 else "SNA PRO-EU"

        kw = self.get_power_rating_kw(device_type_code)

        # EG4 PV Series
        if device_type_code == DEVICE_TYPE_CODE_PV_SERIES:
            pv_models = {2: "12KPV", 6: "18KPV"}
            return pv_models.get(self.power_rating, f"PV-{kw}K" if kw else "PV-Unknown")

        # EG4 FlexBOSS Series
        if device_type_code == DEVICE_TYPE_CODE_FLEXBOSS:
            flexboss_models = {8: "FlexBOSS21", 9: "FlexBOSS18"}
            return flexboss_models.get(
                self.power_rating, f"FlexBOSS{kw}" if kw else "FlexBOSS-Unknown"
            )

        # EG4 Off-Grid Series (54 = SNA12K/12000XP/6000XP, 38 = 6000XP variant)
        if device_type_code in (
            DEVICE_TYPE_CODE_SNA,
            DEVICE_TYPE_CODE_SNA_6000XP,
            DEVICE_TYPE_CODE_SNA_12000XP,
        ):
            return f"EG4-{kw}KXP" if kw else "EG4-XP"

        if device_type_code == DEVICE_TYPE_CODE_LXP_GEN2:
            return "GEN-LB-EU"

        if device_type_code == DEVICE_TYPE_CODE_LXP_LB_EU_12K:
            return "LXP-LB-EU 12K"

        # Luxpower EU Series
        if device_type_code == DEVICE_TYPE_CODE_LXP_EU:
            return f"LXP-EU-{kw}K" if kw else "LXP-EU"

        # Luxpower LB Series (Low-voltage Battery) - US or non-US variants
        if device_type_code == DEVICE_TYPE_CODE_LXP_LB:
            region = "-US" if self.us_version else ""
            return f"LXP-LB{region}-{kw}K" if kw else f"LXP-LB{region}"

        # GridBOSS
        if device_type_code == DEVICE_TYPE_CODE_GRIDBOSS:
            return "GridBOSS"

        return f"Unknown-{device_type_code}"


@dataclass
class InverterFeatures:
    """Detected inverter feature capabilities.

    This class tracks which features are available on a specific inverter,
    determined through a combination of:
    - Device type code (HOLD_DEVICE_TYPE_CODE register)
    - Model family lookup
    - Runtime parameter probing

    All feature flags default to False (conservative approach).
    """

    # Device identification
    device_type_code: int = 0
    model_family: InverterFamily = InverterFamily.UNKNOWN
    model_info: InverterModelInfo = field(default_factory=InverterModelInfo)

    # Grid configuration
    grid_type: GridType = GridType.UNKNOWN

    # PV (MPPT) input string count.  Explicit per-model value (0..n) that
    # drives PV sensor/register creation.  Default 3 — the residential norm.
    # Set from DEVICE_TYPE_CODE_PV_STRING_COUNT, else the register-derived
    # fallback (see ``from_device_type_code``).
    pv_string_count: int = 3

    # Hardware capabilities
    split_phase: bool = False  # Split-phase grid (US 120V/240V)
    three_phase_capable: bool = False  # Three-phase grid support
    off_grid_capable: bool = True  # Off-grid/EPS mode support
    parallel_support: bool = False  # Multi-inverter parallel operation

    # Control features
    discharge_recovery_hysteresis: bool = False  # SOC/Volt hysteresis on recovery
    quick_charge_minute: bool = False  # SNA quick charge minute setting
    volt_watt_curve: bool = False  # Volt-Watt curve support
    grid_peak_shaving: bool = False  # Grid peak shaving support
    drms_support: bool = False  # DRMS (demand response) support
    eu_grid_compliance: bool = False  # EU grid compliance features

    # Runtime-detected capabilities (probed from actual registers)
    has_sna_registers: bool = False  # SNA-specific registers present
    has_pv_series_registers: bool = False  # PV series registers present

    @classmethod
    def from_device_type_code(cls, device_type_code: int) -> InverterFeatures:
        """Create features instance from device type code.

        Args:
            device_type_code: Value from HOLD_DEVICE_TYPE_CODE register

        Returns:
            InverterFeatures with family defaults applied
        """
        family = DEVICE_TYPE_CODE_TO_FAMILY.get(device_type_code, InverterFamily.UNKNOWN)
        unknown_defaults = FAMILY_DEFAULT_FEATURES[InverterFamily.UNKNOWN]
        defaults = FAMILY_DEFAULT_FEATURES.get(family, unknown_defaults)

        features = cls(
            device_type_code=device_type_code,
            model_family=family,
        )

        # Apply family defaults
        for key, value in defaults.items():
            if hasattr(features, key):
                setattr(features, key, value)

        # PV string count resolution (in priority order):
        #   1. explicit DEVICE_TYPE_CODE_PV_STRING_COUNT entry (authoritative,
        #      live-confirmed per model) — used if present.
        #   2. register-derived count (pv_string_count_for_model) — used only
        #      when it is >0, i.e. the family has a real Modbus register model.
        #      This keeps existing pv1-3 behavior for any unconfirmed but
        #      register-modeled family.
        #   3. otherwise the family is genuinely UNKNOWN (no register model,
        #      register count == 0) — keep the dataclass default of 3 (the
        #      conservative pv1-3 set) so pv1-3 always work (no regression).
        explicit_count = DEVICE_TYPE_CODE_PV_STRING_COUNT.get(device_type_code)
        if explicit_count is not None:
            features.pv_string_count = explicit_count
        else:
            register_count = pv_string_count_for_model(family.value)
            if register_count > 0:
                features.pv_string_count = register_count
            # else: register count is 0 (UNKNOWN family, no register model) —
            # leave the dataclass default (3) untouched per rule 3 above.

        # #760 identifies the EPS layout only. Do not assign an XP register
        # family or grant its controls based on an SNA portal page.
        if device_type_code == DEVICE_TYPE_CODE_SNA_PRO_EU:
            features.grid_type = GridType.SINGLE_PHASE
            return features

        # Set grid type based on family
        if family in (InverterFamily.EG4_OFFGRID, InverterFamily.EG4_HYBRID):
            # EG4 inverters in US markets use split-phase (120V/240V)
            features.grid_type = GridType.SPLIT_PHASE
        elif family == InverterFamily.LXP:
            if device_type_code in (
                DEVICE_TYPE_CODE_LXP_LB,
                DEVICE_TYPE_CODE_LXP_LB_EU_12K,
            ):
                # Both codes have split-phase L1/L2 voltage readings.
                features.grid_type = GridType.SPLIT_PHASE
                features.split_phase = True
                features.three_phase_capable = False
            else:
                features.grid_type = GridType.SINGLE_PHASE

        return features

    def apply_power_rating(self, model_info: InverterModelInfo) -> None:
        """Correct the PV string count of a model that only its rating identifies.

        Args:
            model_info: Decoded HOLD_MODEL. A rating that was not read (0)
                changes nothing.
        """
        key = (self.device_type_code, model_info.power_rating)
        self.pv_string_count = POWER_RATING_PV_STRING_COUNT.get(key, self.pv_string_count)

    @classmethod
    def from_family(
        cls,
        family: InverterFamily,
        device_type_code: int | None = None,
    ) -> InverterFeatures | None:
        """Create a features instance from a model family.

        :meth:`from_device_type_code` is the authoritative entry point and should
        be preferred whenever a device type code is known. This family-based
        helper exists for callers that only have a family name (for example a
        stored configuration that predates device-type-code capture) and need the
        family-default capability set without reading registers.

        Resolution order:

        1. If ``device_type_code`` is provided and maps to ``family``, delegate to
           :meth:`from_device_type_code` (fully authoritative).
        2. Otherwise, for families whose capabilities are unambiguous from the
           family alone (``EG4_OFFGRID``, ``EG4_HYBRID``), build from the
           family-representative device type code so grid type, phase flags and
           PV string count are correct.
        3. Otherwise the family cannot be resolved to a definite capability set —
           either it needs a device type code to disambiguate (``LXP``: EU is
           three-phase, LB is split-phase) or it is ``UNKNOWN`` — and ``None`` is
           returned so the caller can apply a conservative fallback.

        Args:
            family: Inverter model family.
            device_type_code: Optional device type code from
                HOLD_DEVICE_TYPE_CODE. Used directly when it maps to ``family``;
                a mismatched or absent code falls back to the family-representative
                code.

        Returns:
            An :class:`InverterFeatures` instance, or ``None`` when the family
            cannot be resolved without a device type code.

        Example:
            >>> InverterFeatures.from_family(InverterFamily.EG4_HYBRID).split_phase
            True
            >>> InverterFeatures.from_family(InverterFamily.LXP) is None  # needs code
            True
            >>> InverterFeatures.from_family(InverterFamily.LXP, 44).split_phase
            True
        """
        if device_type_code == DEVICE_TYPE_CODE_SNA_PRO_EU:
            return cls.from_device_type_code(device_type_code)
        if (
            device_type_code is not None
            and DEVICE_TYPE_CODE_TO_FAMILY.get(device_type_code) == family
        ):
            return cls.from_device_type_code(device_type_code)

        representative = _FAMILY_REPRESENTATIVE_DEVICE_TYPE_CODE.get(family)
        if representative is not None:
            return cls.from_device_type_code(representative)

        return None


def get_inverter_family(device_type_code: int) -> InverterFamily:
    """Get inverter family from device type code.

    Args:
        device_type_code: Value from HOLD_DEVICE_TYPE_CODE register

    Returns:
        InverterFamily enum value
    """
    return DEVICE_TYPE_CODE_TO_FAMILY.get(device_type_code, InverterFamily.UNKNOWN)


def get_family_features(family: InverterFamily) -> dict[str, bool]:
    """Get default feature set for a model family.

    Args:
        family: InverterFamily enum value

    Returns:
        Dictionary of feature name to enabled status
    """
    unknown_defaults = FAMILY_DEFAULT_FEATURES[InverterFamily.UNKNOWN]
    return FAMILY_DEFAULT_FEATURES.get(family, unknown_defaults).copy()
