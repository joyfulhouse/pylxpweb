"""Energy validation for pylxpweb device data.

Two validation layers:

1. **Lifetime monotonicity** — detects corrupt lifetime kWh counters using
   bidirectional spike detection with counter-based self-healing.

2. **Daily energy bounds** — detects corrupt daily kWh values by computing
   the maximum plausible increase from elapsed time and rated device power.
   Daily values can legitimately decrease (midnight reset), so only upward
   spikes are checked.

Both are used internally by device ``refresh()`` methods so that corrupt
data is rejected before it reaches any consumer.
"""

from __future__ import annotations

import logging
from typing import Literal

_LOGGER = logging.getLogger(__name__)

# Lifetime energy (kWh) from which a value is accepted after a few rejections
# in a row.  Below it the rejected readings must also agree with each other,
# and for longer, because a wrong value is often small (``AGREEING_READS``).
MIN_LIFETIME_KWH = 1000.0

# Default maximum plausible energy increase per poll cycle (kWh).
# Used as fallback when the device's rated power is unknown.
# Derived from 2-inverter system: 300A × 240V = 72kW × 1.5 margin = 108 kWh/hour.
# Devices override this with their own rated_power_kw * 1.5.
MAX_ENERGY_DELTA = 108.0

# Number of consecutive downward-drop rejections before accepting the
# "new" value as a self-healing baseline reset.
SELF_HEAL_THRESHOLD = 3

# Upward spike self-heal threshold.  Higher than downward (5 vs 3)
# because upward spikes from 0xFFFF corruption are common; we want more
# confidence before accepting a large jump as legitimate (e.g. after a
# week-long outage).  At 30s polling, 5 rejections = ~2.5 minutes.
UPWARD_SELF_HEAL_THRESHOLD = 5

# Absolute ceiling for a self-healed lifetime baseline (kWh).  Matches the
# transport-layer canary ceiling (1 GWh per counter) so a persistently
# corrupt huge value can never become the accepted baseline via repetition —
# the HTTP path has no is_corrupt() canary in front of this check.
# Sub-ceiling stable jumps are accepted by design (a device offline for a
# week MUST be able to re-baseline); if such a jump was actually corrupt,
# the downward self-heal (3 rejections) restores the true baseline once
# real values return, bounding the damage to a transient.
MAX_LIFETIME_KWH = 999_999.0

# Rejected readings that agree with each other replace a baseline whatever their
# size.  A counter can be below MIN_LIFETIME_KWH for years, for example the AC
# charge energy (#508).  They must go on for a while and not only be many: one
# answer can be read several times, and the portal repeats its last one.
AGREEING_READS = 5
AGREEING_SECONDS = 600.0

# The same if a counter that had a value reads 0.  A wrong 0 would later make the
# whole lifetime total count as new energy, so this takes longer.
AGREEING_SECONDS_ZERO = 1800.0

EnergyValidationResult = Literal["valid", "reject", "self_healed"]


def validate_energy_monotonicity(
    prev_values: dict[str, float | None],
    curr_values: dict[str, float | None],
    reject_count: int,
    device_id: str,
    max_delta: float = MAX_ENERGY_DELTA,
) -> tuple[EnergyValidationResult, int]:
    """Validate lifetime energy counters with bidirectional spike detection.

    Checks for both impossibly large increases (upward spikes) and
    decreases (register corruption).  Includes counter-based self-healing
    to recover from stuck corrupt baselines after repeated rejections.

    Args:
        prev_values: Previous cycle's lifetime energy dict (key -> kWh).
        curr_values: Current cycle's lifetime energy dict (key -> kWh).
        reject_count: Number of consecutive prior rejections for this device.
        device_id: Device identifier for logging.
        max_delta: Maximum plausible kWh increase per cycle.  Devices pass
            their own ``rated_power_kw * 1.5`` to scale the threshold to
            their actual capacity.  Defaults to ``MAX_ENERGY_DELTA``.

    Returns:
        Tuple of (result, updated_reject_count):
        - ``"valid"``  — all checks passed, data is good.  Count reset to 0.
        - ``"reject"`` — corrupt data detected, caller should keep cached data.
        - ``"self_healed"`` — corrupt baseline recovered, accept current data.
          Count reset to 0.
    """
    for key, curr in curr_values.items():
        if curr is None:
            continue
        prev = prev_values.get(key)
        if prev is None:
            continue

        # Upward spike: impossibly large increase
        if curr > prev and (curr - prev) > max_delta:
            count = reject_count + 1

            if count >= UPWARD_SELF_HEAL_THRESHOLD and MIN_LIFETIME_KWH <= curr <= MAX_LIFETIME_KWH:
                _LOGGER.warning(
                    "%s upward spike accepted after %d consecutive rejections: "
                    "%s was %.1f, accepting %.1f as new baseline",
                    device_id,
                    count,
                    key,
                    prev,
                    curr,
                )
                return "self_healed", 0

            _LOGGER.warning(
                "%s energy spike rejected (%d/%d): %s jumped %.1f -> %.1f (delta %.1f > %.0f max)",
                device_id,
                count,
                UPWARD_SELF_HEAL_THRESHOLD,
                key,
                prev,
                curr,
                curr - prev,
                max_delta,
            )
            return "reject", count

        # Downward drop: monotonicity violation
        if curr < prev:
            count = reject_count + 1

            # Ceiling applies here too: if the PREVIOUS baseline was already
            # absurd (accepted via an HTTP first read with no canary), a
            # "drop" to a still-absurd value must not re-baseline either.
            if count >= SELF_HEAL_THRESHOLD and MIN_LIFETIME_KWH <= curr <= MAX_LIFETIME_KWH:
                _LOGGER.warning(
                    "%s corrupt baseline detected after %d consecutive "
                    "rejections: %s was %.1f, resetting to %.1f",
                    device_id,
                    count,
                    key,
                    prev,
                    curr,
                )
                return "self_healed", 0

            _LOGGER.warning(
                "%s energy monotonicity violation (%d/%d): %s decreased %.1f -> %.1f",
                device_id,
                count,
                SELF_HEAL_THRESHOLD,
                key,
                prev,
                curr,
            )
            return "reject", count

    # All keys passed — reset counter.
    return "valid", 0


def rejected_readings_agree(
    prev_rejected: dict[str, float | None],
    curr_values: dict[str, float | None],
    max_delta: float = MAX_ENERGY_DELTA,
) -> bool:
    """Whether a rejected reading plausibly follows the rejected ones before it.

    Real counters go on like this: none falls and none jumps. Random wrong values
    don't. A counter that one of the readings lacks says nothing, because not
    every kind of read has every counter.
    """
    for key, curr in curr_values.items():
        prev = prev_rejected.get(key)
        if prev is not None and curr is not None and not 0 <= curr - prev <= max_delta:
            return False
    return True


def is_new_baseline(
    prev_values: dict[str, float | None],
    rejected: dict[str, float | None],
    agreeing: int,
    seconds: float,
) -> bool:
    """Whether rejected readings that agree with each other are the real counters.

    Args:
        prev_values: The accepted reading that they contradict.
        rejected: The latest value of each counter in the rejected readings.
        agreeing: How many of them in a row agree.
        seconds: The time from the first to the last of them.
    """
    values = [value for value in rejected.values() if value is not None]
    if not any(values) or max(values) > MAX_LIFETIME_KWH:
        # Only zeros is an empty answer, however often it comes
        return False
    fell_to_zero = any(curr == 0 and prev_values.get(key) for key, curr in rejected.items())
    needed = AGREEING_SECONDS_ZERO if fell_to_zero else AGREEING_SECONDS
    return agreeing >= AGREEING_READS and seconds >= needed


# ============================================================================
# Daily energy bounds validation
# ============================================================================

# Margin factor applied to rated power when computing max plausible daily
# energy increase.  2x allows for measurement jitter and slight over-rating
# without accepting obviously corrupt values (e.g. 6549 kWh in 30 seconds).
DAILY_ENERGY_MARGIN = 2.0

# Fallback rated power (kW) when device rating is unknown.  Conservative
# upper bound — covers the largest residential inverter systems.
DEFAULT_RATED_POWER_KW = 108.0

# Maximum hours used for elapsed-time calculation.  Caps the window at 24h
# so that very long outages don't produce absurdly large bounds.
MAX_ELAPSED_HOURS = 24.0

# Minimum plausible daily energy delta (kWh).  Energy registers have 0.1 kWh
# resolution (16-bit with DIV_10 scaling), so any computed bound below this
# would reject the smallest possible real increment.
MIN_DAILY_DELTA = 0.1

# Floating-point tolerance (kWh) for the delta-vs-bound comparison.  Register
# deltas are exact multiples of 0.1 kWh, but IEEE-754 subtraction does not
# preserve that: e.g. ``4.4 - 4.3 == 0.10000000000000053``, which spuriously
# exceeds a 0.1 bound and rejected valid single ticks on low-usage inverters
# (#346).  This tolerance absorbs representation error only; it is ~5 orders
# of magnitude below the 0.1 resolution, so genuine corrupt spikes (which are
# orders of magnitude *above* the bound) remain rejected.
DELTA_FLOAT_TOLERANCE = 1e-6


def validate_daily_energy_bounds(
    curr_values: dict[str, float | None],
    device_id: str,
    rated_power_kw: float = 0.0,
    elapsed_seconds: float | None = None,
    prev_values: dict[str, float | None] | None = None,
) -> bool:
    """Validate daily energy values against physically plausible bounds.

    Two checks are applied in order:

    1. **Absolute cap** (always) — no daily counter can exceed
       ``rated_power * 24h * margin``.  Catches first-read corruption
       when no previous data exists.
    2. **Time-based delta** (when ``prev_values`` provided) — an increase
       larger than ``rated_power * elapsed_hours * margin`` is rejected.
       Decreases are allowed (legitimate midnight resets).

    Args:
        curr_values: Current daily energy dict (key -> kWh).
        device_id: Device identifier for logging.
        rated_power_kw: Device rated power in kW.  Zero means unknown,
            in which case ``DEFAULT_RATED_POWER_KW`` is used.
        elapsed_seconds: Seconds since last successful energy read.
            ``None`` when no previous timestamp exists (startup), which
            falls back to the absolute cap only.
        prev_values: Previous cycle's daily energy dict.  ``None`` on
            first read (only absolute cap is applied).

    Returns:
        True if all daily values are plausible, False if any should be
        rejected.
    """
    power = rated_power_kw if rated_power_kw > 0 else DEFAULT_RATED_POWER_KW
    abs_cap = power * MAX_ELAPSED_HOURS * DAILY_ENERGY_MARGIN

    # Compute time-based delta bound when we have elapsed time.
    # Cap at MAX_ELAPSED_HOURS so long outages don't weaken the bound.
    # Floor at MIN_DAILY_DELTA so the bound never drops below register
    # resolution (0.1 kWh) — prevents rejecting the smallest real tick.
    delta_bound: float | None = None
    if elapsed_seconds is not None and prev_values is not None:
        elapsed_hours = min(elapsed_seconds / 3600.0, MAX_ELAPSED_HOURS)
        delta_bound = max(
            power * elapsed_hours * DAILY_ENERGY_MARGIN,
            MIN_DAILY_DELTA,
        )

    for key, curr in curr_values.items():
        if curr is None:
            continue

        # Check 1: absolute cap — always applied
        if curr > abs_cap:
            _LOGGER.warning(
                "%s daily energy rejected: %s = %.1f kWh exceeds "
                "absolute cap %.0f kWh (%.0f kW × %dh × %.0fx)",
                device_id,
                key,
                curr,
                abs_cap,
                power,
                int(MAX_ELAPSED_HOURS),
                DAILY_ENERGY_MARGIN,
            )
            return False

        # Check 2: time-based delta — only when we have previous data
        if delta_bound is not None and prev_values is not None:
            prev = prev_values.get(key)
            if prev is not None and curr > prev:
                delta = curr - prev
                if delta > delta_bound + DELTA_FLOAT_TOLERANCE:
                    _LOGGER.warning(
                        "%s daily energy spike rejected: %s jumped "
                        "%.1f -> %.1f (delta %.1f > %.1f max, "
                        "%.0f kW × %.1fs elapsed × %.0fx margin)",
                        device_id,
                        key,
                        prev,
                        curr,
                        delta,
                        delta_bound,
                        power,
                        elapsed_seconds,
                        DAILY_ENERGY_MARGIN,
                    )
                    return False

    return True
