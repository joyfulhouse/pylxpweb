"""Pre-send guards for a clock write. Pure; every check runs on a fresh reading.

A write is one FC16 of H12-H14 with exact Home Assistant time (no drift
pre-compensation). The guards keep the write away from every field rollover
so that a stale H12/H13 can never be paired with a new H14:

* the inverter's predicted second is inside ``[10, 45]`` and both predicted
  and target minutes inside ``[1, 58]``;
* both clocks are inside ``[00:30, 23:30)`` on the same date;
* no schedule boundary lies in the span between the two clocks, padded
  (5 min for a DST-class write, 1 min for a trim);
* a trim keeps year, month, day and hour, and its encoded H12/H13 equal the
  words just read;
* a DST-class write keeps H12 and the H13 day byte, moves the clock by the
  zone step within tolerance, and starts before the local deadline.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, time, timedelta, tzinfo

from .codec import encode_clock, round_to_second
from .config import ClockDisciplineConfig
from .model import ClockReading, tolerance
from .state import WriteKind
from .zone import ZoneEpoch, local_wall, require_utc


@dataclass(frozen=True, slots=True)
class GuardResult:
    """Outcome of the pre-send guards."""

    ok: bool
    reason: str | None
    target_wall: datetime | None = None
    words: tuple[int, int, int] | None = None
    predicted_inverter_wall: datetime | None = None


def compute_target(
    send_utc: datetime, target_theta: timedelta, compensation: timedelta
) -> datetime:
    """Naive wall time to write so the clock reads ``utc + target_theta`` once applied.

    ``compensation`` is the expected delay between the send timestamp and the
    device applying the value (write step delay plus half the round trip).
    """
    return (require_utc(send_utc) + compensation + target_theta).replace(tzinfo=None)


def predict_inverter_wall(reading: ClockReading, at_utc: datetime) -> datetime:
    """Extrapolate the inverter wall clock from a reading to ``at_utc``."""
    return reading.inverter_wall + (require_utc(at_utc) - reading.utc_mid)


def _minutes_of_day(value: time | datetime) -> float:
    return value.hour * 60 + value.minute + value.second / 60


def _boundary_in_span(
    a: datetime, b: datetime, boundaries: Iterable[time], pad: timedelta
) -> time | None:
    """First boundary inside ``[min(a, b) - pad, max(a, b) + pad]`` (same-day walls).

    The caller has already required both walls to be on the same date and
    inside ``[00:30, 23:30)``, so the padded span never wraps midnight.
    """
    pad_min = pad.total_seconds() / 60
    lo = min(_minutes_of_day(a), _minutes_of_day(b)) - pad_min
    hi = max(_minutes_of_day(a), _minutes_of_day(b)) + pad_min
    for boundary in boundaries:
        if lo <= _minutes_of_day(boundary) <= hi:
            return boundary
    return None


def _fail(
    reason: str,
    target: datetime | None = None,
    inv_pred: datetime | None = None,
    words: tuple[int, int, int] | None = None,
) -> GuardResult:
    return GuardResult(
        ok=False,
        reason=reason,
        target_wall=target,
        words=words,
        predicted_inverter_wall=inv_pred,
    )


def check_write_guards(
    *,
    kind: WriteKind,
    reading: ClockReading,
    send_utc: datetime,
    tz: tzinfo,
    target_theta: timedelta,
    compensation: timedelta,
    epoch: ZoneEpoch | None,
    config: ClockDisciplineConfig,
    schedule_boundaries: Iterable[time] = (),
) -> GuardResult:
    """Run every pre-send guard for one write.

    Args:
        kind: Write purpose.
        reading: The fresh read taken inside the same transaction.
        send_utc: When the frame would be sent.
        tz: Home Assistant time zone.
        target_theta: UTC offset the clock should show after the write.
        compensation: Write step delay plus half the round trip.
        epoch: Current zone epoch (required for DST-class writes).
        config: Thresholds.
        schedule_boundaries: Local wall times of time-of-use schedule edges.

    Returns:
        ``GuardResult``; ``ok`` is False with a reason on the first failed guard.
    """
    send = require_utc(send_utc)
    boundaries = tuple(schedule_boundaries)
    age = send - reading.utc_mid
    if age < timedelta(0) or age > config.reading_max_age:
        return _fail("reading_not_fresh")
    if reading.rtt_s > config.rtt_max.total_seconds():
        return _fail("rtt_too_high")

    inv_pred = predict_inverter_wall(reading, send)
    # Round first: the encoder writes whole seconds, so every window below
    # must judge the value that is actually written (12:58:59.6 is 12:59:00).
    target = round_to_second(compute_target(send, target_theta, compensation))

    lo_s, hi_s = config.second_window
    if not lo_s <= inv_pred.second <= hi_s:
        return _fail("inverter_second_outside_window", target, inv_pred)
    lo_m, hi_m = config.minute_window
    if not lo_m <= inv_pred.minute <= hi_m:
        return _fail("inverter_minute_outside_window", target, inv_pred)
    if not lo_m <= target.minute <= hi_m:
        return _fail("target_minute_outside_window", target, inv_pred)

    band = config.midnight_band.total_seconds() / 60
    for wall, label in ((inv_pred, "inverter"), (target, "target")):
        minutes = _minutes_of_day(wall)
        if not band <= minutes < 1440 - band:
            return _fail(f"{label}_near_midnight", target, inv_pred)
    if inv_pred.date() != target.date():
        return _fail("date_mismatch", target, inv_pred)

    # A schedule edge anywhere in the jumped span would be skipped or fire twice.
    pad = config.schedule_pad_dst if kind.is_dst else config.schedule_pad_trim
    if _boundary_in_span(inv_pred, target, boundaries, pad) is not None:
        return _fail("schedule_boundary_in_span", target, inv_pred)

    try:
        words = encode_clock(target)
    except ValueError:
        return _fail("target_unencodable", target, inv_pred)
    delta = target_theta - reading.theta

    if kind is WriteKind.TRIM:
        if (inv_pred.year, inv_pred.month, inv_pred.day, inv_pred.hour) != (
            target.year,
            target.month,
            target.day,
            target.hour,
        ):
            return _fail("trim_crosses_hour", target, inv_pred, words)
        if words[:2] != reading.words[:2]:
            return _fail("trim_high_words_changed", target, inv_pred, words)
        if abs(delta) > config.trim_max_offset:
            return _fail("trim_offset_too_large", target, inv_pred, words)
    else:
        if epoch is None or epoch.step == timedelta(0):
            return _fail("no_dst_epoch", target, inv_pred, words)
        if words[0] != reading.words[0] or (words[1] & 0xFF) != (reading.words[1] & 0xFF):
            return _fail("dst_date_words_changed", target, inv_pred, words)
        # Signed: a step moves the clock by +S, a correct-back or rollback by -S.
        expected = epoch.step if kind is WriteKind.DST_STEP else -epoch.step
        tau = tolerance(epoch, config.tau_cap)
        if abs(delta - expected) > tau:
            return _fail("dst_step_direction_or_size_mismatch", target, inv_pred, words)
        if local_wall(tz, send).time() >= config.dst_deadline:
            return _fail("after_dst_deadline", target, inv_pred, words)

    return GuardResult(
        ok=True, reason=None, target_wall=target, words=words, predicted_inverter_wall=inv_pred
    )
