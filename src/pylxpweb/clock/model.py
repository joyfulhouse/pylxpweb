"""Clock readings and their classification against Home Assistant time.

A reading is one fresh FC03 read of H12-H14. It is never built from cached or
carried-forward parameter words, because those carry no acquisition time.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo
from enum import StrEnum

from .codec import decode_clock
from .errors import ClockUnavailable
from .zone import ZoneEpoch, require_utc, utc_offset

HALF_SECOND = timedelta(milliseconds=500)
READ_SKEW_MAX_S = 0.5
"""Default for ``ClockReading.from_raw``; mirrors ``ClockDisciplineConfig.read_skew_max``."""


@dataclass(frozen=True, slots=True)
class RawClockRead:
    """What a port returns: the raw words and when the request ran."""

    words: tuple[int, int, int]
    sent_utc: datetime
    received_utc: datetime
    sent_mono: float
    received_mono: float


@dataclass(frozen=True, slots=True)
class ClockReading:
    """A decoded, timestamped clock sample."""

    words: tuple[int, int, int]
    inverter_wall: datetime
    """Decoded wall time plus 0.5 s, centring the truncated seconds field."""
    utc_mid: datetime
    mono_mid: float
    rtt_s: float

    @classmethod
    def from_raw(cls, raw: RawClockRead, *, skew_max_s: float = READ_SKEW_MAX_S) -> ClockReading:
        """Decode and timestamp a raw read.

        Args:
            raw: Words plus wall and monotonic stamps around the request.
            skew_max_s: Largest tolerated wall-vs-monotonic disagreement.

        Raises:
            ClockDecodeError: The words do not decode.
            ClockUnavailable: The host wall clock jumped during the read, so
                the UTC midpoint cannot be trusted (I-6).
        """
        sent = require_utc(raw.sent_utc)
        received = require_utc(raw.received_utc)
        mono_span = raw.received_mono - raw.sent_mono
        wall_span = (received - sent).total_seconds()
        if mono_span < 0 or abs(wall_span - mono_span) > skew_max_s:
            raise ClockUnavailable(
                f"host clock moved during the read (wall {wall_span:.3f}s, mono {mono_span:.3f}s)"
            )
        rtt = mono_span
        return cls(
            words=raw.words,
            inverter_wall=decode_clock(raw.words) + HALF_SECOND,
            utc_mid=sent + (received - sent) / 2,
            mono_mid=raw.sent_mono + rtt / 2,
            rtt_s=rtt,
        )

    @property
    def theta(self) -> timedelta:
        """Implied UTC offset of the inverter clock (inverter wall minus UTC)."""
        return self.inverter_wall - self.utc_mid.replace(tzinfo=None)

    @property
    def error_bound(self) -> timedelta:
        """Measurement uncertainty: half the round trip plus the half-second truncation."""
        return timedelta(seconds=self.rtt_s / 2) + HALF_SECOND

    def offset(self, tz: tzinfo) -> timedelta:
        """Inverter wall time minus Home Assistant local time at the reading."""
        return self.theta - utc_offset(tz, self.utc_mid)


class Bucket(StrEnum):
    """How a reading relates to the zone's offsets."""

    IN_SYNC = "in_sync"
    STALE_DST = "stale_dst"
    DOUBLED = "doubled"
    UNKNOWN = "unknown"


def tolerance(epoch: ZoneEpoch | None, cap: timedelta) -> timedelta:
    """Classification tolerance: min(cap, |S|/4), or the cap when there is no epoch."""
    if epoch is None or epoch.step == timedelta(0):
        return cap
    return min(cap, abs(epoch.step) / 4)


def classify(
    reading: ClockReading,
    *,
    tz: tzinfo,
    epoch: ZoneEpoch | None,
    cap: timedelta,
) -> Bucket:
    """Place a reading in a bucket.

    With no epoch (a zone without a transition in the horizon) only
    ``IN_SYNC`` and ``UNKNOWN`` are possible, measured against the zone's
    offset at the reading.
    """
    tau = tolerance(epoch, cap)
    theta = reading.theta
    current = utc_offset(tz, reading.utc_mid)
    if abs(theta - current) <= tau:
        return Bucket.IN_SYNC
    if epoch is None or epoch.step == timedelta(0):
        return Bucket.UNKNOWN
    if abs(theta - epoch.offset_before) <= tau:
        return Bucket.STALE_DST
    if abs(theta - (epoch.offset_after + epoch.step)) <= tau:
        return Bucket.DOUBLED
    return Bucket.UNKNOWN


def external_jump(
    earlier: ClockReading,
    later: ClockReading,
    *,
    jump_min: timedelta,
    drift_ppm: float,
) -> timedelta | None:
    """Return the unexplained change in theta between two readings, if any.

    A change is unexplained when it exceeds
    ``max(jump_min, 3 * max(rtt)) + drift * elapsed``. The caller must not pass
    a pair with one of our own writes between them.
    """
    delta = later.theta - earlier.theta
    elapsed = abs((later.utc_mid - earlier.utc_mid).total_seconds())
    allowance = (
        max(jump_min.total_seconds(), 3 * max(earlier.rtt_s, later.rtt_s))
        + abs(drift_ppm) * 1e-6 * elapsed
    )
    if abs(delta.total_seconds()) > allowance:
        return delta
    return None
