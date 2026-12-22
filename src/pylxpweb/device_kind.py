"""Inverter or GridBOSS: which of the two register sets a device has.

A GridBOSS (MIDbox) reuses register addresses of the inverters for other
settings. Holding register 20 is the PV input mode of an inverter and the smart
port modes of a GridBOSS. The kind says which set applies. It sits above
:class:`~pylxpweb.devices.inverters.InverterFamily`, which only divides
inverters.

The kind comes from what was read from the device, never from the class that
represents it: both device classes are also built when register 19 cannot be
read. See ``docs/design/device-families.md``.
"""

from __future__ import annotations

from collections.abc import Iterable
from enum import StrEnum

from pylxpweb.constants import (
    DEVICE_TYPE_CODE_GRIDBOSS,
    DEVICE_TYPE_CODE_SNA_PRO_EU,
    DEVICE_TYPE_GRIDBOSS,
    DEVICE_TYPE_INVERTER,
)
from pylxpweb.constants.registers import (
    MIDBOX_BIT_FIELD_LAYOUT,
    get_param_to_register_mapping,
)

__all__ = [
    "GRIDBOSS_OWN_HOLDING_REGISTERS",
    "DeviceKind",
    "check_parameters_fit",
    "device_kind_from_api_type",
    "device_kind_from_type_code",
]


class DeviceKind(StrEnum):
    """What a device is, as far as it was read."""

    INVERTER = "inverter"
    GRIDBOSS = "gridboss"
    UNKNOWN = "unknown"


# Holding registers with a setting of their own on a GridBOSS
# (docs/registers/FAMILIES.md). Inverter names do not apply to them.
GRIDBOSS_OWN_HOLDING_REGISTERS: frozenset[int] = frozenset(
    {20, *range(224, 243), *range(244, 255), *range(256, 262), 264, *range(268, 281)}
)


def device_kind_from_type_code(device_type_code: int) -> DeviceKind:
    """Return the kind for a value of holding register 19.

    A code that is not in the tables is UNKNOWN, because it could be a new
    GridBOSS. So is 0, which some inverters report.
    """
    # Imported here: the devices package imports this one through the transports.
    from pylxpweb.devices.inverters._features import DEVICE_TYPE_CODE_TO_FAMILY

    if device_type_code == DEVICE_TYPE_CODE_GRIDBOSS:
        return DeviceKind.GRIDBOSS
    if device_type_code in DEVICE_TYPE_CODE_TO_FAMILY:
        return DeviceKind.INVERTER
    if device_type_code == DEVICE_TYPE_CODE_SNA_PRO_EU:  # an inverter without a family
        return DeviceKind.INVERTER
    return DeviceKind.UNKNOWN


def device_kind_from_api_type(device_type: int | None) -> DeviceKind:
    """Return the kind for the ``deviceType`` of a portal reply."""
    if device_type == DEVICE_TYPE_GRIDBOSS:
        return DeviceKind.GRIDBOSS
    if device_type == DEVICE_TYPE_INVERTER:
        return DeviceKind.INVERTER
    return DeviceKind.UNKNOWN


def check_parameters_fit(kind: DeviceKind, names: Iterable[str]) -> None:
    """Refuse parameter names that belong only to the other kind of device.

    On an inverter, these are the smart port modes of a GridBOSS. On a GridBOSS,
    these are the inverter names at :data:`GRIDBOSS_OWN_HOLDING_REGISTERS`:
    writing one would change a different setting. The portal shows some of them
    for a GridBOSS too, because it decodes the same bits with inverter names.

    Every other name passes. On a GridBOSS that does not mean that it works: what
    an inverter name does at the other addresses is not known. An UNKNOWN kind
    passes as well, because smart port modes can be written before the device type
    was read, and some inverters report 0.

    Raises:
        ValueError: If a name belongs only to the other kind.
    """
    if kind is DeviceKind.INVERTER:
        this, other = "an inverter", "a GridBOSS"
        wrong = [name for name in names if name in MIDBOX_BIT_FIELD_LAYOUT]
    elif kind is DeviceKind.GRIDBOSS:
        this, other = "a GridBOSS", "an inverter"
        registers = get_param_to_register_mapping()
        wrong = [name for name in names if registers.get(name) in GRIDBOSS_OWN_HOLDING_REGISTERS]
    else:
        return
    if wrong:
        raise ValueError(
            f"Refusing to write {', '.join(sorted(wrong))}: this belongs to {other}, "
            f"and the device is {this}. Nothing was sent."
        )
