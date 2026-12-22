"""Holding registers 68-73 are packed times, whatever their names say.

The definitions used to bound them as separate hour (0-23), minute (0-59) and
enable (0-1) values, which rejects real contents such as 14:30 (0x1E0E).
"""

from __future__ import annotations

import pytest

from pylxpweb.constants import registers as constants
from pylxpweb.registers import INVERTER_HOLDING_REGISTERS

BY_ADDRESS = {r.address: r for r in INVERTER_HOLDING_REGISTERS if 68 <= r.address <= 73}

# Consumers (eg4_web_monitor) look the packed words up under these keys.
PUBLISHED = {
    68: ("ac_charge_start_hour_1", "HOLD_AC_CHARGE_START_HOUR_1"),
    69: ("ac_charge_start_minute_1", "HOLD_AC_CHARGE_START_MINUTE_1"),
    70: ("ac_charge_end_hour_1", "HOLD_AC_CHARGE_END_HOUR_1"),
    71: ("ac_charge_end_minute_1", "HOLD_AC_CHARGE_END_MINUTE_1"),
    72: ("ac_charge_enable_period_1", "HOLD_AC_CHARGE_ENABLE_1"),
    73: ("ac_charge_enable_period_2", "HOLD_AC_CHARGE_ENABLE_2"),
}


@pytest.mark.parametrize("address", range(68, 74))
def test_bounds_accept_a_packed_time(address: int) -> None:
    """14:30 is 0x1E0E = 7694; no hour, minute or flag bound may exclude it."""
    register = BY_ADDRESS[address]
    assert register.min_value is None
    assert register.max_value is None


@pytest.mark.parametrize("address", range(68, 74))
def test_description_names_the_window_edge_and_the_packing(address: int) -> None:
    window, edge = divmod(address - 68, 2)
    expected = f"AC charge window {window + 1} {('start', 'end')[edge]} (packed hour|minute)."
    assert BY_ADDRESS[address].description == expected


def test_definitions_cover_the_same_registers_as_the_packed_constants() -> None:
    addresses = [
        getattr(constants, f"HOLD_AC_CHARGE_TIME_{window}_{edge}")
        for window in range(3)
        for edge in ("START", "END")
    ]
    assert addresses == sorted(BY_ADDRESS)


def test_published_names_are_unchanged() -> None:
    assert {a: (r.canonical_name, r.api_param_key) for a, r in BY_ADDRESS.items()} == PUBLISHED
