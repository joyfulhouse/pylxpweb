"""How the portal's number for a holding register relates to the raw register value.

Cloud writes divide by this number and cloud reads multiply by it. Both must use the
same one, or a value that is read and written back would change by a factor of 10.
"""

from __future__ import annotations


def portal_divisor(register: int) -> int:
    """Return raw value / portal value for a value register (1 if they are the same).

    This is the scale of the register's definition. A few registers have a definition
    in raw units although the portal shows kW or volts: ``CLOUD_WRITE_DIV10_REGISTERS``
    and the peak-shaving names in ``LOCAL_PARAM_SCALE_DIV10``.
    """
    from pylxpweb.constants.registers import (
        CLOUD_WRITE_DIV10_REGISTERS,
        LOCAL_PARAM_SCALE_DIV10,
        REGISTER_TO_PARAM_KEYS,
    )
    from pylxpweb.registers import HOLDING_BY_ADDRESS

    for definition in HOLDING_BY_ADDRESS.get(register, ()):
        if definition.bit_position is None and definition.scale.value != 1:
            return int(definition.scale.value)
    names = REGISTER_TO_PARAM_KEYS.get(register, [])
    if register in CLOUD_WRITE_DIV10_REGISTERS or LOCAL_PARAM_SCALE_DIV10.intersection(names):
        return 10
    return 1
