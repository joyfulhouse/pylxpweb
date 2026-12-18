"""Parallel-group DST step planning. Pure.

Members of a parallel group must agree on the hour, so a DST step runs
group-wide: primary first, the rest after. A member that fails with a
retryable error is retried at +5/+15/+30/+60 min and then hourly, until the
group cutoff (21:00 local on the day the step started); a non-retryable
failure or the cutoff rolls back every member that already stepped. A
rollback that itself fails leaves the group split.

``GroupClockState`` serialises with ``to_dict()`` / ``from_dict()`` so a host
restart mid-step resumes (or rolls back) instead of forgetting stepped
members.

Trim is per member and never rolls back; nothing here applies to it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, tzinfo
from enum import StrEnum
from types import MappingProxyType
from typing import Any

from .config import ClockDisciplineConfig
from .model import Bucket
from .policy import IssueSignal
from .state import _int, _list, _opt_str, _parse_dt
from .zone import local_wall, require_utc

GROUP_STATE_VERSION = 1


class GroupStatus(StrEnum):
    """Where a group DST step is."""

    STEPPING = "stepping"
    COMPLETE = "complete"
    ABANDONED = "abandoned"
    ROLLING_BACK = "rolling_back"
    ROLLED_BACK = "rolled_back"
    SPLIT = "split"


@dataclass(frozen=True, slots=True)
class GroupClockState:
    """Progress of one group DST step."""

    epoch_transition: datetime
    order: tuple[str, ...]
    started_on: date
    """Local date the step began; retries and the cutoff are on this date (I-4)."""
    status: GroupStatus = GroupStatus.STEPPING
    stepped: tuple[str, ...] = ()
    attempts: Mapping[str, int] = field(default_factory=lambda: MappingProxyType({}))
    next_retry_utc: datetime | None = None
    rollback_reason: str | None = None
    rolled_back: tuple[str, ...] = ()
    rollback_failed: tuple[str, ...] = ()

    @property
    def pending(self) -> tuple[str, ...]:
        """Members still to step, in order."""
        return tuple(member for member in self.order if member not in self.stepped)

    @property
    def rollback_targets(self) -> tuple[str, ...]:
        """Stepped members not yet rolled back (reverse order: primary last)."""
        done = set(self.rolled_back) | set(self.rollback_failed)
        return tuple(member for member in reversed(self.stepped) if member not in done)

    def to_dict(self) -> dict[str, Any]:
        """Serialise for persistence."""
        return {
            "version": GROUP_STATE_VERSION,
            "epoch_transition": self.epoch_transition.isoformat(),
            "order": list(self.order),
            "started_on": self.started_on.isoformat(),
            "status": self.status.value,
            "stepped": list(self.stepped),
            "attempts": dict(self.attempts),
            "next_retry_utc": (
                None if self.next_retry_utc is None else self.next_retry_utc.isoformat()
            ),
            "rollback_reason": self.rollback_reason,
            "rolled_back": list(self.rolled_back),
            "rollback_failed": list(self.rollback_failed),
        }

    @classmethod
    def from_dict(cls, data: Any) -> GroupClockState | None:
        """Restore ``to_dict()`` output; anything malformed returns ``None``.

        ``None`` means the host does not know whether a step was in flight;
        it must re-read every member and classify before acting.
        """
        try:
            return cls._from_dict(data)
        except (KeyError, TypeError, ValueError, OverflowError):
            return None

    @classmethod
    def _from_dict(cls, data: Any) -> GroupClockState:
        if not isinstance(data, dict) or _int(data.get("version")) != GROUP_STATE_VERSION:
            raise ValueError("unsupported group state")

        def serials(key: str) -> tuple[str, ...]:
            items = tuple(_list(data.get(key, [])))
            if not all(isinstance(item, str) for item in items):
                raise TypeError(f"{key} must hold serial strings")
            return items

        order = serials("order")
        if not order:
            raise ValueError("order must list members")
        stepped, rolled, failed = (
            serials("stepped"),
            serials("rolled_back"),
            serials("rollback_failed"),
        )
        for items in (order, stepped, rolled, failed):
            if len(set(items)) != len(items):
                raise ValueError("member lists must not repeat a serial")
        if (
            not set(stepped) <= set(order)
            or not set(rolled) | set(failed) <= set(stepped)
            or set(rolled) & set(failed)
        ):
            raise ValueError("member lists disagree with the order")
        attempts_raw = data.get("attempts", {})
        if not isinstance(attempts_raw, dict) or not set(attempts_raw) <= set(order):
            raise ValueError("attempts must map members to counts")
        transition = _parse_dt(data["epoch_transition"])
        if transition is None:
            raise ValueError("epoch_transition missing")
        started = data["started_on"]
        if not isinstance(started, str):
            raise TypeError("started_on must be an ISO date")
        return cls(
            epoch_transition=transition,
            order=order,
            started_on=date.fromisoformat(started),
            status=GroupStatus(data["status"]),
            stepped=stepped,
            attempts=MappingProxyType({k: _int(v) for k, v in attempts_raw.items()}),
            next_retry_utc=_parse_dt(data.get("next_retry_utc")),
            rollback_reason=_opt_str(data.get("rollback_reason")),
            rolled_back=rolled,
            rollback_failed=failed,
        )


@dataclass(frozen=True, slots=True)
class MemberPreflight:
    """What a group step needs to know about one member before any write."""

    bucket: Bucket | None
    step: timedelta | None
    healthy: bool
    in_scope: bool


@dataclass(frozen=True, slots=True)
class GroupPreflight:
    """Outcome of the group preflight; ``ok`` False means no member is written."""

    ok: bool
    reason: str | None
    members: tuple[str, ...] = ()


def preflight_group_dst_step(members: Mapping[str, MemberPreflight]) -> GroupPreflight:
    """Every member must be stale, share one step, be healthy and be in scope.

    Any difference means no write for the whole group (a host raises an
    issue), so members never end up on different hours.
    """
    if not members:
        return GroupPreflight(False, "no_members")
    checks: tuple[tuple[str, Callable[[MemberPreflight], bool]], ...] = (
        ("member_unhealthy", lambda m: m.healthy),
        ("member_out_of_scope", lambda m: m.in_scope),
        ("member_not_stale", lambda m: m.bucket is Bucket.STALE_DST),
    )
    for reason, passes in checks:
        failing = tuple(sorted(serial for serial, m in members.items() if not passes(m)))
        if failing:
            return GroupPreflight(False, reason, failing)
    steps = {m.step for m in members.values()}
    if len(steps) != 1 or None in steps or timedelta(0) in steps:
        return GroupPreflight(False, "step_mismatch", tuple(sorted(members)))
    return GroupPreflight(True, None, tuple(sorted(members)))


def plan_group_dst_step(
    members: Iterable[str],
    primary: str,
    epoch_transition: datetime,
    *,
    now_utc: datetime,
    tz: tzinfo,
) -> GroupClockState:
    """Order a group step: primary first, then the rest in a stable order.

    Args:
        members: Every member serial (the primary may be included).
        primary: The member stepped first.
        epoch_transition: The zone transition being followed.
        now_utc: When the step starts; fixes the local date of the cutoff.
        tz: Home Assistant time zone.
    """
    others = sorted(member for member in set(members) if member != primary)
    return GroupClockState(
        epoch_transition=require_utc(epoch_transition),
        order=(primary, *others),
        started_on=local_wall(tz, now_utc).date(),
    )


def _past_cutoff(
    state: GroupClockState, at_utc: datetime, tz: tzinfo, config: ClockDisciplineConfig
) -> bool:
    local = local_wall(tz, at_utc)
    return local.date() != state.started_on or local.time() >= config.group_cutoff


def record_member_success(state: GroupClockState, member: str) -> GroupClockState:
    """A member stepped and verified."""
    if member in state.stepped:
        return state
    stepped = (*state.stepped, member)
    status = GroupStatus.COMPLETE if set(stepped) >= set(state.order) else state.status
    return replace(state, stepped=stepped, status=status, next_retry_utc=None)


def _begin_rollback(state: GroupClockState, reason: str) -> GroupClockState:
    if not state.stepped:
        return replace(
            state, status=GroupStatus.ABANDONED, rollback_reason=reason, next_retry_utc=None
        )
    return replace(
        state, status=GroupStatus.ROLLING_BACK, rollback_reason=reason, next_retry_utc=None
    )


def record_member_failure(
    state: GroupClockState,
    member: str,
    *,
    now_utc: datetime,
    tz: tzinfo,
    retryable: bool,
    config: ClockDisciplineConfig,
) -> GroupClockState:
    """A member's step failed; schedule a retry or start the rollback.

    Retries follow the backoff and then repeat its last (hourly) interval,
    until the cutoff on the day the step started (S-L2, I-4).
    """
    if not retryable:
        return _begin_rollback(state, "non_retryable_failure")
    now = require_utc(now_utc)
    count = state.attempts.get(member, 0) + 1
    attempts = MappingProxyType({**state.attempts, member: count})
    state = replace(state, attempts=attempts)
    backoff = config.group_retry_backoff
    retry_at = now + backoff[min(count, len(backoff)) - 1]
    if _past_cutoff(state, retry_at, tz, config):
        return _begin_rollback(state, "cutoff")
    return replace(state, next_retry_utc=retry_at)


def rollback_due(
    state: GroupClockState, *, now_utc: datetime, tz: tzinfo, config: ClockDisciplineConfig
) -> bool:
    """Whether an unfinished step has reached the cutoff.

    Keyed on the date the step started, so a host that sleeps through
    midnight still rolls back (I-4).
    """
    if state.status is not GroupStatus.STEPPING:
        return False
    return _past_cutoff(state, now_utc, tz, config)


def start_rollback_at_cutoff(state: GroupClockState) -> GroupClockState:
    """Begin the rollback because the cutoff passed."""
    return _begin_rollback(state, "cutoff")


def record_rollback_result(
    state: GroupClockState, member: str, *, ok: bool
) -> tuple[GroupClockState, tuple[IssueSignal, ...]]:
    """Record one member's rollback; returns signals once every target is done."""
    if ok:
        state = replace(state, rolled_back=(*state.rolled_back, member))
    else:
        state = replace(state, rollback_failed=(*state.rollback_failed, member))
    if state.rollback_targets:
        return state, ()
    if state.rollback_failed:
        return replace(state, status=GroupStatus.SPLIT), (
            IssueSignal.GROUP_ROLLBACK,
            IssueSignal.GROUP_SPLIT,
        )
    return replace(state, status=GroupStatus.ROLLED_BACK), (IssueSignal.GROUP_ROLLBACK,)
