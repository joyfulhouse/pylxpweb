"""Observe-mode manager: never writes, reports would-write once, host trust, persistence."""

from __future__ import annotations

from contextlib import AbstractAsyncContextManager, nullcontext
from datetime import datetime, time, timedelta

import pytest

from pylxpweb.clock.codec import encode_clock
from pylxpweb.clock.config import TransportKind
from pylxpweb.clock.errors import ClockWriteNotPermitted
from pylxpweb.clock.manager import ClockDisciplineManager, ClockMode
from pylxpweb.clock.model import RawClockRead
from pylxpweb.clock.policy import Defer, IssueSignal, WriteRequest
from pylxpweb.clock.state import Phase
from pylxpweb.clock.zone import utc_offset
from pylxpweb.transports.exceptions import TransportReadError

from ._support import LA, SERIAL, SERIAL_B, utc

HOUR = timedelta(hours=1)


class Clock:
    """Controllable host wall and monotonic clocks."""

    def __init__(self, start: datetime) -> None:
        self.now = start
        self.mono = 1000.0

    def advance(self, delta: timedelta, *, wall_jump: timedelta = timedelta(0)) -> None:
        self.now += delta + wall_jump
        self.mono += delta.total_seconds()

    def wall(self) -> datetime:
        return self.now

    def monotonic(self) -> float:
        return self.mono


class FakePort:
    """A virtual inverter clock showing UTC plus a fixed offset. Writing fails the test."""

    def __init__(
        self, clock: Clock, theta: timedelta, kind: TransportKind = TransportKind.MODBUS_TCP
    ):
        self.clock = clock
        self.theta = theta
        self.kind = kind
        self.reads = 0
        self.fail: Exception | None = None

    @property
    def transport_kind(self) -> TransportKind:
        return self.kind

    async def read_words(self) -> RawClockRead:
        if self.fail is not None:
            raise self.fail
        self.reads += 1
        now = self.clock.now
        shown = (now + self.theta).replace(tzinfo=None, microsecond=0)
        return RawClockRead(encode_clock(shown), now, now + timedelta(milliseconds=100), 0.0, 0.1)

    async def write_words(self, words: tuple[int, int, int]) -> None:
        raise AssertionError("observe mode must never write")

    def transaction(self) -> AbstractAsyncContextManager[None]:
        return nullcontext()


def _manager(clock: Clock, ports: dict[str, FakePort], **kw: object) -> ClockDisciplineManager:
    return ClockDisciplineManager(
        LA,
        ports,
        wall=clock.wall,
        monotonic=clock.monotonic,
        **kw,  # type: ignore[arg-type]
    )


def test_act_mode_refused() -> None:
    with pytest.raises(ClockWriteNotPermitted):
        ClockDisciplineManager(LA, {}, mode=ClockMode.ACT)
    assert ClockDisciplineManager(LA, {}).mode is ClockMode.OBSERVE


async def test_issue_728_observe_reports_would_write_once() -> None:
    start = utc(2027, 6, 10, 16, 0, 20)
    clock = Clock(start)
    stale = FakePort(clock, -8 * HOUR)
    synced = FakePort(clock, -7 * HOUR + timedelta(seconds=2))
    manager = _manager(clock, {SERIAL: stale, SERIAL_B: synced})
    would: list[str] = []
    decisions = []
    for _ in range(16):  # four hours at the active cadence
        report = await manager.tick()
        member = report.members[0]
        decisions.append(member.decision)
        would += [
            e.detail or "" for m in report.members for e in m.events if e.kind == "would_write"
        ]
        assert report.next_tick_due - report.at == timedelta(minutes=15)
        clock.advance(timedelta(minutes=15))
    assert decisions[0] == Defer("grace")
    assert isinstance(decisions[-1], WriteRequest)
    assert len(would) == 1
    assert would[0].startswith("dst_step")
    assert manager.states[SERIAL].phase is Phase.DST_GRACE  # nothing assumed written
    assert manager.states[SERIAL_B].phase is Phase.IDLE
    assert stale.reads == 16


async def test_dry_run_guard_result_is_reported() -> None:
    start = utc(2027, 6, 10, 16, 0, 20)
    clock = Clock(start)
    port = FakePort(clock, -8 * HOUR)
    manager = _manager(clock, {SERIAL: port}, schedule_boundaries={SERIAL: [time(11, 0)]})
    report = None
    for _ in range(9):
        report = await manager.tick()
        clock.advance(timedelta(minutes=15))
    assert report is not None
    member = report.members[0]
    assert isinstance(member.decision, WriteRequest)
    assert member.dry_run is not None
    # 11:00:20 PDT target sits on the 11:00 schedule edge.
    assert member.dry_run.reason == "inverter_minute_outside_window" or not member.dry_run.ok


async def test_idle_cadence_and_trim_dry_run() -> None:
    start = utc(2027, 6, 10, 16, 20, 0)  # inverter second 40: inside the guard window
    clock = Clock(start)
    port = FakePort(clock, -7 * HOUR + timedelta(seconds=40))
    manager = _manager(clock, {SERIAL: port}, trim_enabled=True)
    settle = await manager.tick()  # first tick leaves the initial grace (clock is in sync)
    assert manager.states[SERIAL].phase is Phase.IDLE
    assert settle.members[0].decision.reason == "in_sync"  # type: ignore[union-attr]
    clock.advance(timedelta(minutes=15))
    first = await manager.tick()
    assert first.members[0].decision == Defer("trim_confirming")
    assert first.next_tick_due - first.at == timedelta(minutes=15)
    clock.advance(HOUR)
    second = await manager.tick()
    decision = second.members[0].decision
    assert isinstance(decision, WriteRequest) and decision.kind.value == "trim"
    assert second.members[0].dry_run is not None and second.members[0].dry_run.ok
    in_sync = FakePort(clock, -7 * HOUR)
    quiet = _manager(clock, {SERIAL: in_sync})
    report = await quiet.tick()
    assert report.next_tick_due - report.at == timedelta(minutes=60)


async def test_read_failure_is_reported() -> None:
    clock = Clock(utc(2027, 6, 10, 16))
    port = FakePort(clock, -7 * HOUR)
    port.fail = TransportReadError("timeout")
    manager = _manager(clock, {SERIAL: port})
    report = await manager.tick()
    member = report.members[0]
    assert member.reading is None
    assert member.read_error == "TransportReadError"
    assert member.decision == Defer("no_reading")
    assert any(e.kind == "read_failed" for e in member.events)


async def test_host_clock_trust() -> None:
    clock = Clock(utc(2027, 6, 10, 16))
    port = FakePort(clock, -7 * HOUR)
    manager = _manager(clock, {SERIAL: port})
    assert (await manager.tick()).host_trusted
    clock.advance(timedelta(minutes=15), wall_jump=HOUR)
    bad = await manager.tick()
    assert not bad.host_trusted
    assert bad.members[0].decision == Defer("host_untrusted")
    assert any(e.kind == "host_clock_untrusted" for e in bad.events)
    clock.advance(timedelta(minutes=15))
    assert not (await manager.tick()).host_trusted
    clock.advance(timedelta(minutes=15))
    recovered = await manager.tick()
    assert recovered.host_trusted
    assert any(e.kind == "host_clock_trusted" for e in recovered.events)


async def test_host_year_sanity() -> None:
    clock = Clock(datetime(2001, 1, 1, tzinfo=utc(2027, 1, 1).tzinfo))
    manager = _manager(clock, {SERIAL: FakePort(clock, timedelta(days=365 * 26))})
    assert not (await manager.tick()).host_trusted


async def test_signals_aggregate_and_persistence() -> None:
    start = utc(2027, 6, 10, 16)
    clock = Clock(start)
    odd = FakePort(clock, -7 * HOUR + timedelta(minutes=37))
    manager = _manager(clock, {SERIAL: odd})
    report = await manager.tick()
    assert report.issue_signals == (IssueSignal.UNRECOGNISED_OFFSET,)
    assert report.state_changed
    blob = manager.dump_state()
    other = _manager(clock, {SERIAL: odd})
    other.restore_state(blob)
    assert other.states == manager.states
    lost = _manager(clock, {SERIAL: odd})
    lost.restore_state(None)
    assert lost.states[SERIAL].trim_suspend_reason == "state_lost"


async def test_cloud_flip_extends_grace() -> None:
    start = utc(2027, 6, 10, 16)
    clock = Clock(start)
    manager = _manager(clock, {SERIAL: FakePort(clock, -8 * HOUR)})
    await manager.tick()
    assert manager.states[SERIAL].grace_until == start + 2 * HOUR
    manager.note_cloud_dst_flip(start + 90 * timedelta(minutes=1))
    assert manager.states[SERIAL].grace_until == start + 150 * timedelta(minutes=1)
    assert utc_offset(LA, start) == -7 * HOUR
