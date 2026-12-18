"""400-day offline simulation of the policy driving a virtual inverter clock.

The executor here exists only in the test: it is what a later phase would
do (journal, fresh read inside a guard window, dispatch, readback), applied
to a simulated clock that drifts and never changes DST by itself.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

import pytest

from pylxpweb.clock.config import ClockDisciplineConfig, TransportKind
from pylxpweb.clock.guards import check_write_guards
from pylxpweb.clock.model import ClockReading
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
from pylxpweb.clock.zone import current_epoch, utc_offset

from ._support import LA, reading_at, utc

CFG = ClockDisciplineConfig()
COMP = timedelta(milliseconds=80)
SPRING = utc(2027, 3, 14, 10)
FALL = utc(2027, 11, 7, 9)


@dataclass
class VirtualClock:
    theta: timedelta
    set_at: datetime
    drift_s_per_day: float

    def at(self, when: datetime) -> timedelta:
        days = (when - self.set_at).total_seconds() / 86400
        return self.theta + timedelta(seconds=self.drift_s_per_day * days)

    def read(self, when: datetime) -> ClockReading:
        return reading_at(when, self.at(when), rtt=0.15)


@dataclass
class Log:
    writes: list[tuple[WriteKind, datetime]] = field(default_factory=list)
    aborted: int = 0
    latches: list[Latch] = field(default_factory=list)
    max_idle_offset: float = 0.0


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
    inverter.theta = written - applied.replace(tzinfo=None)
    inverter.set_at = applied
    outcome = verify_readback(state, inverter.read(send + timedelta(seconds=3)), CFG)
    assert outcome.ok, (request, outcome.error)
    log.writes.append((request.kind, send))
    return outcome.state


def _simulate(drift_s_per_day: float, days: int = 400) -> Log:
    start = utc(2026, 12, 20, 0, 17, 20)
    inverter = VirtualClock(utc_offset(LA, start), start, drift_s_per_day)
    state = DeviceClockState.initial(start)
    log = Log()
    t = start
    end = start + timedelta(days=days)
    step = timedelta(minutes=30)
    while t < end:
        reading = inverter.read(t)
        ctx = EvalContext(
            tz=LA,
            now_utc=t,
            config=CFG,
            trim_enabled=True,
            transport_kind=TransportKind.MODBUS_TCP,
        )
        result = evaluate(state, reading, ctx)
        state = result.state
        if isinstance(result.decision, Latch):
            log.latches.append(result.decision)
        if isinstance(result.decision, WriteRequest):
            state = _execute(state, result.decision, t, inverter, log)
        if state.phase is Phase.IDLE and result.offset is not None:
            log.max_idle_offset = max(log.max_idle_offset, abs(result.offset.total_seconds()))
        t += step + timedelta(seconds=7)  # drift the tick phase through the minute
    return log


def _max_in_window(stamps: list[datetime], window: timedelta) -> int:
    best = 0
    for i, first in enumerate(stamps):
        best = max(best, sum(1 for other in stamps[i:] if other - first < window))
    return best


@pytest.mark.parametrize("drift", [1.5, -1.0])
def test_four_hundred_days(drift: float) -> None:
    log = _simulate(drift)
    assert log.latches == []
    dst = [at for kind, at in log.writes if kind is WriteKind.DST_STEP]
    assert len(dst) == 2
    assert SPRING + timedelta(hours=2) <= dst[0] <= SPRING + timedelta(hours=4)
    assert FALL + timedelta(hours=2) <= dst[1] <= FALL + timedelta(hours=4)
    kinds = {kind for kind, _ in log.writes}
    assert WriteKind.DST_CORRECT_BACK not in kinds and WriteKind.ROLLBACK not in kinds
    trims = [at for kind, at in log.writes if kind is WriteKind.TRIM]
    assert trims, "drift should have needed trims"
    assert _max_in_window(trims, CFG.trim_budget_window) <= CFG.trim_budget_count
    assert log.max_idle_offset <= 32.0


def test_heavy_drift_respects_budget() -> None:
    log = _simulate(6.0, days=120)
    trims = [at for kind, at in log.writes if kind is WriteKind.TRIM]
    assert _max_in_window(trims, CFG.trim_budget_window) <= CFG.trim_budget_count
    assert log.latches == []
