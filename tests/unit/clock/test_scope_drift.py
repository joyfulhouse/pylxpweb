"""Write scope is empty and fails closed; drift fitting."""

from __future__ import annotations

from datetime import timedelta
from types import MappingProxyType

import pytest

from pylxpweb.clock.drift import fit_drift, projected_writes_per_year
from pylxpweb.clock.scope import CLOCK_WRITE_SCOPE, ClockWriteCapability, write_capability

from ._support import utc


def test_scope_is_empty_in_phase_0() -> None:
    assert len(CLOCK_WRITE_SCOPE) == 0
    assert write_capability("EG4_HYBRID", "FAAB-2727") is None
    with pytest.raises(TypeError):
        CLOCK_WRITE_SCOPE[("x", "y")] = ClockWriteCapability(True, True, "")  # type: ignore[index]


def test_capability_lookup_fails_closed() -> None:
    cap = ClockWriteCapability(trim=True, dst_step=False, evidence_ref="probe P1")
    scope = MappingProxyType({("EG4_HYBRID", "FAAB-27"): cap, ("EG4_HYBRID", ""): cap})
    assert write_capability("EG4_HYBRID", "FAAB-2727", scope) is cap
    assert write_capability("EG4_HYBRID", "FAAC-2727", scope) is None
    assert write_capability(None, "FAAB-2727", scope) is None
    assert write_capability("EG4_HYBRID", None, scope) is None
    assert write_capability("EG4_OFFGRID", "FAAB-2727", scope) is None


def test_fit_drift() -> None:
    t0 = utc(2027, 1, 1)
    samples = [(t0 + timedelta(hours=h), -28800.0 + 2.0 * h / 24) for h in range(0, 72, 6)]
    fit = fit_drift(samples)
    assert fit is not None
    assert fit.seconds_per_day == pytest.approx(2.0)
    assert fit.ppm == pytest.approx(2.0 / 86400 * 1e6)
    assert fit.samples == len(samples)
    assert fit_drift(samples[:2]) is None
    assert fit_drift([(t0 + timedelta(hours=h), 0.0) for h in range(5)]) is None


def test_projected_writes() -> None:
    assert projected_writes_per_year(2.0, timedelta(seconds=30)) == pytest.approx(365 * 2 / 30)
    assert projected_writes_per_year(-2.0, timedelta(seconds=30)) == pytest.approx(365 * 2 / 30)
    with pytest.raises(ValueError):
        projected_writes_per_year(1.0, timedelta(0))
