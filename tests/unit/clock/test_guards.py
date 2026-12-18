"""Pre-send guards, including the exhaustive trim same-hour sweep."""

from __future__ import annotations

from datetime import datetime, time, timedelta

import pytest

from pylxpweb.clock.codec import encode_clock
from pylxpweb.clock.config import ClockDisciplineConfig
from pylxpweb.clock.guards import GuardResult, check_write_guards, compute_target
from pylxpweb.clock.model import HALF_SECOND, ClockReading
from pylxpweb.clock.state import WriteKind
from pylxpweb.clock.zone import current_epoch, local_wall, utc_offset

from ._support import LA, local_reading, utc

CFG = ClockDisciplineConfig()
HOUR = timedelta(hours=1)
COMP = timedelta(milliseconds=50)


def _utc_for_local(local: datetime) -> datetime:
    """UTC instant of a Los Angeles wall time (non-ambiguous dates only)."""
    aware = local.replace(tzinfo=LA)
    return aware.astimezone(utc(2000, 1, 1).tzinfo)


def _check(
    kind: WriteKind,
    reading: ClockReading,
    *,
    send_delay: float = 1.0,
    boundaries: tuple[time, ...] = (),
    target_theta: timedelta | None = None,
) -> GuardResult:
    send = reading.utc_mid + timedelta(seconds=send_delay)
    return check_write_guards(
        kind=kind,
        reading=reading,
        send_utc=send,
        tz=LA,
        target_theta=utc_offset(LA, send) if target_theta is None else target_theta,
        compensation=COMP,
        epoch=current_epoch(LA, send) if kind.is_dst else None,
        config=CFG,
        schedule_boundaries=boundaries,
    )


def _trim_reading(ha_local: datetime, error_s: float, **kw: float) -> ClockReading:
    return local_reading(LA, _utc_for_local(ha_local), timedelta(seconds=error_s), **kw)


def test_compute_target() -> None:
    target = compute_target(utc(2027, 3, 20, 21, 20, 20), -7 * HOUR, timedelta(seconds=1))
    assert target == datetime(2027, 3, 20, 14, 20, 21)


def test_trim_ok_writes_exact_ha_time() -> None:
    reading = _trim_reading(datetime(2027, 5, 1, 14, 20, 0), 40)
    result = _check(WriteKind.TRIM, reading)
    assert result.ok, result.reason
    assert result.target_wall == datetime(2027, 5, 1, 14, 20, 1)  # rounded before checks
    assert result.words == encode_clock(datetime(2027, 5, 1, 14, 20, 1))
    assert result.words is not None
    assert result.words[:2] == reading.words[:2]


def test_dst_step_ok() -> None:
    reading = _trim_reading(datetime(2027, 3, 20, 14, 20, 20), -3600)
    result = _check(WriteKind.DST_STEP, reading)
    assert result.ok, result.reason
    assert result.target_wall is not None and result.target_wall.hour == 14
    assert result.predicted_inverter_wall is not None
    assert result.predicted_inverter_wall.hour == 13


@pytest.mark.parametrize(
    ("ha_local", "error_s", "reason"),
    [
        (datetime(2027, 5, 1, 14, 20, 5), 0, "inverter_second_outside_window"),
        (datetime(2027, 5, 1, 14, 20, 50), 0, "inverter_second_outside_window"),
        (datetime(2027, 5, 1, 14, 59, 20), 0, "inverter_minute_outside_window"),
        (datetime(2027, 5, 1, 14, 0, 20), 0, "inverter_minute_outside_window"),
        (datetime(2027, 5, 1, 14, 59, 20), -120, "target_minute_outside_window"),
        (datetime(2027, 5, 1, 0, 20, 20), 0, "inverter_near_midnight"),
        (datetime(2027, 5, 1, 23, 40, 20), 0, "inverter_near_midnight"),
        (datetime(2027, 5, 1, 23, 31, 20), -240, "target_near_midnight"),
    ],
)
def test_trim_rejections(ha_local: datetime, error_s: float, reason: str) -> None:
    result = _check(WriteKind.TRIM, _trim_reading(ha_local, error_s))
    assert not result.ok
    assert result.reason == reason


def test_counterexample_hour_crossing() -> None:
    """Inverter 14:02:20 while HA is 13:58:20: a trim would corrupt the hour."""
    result = _check(WriteKind.TRIM, _trim_reading(datetime(2027, 5, 1, 13, 58, 20), 240))
    assert not result.ok
    assert result.reason == "trim_crosses_hour"


def test_counterexample_midnight_crossing() -> None:
    """Inverter 23:57:10 while HA is 00:01:40 the next day."""
    result = _check(WriteKind.TRIM, _trim_reading(datetime(2027, 5, 2, 0, 1, 40), -270))
    assert not result.ok
    assert result.reason in ("inverter_near_midnight", "target_near_midnight")


def test_freshness_and_rtt() -> None:
    reading = _trim_reading(datetime(2027, 5, 1, 14, 20, 0), 40)
    assert _check(WriteKind.TRIM, reading, send_delay=6).reason == "reading_not_fresh"
    assert _check(WriteKind.TRIM, reading, send_delay=-1).reason == "reading_not_fresh"
    slow = _trim_reading(datetime(2027, 5, 1, 14, 20, 0), 40, rtt=2.5)
    assert _check(WriteKind.TRIM, slow).reason == "rtt_too_high"


def test_schedule_boundary_padding() -> None:
    near = _trim_reading(datetime(2027, 5, 1, 13, 59, 30), 0)
    assert not _check(WriteKind.TRIM, near).ok  # minute 59 anyway
    trim = _trim_reading(datetime(2027, 5, 1, 17, 1, 20), 10)
    result = _check(WriteKind.TRIM, trim, boundaries=(time(17, 2),))
    assert result.reason == "schedule_boundary_in_span"
    assert _check(WriteKind.TRIM, trim, boundaries=(time(17, 5),)).ok
    late = _trim_reading(datetime(2027, 5, 1, 23, 27, 20), 0)
    assert _check(WriteKind.TRIM, late, boundaries=(time(23, 28),)).reason == (
        "schedule_boundary_in_span"
    )


@pytest.mark.parametrize(
    ("boundary", "blocked"),
    [
        (time(13, 50), True),  # inside the jumped hour: would be skipped
        (time(14, 0), True),
        (time(14, 23), True),  # within the 5 min pad after the target
        (time(13, 16), True),  # within the 5 min pad before the inverter clock
        (time(14, 30), False),
        (time(13, 10), False),
        (time(0, 0), False),
    ],
)
def test_dst_step_refuses_boundary_anywhere_in_jumped_span(boundary: time, blocked: bool) -> None:
    """Spring-forward from 13:20 to 14:20 must not jump over a schedule edge."""
    dst = _trim_reading(datetime(2027, 3, 20, 14, 20, 20), -3600)
    result = _check(WriteKind.DST_STEP, dst, boundaries=(boundary,))
    assert result.ok is not blocked
    if blocked:
        assert result.reason == "schedule_boundary_in_span"


def test_trim_offset_too_large() -> None:
    reading = _trim_reading(datetime(2027, 5, 1, 14, 30, 20), 360)
    assert _check(WriteKind.TRIM, reading).reason == "trim_offset_too_large"


def test_trim_word_backstop() -> None:
    """A reading whose raw H12/H13 disagree with its decoded time is refused."""
    good = _trim_reading(datetime(2027, 5, 1, 14, 20, 0), 40)
    forged = ClockReading(
        words=(good.words[0], good.words[1] ^ 0x0100, good.words[2]),
        inverter_wall=good.inverter_wall,
        utc_mid=good.utc_mid,
        mono_mid=good.mono_mid,
        rtt_s=good.rtt_s,
    )
    assert _check(WriteKind.TRIM, forged).reason == "trim_high_words_changed"


def test_dst_rejections() -> None:
    in_sync = _trim_reading(datetime(2027, 3, 20, 14, 20, 20), 0)
    assert _check(WriteKind.DST_STEP, in_sync).reason == "dst_step_direction_or_size_mismatch"
    late = _trim_reading(datetime(2027, 3, 20, 21, 40, 20), -3600)
    assert _check(WriteKind.DST_STEP, late).reason == "after_dst_deadline"
    stale = _trim_reading(datetime(2027, 3, 20, 14, 20, 20), -3600)
    forged = ClockReading(
        words=(stale.words[0], stale.words[1] ^ 0x0001, stale.words[2]),
        inverter_wall=stale.inverter_wall,
        utc_mid=stale.utc_mid,
        mono_mid=stale.mono_mid,
        rtt_s=stale.rtt_s,
    )
    assert _check(WriteKind.DST_STEP, forged).reason == "dst_date_words_changed"


def test_dst_needs_epoch() -> None:
    reading = _trim_reading(datetime(2027, 3, 20, 14, 20, 20), -3600)
    result = check_write_guards(
        kind=WriteKind.DST_STEP,
        reading=reading,
        send_utc=reading.utc_mid + timedelta(seconds=1),
        tz=LA,
        target_theta=-7 * HOUR,
        compensation=COMP,
        epoch=None,
        config=CFG,
    )
    assert result.reason == "no_dst_epoch"


def test_rollback_is_dst_class() -> None:
    """A rollback returns a stepped clock to the old offset (HA_local - S)."""
    stepped = _trim_reading(datetime(2027, 3, 20, 20, 20, 20), 0)
    result = _check(WriteKind.ROLLBACK, stepped, target_theta=-8 * HOUR)
    assert result.ok, result.reason
    assert result.target_wall is not None and result.target_wall.hour == 19


def test_unencodable_target() -> None:
    wall = datetime(2024, 6, 1, 14, 20, 20)
    at = utc(2024, 6, 1, 21, 20, 20)
    reading = ClockReading((0, 0, 0), wall + HALF_SECOND, at, 0.0, 0.1)
    result = _check(WriteKind.TRIM, reading)
    assert result.reason == "target_unencodable"


def test_exhaustive_trim_same_hour_sweep() -> None:
    """Whenever a trim passes, it keeps year/month/day/hour and the H12/H13 words.

    Sweeps HA local times across a whole day against inverter errors up to
    the 5-minute trim limit, both signs.
    """
    day = datetime(2027, 5, 1)
    passed = 0
    for second_of_day in range(0, 86400, 61):
        ha_local = day + timedelta(seconds=second_of_day)
        for error_s in range(-300, 301, 23):
            reading = _trim_reading(ha_local, error_s)
            for delay in (0.0, 2.5, 5.0):
                result = _check(WriteKind.TRIM, reading, send_delay=delay)
                if not result.ok:
                    continue
                passed += 1
                assert result.words is not None and result.target_wall is not None
                assert result.predicted_inverter_wall is not None
                assert result.words[:2] == reading.words[:2]
                inv = result.predicted_inverter_wall
                assert (inv.date(), inv.hour) == (
                    result.target_wall.date(),
                    result.target_wall.hour,
                )
                # The inverter cannot roll its hour before the write lands.
                assert inv.minute <= 58 and inv.second <= 45
    assert passed > 10_000


def test_sweep_dst_step_keeps_date() -> None:
    day = datetime(2027, 3, 20)
    passed = 0
    for second_of_day in range(0, 86400, 97):
        ha_local = day + timedelta(seconds=second_of_day)
        reading = _trim_reading(ha_local, -3600)
        result = _check(WriteKind.DST_STEP, reading)
        if not result.ok:
            continue
        passed += 1
        assert result.words is not None
        assert result.words[0] == reading.words[0]
        assert result.words[1] & 0xFF == reading.words[1] & 0xFF
        assert local_wall(LA, reading.utc_mid).time() < CFG.dst_deadline
    assert passed > 300


def test_one_second_sweep_across_hour_boundary() -> None:
    """1 s resolution across 14:57-15:02 against every offset in +/-5 min at 1 s."""
    passed = 0
    start = datetime(2027, 5, 1, 14, 57)
    for second in range(0, 300):
        ha_local = start + timedelta(seconds=second)
        at = _utc_for_local(ha_local)
        for error_s in range(-300, 301):
            reading = local_reading(LA, at, timedelta(seconds=error_s))
            send = reading.utc_mid + timedelta(seconds=1)
            result = check_write_guards(
                kind=WriteKind.TRIM,
                reading=reading,
                send_utc=send,
                tz=LA,
                target_theta=utc_offset(LA, send),
                compensation=COMP,
                epoch=None,
                config=CFG,
            )
            if not result.ok:
                continue
            passed += 1
            assert result.words is not None and result.target_wall is not None
            assert result.words[:2] == reading.words[:2]
            assert result.target_wall.hour == reading.inverter_wall.hour
            assert abs(result.target_wall - (local_wall(LA, send) + COMP)) < timedelta(seconds=1)
    assert passed > 1000


# --- Review round 1 regressions -------------------------------------------------


def _fall_epoch_check(
    kind: WriteKind, ha_local: datetime, error_s: float, boundaries: tuple[time, ...]
) -> GuardResult:
    """Guards in the fall-back epoch (after 2027-11-07), standard time -8 h."""
    reading = _trim_reading(ha_local, error_s)
    send = reading.utc_mid + timedelta(seconds=1)
    return check_write_guards(
        kind=kind,
        reading=reading,
        send_utc=send,
        tz=LA,
        target_theta=utc_offset(LA, send),
        compensation=COMP,
        epoch=current_epoch(LA, send),
        config=CFG,
        schedule_boundaries=boundaries,
    )


def test_s_h1_fall_back_across_interior_boundary() -> None:
    """Inverter 04:30:20 on PDT, target 03:30:20 PST, AC-charge edge at 04:00."""
    result = _fall_epoch_check(
        WriteKind.DST_STEP, datetime(2027, 11, 10, 3, 30, 20), 3600, (time(4, 0),)
    )
    assert result.reason == "schedule_boundary_in_span"
    assert _fall_epoch_check(WriteKind.DST_STEP, datetime(2027, 11, 10, 3, 30, 20), 3600, ()).ok


def test_s_h1_spring_forward_over_window() -> None:
    """Inverter 03:05:20 on PST, target 04:05:20 PDT, ToU window 03:15-03:45 inside."""
    dst = _trim_reading(datetime(2027, 3, 20, 4, 5, 20), -3600)
    for boundary in (time(3, 15), time(3, 45)):
        assert _check(WriteKind.DST_STEP, dst, boundaries=(boundary,)).reason == (
            "schedule_boundary_in_span"
        )


def test_s_h1_trim_across_interior_boundary() -> None:
    """Inverter 03:28:20, target 03:32:20, schedule start 03:30 (>= 1m40s from both ends)."""
    reading = _trim_reading(datetime(2027, 5, 1, 3, 32, 19), -240)
    result = _check(WriteKind.TRIM, reading, boundaries=(time(3, 30),))
    assert result.reason == "schedule_boundary_in_span"
    assert _check(WriteKind.TRIM, reading).ok


def test_i2_minute_window_judged_after_rounding() -> None:
    """A 12:58:59.6 target encodes as 12:59:00 and must be refused."""
    reading = _trim_reading(datetime(2027, 6, 10, 12, 58, 58, 600_000), -30)
    result = _check(WriteKind.TRIM, reading, send_delay=1.0)
    assert result.target_wall is not None
    assert result.target_wall.microsecond == 0
    assert result.reason == "target_minute_outside_window"


def test_i2_midnight_band_judged_after_rounding() -> None:
    reading = _trim_reading(datetime(2027, 6, 10, 23, 29, 58, 600_000), -30)
    assert _check(WriteKind.TRIM, reading, send_delay=1.0).reason == "target_near_midnight"


def test_i3_dst_direction_is_signed() -> None:
    """In a +1 h epoch a step must move +1 h; correct-back and rollback must move -1 h."""
    in_sync = _trim_reading(datetime(2027, 3, 20, 14, 20, 20), 0)
    # Rollback from an in-sync clock "forward" to -6 h would double DST.
    wrong = _check(WriteKind.ROLLBACK, in_sync, target_theta=timedelta(hours=-6))
    assert wrong.reason == "dst_step_direction_or_size_mismatch"
    wrong_cb = _check(WriteKind.DST_CORRECT_BACK, in_sync, target_theta=timedelta(hours=-6))
    assert wrong_cb.reason == "dst_step_direction_or_size_mismatch"
    right = _check(WriteKind.ROLLBACK, in_sync, target_theta=timedelta(hours=-8))
    assert right.ok, right.reason
    # A "step" backwards from a doubled clock is not a DST_STEP.
    doubled = _trim_reading(datetime(2027, 3, 20, 14, 20, 20), 3600)
    assert _check(WriteKind.DST_STEP, doubled).reason == "dst_step_direction_or_size_mismatch"
    assert _check(WriteKind.DST_CORRECT_BACK, doubled).ok
