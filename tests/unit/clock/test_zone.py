"""Zone epochs: the most recent offset transition, to the second."""

from __future__ import annotations

from datetime import timedelta
from zoneinfo import ZoneInfo

import pytest

from pylxpweb.clock.zone import current_epoch, local_wall, require_utc, utc_offset

from ._support import utc

HOUR = timedelta(hours=1)

# (zone, an instant shortly after the transition, expected transition UTC, step)
KNOWN = [
    ("America/Los_Angeles", utc(2027, 3, 14, 12), utc(2027, 3, 14, 10), HOUR),
    ("America/Los_Angeles", utc(2027, 11, 7, 12), utc(2027, 11, 7, 9), -HOUR),
    ("America/New_York", utc(2027, 3, 14, 12), utc(2027, 3, 14, 7), HOUR),
    ("America/New_York", utc(2027, 11, 7, 12), utc(2027, 11, 7, 6), -HOUR),
    ("Europe/London", utc(2027, 3, 28, 6), utc(2027, 3, 28, 1), HOUR),
    ("Europe/London", utc(2027, 10, 31, 6), utc(2027, 10, 31, 1), -HOUR),
    ("Europe/Berlin", utc(2027, 3, 28, 6), utc(2027, 3, 28, 1), HOUR),
    ("Europe/Berlin", utc(2027, 10, 31, 6), utc(2027, 10, 31, 1), -HOUR),
]


@pytest.mark.parametrize(("zone", "now", "transition", "step"), KNOWN)
def test_known_transitions(zone: str, now, transition, step) -> None:  # type: ignore[no-untyped-def]
    epoch = current_epoch(ZoneInfo(zone), now)
    assert epoch is not None
    assert epoch.transition_utc == transition
    assert epoch.step == step


@pytest.mark.parametrize(
    "zone",
    [
        "Australia/Sydney",
        "Pacific/Auckland",
        "America/Santiago",
        "Australia/Lord_Howe",
        "Africa/Casablanca",
        "America/Los_Angeles",
        "Europe/London",
    ],
)
@pytest.mark.parametrize("days", [0, 17, 45, 101, 200, 333])
def test_epoch_is_exact_and_latest(zone: str, days: int) -> None:
    tz = ZoneInfo(zone)
    now = utc(2026, 12, 18, 12) + timedelta(days=days, hours=days % 7)
    epoch = current_epoch(tz, now)
    if epoch is None:
        # Legitimate when the zone's data has no transition in the horizon
        # (for example Morocco in recent tzdata); verify that independently.
        probe = now - timedelta(days=400)
        while probe < now:
            assert utc_offset(tz, probe) == utc_offset(tz, now)
            probe += timedelta(hours=6)
        return
    t = epoch.transition_utc
    assert utc_offset(tz, t) == epoch.offset_after == utc_offset(tz, now)
    assert utc_offset(tz, t - timedelta(seconds=1)) == epoch.offset_before
    assert epoch.offset_before != epoch.offset_after
    # Independent check: no other transition between T and now (hourly scan).
    probe = t
    while probe < now:
        assert utc_offset(tz, probe) == epoch.offset_after
        probe += timedelta(minutes=30)


def test_lord_howe_half_hour_step() -> None:
    epoch = current_epoch(ZoneInfo("Australia/Lord_Howe"), utc(2027, 1, 15))
    assert epoch is not None
    assert abs(epoch.step) == timedelta(minutes=30)


@pytest.mark.parametrize("zone", ["UTC", "America/Phoenix", "Asia/Tokyo", "America/Mexico_City"])
def test_zones_without_recent_transition(zone: str) -> None:
    # Mexico abolished DST in 2022; by late 2026 it is beyond the horizon.
    assert current_epoch(ZoneInfo(zone), utc(2026, 12, 18, 12)) is None


def test_mexico_city_within_horizon_of_last_transition() -> None:
    epoch = current_epoch(ZoneInfo("America/Mexico_City"), utc(2022, 12, 1))
    assert epoch is not None
    assert epoch.step == -HOUR


def test_require_utc_and_local_wall() -> None:
    with pytest.raises(ValueError, match="aware"):
        require_utc(utc(2026, 1, 1).replace(tzinfo=None))
    la = ZoneInfo("America/Los_Angeles")
    assert local_wall(la, utc(2026, 7, 1, 12)).hour == 5
    assert local_wall(la, utc(2026, 7, 1, 12)).tzinfo is None


@pytest.mark.parametrize("zone", ["America/Los_Angeles", "Australia/Lord_Howe", "Europe/London"])
def test_advance_epoch_matches_full_scan(zone: str) -> None:
    from pylxpweb.clock.zone import advance_epoch

    tz = ZoneInfo(zone)
    t = utc(2027, 1, 1, 0, 7)
    previous = current_epoch(tz, t)
    previous_t = t
    end = utc(2028, 3, 1)
    while t < end:
        t += timedelta(hours=5, minutes=13)
        fast = advance_epoch(tz, previous, previous_t, t)
        assert fast == current_epoch(tz, t)
        previous, previous_t = fast, t
    # A long gap or no history falls back to the full scan.
    assert advance_epoch(tz, None, None, t) == current_epoch(tz, t)
    assert advance_epoch(tz, previous, t - timedelta(days=3), t) == current_epoch(tz, t)


def test_i5_advance_epoch_revalidates_against_the_zone() -> None:
    """An LA epoch shares Phoenix's summer offset but is not a Phoenix transition."""
    from pylxpweb.clock.zone import advance_epoch

    la = ZoneInfo("America/Los_Angeles")
    phoenix = ZoneInfo("America/Phoenix")
    t = utc(2027, 6, 10, 16)
    la_epoch = current_epoch(la, t)
    assert la_epoch is not None and la_epoch.offset_after == timedelta(hours=-7)
    assert advance_epoch(phoenix, la_epoch, t - timedelta(hours=1), t) == current_epoch(phoenix, t)
    assert advance_epoch(phoenix, la_epoch, t - timedelta(hours=1), t) != la_epoch
    # The same zone still takes the fast path.
    assert advance_epoch(la, la_epoch, t - timedelta(hours=1), t) is la_epoch


def test_i5_zone_change_leaves_the_dst_regime() -> None:
    from pylxpweb.clock.policy import EvalContext, evaluate
    from pylxpweb.clock.state import DeviceClockState, Phase

    from ._support import local_reading

    la = ZoneInfo("America/Los_Angeles")
    phoenix = ZoneInfo("America/Phoenix")
    t = utc(2027, 6, 10, 16)
    in_la = evaluate(
        DeviceClockState.initial(t - timedelta(days=30)),
        local_reading(la, t - timedelta(minutes=5), timedelta(0)),
        EvalContext(tz=la, now_utc=t - timedelta(minutes=5)),
    ).state
    assert in_la.epoch is not None
    moved = evaluate(
        in_la, local_reading(phoenix, t, timedelta(0)), EvalContext(tz=phoenix, now_utc=t)
    )
    assert moved.state.epoch == current_epoch(phoenix, t)
    assert moved.state.phase is Phase.IDLE
