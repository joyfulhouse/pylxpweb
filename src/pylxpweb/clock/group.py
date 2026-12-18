"""Parallel-group DST step planning. Pure.

Members of a parallel group must agree on the hour, so a DST step runs
group-wide: primary first, the rest after. A member that fails with a
retryable error is retried at +5/+15/+30/+60 min until the group cutoff
(21:00 local); a non-retryable failure or the cutoff rolls back every member
that already stepped. A rollback that itself fails leaves the group split.

Trim is per member and never rolls back; nothing here applies to it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, tzinfo
from enum import StrEnum
from types import MappingProxyType

from .config import ClockDisciplineConfig
from .model import Bucket
from .policy import IssueSignal
from .zone import local_wall, require_utc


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
    if len(steps) != 1 or None in steps:
        return GroupPreflight(False, "step_mismatch", tuple(sorted(members)))
    return GroupPreflight(True, None, tuple(sorted(members)))


def plan_group_dst_step(
    members: Iterable[str], primary: str, epoch_transition: datetime
) -> GroupClockState:
    """Order a group step: primary first, then the rest in a stable order."""
    others = sorted(member for member in set(members) if member != primary)
    return GroupClockState(epoch_transition=require_utc(epoch_transition), order=(primary, *others))


def record_member_success(state: GroupClockState, member: str) -> GroupClockState:
    """A member stepped and verified."""
    if member in state.stepped:
        return state
    stepped = (*state.stepped, member)
    status = GroupStatus.COMPLETE if len(stepped) == len(state.order) else state.status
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
    """A member's step failed; schedule a retry or start the rollback."""
    if not retryable:
        return _begin_rollback(state, "non_retryable_failure")
    now = require_utc(now_utc)
    count = state.attempts.get(member, 0) + 1
    attempts = MappingProxyType({**state.attempts, member: count})
    state = replace(state, attempts=attempts)
    if count > len(config.group_retry_backoff):
        return _begin_rollback(state, "retries_exhausted")
    retry_at = now + config.group_retry_backoff[count - 1]
    retry_local = local_wall(tz, retry_at)
    if (
        retry_local.date() != local_wall(tz, now).date()
        or retry_local.time() >= config.group_cutoff
    ):
        return _begin_rollback(state, "cutoff")
    return replace(state, next_retry_utc=retry_at)


def rollback_due(
    state: GroupClockState, *, now_utc: datetime, tz: tzinfo, config: ClockDisciplineConfig
) -> bool:
    """Whether an unfinished step has reached the cutoff."""
    if state.status is not GroupStatus.STEPPING:
        return False
    return local_wall(tz, now_utc).time() >= config.group_cutoff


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
