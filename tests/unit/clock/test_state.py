"""State persistence: round trip and fail-closed restore."""

from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest

from pylxpweb.clock.state import (
    STATE_VERSION,
    DeviceClockState,
    IntentStatus,
    LatchReason,
    Phase,
    ReadingSnapshot,
    WriteIntent,
    WriteKind,
)
from pylxpweb.clock.zone import ZoneEpoch

from ._support import utc

NOW = utc(2027, 6, 10, 16)


def _full_state() -> DeviceClockState:
    return DeviceClockState(
        manager_start=NOW - timedelta(days=3),
        phase=Phase.LATCHED,
        epoch=ZoneEpoch(utc(2027, 3, 14, 10), timedelta(hours=-8), timedelta(hours=-7)),
        grace_until=NOW,
        settle_bucket="stale_dst",
        settle_first=NOW - timedelta(minutes=5),
        watch_until=NOW + timedelta(hours=26),
        epoch_writes=2,
        correct_back_used=True,
        correct_back_forbidden=True,
        latch_reason=LatchReason.REVERTED,
        cloud_flip_utc=NOW - timedelta(hours=1),
        last_reading=ReadingSnapshot(NOW, timedelta(hours=-7, seconds=3), 0.25),
        external_events=(NOW - timedelta(days=2),),
        trim_writes=(NOW - timedelta(days=9), NOW - timedelta(days=1)),
        trim_suspended_until=NOW + timedelta(days=30),
        trim_suspend_reason="external_setter",
        trim_candidate=NOW - timedelta(minutes=30),
        trim_candidate_sign=-1,
        last_trim_utc=NOW - timedelta(hours=2),
        last_trim_theta=timedelta(hours=-7, milliseconds=500),
        intent=WriteIntent(
            kind=WriteKind.DST_CORRECT_BACK,
            target_theta=timedelta(hours=-7),
            created_utc=NOW,
            status=IntentStatus.VERIFIED,
            sent_utc=NOW + timedelta(seconds=1),
            target_wall=datetime(2027, 6, 10, 9, 0, 1, 50_000),
            words=(1563, 2314, 256),
            verified_utc=NOW + timedelta(seconds=4),
            verified_theta=timedelta(hours=-7, seconds=1),
            tick_checked=True,
            reason=None,
        ),
        drift_samples=((NOW - timedelta(hours=1), -25199.5), (NOW, -25199.0)),
        would_write_key="dst_step:x:0",
    )


def test_round_trip_through_json() -> None:
    state = _full_state()
    blob = json.loads(json.dumps(state.to_dict()))
    assert blob["version"] == STATE_VERSION
    assert DeviceClockState.from_dict(blob, now_utc=NOW) == state


def test_round_trip_initial() -> None:
    state = DeviceClockState.initial(NOW)
    assert DeviceClockState.from_dict(state.to_dict(), now_utc=NOW) == state


@pytest.mark.parametrize(
    "blob",
    [
        None,
        "garbage",
        {},
        {"version": STATE_VERSION + 1},
        {"version": STATE_VERSION, "manager_start": None, "phase": "idle"},
        {"version": STATE_VERSION, "manager_start": "2027-06-10T16:00:00", "phase": "idle"},
        {"version": STATE_VERSION, "manager_start": "2027-06-10T16:00:00+00:00", "phase": "bogus"},
    ],
)
def test_bad_blob_restores_as_state_loss(blob: object) -> None:
    state = DeviceClockState.from_dict(blob, now_utc=NOW)
    assert state == DeviceClockState.fresh_after_loss(NOW)
    assert state.correct_back_forbidden
    assert state.trim_suspended_until == NOW + timedelta(hours=24)


def test_corrupt_nested_fields_restore_as_state_loss() -> None:
    blob = _full_state().to_dict()
    for key, bad in (
        ("epoch", {"transition_utc": None, "offset_before": 1, "offset_after": 2}),
        ("last_reading", {"utc_mid": "x", "theta": 1, "rtt_s": 0.1}),
        ("trim_writes", [None]),
        ("drift_samples", [[None, 1.0]]),
        ("intent", {"kind": "dst_step"}),
        ("grace_until", 12),
        ("last_trim_theta", True),
    ):
        broken = {**blob, key: bad}
        assert DeviceClockState.from_dict(broken, now_utc=NOW) == DeviceClockState.fresh_after_loss(
            NOW
        )
    bad_wall = {**blob, "intent": {**blob["intent"], "target_wall": "2027-06-10T09:00:00+00:00"}}
    assert DeviceClockState.from_dict(bad_wall, now_utc=NOW).correct_back_forbidden


def test_write_kind_is_dst() -> None:
    assert WriteKind.DST_STEP.is_dst
    assert WriteKind.ROLLBACK.is_dst
    assert not WriteKind.TRIM.is_dst
