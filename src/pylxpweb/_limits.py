"""Limits that both a register definition and the device setters use.

They are apart from ``pylxpweb.constants`` because its register names are built from
the definitions: a definition that imported from there would import in a circle.
"""

from __future__ import annotations

# On-grid discharge cutoff SOC (holding register 105) write bounds — the ONE
# place both setters and the canonical register definition read them from.
# Ceiling 100, not the portal's 90 arrow-button hint: a portal-typed 95 is
# stored on a Luxpower LXP-LB-US 10K and 101 is rejected (eg4 #603); 96-100
# are inferred from that pair, not individually tested.
# Do not restore the portal hint as a floor: 5 is stored/read back on a
# FlexBOSS21; 0-4 are untested. Device/portal rejection remains authoritative.
ONGRID_DISCHARGE_CUTOFF_SOC_MIN = 0
ONGRID_DISCHARGE_CUTOFF_SOC_MAX = 100
