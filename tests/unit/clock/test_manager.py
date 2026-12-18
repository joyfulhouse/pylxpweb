"""Observe-mode manager: never writes, reports would-write once, host trust, persistence."""

from __future__ import annotations

from contextlib import AbstractAsyncContextManager, nullcontext
from datetime import UTC, datetime, time, timedelta

import pytest

from pylxpweb.clock.codec import encode_clock
from pylxpweb.clock.config import ClockDisciplineConfig, TransportKind
from pylxpweb.clock.errors import ClockWriteNotPermitted
from pylxpweb.clock.manager import ClockDisciplineManager, ClockMode
from pylxpweb.clock.model import RawClockRead
from pylxpweb.clock.policy import Defer, IssueSignal, WriteRequest
from pylxpweb.clock.state import (
    DeviceClockState,
    IntentStatus,
    Phase,
    WriteIntent,
    WriteKind,
)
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
    # I-13: the blocked proposal is reported, then once more when guards pass.
    assert len(would) == 2
    assert all(w.startswith("dst_step") for w in would)
    assert "guards blocked" in would[0]
    assert would[1].endswith("guards ok")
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
    # I-12: the start-up grace owns the reading, so no signal yet.
    assert report.issue_signals == ()
    assert report.state_changed
    clock.advance(2 * HOUR + timedelta(minutes=1))
    report = await manager.tick()
    assert report.issue_signals == (IssueSignal.UNRECOGNISED_OFFSET,)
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


# ---------------------------------------------------------------------------
# #439 review round 1 regressions
# ---------------------------------------------------------------------------


def _inject_verified(manager: ClockDisciplineManager, at: datetime) -> None:
    """Give SERIAL a verified, unchecked trim as an executor would leave it."""
    state = manager.states[SERIAL]
    assert state.last_reading is not None
    intent = WriteIntent(
        kind=WriteKind.TRIM,
        target_theta=-7 * HOUR,
        created_utc=at,
        status=IntentStatus.VERIFIED,
        sent_utc=at,
        verified_utc=at,
        verified_theta=state.last_reading.theta,
    )
    blob = manager.dump_state()
    entry = dict(blob[SERIAL])  # type: ignore[arg-type]
    entry["intent"] = intent.to_dict()
    manager.restore_state({SERIAL: entry})
    assert manager.states[SERIAL].intent == intent


@pytest.mark.parametrize("frozen", [False, True])
async def test_s_m1_verified_intent_gets_its_tick_check(frozen: bool) -> None:
    clock = Clock(utc(2027, 6, 10, 16, 0, 20))
    port = FakePort(clock, -7 * HOUR)
    manager = _manager(clock, {SERIAL: port})
    first = await manager.tick()
    assert first.next_tick_due - first.at == timedelta(minutes=60)
    verified_at = clock.now
    _inject_verified(manager, verified_at)
    report = await manager.tick()
    config = ClockDisciplineConfig()
    due = verified_at + config.tick_check_min + config.tick_check_headroom
    assert report.next_tick_due == due
    clock.advance(due - clock.now)
    if frozen:  # the clock shows the verify time again 90 s later
        port.theta -= due - verified_at
    checked = await manager.tick()
    kinds = [e.kind for e in checked.members[0].events]
    if frozen:
        assert IssueSignal.NOT_TICKING in checked.issue_signals
    else:
        assert "tick_check_ok" in kinds
        assert manager.states[SERIAL].intent is not None
        assert manager.states[SERIAL].intent.tick_checked  # type: ignore[union-attr]
        assert checked.next_tick_due - checked.at == timedelta(minutes=60)


async def test_s_m1_tick_check_reachable_at_active_cadence() -> None:
    """Even a missed short tick lands inside the window at the active cadence."""
    config = ClockDisciplineConfig()
    assert config.tick_active + config.tick_check_headroom < config.tick_check_max
    # ...and the window stays short of the smallest real step (30 min).
    assert config.tick_check_max < timedelta(minutes=30)


async def test_s_m1_short_tick_not_scheduled_past_window() -> None:
    clock = Clock(utc(2027, 6, 10, 16, 0, 20))
    manager = _manager(clock, {SERIAL: FakePort(clock, -7 * HOUR)})
    await manager.tick()
    _inject_verified(manager, clock.now - timedelta(minutes=25))
    report = await manager.tick()
    assert report.next_tick_due - report.at == timedelta(minutes=60)


async def test_s_m3_epoch_host_reanchors_once_trusted() -> None:
    clock = Clock(datetime(1970, 1, 1, 0, 5, tzinfo=UTC))
    # The inverter keeps real time while the host still thinks it is 1970.
    port = FakePort(clock, utc(2027, 6, 10, 9) - clock.now)
    manager = _manager(clock, {SERIAL: port})
    manager.restore_state(None)  # state loss stamped at 1970
    assert manager.states[SERIAL].manager_start.year == 1970
    assert not (await manager.tick()).host_trusted
    clock.now = utc(2027, 6, 10, 16)  # NTP arrives
    clock.mono += 60
    port.theta = -8 * HOUR  # still on standard time, so the grace matters
    assert not (await manager.tick()).host_trusted
    for _ in range(2):
        clock.advance(timedelta(minutes=15))
        report = await manager.tick()
    assert report.host_trusted
    state = manager.states[SERIAL]
    assert state.manager_start == report.at
    assert state.trim_suspended_until == report.at + timedelta(hours=24)
    assert state.trim_suspend_reason == "state_lost"
    # Start-up grace now runs from the trusted start, not from 1970.
    assert state.phase is Phase.DST_GRACE
    assert state.grace_until == report.at + 2 * HOUR


async def test_s_m3_restore_reanchors_persisted_1970_stamps() -> None:
    now = utc(2027, 6, 10, 16)
    bad = DeviceClockState.fresh_after_loss(datetime(1970, 1, 1, tzinfo=UTC))
    clock = Clock(now)
    manager = _manager(clock, {SERIAL: FakePort(clock, -7 * HOUR)})
    manager.restore_state({SERIAL: bad.to_dict()})
    state = manager.states[SERIAL]
    assert state.manager_start == now
    assert state.trim_suspended_until == now + timedelta(hours=24)


def test_s_m3_reanchor_other_suspensions_use_full_length() -> None:
    now = utc(2027, 6, 10, 16)
    state = DeviceClockState.initial(now).with_changes(
        trim_suspended_until=datetime(1970, 1, 31, tzinfo=UTC), trim_suspend_reason="external_set"
    )
    again = state.reanchored(now, min_year=2025, trim_suspend=timedelta(days=30))
    assert again.trim_suspended_until == now + timedelta(days=30)
    assert again.manager_start == now
    assert state.reanchored(now, min_year=1960, trim_suspend=timedelta(days=30)) is state


class JumpingPort(FakePort):
    """A port during whose read the host wall clock steps by ``jump``."""

    def __init__(self, clock: Clock, theta: timedelta, jump: timedelta) -> None:
        super().__init__(clock, theta)
        self.jump = jump

    async def read_words(self) -> RawClockRead:
        raw = await super().read_words()
        self.clock.now += self.jump  # wall only; monotonic does not move
        return raw


async def test_i6_host_jump_during_member_reads_distrusts_the_tick() -> None:
    clock = Clock(utc(2027, 6, 10, 16))
    first = JumpingPort(clock, -7 * HOUR, jump=HOUR)
    second = FakePort(clock, -8 * HOUR)
    manager = _manager(clock, {SERIAL: first, SERIAL_B: second})
    report = await manager.tick()
    assert not report.host_trusted
    assert any(e.detail == "jump_during_reads" for e in report.events)
    # Both members, including the one read before the jump, are deferred.
    assert [m.decision for m in report.members] == [Defer("host_untrusted")] * 2


async def test_i6_wall_jump_inside_one_read_rejects_the_reading() -> None:
    class SplitPort(FakePort):
        async def read_words(self) -> RawClockRead:
            raw = await super().read_words()
            return RawClockRead(
                raw.words, raw.sent_utc, raw.received_utc + HOUR, raw.sent_mono, raw.received_mono
            )

    clock = Clock(utc(2027, 6, 10, 16))
    manager = _manager(clock, {SERIAL: SplitPort(clock, -7 * HOUR)})
    member = (await manager.tick()).members[0]
    assert member.reading is None
    assert member.read_error == "ClockUnavailable"


# ---------------------------------------------------------------------------
# #439 review round 2 regressions
# ---------------------------------------------------------------------------


async def test_r2_reanchor_alone_reports_state_changed() -> None:
    """Round 2 #1: a re-anchor must be persisted even when the read then fails."""
    clock = Clock(utc(2027, 6, 10, 16))
    port = FakePort(clock, -7 * HOUR)
    port.fail = TransportReadError("timeout")
    manager = _manager(clock, {SERIAL: port})
    # Restored while the host was at 1970, so the stamps are implausible.
    stale = DeviceClockState.fresh_after_loss(datetime(1970, 1, 1, tzinfo=UTC))
    manager._states[SERIAL] = stale  # as if restored before NTP; restore() would re-anchor
    report = await manager.tick()
    assert report.members[0].decision == Defer("no_reading")
    assert manager.states[SERIAL].manager_start == report.at
    assert report.state_changed


async def test_r2_second_jump_after_jump_during_reads_is_still_caught() -> None:
    """Round 2 #2: the post-jump stamps are the next baseline, not None."""
    clock = Clock(utc(2027, 6, 10, 16))
    port = JumpingPort(clock, -7 * HOUR, jump=timedelta(seconds=60))
    manager = _manager(clock, {SERIAL: port})
    first = await manager.tick()
    assert not first.host_trusted
    port.jump = timedelta(0)
    clock.advance(timedelta(minutes=15), wall_jump=timedelta(seconds=120))  # jumps again
    second = await manager.tick()
    assert not second.host_trusted
    assert manager._host_good_streak == 0
    # Recovery still needs two clean intervals after the last jump.
    clock.advance(timedelta(minutes=15))
    assert not (await manager.tick()).host_trusted
    clock.advance(timedelta(minutes=15))
    assert (await manager.tick()).host_trusted


async def test_r2_untrusted_tick_never_reanchors() -> None:
    """Round 2 D-1: re-anchoring waits until the host held steady across the reads."""
    clock = Clock(utc(2027, 6, 10, 16))
    port = JumpingPort(clock, -7 * HOUR, jump=timedelta(seconds=60))
    manager = _manager(clock, {SERIAL: port})
    stale = DeviceClockState.fresh_after_loss(datetime(1970, 1, 1, tzinfo=UTC))
    manager._states[SERIAL] = stale
    report = await manager.tick()
    assert not report.host_trusted
    assert manager.states[SERIAL] == stale
    assert not report.state_changed


async def test_r2_next_tick_due_uses_post_read_wall() -> None:
    """Round 2 D-2: after a jump during the reads, schedule from the moved clock."""
    clock = Clock(utc(2027, 6, 10, 16))
    manager = _manager(clock, {SERIAL: JumpingPort(clock, -7 * HOUR, jump=HOUR)})
    report = await manager.tick()
    assert not report.host_trusted
    assert report.next_tick_due == clock.now + timedelta(minutes=60)
    assert report.next_tick_due - report.at == 2 * HOUR
