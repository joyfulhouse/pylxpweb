"""Write-capability scope. Empty until the evidence gates pass.

The eg4_web_monitor register-annotation ladder requires a register below
rung 2 to stay write-inaccessible. H12-H14 write semantics are unproven, so
this table is empty in Phase 0: no family and firmware may write the clock.
Each future entry must cite its evidence (probe captures, firmware RE).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType


@dataclass(frozen=True, slots=True)
class ClockWriteCapability:
    """What a family and firmware prefix may write, and the evidence for it."""

    trim: bool
    dst_step: bool
    evidence_ref: str


CLOCK_WRITE_SCOPE: Mapping[tuple[str, str], ClockWriteCapability] = MappingProxyType({})
"""``(family, firmware prefix) -> capability``. Empty in Phase 0."""


def write_capability(
    family: str | None,
    firmware: str | None,
    scope: Mapping[tuple[str, str], ClockWriteCapability] = CLOCK_WRITE_SCOPE,
) -> ClockWriteCapability | None:
    """Return the capability for a device, failing closed.

    A missing or unknown family or firmware never matches.
    """
    if not family or not firmware:
        return None
    for (scope_family, prefix), capability in scope.items():
        if family == scope_family and prefix and firmware.startswith(prefix):
            return capability
    return None
