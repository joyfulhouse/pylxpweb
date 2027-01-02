"""Core data models for the v4 baseline + overlay register schema.

Design principles:
- One canonical baseline per device kind (inverter, mid, battery).
- Both Input (FC04) and Holding (FC03/FC06) registers are first-class.
- MID (EG4 GridBOSS / Luxpower PowerHub, H19 == 50) is an independent kind and
  never inherits from inverters.
- Evidence grades are strictly separate from runtime write permission; risk
  class + overlay exceptions decide runtime writability.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any, Literal

from pylxpweb.devices.inverters._features import GridType, InverterFamily


class DeviceKind(StrEnum):
    """Brand-agnostic physical device kind."""

    INVERTER = "inverter"
    MID = "mid"  # EG4 GridBOSS / Luxpower PowerHub (deviceType=9, H19=50)
    BATTERY = "battery"


class RegisterSpace(StrEnum):
    """Modbus register address space."""

    HOLDING = "holding"  # FC03 / FC06 / FC16
    INPUT = "input"  # FC04
    BATTERY_INPUT = "battery_input"  # FC04 5000+ inverter-bridged battery slots


class RiskClass(StrEnum):
    """Operational risk classification for holding registers."""

    ROUTINE = "routine"  # Reversible user settings (SOC, currents, schedules, thresholds)
    DISRUPTIVE = "disruptive"  # Can drop loads, restart, or start machinery
    INSTALLER = "installer"  # Grid protection, battery chemistry, reset/reboot, N-PE


class WritePolicy(StrEnum):
    """Runtime write authorization policy for a resolved register field."""

    ALLOWED = "allowed"  # Writable over local (and cloud fallback in Hybrid)
    OPT_IN = "opt_in"  # Disruptive: requires explicit user opt-in / confirmation
    READ_ONLY = "read_only"  # Readable only (installer, disputed unit/enum, or input)
    ABSENT = "absent"  # Not implemented on this device/overlay
    REFUSED = "refused"  # Refuted / hazardous / explicitly blocked


class EvidenceGrade(StrEnum):
    """Research evidence strength — independent of runtime write policy."""

    LIVE_CONFIRMED = "live-confirmed"
    OWNER_REPORTED = "owner-reported"
    FIRMWARE_PROVEN = "firmware-proven"
    CLOUD_CORRELATED = "cloud-correlated"
    VENDOR_DOCUMENTED = "vendor-documented"
    INFERRED = "inferred"
    REFUTED = "refuted"


# ---------------------------------------------------------------------------
# Codecs
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ScaledInt:
    """Unsigned (or signed) integer scaled by ``scale`` (value = raw * scale)."""

    scale: float = 1.0
    unit: str = ""
    signed: bool = False

    def decode(self, raw: int) -> float | int:
        val = raw - 65536 if self.signed and raw >= 32768 else raw
        if self.scale == 1.0:
            return val
        return round(val * self.scale, 6)

    def encode(self, value: float | int) -> int:
        raw = round(float(value) / self.scale)
        if self.signed and raw < 0:
            raw += 65536
        if not 0 <= raw <= 65535:
            raise ValueError(f"Encoded value {raw} out of uint16 range")
        return raw


@dataclass(frozen=True, slots=True)
class U32LE:
    """32-bit unsigned little-endian (low word at addr, high word at addr+1)."""

    scale: float = 1.0
    unit: str = ""

    def decode_words(self, low: int, high: int) -> float | int:
        combined = (high << 16) | low
        if self.scale == 1.0:
            return combined
        return round(combined * self.scale, 6)


@dataclass(frozen=True, slots=True)
class PackedTime:
    """Packed HH:MM word: hour in low byte (0-23), minute in high byte (0-59)."""

    def decode(self, raw: int) -> tuple[int, int]:
        hour = raw & 0xFF
        minute = (raw >> 8) & 0xFF
        return (hour, minute)

    def validate_raw(self, raw: int) -> bool:
        hour, minute = self.decode(raw)
        return 0 <= hour <= 23 and 0 <= minute <= 59

    def encode(self, hour: int, minute: int) -> int:
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError(f"Invalid packed time {hour:02d}:{minute:02d}")
        return ((minute & 0xFF) << 8) | (hour & 0xFF)


@dataclass(frozen=True, slots=True)
class BitFlag:
    """Single-bit boolean flag inside a 16-bit holding or input word."""

    bit: int
    inverted: bool = False

    def decode(self, raw: int) -> bool:
        is_set = bool((raw >> self.bit) & 1)
        return not is_set if self.inverted else is_set

    def apply(self, current_word: int, value: bool) -> int:
        bit_val = (not value) if self.inverted else bool(value)
        if bit_val:
            return current_word | (1 << self.bit)
        return current_word & ~(1 << self.bit)


@dataclass(frozen=True, slots=True)
class BitEnum:
    """Multi-bit unsigned integer enum packed inside a 16-bit word."""

    start_bit: int
    width: int
    options: tuple[tuple[int, str], ...] = ()

    @property
    def mask(self) -> int:
        return ((1 << self.width) - 1) << self.start_bit

    def decode(self, raw: int) -> int:
        return (raw & self.mask) >> self.start_bit

    def apply(self, current_word: int, value: int) -> int:
        max_val = (1 << self.width) - 1
        if not 0 <= value <= max_val:
            raise ValueError(f"BitEnum value {value} out of 0..{max_val}")
        return (current_word & ~self.mask) | ((value << self.start_bit) & self.mask)


@dataclass(frozen=True, slots=True)
class Choice:
    """Discrete integer enumeration stored in a register (or low byte)."""

    options: tuple[tuple[int, str], ...]
    low_byte_only: bool = False

    def option_map(self) -> dict[int, str]:
        return dict(self.options)

    def decode(self, raw: int) -> int:
        return (raw & 0xFF) if self.low_byte_only else raw

    def validate_raw(self, raw: int) -> bool:
        val = self.decode(raw)
        return val in self.option_map()


@dataclass(frozen=True, slots=True)
class TwoBranchPowerFactor:
    """Inverter input I19 power factor: <=1000 -> x/1000, >1000 -> (1000-x)/1000."""

    def decode(self, raw: int) -> float:
        if raw <= 1000:
            return round(raw / 1000.0, 3)
        return round((1000 - raw) / 1000.0, 3)


@dataclass(frozen=True, slots=True)
class RawU16:
    """Unscaled raw 16-bit word."""

    unit: str = ""

    def decode(self, raw: int) -> int:
        return raw & 0xFFFF


type FieldCodec = (
    ScaledInt | U32LE | PackedTime | BitFlag | BitEnum | Choice | TwoBranchPowerFactor | RawU16
)


# ---------------------------------------------------------------------------
# Field specification & Overlays
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FieldSpec:
    """Single canonical definition for one holding or input register field."""

    key: str
    space: RegisterSpace
    address: int
    codec: FieldCodec
    width_words: int = 1
    min_value: float | None = None
    max_value: float | None = None
    local_name: str | None = None
    portal_key: str | None = None
    risk: RiskClass = RiskClass.ROUTINE
    write_policy: WritePolicy = WritePolicy.READ_ONLY
    grade: EvidenceGrade = EvidenceGrade.VENDOR_DOCUMENTED
    source: str = ""
    restarts_device: bool = False
    cascades_to: tuple[int, ...] = ()
    local_write_supported: bool = True
    cloud_write_supported: bool = True
    hazard_note: str = ""
    absent: bool = False

    @property
    def is_bitfield(self) -> bool:
        return isinstance(self.codec, (BitFlag, BitEnum))

    def validate_engineering_value(self, value: Any) -> tuple[bool, str | None]:
        """Validate a user-facing value against codec and declared bounds."""
        if isinstance(self.codec, BitFlag):
            if not isinstance(value, bool):
                return False, f"{self.key} requires bool, got {type(value).__name__}"
            return True, None
        if isinstance(self.codec, PackedTime):
            if (
                not isinstance(value, tuple)
                or len(value) != 2
                or not all(type(x) is int for x in value)
            ):
                return False, f"{self.key} requires (hour, minute) int tuple"
            h, m = value
            if not (0 <= h <= 23 and 0 <= m <= 59):
                return False, f"{self.key} time {h:02d}:{m:02d} out of range"
            return True, None
        if isinstance(self.codec, Choice):
            if type(value) is not int or value not in self.codec.option_map():
                valid = sorted(self.codec.option_map())
                return False, f"{self.key} value {value!r} not in valid options {valid}"
            return True, None
        if isinstance(self.codec, BitEnum):
            max_v = (1 << self.codec.width) - 1
            if type(value) is not int or not 0 <= value <= max_v:
                return False, f"{self.key} value {value!r} out of 0..{max_v}"
            if self.codec.options and value not in dict(self.codec.options):
                return False, f"{self.key} value {value!r} not in allowed enum options"
            return True, None
        if isinstance(self.codec, (ScaledInt, RawU16)):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return False, f"{self.key} requires numeric value"
            if self.min_value is not None and value < self.min_value:
                return False, f"{self.key}={value} below minimum {self.min_value}"
            if self.max_value is not None and value > self.max_value:
                return False, f"{self.key}={value} above maximum {self.max_value}"
            return True, None
        return True, None

    def is_raw_plausible(self, raw: int) -> bool:
        """Sanity-check current raw word before writing to catch address/unit mismatch."""
        if not 0 <= raw <= 0xFFFF:
            return False
        if isinstance(self.codec, PackedTime):
            return self.codec.validate_raw(raw)
        if isinstance(self.codec, Choice):
            # Allow 0 as factory default or any valid option
            return raw == 0 or self.codec.validate_raw(raw)
        if isinstance(self.codec, ScaledInt):
            decoded = self.codec.decode(raw)
            if raw in (0, 0xFFFF):
                return True
            if self.min_value is not None and decoded < self.min_value * 0.5:
                return False
            if self.max_value is not None and decoded > self.max_value * 2.0 + 10:
                return False
        return True

    def encode_word(self, value: Any, current_raw: int | None = None) -> int:
        """Encode an engineering value into a 16-bit holding word.

        For bitfield codecs (``BitFlag``, ``BitEnum``), ``current_raw`` is
        required so sibling bits in shared registers (H21, H110, H120, H179)
        are preserved via read-modify-write.
        """
        codec = self.codec
        if isinstance(codec, ScaledInt):
            return codec.encode(value)
        if isinstance(codec, PackedTime):
            hour, minute = value
            return codec.encode(int(hour), int(minute))
        if isinstance(codec, BitFlag):
            if current_raw is None:
                raise ValueError(
                    f"BitFlag '{self.key}' at H{self.address} requires current_raw for RMW"
                )
            return codec.apply(current_raw, bool(value))
        if isinstance(codec, BitEnum):
            if current_raw is None:
                raise ValueError(
                    f"BitEnum '{self.key}' at H{self.address} requires current_raw for RMW"
                )
            return codec.apply(current_raw, int(value))
        if isinstance(codec, Choice):
            val = int(value)
            if codec.low_byte_only and current_raw is not None:
                return (current_raw & 0xFF00) | (val & 0xFF)
            return val & 0xFFFF
        if isinstance(codec, RawU16):
            val = int(value)
            if not 0 <= val <= 0xFFFF:
                raise ValueError(f"RawU16 value {val} out of uint16 range")
            return val
        raise TypeError(f"Field '{self.key}' uses read-only codec {type(codec).__name__}")


@dataclass(frozen=True, slots=True)
class Replace:
    """Overlay op: replace selected attributes of an existing baseline FieldSpec."""

    address: int | None = None
    codec: FieldCodec | None = None
    min_value: float | None = None
    max_value: float | None = None
    write_policy: WritePolicy | None = None
    risk: RiskClass | None = None
    grade: EvidenceGrade | None = None
    source: str | None = None
    local_write_supported: bool | None = None
    cloud_write_supported: bool | None = None
    restarts_device: bool | None = None
    cascades_to: tuple[int, ...] | None = None
    hazard_note: str | None = None

    def apply(self, spec: FieldSpec) -> FieldSpec:
        updates: dict[str, Any] = {}
        for attr in (
            "address",
            "codec",
            "min_value",
            "max_value",
            "write_policy",
            "risk",
            "grade",
            "source",
            "local_write_supported",
            "cloud_write_supported",
            "restarts_device",
            "cascades_to",
            "hazard_note",
        ):
            val = getattr(self, attr)
            if val is not None:
                updates[attr] = val
        return replace(spec, **updates)


@dataclass(frozen=True, slots=True)
class Absent:
    """Overlay op: mark a baseline field absent/masked on matching devices."""

    reason: str
    grade: EvidenceGrade = EvidenceGrade.FIRMWARE_PROVEN

    def apply(self, spec: FieldSpec) -> FieldSpec:
        return replace(
            spec,
            absent=True,
            write_policy=WritePolicy.ABSENT,
            local_write_supported=False,
            hazard_note=self.reason,
            grade=self.grade,
        )


@dataclass(frozen=True, slots=True)
class Narrow:
    """Overlay op: tighten valid min/max bounds without altering codec or address."""

    min_value: float | None = None
    max_value: float | None = None
    source: str | None = None

    def apply(self, spec: FieldSpec) -> FieldSpec:
        new_min = (
            max(spec.min_value, self.min_value)
            if spec.min_value is not None and self.min_value is not None
            else (self.min_value if self.min_value is not None else spec.min_value)
        )
        new_max = (
            min(spec.max_value, self.max_value)
            if spec.max_value is not None and self.max_value is not None
            else (self.max_value if self.max_value is not None else spec.max_value)
        )
        updates: dict[str, Any] = {"min_value": new_min, "max_value": new_max}
        if self.source is not None:
            updates["source"] = self.source
        return replace(spec, **updates)


@dataclass(frozen=True, slots=True)
class Add:
    """Overlay op: add a field present only on matching devices/firmware."""

    spec: FieldSpec


type OverlayOp = Replace | Absent | Narrow | Add


@dataclass(frozen=True, slots=True)
class Overlay:
    """Declarative capability/register overlay scoped by specificity."""

    name: str
    kind: DeviceKind
    reason: str
    source: str
    families: frozenset[InverterFamily] = frozenset()
    type_codes: frozenset[int] = frozenset()
    firmware_lines: frozenset[str] = frozenset()  # e.g. {"CEAA", "CCAA"}
    firmware_versions: frozenset[str] = frozenset()  # e.g. {"FAAB-2A2B"}
    operations: tuple[tuple[str, OverlayOp], ...] = ()

    @property
    def specificity(self) -> int:
        """Higher specificity overlays apply later and win."""
        score = 0
        if self.families:
            score += 10
        if self.type_codes:
            score += 20
        if self.firmware_lines:
            score += 40
        if self.firmware_versions:
            score += 80
        return score

    def matches(
        self,
        *,
        kind: DeviceKind,
        family: InverterFamily | None,
        type_code: int | None,
        firmware_line: str | None,
        firmware_version: str | None,
    ) -> bool:
        if kind != self.kind:
            return False
        if self.families and family not in self.families:
            return False
        if self.type_codes and type_code not in self.type_codes:
            return False
        if self.firmware_lines and (
            not firmware_line or firmware_line.upper() not in self.firmware_lines
        ):
            return False
        return not (
            self.firmware_versions
            and (not firmware_version or firmware_version.upper() not in self.firmware_versions)
        )


@dataclass(frozen=True, slots=True)
class DeviceOverride:
    """User-configured device profile override from HA setup/reconfigure."""

    model_id: str | None = None
    family: InverterFamily | None = None
    grid_type: GridType | None = None
    pv_string_count: int | None = None
    allow_disruptive_opt_in: bool = False
    custom_nameplate: str | None = None


@dataclass(frozen=True, slots=True)
class WriteAuthorization:
    """Deterministic authorization decision returned by DeviceProfile."""

    allowed: bool
    route: Literal["local_first", "cloud_only", "refused"]
    reason: str
    spec: FieldSpec | None = None
    requires_idempotency: bool = False
    restarts_device: bool = False
    cascades_to: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class DeviceProfile:
    """Resolved, immutable register and capability profile for one physical device."""

    kind: DeviceKind
    family: InverterFamily | None
    type_code: int | None
    firmware_line: str | None
    firmware_version: str | None
    model_name: str
    grid_type: GridType
    pv_string_count: int
    fields: dict[str, FieldSpec]
    applied_overlays: tuple[str, ...] = ()
    user_override: DeviceOverride | None = None
    identity_source: str = "registers"
    capabilities: frozenset[str] = field(default_factory=frozenset)

    def get_field(self, key: str) -> FieldSpec | None:
        spec = self.fields.get(key)
        if spec is None or spec.absent:
            return None
        return spec

    def holding_fields(self) -> dict[str, FieldSpec]:
        return {
            k: v
            for k, v in self.fields.items()
            if v.space == RegisterSpace.HOLDING and not v.absent
        }

    def input_fields(self) -> dict[str, FieldSpec]:
        return {
            k: v for k, v in self.fields.items() if v.space == RegisterSpace.INPUT and not v.absent
        }

    def authorize_write(
        self,
        key: str,
        value: Any,
        *,
        current_raw: int | None = None,
        allow_opt_in: bool = False,
        has_local: bool = True,
        has_cloud: bool = False,
    ) -> WriteAuthorization:
        """Decide whether and how a write to ``key`` may proceed.

        Enforces the v4 invariants:
        - Risk class + overlay write policy (never blanket read-only).
        - Bounds & codec validation + optional current-raw decode sanity.
        - Hybrid mode is strictly local-first with cloud fallback.
        - Refused / Installer / Disputed fields fail closed without cloud bypass.
        """
        spec = self.fields.get(key)
        if spec is None:
            return WriteAuthorization(False, "refused", f"Unknown field '{key}'")
        if spec.absent or spec.write_policy == WritePolicy.ABSENT:
            return WriteAuthorization(
                False,
                "refused",
                f"Field '{key}' is absent on this profile ({spec.hazard_note or 'masked'})",
                spec=spec,
            )
        if spec.space != RegisterSpace.HOLDING:
            return WriteAuthorization(
                False, "refused", f"Field '{key}' is in read-only space {spec.space}", spec=spec
            )
        if spec.write_policy == WritePolicy.REFUSED:
            return WriteAuthorization(
                False,
                "refused",
                f"Field '{key}' write refused: {spec.hazard_note or 'refuted/hazardous'}",
                spec=spec,
                restarts_device=spec.restarts_device,
                cascades_to=spec.cascades_to,
            )
        if spec.write_policy == WritePolicy.READ_ONLY:
            return WriteAuthorization(
                False,
                "refused",
                (
                    f"Field '{key}' is read-only "
                    f"({spec.risk.value}: {spec.hazard_note or spec.source})"
                ),
                spec=spec,
                restarts_device=spec.restarts_device,
                cascades_to=spec.cascades_to,
            )
        if spec.write_policy == WritePolicy.OPT_IN and not (
            allow_opt_in or (self.user_override and self.user_override.allow_disruptive_opt_in)
        ):
            return WriteAuthorization(
                False,
                "refused",
                f"Field '{key}' is DISRUPTIVE/opt-in and requires explicit confirmation",
                spec=spec,
                restarts_device=spec.restarts_device,
                cascades_to=spec.cascades_to,
            )

        ok, err = spec.validate_engineering_value(value)
        if not ok:
            return WriteAuthorization(False, "refused", err or "Invalid value", spec=spec)

        if current_raw is not None and not spec.is_raw_plausible(current_raw):
            return WriteAuthorization(
                False,
                "refused",
                (
                    f"Current raw word 0x{current_raw:04X} at H{spec.address} "
                    f"failed sanity decode for '{key}'"
                ),
                spec=spec,
            )

        # Routing: strictly local-first in Hybrid when local write is supported
        if has_local and spec.local_write_supported:
            return WriteAuthorization(
                True,
                "local_first",
                f"Authorized local-first write to H{spec.address}",
                spec=spec,
                requires_idempotency=spec.restarts_device,
                restarts_device=spec.restarts_device,
                cascades_to=spec.cascades_to,
            )
        if has_cloud and spec.cloud_write_supported:
            return WriteAuthorization(
                True,
                "cloud_only",
                f"Authorized cloud write for '{key}' (local write unavailable on this overlay)",
                spec=spec,
                requires_idempotency=spec.restarts_device,
                restarts_device=spec.restarts_device,
                cascades_to=spec.cascades_to,
            )
        return WriteAuthorization(
            False,
            "refused",
            f"No authorized transport available for '{key}'",
            spec=spec,
        )
