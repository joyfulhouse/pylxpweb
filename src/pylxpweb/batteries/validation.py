"""Battery serial validation (#574) and bank capacity consistency checks (#384)."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal

from pylxpweb.battery_protocols.eg4_master import EG4MasterProtocol, MasterReconstruction
from pylxpweb.transports.data import BatteryData

# Valid BMS serials are ASCII alphanumeric (optional dash/underscore), 6-24 chars,
# never containing replacement chars, null bytes, or single repeated characters.
_PLAUSIBLE_SERIAL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{5,23}$")
_PLACEHOLDER_SERIALS: frozenset[str] = frozenset(
    {
        "000000",
        "00000000",
        "0000000000",
        "FFFFFFFF",
        "UNKNOWN",
        "DEFAULT",
        "SERIAL",
    }
)


def validate_battery_serial(
    serial: str | None,
    *,
    seen_serials: set[str] | None = None,
) -> str | None:
    """Validate a BMS-reported battery serial number.

    Rejects:
    - Empty/whitespace strings or strings with replacement/control chars
      (e.g. ``0x41F4`` + ``0xFFFF`` padding on EG4-LL WP-16/280 #574).
    - Known placeholder or single-repeated-character values (e.g. ``"0000000000"``).
    - Duplicates already observed on another pack in the same poll/bank.

    Returns the normalized serial string when valid, or ``None`` when invalid.
    """
    if not serial:
        return None
    cleaned = serial.strip()
    if not cleaned or "\ufffd" in cleaned or "\x00" in cleaned:
        return None
    if not _PLAUSIBLE_SERIAL_RE.match(cleaned):
        return None
    upper = cleaned.upper()
    if upper in _PLACEHOLDER_SERIALS or len(set(upper)) <= 1:
        return None
    if seen_serials is not None and upper in seen_serials:
        return None
    return cleaned


def sanitize_bank_serials(batteries: list[BatteryData]) -> dict[int, str | None]:
    """Return validated serials per ``battery_index``, rejecting duplicates across packs.

    If two or more packs in the same bank report the identical serial string
    (e.g. firmware returning a hardcoded/garbage constant across all slaves as
    in #574), ALL occurrences of that duplicated value are rejected as ``None``.
    """
    candidates: dict[int, str | None] = {}
    counts: Counter[str] = Counter()
    for bat in batteries:
        valid = validate_battery_serial(bat.serial_number)
        candidates[bat.battery_index] = valid
        if valid is not None:
            counts[valid.upper()] += 1

    result: dict[int, str | None] = {}
    for idx, serial in candidates.items():
        if serial is not None and counts[serial.upper()] > 1:
            result[idx] = None
        else:
            result[idx] = serial
    return result


@dataclass(frozen=True, slots=True)
class CapacityConsistencyResult:
    """Result of cross-checking master register 27 against summed bank capacities (#384)."""

    consistent: bool
    expected_full_mod_65536: int | None
    observed_reg27: int | None
    master_reconstructed: BatteryData
    reconstruction_outcome: MasterReconstruction
    reason: str


def check_bank_capacity_consistency(
    master_raw_regs: dict[int, int],
    master_data: BatteryData,
    slave_data: list[BatteryData],
    *,
    protocol: EG4MasterProtocol | None = None,
) -> CapacityConsistencyResult:
    """Verify master register 27 equals ``sum(designed_capacity_ah * 100) mod 65536``.

    When the register-27 modulo check passes and every slave reports valid
    capacities, also computes the reconstructed master ``BatteryData`` via
    ``EG4MasterProtocol.reconstruct_with_slaves(..., topology_complete=True)``.
    Callers that do not have explicit ``topology_complete`` attestation can use
    this consistency signal to detect whether the discovered unit list matches
    the physical bank capacity reported by the master BMS (#384).
    """
    proto = protocol or EG4MasterProtocol()
    observed = master_raw_regs.get(27)
    if observed is None or not 0 <= observed <= 65535:
        return CapacityConsistencyResult(
            consistent=False,
            expected_full_mod_65536=None,
            observed_reg27=observed,
            master_reconstructed=master_data,
            reconstruction_outcome="missing_registers" if observed is None else "invalid_registers",
            reason="Master register 27 missing or out of uint16 range",
        )

    if master_data.max_capacity <= 0:
        return CapacityConsistencyResult(
            consistent=False,
            expected_full_mod_65536=None,
            observed_reg27=observed,
            master_reconstructed=master_data,
            reconstruction_outcome="missing_designed_capacity",
            reason="Master designed capacity is not positive",
        )

    total_designed = Decimal(str(master_data.max_capacity))
    for slave in slave_data:
        if slave.max_capacity <= 0:
            return CapacityConsistencyResult(
                consistent=False,
                expected_full_mod_65536=None,
                observed_reg27=observed,
                master_reconstructed=master_data,
                reconstruction_outcome="slave_capacity_invalid",
                reason=f"Slave index {slave.battery_index} has non-positive designed capacity",
            )
        total_designed += Decimal(str(slave.max_capacity))

    full_ticks = total_designed * 100
    if full_ticks != full_ticks.to_integral_value():
        return CapacityConsistencyResult(
            consistent=False,
            expected_full_mod_65536=None,
            observed_reg27=observed,
            master_reconstructed=master_data,
            reconstruction_outcome="full_capacity_mismatch",
            reason="Non-integer capacity ticks",
        )

    expected_mod = int(full_ticks) % 65536
    if expected_mod != observed:
        return CapacityConsistencyResult(
            consistent=False,
            expected_full_mod_65536=expected_mod,
            observed_reg27=observed,
            master_reconstructed=master_data,
            reconstruction_outcome="full_capacity_mismatch",
            reason=(
                f"Bank capacity mismatch: expected reg 27={expected_mod} "
                f"(sum={total_designed} Ah), observed={observed}"
            ),
        )

    reconstructed, outcome = proto.reconstruct_with_slaves(
        master_raw_regs,
        slave_data,
        battery_index=master_data.battery_index,
        topology_complete=True,
    )
    return CapacityConsistencyResult(
        consistent=(outcome == "reconstructed"),
        expected_full_mod_65536=expected_mod,
        observed_reg27=observed,
        master_reconstructed=reconstructed,
        reconstruction_outcome=outcome,
        reason=(
            "Master register 27 matches summed bank capacity and master SOC reconstructed"
            if outcome == "reconstructed"
            else f"Register 27 matched ({observed}) but reconstruction returned '{outcome}'"
        ),
    )
