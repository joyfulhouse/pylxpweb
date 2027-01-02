"""Profile resolution, composite device identification, and H7-H10 firmware parsing."""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

from pylxpweb.constants import (
    DEVICE_TYPE_CODE_GRIDBOSS,
    DEVICE_TYPE_CODE_LXP_LB,
    DEVICE_TYPE_CODE_SNA_PRO_EU,
)
from pylxpweb.devices.inverters._features import (
    DEVICE_TYPE_CODE_TO_FAMILY,
    GridType,
    InverterFamily,
)
from pylxpweb.schema.baseline import INVERTER_BASELINE, MID_BASELINE
from pylxpweb.schema.models import (
    Add,
    DeviceKind,
    DeviceOverride,
    DeviceProfile,
    FieldSpec,
    Overlay,
)
from pylxpweb.schema.overlays import OVERLAYS

_FW_LINE_RE = re.compile(r"^([A-Za-z]{4})")


@dataclass(frozen=True, slots=True)
class CompositeFingerprint:
    """Identity fallback when H19 is 0 or ambiguous (e.g. LXP 3.6K #767, type-44 FAAB #859)."""

    model_name: str
    family: InverterFamily
    grid_type: GridType
    pv_string_count: int
    h19: int
    fw_prefix: str
    h0: int | None = None
    h1: int | None = None


_COMPOSITE_FINGERPRINTS: tuple[CompositeFingerprint, ...] = (
    # LXP 3.6K (#767): H19=0, H0=6822, H1=1, AAAA-221D
    CompositeFingerprint(
        model_name="LXP 3.6K",
        family=InverterFamily.LXP,
        grid_type=GridType.SINGLE_PHASE,
        pv_string_count=2,
        h19=0,
        fw_prefix="AAAA",
        h0=6822,
        h1=1,
    ),
    # 18kPV reporting type code 44 (ODM=0 variant of 2092) on FAAB firmware (#728, #859)
    CompositeFingerprint(
        model_name="EG4 18kPV",
        family=InverterFamily.EG4_HYBRID,
        grid_type=GridType.SPLIT_PHASE,
        pv_string_count=3,
        h19=DEVICE_TYPE_CODE_LXP_LB,
        fw_prefix="FAAB",
    ),
    # Luxpower SNA PRO-EU 6.5K (#760): H19=16390, CHAA firmware
    CompositeFingerprint(
        model_name="SNA PRO-EU 6.5K",
        family=InverterFamily.EG4_OFFGRID,
        grid_type=GridType.SINGLE_PHASE,
        pv_string_count=2,
        h19=DEVICE_TYPE_CODE_SNA_PRO_EU,
        fw_prefix="CHAA",
    ),
)


def extract_firmware_line(firmware_version: str | None) -> str | None:
    """Return the 4-letter uppercase firmware line prefix (e.g. 'FAAB', 'CEAA')."""
    if not firmware_version:
        return None
    match = _FW_LINE_RE.match(firmware_version.strip())
    return match.group(1).upper() if match else None


# Firmware prefixes whose portal version string encodes 3 hex bytes:
# {H9_low:02X}{H9_high:02X}{H10_low:02X} (e.g. 6000XP ccaa-1E1515, 12000XP ceaa-000709).
_THREE_COMPONENT_PREFIXES: frozenset[str] = frozenset({"CCAA", "CEAA"})


@dataclass(frozen=True, slots=True)
class FirmwareVersionWords:
    """Decoded holding registers H7-H10 preserving all four version bytes."""

    prefix: str
    app_byte: int
    h9_low_byte: int
    param_byte: int
    h10_high_byte: int

    @property
    def standard_code(self) -> str:
        """Legacy 4-hex-digit code (``PREFIX-V1V2``)."""
        return f"{self.prefix}-{self.app_byte:02X}{self.param_byte:02X}"

    @property
    def extended_code(self) -> str:
        """Full 6-hex-digit code preserving H9 low byte (``PREFIX-V0V1V2``)."""
        return f"{self.prefix}-{self.h9_low_byte:02X}{self.app_byte:02X}{self.param_byte:02X}"

    @property
    def canonical_code(self) -> str:
        """Portal-matching firmware string for this prefix."""
        if self.prefix.upper() in _THREE_COMPONENT_PREFIXES and self.h9_low_byte != 0:
            return self.extended_code
        return self.standard_code


def decode_firmware_words(h7: int, h8: int, h9: int, h10: int) -> FirmwareVersionWords:
    """Decode H7-H10 into structured firmware version words without discarding bytes."""
    chars = bytes([h7 & 0xFF, (h7 >> 8) & 0xFF, h8 & 0xFF, (h8 >> 8) & 0xFF])
    prefix = chars.decode("ascii", errors="replace").strip("\x00 ")
    return FirmwareVersionWords(
        prefix=prefix,
        app_byte=(h9 >> 8) & 0xFF,
        h9_low_byte=h9 & 0xFF,
        param_byte=h10 & 0xFF,
        h10_high_byte=(h10 >> 8) & 0xFF,
    )


def parse_firmware_version_words(h7: int, h8: int, h9: int, h10: int) -> str:
    """Decode holding registers H7-H10 into a canonical firmware string.

    Preserves the low byte of H9 on 3-component channels (such as 6000XP
    ``ccaa-1E1515`` where H9=0x151E and H10=0x0115), while keeping standard
    4-hex-digit channels (such as ``FAAB-2525`` where H9=0x2503) compatible
    with portal version strings.
    """
    return decode_firmware_words(h7, h8, h9, h10).canonical_code


def _default_grid_and_pv(
    kind: DeviceKind, family: InverterFamily | None, type_code: int | None
) -> tuple[GridType, int]:
    if kind == DeviceKind.MID:
        return GridType.SPLIT_PHASE, 0
    if family == InverterFamily.EG4_OFFGRID:
        if type_code == DEVICE_TYPE_CODE_SNA_PRO_EU:
            return GridType.SINGLE_PHASE, 2
        return GridType.SPLIT_PHASE, 2
    if family == InverterFamily.EG4_HYBRID:
        return GridType.SPLIT_PHASE, 3
    if family == InverterFamily.LXP:
        if type_code in (44, 2060):
            return GridType.SPLIT_PHASE, 2
        return GridType.SINGLE_PHASE, 2
    return GridType.UNKNOWN, 2


def resolve_profile(
    *,
    kind: DeviceKind | None = None,
    family: InverterFamily | None = None,
    type_code: int | None = None,
    firmware_version: str | None = None,
    hold_model_words: tuple[int, int] | None = None,
    model_name: str | None = None,
    override: DeviceOverride | None = None,
    extra_overlays: tuple[Overlay, ...] = (),
) -> DeviceProfile:
    """Resolve a frozen ``DeviceProfile`` from baseline + matching overlays + user override.

    Memoized via an LRU cache keyed on all immutable inputs so repeated hot-path
    lookups avoid rebuilding the ~80-field baseline dictionary.
    """
    return _resolve_profile_cached(
        kind=kind,
        family=family,
        type_code=type_code,
        firmware_version=firmware_version,
        hold_model_words=hold_model_words,
        model_name=model_name,
        override=override,
        extra_overlays=extra_overlays,
    )


@lru_cache(maxsize=128)
def _resolve_profile_cached(
    *,
    kind: DeviceKind | None = None,
    family: InverterFamily | None = None,
    type_code: int | None = None,
    firmware_version: str | None = None,
    hold_model_words: tuple[int, int] | None = None,
    model_name: str | None = None,
    override: DeviceOverride | None = None,
    extra_overlays: tuple[Overlay, ...] = (),
) -> DeviceProfile:
    # Determine device kind first (H19 == 50 is always MID, never inverter)
    resolved_kind = kind
    if resolved_kind is None:
        resolved_kind = (
            DeviceKind.MID if type_code == DEVICE_TYPE_CODE_GRIDBOSS else DeviceKind.INVERTER
        )

    fw_line = extract_firmware_line(firmware_version)
    fw_norm = firmware_version.strip().upper() if firmware_version else None
    identity_source = "registers"

    resolved_family = family
    resolved_model = model_name or (
        "MID Device (GridBOSS / PowerHub)"
        if resolved_kind == DeviceKind.MID
        else "Unknown Inverter"
    )
    resolved_grid: GridType | None = None
    resolved_pv: int | None = None

    # 1. Check composite fingerprints for known special identities (#767, #859, #760)
    if resolved_kind == DeviceKind.INVERTER and type_code is not None and fw_line is not None:
        h0 = hold_model_words[0] if hold_model_words else None
        h1 = hold_model_words[1] if hold_model_words else None
        for fp in _COMPOSITE_FINGERPRINTS:
            if fp.h19 != type_code or fp.fw_prefix != fw_line:
                continue
            if fp.h0 is not None and h0 != fp.h0:
                continue
            if fp.h1 is not None and h1 != fp.h1:
                continue
            resolved_family = fp.family
            if not model_name:
                resolved_model = fp.model_name
            resolved_grid = fp.grid_type
            resolved_pv = fp.pv_string_count
            identity_source = "composite_fingerprint"
            break

    # 2. Fall back to standard H19 -> family map if still unresolved
    if resolved_kind == DeviceKind.INVERTER and resolved_family is None and type_code is not None:
        resolved_family = DEVICE_TYPE_CODE_TO_FAMILY.get(type_code, InverterFamily.UNKNOWN)

    # 3. Apply explicit user override (takes precedence over auto-detection)
    if override is not None:
        if override.family is not None:
            resolved_family = override.family
            identity_source = "user_override"
        if override.grid_type is not None:
            resolved_grid = override.grid_type
        if override.pv_string_count is not None:
            resolved_pv = override.pv_string_count
        if override.custom_nameplate:
            resolved_model = override.custom_nameplate

    default_grid, default_pv = _default_grid_and_pv(resolved_kind, resolved_family, type_code)
    final_grid = resolved_grid if resolved_grid is not None else default_grid
    final_pv = resolved_pv if resolved_pv is not None else default_pv

    # 4. Select baseline (MID never inherits from Inverter!)
    base_map: dict[str, FieldSpec] = (
        dict(MID_BASELINE) if resolved_kind == DeviceKind.MID else dict(INVERTER_BASELINE)
    )

    # 5. Apply matching overlays in ascending specificity order
    all_overlays = sorted((*OVERLAYS, *extra_overlays), key=lambda ov: ov.specificity)
    applied: list[str] = []
    for ov in all_overlays:
        if not ov.matches(
            kind=resolved_kind,
            family=resolved_family,
            type_code=type_code,
            firmware_line=fw_line,
            firmware_version=fw_norm,
        ):
            continue
        applied.append(ov.name)
        for key, op in ov.operations:
            if isinstance(op, Add):
                base_map[key] = op.spec
            elif key in base_map:
                base_map[key] = op.apply(base_map[key])

    capabilities = frozenset(k for k, spec in base_map.items() if not spec.absent)
    return DeviceProfile(
        kind=resolved_kind,
        family=resolved_family if resolved_kind == DeviceKind.INVERTER else None,
        type_code=type_code,
        firmware_line=fw_line,
        firmware_version=firmware_version,
        model_name=resolved_model,
        grid_type=final_grid,
        pv_string_count=final_pv,
        fields=base_map,
        applied_overlays=tuple(applied),
        user_override=override,
        identity_source=identity_source,
        capabilities=capabilities,
    )
