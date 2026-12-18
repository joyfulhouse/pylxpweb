"""Parallel-group DST step: ordering, retry, cutoff, rollback, split."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta

import pytest

from pylxpweb.clock.config import ClockDisciplineConfig
from pylxpweb.clock.group import (
    GroupClockState,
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


def _plan(at: datetime = NOON) -> GroupClockState:
    return plan_group_dst_step([SERIAL_B, THIRD, SERIAL], SERIAL, T, now_utc=at, tz=LA)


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


def test_retry_backoff_then_hourly_until_cutoff() -> None:
    """S-L2: after the backoff, retries repeat hourly until 21:00, then roll back."""
    plan = record_member_success(_plan(), SERIAL)
    now = NOON
    gaps: list[int] = []
    while True:
        plan = record_member_failure(plan, SERIAL_B, now_utc=now, tz=LA, retryable=True, config=CFG)
        if plan.status is not GroupStatus.STEPPING:
            break
        assert plan.next_retry_utc is not None
        gaps.append(int((plan.next_retry_utc - now).total_seconds() // 60))
        now = plan.next_retry_utc
    assert gaps[:4] == [5, 15, 30, 60]
    assert set(gaps[4:]) == {60} and len(gaps) > 4
    assert plan.status is GroupStatus.ROLLING_BACK
    assert plan.rollback_reason == "cutoff"
    assert plan.rollback_targets == (SERIAL,)
    # The last retry ran before 21:00 PDT (04:00 UTC next day).
    assert now < utc(2027, 3, 15, 4)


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


def test_i4_plan_records_local_start_date() -> None:
    assert _plan().started_on == date(2027, 3, 14)
    # 18:00 PDT on the 14th is 01:00 UTC on the 15th; the local date counts.
    assert _plan(utc(2027, 3, 15, 1)).started_on == date(2027, 3, 14)


def test_i4_rollback_due_after_midnight_without_a_tick_at_cutoff() -> None:
    plan = record_member_success(_plan(utc(2027, 3, 15, 3)), SERIAL)  # 20:00 PDT
    # The host sleeps through 21:00 and wakes at 01:00 the next local day.
    assert rollback_due(plan, now_utc=utc(2027, 3, 15, 8), tz=LA, config=CFG)


def test_i4_retry_after_midnight_is_past_cutoff() -> None:
    plan = record_member_success(_plan(utc(2027, 3, 15, 3)), SERIAL)  # 20:00 PDT
    after_midnight = utc(2027, 3, 15, 7, 30)  # 00:30 PDT next day
    plan = record_member_failure(
        plan, SERIAL_B, now_utc=after_midnight, tz=LA, retryable=True, config=CFG
    )
    assert plan.status is GroupStatus.ROLLING_BACK
    assert plan.rollback_reason == "cutoff"


def test_group_state_round_trip() -> None:
    plan = record_member_success(_plan(), SERIAL)
    plan = record_member_failure(plan, SERIAL_B, now_utc=NOON, tz=LA, retryable=True, config=CFG)
    blob = json.loads(json.dumps(plan.to_dict()))
    assert GroupClockState.from_dict(blob) == plan
    rolling, _ = record_rollback_result(start_rollback_at_cutoff(plan), SERIAL, ok=False)
    assert GroupClockState.from_dict(json.loads(json.dumps(rolling.to_dict()))) == rolling


@pytest.mark.parametrize(
    "change",
    [
        {"version": True},
        {"version": 2},
        {"order": []},
        {"order": [SERIAL, SERIAL]},
        {"order": [SERIAL, 7]},
        {"stepped": ["2222222222"]},
        {"rolled_back": [SERIAL_B]},
        {"attempts": {SERIAL_B: True}},
        {"attempts": {SERIAL_B: -1}},
        {"attempts": {"2222222222": 1}},
        {"attempts": [1]},
        {"started_on": 20270314},
        {"started_on": "not-a-date"},
        {"status": "bogus"},
        {"epoch_transition": "2027-03-14T10:00:00"},
        {"next_retry_utc": 5},
        {"rollback_reason": 5},
    ],
)
def test_group_state_bad_blob_is_unknown(change: dict[str, object]) -> None:
    plan = record_member_failure(
        record_member_success(_plan(), SERIAL),
        SERIAL_B,
        now_utc=NOON,
        tz=LA,
        retryable=True,
        config=CFG,
    )
    assert GroupClockState.from_dict({**plan.to_dict(), **change}) is None
    assert GroupClockState.from_dict(None) is None


@pytest.mark.parametrize(
    "change",
    [
        {"stepped": [SERIAL, SERIAL]},
        {"stepped": [SERIAL, SERIAL_B], "rolled_back": [SERIAL], "rollback_failed": [SERIAL]},
        {"stepped": [SERIAL], "rolled_back": [SERIAL, SERIAL]},
        {"stepped": [SERIAL], "rollback_failed": [SERIAL, SERIAL]},
    ],
)
def test_r2_group_state_rejects_repeated_or_overlapping_members(
    change: dict[str, object],
) -> None:
    """Round 2 #3: a repeated stepped member could otherwise complete the group early."""
    plan = record_member_success(_plan(), SERIAL)
    assert GroupClockState.from_dict({**plan.to_dict(), **change}) is None


def test_r2_completion_needs_every_member_not_a_count() -> None:
    plan = record_member_success(_plan(), SERIAL)
    forced = GroupClockState(
        epoch_transition=plan.epoch_transition,
        order=plan.order,
        started_on=plan.started_on,
        stepped=(SERIAL, SERIAL),
    )
    after = record_member_success(forced, SERIAL_B)
    assert after.status is GroupStatus.STEPPING
    assert after.pending == (THIRD,)


def test_r2_preflight_rejects_zero_step() -> None:
    from pylxpweb.clock.group import MemberPreflight, preflight_group_dst_step
    from pylxpweb.clock.model import Bucket

    zero = MemberPreflight(Bucket.STALE_DST, timedelta(0), healthy=True, in_scope=True)
    result = preflight_group_dst_step({SERIAL: zero, SERIAL_B: zero})
    assert not result.ok
    assert result.reason == "step_mismatch"
