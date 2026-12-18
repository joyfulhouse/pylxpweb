"""Parallel-group DST step: ordering, retry, cutoff, rollback, split."""

from __future__ import annotations

from datetime import timedelta

from pylxpweb.clock.config import ClockDisciplineConfig
from pylxpweb.clock.group import (
    GroupStatus,
    plan_group_dst_step,
    record_member_failure,
    record_member_success,
    record_rollback_result,
    rollback_due,
    start_rollback_at_cutoff,
)
from pylxpweb.clock.policy import IssueSignal

from ._support import LA, SERIAL, SERIAL_B, utc

CFG = ClockDisciplineConfig()
THIRD = "1111111111"
T = utc(2027, 3, 14, 10)
NOON = utc(2027, 3, 14, 19)  # 12:00 PDT


def _plan():  # type: ignore[no-untyped-def]
    return plan_group_dst_step([SERIAL_B, THIRD, SERIAL], SERIAL, T)


def test_primary_first() -> None:
    plan = _plan()
    assert plan.order == (SERIAL, SERIAL_B, THIRD)
    assert plan.pending == plan.order
    assert plan.status is GroupStatus.STEPPING


def test_all_succeed() -> None:
    plan = _plan()
    for member in plan.order:
        plan = record_member_success(plan, member)
    assert plan.status is GroupStatus.COMPLETE
    assert plan.pending == ()
    assert record_member_success(plan, SERIAL) is plan


def test_retry_backoff_then_rollback() -> None:
    plan = record_member_success(_plan(), SERIAL)
    now = NOON
    expected = [5, 15, 30, 60]
    for minutes in expected:
        plan = record_member_failure(plan, SERIAL_B, now_utc=now, tz=LA, retryable=True, config=CFG)
        assert plan.status is GroupStatus.STEPPING
        assert plan.next_retry_utc == now + timedelta(minutes=minutes)
        now = plan.next_retry_utc
    plan = record_member_failure(plan, SERIAL_B, now_utc=now, tz=LA, retryable=True, config=CFG)
    assert plan.status is GroupStatus.ROLLING_BACK
    assert plan.rollback_reason == "retries_exhausted"
    assert plan.rollback_targets == (SERIAL,)


def test_retry_past_cutoff_rolls_back() -> None:
    plan = record_member_success(_plan(), SERIAL)
    late = utc(2027, 3, 15, 3, 50)  # 20:50 PDT; +15 min crosses 21:00
    plan = record_member_failure(plan, SERIAL_B, now_utc=late, tz=LA, retryable=True, config=CFG)
    assert plan.next_retry_utc == late + timedelta(minutes=5)
    plan = record_member_failure(plan, SERIAL_B, now_utc=late, tz=LA, retryable=True, config=CFG)
    assert plan.status is GroupStatus.ROLLING_BACK
    assert plan.rollback_reason == "cutoff"


def test_non_retryable_rolls_back_and_nothing_stepped_abandons() -> None:
    plan = record_member_success(_plan(), SERIAL)
    rolled = record_member_failure(plan, SERIAL_B, now_utc=NOON, tz=LA, retryable=False, config=CFG)
    assert rolled.status is GroupStatus.ROLLING_BACK
    abandoned = record_member_failure(
        _plan(), SERIAL, now_utc=NOON, tz=LA, retryable=False, config=CFG
    )
    assert abandoned.status is GroupStatus.ABANDONED
    assert abandoned.rollback_targets == ()


def test_rollback_due_at_cutoff() -> None:
    plan = record_member_success(_plan(), SERIAL)
    assert not rollback_due(plan, now_utc=NOON, tz=LA, config=CFG)
    assert rollback_due(plan, now_utc=utc(2027, 3, 15, 4, 1), tz=LA, config=CFG)
    rolling = start_rollback_at_cutoff(plan)
    assert rolling.status is GroupStatus.ROLLING_BACK
    assert not rollback_due(rolling, now_utc=utc(2027, 3, 15, 4, 1), tz=LA, config=CFG)


def test_rollback_results() -> None:
    plan = record_member_success(record_member_success(_plan(), SERIAL), SERIAL_B)
    plan = start_rollback_at_cutoff(plan)
    assert plan.rollback_targets == (SERIAL_B, SERIAL)
    plan, signals = record_rollback_result(plan, SERIAL_B, ok=True)
    assert signals == ()
    done, signals = record_rollback_result(plan, SERIAL, ok=True)
    assert done.status is GroupStatus.ROLLED_BACK
    assert signals == (IssueSignal.GROUP_ROLLBACK,)
    split, signals = record_rollback_result(plan, SERIAL, ok=False)
    assert split.status is GroupStatus.SPLIT
    assert IssueSignal.GROUP_SPLIT in signals


def test_preflight() -> None:
    from pylxpweb.clock.group import MemberPreflight, preflight_group_dst_step
    from pylxpweb.clock.model import Bucket

    hour = timedelta(hours=1)
    ok = MemberPreflight(Bucket.STALE_DST, hour, healthy=True, in_scope=True)
    assert preflight_group_dst_step({SERIAL: ok, SERIAL_B: ok}).ok
    assert preflight_group_dst_step({}).reason == "no_members"
    synced = MemberPreflight(Bucket.IN_SYNC, hour, healthy=True, in_scope=True)
    result = preflight_group_dst_step({SERIAL: ok, SERIAL_B: synced})
    assert (result.ok, result.reason, result.members) == (False, "member_not_stale", (SERIAL_B,))
    sick = MemberPreflight(Bucket.STALE_DST, hour, healthy=False, in_scope=True)
    assert preflight_group_dst_step({SERIAL: ok, THIRD: sick}).reason == "member_unhealthy"
    out = MemberPreflight(Bucket.STALE_DST, hour, healthy=True, in_scope=False)
    assert preflight_group_dst_step({SERIAL: ok, THIRD: out}).reason == "member_out_of_scope"
    half = MemberPreflight(Bucket.STALE_DST, hour / 2, healthy=True, in_scope=True)
    assert preflight_group_dst_step({SERIAL: ok, THIRD: half}).reason == "step_mismatch"
