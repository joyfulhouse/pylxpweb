"""The legacy INPUT_* address constants must match the typed input table.

Everything from address 6 to 59 used to be displaced (for example PV1 power as
the pair 6-7 instead of register 7), and four BMS/battery comments claimed
÷100 where the table, and live reads, say ÷10.
"""

from __future__ import annotations

import inspect
import re

import pytest

from pylxpweb.constants import registers as constants
from pylxpweb.registers import INVERTER_INPUT_REGISTERS

TYPED = {r.canonical_name: r for r in INVERTER_INPUT_REGISTERS}

CANONICAL = {
    "INPUT_STATUS": "device_status",
    "INPUT_V_PV1": "pv1_voltage",
    "INPUT_V_PV2": "pv2_voltage",
    "INPUT_V_PV3": "pv3_voltage",
    "INPUT_V_BAT": "battery_voltage",
    "INPUT_SOC_SOH": "soc_soh_packed",
    "INPUT_P_PV1": "pv1_power",
    "INPUT_P_PV2": "pv2_power",
    "INPUT_P_PV3": "pv3_power",
    "INPUT_P_CHARGE": "charge_power",
    "INPUT_P_DISCHARGE": "discharge_power",
    "INPUT_V_AC_R": "grid_voltage_r",
    "INPUT_V_AC_S": "grid_voltage_s",
    "INPUT_V_AC_T": "grid_voltage_t",
    "INPUT_F_AC": "grid_frequency",
    "INPUT_P_INV": "inverter_power",
    "INPUT_P_REC": "rectifier_power",
    "INPUT_PF": "power_factor",
    "INPUT_V_EPS_R": "eps_voltage_r",
    "INPUT_V_EPS_S": "eps_voltage_s",
    "INPUT_V_EPS_T": "eps_voltage_t",
    "INPUT_F_EPS": "eps_frequency",
    "INPUT_P_EPS": "eps_power",
    "INPUT_S_EPS": "eps_apparent_power",
    "INPUT_P_TO_GRID": "power_to_grid",
    "INPUT_P_TO_USER": "power_to_user",
    "INPUT_E_INV_DAY": "inverter_energy_today",
    "INPUT_E_REC_DAY": "ac_charge_energy_today",
    "INPUT_E_CHG_DAY": "charge_energy_today",
    "INPUT_E_DISCHG_DAY": "discharge_energy_today",
    "INPUT_E_EPS_DAY": "eps_energy_today",
    "INPUT_E_TO_GRID_DAY": "grid_export_energy_today",
    "INPUT_E_TO_USER_DAY": "grid_import_energy_today",
    "INPUT_V_BUS1": "bus_voltage_1",
    "INPUT_V_BUS2": "bus_voltage_2",
    "INPUT_E_INV_ALL": "inverter_energy_total",
    "INPUT_E_REC_ALL": "ac_charge_energy_total",
    "INPUT_E_CHG_ALL": "charge_energy_total",
    "INPUT_E_DISCHG_ALL": "discharge_energy_total",
    "INPUT_E_EPS_ALL": "eps_energy_total",
    "INPUT_E_TO_GRID_ALL": "grid_export_energy_total",
    "INPUT_E_TO_USER_ALL": "grid_import_energy_total",
}

BMS = {
    "INPUT_BMS_MAX_CHG_CURR": "bms_charge_current_limit",
    "INPUT_BMS_MAX_DISCHG_CURR": "bms_discharge_current_limit",
    "INPUT_BMS_CURRENT": "battery_current_bms",
}


@pytest.mark.parametrize(("constant", "canonical"), [*CANONICAL.items(), *BMS.items()])
def test_address_and_width_match_the_typed_table(constant: str, canonical: str) -> None:
    register = TYPED[canonical]
    low = register.address
    expected = (low, low + 1) if register.bit_width == 32 else low
    assert getattr(constants, constant) == expected


def test_every_constant_in_the_runtime_block_is_checked() -> None:
    """A new INPUT_* constant below address 60 has to be added to the table above."""
    block = {
        name
        for name, value in vars(constants).items()
        if name.startswith("INPUT_")
        and isinstance(value, (int, tuple))
        and (value if isinstance(value, int) else value[0]) < 60
    }
    assert block == set(CANONICAL)


@pytest.mark.parametrize(("constant", "canonical"), [*CANONICAL.items(), *BMS.items()])
def test_scale_comment_matches_the_typed_table(constant: str, canonical: str) -> None:
    """Where the comment states a divisor, it is the one the table decodes with."""
    line = re.search(rf"^{constant} = .*$", inspect.getsource(constants), re.M)
    assert line
    stated = re.search(r"/(\d+)\b", line[0].partition("#")[2])
    if stated:
        assert int(stated[1]) == TYPED[canonical].scale.value
    elif not constant.startswith("INPUT_E_"):
        assert TYPED[canonical].scale.value == 1
