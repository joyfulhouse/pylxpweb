"""Exceptions raised by the inverter clock package."""

from __future__ import annotations

from pylxpweb.exceptions import LuxpowerError


class ClockError(LuxpowerError):
    """Base class for inverter clock errors."""


class ClockDecodeError(ClockError, ValueError):
    """The H12-H14 words do not decode to a valid calendar date and time."""


class ClockUnavailable(ClockError):
    """No local transport can read the inverter clock (cloud-only, or none attached)."""


class ClockWriteNotPermitted(ClockError):
    """A clock write was requested where none is permitted.

    Phase 0 ships observe mode only. Every write path raises this until the
    evidence gates for a write capability have passed (eg4_web_monitor#728).
    """


class ClockWriteRejected(ClockError):
    """The device answered a clock write with a Modbus exception."""


class ClockWriteAmbiguous(ClockError):
    """A clock write may or may not have reached the device (for example a timeout)."""


class ClockGuardViolation(ClockError):
    """A pre-send guard refused the write. Nothing was sent."""
