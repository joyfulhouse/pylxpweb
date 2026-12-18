"""Encode and decode the inverter clock held in holding registers 12-14.

Layout, one byte per field, low byte first in each word::

    H12 = (month << 8) | (year - 2000)
    H13 = (hour << 8)  | day
    H14 = (second << 8) | minute

Evidence (eg4_web_monitor#728 design): the register range is labelled
``HOLD_TIME`` by the portal (portal-correlated, ``docs/inverters/*.md``). The
byte packing is *inferred*: raw words from three captures decode to their
independently recorded capture times (the 2026-04-13 fAAB-2727 live probe and
firmware dump, and the 2026-12-18 CHAA-0606 dump on eg4_web_monitor#760).
Nothing proves write semantics. This module is pure; it performs no I/O.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta

from .errors import ClockDecodeError

HOLD_CLOCK_START = 12
"""First holding register of the clock range."""

HOLD_CLOCK_COUNT = 3
"""Number of holding registers in the clock range (H12, H13, H14)."""

DECODE_YEAR_MIN = 2000
DECODE_YEAR_MAX = 2099
ENCODE_YEAR_MIN = 2025
ENCODE_YEAR_MAX = 2099


def _check_words(words: Sequence[int]) -> tuple[int, int, int]:
    if len(words) != HOLD_CLOCK_COUNT:
        raise ClockDecodeError(f"expected {HOLD_CLOCK_COUNT} clock words, got {len(words)}")
    out: list[int] = []
    for word in words:
        if isinstance(word, bool) or not isinstance(word, int) or not 0 <= word <= 0xFFFF:
            raise ClockDecodeError(f"clock word out of range: {word!r}")
        out.append(word)
    return out[0], out[1], out[2]


def decode_clock(words: Sequence[int]) -> datetime:
    """Decode raw H12-H14 words into a naive inverter wall-clock datetime.

    Args:
        words: The three raw register values in address order (H12, H13, H14).

    Returns:
        The decoded wall-clock time, naive (the inverter has no time zone).

    Raises:
        ClockDecodeError: The words do not form a valid date and time.
    """
    h12, h13, h14 = _check_words(words)
    year_byte, month = h12 & 0xFF, h12 >> 8
    day, hour = h13 & 0xFF, h13 >> 8
    minute, second = h14 & 0xFF, h14 >> 8
    year = DECODE_YEAR_MIN + year_byte
    if year > DECODE_YEAR_MAX:
        raise ClockDecodeError(f"clock year out of range: {year}")
    try:
        return datetime(year, month, day, hour, minute, second)
    except ValueError as err:
        raise ClockDecodeError(
            f"invalid clock fields {year}-{month}-{day} {hour}:{minute}:{second}"
        ) from err


def round_to_second(value: datetime) -> datetime:
    """Round a datetime to the nearest whole second (half rounds up)."""
    floor = value.replace(microsecond=0)
    return floor + timedelta(seconds=1) if value.microsecond >= 500_000 else floor


def encode_clock(value: datetime) -> tuple[int, int, int]:
    """Encode a naive wall-clock datetime into H12-H14 words.

    Sub-second precision is rounded to the nearest second.

    Args:
        value: Naive wall-clock time. Time-zone-aware values are refused,
            because the inverter clock has no zone.

    Returns:
        The three register words in address order (H12, H13, H14).

    Raises:
        ValueError: The value is aware, or its year is outside the encodable range.
    """
    if value.tzinfo is not None:
        raise ValueError("encode_clock() needs a naive wall-clock datetime")
    value = round_to_second(value)
    if not ENCODE_YEAR_MIN <= value.year <= ENCODE_YEAR_MAX:
        raise ValueError(f"year {value.year} is outside {ENCODE_YEAR_MIN}-{ENCODE_YEAR_MAX}")
    h12 = (value.month << 8) | (value.year - DECODE_YEAR_MIN)
    h13 = (value.hour << 8) | value.day
    h14 = (value.second << 8) | value.minute
    return h12, h13, h14
