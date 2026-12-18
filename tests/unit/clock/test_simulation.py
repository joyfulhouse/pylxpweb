"""Offline simulations of the policy driving a virtual inverter clock.

The executor here exists only in the test: it is what a later phase would
do (journal, fresh read inside a guard window, dispatch, readback), applied
to a simulated clock that drifts and never changes DST by itself. Cloud
actors change the clock behind the policy's back.

Invariants (DESIGN v4 section 11): at most two DST-class writes per epoch,
trims within budget, no write changes the date, no trim changes the hour,
no trim oscillation, and every epoch ends in sync or latched.
"""

from __future__ import annotations

import random
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import pytest

from pylxpweb.clock.config import ClockDisciplineConfig, TransportKind
from pylxpweb.clock.guards import check_write_guards
from pylxpweb.clock.model import Bucket, ClockReading, classify
from pylxpweb.clock.policy import (
    EvalContext,
    Latch,
    WriteRequest,
    abort_intent_pre_send,
    begin_intent,
    evaluate,
    mark_dispatched,
    verify_readback,
)
from pylxpweb.clock.state import DeviceClockState, Phase, WriteKind
from pylxpweb.clock.zone import current_epoch, local_wall, utc_offset

from ._support import LA, reading_at, utc

CFG = ClockDisciplineConfig()
COMP = timedelta(milliseconds=80)
HOUR = timedelta(hours=1)
SPRING = utc(2027, 3, 14, 10)
FALL = utc(2027, 11, 7, 9)
SIM_START = utc(2026, 12, 20, 0, 17, 20)


@dataclass
class VirtualClock:
    theta: timedelta
    set_at: datetime
    drift_s_per_day: float

    def at(self, when: datetime) -> timedelta:
        days = (when - self.set_at).total_seconds() / 86400
        return self.theta + timedelta(seconds=self.drift_s_per_day * days)

    def set(self, when: datetime, theta: timedelta) -> None:
        self.theta = theta
        self.set_at = when

    def read(self, when: datetime) -> ClockReading:
        return reading_at(when, self.at(when), rtt=0.15)


Actor = Callable[[datetime, VirtualClock], None]


@dataclass
class Log:
    writes: list[tuple[WriteKind, datetime]] = field(default_factory=list)
    epoch_writes: dict[datetime, int] = field(default_factory=dict)
    trim_signs: list[tuple[datetime, int]] = field(default_factory=list)
    aborted: int = 0
    latches: list[Latch] = field(default_factory=list)
    max_idle_offset: float = 0.0
    epoch_end: dict[datetime, tuple[Phase, Bucket]] = field(default_factory=dict)


def _execute(
    state: DeviceClockState, request: WriteRequest, now: datetime, inverter: VirtualClock, log: Log
) -> DeviceClockState:
    state = begin_intent(state, request, now)
    for delay in range(0, 300, 2):
        fresh = inverter.read(now + timedelta(seconds=delay))
        send = fresh.utc_mid + timedelta(seconds=0.5)
        guards = check_write_guards(
            kind=request.kind,
            reading=fresh,
            send_utc=send,
            tz=LA,
            target_theta=request.target_theta,
            compensation=COMP,
            epoch=current_epoch(LA, send),
            config=CFG,
        )
        if guards.ok:
            break
    else:
        log.aborted += 1
        return abort_intent_pre_send(state, guards.reason or "guard")
    assert guards.target_wall is not None and guards.words is not None
    state = mark_dispatched(
        state, sent_utc=send, target_wall=guards.target_wall, words=guards.words
    )
    applied = send + COMP
    written = guards.target_wall.replace(microsecond=0)
    if guards.target_wall.microsecond >= 500_000:
        written += timedelta(seconds=1)
    shown_before = (applied + inverter.at(applied)).replace(tzinfo=None)
    # Invariants: no write changes the date; no trim changes the hour.
    assert written.date() == shown_before.date()
    if request.kind is WriteKind.TRIM:
        assert written.hour == shown_before.hour
        delta = written - shown_before
        log.trim_signs.append((send, 1 if delta > timedelta(0) else -1))
    inverter.set(applied, written - applied.replace(tzinfo=None))
    outcome = verify_readback(state, inverter.read(send + timedelta(seconds=3)), CFG)
    assert outcome.ok, (request, outcome.error)
    log.writes.append((request.kind, send))
    if request.kind.is_dst:
        epoch = current_epoch(LA, send)
        assert epoch is not None
        log.epoch_writes[epoch.transition_utc] = log.epoch_writes.get(epoch.transition_utc, 0) + 1
    return outcome.state


def _simulate(
    drift_s_per_day: float,
    *,
    start: datetime = SIM_START,
    days: int = 400,
    actors: tuple[Actor, ...] = (),
    read_failure: float = 0.0,
    hybrid: bool = False,
    step: timedelta = timedelta(minutes=30),
    seed: int = 7,
) -> Log:
    rng = random.Random(seed)
    inverter = VirtualClock(utc_offset(LA, start), start, drift_s_per_day)
    state = DeviceClockState.initial(start)
    log = Log()
    t = start
    end = start + timedelta(days=days)
    while t < end:
        for actor in actors:
            actor(t, inverter)
        reading = None if rng.random() < read_failure else inverter.read(t)
        ctx = EvalContext(
            tz=LA,
            now_utc=t,
            config=CFG,
            trim_enabled=True,
            transport_kind=TransportKind.MODBUS_TCP,
            hybrid=hybrid,
        )
        result = evaluate(state, reading, ctx)
        state = result.state
        if isinstance(result.decision, Latch):
            log.latches.append(result.decision)
        if isinstance(result.decision, WriteRequest) and reading is not None:
            state = _execute(state, result.decision, t, inverter, log)
        if state.phase is Phase.IDLE and result.offset is not None:
            log.max_idle_offset = max(log.max_idle_offset, abs(result.offset.total_seconds()))
        epoch = current_epoch(LA, t)
        if epoch is not None:
            sample = inverter.read(t)
            bucket = classify(sample, tz=LA, epoch=epoch, cap=CFG.tau_cap)
            log.epoch_end[epoch.transition_utc] = (state.phase, bucket)
        t += step + timedelta(seconds=7)  # drift the tick phase through the minute
    return log


def _max_in_window(stamps: list[datetime], window: timedelta) -> int:
    best = 0
    for i, first in enumerate(stamps):
        best = max(best, sum(1 for other in stamps[i:] if other - first < window))
    return best


def _check_invariants(log: Log) -> None:
    assert all(count <= CFG.dst_writes_per_epoch for count in log.epoch_writes.values())
    trims = [at for kind, at in log.writes if kind is WriteKind.TRIM]
    assert _max_in_window(trims, CFG.trim_budget_window) <= CFG.trim_budget_count
    # No oscillation: consecutive trims never reverse direction within 48 h.
    for (a_at, a_sign), (b_at, b_sign) in zip(log.trim_signs, log.trim_signs[1:], strict=False):
        assert a_sign == b_sign or b_at - a_at > timedelta(hours=48)
    for phase, bucket in log.epoch_end.values():
        assert phase is Phase.LATCHED or bucket is Bucket.IN_SYNC or phase is Phase.IDLE


@pytest.mark.parametrize("drift", [2.0, -2.0, 8.0])
def test_four_hundred_days(drift: float) -> None:
    log = _simulate(drift, step=timedelta(minutes=45))
    _check_invariants(log)
    assert log.latches == []
    dst = [at for kind, at in log.writes if kind is WriteKind.DST_STEP]
    assert len(dst) == 2
    assert SPRING + 2 * HOUR <= dst[0] <= SPRING + 4 * HOUR
    assert FALL + 2 * HOUR <= dst[1] <= FALL + 4 * HOUR
    kinds = {kind for kind, _ in log.writes}
    assert WriteKind.DST_CORRECT_BACK not in kinds and WriteKind.ROLLBACK not in kinds
    assert any(kind is WriteKind.TRIM for kind, _ in log.writes)
    if abs(drift) <= 2.0:
        # Within budget the clock stays near the threshold.
        assert log.max_idle_offset <= 33.0
    for phase, bucket in log.epoch_end.values():
        assert bucket is Bucket.IN_SYNC and phase is not Phase.LATCHED


def _once(at: datetime, action: Callable[[datetime, VirtualClock], None]) -> Actor:
    done = [False]

    def actor(now: datetime, clock: VirtualClock) -> None:
        if not done[0] and now >= at:
            done[0] = True
            action(now, clock)

    return actor


WINDOW = {"start": utc(2027, 2, 20, 0, 17, 20), "days": 60, "step": timedelta(minutes=20)}


def test_cloud_pushes_correct_time_late() -> None:
    """The cloud sets correct local time at T+5h: after our step it is a no-op."""
    late = _once(SPRING + 5 * HOUR, lambda now, c: c.set(now, utc_offset(LA, now)))
    log = _simulate(1.0, actors=(late,), **WINDOW)  # type: ignore[arg-type]
    _check_invariants(log)
    assert log.latches == []
    assert [k for k, _ in log.writes].count(WriteKind.DST_STEP) == 1


def test_cloud_fixes_clock_during_grace() -> None:
    early = _once(SPRING + HOUR, lambda now, c: c.set(now, utc_offset(LA, now)))
    log = _simulate(1.0, actors=(early,), **WINDOW)  # type: ignore[arg-type]
    _check_invariants(log)
    assert WriteKind.DST_STEP not in {k for k, _ in log.writes}


def test_cloud_applies_late_delta_gets_one_correct_back() -> None:
    """Our step at ~T+2h, then the cloud adds +1 h again: doubled, corrected once, latched."""
    delta = _once(SPRING + 6 * HOUR, lambda now, c: c.set(now, c.at(now) + HOUR))
    log = _simulate(1.0, actors=(delta,), **WINDOW)  # type: ignore[arg-type]
    _check_invariants(log)
    kinds = [k for k, _ in log.writes]
    assert kinds.count(WriteKind.DST_STEP) == 1
    assert kinds.count(WriteKind.DST_CORRECT_BACK) == 1
    assert log.epoch_writes[SPRING] == 2
    # verify_readback latches after the correct-back; no further DST writes this epoch.
    assert log.epoch_end[SPRING][0] is Phase.LATCHED


def test_cloud_pushes_wrong_absolute_time_latches() -> None:
    wrong = _once(SPRING + 8 * HOUR, lambda now, c: c.set(now, c.at(now) + timedelta(hours=3)))
    log = _simulate(1.0, actors=(wrong,), **WINDOW)  # type: ignore[arg-type]
    _check_invariants(log)
    assert any(latch.reason.value == "unknown" for latch in log.latches)
    assert [k for k, _ in log.writes].count(WriteKind.DST_STEP) == 1


def test_daily_cloud_nudge_tug_of_war_stops_after_one_trim() -> None:
    """A cloud setter pulls the clock 12 s behind every night: one trim, then stand-down."""

    def nudge(now: datetime, clock: VirtualClock) -> None:
        local = local_wall(LA, now)
        if local.hour == 3 and local.minute < 20:
            clock.set(now, utc_offset(LA, now) - timedelta(seconds=45))

    log = _simulate(
        0.0, start=utc(2027, 5, 1, 0, 17, 20), days=45, actors=(nudge,), step=timedelta(minutes=20)
    )
    _check_invariants(log)
    trims = [at for kind, at in log.writes if kind is WriteKind.TRIM]
    assert trims
    # One trim, then a 30-day stand-down; at most one more after it expires.
    assert all(b - a >= CFG.trim_suspend for a, b in zip(trims, trims[1:], strict=False))
    assert len([at for at in trims if at - trims[0] < CFG.trim_suspend]) == 1


def test_intermittent_reads() -> None:
    log = _simulate(3.0, read_failure=0.4, **WINDOW)  # type: ignore[arg-type]
    _check_invariants(log)
    assert [k for k, _ in log.writes].count(WriteKind.DST_STEP) == 1


def test_hybrid_external_setter_suspends_trim() -> None:
    """In HYBRID a cloud set of the clock suspends trim for 30 days."""
    setter = _once(
        utc(2027, 5, 3), lambda now, c: c.set(now, utc_offset(LA, now) + timedelta(seconds=20))
    )
    log = _simulate(
        3.0,
        start=utc(2027, 5, 1, 0, 17, 20),
        days=28,
        actors=(setter,),
        hybrid=True,
        step=timedelta(minutes=30),
    )
    _check_invariants(log)
    assert [at for kind, at in log.writes if kind is WriteKind.TRIM] == []
