"""Shared builders for clock tests (offline; no device access)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from pylxpweb.clock.codec import encode_clock, round_to_second
from pylxpweb.clock.model import HALF_SECOND, ClockReading
from pylxpweb.clock.zone import utc_offset

LA = ZoneInfo("America/Los_Angeles")
NY = ZoneInfo("America/New_York")
SERIAL = "1234567890"
SERIAL_B = "0000000000"


def utc(*args: int) -> datetime:
    """Aware UTC datetime."""
    return datetime(*args, tzinfo=UTC)  # type: ignore[misc]


def reading_at(
    utc_mid: datetime,
    theta: timedelta,
    *,
    rtt: float = 0.1,
) -> ClockReading:
    """A reading whose clock shows ``utc_mid + theta`` (whole seconds, centred)."""
    shown = round_to_second((utc_mid + theta).replace(tzinfo=None))
    words = encode_clock(shown)
    return ClockReading(
        words=words,
        inverter_wall=shown + HALF_SECOND,
        utc_mid=utc_mid,
        mono_mid=utc_mid.timestamp(),
        rtt_s=rtt,
    )


def local_reading(
    tz: ZoneInfo, utc_mid: datetime, error: timedelta = timedelta(0), **kw: float
) -> ClockReading:
    """A reading showing HA local time plus ``error``."""
    return reading_at(utc_mid, utc_offset(tz, utc_mid) + error, **kw)
