"""Time-zone helpers: UTC offsets and the current DST epoch."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, tzinfo

EPOCH_HORIZON = timedelta(days=400)
"""How far back a transition still defines the current epoch."""


def require_utc(value: datetime) -> datetime:
    """Return ``value`` converted to UTC; naive values are refused."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("expected an aware datetime")
    return value.astimezone(UTC)


def utc_offset(tz: tzinfo, at_utc: datetime) -> timedelta:
    """Return the zone's UTC offset at an instant."""
    offset = require_utc(at_utc).astimezone(tz).utcoffset()
    if offset is None:  # pragma: no cover - zoneinfo always returns an offset
        raise ValueError("time zone returned no UTC offset")
    return offset


def local_wall(tz: tzinfo, at_utc: datetime) -> datetime:
    """Return the naive local wall-clock time of an instant in ``tz``."""
    utc = require_utc(at_utc)
    return (utc + utc_offset(tz, utc)).replace(tzinfo=None)


@dataclass(frozen=True, slots=True)
class ZoneEpoch:
    """The most recent UTC-offset transition and the offsets either side of it."""

    transition_utc: datetime
    offset_before: timedelta
    offset_after: timedelta

    @property
    def step(self) -> timedelta:
        """Signed offset change, for example +1 h at spring-forward."""
        return self.offset_after - self.offset_before


def current_epoch(
    tz: tzinfo, now_utc: datetime, *, horizon: timedelta = EPOCH_HORIZON
) -> ZoneEpoch | None:
    """Find the most recent offset transition within ``horizon`` of ``now_utc``.

    Steps back one day at a time, then bisects to one-second precision. Two
    transitions inside a single day are not distinguished (no real zone does
    this in practice).

    Returns:
        The epoch, or ``None`` if the zone had no transition inside the horizon.
    """
    now = require_utc(now_utc).replace(microsecond=0)
    off_now = utc_offset(tz, now)
    later = now
    day = timedelta(days=1)
    earlier = now - day
    limit = now - horizon
    while utc_offset(tz, earlier) == off_now:
        if earlier <= limit:
            return None
        later = earlier
        earlier = earlier - day
    # utc_offset(earlier) != off_now and utc_offset(later) == off_now.
    while later - earlier > timedelta(seconds=1):
        mid = earlier + (later - earlier) / 2
        mid = mid.replace(microsecond=0)
        if mid <= earlier:
            mid = earlier + timedelta(seconds=1)
        if utc_offset(tz, mid) == off_now:
            later = mid
        else:
            earlier = mid
    if later < limit:
        return None
    return ZoneEpoch(
        transition_utc=later,
        offset_before=utc_offset(tz, earlier),
        offset_after=off_now,
    )


_JUST_BEFORE = timedelta(microseconds=1)


def advance_epoch(
    tz: tzinfo,
    previous: ZoneEpoch | None,
    previous_utc: datetime | None,
    now_utc: datetime,
    *,
    horizon: timedelta = EPOCH_HORIZON,
) -> ZoneEpoch | None:
    """``current_epoch`` with a fast path for consecutive readings.

    If the previous reading was less than a day ago, after the previous
    epoch's transition, and both instants have that epoch's offset, no
    transition happened in between (the same at-most-one-per-day assumption
    as ``current_epoch``), so the previous epoch still holds.

    The previous epoch must also be a real transition of ``tz``: an epoch
    restored under another zone (Los Angeles state, now Phoenix) can share
    the current offset without being one of this zone's transitions (I-5).
    """
    now = require_utc(now_utc)
    if (
        previous is not None
        and previous_utc is not None
        and previous.transition_utc <= previous_utc <= now
        and now - previous_utc < timedelta(days=1)
        and now - previous.transition_utc < horizon - timedelta(days=1)
        and utc_offset(tz, previous_utc) == previous.offset_after
        and utc_offset(tz, now) == previous.offset_after
        and utc_offset(tz, previous.transition_utc) == previous.offset_after
        and utc_offset(tz, previous.transition_utc - _JUST_BEFORE) == previous.offset_before
    ):
        return previous
    return current_epoch(tz, now, horizon=horizon)
