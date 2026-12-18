"""Observe-mode clock-discipline manager.

Phase 0 of eg4_web_monitor#728: the manager reads every member's clock,
runs the pure policy, and reports what it *would* do, including a dry run of
the pre-send guards. It never writes. Constructing it in any other mode
raises ``ClockWriteNotPermitted``.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, tzinfo
from datetime import time as dt_time
from enum import StrEnum

from pylxpweb.exceptions import LuxpowerError

from .config import ClockDisciplineConfig
from .errors import ClockWriteNotPermitted
from .guards import GuardResult, check_write_guards
from .model import Bucket, ClockReading
from .policy import (
    ClockEvent,
    Decision,
    EvalContext,
    IssueSignal,
    WriteRequest,
    evaluate,
    note_cloud_dst_flip,
)
from .port import ClockPort
from .state import DeviceClockState, IntentStatus, Phase


class ClockMode(StrEnum):
    """Manager operating mode."""

    OBSERVE = "observe"
    ACT = "act"


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class MemberReport:
    """What one member's tick found."""

    serial: str
    reading: ClockReading | None
    decision: Decision
    bucket: Bucket | None
    offset: timedelta | None
    events: tuple[ClockEvent, ...]
    issue_signals: tuple[IssueSignal, ...]
    dry_run: GuardResult | None = None
    read_error: str | None = None


@dataclass(frozen=True, slots=True)
class TickReport:
    """Result of one manager tick."""

    at: datetime
    host_trusted: bool
    members: tuple[MemberReport, ...]
    state_changed: bool
    next_tick_due: datetime
    events: tuple[ClockEvent, ...] = field(default=())

    @property
    def issue_signals(self) -> tuple[IssueSignal, ...]:
        """Every member's signals, de-duplicated."""
        seen: list[IssueSignal] = []
        for member in self.members:
            for signal in member.issue_signals:
                if signal not in seen:
                    seen.append(signal)
        return tuple(seen)


class ClockDisciplineManager:
    """Reads clocks, evaluates the policy, records would-write events. Never writes."""

    def __init__(
        self,
        tz: tzinfo,
        members: Mapping[str, ClockPort],
        *,
        config: ClockDisciplineConfig | None = None,
        mode: ClockMode = ClockMode.OBSERVE,
        trim_enabled: bool = False,
        trim_threshold: timedelta | None = None,
        hybrid: bool = False,
        ha_authority: bool = False,
        schedule_boundaries: Mapping[str, Iterable[dt_time]] | None = None,
        wall: Callable[[], datetime] = _utc_now,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        """Create a manager.

        Args:
            tz: Home Assistant time zone.
            members: Serial to clock port.
            config: Thresholds (defaults to the design values).
            mode: Only ``ClockMode.OBSERVE`` is accepted in this release.
            trim_enabled: Evaluate the trim regime (dry run only).
            trim_threshold: Requested trim threshold (raised to the transport floor).
            hybrid: The host also runs the cloud DST sync (HYBRID mode).
            ha_authority: The owner opted in to HA being the clock authority.
            schedule_boundaries: Serial to local schedule edge times for the dry-run guards.
            wall: UTC wall-clock source.
            monotonic: Monotonic clock source.

        Raises:
            ClockWriteNotPermitted: ``mode`` is not ``OBSERVE``.
        """
        if mode is not ClockMode.OBSERVE:
            raise ClockWriteNotPermitted("only observe mode is available in this release")
        self._tz = tz
        self._members = dict(members)
        self._config = config or ClockDisciplineConfig()
        self._trim_enabled = trim_enabled
        self._trim_threshold = trim_threshold
        self._hybrid = hybrid
        self._ha_authority = ha_authority
        self._schedule = {key: tuple(value) for key, value in (schedule_boundaries or {}).items()}
        self._wall = wall
        self._monotonic = monotonic
        now = wall()
        self._states: dict[str, DeviceClockState] = {
            serial: DeviceClockState.initial(now) for serial in self._members
        }
        self._host_trusted = True
        self._host_good_streak = 0
        self._last_host: tuple[datetime, float] | None = None

    @property
    def mode(self) -> ClockMode:
        """Always ``OBSERVE`` in this release."""
        return ClockMode.OBSERVE

    @property
    def states(self) -> Mapping[str, DeviceClockState]:
        """Current per-member state."""
        return dict(self._states)

    def note_cloud_dst_flip(self, at_utc: datetime | None = None) -> None:
        """Record a real change of the cloud DST flag (not a no-op sync)."""
        at = at_utc or self._wall()
        for serial, state in self._states.items():
            self._states[serial] = note_cloud_dst_flip(state, at, self._config)

    def dump_state(self) -> dict[str, object]:
        """Serialise every member's state for persistence."""
        return {serial: state.to_dict() for serial, state in self._states.items()}

    def restore_state(self, data: Mapping[str, object] | None) -> None:
        """Restore persisted state; a missing or bad entry restarts as state loss."""
        now = self._wall()
        source = data if isinstance(data, Mapping) else {}
        for serial in self._members:
            entry = source.get(serial)
            self._states[serial] = DeviceClockState.from_dict(
                entry if isinstance(entry, Mapping) else None, now_utc=now
            )
        if now.year >= self._config.host_min_year:
            self._reanchor(now)

    def _reanchor(self, now: datetime) -> None:
        for serial, state in self._states.items():
            self._states[serial] = state.reanchored(
                now,
                min_year=self._config.host_min_year,
                trim_suspend=self._config.trim_suspend,
            )

    def _check_host(self, now: datetime, mono: float) -> tuple[bool, ClockEvent | None]:
        config = self._config
        good = now.year >= config.host_min_year
        if good and self._last_host is not None:
            last_wall, last_mono = self._last_host
            skew = abs((now - last_wall).total_seconds() - (mono - last_mono))
            good = skew <= config.host_skew_max.total_seconds()
        self._last_host = (now, mono)
        event: ClockEvent | None = None
        if not good:
            if self._host_trusted:
                event = ClockEvent("host_clock_untrusted", now)
            self._host_trusted = False
            self._host_good_streak = 0
        elif not self._host_trusted:
            self._host_good_streak += 1
            if self._host_good_streak >= 2:
                self._host_trusted = True
                event = ClockEvent("host_clock_trusted", now)
        return self._host_trusted, event

    async def _read(self, port: ClockPort) -> tuple[ClockReading | None, str | None]:
        try:
            raw = await port.read_words()
            skew = self._config.read_skew_max.total_seconds()
            return ClockReading.from_raw(raw, skew_max_s=skew), None
        except (LuxpowerError, OSError, TimeoutError) as err:
            # ClockError (decode failure, host jump mid-read) is a LuxpowerError.
            return None, type(err).__name__

    def _dry_run(
        self, serial: str, state: DeviceClockState, reading: ClockReading, request: WriteRequest
    ) -> GuardResult:
        send = max(self._wall(), reading.utc_mid)
        return check_write_guards(
            kind=request.kind,
            reading=reading,
            send_utc=send,
            tz=self._tz,
            target_theta=request.target_theta,
            compensation=timedelta(seconds=reading.rtt_s / 2),
            epoch=state.epoch,
            config=self._config,
            schedule_boundaries=self._schedule.get(serial, ()),
        )

    def _span_trusted(self, start: tuple[datetime, float]) -> bool:
        """Re-check the host across the member reads (I-6).

        On a jump the post-jump stamps become the next tick's baseline, so a
        second jump before that tick is still caught by its skew check.
        """
        end = (self._wall(), self._monotonic())
        wall_span = (end[0] - start[0]).total_seconds()
        mono_span = end[1] - start[1]
        if abs(wall_span - mono_span) <= self._config.host_skew_max.total_seconds():
            return True
        self._last_host = end
        return False

    def _next_tick(self, now: datetime) -> datetime:
        """Cadence, shortened so a fresh verify gets its tick check (S-M1)."""
        config = self._config
        active = any(
            state.phase in (Phase.DST_GRACE, Phase.DST_WATCH) or state.trim_candidate is not None
            for state in self._states.values()
        )
        due = now + (config.tick_active if active else config.tick_idle)
        for state in self._states.values():
            intent = state.intent
            if (
                intent is None
                or intent.status is not IntentStatus.VERIFIED
                or intent.tick_checked
                or intent.verified_utc is None
            ):
                continue
            deadline = intent.verified_utc + config.tick_check_max
            if now >= deadline:
                continue
            check = max(
                intent.verified_utc + config.tick_check_min + config.tick_check_headroom,
                now + config.tick_check_headroom,
            )
            due = min(due, min(check, deadline))
        return due

    async def tick(self) -> TickReport:
        """Read every member once and evaluate. Never writes.

        All members are read first and the host clock is re-checked across
        the reads, so a wall-clock jump during the reads distrusts the host
        for this tick instead of skewing the readings taken after it.
        """
        now = self._wall()
        start = (now, self._monotonic())
        # Snapshot first: state_changed is judged against this, so a
        # re-anchor alone is reported even when the read then fails.
        before = dict(self._states)
        trusted, host_event = self._check_host(*start)
        events: list[ClockEvent] = [] if host_event is None else [host_event]
        reads = [(serial, port, *await self._read(port)) for serial, port in self._members.items()]
        if trusted and not self._span_trusted(start):
            trusted = False
            self._host_trusted = False
            self._host_good_streak = 0
            events.append(ClockEvent("host_clock_untrusted", self._wall(), "jump_during_reads"))
        if trusted:
            # Only once the host held steady across the reads: an untrusted
            # tick never changes state.
            self._reanchor(self._wall())
        reports: list[MemberReport] = []
        for serial, port, reading, error in reads:
            state = self._states[serial]
            ctx = EvalContext(
                tz=self._tz,
                now_utc=self._wall(),
                config=self._config,
                host_trusted=trusted,
                trim_enabled=self._trim_enabled,
                trim_threshold=self._trim_threshold,
                transport_kind=port.transport_kind,
                hybrid=self._hybrid,
                ha_authority=self._ha_authority,
            )
            result = evaluate(state, reading, ctx)
            new_state = result.state
            member_events = list(result.events)
            dry_run: GuardResult | None = None
            decision = result.decision
            if isinstance(decision, WriteRequest) and reading is not None:
                dry_run = self._dry_run(serial, new_state, reading, decision)
                # Report a proposal once, plus once more when its guards first
                # pass: a blocked report must not hide a later "guards ok"
                # (I-13). Once ok is reported, a later block does not repeat.
                previous = new_state.would_write_key
                ok = dry_run.ok or previous == f"{decision.key}:ok"
                key = f"{decision.key}:{'ok' if ok else 'blocked'}"
                if key != previous:
                    new_state = new_state.with_changes(would_write_key=key)
                    member_events.append(
                        ClockEvent(
                            "would_write",
                            ctx.now_utc,
                            f"{decision.kind.value}: {decision.reason}; guards "
                            + ("ok" if dry_run.ok else f"blocked ({dry_run.reason})"),
                        )
                    )
            if error is not None:
                member_events.append(ClockEvent("read_failed", ctx.now_utc, error))
            self._states[serial] = new_state
            reports.append(
                MemberReport(
                    serial=serial,
                    reading=reading,
                    decision=decision,
                    bucket=result.bucket,
                    offset=result.offset,
                    events=tuple(member_events),
                    issue_signals=result.issue_signals,
                    dry_run=dry_run,
                    read_error=error,
                )
            )
        changed = any(self._states[serial] != before.get(serial) for serial in self._states)
        return TickReport(
            at=now,
            host_trusted=trusted,
            members=tuple(reports),
            state_changed=changed,
            # From the host clock after the reads, which a jump may have moved.
            next_tick_due=self._next_tick(self._wall()),
            events=tuple(events),
        )
