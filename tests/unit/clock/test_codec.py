"""H12-H14 codec: golden vectors from captured dumps, round trip, invalid input."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from pylxpweb.clock.codec import decode_clock, encode_clock, round_to_second
from pylxpweb.clock.errors import ClockDecodeError

# Raw words from the 2026-04-13 live probe and firmware dump and the
# 2026-12-18 eg4_web_monitor#760 dump (local read and portal read).
GOLDEN = [
    ((1050, 2829, 8500), datetime(2026, 4, 13, 11, 52, 33)),
    ((1050, 2829, 7476), datetime(2026, 4, 13, 11, 52, 29)),
    ((1050, 3085, 8986), datetime(2026, 4, 13, 12, 26, 35)),
    ((1050, 3085, 4123), datetime(2026, 4, 13, 12, 27, 16)),
    ((3098, 2322, 5896), datetime(2026, 12, 18, 9, 8, 23)),
    ((3098, 2322, 1797), datetime(2026, 12, 18, 9, 5, 7)),
]


@pytest.mark.parametrize(("words", "expected"), GOLDEN)
def test_golden_vectors_decode(words: tuple[int, int, int], expected: datetime) -> None:
    assert decode_clock(words) == expected


@pytest.mark.parametrize(("words", "expected"), GOLDEN)
def test_golden_vectors_encode(words: tuple[int, int, int], expected: datetime) -> None:
    assert encode_clock(expected) == words


def test_round_trip_every_hour_minute_second_of_sample_days() -> None:
    for day in (datetime(2025, 1, 1), datetime(2028, 2, 29), datetime(2099, 12, 31)):
        for second_of_day in range(0, 86400, 37):
            value = day + timedelta(seconds=second_of_day)
            assert decode_clock(encode_clock(value)) == value


def test_encode_rounds_to_nearest_second() -> None:
    assert encode_clock(datetime(2026, 5, 1, 10, 20, 30, 499_999)) == encode_clock(
        datetime(2026, 5, 1, 10, 20, 30)
    )
    assert encode_clock(datetime(2026, 5, 1, 10, 20, 30, 500_000)) == encode_clock(
        datetime(2026, 5, 1, 10, 20, 31)
    )
    assert round_to_second(datetime(2026, 5, 1, 23, 59, 59, 600_000)) == datetime(2026, 5, 2)


def test_encode_refuses_aware_and_out_of_range() -> None:
    with pytest.raises(ValueError, match="naive"):
        encode_clock(datetime(2026, 5, 1, tzinfo=UTC))
    with pytest.raises(ValueError, match="outside"):
        encode_clock(datetime(2024, 12, 31, 12))
    with pytest.raises(ValueError, match="outside"):
        encode_clock(datetime(2100, 1, 1, 12))


@pytest.mark.parametrize(
    "words",
    [
        (1050, 2829),
        (1050, 2829, 8500, 0),
        (1050, 2829, -1),
        (1050, 2829, 0x10000),
        (1050, True, 8500),
        (1050, 2829.0, 8500),
        (0, 2829, 8500),  # month 0
        (13 << 8 | 26, 2829, 8500),  # month 13
        (2 << 8 | 26, 30, 0),  # 30 February
        (1050, 24 << 8 | 13, 0),  # hour 24
        (1050, 2829, 60),  # minute 60
        (1050, 2829, 60 << 8),  # second 60
        (1 << 8 | 100, 2829, 0),  # year 2100
    ],
)
def test_decode_rejects_invalid(words: tuple[int, ...]) -> None:
    with pytest.raises(ClockDecodeError):
        decode_clock(words)  # type: ignore[arg-type]


def test_decode_error_is_value_error() -> None:
    with pytest.raises(ValueError):
        decode_clock((0, 0, 0))
