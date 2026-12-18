"""Pure policy: DST regime, trim regime, intent lifecycle (M1, M2), L3-L5."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from pylxpweb.clock.config import ClockDisciplineConfig, TransportKind
from pylxpweb.clock.errors import ClockError
from pylxpweb.clock.guards import check_write_guards, compute_target
from pylxpweb.clock.model import Bucket, ClockReading
from pylxpweb.clock.policy import (
    Defer,
    EvalContext,
    Evaluation,
    IssueSignal,
    Latch,
    Noop,
    WriteRequest,
    abort_intent_pre_send,
    begin_intent,
    evaluate,
    grace_deadline,
    mark_ambiguous,
    mark_dispatched,
    mark_rejected,
    note_cloud_dst_flip,
    trim_budget_available,
    verify_readback,
)
from pylxpweb.clock.state import (
    DeviceClockState,
    IntentStatus,
    LatchReason,
    Phase,
    ReadingSnapshot,
    WriteKind,
)
from pylxpweb.clock.zone import current_epoch, utc_offset

from ._support import LA, local_reading, reading_at, utc

CFG = ClockDisciplineConfig()
HOUR = timedelta(hours=1)
MIN = timedelta(minutes=1)
SPRING = utc(2027, 3, 14, 10)  # America/Los_Angeles spring-forward
FALL = utc(2027, 11, 7, 9)
COMP = timedelta(milliseconds=50)


def run(
    state: DeviceClockState,
    reading: ClockReading | None,
    now: datetime | None = None,
    **kw: Any,
) -> Evaluation:
    tz = kw.pop("tz", LA)
    at = now or (reading.utc_mid if reading is not None else utc(2027, 1, 1))
    return evaluate(state, reading, EvalContext(tz=tz, now_utc=at, config=CFG, **kw))


def stale(at: datetime, **kw: Any) -> ClockReading:
    return local_reading(LA, at, -HOUR, **kw)


def synced(at: datetime, error: timedelta = timedelta(0), **kw: Any) -> ClockReading:
    return local_reading(LA, at, error, **kw)


def idle_state(at: datetime) -> DeviceClockState:
    """A device already settled in the current epoch."""
    result = run(DeviceClockState.initial(at - 30 * 24 * HOUR), synced(at - MIN))
    assert result.state.phase is Phase.IDLE
    return result.state


def execute(
    state: DeviceClockState,
    request: WriteRequest,
    reading: ClockReading,
    applied_error: timedelta = timedelta(0),
    *,
    tz: ZoneInfo = LA,
) -> tuple[DeviceClockState, ClockReading]:
    """Simulate a successful write: fresh read in a guard window, dispatch, readback.

    Like a real executor, it re-reads inside the transaction and waits for a
    second at which every guard passes.
    """
    state = begin_intent(state, request, reading.utc_mid)
    shown = reading.theta - timedelta(milliseconds=500)
    for delay in range(0, 120, 3):
        fresh = reading_at(reading.utc_mid + timedelta(seconds=delay), shown)
        send = fresh.utc_mid + timedelta(seconds=1)
        guards = check_write_guards(
            kind=request.kind,
            reading=fresh,
            send_utc=send,
            tz=tz,
            target_theta=request.target_theta,
            compensation=COMP,
            epoch=current_epoch(tz, send),
            config=CFG,
        )
        if guards.ok:
            break
    assert guards.ok, guards.reason
    assert guards.target_wall is not None and guards.words is not None
    state = mark_dispatched(
        state, sent_utc=send, target_wall=guards.target_wall, words=guards.words
    )
    back_at = send + timedelta(seconds=3)
    readback = reading_at(back_at, request.target_theta + applied_error)
    outcome = verify_readback(state, readback, CFG)
    assert outcome.ok, outcome.error
    return outcome.state, readback


# ---------------------------------------------------------------------------
# Grace deadline (L4)
# ---------------------------------------------------------------------------


def test_grace_deadline_on_transition() -> None:
    start = SPRING - 30 * 24 * HOUR
    assert grace_deadline(SPRING, start, None, CFG) == SPRING + 2 * HOUR
    flip = SPRING + 90 * MIN
    assert grace_deadline(SPRING, start, flip, CFG) == SPRING + 150 * MIN
    late_flip = SPRING + 210 * MIN
    assert grace_deadline(SPRING, start, late_flip, CFG) == SPRING + 4 * HOUR
    old_flip = SPRING - 24 * HOUR
    assert grace_deadline(SPRING, start, old_flip, CFG) == SPRING + 2 * HOUR


def test_grace_deadline_mid_epoch_l4() -> None:
    start = SPRING + 100 * 24 * HOUR
    assert grace_deadline(SPRING, start, None, CFG) == start + 2 * HOUR
    assert grace_deadline(SPRING, start, start + HOUR, CFG) == start + 2 * HOUR
    # The outer cap is max(T, manager_start) + 4 h, not T + 4 h.
    assert grace_deadline(SPRING, start, start + 210 * MIN, CFG) == start + 4 * HOUR


def test_restart_during_grace_extends_from_start() -> None:
    start = SPRING + 30 * MIN
    assert grace_deadline(SPRING, start, None, CFG) == start + 2 * HOUR


# ---------------------------------------------------------------------------
# DST regime
# ---------------------------------------------------------------------------


def test_issue_728_mid_epoch_first_enable() -> None:
    """Inverter stuck on standard time months after spring-forward."""
    start = utc(2027, 6, 10, 16)  # 09:00 PDT
    state = DeviceClockState.initial(start)
    first = run(state, stale(start))
    assert first.bucket is Bucket.STALE_DST
    assert first.state.phase is Phase.DST_GRACE
    assert first.state.grace_until == start + 2 * HOUR
    assert first.decision == Defer("grace")
    mid = run(first.state, stale(start + HOUR))
    assert mid.decision == Defer("grace")
    due = run(mid.state, stale(start + 2 * HOUR))
    assert isinstance(due.decision, WriteRequest)
    assert due.decision.kind is WriteKind.DST_STEP
    assert due.decision.target_theta == -7 * HOUR


def test_transition_day_stale_then_step() -> None:
    state = idle_state(SPRING - 24 * HOUR)
    after = run(state, stale(SPRING + 15 * MIN))
    assert after.state.phase is Phase.DST_GRACE
    assert after.state.grace_until == SPRING + 2 * HOUR
    assert any(e.kind == "epoch_entered" for e in after.events)
    held = run(after.state, stale(SPRING + 100 * MIN))
    assert held.decision == Defer("grace")
    due = run(held.state, stale(SPRING + 2 * HOUR + MIN))
    assert isinstance(due.decision, WriteRequest)
    assert due.decision.kind is WriteKind.DST_STEP


def test_cloud_fixes_clock_during_grace() -> None:
    state = idle_state(SPRING - 24 * HOUR)
    after = run(state, stale(SPRING + 15 * MIN))
    fixed = run(after.state, synced(SPRING + 45 * MIN))
    assert fixed.state.phase is Phase.IDLE
    assert fixed.decision == Noop("in_sync")


def test_cloud_flip_extends_grace() -> None:
    state = run(idle_state(SPRING - 24 * HOUR), stale(SPRING + 15 * MIN)).state
    flipped = note_cloud_dst_flip(state, SPRING + 90 * MIN, CFG)
    assert flipped.grace_until == SPRING + 150 * MIN
    held = run(flipped, stale(SPRING + 2 * HOUR + 5 * MIN))
    assert held.decision == Defer("grace")
    # Outside grace the flip is only recorded.
    idle = idle_state(SPRING + 10 * 24 * HOUR)
    assert note_cloud_dst_flip(idle, SPRING, CFG).grace_until is None


def test_settle_requires_ten_minutes_and_fresh_last_reading() -> None:
    start = utc(2027, 6, 10, 16)
    state = run(DeviceClockState.initial(start - 3 * HOUR), stale(start)).state
    # The grace has already passed (manager started three hours ago).
    early = run(state, stale(start + 5 * MIN))
    assert early.decision == Defer("settling")
    reading = stale(start + 11 * MIN)
    old = run(early.state, reading, now=reading.utc_mid + 2 * MIN)
    assert old.decision == Defer("settling")
    ok = run(early.state, reading)
    assert isinstance(ok.decision, WriteRequest)


def test_settle_resets_on_other_bucket() -> None:
    start = utc(2027, 6, 10, 16)
    state = run(DeviceClockState.initial(start - 3 * HOUR), stale(start)).state
    unknown = run(state, local_reading(LA, start + 5 * MIN, -30 * MIN))
    assert isinstance(unknown.decision, Latch)  # past grace: unknown latches


def test_after_deadline_defers() -> None:
    start = utc(2027, 6, 11, 3, 0)  # 20:00 PDT
    state = run(DeviceClockState.initial(start), stale(start)).state
    late = run(state, stale(start + 2 * HOUR + MIN))  # 22:01 PDT
    assert late.decision == Defer("after_dst_deadline")


def test_budget_exhausted_latches() -> None:
    start = utc(2027, 6, 10, 16)
    state = run(DeviceClockState.initial(start - 3 * HOUR), stale(start)).state
    state = state.with_changes(epoch_writes=2)
    result = run(state, stale(start + 11 * MIN))
    assert result.decision == Latch(LatchReason.BUDGET_EXHAUSTED)
    assert IssueSignal.BUDGET_EXHAUSTED in result.issue_signals
    assert run(result.state, stale(start + 20 * MIN)).decision == Noop("latched")


@pytest.mark.parametrize(
    ("error", "reason", "signal"),
    [
        (HOUR, LatchReason.DOUBLED_EXTERNAL, IssueSignal.DOUBLED_EXTERNAL),
        (-3 * HOUR, LatchReason.UNKNOWN, IssueSignal.UNRECOGNISED_OFFSET),
    ],
)
def test_grace_non_stale_outcomes(
    error: timedelta, reason: LatchReason, signal: IssueSignal
) -> None:
    start = utc(2027, 6, 10, 16)
    state = DeviceClockState.initial(start)
    held = run(state, local_reading(LA, start, error))
    assert held.decision == Defer("grace")
    after = run(held.state, local_reading(LA, start + 3 * HOUR, error))
    assert after.decision == Latch(reason)
    assert signal in after.issue_signals


def _stepped(start: datetime) -> tuple[DeviceClockState, ClockReading]:
    state = run(DeviceClockState.initial(start - 3 * HOUR), stale(start)).state
    reading = stale(start + 11 * MIN)
    due = run(state, reading)
    assert isinstance(due.decision, WriteRequest)
    return execute(due.state, due.decision, reading)


def test_step_then_watch_completes() -> None:
    start = utc(2027, 6, 10, 16)
    state, readback = _stepped(start)
    assert state.phase is Phase.DST_WATCH
    assert state.epoch_writes == 1
    assert state.watch_until == readback.utc_mid + CFG.watch
    watching = run(state, synced(readback.utc_mid + HOUR))
    assert watching.decision == Noop("watching")
    done = run(watching.state, synced(readback.utc_mid + 27 * HOUR))
    assert done.state.phase is Phase.IDLE
    assert any(e.kind == "watch_complete" for e in done.events)


def test_watch_doubled_correct_back_then_latched_reverted() -> None:
    start = utc(2027, 6, 10, 16)
    state, readback = _stepped(start)
    t = readback.utc_mid + 2 * HOUR
    first = run(state, local_reading(LA, t, HOUR))
    assert first.decision == Defer("settling")
    reading = local_reading(LA, t + 11 * MIN, HOUR)
    due = run(first.state, reading)
    assert isinstance(due.decision, WriteRequest)
    assert due.decision.kind is WriteKind.DST_CORRECT_BACK
    assert due.decision.target_theta == -7 * HOUR
    final, _ = execute(due.state, due.decision, reading)
    assert final.phase is Phase.LATCHED
    assert final.latch_reason is LatchReason.REVERTED
    assert final.correct_back_used
    assert final.epoch_writes == 2


def test_watch_doubled_after_state_loss_latches() -> None:
    start = utc(2027, 6, 10, 16)
    state, readback = _stepped(start)
    state = state.with_changes(correct_back_forbidden=True)
    result = run(state, local_reading(LA, readback.utc_mid + HOUR, HOUR))
    assert result.decision == Latch(LatchReason.DOUBLED_EXTERNAL)


def test_watch_stale_conflict_and_unknown() -> None:
    start = utc(2027, 6, 10, 16)
    state, readback = _stepped(start)
    conflict = run(state, stale(readback.utc_mid + HOUR))
    assert conflict.decision == Latch(LatchReason.CONFLICT)
    assert IssueSignal.CONFLICT in conflict.issue_signals
    unknown = run(state, local_reading(LA, readback.utc_mid + HOUR, 3 * HOUR))
    assert unknown.decision == Latch(LatchReason.UNKNOWN)


def test_latch_clears_on_next_epoch() -> None:
    start = utc(2027, 6, 10, 16)
    state, readback = _stepped(start)
    latched = run(state, stale(readback.utc_mid + HOUR)).state
    assert latched.phase is Phase.LATCHED
    nxt = run(latched, local_reading(LA, FALL + 30 * MIN, HOUR))
    assert nxt.state.phase is Phase.DST_GRACE
    assert nxt.state.epoch_writes == 0
    assert nxt.state.latch_reason is None


def test_idle_regression_reenters_grace() -> None:
    state = idle_state(utc(2027, 6, 10, 16))
    result = run(state, stale(utc(2027, 6, 10, 16)))
    assert result.state.phase is Phase.DST_GRACE
    assert result.state.grace_until == utc(2027, 6, 10, 18)
    assert result.decision == Defer("grace")


def test_fall_back_step_targets_standard_offset() -> None:
    state = idle_state(FALL - 24 * HOUR)
    late = local_reading(LA, FALL + 3 * HOUR, HOUR)  # still on PDT
    first = run(state, late)
    assert first.bucket is Bucket.STALE_DST
    reading = local_reading(LA, FALL + 3 * HOUR + 11 * MIN, HOUR)
    due = run(first.state, reading)
    assert isinstance(due.decision, WriteRequest)
    assert due.decision.target_theta == -8 * HOUR


def test_defers_without_usable_reading() -> None:
    state = DeviceClockState.initial(utc(2027, 6, 1))
    assert run(state, None).decision == Defer("no_reading")
    reading = synced(utc(2027, 6, 1, 12))
    assert run(state, reading, host_trusted=False).decision == Defer("host_untrusted")
    slow = synced(utc(2027, 6, 1, 12), rtt=2.5)
    assert run(state, slow).decision == Defer("rtt_too_high")
    assert run(state, None).state == state


# ---------------------------------------------------------------------------
# L3 (no-DST zone) and L5 (unrecognised offset band)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("zone", ["UTC", "America/Phoenix"])
def test_no_dst_zone_l3(zone: str) -> None:
    tz = ZoneInfo(zone)
    at = utc(2026, 12, 18, 12)
    state = DeviceClockState.initial(at)
    ok = run(state, local_reading(tz, at, 10 * MIN), tz=tz)
    assert ok.bucket is Bucket.IN_SYNC
    assert ok.state.epoch is None
    assert ok.state.phase is Phase.IDLE
    off = run(ok.state, local_reading(tz, at + HOUR, HOUR), tz=tz)
    assert off.bucket is Bucket.UNKNOWN
    assert off.decision == Noop("unrecognised_offset")
    assert IssueSignal.UNRECOGNISED_OFFSET in off.issue_signals


def test_unrecognised_band_signal_only_with_trim_l5() -> None:
    at = utc(2027, 6, 10, 16)
    state = idle_state(at)
    band = synced(at, 8 * MIN)
    assert IssueSignal.UNRECOGNISED_OFFSET not in run(state, band).issue_signals
    trimmed = run(state, band, trim_enabled=True)
    assert IssueSignal.UNRECOGNISED_OFFSET in trimmed.issue_signals
    assert trimmed.decision == Noop("offset_beyond_trim")
    far = synced(at, 40 * MIN)
    assert IssueSignal.UNRECOGNISED_OFFSET in run(state, far).issue_signals


# ---------------------------------------------------------------------------
# Trim regime
# ---------------------------------------------------------------------------


def _trim_ready(at: datetime, error: timedelta = timedelta(seconds=40), **kw: Any) -> Evaluation:
    state = idle_state(at)
    first = run(state, synced(at, error), trim_enabled=True, **kw)
    assert first.decision == Defer("trim_confirming")
    return run(first.state, synced(at + HOUR, error), trim_enabled=True, **kw)


def test_trim_confirmed_over_an_hour() -> None:
    at = utc(2027, 6, 10, 16)
    state = idle_state(at)
    first = run(state, synced(at, timedelta(seconds=40)), trim_enabled=True)
    half = run(first.state, synced(at + 30 * MIN, timedelta(seconds=41)), trim_enabled=True)
    assert half.decision == Defer("trim_confirming")
    due = run(half.state, synced(at + HOUR, timedelta(seconds=42)), trim_enabled=True)
    assert isinstance(due.decision, WriteRequest)
    assert due.decision.kind is WriteKind.TRIM
    assert due.decision.target_theta == utc_offset(LA, at)
    assert due.decision.key == f"trim:{at.isoformat()}"


def test_trim_disabled_or_below_threshold() -> None:
    at = utc(2027, 6, 10, 16)
    state = idle_state(at)
    assert run(state, synced(at, timedelta(seconds=40))).decision == Noop("in_sync")
    small = run(state, synced(at, timedelta(seconds=20)), trim_enabled=True)
    assert small.decision == Noop("in_sync")


def test_trim_candidate_resets_on_sign_change_and_recovery() -> None:
    at = utc(2027, 6, 10, 16)
    state = idle_state(at)
    first = run(state, synced(at, timedelta(seconds=40)), trim_enabled=True).state
    flipped = run(first, synced(at + HOUR, timedelta(seconds=-40)), trim_enabled=True)
    assert flipped.decision == Defer("trim_confirming")
    assert flipped.state.trim_candidate == at + HOUR
    recovered = run(first, synced(at + HOUR, timedelta(seconds=5)), trim_enabled=True)
    assert recovered.state.trim_candidate is None


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        (TransportKind.DONGLE, Noop("in_sync")),
        (TransportKind.UNKNOWN, Noop("in_sync")),
        (TransportKind.MODBUS_TCP, Defer("trim_confirming")),
        (TransportKind.SERIAL, Defer("trim_confirming")),
    ],
)
def test_trim_threshold_floors(kind: TransportKind, expected: object) -> None:
    at = utc(2027, 6, 10, 16)
    result = run(
        idle_state(at),
        synced(at, timedelta(seconds=7)),
        trim_enabled=True,
        trim_threshold=timedelta(seconds=3),
        transport_kind=kind,
    )
    assert result.decision == expected


def test_trim_budget() -> None:
    now = utc(2027, 6, 10, 16)
    state = DeviceClockState.initial(now)
    two = state.with_changes(trim_writes=(now - 20 * 24 * HOUR, now - 2 * 24 * HOUR))
    assert not trim_budget_available(two, now, CFG, proven=False)
    assert trim_budget_available(two, now, CFG, proven=True)
    old = state.with_changes(trim_writes=(now - 31 * 24 * HOUR,))
    assert trim_budget_available(old, now, CFG, proven=False)
    recent = state.with_changes(trim_writes=(now - 2 * HOUR,))
    assert not trim_budget_available(recent, now, CFG, proven=True)
    eight = state.with_changes(trim_writes=tuple(now - (i + 2) * 24 * HOUR for i in range(8)))
    assert not trim_budget_available(eight, now, CFG, proven=True)


def test_trim_budget_exhausted_defers() -> None:
    at = utc(2027, 6, 10, 16)
    state = idle_state(at).with_changes(trim_writes=(at - 10 * 24 * HOUR, at - 5 * 24 * HOUR))
    first = run(state, synced(at, timedelta(seconds=40)), trim_enabled=True)
    due = run(first.state, synced(at + HOUR, timedelta(seconds=40)), trim_enabled=True)
    assert due.decision == Defer("trim_budget_exhausted")


def test_trim_suspended_after_state_loss() -> None:
    at = utc(2027, 6, 10, 16)
    state = DeviceClockState.fresh_after_loss(at)
    settled = run(state, synced(at)).state
    result = run(settled, synced(at + HOUR, timedelta(seconds=40)), trim_enabled=True)
    assert result.decision == Defer("trim_suspended:state_lost")


def test_trim_hybrid_external_setter_suspends_unless_authority() -> None:
    at = utc(2027, 6, 10, 16)
    state = idle_state(at).with_changes(external_events=(at - 3 * 24 * HOUR,))
    first = run(state, synced(at, timedelta(seconds=40)), trim_enabled=True, hybrid=True)
    assert first.decision == Defer("trim_suspended:external_setter_hybrid")
    allowed = run(
        state, synced(at, timedelta(seconds=40)), trim_enabled=True, hybrid=True, ha_authority=True
    )
    assert allowed.decision == Defer("trim_confirming")


def test_no_trim_outside_idle() -> None:
    start = utc(2027, 6, 10, 16)
    state, readback = _stepped(start)
    watching = run(state, synced(readback.utc_mid + HOUR, timedelta(seconds=40)), trim_enabled=True)
    assert watching.decision == Noop("watching")


def test_external_set_detected() -> None:
    at = utc(2027, 6, 10, 16)
    state = idle_state(at)
    a = run(state, synced(at, timedelta(seconds=2))).state
    b = run(a, synced(at + HOUR, timedelta(seconds=30)))
    assert any(e.kind == "external_set" for e in b.events)
    assert b.state.external_events == (at + HOUR,)
    # The drift segment restarts at the jump.
    assert [sample[0] for sample in b.state.drift_samples] == [at + HOUR]


def test_trim_revert_detector_stands_down() -> None:
    at = utc(2027, 6, 10, 16)
    due = _trim_ready(at)
    assert isinstance(due.decision, WriteRequest)
    reading = synced(at + HOUR, timedelta(seconds=40))
    trimmed, readback = execute(due.state, due.decision, reading)
    assert trimmed.trim_writes and trimmed.last_trim_utc == readback.utc_mid
    quiet = run(
        trimmed, synced(readback.utc_mid + 6 * HOUR, timedelta(seconds=1)), trim_enabled=True
    )
    assert IssueSignal.TRIM_EXTERNAL_SETTER not in quiet.issue_signals
    pulled = run(
        quiet.state, synced(readback.utc_mid + 7 * HOUR, timedelta(seconds=9)), trim_enabled=True
    )
    assert IssueSignal.TRIM_EXTERNAL_SETTER in pulled.issue_signals
    assert pulled.state.trim_suspended_until == pulled.state.last_reading.utc_mid + CFG.trim_suspend  # type: ignore[union-attr]
    assert pulled.state.trim_suspend_reason == "external_setter"
    later = run(
        pulled.state, synced(readback.utc_mid + 9 * HOUR, timedelta(seconds=40)), trim_enabled=True
    )
    assert later.decision == Defer("trim_suspended:external_setter")


def test_revert_window_expires() -> None:
    at = utc(2027, 6, 10, 16)
    due = _trim_ready(at)
    assert isinstance(due.decision, WriteRequest)
    trimmed, readback = execute(due.state, due.decision, synced(at + HOUR, timedelta(seconds=40)))
    later = run(
        trimmed, synced(readback.utc_mid + 25 * HOUR, timedelta(seconds=3)), trim_enabled=True
    )
    assert later.state.last_trim_utc is None


# ---------------------------------------------------------------------------
# Intent lifecycle
# ---------------------------------------------------------------------------


def _request(kind: WriteKind = WriteKind.DST_STEP, theta: timedelta = -7 * HOUR) -> WriteRequest:
    return WriteRequest(kind=kind, target_theta=theta, reason="test", key="k")


def test_m2_abort_pre_send_charges_nothing() -> None:
    now = utc(2027, 6, 10, 16)
    for kind in WriteKind:
        state = begin_intent(DeviceClockState.initial(now), _request(kind), now)
        assert state.intent is not None and state.intent.status is IntentStatus.PENDING
        aborted = abort_intent_pre_send(state, "inverter_second_outside_window")
        assert aborted.intent is not None
        assert aborted.intent.status is IntentStatus.ABORTED_PRE_SEND
        assert aborted.epoch_writes == 0
        assert aborted.trim_writes == ()
        assert not aborted.intent.dispatched
        begin_intent(aborted, _request(kind), now)  # a new intent may follow


def test_dispatch_and_ambiguous_charge_once() -> None:
    now = utc(2027, 6, 10, 16)
    base = DeviceClockState.initial(now)
    words = (1, 2, 3)
    wall = datetime(2027, 6, 10, 9)
    dst = mark_dispatched(
        begin_intent(base, _request(), now), sent_utc=now, target_wall=wall, words=words
    )
    assert dst.epoch_writes == 1
    assert mark_ambiguous(dst, reason="timeout", config=CFG).epoch_writes == 1
    pending = begin_intent(base, _request(), now)
    amb = mark_ambiguous(pending, reason="timeout", config=CFG)
    assert amb.epoch_writes == 1
    assert amb.intent is not None and amb.intent.dispatched
    trim = mark_dispatched(
        begin_intent(base, _request(WriteKind.TRIM), now),
        sent_utc=now,
        target_wall=wall,
        words=words,
    )
    assert trim.trim_writes == (now,)
    assert trim.epoch_writes == 0


def test_lifecycle_misuse_raises() -> None:
    now = utc(2027, 6, 10, 16)
    state = begin_intent(DeviceClockState.initial(now), _request(), now)
    with pytest.raises(ClockError):
        begin_intent(state, _request(), now)
    with pytest.raises(ClockError):
        abort_intent_pre_send(DeviceClockState.initial(now), "x")
    with pytest.raises(ClockError):
        verify_readback(state, synced(now), CFG)


def test_m1_rollback_verified_against_written_target() -> None:
    """A rollback writes HA_local - S + compensation; verification uses that target."""
    start = utc(2027, 6, 10, 16)
    stepped, readback = _stepped(start)
    at = readback.utc_mid + HOUR
    reading = synced(at)
    request = _request(WriteKind.ROLLBACK, theta=-8 * HOUR)
    state = begin_intent(stepped, request, at)
    send = at + timedelta(seconds=1)
    target = compute_target(send, -8 * HOUR, COMP)
    state = mark_dispatched(state, sent_utc=send, target_wall=target, words=(0, 0, 0))
    assert state.epoch_writes == 2
    back = reading_at(send + timedelta(seconds=3), -8 * HOUR)
    # Measured against HA local the clock is an hour off: an off~0 check would fail.
    assert abs(back.offset(LA) + HOUR) < timedelta(seconds=2)
    outcome = verify_readback(state, back, CFG)
    assert outcome.ok
    assert outcome.state.phase is Phase.LATCHED
    assert outcome.state.latch_reason is LatchReason.GROUP_ROLLBACK
    # A rollback that did not land fails verification.
    not_applied = verify_readback(state, reading_at(send + timedelta(seconds=3), -7 * HOUR), CFG)
    assert not not_applied.ok
    assert not_applied.state.latch_reason is LatchReason.VERIFY_FAILED
    assert IssueSignal.VERIFY_FAILED in not_applied.issue_signals
    assert reading is not None


def test_verify_tolerance() -> None:
    now = utc(2027, 6, 10, 16)
    state = begin_intent(DeviceClockState.initial(now), _request(WriteKind.TRIM), now)
    target = compute_target(now, -7 * HOUR, COMP)
    state = mark_dispatched(state, sent_utc=now, target_wall=target, words=(0, 0, 0))
    close = verify_readback(
        state, reading_at(now + timedelta(seconds=3), -7 * HOUR + timedelta(seconds=2)), CFG
    )
    assert close.ok
    far = verify_readback(
        state, reading_at(now + timedelta(seconds=3), -7 * HOUR + timedelta(seconds=6)), CFG
    )
    assert not far.ok
    assert IssueSignal.TRIM_VERIFY_FAILED in far.issue_signals
    assert far.state.trim_suspended_until == now + timedelta(seconds=3) + CFG.trim_suspend


def test_mark_rejected() -> None:
    now = utc(2027, 6, 10, 16)
    wall = datetime(2027, 6, 10, 9)
    for kind, signal in (
        (WriteKind.DST_STEP, IssueSignal.VERIFY_FAILED),
        (WriteKind.TRIM, IssueSignal.TRIM_VERIFY_FAILED),
    ):
        state = mark_dispatched(
            begin_intent(DeviceClockState.initial(now), _request(kind), now),
            sent_utc=now,
            target_wall=wall,
            words=(0, 0, 0),
        )
        rejected, got = mark_rejected(state, reason="exception_response", config=CFG)
        assert got is signal
        assert rejected.intent is not None and rejected.intent.dispatched
        if kind is WriteKind.TRIM:
            assert rejected.trim_suspended_until is not None
        else:
            assert rejected.latch_reason is LatchReason.WRITE_FAILED


def test_unfinished_intent_becomes_ambiguous_then_resettles() -> None:
    start = utc(2027, 6, 10, 16)
    state = run(DeviceClockState.initial(start - 3 * HOUR), stale(start)).state
    reading = stale(start + 11 * MIN)
    due = run(state, reading)
    assert isinstance(due.decision, WriteRequest)
    crashed = begin_intent(due.state, due.decision, reading.utc_mid)  # never resolved
    after = run(crashed, stale(start + 30 * MIN))
    assert any(e.kind == "intent_ambiguous" for e in after.events)
    assert after.state.epoch_writes == 1
    assert after.state.intent is not None
    assert after.state.intent.status is IntentStatus.AMBIGUOUS
    # The step evidently did not land: back to grace, not a conflict latch.
    assert after.state.phase is Phase.DST_GRACE
    assert after.decision == Defer("settling")
    again = run(after.state, stale(start + 41 * MIN))
    assert isinstance(again.decision, WriteRequest)


def test_tick_check() -> None:
    start = utc(2027, 6, 10, 16)
    state, readback = _stepped(start)
    soon = run(state, synced(readback.utc_mid + 30 * timedelta(seconds=1)))
    assert soon.state.intent is not None and not soon.state.intent.tick_checked
    ok = run(state, synced(readback.utc_mid + 90 * timedelta(seconds=1)))
    assert ok.state.intent is not None and ok.state.intent.tick_checked
    assert any(e.kind == "tick_check_ok" for e in ok.events)
    later = readback.utc_mid + 90 * timedelta(seconds=1)
    # Frozen: the clock still shows the readback time 90 s later.
    stuck = run(state, synced(later, timedelta(seconds=-90)))
    assert IssueSignal.NOT_TICKING in stuck.issue_signals
    assert stuck.state.latch_reason is LatchReason.NOT_TICKING
    # A doubled step right after ours is not a tick failure; the watch handles it.
    doubled = run(state, local_reading(LA, later, HOUR))
    assert IssueSignal.NOT_TICKING not in doubled.issue_signals
    assert doubled.decision == Defer("settling")
    # Too late to tell a frozen clock from a step: skipped, not failed.
    skipped = run(state, synced(readback.utc_mid + HOUR, -HOUR))
    assert any(e.kind == "tick_check_skipped" for e in skipped.events)
    assert IssueSignal.NOT_TICKING not in skipped.issue_signals


def test_state_loss_forbids_correct_back_for_first_epoch_only() -> None:
    now = utc(2027, 6, 10, 16)
    lost = DeviceClockState.fresh_after_loss(now)
    first = run(lost, synced(now))
    assert first.state.correct_back_forbidden
    nxt = run(first.state, local_reading(LA, FALL + 30 * MIN, HOUR))
    assert not nxt.state.correct_back_forbidden


def test_external_check_ignores_own_unverified_write() -> None:
    now = utc(2027, 6, 10, 16)
    state = idle_state(now).with_changes(
        last_reading=ReadingSnapshot(now, -7 * HOUR - timedelta(seconds=40), 0.1)
    )
    state = mark_dispatched(
        begin_intent(state, _request(WriteKind.TRIM), now + MIN),
        sent_utc=now + MIN,
        target_wall=datetime(2027, 6, 10, 9, 1),
        words=(0, 0, 0),
    )
    after = run(state, synced(now + 2 * MIN))
    assert not any(e.kind == "external_set" for e in after.events)


def test_own_dst_step_does_not_trip_trim_revert_detector() -> None:
    """A trim shortly before a transition, then our DST step: no false stand-down."""
    at = SPRING - 12 * HOUR
    due = _trim_ready(at)
    assert isinstance(due.decision, WriteRequest)
    trimmed, readback = execute(due.state, due.decision, synced(at + HOUR, timedelta(seconds=40)))
    assert trimmed.last_trim_utc is not None
    first = run(trimmed, stale(SPRING + 30 * MIN), trim_enabled=True)
    assert first.state.phase is Phase.DST_GRACE
    reading = stale(SPRING + 2 * HOUR + 5 * MIN)
    step = run(first.state, reading, trim_enabled=True)
    assert isinstance(step.decision, WriteRequest)
    stepped, back = execute(step.state, step.decision, reading)
    assert stepped.last_trim_utc is None
    after = run(stepped, synced(back.utc_mid + HOUR), trim_enabled=True)
    assert IssueSignal.TRIM_EXTERNAL_SETTER not in after.issue_signals
    assert after.state.trim_suspended_until is None
    assert readback is not None


def test_trim_candidate_cleared_by_dst_episode() -> None:
    at = utc(2027, 6, 10, 16)
    state = idle_state(at)
    first = run(state, synced(at, timedelta(seconds=40)), trim_enabled=True)
    assert first.state.trim_candidate is not None
    regressed = run(first.state, stale(at + 10 * MIN), trim_enabled=True)
    assert regressed.state.phase is Phase.DST_GRACE
    assert regressed.state.trim_candidate is None


def test_external_set_inside_trim_window_stands_down_without_hybrid() -> None:
    """An 11 s set late in the window is under the revert allowance but still counts."""
    at = utc(2027, 6, 10, 16)
    due = _trim_ready(at)
    assert isinstance(due.decision, WriteRequest)
    trimmed, readback = execute(due.state, due.decision, synced(at + HOUR, timedelta(seconds=40)))
    t = readback.utc_mid + 22 * HOUR
    before = run(trimmed, synced(t, timedelta(seconds=1)), trim_enabled=True)
    assert IssueSignal.TRIM_EXTERNAL_SETTER not in before.issue_signals
    jumped = run(before.state, synced(t + HOUR, timedelta(seconds=12)), trim_enabled=True)
    assert any(e.kind == "external_set" for e in jumped.events)
    assert IssueSignal.TRIM_EXTERNAL_SETTER in jumped.issue_signals
    assert jumped.state.trim_suspend_reason == "external_setter"


def test_hybrid_small_external_set_suspends_trim_end_to_end() -> None:
    at = utc(2027, 6, 10, 16)
    state = idle_state(at)
    a = run(state, synced(at, timedelta(seconds=2)), hybrid=True, trim_enabled=True).state
    b = run(a, synced(at + HOUR, timedelta(seconds=15)), hybrid=True, trim_enabled=True)
    assert any(e.kind == "external_set" for e in b.events)
    c = run(b.state, synced(at + 2 * HOUR, timedelta(seconds=45)), hybrid=True, trim_enabled=True)
    assert c.decision == Defer("trim_suspended:external_setter_hybrid")


def test_ha_authority_waives_hybrid_precondition_but_revert_still_fires() -> None:
    at = utc(2027, 6, 10, 16)
    kw: dict[str, Any] = {"hybrid": True, "ha_authority": True, "trim_enabled": True}
    state = idle_state(at).with_changes(external_events=(at - 2 * 24 * HOUR,))
    first = run(state, synced(at, timedelta(seconds=40)), **kw)
    due = run(first.state, synced(at + HOUR, timedelta(seconds=40)), **kw)
    assert isinstance(due.decision, WriteRequest)
    trimmed, readback = execute(due.state, due.decision, synced(at + HOUR, timedelta(seconds=40)))
    pulled = run(trimmed, synced(readback.utc_mid + 3 * HOUR, timedelta(seconds=9)), **kw)
    assert IssueSignal.TRIM_EXTERNAL_SETTER in pulled.issue_signals


def test_trim_history_and_recent_readings_recorded() -> None:
    at = utc(2027, 6, 10, 16)
    due = _trim_ready(at)
    assert isinstance(due.decision, WriteRequest)
    trimmed, readback = execute(due.state, due.decision, synced(at + HOUR, timedelta(seconds=40)))
    assert len(trimmed.trim_history) == 1
    record = trimmed.trim_history[0]
    assert record.theta_before is not None
    assert abs(record.theta_before - utc_offset(LA, at) - timedelta(seconds=40)) < timedelta(
        seconds=1
    )
    assert record.theta_after == readback.theta
    assert 1 <= len(trimmed.recent_readings) <= 3
    more = trimmed
    for i in range(5):
        more = run(more, synced(readback.utc_mid + (i + 1) * HOUR)).state
    assert len(more.recent_readings) == 3


@pytest.mark.parametrize("case", ["grace", "watch", "latched", "stale", "unknown"])
def test_trim_never_decided_outside_idle_in_sync(case: str) -> None:
    at = utc(2027, 6, 10, 16)
    error = timedelta(seconds=40)
    if case == "grace":
        state = run(DeviceClockState.initial(at), stale(at)).state
        reading = stale(at + HOUR)
    elif case == "watch":
        state, back = _stepped(at)
        reading = synced(back.utc_mid + HOUR, error)
    elif case == "latched":
        state = idle_state(at).with_changes(phase=Phase.LATCHED, latch_reason=LatchReason.CONFLICT)
        reading = synced(at, error)
    elif case == "stale":
        state = idle_state(at)
        reading = local_reading(LA, at, -HOUR + error)
    else:
        state = idle_state(at)
        reading = local_reading(LA, at, 40 * MIN)
    for step in range(4):
        result = run(state, reading, trim_enabled=True)
        assert not (
            isinstance(result.decision, WriteRequest) and result.decision.kind is WriteKind.TRIM
        )
        state = result.state
        reading = reading_at(reading.utc_mid + HOUR, reading.theta - timedelta(milliseconds=500))
        assert step >= 0


# ---------------------------------------------------------------------------
# #439 review round 1 regressions
# ---------------------------------------------------------------------------


def _with_trim_watch(at: datetime) -> DeviceClockState:
    """An idle device that trimmed at ``at``, so the 24 h revert watch is armed."""
    due = _trim_ready(at - HOUR)
    assert isinstance(due.decision, WriteRequest)
    trimmed, _ = execute(due.state, due.decision, synced(at, timedelta(seconds=40)))
    assert trimmed.last_trim_utc is not None and trimmed.last_trim_theta is not None
    return trimmed


@pytest.mark.parametrize("outcome", ["dispatched", "ambiguous_pending", "ambiguous_dispatched"])
@pytest.mark.parametrize("kind", [WriteKind.DST_STEP, WriteKind.DST_CORRECT_BACK])
def test_s_m2_own_dst_write_ends_trim_revert_watch_without_verify(
    outcome: str, kind: WriteKind
) -> None:
    """S-M2: a DST write that times out but lands is ours, not an external setter."""
    at = utc(2027, 6, 10, 16)
    state = _with_trim_watch(at)
    send = at + 2 * HOUR
    state = begin_intent(state, _request(kind), send)
    if outcome != "ambiguous_pending":
        state = mark_dispatched(
            state, sent_utc=send, target_wall=datetime(2027, 6, 10, 11), words=(0, 0, 0)
        )
        assert state.last_trim_utc is None and state.last_trim_theta is None
    if outcome != "dispatched":
        state = mark_ambiguous(state, reason="timeout", config=CFG)
    assert state.last_trim_utc is None
    assert state.last_trim_theta is None
    assert state.trim_candidate is None


def test_i9_epoch_entry_clears_trim_revert_watch() -> None:
    at = SPRING - 6 * HOUR
    state = _with_trim_watch(at)
    after = run(state, stale(SPRING + 30 * MIN), trim_enabled=True)
    assert after.state.phase is Phase.DST_GRACE
    assert after.state.last_trim_utc is None
    assert after.state.last_trim_theta is None
    assert IssueSignal.TRIM_EXTERNAL_SETTER not in after.issue_signals
    assert after.state.trim_suspended_until is None


def test_i7_unfinished_intent_is_charged_to_its_own_epoch_and_discarded() -> None:
    before = FALL - 20 * MIN
    state = idle_state(before)
    pending = begin_intent(state, _request(WriteKind.DST_STEP), before)
    after = run(pending, synced(FALL + 30 * MIN))
    kinds = [e.kind for e in after.events]
    assert kinds.index("intent_ambiguous") < kinds.index("intent_discarded")
    assert kinds.index("intent_discarded") < kinds.index("epoch_entered")
    assert after.state.intent is None
    # Charged to the old epoch, so the new one starts with a full budget.
    assert after.state.epoch_writes == 0
    assert after.state.epoch is not None and after.state.epoch.transition_utc == FALL
    assert after.state.phase is Phase.IDLE


def test_i7_verified_intent_does_not_carry_into_next_epoch() -> None:
    start = utc(2027, 6, 10, 16)
    state, _ = _stepped(start)
    assert state.intent is not None and state.intent.status is IntentStatus.VERIFIED
    after = run(state, synced(FALL + 30 * MIN))
    assert after.state.intent is None
    assert not any(e.kind.startswith("tick_check") for e in after.events)


def test_i11_zero_trim_threshold_is_not_the_default() -> None:
    at = utc(2027, 6, 10, 16)
    result = run(
        idle_state(at),
        synced(at, timedelta(seconds=8)),
        trim_enabled=True,
        trim_threshold=timedelta(0),
        transport_kind=TransportKind.MODBUS_TCP,
    )
    # timedelta(0) is falsy; it must reach the 5 s Modbus floor, not the 30 s default.
    assert result.decision == Defer("trim_confirming")


def test_i12_unknown_offset_not_signalled_during_grace() -> None:
    start = utc(2027, 6, 10, 16)
    odd = local_reading(LA, start, timedelta(minutes=37))
    first = run(DeviceClockState.initial(start), odd)
    assert first.state.phase is Phase.DST_GRACE
    assert IssueSignal.UNRECOGNISED_OFFSET not in first.issue_signals
    later = run(first.state, local_reading(LA, start + 2 * HOUR + MIN, timedelta(minutes=37)))
    assert later.issue_signals == (IssueSignal.UNRECOGNISED_OFFSET,)
    assert later.state.latch_reason is LatchReason.UNKNOWN


def test_i14_grace_deadline_refuses_naive_cloud_flip() -> None:
    with pytest.raises(ValueError, match="aware"):
        grace_deadline(SPRING, SPRING, datetime(2027, 3, 14, 3), CFG)


def test_i14_trim_writes_bounded() -> None:
    from pylxpweb.clock.config import TRIM_PROVEN_WINDOW_COUNT, TRIM_WRITES_KEPT
    from pylxpweb.clock.policy import _charge

    state = DeviceClockState.initial(utc(2027, 1, 1))
    for day in range(TRIM_WRITES_KEPT * 3):
        state = _charge(state, WriteKind.TRIM, utc(2027, 1, 1) + day * 24 * HOUR)
    assert len(state.trim_writes) == TRIM_WRITES_KEPT
    assert state.trim_writes[-1] == utc(2027, 1, 1) + (TRIM_WRITES_KEPT * 3 - 1) * 24 * HOUR
    # The cap still covers every budget it enforces.
    assert TRIM_PROVEN_WINDOW_COUNT <= TRIM_WRITES_KEPT
    with pytest.raises(ValueError, match="trim_budget_count"):
        ClockDisciplineConfig(trim_budget_count=TRIM_WRITES_KEPT + 1)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"midnight_band": timedelta(minutes=2), "schedule_pad_trim": timedelta(minutes=5)},
        {"midnight_band": timedelta(minutes=4)},  # below the 5 min DST pad
        {"group_retry_backoff": ()},
        {"group_retry_backoff": (timedelta(0),)},
    ],
)
def test_r2_config_refuses_unsafe_invariants(kwargs: dict[str, Any]) -> None:
    """Round 2 #6: a pad wider than the midnight band, or an empty backoff."""
    with pytest.raises(ValueError):
        ClockDisciplineConfig(**kwargs)


def test_r2_public_api_exports() -> None:
    import pylxpweb.clock as clock

    for name in (
        "GroupPreflight",
        "MemberPreflight",
        "preflight_group_dst_step",
        "TrimRecord",
        "ReadingSnapshot",
    ):
        assert name in clock.__all__
        assert getattr(clock, name) is not None


@pytest.mark.parametrize("ours", [True, False])
def test_r2_own_trim_across_transition_is_not_external(ours: bool) -> None:
    """Round 2 D-3: our unverified trim just before fall-back, then a crash."""
    state = idle_state(FALL - 10 * MIN)
    if ours:
        sent = FALL - 5 * MIN
        state = begin_intent(state, _request(WriteKind.TRIM, -7 * HOUR), sent)
        state = mark_dispatched(
            state, sent_utc=sent, target_wall=datetime(2027, 11, 7, 1, 55, 20), words=(0, 0, 0)
        )
    # Restart after the transition: the clock moved +60 s since the last reading.
    after = run(
        state,
        local_reading(LA, FALL + 10 * MIN, HOUR + timedelta(seconds=60)),
        trim_enabled=True,
        hybrid=True,
    )
    assert after.state.intent is None  # discarded with the old epoch
    flagged = any(e.kind == "external_set" for e in after.events)
    assert flagged is not ours
    if ours:
        assert after.state.trim_suspended_until is None
        assert after.state.external_events == ()
