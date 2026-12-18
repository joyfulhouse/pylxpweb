"""Tunable constants for clock discipline (DESIGN v4, eg4_web_monitor#728)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import time, timedelta
from enum import StrEnum

TRIM_WRITES_KEPT = 16
"""Trim dispatch stamps kept in state; must cover every budget's window count."""
TRIM_PROVEN_WINDOW_COUNT = 8
"""Trims allowed per budget window once write effects are proven."""


class TransportKind(StrEnum):
    """Local transport class, used for measurement-dependent floors."""

    MODBUS_TCP = "modbus_tcp"
    SERIAL = "serial"
    DONGLE = "dongle"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class ClockDisciplineConfig:
    """Every threshold the clock policy uses. Defaults are the v4 design values."""

    # DST regime
    grace: timedelta = timedelta(hours=2)
    grace_cap: timedelta = timedelta(hours=4)
    cloud_quiet: timedelta = timedelta(minutes=60)
    watch: timedelta = timedelta(hours=26)
    settle: timedelta = timedelta(minutes=10)
    settle_last_max_age: timedelta = timedelta(seconds=60)
    tau_cap: timedelta = timedelta(minutes=15)
    dst_writes_per_epoch: int = 2
    dst_deadline: time = time(21, 30)
    group_cutoff: time = time(21, 0)
    group_retry_backoff: tuple[timedelta, ...] = (
        timedelta(minutes=5),
        timedelta(minutes=15),
        timedelta(minutes=30),
        timedelta(minutes=60),
    )
    group_reread_delay: timedelta = timedelta(seconds=10)

    # Trim regime
    trim_threshold: timedelta = timedelta(seconds=30)
    trim_floor_dongle: timedelta = timedelta(seconds=10)
    trim_floor_modbus: timedelta = timedelta(seconds=5)
    trim_max_offset: timedelta = timedelta(minutes=5)
    trim_confirm_interval: timedelta = timedelta(hours=1)
    trim_budget_count: int = 2
    trim_budget_window: timedelta = timedelta(days=30)
    trim_min_interval: timedelta = timedelta(hours=24)
    trim_revert_window: timedelta = timedelta(hours=24)
    trim_revert_min: timedelta = timedelta(seconds=5)
    trim_suspend: timedelta = timedelta(days=30)
    external_setter_window: timedelta = timedelta(days=30)

    # Measurement and host
    rtt_max: timedelta = timedelta(seconds=2)
    external_jump_min: timedelta = timedelta(seconds=10)
    drift_bound_ppm: float = 100.0
    host_skew_max: timedelta = timedelta(seconds=5)
    host_min_year: int = 2025

    # Pre-send guards
    reading_max_age: timedelta = timedelta(seconds=5)
    second_window: tuple[int, int] = (10, 45)
    minute_window: tuple[int, int] = (1, 58)
    midnight_band: timedelta = timedelta(minutes=30)
    schedule_pad_dst: timedelta = timedelta(minutes=5)
    schedule_pad_trim: timedelta = timedelta(minutes=1)
    verify_slack: timedelta = timedelta(seconds=2)
    tick_check_min: timedelta = timedelta(seconds=60)
    tick_check_max: timedelta = timedelta(minutes=20)
    """Beyond this a frozen clock is no longer distinguishable from a DST step.

    A frozen clock loses the elapsed time; it stays unlike any real step while
    that is under the smallest step (30 min, Lord Howe), with margin.
    """
    tick_check_slack: timedelta = timedelta(seconds=3)
    tick_check_headroom: timedelta = timedelta(seconds=30)
    """How long after ``tick_check_min`` the manager schedules the check read."""
    read_skew_max: timedelta = timedelta(milliseconds=500)
    """Largest host wall-vs-monotonic disagreement tolerated within one read."""

    # Cadence and history
    tick_active: timedelta = timedelta(minutes=15)
    tick_idle: timedelta = timedelta(minutes=60)
    drift_history_max: int = 240
    drift_sample_interval: timedelta = timedelta(hours=3)
    drift_history_window: timedelta = timedelta(days=30)

    def __post_init__(self) -> None:
        """Refuse settings the policy and guards cannot honour.

        Raises:
            ValueError: A budget the bounded trim history cannot enforce, a
                schedule pad wider than the midnight band (the span check
                relies on the band so a padded span never wraps midnight),
                or an empty or non-positive retry backoff.
        """
        if not 0 <= self.trim_budget_count <= TRIM_WRITES_KEPT:
            raise ValueError(f"trim_budget_count must be within 0..{TRIM_WRITES_KEPT}")
        if max(self.schedule_pad_dst, self.schedule_pad_trim) > self.midnight_band:
            raise ValueError("schedule pads must not exceed midnight_band")
        if not self.group_retry_backoff or min(self.group_retry_backoff) <= timedelta(0):
            raise ValueError("group_retry_backoff needs at least one positive interval")

    def trim_floor(self, kind: TransportKind) -> timedelta:
        """Smallest trim threshold the transport's read precision supports."""
        if kind in (TransportKind.MODBUS_TCP, TransportKind.SERIAL):
            return self.trim_floor_modbus
        return self.trim_floor_dongle

    def effective_trim_threshold(self, requested: timedelta, kind: TransportKind) -> timedelta:
        """Requested trim threshold, raised to the transport's floor."""
        return max(requested, self.trim_floor(kind))
