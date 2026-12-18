"""Inverter clock (holding registers 12-14): decode, classify, observe.

Phase 0 of eg4_web_monitor#728. Everything here reads or computes; nothing
writes the clock. ``CLOCK_WRITE_SCOPE`` is empty and every write path raises
``ClockWriteNotPermitted``.
"""

from __future__ import annotations

from .codec import HOLD_CLOCK_COUNT, HOLD_CLOCK_START, decode_clock, encode_clock
from .config import ClockDisciplineConfig, TransportKind
from .drift import DriftFit, fit_drift, projected_writes_per_year
from .errors import (
    ClockDecodeError,
    ClockError,
    ClockGuardViolation,
    ClockUnavailable,
    ClockWriteAmbiguous,
    ClockWriteNotPermitted,
    ClockWriteRejected,
)
from .group import (
    GroupClockState,
    GroupPreflight,
    GroupStatus,
    MemberPreflight,
    plan_group_dst_step,
    preflight_group_dst_step,
)
from .guards import GuardResult, check_write_guards, compute_target
from .manager import ClockDisciplineManager, ClockMode, MemberReport, TickReport
from .model import Bucket, ClockReading, RawClockRead, classify, tolerance
from .policy import (
    ClockEvent,
    Decision,
    Defer,
    EvalContext,
    Evaluation,
    IssueSignal,
    Latch,
    Noop,
    WriteRequest,
    evaluate,
    grace_deadline,
)
from .port import ClockPort, TransportClockPort
from .scope import CLOCK_WRITE_SCOPE, ClockWriteCapability, write_capability
from .state import (
    DeviceClockState,
    IntentStatus,
    LatchReason,
    Phase,
    ReadingSnapshot,
    TrimRecord,
    WriteKind,
)
from .zone import ZoneEpoch, current_epoch

__all__ = [
    "CLOCK_WRITE_SCOPE",
    "HOLD_CLOCK_COUNT",
    "HOLD_CLOCK_START",
    "Bucket",
    "ClockDecodeError",
    "ClockDisciplineConfig",
    "ClockDisciplineManager",
    "ClockError",
    "ClockEvent",
    "ClockGuardViolation",
    "ClockMode",
    "ClockPort",
    "ClockReading",
    "ClockUnavailable",
    "ClockWriteAmbiguous",
    "ClockWriteCapability",
    "ClockWriteNotPermitted",
    "ClockWriteRejected",
    "Decision",
    "Defer",
    "DeviceClockState",
    "DriftFit",
    "EvalContext",
    "Evaluation",
    "GroupClockState",
    "GroupPreflight",
    "GroupStatus",
    "GuardResult",
    "IntentStatus",
    "IssueSignal",
    "Latch",
    "LatchReason",
    "MemberReport",
    "MemberPreflight",
    "Noop",
    "Phase",
    "RawClockRead",
    "ReadingSnapshot",
    "TickReport",
    "TransportClockPort",
    "TransportKind",
    "TrimRecord",
    "WriteKind",
    "WriteRequest",
    "ZoneEpoch",
    "check_write_guards",
    "classify",
    "compute_target",
    "current_epoch",
    "decode_clock",
    "encode_clock",
    "evaluate",
    "fit_drift",
    "grace_deadline",
    "plan_group_dst_step",
    "preflight_group_dst_step",
    "projected_writes_per_year",
    "tolerance",
    "write_capability",
]
