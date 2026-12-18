"""Read-only timing counters for Modbus transports (#350).

A host that schedules several consumers over one gateway needs to know where
a slow operation spent its time. ``BaseModbusTransport`` measures, for each
transport instance:

- ``operation_wait``: time a public operation (``read_runtime()``,
  ``write_parameters()``, ...) waited for the transport's operation lock
  before it could start. This is queueing inside pylxpweb, behind another
  operation on the same transport.
- ``operation_hold``: how long each operation then held the lock, including
  all of its frames, retries and backoff.
- ``frame_round_trip``: each register request on the wire, from send until a
  response or error. For a shared host connection this also includes waiting
  behind other consumers in that connection's request lock, which pylxpweb
  cannot separate.
- ``frame_failure``: the subset of frames that ended in an error or timeout.

Counters are monotonic sums since construction or :meth:`reset_timing`. They
are diagnostics only: nothing in the transport reads them, and recording
them never changes scheduling or retries.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["DurationStats", "TransportTiming"]


@dataclass(frozen=True, slots=True)
class DurationStats:
    """Count, total, maximum and latest of a set of durations, in seconds."""

    count: int = 0
    total_seconds: float = 0.0
    max_seconds: float = 0.0
    last_seconds: float | None = None

    @property
    def mean_seconds(self) -> float | None:
        """Average duration, or ``None`` before the first sample."""
        return self.total_seconds / self.count if self.count else None

    def add(self, seconds: float) -> DurationStats:
        """Return these statistics with one more sample (negative clamps to 0)."""
        seconds = max(0.0, seconds)
        return DurationStats(
            count=self.count + 1,
            total_seconds=self.total_seconds + seconds,
            max_seconds=max(self.max_seconds, seconds),
            last_seconds=seconds,
        )


@dataclass(frozen=True, slots=True)
class TransportTiming:
    """A snapshot of one transport's timing counters (see module docstring)."""

    operation_wait: DurationStats = DurationStats()
    operation_hold: DurationStats = DurationStats()
    frame_round_trip: DurationStats = DurationStats()
    frame_failure: DurationStats = DurationStats()
