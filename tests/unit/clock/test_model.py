"""Readings, buckets, tolerance and external-set detection."""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from pylxpweb.clock.model import (
    Bucket,
    ClockReading,
    RawClockRead,
    classify,
    external_jump,
    tolerance,
)
from pylxpweb.clock.zone import ZoneEpoch, current_epoch

from ._support import LA, local_reading, reading_at, utc

CAP = timedelta(minutes=15)
HOUR = timedelta(hours=1)


def test_from_raw_timestamps_and_centring() -> None:
    raw = RawClockRead(
        words=(3098, 2322, 5896),
        sent_utc=utc(2026, 12, 18, 17, 8, 22),
        received_utc=utc(2026, 12, 18, 17, 8, 23),
        sent_mono=100.0,
        received_mono=101.0,
    )
    reading = ClockReading.from_raw(raw)
    assert reading.inverter_wall == datetime(2026, 12, 18, 9, 8, 23, 500_000)
    assert reading.utc_mid == utc(2026, 12, 18, 17, 8, 22, 500_000)
    assert reading.rtt_s == pytest.approx(1.0)
    assert reading.mono_mid == pytest.approx(100.5)
    assert reading.theta == timedelta(hours=-8, seconds=1)
    assert reading.offset(LA) == timedelta(seconds=1)
    assert reading.error_bound == timedelta(seconds=1)


def test_from_raw_refuses_naive_timestamps() -> None:
    raw = RawClockRead((3098, 2322, 5896), datetime(2026, 1, 1), datetime(2026, 1, 1), 0.0, 0.0)
    with pytest.raises(ValueError):
        ClockReading.from_raw(raw)


def test_tolerance() -> None:
    hour_epoch = ZoneEpoch(utc(2027, 3, 14, 10), -8 * HOUR, -7 * HOUR)
    half = ZoneEpoch(utc(2027, 4, 3, 15), timedelta(hours=11), timedelta(hours=10, minutes=30))
    assert tolerance(hour_epoch, CAP) == CAP
    assert tolerance(half, CAP) == timedelta(minutes=7, seconds=30)
    assert tolerance(None, CAP) == CAP


@pytest.mark.parametrize(
    ("error", "bucket"),
    [
        (timedelta(0), Bucket.IN_SYNC),
        (timedelta(minutes=14), Bucket.IN_SYNC),
        (timedelta(minutes=-15), Bucket.IN_SYNC),
        (-HOUR, Bucket.STALE_DST),
        (-HOUR + timedelta(minutes=10), Bucket.STALE_DST),
        (HOUR, Bucket.DOUBLED),
        (timedelta(minutes=30), Bucket.UNKNOWN),
        (3 * HOUR, Bucket.UNKNOWN),
    ],
)
def test_classify_after_spring_forward(error: timedelta, bucket: Bucket) -> None:
    now = utc(2027, 3, 20, 18)
    epoch = current_epoch(LA, now)
    assert classify(local_reading(LA, now, error), tz=LA, epoch=epoch, cap=CAP) is bucket


@pytest.mark.parametrize(
    ("error", "bucket"),
    [(HOUR, Bucket.STALE_DST), (-HOUR, Bucket.DOUBLED), (timedelta(0), Bucket.IN_SYNC)],
)
def test_classify_after_fall_back(error: timedelta, bucket: Bucket) -> None:
    now = utc(2027, 11, 10, 18)
    epoch = current_epoch(LA, now)
    assert classify(local_reading(LA, now, error), tz=LA, epoch=epoch, cap=CAP) is bucket


@pytest.mark.parametrize("zone", ["UTC", "America/Phoenix"])
def test_classify_without_epoch_l3(zone: str) -> None:
    tz = ZoneInfo(zone)
    now = utc(2026, 12, 18, 18)
    assert classify(local_reading(tz, now, timedelta(minutes=14)), tz=tz, epoch=None, cap=CAP) is (
        Bucket.IN_SYNC
    )
    assert classify(local_reading(tz, now, HOUR), tz=tz, epoch=None, cap=CAP) is Bucket.UNKNOWN


def test_external_jump() -> None:
    t0 = utc(2026, 6, 1, 12)
    a = reading_at(t0, timedelta(seconds=0))
    small = reading_at(t0 + HOUR, timedelta(seconds=5))
    big = reading_at(t0 + HOUR, timedelta(seconds=20))
    assert external_jump(a, small, jump_min=timedelta(seconds=10), drift_ppm=100) is None
    assert external_jump(a, big, jump_min=timedelta(seconds=10), drift_ppm=100) == timedelta(
        seconds=20
    )
    # Drift allowance grows with time: 100 ppm over 2 days is ~17 s.
    later = reading_at(t0 + timedelta(days=2), timedelta(seconds=20))
    assert external_jump(a, later, jump_min=timedelta(seconds=10), drift_ppm=100) is None
    # A slow link widens the threshold (3 x rtt beats a small floor).
    slow = reading_at(t0 + HOUR, timedelta(seconds=5), rtt=1.9)
    fast = reading_at(t0 + HOUR, timedelta(seconds=5), rtt=0.1)
    assert external_jump(a, slow, jump_min=timedelta(seconds=2), drift_ppm=0) is None
    assert external_jump(a, fast, jump_min=timedelta(seconds=2), drift_ppm=0) is not None
