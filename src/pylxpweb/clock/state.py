"""Persistent per-device clock-discipline state.

State is a plain immutable value. The policy returns a new state on every
evaluation; the host (for example a Home Assistant ``Store``) persists
``to_dict()`` and restores with ``from_dict()``. An unreadable or
wrong-version blob restores to the state-loss default (``fresh_after_loss``),
which restarts grace, forbids correct-back for the epoch and suspends trim
for 24 h.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from .zone import ZoneEpoch, require_utc

STATE_VERSION = 1
STATE_LOSS_TRIM_SUSPEND = timedelta(hours=24)
RECENT_READINGS_MAX = 3
TRIM_HISTORY_MAX = 16


class Phase(StrEnum):
    """Where the device is in the DST lifecycle."""

    IDLE = "idle"
    DST_GRACE = "dst_grace"
    DST_WATCH = "dst_watch"
    LATCHED = "latched"


class LatchReason(StrEnum):
    """Why DST handling stopped for the rest of the epoch."""

    REVERTED = "reverted"
    CONFLICT = "conflict"
    UNKNOWN = "unknown"
    DOUBLED_EXTERNAL = "doubled_external"
    BUDGET_EXHAUSTED = "budget_exhausted"
    VERIFY_FAILED = "verify_failed"
    WRITE_FAILED = "write_failed"
    NOT_TICKING = "not_ticking"
    GROUP_ROLLBACK = "group_rollback"


class WriteKind(StrEnum):
    """Purpose of a clock write."""

    DST_STEP = "dst_step"
    DST_CORRECT_BACK = "dst_correct_back"
    ROLLBACK = "rollback"
    TRIM = "trim"

    @property
    def is_dst(self) -> bool:
        """Whether the write is charged to the epoch's DST budget."""
        return self is not WriteKind.TRIM


class IntentStatus(StrEnum):
    """Lifecycle of one journaled write intent."""

    PENDING = "pending"
    ABORTED_PRE_SEND = "aborted_pre_send"
    DISPATCHED = "dispatched"
    VERIFIED = "verified"
    FAILED = "failed"
    AMBIGUOUS = "ambiguous"


def _dt(value: datetime | None) -> str | None:
    return None if value is None else require_utc(value).isoformat()


def _parse_dt(value: Any) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError("expected an ISO datetime string")
    return require_utc(datetime.fromisoformat(value))


def _parse_naive(value: Any) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError("expected an ISO datetime string")
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is not None:
        raise ValueError("expected a naive wall-clock datetime")
    return parsed


def _seconds(value: timedelta | None) -> float | None:
    return None if value is None else value.total_seconds()


def _parse_seconds(value: Any) -> timedelta | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise TypeError("expected a number of seconds")
    return timedelta(seconds=float(value))


@dataclass(frozen=True, slots=True)
class WriteIntent:
    """A write the executor has journaled before sending."""

    kind: WriteKind
    target_theta: timedelta
    created_utc: datetime
    status: IntentStatus = IntentStatus.PENDING
    sent_utc: datetime | None = None
    target_wall: datetime | None = None
    words: tuple[int, int, int] | None = None
    verified_utc: datetime | None = None
    verified_theta: timedelta | None = None
    tick_checked: bool = False
    reason: str | None = None
    theta_before: timedelta | None = None

    @property
    def dispatched(self) -> bool:
        """Whether a frame may have reached the device (charged to budgets)."""
        return self.status in (
            IntentStatus.DISPATCHED,
            IntentStatus.VERIFIED,
            IntentStatus.AMBIGUOUS,
        ) or (self.status is IntentStatus.FAILED and self.sent_utc is not None)

    def with_status(self, status: IntentStatus, **changes: Any) -> WriteIntent:
        """Return a copy with a new status and any other fields replaced."""
        return replace(self, status=status, **changes)

    def to_dict(self) -> dict[str, Any]:
        """Serialise for persistence."""
        return {
            "kind": self.kind.value,
            "target_theta": _seconds(self.target_theta),
            "created_utc": _dt(self.created_utc),
            "status": self.status.value,
            "sent_utc": _dt(self.sent_utc),
            "target_wall": None if self.target_wall is None else self.target_wall.isoformat(),
            "words": None if self.words is None else list(self.words),
            "verified_utc": _dt(self.verified_utc),
            "verified_theta": _seconds(self.verified_theta),
            "tick_checked": self.tick_checked,
            "reason": self.reason,
            "theta_before": _seconds(self.theta_before),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> WriteIntent:
        """Restore from ``to_dict()`` output."""
        words = data.get("words")
        target_theta = _parse_seconds(data["target_theta"])
        created = _parse_dt(data["created_utc"])
        if target_theta is None or created is None:
            raise ValueError("intent needs target_theta and created_utc")
        return cls(
            kind=WriteKind(data["kind"]),
            target_theta=target_theta,
            created_utc=created,
            status=IntentStatus(data["status"]),
            sent_utc=_parse_dt(data.get("sent_utc")),
            target_wall=_parse_naive(data.get("target_wall")),
            words=None if words is None else (int(words[0]), int(words[1]), int(words[2])),
            verified_utc=_parse_dt(data.get("verified_utc")),
            verified_theta=_parse_seconds(data.get("verified_theta")),
            tick_checked=bool(data.get("tick_checked", False)),
            reason=data.get("reason"),
            theta_before=_parse_seconds(data.get("theta_before")),
        )


@dataclass(frozen=True, slots=True)
class ReadingSnapshot:
    """The parts of a reading kept for external-set detection."""

    utc_mid: datetime
    theta: timedelta
    rtt_s: float


@dataclass(frozen=True, slots=True)
class TrimRecord:
    """One verified trim: when, and the clock's offset before and after."""

    at: datetime
    theta_before: timedelta | None
    theta_after: timedelta


def _snapshot_dict(item: ReadingSnapshot) -> dict[str, Any]:
    return {"utc_mid": _dt(item.utc_mid), "theta": _seconds(item.theta), "rtt_s": item.rtt_s}


def _parse_snapshot(data: Any) -> ReadingSnapshot:
    at = _parse_dt(data["utc_mid"])
    theta = _parse_seconds(data["theta"])
    if at is None or theta is None:
        raise ValueError("incomplete reading")
    return ReadingSnapshot(at, theta, float(data["rtt_s"]))


@dataclass(frozen=True, slots=True)
class DeviceClockState:
    """Everything the policy remembers about one inverter clock."""

    manager_start: datetime
    phase: Phase = Phase.IDLE
    epoch: ZoneEpoch | None = None
    grace_until: datetime | None = None
    settle_bucket: str | None = None
    settle_first: datetime | None = None
    watch_until: datetime | None = None
    epoch_writes: int = 0
    correct_back_used: bool = False
    correct_back_forbidden: bool = False
    latch_reason: LatchReason | None = None
    cloud_flip_utc: datetime | None = None
    last_reading: ReadingSnapshot | None = None
    external_events: tuple[datetime, ...] = ()
    trim_writes: tuple[datetime, ...] = ()
    trim_suspended_until: datetime | None = None
    trim_suspend_reason: str | None = None
    trim_candidate: datetime | None = None
    trim_candidate_sign: int = 0
    last_trim_utc: datetime | None = None
    last_trim_theta: timedelta | None = None
    intent: WriteIntent | None = None
    drift_samples: tuple[tuple[datetime, float], ...] = field(default=())
    would_write_key: str | None = None
    recent_readings: tuple[ReadingSnapshot, ...] = ()
    trim_history: tuple[TrimRecord, ...] = ()

    @classmethod
    def initial(cls, now_utc: datetime) -> DeviceClockState:
        """State for a device seen for the first time (no persisted history)."""
        return cls(manager_start=require_utc(now_utc))

    @classmethod
    def fresh_after_loss(cls, now_utc: datetime) -> DeviceClockState:
        """State after persisted history was lost or unreadable.

        Grace restarts from now, correct-back is forbidden for the epoch (we
        cannot prove a doubled clock was our doing), and trim is suspended
        for 24 h so a lost revert window cannot hide a tug-of-war.
        """
        now = require_utc(now_utc)
        return cls(
            manager_start=now,
            correct_back_forbidden=True,
            trim_suspended_until=now + STATE_LOSS_TRIM_SUSPEND,
            trim_suspend_reason="state_lost",
        )

    def with_changes(self, **changes: Any) -> DeviceClockState:
        """Return a copy with fields replaced."""
        return replace(self, **changes)

    def to_dict(self) -> dict[str, Any]:
        """Serialise to JSON-compatible primitives."""
        epoch = self.epoch
        last = self.last_reading
        return {
            "version": STATE_VERSION,
            "manager_start": _dt(self.manager_start),
            "phase": self.phase.value,
            "epoch": None
            if epoch is None
            else {
                "transition_utc": _dt(epoch.transition_utc),
                "offset_before": _seconds(epoch.offset_before),
                "offset_after": _seconds(epoch.offset_after),
            },
            "grace_until": _dt(self.grace_until),
            "settle_bucket": self.settle_bucket,
            "settle_first": _dt(self.settle_first),
            "watch_until": _dt(self.watch_until),
            "epoch_writes": self.epoch_writes,
            "correct_back_used": self.correct_back_used,
            "correct_back_forbidden": self.correct_back_forbidden,
            "latch_reason": None if self.latch_reason is None else self.latch_reason.value,
            "cloud_flip_utc": _dt(self.cloud_flip_utc),
            "last_reading": None if last is None else _snapshot_dict(last),
            "recent_readings": [_snapshot_dict(item) for item in self.recent_readings],
            "trim_history": [
                {
                    "at": _dt(item.at),
                    "theta_before": _seconds(item.theta_before),
                    "theta_after": _seconds(item.theta_after),
                }
                for item in self.trim_history
            ],
            "external_events": [_dt(item) for item in self.external_events],
            "trim_writes": [_dt(item) for item in self.trim_writes],
            "trim_suspended_until": _dt(self.trim_suspended_until),
            "trim_suspend_reason": self.trim_suspend_reason,
            "trim_candidate": _dt(self.trim_candidate),
            "trim_candidate_sign": self.trim_candidate_sign,
            "last_trim_utc": _dt(self.last_trim_utc),
            "last_trim_theta": _seconds(self.last_trim_theta),
            "intent": None if self.intent is None else self.intent.to_dict(),
            "drift_samples": [[_dt(at), value] for at, value in self.drift_samples],
            "would_write_key": self.would_write_key,
        }

    @classmethod
    def from_dict(cls, data: Any, *, now_utc: datetime) -> DeviceClockState:
        """Restore persisted state; anything unreadable yields ``fresh_after_loss``."""
        try:
            return cls._from_dict(data)
        except (KeyError, TypeError, ValueError, IndexError, AttributeError):
            return cls.fresh_after_loss(now_utc)

    @classmethod
    def _from_dict(cls, data: Any) -> DeviceClockState:
        if not isinstance(data, dict) or data.get("version") != STATE_VERSION:
            raise ValueError("unsupported clock state")
        manager_start = _parse_dt(data["manager_start"])
        if manager_start is None:
            raise ValueError("manager_start missing")
        epoch_data = data.get("epoch")
        epoch: ZoneEpoch | None = None
        if epoch_data is not None:
            transition = _parse_dt(epoch_data["transition_utc"])
            before = _parse_seconds(epoch_data["offset_before"])
            after = _parse_seconds(epoch_data["offset_after"])
            if transition is None or before is None or after is None:
                raise ValueError("incomplete epoch")
            epoch = ZoneEpoch(transition, before, after)
        last_data = data.get("last_reading")
        last = None if last_data is None else _parse_snapshot(last_data)
        recent = tuple(_parse_snapshot(item) for item in data.get("recent_readings", []))
        trims: list[TrimRecord] = []
        for item in data.get("trim_history", []):
            at = _parse_dt(item["at"])
            after = _parse_seconds(item["theta_after"])
            if at is None or after is None:
                raise ValueError("incomplete trim record")
            trims.append(TrimRecord(at, _parse_seconds(item.get("theta_before")), after))
        latch = data.get("latch_reason")
        intent = data.get("intent")
        drift: list[tuple[datetime, float]] = []
        for at_raw, value in data.get("drift_samples", []):
            at = _parse_dt(at_raw)
            if at is None:
                raise ValueError("drift sample without time")
            drift.append((at, float(value)))

        def stamps(key: str) -> tuple[datetime, ...]:
            out = []
            for raw in data.get(key, []):
                parsed = _parse_dt(raw)
                if parsed is None:
                    raise ValueError(f"null timestamp in {key}")
                out.append(parsed)
            return tuple(out)

        return cls(
            manager_start=manager_start,
            phase=Phase(data["phase"]),
            epoch=epoch,
            grace_until=_parse_dt(data.get("grace_until")),
            settle_bucket=data.get("settle_bucket"),
            settle_first=_parse_dt(data.get("settle_first")),
            watch_until=_parse_dt(data.get("watch_until")),
            epoch_writes=int(data.get("epoch_writes", 0)),
            correct_back_used=bool(data.get("correct_back_used", False)),
            correct_back_forbidden=bool(data.get("correct_back_forbidden", False)),
            latch_reason=None if latch is None else LatchReason(latch),
            cloud_flip_utc=_parse_dt(data.get("cloud_flip_utc")),
            last_reading=last,
            external_events=stamps("external_events"),
            trim_writes=stamps("trim_writes"),
            trim_suspended_until=_parse_dt(data.get("trim_suspended_until")),
            trim_suspend_reason=data.get("trim_suspend_reason"),
            trim_candidate=_parse_dt(data.get("trim_candidate")),
            trim_candidate_sign=int(data.get("trim_candidate_sign", 0)),
            last_trim_utc=_parse_dt(data.get("last_trim_utc")),
            last_trim_theta=_parse_seconds(data.get("last_trim_theta")),
            intent=None if intent is None else WriteIntent.from_dict(intent),
            drift_samples=tuple(drift),
            would_write_key=data.get("would_write_key"),
            recent_readings=recent,
            trim_history=tuple(trims),
        )
