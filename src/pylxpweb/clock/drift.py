"""Drift-rate estimation. Diagnostics only: never used to compute a write target."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

MIN_FIT_SPAN = timedelta(hours=24)
MIN_FIT_SAMPLES = 3


@dataclass(frozen=True, slots=True)
class DriftFit:
    """Least-squares fit of clock offset against time."""

    seconds_per_day: float
    samples: int
    span: timedelta

    @property
    def ppm(self) -> float:
        """Drift rate in parts per million (positive: the inverter runs fast)."""
        return self.seconds_per_day / 86400 * 1e6


def fit_drift(samples: Sequence[tuple[datetime, float]]) -> DriftFit | None:
    """Fit offset (seconds) against UTC time.

    Args:
        samples: ``(utc_mid, theta_seconds)`` pairs from one continuous segment,
            with no external set events or own writes inside it.

    Returns:
        The fit, or ``None`` with fewer than three samples or under 24 h of span.
    """
    if len(samples) < MIN_FIT_SAMPLES:
        return None
    ordered = sorted(samples, key=lambda item: item[0])
    span = ordered[-1][0] - ordered[0][0]
    if span < MIN_FIT_SPAN:
        return None
    origin = ordered[0][0]
    xs = [(at - origin).total_seconds() / 86400 for at, _ in ordered]
    ys = [value for _, value in ordered]
    n = len(xs)
    mean_x = sum(xs) / n
    mean_y = sum(ys) / n
    sxx = sum((x - mean_x) ** 2 for x in xs)
    if sxx == 0:  # pragma: no cover - guarded by the span check
        return None
    sxy = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys, strict=True))
    return DriftFit(seconds_per_day=sxy / sxx, samples=n, span=span)


def projected_writes_per_year(seconds_per_day: float, threshold: timedelta) -> float:
    """Trim writes a year needed to hold ``threshold`` at a given drift (no pre-compensation)."""
    limit = threshold.total_seconds()
    if limit <= 0:
        raise ValueError("threshold must be positive")
    return 365.0 * abs(seconds_per_day) / limit
