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

from collections.abc import Iterable, Mapping
from enum import StrEnum
from functools import cache
from typing import Any

from pylxpweb.constants import (
    DEVICE_TYPE_CODE_GRIDBOSS,
    DEVICE_TYPE_CODE_SNA_PRO_EU,
)
from pylxpweb.constants.registers import MIDBOX_BIT_FIELD_LAYOUT
from pylxpweb.exceptions import WrongDeviceKindError
from pylxpweb.parameter_freshness import parameter_keys_for_register
from pylxpweb.registers import HOLDING_BY_ADDRESS

__all__ = [
    "GRIDBOSS_OWN_HOLDING_REGISTERS",
    "DeviceKind",
    "check_parameters_fit",
    "combine_device_kinds",
    "device_kind_from_portal_parameters",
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


@cache
def _inverter_only_names() -> frozenset[str]:
    """Every inverter name the library has at the GridBOSS's own registers.

    The local and the portal spelling, and the names in the register definitions.
    """
    names: set[str] = set()
    for register in GRIDBOSS_OWN_HOLDING_REGISTERS:
        names |= parameter_keys_for_register(register, "local") - {str(register)}
        names |= parameter_keys_for_register(register, "cloud")
        names.update(entry.api_param_key for entry in HOLDING_BY_ADDRESS.get(register, ()))
    return frozenset(names)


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


def device_kind_from_portal_parameters(parameters: Mapping[str, Any]) -> DeviceKind:
    """Return the kind for the named parameters of a portal reply.

    The portal sends holding register 19 as text, such as ``"50"``. A reply for
    other registers does not have it, and gives UNKNOWN.
    """
    try:
        return device_kind_from_type_code(int(parameters["HOLD_DEVICE_TYPE_CODE"]))
    except (KeyError, TypeError, ValueError):
        return DeviceKind.UNKNOWN


def combine_device_kinds(first: DeviceKind, second: DeviceKind) -> DeviceKind:
    """Return what two readings of the same device say together.

    UNKNOWN says nothing, so the other one counts. An inverter and a GridBOSS
    contradict each other: one was misread, and it is not known which.

    Combined with the kind known so far, one misread device type gives UNKNOWN
    and the next clear one is taken. Two limits remain, each until the next clear
    reading: two equal misreads in a row are believed, and so is a misread when
    nothing was known before.
    """
    if second is DeviceKind.UNKNOWN or first is second:
        return first
    return second if first is DeviceKind.UNKNOWN else DeviceKind.UNKNOWN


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

    Only ``write_named_parameters`` of the transports calls this. Raw writes by
    address and direct calls to ``client.api.control`` are not checked.

    Raises:
        WrongDeviceKindError: If a name belongs only to the other kind. Do not
            try the same name on another route, such as the cloud.
    """
    if kind is DeviceKind.INVERTER:
        this, other = "an inverter", "a GridBOSS"
        wrong = [name for name in names if name in MIDBOX_BIT_FIELD_LAYOUT]
    elif kind is DeviceKind.GRIDBOSS:
        this, other = "a GridBOSS", "an inverter"
        wrong = [name for name in names if name in _inverter_only_names()]
    else:
        return
    if wrong:
        raise WrongDeviceKindError(
            f"Refusing to write {', '.join(sorted(wrong))}: this belongs to {other}, "
            f"and the device is {this}. Nothing was sent."
        )
