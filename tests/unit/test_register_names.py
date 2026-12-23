"""The local name table comes from the register definitions, with listed exceptions.

An exception that no longer makes a difference must go, and a new difference must
be decided on purpose. Both change a number or a name below.
"""

from __future__ import annotations

from pylxpweb.constants import registers as table
from pylxpweb.registers import HOLDING_BY_ADDRESS

NAMES = table.REGISTER_TO_PARAM_KEYS

# The position of a name is its bit, except in register 120. Written out here, so that
# a change in the definitions can't move a bit unnoticed.
BIT_ORDER = {
    21: [
        "FUNC_EPS_EN",
        "FUNC_OVF_LOAD_DERATE_EN",
        "FUNC_DRMS_EN",
        "FUNC_LVRT_EN",
        "FUNC_ANTI_ISLAND_EN",
        "FUNC_NEUTRAL_DETECT_EN",
        "FUNC_GRID_ON_POWER_SS_EN",
        "FUNC_AC_CHARGE",
        "FUNC_SW_SEAMLESSLY_EN",
        "FUNC_SET_TO_STANDBY",
        "FUNC_FORCED_DISCHG_EN",
        "FUNC_FORCED_CHG_EN",
        "FUNC_ISO_EN",
        "FUNC_GFCI_EN",
        "FUNC_DCI_EN",
        "FUNC_FEED_IN_GRID_EN",
    ],
    26: [
        "FUNC_LSP_WHOLE_BYPASS_1_EN",
        "FUNC_LSP_WHOLE_BYPASS_2_EN",
        "FUNC_LSP_WHOLE_BYPASS_3_EN",
        "FUNC_LSP_WHOLE_BAT_FIRST_1_EN",
        "FUNC_LSP_WHOLE_BAT_FIRST_2_EN",
        "FUNC_LSP_WHOLE_BAT_FIRST_3_EN",
        "FUNC_LSP_WHOLE_SELF_CONSUMPTION_1_EN",
        "FUNC_LSP_WHOLE_SELF_CONSUMPTION_2_EN",
        "FUNC_LSP_WHOLE_SELF_CONSUMPTION_3_EN",
        "FUNC_LSP_BATT_VOLT_OR_SOC",
    ],
    110: [
        "FUNC_PV_GRID_OFF_EN",
        "FUNC_RUN_WITHOUT_GRID",
        "FUNC_MICRO_GRID_EN",
        "FUNC_BAT_SHARED",
        "FUNC_CHARGE_LAST",
        "FUNC_110_BIT5",
        "FUNC_110_BIT6",
        "FUNC_BUZZER_EN",
        "FUNC_110_BIT8",
        "FUNC_110_BIT9",
        "FUNC_TAKE_LOAD_TOGETHER",
        "FUNC_110_BIT11",
        "FUNC_110_BIT12",
        "FUNC_110_BIT13",
        "FUNC_GREEN_EN",
        "FUNC_BATTERY_ECO_EN",
    ],
    120: [
        "FUNC_HALF_HOUR_AC_CHG_START_EN",
        "BIT_AC_CHARGE_TYPE",
        "BIT_DISCHG_CONTROL_TYPE",
        "BIT_ON_GRID_EOD_TYPE",
        "BIT_GENERATOR_CHARGE_TYPE",
    ],
    179: [
        "FUNC_179_BIT0",
        "FUNC_179_BIT1",
        "FUNC_179_BIT2",
        "FUNC_PV_SELL_TO_GRID_EN",
        "FUNC_179_BIT4",
        "FUNC_179_BIT5",
        "FUNC_179_BIT6",
        "FUNC_GRID_PEAK_SHAVING",
        "FUNC_179_BIT8",
        "FUNC_BAT_CHARGE_CONTROL",
        "FUNC_BAT_DISCHARGE_CONTROL",
        "FUNC_AC_COUPLING_FUNCTION",
        "FUNC_179_BIT12",
        "FUNC_179_BIT13",
        "FUNC_179_BIT14",
        "FUNC_ON_GRID_ALWAYS_ON",
    ],
    233: [
        "FUNC_QUICK_CHG_START_EN",
        "FUNC_BATTERY_BACKUP_CTRL",
        "FUNC_233_BIT2",
        "FUNC_233_BIT3",
        "FUNC_233_BIT4",
        "FUNC_233_BIT5",
        "FUNC_233_BIT6",
        "FUNC_233_BIT7",
        "FUNC_233_BIT8",
        "FUNC_233_BIT9",
        "FUNC_233_BIT10",
        "FUNC_233_BIT11",
        "FUNC_SPORADIC_CHARGE",
        "FUNC_233_BIT13",
        "FUNC_233_BIT14",
        "FUNC_233_BIT15",
    ],
}


# The two lists of whole registers that differ from the definitions, written out too.
NAMES_WITHOUT_DEFINITION = {
    152: "HOLD_AC_FIRST_TIME_0_START",
    153: "HOLD_AC_FIRST_TIME_0_END",
    154: "HOLD_AC_FIRST_TIME_1_START",
    155: "HOLD_AC_FIRST_TIME_1_END",
    156: "HOLD_AC_FIRST_TIME_2_START",
    157: "HOLD_AC_FIRST_TIME_2_END",
    209: "HOLD_PEAK_SHAVING_TIME_0_START",
    210: "HOLD_PEAK_SHAVING_TIME_0_END",
    211: "HOLD_PEAK_SHAVING_TIME_1_START",
    212: "HOLD_PEAK_SHAVING_TIME_1_END",
    256: "HOLD_GEN_TIME_0_START",
    257: "HOLD_GEN_TIME_0_END",
    258: "HOLD_GEN_TIME_1_START",
    259: "HOLD_GEN_TIME_1_END",
    269: "HOLD_OFF_GRID_TIME_0_START",
    270: "HOLD_OFF_GRID_TIME_0_END",
    271: "HOLD_OFF_GRID_TIME_1_START",
    272: "HOLD_OFF_GRID_TIME_1_END",
    273: "HOLD_OFF_GRID_TIME_2_START",
    274: "HOLD_OFF_GRID_TIME_2_END",
}
DEFINED_WITHOUT_NAME = {
    *(9, 10, 59, 60, 61, 62, 90, 91, 99, 112, 118, 119, 144, 145, 146, 147, 148, 149, 151),
    *(162, 163, 164, 165, 166, 167, 168, 176, 177, 194, 195, 196, 197, 198),
}


def test_every_name_is_the_defined_one_or_an_exception() -> None:
    for register, names in NAMES.items():
        if register in table._NAMES_WITHOUT_DEFINITION:
            assert names == [table._NAMES_WITHOUT_DEFINITION[register]]
            continue
        for entry in HOLDING_BY_ADDRESS[register]:
            if entry.bit_position is None or register == 120:
                assert entry.api_param_key in names
                continue
            other = table._OTHER_BIT_NAMES.get(register, {})
            expected = other.get(entry.bit_position, entry.api_param_key)
            placeholder = f"FUNC_{register}_BIT{entry.bit_position}"
            assert names[entry.bit_position] == (expected or placeholder)


def test_no_exception_is_out_of_date() -> None:
    assert table._NAMES_WITHOUT_DEFINITION == NAMES_WITHOUT_DEFINITION
    assert not table._NAMES_WITHOUT_DEFINITION.keys() & HOLDING_BY_ADDRESS.keys()
    assert table._DEFINED_WITHOUT_NAME == DEFINED_WITHOUT_NAME
    assert HOLDING_BY_ADDRESS.keys() >= table._DEFINED_WITHOUT_NAME
    assert not table._DEFINED_WITHOUT_NAME & NAMES.keys()
    assert sum(map(len, table._OTHER_BIT_NAMES.values())) == 16
    for register, others in table._OTHER_BIT_NAMES.items():
        defined = {e.bit_position: e.api_param_key for e in HOLDING_BY_ADDRESS[register]}
        for bit, name in others.items():
            assert bit in defined
            assert name != defined[bit]


def test_a_list_index_is_the_bit_position() -> None:
    assert {register: names for register, names in NAMES.items() if len(names) > 1} == BIT_ORDER
    for register in (110, 233):
        for bit, name in enumerate(NAMES[register]):
            assert "_BIT" not in name or name == f"FUNC_{register}_BIT{bit}"
    # Register 120 has fields of several bits, so its offsets are listed apart.
    fields = {name: table.BIT_FIELD_LAYOUT[name] for name in NAMES[120]}
    assert list(fields.values()) == [(0, 1), (1, 3), (4, 2), (6, 1), (7, 1)]


def test_no_name_is_at_two_registers() -> None:
    names = [name for keys in NAMES.values() for name in keys]
    assert len(names) == len(set(names)) == len(table.PARAM_KEY_TO_REGISTER)
