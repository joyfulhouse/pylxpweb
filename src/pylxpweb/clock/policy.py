"""Pure clock-discipline policy (DESIGN v4, eg4_web_monitor#728).

``evaluate()`` takes the persisted state, one fresh reading and a context,
and returns a decision plus the next state. It performs no I/O and never
writes; a ``WriteRequest`` is only a proposal. The intent lifecycle functions
(``begin_intent`` … ``verify_readback``) are what a future executor will call
around a write, and are what make budgets charge only dispatched writes.

Two regimes, mutually exclusive:

* DST: after a zone transition, wait out the grace period (the cloud or the
  firmware may fix the clock), require a settled stale reading, step once,
  watch for 26 h. A doubled clock gets one correct-back; anything else
  latches until the next epoch.
* Trim: only while idle and in sync with the zone offset, correct slow drift
  above the threshold, confirmed on two readings an hour apart, within a
  small budget, standing down for 30 days if anything else sets the clock.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, tzinfo
from enum import StrEnum

from .config import (
    TRIM_PROVEN_WINDOW_COUNT,
    TRIM_WRITES_KEPT,
    ClockDisciplineConfig,
    TransportKind,
)
from .drift import fit_drift
from .errors import ClockError
from .model import Bucket, ClockReading, classify, external_jump
from .state import (
    RECENT_READINGS_MAX,
    TRIM_HISTORY_MAX,
    DeviceClockState,
    IntentStatus,
    LatchReason,
    Phase,
    ReadingSnapshot,
    TrimRecord,
    WriteIntent,
    WriteKind,
)
from .zone import ZoneEpoch, advance_epoch, local_wall, require_utc, utc_offset

CLOUD_FLIP_LOOKBACK = timedelta(hours=12)
"""A cloud DST flip this long before a transition still belongs to it."""


class IssueSignal(StrEnum):
    """Conditions a host may surface (Phase 0 surfaces none as Repairs)."""

    UNRECOGNISED_OFFSET = "dst_clock_unrecognised_offset"
    CONFLICT = "dst_clock_conflict"
    REVERTED = "dst_clock_reverted"
    DOUBLED_EXTERNAL = "dst_clock_doubled_external"
    BUDGET_EXHAUSTED = "dst_clock_budget_exhausted"
    VERIFY_FAILED = "dst_clock_verify_failed"
    NOT_TICKING = "clock_not_ticking"
    TRIM_EXTERNAL_SETTER = "clock_trim_external_setter"
    TRIM_VERIFY_FAILED = "clock_trim_verify_failed"
    GROUP_ROLLBACK = "dst_clock_group_rollback"
    GROUP_SPLIT = "dst_clock_group_split"


@dataclass(frozen=True, slots=True)
class Noop:
    """Nothing to do."""

    reason: str


@dataclass(frozen=True, slots=True)
class Defer:
    """Something may need doing, but not yet."""

    reason: str


@dataclass(frozen=True, slots=True)
class WriteRequest:
    """A proposed write. ``key`` identifies the trigger for de-duplication."""

    kind: WriteKind
    target_theta: timedelta
    reason: str
    key: str


@dataclass(frozen=True, slots=True)
class Latch:
    """DST handling stopped for the rest of the epoch."""

    reason: LatchReason


Decision = Noop | Defer | WriteRequest | Latch


@dataclass(frozen=True, slots=True)
class ClockEvent:
    """Something worth recording in diagnostics."""

    kind: str
    at: datetime
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class EvalContext:
    """Per-evaluation inputs that are not part of persisted state."""

    tz: tzinfo
    now_utc: datetime
    config: ClockDisciplineConfig = field(default_factory=ClockDisciplineConfig)
    host_trusted: bool = True
    trim_enabled: bool = False
    trim_threshold: timedelta | None = None
    transport_kind: TransportKind = TransportKind.UNKNOWN
    hybrid: bool = False
    ha_authority: bool = False
    trim_budget_proven: bool = False


@dataclass(frozen=True, slots=True)
class Evaluation:
    """Result of one evaluation."""

    decision: Decision
    state: DeviceClockState
    events: tuple[ClockEvent, ...] = ()
    issue_signals: tuple[IssueSignal, ...] = ()
    bucket: Bucket | None = None
    offset: timedelta | None = None


class _Acc:
    """Mutable accumulator for one evaluation."""

    def __init__(self, state: DeviceClockState, now: datetime) -> None:
        self.state = state
        self.now = now
        self.events: list[ClockEvent] = []
        self.signals: list[IssueSignal] = []

    def event(self, kind: str, detail: str | None = None) -> None:
        self.events.append(ClockEvent(kind, self.now, detail))

    def signal(self, signal: IssueSignal) -> None:
        if signal not in self.signals:
            self.signals.append(signal)

    def update(self, **changes: object) -> None:
        self.state = self.state.with_changes(**changes)

    def result(
        self,
        decision: Decision,
        bucket: Bucket | None = None,
        offset: timedelta | None = None,
    ) -> Evaluation:
        return Evaluation(
            decision=decision,
            state=self.state,
            events=tuple(self.events),
            issue_signals=tuple(self.signals),
            bucket=bucket,
            offset=offset,
        )


# ---------------------------------------------------------------------------
# Grace
# ---------------------------------------------------------------------------


def grace_deadline(
    transition_utc: datetime,
    manager_start: datetime,
    cloud_flip_utc: datetime | None,
    config: ClockDisciplineConfig,
) -> datetime:
    """When the DST grace period ends.

    ``max(min(max(T + G, flip + quiet), max(T, start) + cap), start + G)``:
    wait G after the transition, longer if the cloud flipped DST recently
    (it may be about to set the clock), never longer than the cap after the
    later of the transition and manager start, and never shorter than G
    after manager start (mid-epoch first enable or restart).
    """
    t = require_utc(transition_utc)
    start = require_utc(manager_start)
    flip = None if cloud_flip_utc is None else require_utc(cloud_flip_utc)
    base = t + config.grace
    if flip is not None and flip >= t - CLOUD_FLIP_LOOKBACK:
        base = max(base, flip + config.cloud_quiet)
    capped = min(base, max(t, start) + config.grace_cap)
    return max(capped, start + config.grace)


def note_cloud_dst_flip(
    state: DeviceClockState, at_utc: datetime, config: ClockDisciplineConfig
) -> DeviceClockState:
    """Record that the cloud's DST flag really changed (not a no-op sync).

    In grace, the deadline is recomputed so the cloud has a quiet period to
    set the clock itself.
    """
    at = require_utc(at_utc)
    state = state.with_changes(cloud_flip_utc=at)
    if state.phase is Phase.DST_GRACE and state.epoch is not None:
        state = state.with_changes(
            grace_until=grace_deadline(state.epoch.transition_utc, state.manager_start, at, config)
        )
    return state


def _has_dst(epoch: ZoneEpoch | None) -> bool:
    return epoch is not None and epoch.step != timedelta(0)


def _enter_epoch(acc: _Acc, epoch: ZoneEpoch | None, config: ClockDisciplineConfig) -> None:
    previous = acc.state.epoch
    first_seen = previous is None
    forbidden = acc.state.correct_back_forbidden and first_seen
    changes: dict[str, object] = {
        "epoch": epoch,
        "epoch_writes": 0,
        "correct_back_used": False,
        "correct_back_forbidden": forbidden,
        "latch_reason": None,
        "settle_bucket": None,
        "settle_first": None,
        "watch_until": None,
        "would_write_key": None,
        "trim_candidate": None,
        "trim_candidate_sign": 0,
        # A zone transition moves the expected offset; the post-trim revert
        # watch compares against the old one and would misread it (I-9).
        "last_trim_utc": None,
        "last_trim_theta": None,
    }
    stale_intent = acc.state.intent
    if previous is not None and stale_intent is not None:
        # The previous epoch's intent is finished by now (charged, verified,
        # failed or ambiguous). Carried over it would fire the tick check or
        # the ambiguous-step path against the new epoch's expectations (I-7).
        changes["intent"] = None
    if _has_dst(epoch):
        assert epoch is not None
        changes["phase"] = Phase.DST_GRACE
        changes["grace_until"] = grace_deadline(
            epoch.transition_utc, acc.state.manager_start, acc.state.cloud_flip_utc, config
        )
    else:
        changes["phase"] = Phase.IDLE
        changes["grace_until"] = None
    acc.update(**changes)
    if "intent" in changes:
        assert stale_intent is not None
        acc.event("intent_discarded", f"{stale_intent.kind.value}:{stale_intent.status.value}")
    acc.event(
        "epoch_entered",
        None if epoch is None else epoch.transition_utc.isoformat(),
    )


# ---------------------------------------------------------------------------
# Budgets and charging
# ---------------------------------------------------------------------------


def _recent(stamps: Sequence[datetime], now: datetime, window: timedelta) -> list[datetime]:
    return [stamp for stamp in stamps if now - stamp < window]


def trim_budget_available(
    state: DeviceClockState, now_utc: datetime, config: ClockDisciplineConfig, *, proven: bool
) -> bool:
    """Whether a trim may be dispatched now.

    Before write effects are proven: at most ``trim_budget_count`` per
    window. After: at most one per 24 h and eight per window.
    """
    now = require_utc(now_utc)
    in_window = _recent(state.trim_writes, now, config.trim_budget_window)
    if not proven:
        return len(in_window) < config.trim_budget_count
    if _recent(state.trim_writes, now, config.trim_min_interval):
        return False
    return len(in_window) < TRIM_PROVEN_WINDOW_COUNT


def _charge(state: DeviceClockState, kind: WriteKind, at: datetime) -> DeviceClockState:
    """Charge one dispatched (or possibly dispatched) write to its budget.

    Every DST-class write is charged here exactly once, at dispatch or when
    an unsent-or-unknown intent turns ambiguous, so this is also where our own
    hour step ends the post-trim revert watch: a DST write that times out but
    lands must not read as an external setter (S-M2).
    """
    if kind is WriteKind.TRIM:
        # Bounded (I-14); the cap covers the largest per-window budget.
        return state.with_changes(trim_writes=(*state.trim_writes, at)[-TRIM_WRITES_KEPT:])
    changes: dict[str, object] = {
        "epoch_writes": state.epoch_writes + 1,
        "last_trim_utc": None,
        "last_trim_theta": None,
        "trim_candidate": None,
        "trim_candidate_sign": 0,
    }
    if kind is WriteKind.DST_CORRECT_BACK:
        changes["correct_back_used"] = True
    return state.with_changes(**changes)


# ---------------------------------------------------------------------------
# Intent lifecycle (called by an executor around a write)
# ---------------------------------------------------------------------------


def _require_intent(state: DeviceClockState, *statuses: IntentStatus) -> WriteIntent:
    intent = state.intent
    if intent is None or intent.status not in statuses:
        raise ClockError(
            f"no intent in {[s.value for s in statuses]} "
            f"(have {None if intent is None else intent.status.value})"
        )
    return intent


def begin_intent(
    state: DeviceClockState, request: WriteRequest, now_utc: datetime
) -> DeviceClockState:
    """Journal a write intent before any pre-send guard runs."""
    if state.intent is not None and state.intent.status in (
        IntentStatus.PENDING,
        IntentStatus.DISPATCHED,
    ):
        raise ClockError("a clock write is already in flight")
    last = state.last_reading
    return state.with_changes(
        intent=WriteIntent(
            kind=request.kind,
            target_theta=request.target_theta,
            created_utc=require_utc(now_utc),
            theta_before=None if last is None else last.theta,
        )
    )


def abort_intent_pre_send(state: DeviceClockState, reason: str) -> DeviceClockState:
    """A guard stopped the write before sending. Nothing is charged (M2)."""
    intent = _require_intent(state, IntentStatus.PENDING)
    return state.with_changes(
        intent=intent.with_status(IntentStatus.ABORTED_PRE_SEND, reason=reason)
    )


def mark_dispatched(
    state: DeviceClockState,
    *,
    sent_utc: datetime,
    target_wall: datetime,
    words: tuple[int, int, int],
) -> DeviceClockState:
    """The frame was handed to the transport. Charges the budget."""
    intent = _require_intent(state, IntentStatus.PENDING)
    sent = require_utc(sent_utc)
    state = _charge(state, intent.kind, sent)
    return state.with_changes(
        intent=intent.with_status(
            IntentStatus.DISPATCHED, sent_utc=sent, target_wall=target_wall, words=words
        )
    )


def _after_unconfirmed_dst(
    state: DeviceClockState, intent: WriteIntent, config: ClockDisciplineConfig
) -> DeviceClockState:
    if intent.kind is WriteKind.DST_STEP and state.phase is Phase.DST_GRACE:
        anchor = intent.sent_utc or intent.created_utc
        return state.with_changes(
            phase=Phase.DST_WATCH,
            watch_until=anchor + config.watch,
            settle_bucket=None,
            settle_first=None,
        )
    return state


def mark_ambiguous(
    state: DeviceClockState,
    *,
    reason: str,
    config: ClockDisciplineConfig,
    sent_utc: datetime | None = None,
) -> DeviceClockState:
    """The outcome is unknown (timeout). Counts as dispatched (M2).

    A DST step moves to the watch so the next readings decide; a stale
    reading in the watch then returns to grace rather than latching.
    """
    intent = _require_intent(state, IntentStatus.PENDING, IntentStatus.DISPATCHED)
    sent = intent.sent_utc or (None if sent_utc is None else require_utc(sent_utc))
    if intent.status is IntentStatus.PENDING:
        state = _charge(state, intent.kind, sent or intent.created_utc)
    state = state.with_changes(
        intent=intent.with_status(IntentStatus.AMBIGUOUS, sent_utc=sent, reason=reason)
    )
    return _after_unconfirmed_dst(state, intent, config)


def mark_rejected(
    state: DeviceClockState, *, reason: str, config: ClockDisciplineConfig
) -> tuple[DeviceClockState, IssueSignal]:
    """The device answered the write with an error. Charged; DST latches, trim stands down."""
    intent = _require_intent(state, IntentStatus.DISPATCHED)
    state = state.with_changes(intent=intent.with_status(IntentStatus.FAILED, reason=reason))
    if intent.kind is WriteKind.TRIM:
        at = intent.sent_utc or intent.created_utc
        return _suspend_trim(state, at, "write_rejected", config), IssueSignal.TRIM_VERIFY_FAILED
    latched = state.with_changes(phase=Phase.LATCHED, latch_reason=LatchReason.WRITE_FAILED)
    return latched, IssueSignal.VERIFY_FAILED


@dataclass(frozen=True, slots=True)
class VerifyOutcome:
    """Result of comparing the post-write readback with the written target."""

    state: DeviceClockState
    ok: bool
    error: timedelta
    allowed: timedelta
    issue_signals: tuple[IssueSignal, ...] = ()


def verify_readback(
    state: DeviceClockState,
    readback: ClockReading,
    config: ClockDisciplineConfig,
) -> VerifyOutcome:
    """Check the readback against the target that was written (M1).

    Expected inverter wall = ``target_wall + (readback.utc_mid - sent_utc)``.
    This is the same test for every kind: a rollback is verified against
    ``HA_local - S + compensation``, not against a zero offset.
    """
    intent = _require_intent(state, IntentStatus.DISPATCHED, IntentStatus.AMBIGUOUS)
    if intent.target_wall is None or intent.sent_utc is None:
        raise ClockError("intent has no dispatched target to verify")
    expected = intent.target_wall + (readback.utc_mid - intent.sent_utc)
    error = readback.inverter_wall - expected
    allowed = readback.error_bound * 2 + config.verify_slack
    now = readback.utc_mid
    snapshot = ReadingSnapshot(readback.utc_mid, readback.theta, readback.rtt_s)
    base_changes: dict[str, object] = {"last_reading": snapshot, "drift_samples": ()}
    if intent.kind.is_dst:
        # Our own step supersedes any trim revert watch and pending trim trigger.
        base_changes.update(
            last_trim_utc=None, last_trim_theta=None, trim_candidate=None, trim_candidate_sign=0
        )
    if abs(error) > allowed:
        failed = intent.with_status(IntentStatus.FAILED, reason="readback_mismatch")
        state = state.with_changes(intent=failed, **base_changes)
        if intent.kind is WriteKind.TRIM:
            state = _suspend_trim(state, now, "verify_failed", config)
            return VerifyOutcome(state, False, error, allowed, (IssueSignal.TRIM_VERIFY_FAILED,))
        state = state.with_changes(phase=Phase.LATCHED, latch_reason=LatchReason.VERIFY_FAILED)
        return VerifyOutcome(state, False, error, allowed, (IssueSignal.VERIFY_FAILED,))

    verified = intent.with_status(
        IntentStatus.VERIFIED, verified_utc=now, verified_theta=readback.theta
    )
    changes: dict[str, object] = {"intent": verified, **base_changes}
    signals: tuple[IssueSignal, ...] = ()
    if intent.kind is WriteKind.DST_STEP:
        changes.update(
            phase=Phase.DST_WATCH,
            watch_until=now + config.watch,
            settle_bucket=None,
            settle_first=None,
        )
    elif intent.kind is WriteKind.DST_CORRECT_BACK:
        changes.update(phase=Phase.LATCHED, latch_reason=LatchReason.REVERTED)
        signals = (IssueSignal.REVERTED,)
    elif intent.kind is WriteKind.ROLLBACK:
        changes.update(phase=Phase.LATCHED, latch_reason=LatchReason.GROUP_ROLLBACK)
    else:
        record = TrimRecord(now, intent.theta_before, readback.theta)
        history = [item for item in state.trim_history if now - item.at < config.trim_budget_window]
        changes.update(
            last_trim_utc=now,
            last_trim_theta=readback.theta,
            trim_candidate=None,
            trim_candidate_sign=0,
            trim_history=(*history, record)[-TRIM_HISTORY_MAX:],
        )
    return VerifyOutcome(state.with_changes(**changes), True, error, allowed, signals)


def _suspend_trim(
    state: DeviceClockState, now: datetime, reason: str, config: ClockDisciplineConfig
) -> DeviceClockState:
    until = now + config.trim_suspend
    if state.trim_suspended_until is not None:
        until = max(until, state.trim_suspended_until)
    return state.with_changes(
        trim_suspended_until=until,
        trim_suspend_reason=reason,
        trim_candidate=None,
        trim_candidate_sign=0,
        last_trim_utc=None,
        last_trim_theta=None,
    )


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------


def _drift_ppm(state: DeviceClockState, config: ClockDisciplineConfig) -> float:
    fit = fit_drift(state.drift_samples)
    if fit is None:
        return config.drift_bound_ppm
    return max(abs(fit.ppm), 1.0)


def _resolve_unfinished_intent(acc: _Acc, config: ClockDisciplineConfig) -> None:
    intent = acc.state.intent
    if intent is None or intent.status not in (IntentStatus.PENDING, IntentStatus.DISPATCHED):
        return
    acc.state = mark_ambiguous(acc.state, reason="unfinished_at_evaluation", config=config)
    acc.event("intent_ambiguous", intent.kind.value)


def _tick_check(acc: _Acc, reading: ClockReading, config: ClockDisciplineConfig) -> None:
    intent = acc.state.intent
    if (
        intent is None
        or intent.status is not IntentStatus.VERIFIED
        or intent.tick_checked
        or intent.verified_utc is None
        or intent.verified_theta is None
    ):
        return
    if reading.utc_mid - intent.verified_utc < config.tick_check_min:
        return
    acc.update(intent=intent.with_status(IntentStatus.VERIFIED, tick_checked=True))
    elapsed = reading.utc_mid - intent.verified_utc
    if elapsed > config.tick_check_max:
        acc.event("tick_check_skipped", intent.kind.value)
        return
    change = reading.theta - intent.verified_theta
    allowed = config.tick_check_slack + reading.error_bound * 2
    # A frozen clock loses exactly the elapsed time. Any other change (a
    # doubled step, a revert) is left to the bucket logic.
    if abs(change + elapsed) > allowed or abs(change) <= allowed:
        acc.event("tick_check_ok", intent.kind.value)
        return
    acc.signal(IssueSignal.NOT_TICKING)
    acc.event("tick_check_failed", f"{change.total_seconds():+.1f}s")
    if intent.kind is WriteKind.TRIM:
        acc.state = _suspend_trim(acc.state, acc.now, "not_ticking", config)
    else:
        acc.update(phase=Phase.LATCHED, latch_reason=LatchReason.NOT_TICKING)


def _own_write_since(state: DeviceClockState, since: datetime) -> bool:
    intent = state.intent
    if intent is None or not intent.dispatched:
        return False
    sent = intent.sent_utc or intent.created_utc
    return sent >= since and intent.status is not IntentStatus.VERIFIED


def _external_checks(
    acc: _Acc, reading: ClockReading, config: ClockDisciplineConfig, *, own_write: bool
) -> None:
    """Detect clock moves we did not make.

    ``own_write`` is decided by the caller before an epoch change can
    discard the intent, so our own unverified write from just before a
    transition is never read as an external set.
    """
    state = acc.state
    ppm = _drift_ppm(state, config)
    last = state.last_reading
    if last is not None and not own_write:
        earlier = ClockReading(
            words=(0, 0, 0),
            inverter_wall=(last.utc_mid + last.theta).replace(tzinfo=None),
            utc_mid=last.utc_mid,
            mono_mid=0.0,
            rtt_s=last.rtt_s,
        )
        jump = external_jump(earlier, reading, jump_min=config.external_jump_min, drift_ppm=ppm)
        if jump is not None:
            acc.update(
                external_events=(
                    *_recent(state.external_events, acc.now, config.external_setter_window),
                    reading.utc_mid,
                ),
                drift_samples=(),
                trim_candidate=None,
                trim_candidate_sign=0,
            )
            acc.event("external_set", f"{jump.total_seconds():+.1f}s")
            trim_at = state.last_trim_utc
            if trim_at is not None and reading.utc_mid - trim_at <= config.trim_revert_window:
                # Any external set inside the post-trim window ends the tug-of-war.
                acc.state = _suspend_trim(acc.state, acc.now, "external_setter", config)
                acc.signal(IssueSignal.TRIM_EXTERNAL_SETTER)
                acc.event("trim_reverted", "external_set")

    state = acc.state
    if state.last_trim_utc is not None and state.last_trim_theta is not None:
        elapsed = reading.utc_mid - state.last_trim_utc
        if elapsed > config.trim_revert_window:
            acc.update(last_trim_utc=None, last_trim_theta=None)
        elif elapsed > timedelta(0):
            allowance = (
                max(config.trim_revert_min.total_seconds(), 3 * reading.rtt_s)
                + ppm * 1e-6 * elapsed.total_seconds()
            )
            moved = abs((reading.theta - state.last_trim_theta).total_seconds())
            if moved > allowance:
                acc.state = _suspend_trim(acc.state, acc.now, "external_setter", config)
                acc.signal(IssueSignal.TRIM_EXTERNAL_SETTER)
                acc.event("trim_reverted", f"{moved:.1f}s")


def _record_sample(
    acc: _Acc, reading: ClockReading, bucket: Bucket, config: ClockDisciplineConfig
) -> None:
    samples = list(acc.state.drift_samples) if bucket is Bucket.IN_SYNC else []
    if bucket is Bucket.IN_SYNC and (
        not samples or reading.utc_mid - samples[-1][0] >= config.drift_sample_interval
    ):
        samples.append((reading.utc_mid, reading.theta.total_seconds()))
        samples = [
            sample
            for sample in samples
            if reading.utc_mid - sample[0] <= config.drift_history_window
        ][-config.drift_history_max :]
    snapshot = ReadingSnapshot(reading.utc_mid, reading.theta, reading.rtt_s)
    acc.update(
        drift_samples=tuple(samples),
        last_reading=snapshot,
        recent_readings=(*acc.state.recent_readings, snapshot)[-RECENT_READINGS_MAX:],
    )


def _settled(
    acc: _Acc, reading: ClockReading, bucket: Bucket, config: ClockDisciplineConfig
) -> bool:
    state = acc.state
    if state.settle_bucket != bucket.value or state.settle_first is None:
        acc.update(settle_bucket=bucket.value, settle_first=reading.utc_mid)
        return False
    fresh = acc.now - reading.utc_mid <= config.settle_last_max_age
    return fresh and reading.utc_mid - state.settle_first >= config.settle


def _clear_settle(acc: _Acc) -> None:
    if acc.state.settle_bucket is not None or acc.state.settle_first is not None:
        acc.update(settle_bucket=None, settle_first=None)


def _latch(acc: _Acc, reason: LatchReason, signal: IssueSignal | None) -> Latch:
    acc.update(phase=Phase.LATCHED, latch_reason=reason)
    if signal is not None:
        acc.signal(signal)
    acc.event("latched", reason.value)
    return Latch(reason)


def _dst_key(kind: WriteKind, epoch: ZoneEpoch, writes: int) -> str:
    return f"{kind.value}:{epoch.transition_utc.isoformat()}:{writes}"


def _evaluate_grace(
    acc: _Acc, reading: ClockReading, bucket: Bucket, ctx: EvalContext, epoch: ZoneEpoch
) -> Decision:
    config = ctx.config
    state = acc.state
    in_grace = state.grace_until is not None and acc.now < state.grace_until
    if bucket is Bucket.IN_SYNC:
        _clear_settle(acc)
        acc.update(phase=Phase.IDLE, grace_until=None)
        acc.event("dst_in_sync")
        return Noop("in_sync")
    if bucket is Bucket.STALE_DST:
        settled = _settled(acc, reading, bucket, config)
        if in_grace:
            return Defer("grace")
        if not settled:
            return Defer("settling")
        if acc.state.epoch_writes >= config.dst_writes_per_epoch:
            return _latch(acc, LatchReason.BUDGET_EXHAUSTED, IssueSignal.BUDGET_EXHAUSTED)
        if local_wall(ctx.tz, acc.now).time() >= config.dst_deadline:
            return Defer("after_dst_deadline")
        return WriteRequest(
            kind=WriteKind.DST_STEP,
            target_theta=epoch.offset_after,
            reason="stale_dst_settled",
            key=_dst_key(WriteKind.DST_STEP, epoch, acc.state.epoch_writes),
        )
    _clear_settle(acc)
    if in_grace:
        return Defer("grace")
    if bucket is Bucket.DOUBLED:
        return _latch(acc, LatchReason.DOUBLED_EXTERNAL, IssueSignal.DOUBLED_EXTERNAL)
    return _latch(acc, LatchReason.UNKNOWN, IssueSignal.UNRECOGNISED_OFFSET)


def _evaluate_watch(
    acc: _Acc, reading: ClockReading, bucket: Bucket, ctx: EvalContext, epoch: ZoneEpoch
) -> Decision | None:
    config = ctx.config
    state = acc.state
    if state.watch_until is None or acc.now >= state.watch_until:
        _clear_settle(acc)
        acc.update(phase=Phase.IDLE, watch_until=None)
        acc.event("watch_complete")
        return None
    if bucket is Bucket.IN_SYNC:
        _clear_settle(acc)
        return Noop("watching")
    if bucket is Bucket.DOUBLED:
        if state.correct_back_used or state.correct_back_forbidden:
            return _latch(acc, LatchReason.DOUBLED_EXTERNAL, IssueSignal.DOUBLED_EXTERNAL)
        if state.epoch_writes >= config.dst_writes_per_epoch:
            return _latch(acc, LatchReason.BUDGET_EXHAUSTED, IssueSignal.BUDGET_EXHAUSTED)
        if not _settled(acc, reading, bucket, config):
            return Defer("settling")
        if local_wall(ctx.tz, acc.now).time() >= config.dst_deadline:
            return Defer("after_dst_deadline")
        return WriteRequest(
            kind=WriteKind.DST_CORRECT_BACK,
            target_theta=epoch.offset_after,
            reason="doubled_after_step",
            key=_dst_key(WriteKind.DST_CORRECT_BACK, epoch, state.epoch_writes),
        )
    _clear_settle(acc)
    intent = state.intent
    if (
        bucket is Bucket.STALE_DST
        and intent is not None
        and intent.status is IntentStatus.AMBIGUOUS
        and intent.kind is WriteKind.DST_STEP
    ):
        acc.update(phase=Phase.DST_GRACE, grace_until=acc.now, watch_until=None)
        acc.event("ambiguous_step_not_applied")
        _settled(acc, reading, bucket, config)
        return Defer("settling")
    if bucket is Bucket.STALE_DST:
        return _latch(acc, LatchReason.CONFLICT, IssueSignal.CONFLICT)
    return _latch(acc, LatchReason.UNKNOWN, IssueSignal.UNRECOGNISED_OFFSET)


def _evaluate_trim(
    acc: _Acc, reading: ClockReading, offset: timedelta, ctx: EvalContext
) -> Decision:
    config = ctx.config
    state = acc.state
    threshold = config.effective_trim_threshold(
        config.trim_threshold if ctx.trim_threshold is None else ctx.trim_threshold,
        ctx.transport_kind,
    )
    magnitude = abs(offset)
    if magnitude <= threshold or magnitude > config.trim_max_offset:
        if state.trim_candidate is not None:
            acc.update(trim_candidate=None, trim_candidate_sign=0)
        return Noop("in_sync" if magnitude <= threshold else "offset_beyond_trim")
    if state.trim_suspended_until is not None and acc.now < state.trim_suspended_until:
        return Defer(f"trim_suspended:{state.trim_suspend_reason or 'unspecified'}")
    if (
        ctx.hybrid
        and not ctx.ha_authority
        and _recent(state.external_events, acc.now, config.external_setter_window)
    ):
        return Defer("trim_suspended:external_setter_hybrid")
    sign = 1 if offset > timedelta(0) else -1
    if state.trim_candidate is None or state.trim_candidate_sign != sign:
        acc.update(trim_candidate=reading.utc_mid, trim_candidate_sign=sign)
        return Defer("trim_confirming")
    if reading.utc_mid - state.trim_candidate < config.trim_confirm_interval:
        return Defer("trim_confirming")
    if not trim_budget_available(state, acc.now, config, proven=ctx.trim_budget_proven):
        return Defer("trim_budget_exhausted")
    return WriteRequest(
        kind=WriteKind.TRIM,
        target_theta=utc_offset(ctx.tz, reading.utc_mid),
        reason=f"offset {offset.total_seconds():+.1f}s",
        key=f"trim:{state.trim_candidate.isoformat()}",
    )


def evaluate(state: DeviceClockState, reading: ClockReading | None, ctx: EvalContext) -> Evaluation:
    """Decide what, if anything, to do about one inverter clock.

    Args:
        state: Persisted state for the device.
        reading: A fresh read, or ``None`` if the read failed.
        ctx: Time zone, current time and options.

    Returns:
        The decision and the next state. A ``WriteRequest`` is a proposal
        only; nothing in the state assumes it will be executed.
    """
    now = require_utc(ctx.now_utc)
    config = ctx.config
    acc = _Acc(state, now)
    if reading is None:
        return acc.result(Defer("no_reading"))
    if not ctx.host_trusted:
        return acc.result(Defer("host_untrusted"))
    if reading.rtt_s > config.rtt_max.total_seconds():
        acc.event("reading_rejected", f"rtt {reading.rtt_s:.2f}s")
        return acc.result(Defer("rtt_too_high"))

    last = acc.state.last_reading
    epoch = advance_epoch(
        ctx.tz, acc.state.epoch, None if last is None else last.utc_mid, reading.utc_mid
    )
    # Resolve a write left unfinished by a crash first, so it is charged to the
    # epoch it was made in, never to the next one (I-7).
    _resolve_unfinished_intent(acc, config)
    # Decided before _enter_epoch can discard the intent (round 2 D-3).
    own_write = last is not None and _own_write_since(acc.state, last.utc_mid)
    if epoch != acc.state.epoch:
        _enter_epoch(acc, epoch, config)

    _tick_check(acc, reading, config)
    _external_checks(acc, reading, config, own_write=own_write)

    bucket = classify(reading, tz=ctx.tz, epoch=epoch, cap=config.tau_cap)
    offset = reading.offset(ctx.tz)
    _record_sample(acc, reading, bucket, config)

    phase = acc.state.phase

    if phase is Phase.LATCHED:
        return acc.result(Noop("latched"), bucket, offset)
    if phase is Phase.DST_WATCH and epoch is not None:
        decision = _evaluate_watch(acc, reading, bucket, ctx, epoch)
        if decision is not None:
            return acc.result(decision, bucket, offset)
    if acc.state.phase is Phase.DST_GRACE and epoch is not None:
        return acc.result(_evaluate_grace(acc, reading, bucket, ctx, epoch), bucket, offset)

    # IDLE. Only here does the general signal apply: in grace and watch the
    # DST regime owns the reading and raises its own signal when it latches,
    # so emitting it earlier would report a mid-step reading (I-12).
    if bucket is Bucket.UNKNOWN or (
        bucket is Bucket.IN_SYNC and ctx.trim_enabled and abs(offset) > config.trim_max_offset
    ):
        acc.signal(IssueSignal.UNRECOGNISED_OFFSET)
    if _has_dst(epoch) and bucket in (Bucket.STALE_DST, Bucket.DOUBLED):
        acc.update(
            phase=Phase.DST_GRACE,
            grace_until=now + config.grace,
            trim_candidate=None,
            trim_candidate_sign=0,
        )
        acc.event("dst_regressed", bucket.value)
        _settled(acc, reading, bucket, config)
        return acc.result(Defer("grace"), bucket, offset)
    if bucket is not Bucket.IN_SYNC:
        return acc.result(Noop("unrecognised_offset"), bucket, offset)
    if not ctx.trim_enabled:
        return acc.result(Noop("in_sync"), bucket, offset)
    return acc.result(_evaluate_trim(acc, reading, offset, ctx), bucket, offset)
