"""The local name table comes from the register definitions, with listed exceptions.

An exception that no longer makes a difference must go, and a new difference must
be decided on purpose. Both change a number or a name below.
"""

from __future__ import annotations

from pylxpweb.constants import registers as table
from pylxpweb.registers import HOLDING_BY_ADDRESS

NAMES = table.REGISTER_TO_PARAM_KEYS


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
    assert len(table._NAMES_WITHOUT_DEFINITION) == 20
    assert not table._NAMES_WITHOUT_DEFINITION.keys() & HOLDING_BY_ADDRESS.keys()
    assert len(table._DEFINED_WITHOUT_NAME) == 33
    assert HOLDING_BY_ADDRESS.keys() >= table._DEFINED_WITHOUT_NAME
    assert not table._DEFINED_WITHOUT_NAME & NAMES.keys()
    assert sum(map(len, table._OTHER_BIT_NAMES.values())) == 16
    for register, others in table._OTHER_BIT_NAMES.items():
        defined = {e.bit_position: e.api_param_key for e in HOLDING_BY_ADDRESS[register]}
        for bit, name in others.items():
            assert bit in defined
            assert name != defined[bit]


def test_a_list_index_is_the_bit_position() -> None:
    lengths = {register: len(names) for register, names in NAMES.items() if len(names) > 1}
    assert lengths == {21: 16, 26: 10, 110: 16, 120: 5, 179: 16, 233: 16}
    for register in (110, 233):
        for bit, name in enumerate(NAMES[register]):
            assert "_BIT" not in name or name == f"FUNC_{register}_BIT{bit}"
    # Register 120 has fields of several bits, so its offsets are listed apart.
    fields = {name: table.BIT_FIELD_LAYOUT[name] for name in NAMES[120]}
    assert list(fields.values()) == [(0, 1), (1, 3), (4, 2), (6, 1), (7, 1)]


def test_every_name_belongs_to_one_register() -> None:
    names = [name for keys in NAMES.values() for name in keys]
    assert len(names) == len(set(names)) == len(table.PARAM_KEY_TO_REGISTER)
