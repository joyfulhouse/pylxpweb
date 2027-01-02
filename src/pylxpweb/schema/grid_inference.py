"""Corroborated grid phase, nominal voltage, and frequency inference.

Combines coarse geographic/location priors (ISO-2 country code or IANA timezone
from Home Assistant) with live inverter AC register readings (``I12-I15``,
``I193-I194``, ``I20-I22``, ``I127-I128``, ``I113`` parallel config) while
explicitly handling mixed-voltage countries such as Brazil (``BR``, 60 Hz with
127 V / 220 V split-phase, 127 V or 220 V single-phase, and 127/220 V or
220/380 V three-phase).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pylxpweb.devices.inverters._features import GridType


@dataclass(frozen=True, slots=True)
class RegionGridProfile:
    """Regional electrical grid prior for one ISO 3166-1 alpha-2 country."""

    country_code: str
    default_grid_type: GridType
    allowed_grid_types: frozenset[GridType]
    nominal_voltages_v: tuple[int, ...]
    nominal_frequencies_hz: tuple[int, ...]
    mixed_voltage: bool = False
    notes: str = ""


@dataclass(frozen=True, slots=True)
class RegisterGridReadings:
    """Live inverter voltage/frequency measurements used to corroborate grid type."""

    grid_voltage_r: float | None = None  # I12 (V)
    grid_voltage_s: float | None = None  # I13 (V)
    grid_voltage_t: float | None = None  # I14 (V)
    grid_l1_voltage: float | None = None  # I193 (V, split-phase L1-N)
    grid_l2_voltage: float | None = None  # I194 (V, split-phase L2-N)
    grid_frequency: float | None = None  # I15 (Hz)
    eps_voltage_r: float | None = None  # I20 (V)
    eps_voltage_s: float | None = None  # I21 (V)
    eps_voltage_t: float | None = None  # I22 (V)
    eps_l1_voltage: float | None = None  # I127 (V)
    eps_l2_voltage: float | None = None  # I128 (V)
    eps_frequency: float | None = None  # I23 (Hz)
    parallel_master_slave: int = 0  # I113 bits 0-1 (3 = three-phase master)


@dataclass(frozen=True, slots=True)
class GridInferenceResult:
    """Corroborated grid configuration inferred from location + live registers."""

    grid_type: GridType
    nominal_voltage_v: int | None
    nominal_frequency_hz: int | None
    country_code: str | None
    mixed_voltage_region: bool
    confidence: Literal["high", "medium", "low"]
    source: Literal[
        "user_override",
        "registers_corroborated",
        "registers_only",
        "location_prior",
        "device_default",
    ]
    corroborated: bool
    disagreement_note: str | None = None


_SPLIT_AND_SINGLE_AND_THREE = frozenset(
    {GridType.SPLIT_PHASE, GridType.SINGLE_PHASE, GridType.THREE_PHASE}
)
_SPLIT_AND_THREE = frozenset({GridType.SPLIT_PHASE, GridType.THREE_PHASE})
_SINGLE_AND_THREE = frozenset({GridType.SINGLE_PHASE, GridType.THREE_PHASE})


# Canonical regional grid priors (ISO 3166-1 alpha-2).
REGION_GRID_PROFILES: dict[str, RegionGridProfile] = {
    # North America & split-phase 60 Hz 120/240 V regions
    **{
        code: RegionGridProfile(
            country_code=code,
            default_grid_type=GridType.SPLIT_PHASE,
            allowed_grid_types=_SPLIT_AND_SINGLE_AND_THREE,
            nominal_voltages_v=(120, 240, 208),
            nominal_frequencies_hz=(60,),
            mixed_voltage=False,
            notes="120/240 V split-phase (or 120/208 V three-phase), 60 Hz",
        )
        for code in ("US", "CA", "MX", "PR", "BS", "DO", "PA", "TW")
    },
    # Brazil: explicitly mixed-voltage (127 V & 220 V monofásico, 127/220 V bifásico,
    # 127/220 V or 220/380 V trifásico), all 60 Hz.
    "BR": RegionGridProfile(
        country_code="BR",
        default_grid_type=GridType.SINGLE_PHASE,
        allowed_grid_types=_SPLIT_AND_SINGLE_AND_THREE,
        nominal_voltages_v=(127, 220, 240, 380),
        nominal_frequencies_hz=(60,),
        mixed_voltage=True,
        notes=(
            "Brazil uses both 127 V and 220 V (single-phase 127/220 V, "
            "split-phase 127/220 V, and three-phase 220/380 V) at 60 Hz"
        ),
    ),
    # Japan: 100/200 V split-phase/single-phase, 50 Hz (East) & 60 Hz (West)
    "JP": RegionGridProfile(
        country_code="JP",
        default_grid_type=GridType.SPLIT_PHASE,
        allowed_grid_types=_SPLIT_AND_SINGLE_AND_THREE,
        nominal_voltages_v=(100, 200),
        nominal_frequencies_hz=(50, 60),
        mixed_voltage=True,
        notes="Japan uses 100/200 V with 50 Hz (East) and 60 Hz (West)",
    ),
    # Other mixed-voltage 60 Hz Americas / Middle East / Asia regions
    **{
        code: RegionGridProfile(
            country_code=code,
            default_grid_type=GridType.SPLIT_PHASE,
            allowed_grid_types=_SPLIT_AND_SINGLE_AND_THREE,
            nominal_voltages_v=(120, 220, 240),
            nominal_frequencies_hz=(60,),
            mixed_voltage=True,
            notes="Mixed 120/220/240 V 60 Hz region; corroborate with live registers",
        )
        for code in ("CO", "VE", "PE", "EC", "PH", "SA", "CR", "GT", "HN", "NI", "SV")
    },
    # South Korea: 220/380 V 60 Hz
    "KR": RegionGridProfile(
        country_code="KR",
        default_grid_type=GridType.SINGLE_PHASE,
        allowed_grid_types=_SINGLE_AND_THREE,
        nominal_voltages_v=(220, 380),
        nominal_frequencies_hz=(60,),
        mixed_voltage=False,
        notes="220/380 V 60 Hz",
    ),
    # Europe, UK, Australia, NZ, South Africa, India, China, SEA (230/400 V or 220/380 V 50 Hz)
    **{
        code: RegionGridProfile(
            country_code=code,
            default_grid_type=GridType.SINGLE_PHASE,
            allowed_grid_types=_SINGLE_AND_THREE,
            nominal_voltages_v=(230, 400),
            nominal_frequencies_hz=(50,),
            mixed_voltage=False,
            notes="230/400 V 50 Hz",
        )
        for code in (
            "GB",
            "UK",
            "DE",
            "FR",
            "ES",
            "IT",
            "NL",
            "BE",
            "PL",
            "SE",
            "NO",
            "FI",
            "DK",
            "AT",
            "CH",
            "IE",
            "PT",
            "CZ",
            "GR",
            "RO",
            "HU",
            "AU",
            "NZ",
            "ZA",
            "IN",
            "SG",
            "HK",
            "MY",
            "AE",
            "IL",
            "NG",
            "KE",
            "AR",
            "CL",
            "UY",
        )
    },
    "CN": RegionGridProfile(
        country_code="CN",
        default_grid_type=GridType.SINGLE_PHASE,
        allowed_grid_types=_SINGLE_AND_THREE,
        nominal_voltages_v=(220, 380),
        nominal_frequencies_hz=(50,),
        mixed_voltage=False,
        notes="220/380 V 50 Hz",
    ),
}

# Lightweight offline IANA timezone -> ISO-2 country map when HA country is unset.
_TIMEZONE_TO_COUNTRY: dict[str, str] = {
    "America/New_York": "US",
    "America/Chicago": "US",
    "America/Denver": "US",
    "America/Los_Angeles": "US",
    "America/Phoenix": "US",
    "America/Anchorage": "US",
    "Pacific/Honolulu": "US",
    "America/Toronto": "CA",
    "America/Vancouver": "CA",
    "America/Edmonton": "CA",
    "America/Halifax": "CA",
    "America/Mexico_City": "MX",
    "America/Sao_Paulo": "BR",
    "America/Fortaleza": "BR",
    "America/Recife": "BR",
    "America/Bahia": "BR",
    "America/Manaus": "BR",
    "America/Belem": "BR",
    "America/Cuiaba": "BR",
    "America/Campo_Grande": "BR",
    "America/Porto_Velho": "BR",
    "America/Rio_Branco": "BR",
    "America/Bogota": "CO",
    "America/Lima": "PE",
    "America/Caracas": "VE",
    "America/Santiago": "CL",
    "America/Argentina/Buenos_Aires": "AR",
    "Europe/London": "GB",
    "Europe/Berlin": "DE",
    "Europe/Paris": "FR",
    "Europe/Madrid": "ES",
    "Europe/Rome": "IT",
    "Europe/Amsterdam": "NL",
    "Europe/Brussels": "BE",
    "Europe/Warsaw": "PL",
    "Europe/Stockholm": "SE",
    "Europe/Oslo": "NO",
    "Europe/Helsinki": "FI",
    "Europe/Zurich": "CH",
    "Europe/Vienna": "AT",
    "Europe/Dublin": "IE",
    "Europe/Lisbon": "PT",
    "Australia/Sydney": "AU",
    "Australia/Melbourne": "AU",
    "Australia/Brisbane": "AU",
    "Australia/Perth": "AU",
    "Pacific/Auckland": "NZ",
    "Africa/Johannesburg": "ZA",
    "Asia/Tokyo": "JP",
    "Asia/Seoul": "KR",
    "Asia/Shanghai": "CN",
    "Asia/Taipei": "TW",
    "Asia/Manila": "PH",
    "Asia/Singapore": "SG",
    "Asia/Kolkata": "IN",
    "Asia/Riyadh": "SA",
    "Asia/Dubai": "AE",
}


def country_from_timezone(time_zone: str | None) -> str | None:
    """Resolve an ISO-2 country code from an IANA timezone name when possible."""
    if not time_zone:
        return None
    tz = time_zone.strip()
    if tz in _TIMEZONE_TO_COUNTRY:
        return _TIMEZONE_TO_COUNTRY[tz]
    # Prefix heuristics for US/Canada/Australia/Brazil
    if tz.startswith("US/"):
        return "US"
    if tz.startswith("Canada/"):
        return "CA"
    if tz.startswith("Brazil/"):
        return "BR"
    if tz.startswith("Australia/"):
        return "AU"
    return None


def get_region_grid_profile(
    *,
    country_code: str | None = None,
    time_zone: str | None = None,
) -> RegionGridProfile | None:
    """Look up the regional grid profile from country code or timezone fallback."""
    code = country_code.strip().upper() if country_code and country_code.strip() else None
    if code is None:
        code = country_from_timezone(time_zone)
    if code is None:
        return None
    return REGION_GRID_PROFILES.get(code)


def _snap_nominal_voltage(
    measured_v: float,
    *,
    region: RegionGridProfile | None,
    grid_type: GridType,
) -> int:
    """Snap a measured RMS voltage to the nearest plausible nominal standard."""
    candidates: tuple[int, ...]
    if region is not None and region.nominal_voltages_v:
        candidates = region.nominal_voltages_v
    elif grid_type == GridType.SPLIT_PHASE:
        candidates = (240, 220, 200)
    else:
        candidates = (100, 120, 127, 208, 220, 230, 240, 380, 400)

    # For three-phase, measured R/S/T is line-to-neutral (~127V/220V/230V) or line-to-line
    if measured_v < 150.0:
        low_cands = [v for v in candidates if v <= 150]
        if low_cands:
            return min(low_cands, key=lambda c: abs(c - measured_v))
        return 127 if (region and region.country_code == "BR") else 120

    high_cands = [v for v in candidates if 180 <= v <= 265]
    if high_cands:
        return min(high_cands, key=lambda c: abs(c - measured_v))
    return min(candidates, key=lambda c: abs(c - measured_v))


def _infer_from_registers(
    readings: RegisterGridReadings | None,
    region: RegionGridProfile | None,
) -> tuple[GridType | None, int | None, int | None]:
    """Infer ``(grid_type, nominal_voltage_v, nominal_frequency_hz)`` from live registers."""
    if readings is None:
        return None, None, None

    # Frequency detection (prefer live AC grid freq, fall back to EPS freq)
    freq_hz: int | None = None
    for raw_f in (readings.grid_frequency, readings.eps_frequency):
        if raw_f is not None and 45.0 <= raw_f <= 55.0:
            freq_hz = 50
            break
        if raw_f is not None and 55.0 < raw_f <= 65.0:
            freq_hz = 60
            break

    # Three-phase: parallel role=3 OR all three grid/EPS phases R, S, T active (>= 80 V)
    vr = readings.grid_voltage_r or 0.0
    vs = readings.grid_voltage_s or 0.0
    vt = readings.grid_voltage_t or 0.0
    er = readings.eps_voltage_r or 0.0
    es = readings.eps_voltage_s or 0.0
    et = readings.eps_voltage_t or 0.0

    if readings.parallel_master_slave == 3 or (vr >= 80.0 and vs >= 80.0 and vt >= 80.0):
        ref_v = (vr + vs + vt) / 3.0 if vr >= 80.0 else (er if er >= 80.0 else 0.0)
        nom_v = (
            _snap_nominal_voltage(ref_v, region=region, grid_type=GridType.THREE_PHASE)
            if ref_v >= 80.0
            else None
        )
        return GridType.THREE_PHASE, nom_v, freq_hz
    if er >= 80.0 and es >= 80.0 and et >= 80.0:
        ref_v = (er + es + et) / 3.0
        nom_v = _snap_nominal_voltage(ref_v, region=region, grid_type=GridType.THREE_PHASE)
        return GridType.THREE_PHASE, nom_v, freq_hz

    # Split-phase: both L1-N and L2-N legs active in ~90-150 V (e.g. 120/120 US or 127/127 BR)
    l1 = readings.grid_l1_voltage or 0.0
    l2 = readings.grid_l2_voltage or 0.0
    if 85.0 <= l1 <= 155.0 and 85.0 <= l2 <= 155.0:
        ll = vr if vr >= 170.0 else (l1 + l2)
        nom_v = _snap_nominal_voltage(ll, region=region, grid_type=GridType.SPLIT_PHASE)
        return GridType.SPLIT_PHASE, nom_v, freq_hz

    el1 = readings.eps_l1_voltage or 0.0
    el2 = readings.eps_l2_voltage or 0.0
    if 85.0 <= el1 <= 155.0 and 85.0 <= el2 <= 155.0:
        ll = er if er >= 170.0 else (el1 + el2)
        nom_v = _snap_nominal_voltage(ll, region=region, grid_type=GridType.SPLIT_PHASE)
        return GridType.SPLIT_PHASE, nom_v, freq_hz

    # Single-phase: single active voltage on R/L1 with S/T inactive and no split legs
    active_v = vr if vr >= 80.0 else (er if er >= 80.0 else 0.0)
    if active_v >= 80.0 and vs < 40.0 and vt < 40.0:
        # Note: in pure split-phase regions (US/CA) some firmware omits L1/L2 regs while
        # reporting 240 V on vacr; treat 235-255 V in non-mixed split-phase countries as
        # inconclusive between split and single so the region/device prior can decide.
        if (
            region is not None
            and not region.mixed_voltage
            and region.default_grid_type == GridType.SPLIT_PHASE
            and (freq_hz is None or freq_hz in region.nominal_frequencies_hz)
            and 225.0 <= active_v <= 258.0
            and readings.grid_l1_voltage is None
            and readings.grid_l2_voltage is None
        ):
            nom_v = _snap_nominal_voltage(active_v, region=region, grid_type=GridType.SPLIT_PHASE)
            return None, nom_v, freq_hz

        nom_v = _snap_nominal_voltage(active_v, region=region, grid_type=GridType.SINGLE_PHASE)
        return GridType.SINGLE_PHASE, nom_v, freq_hz

    return None, None, freq_hz


def infer_grid_configuration(
    *,
    country_code: str | None = None,
    time_zone: str | None = None,
    readings: RegisterGridReadings | None = None,
    device_default_grid_type: GridType | None = None,
    user_override_grid_type: GridType | None = None,
) -> GridInferenceResult:
    """Corroborate HA location priors with live inverter register readings.

    Precedence:
    1. Explicit ``user_override_grid_type`` (always honored; still reports any
       register disagreement in ``disagreement_note``).
    2. Live AC register physics (3-phase R/S/T, split-phase L1/L2, or single-phase),
       corroborated against the regional profile.
    3. Regional prior + device default when grid registers are offline/unavailable
       (explicitly lowering confidence in mixed-voltage countries like Brazil).
    """
    region = get_region_grid_profile(country_code=country_code, time_zone=time_zone)
    resolved_country = (
        region.country_code
        if region is not None
        else (country_code.strip().upper() if country_code and country_code.strip() else None)
    )
    mixed = region.mixed_voltage if region is not None else False
    reg_grid, reg_volt, reg_freq = _infer_from_registers(readings, region)

    # 1. Explicit user override always wins
    if user_override_grid_type is not None and user_override_grid_type != GridType.UNKNOWN:
        disagreement: str | None = None
        if reg_grid is not None and reg_grid != user_override_grid_type:
            disagreement = (
                f"User selected {user_override_grid_type.value}, "
                f"but live registers indicate {reg_grid.value}"
            )
        return GridInferenceResult(
            grid_type=user_override_grid_type,
            nominal_voltage_v=reg_volt or (region.nominal_voltages_v[0] if region else None),
            nominal_frequency_hz=reg_freq or (region.nominal_frequencies_hz[0] if region else None),
            country_code=resolved_country,
            mixed_voltage_region=mixed,
            confidence="high",
            source="user_override",
            corroborated=(reg_grid == user_override_grid_type),
            disagreement_note=disagreement,
        )

    # 2. Live register readings detected a clear grid topology
    if reg_grid is not None:
        corroborated = False
        disagreement_note: str | None = None
        if region is not None:
            grid_ok = reg_grid in region.allowed_grid_types
            freq_ok = reg_freq is None or reg_freq in region.nominal_frequencies_hz
            if grid_ok and freq_ok:
                corroborated = True
            else:
                disagreement_note = (
                    f"HA location ({region.country_code}) expects "
                    f"{region.default_grid_type.value}/{region.nominal_frequencies_hz}Hz, "
                    f"but inverter reports {reg_grid.value}"
                    + (f"/{reg_freq}Hz" if reg_freq else "")
                )
        return GridInferenceResult(
            grid_type=reg_grid,
            nominal_voltage_v=reg_volt,
            nominal_frequency_hz=reg_freq or (region.nominal_frequencies_hz[0] if region else None),
            country_code=resolved_country,
            mixed_voltage_region=mixed,
            confidence="high" if corroborated or region is None else "medium",
            source="registers_corroborated" if corroborated else "registers_only",
            corroborated=corroborated,
            disagreement_note=disagreement_note,
        )

    # 3. No decisive grid topology from live registers -> combine location prior & device default
    if region is not None:
        # In mixed-voltage regions (e.g. Brazil), prefer region default unless a device
        # default already specifies a valid allowed type, and mark confidence="low" so UI prompts.
        if mixed:
            chosen = (
                device_default_grid_type
                if (
                    device_default_grid_type is not None
                    and device_default_grid_type != GridType.UNKNOWN
                    and device_default_grid_type in region.allowed_grid_types
                )
                else region.default_grid_type
            )
            return GridInferenceResult(
                grid_type=chosen,
                nominal_voltage_v=reg_volt or region.nominal_voltages_v[0],
                nominal_frequency_hz=reg_freq or region.nominal_frequencies_hz[0],
                country_code=resolved_country,
                mixed_voltage_region=True,
                confidence="low",
                source="location_prior",
                corroborated=False,
                disagreement_note=(
                    f"{region.country_code} uses mixed voltages {region.nominal_voltages_v} V; "
                    "confirm single-phase vs split-phase vs three-phase"
                ),
            )

        # Single-standard region: check if device default agrees or if region prior refines it
        if (
            device_default_grid_type is not None
            and device_default_grid_type != GridType.UNKNOWN
            and device_default_grid_type in region.allowed_grid_types
        ):
            return GridInferenceResult(
                grid_type=device_default_grid_type,
                nominal_voltage_v=reg_volt or region.nominal_voltages_v[0],
                nominal_frequency_hz=reg_freq or region.nominal_frequencies_hz[0],
                country_code=resolved_country,
                mixed_voltage_region=False,
                confidence="medium",
                source="location_prior",
                corroborated=(device_default_grid_type == region.default_grid_type),
            )
        return GridInferenceResult(
            grid_type=region.default_grid_type,
            nominal_voltage_v=reg_volt or region.nominal_voltages_v[0],
            nominal_frequency_hz=reg_freq or region.nominal_frequencies_hz[0],
            country_code=resolved_country,
            mixed_voltage_region=False,
            confidence="medium",
            source="location_prior",
            corroborated=False,
        )

    # 4. Neither registers nor HA location available -> fall back to device default
    fallback = (
        device_default_grid_type if device_default_grid_type is not None else GridType.UNKNOWN
    )
    return GridInferenceResult(
        grid_type=fallback,
        nominal_voltage_v=reg_volt,
        nominal_frequency_hz=reg_freq,
        country_code=resolved_country,
        mixed_voltage_region=False,
        confidence="low",
        source="device_default",
        corroborated=False,
    )
