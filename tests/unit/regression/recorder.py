"""Turns one capture into ``section -> {key: value}`` text."""

from __future__ import annotations

import contextlib
import inspect
import re
import warnings
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from dataclasses import fields, is_dataclass
from datetime import datetime
from enum import Enum
from typing import Any

from pylxpweb.client import LuxpowerClient
from pylxpweb.constants.registers import (
    LOCAL_PARAM_SCALE_DIV10,
    MIDBOX_BIT_FIELD_LAYOUT,
    get_param_to_register_mapping,
    get_register_to_param_mapping,
)
from pylxpweb.devices.base import BaseDevice
from pylxpweb.devices.inverters.base import BaseInverter
from pylxpweb.devices.inverters.generic import GenericInverter
from pylxpweb.devices.inverters.hybrid import HybridInverter
from pylxpweb.devices.mid_device import MIDDevice
from pylxpweb.endpoints.control import ControlEndpoints
from pylxpweb.models import BatteryControlMode, OperatingMode
from pylxpweb.registers import (
    BATTERY_REGISTERS,
    GRIDBOSS_REGISTERS,
    INVERTER_INPUT_REGISTERS,
    holding_registers_for_model,
    registers_for_model,
)
from pylxpweb.transports import _field_mappings as field_maps
from pylxpweb.transports.capabilities import MODBUS_CAPABILITIES
from pylxpweb.transports.dongle import DongleTransport
from pylxpweb.transports.http import HTTPTransport
from pylxpweb.transports.hybrid import HybridTransport
from pylxpweb.transports.modbus import ModbusTransport
from pylxpweb.transports.protocol import BaseTransport

from .captures import Capture
from .fakes import CloudPortal, DongleServer, ModbusTcpServer, RegisterDevice

Section = dict[str, str]
SAME = "same as modbus"

# Arguments used for every control method, by parameter name. A control method
# with a parameter missing here fails the baseline, so new ones cannot be
# forgotten. Lists are tried one by one.
ARGUMENTS: dict[str, list[Any]] = {
    **dict.fromkeys(("enable", "enabled", "standby", "voltage_mode", "off_grid"), [True, False]),
    **dict.fromkeys(("current_amps", "amperes"), [57]),
    **dict.fromkeys(("soc_percent", "percent", "start_soc", "on_grid_limit", "soc_limit"), [23]),
    **dict.fromkeys(("end_soc", "off_grid_limit"), [87]),
    **dict.fromkeys(("volts", "voltage", "start_voltage"), [51, 52.3]),
    "end_voltage": [56],
    "power_kw": [6, 4.5],
    "kilowatts": [3.5],
    "power_100w": [45],
    "power_percent": [44],
    "watts": [150],
    "charge_type": [0, 1, 2],
    "period": [0, 1, 2],
    "port": [1, 2, 3, 4],
    "start_hour": [5],
    "start_minute": [15],
    "end_hour": [21],
    "end_minute": [45],
    "minute": [33],
    "minutes": [12],
}
VOLTAGE_METHODS = {"set_ac_charge_voltage_limits": {"start_voltage": [46], "end_voltage": [55]}}

# Not controls: lifecycle, clock and firmware updates (listed in the README), and
# reads and writes by address or name, which register_access_section covers.
SKIPPED = {
    "refresh", "detect_features", "attach_local_transport", "detach_local_transport",
    "read_clock", "read_parameters", "write_parameters", "write_transport_bit",
    "write_transport_register", "read_transport_register", "control_function",
    "control_bit_param", "write_parameter", "write_time_parameter",
    "check_firmware_updates", "get_firmware_update_progress", "start_firmware_update",
    "check_update_eligibility", "run_firmware_update_to_completion",
    "read_device_parameters_ranges",
}  # fmt: skip

# Wall-clock values or live objects, not decoded data.
SKIPPED_PROPERTIES = {
    "last_refresh", "needs_refresh", "energy_provenance", "parameter_freshness", "features",
    "transport_runtime", "transport_energy", "transport_battery", "battery_bank", "batteries",
    "local_transport", "transport",
}  # fmt: skip


def text(value: Any) -> str:
    """Stable, readable form of a value."""
    if isinstance(value, Enum):
        return str(value.value)
    if isinstance(value, float):
        return f"{value:.10g}" if value != int(value) else f"{value:.1f}"
    if isinstance(value, dict):
        return "{" + ", ".join(f"{key}: {text(item)}" for key, item in value.items()) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(map(text, value)) + "]"
    if hasattr(value, "model_dump"):
        return text(value.model_dump())
    if isinstance(value, (set, frozenset)):
        return "{" + ", ".join(sorted(map(text, value))) + "}"
    if is_dataclass(value) and not isinstance(value, type):
        pairs = [(item.name, getattr(value, item.name)) for item in fields(value)]
        # When something was read is not part of the baseline.
        shown = ", ".join(f"{k}={text(v)}" for k, v in pairs if not isinstance(v, datetime))
        return f"{type(value).__name__}({shown})"
    return repr(value) if isinstance(value, str) else str(value)


def _error(error: BaseException) -> str:
    message = " ".join(str(error).split())
    return f"refused, {type(error).__name__}: {message[:90]}"


# ---------------------------------------------------------------- connections


def modbus_transport(capture: Capture, port: int) -> ModbusTransport:
    transport = ModbusTransport(host="127.0.0.1", port=port, serial=capture.serial, timeout=60)
    transport._inter_register_delay = 0
    return transport


def dongle_transport(capture: Capture, port: int) -> DongleTransport:
    transport = DongleTransport(
        host="127.0.0.1", port=port, dongle_serial="DONGLE0001", inverter_serial=capture.serial,
        use_ssl=False, write_step_delay=0, timeout=60,
    )  # fmt: skip
    transport._inter_register_delay = 0

    async def nothing_buffered() -> None:
        """The fake never sends unasked, so skip both waits for stray bytes."""

    transport._discard_initial_data = nothing_buffered  # type: ignore[method-assign]
    transport._drain_buffer = nothing_buffered  # type: ignore[method-assign]
    return transport


@contextlib.asynccontextmanager
async def cloud_client(portal: CloudPortal) -> AsyncIterator[LuxpowerClient]:
    client = LuxpowerClient("user", "password", base_url=portal.url)
    client._account_level = "owner"  # skips a plant lookup that is not under test
    try:
        yield client
    finally:
        await client.close()


async def local_device(transport: BaseTransport, capture: Capture) -> BaseDevice:
    if capture.is_gridboss:
        return await MIDDevice.from_transport(transport)  # type: ignore[arg-type]
    return await BaseInverter.from_modbus_transport(transport)  # type: ignore[arg-type]


def cloud_device(client: LuxpowerClient | None, capture: Capture) -> BaseDevice:
    kind = MIDDevice if capture.is_gridboss else GenericInverter
    return kind(client=client, serial_number=capture.serial, model=capture.id)  # type: ignore[arg-type]


async def refresh(device: BaseDevice) -> None:
    if isinstance(device, BaseInverter):
        await device.refresh(force=True, include_parameters=True)
        await device.detect_features(force=True)
    else:
        await device.refresh()


# --------------------------------------------------------------- decoded values


def _definitions(capture: Capture) -> dict[str, Any]:
    """Dataclass field name -> register definition."""
    if capture.is_gridboss:
        pairs = [(field_maps.GRIDBOSS_FIELD, GRIDBOSS_REGISTERS)]
    else:
        pairs = [
            (field_maps.ENERGY_FIELD, INVERTER_INPUT_REGISTERS),
            (field_maps.RUNTIME_FIELD, INVERTER_INPUT_REGISTERS),
        ]
    found = {}
    for mapping, registers in pairs:
        for register in registers:
            name = mapping.get(register.canonical_name)
            if name:
                found[name] = register
    return found


def _describe(register: Any, capture: Capture) -> str:
    """Where a value came from: address, raw word, scale, unit."""
    words = capture.input
    raw = words[register.address]
    if register.bit_width == 32:
        raw |= words[register.address + 1] << 16
    parts = [f"I{register.address}", f"raw {raw}"]
    if int(register.scale) != 1:
        parts.append(f"/{int(register.scale)}")
    if register.unit:
        parts.append(register.unit)
    if register.address not in capture.recorded("input"):
        parts.append("synthetic")
    return ", ".join(parts)


def dataclass_values(prefix: str, data: Any, capture: Capture) -> Section:
    """All fields, public or not; timestamps and provenance left out."""
    definitions = _definitions(capture)
    out: Section = {}
    for item in fields(data):
        value = getattr(data, item.name)
        if isinstance(value, datetime) or "provenance" in item.name:
            continue
        if isinstance(value, list) and value and is_dataclass(value[0]):
            for index, child in enumerate(value):
                out |= dataclass_values(f"{prefix}.{item.name}[{index}]", child, capture)
            continue
        origin = definitions.get(item.name) if "[" not in prefix else None
        suffix = f"  ({_describe(origin, capture)})" if origin and value is not None else ""
        out[f"{prefix}.{item.name}"] = text(value) + suffix
    return out


def property_values(prefix: str, device: Any) -> Section:
    out: Section = {}
    for name, member in inspect.getmembers(type(device)):
        if name.startswith("_") or name in SKIPPED_PROPERTIES or not isinstance(member, property):
            continue
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            try:
                value = getattr(device, name)
            except Exception as error:
                out[f"{prefix}.{name}"] = _error(error)
                continue
        out[f"{prefix}.{name}"] = text(value)
    return out


async def values(transport: BaseTransport | None, device: BaseDevice, capture: Capture) -> Section:
    """Decoded data, then every public property of the device and its batteries."""
    out: Section = {}
    if transport is not None and capture.is_gridboss:
        out |= dataclass_values("midbox", await transport.read_midbox_runtime(), capture)  # type: ignore[attr-defined]
    elif transport is not None:
        parts = await transport.read_all_input_data()  # type: ignore[attr-defined]
        for name, data in zip(("runtime", "energy", "battery"), parts, strict=True):
            out |= dataclass_values(name, data, capture)
        out["runtime.is_corrupt()"] = text(parts[0].is_corrupt())
    out |= property_values("device", device)
    bank = getattr(device, "battery_bank", None)
    if bank is not None:
        out |= property_values("bank", bank)
        for index, battery in enumerate(bank.batteries):
            out |= property_values(f"battery[{index}]", battery)
    parameters = getattr(device, "parameters", None)
    if parameters is not None:
        # The values themselves are in "named reads" (local) or in the portal
        # dump (cloud), so only say whether the device passes them on untouched.
        if transport is not None:
            expected = await transport.read_named_parameters(0, 125)  # type: ignore[attr-defined]
            expected |= await transport.read_named_parameters(125, 125)  # type: ignore[attr-defined]
        else:
            expected = capture.cloud_parameters(0, 254) | capture.cloud_parameters(240, 127)
        changed = sorted(
            k for k in expected.keys() | parameters if expected.get(k) != parameters.get(k)
        )
        out["device.parameters"] = (
            f"{len(parameters)} names, changed by the device: {changed or 'none'}"
        )
    return out


def identity(device: BaseDevice) -> Section:
    out = {"class": type(device).__name__, "model": text(device.model)}
    features = getattr(device, "_features", None)
    if features is not None:
        out |= {item.name: text(getattr(features, item.name)) for item in fields(features)}
        out["model_info"] = text(
            {
                item.name: getattr(features.model_info, item.name)
                for item in fields(features.model_info)
            }
        )
    return out


def register_set(capture: Capture, family: str) -> Section:
    def spans(addresses: Iterable[int]) -> str:
        ordered = sorted(set(addresses))
        groups: list[list[int]] = []
        for address in ordered:
            if groups and address == groups[-1][-1] + 1:
                groups[-1].append(address)
            else:
                groups.append([address])
        joined = " ".join(f"{g[0]}-{g[-1]}" if len(g) > 1 else str(g[0]) for g in groups)
        return f"{len(ordered)} addresses: {joined}" if ordered else "none"

    if capture.is_gridboss:
        return {"input": spans(r.address for r in GRIDBOSS_REGISTERS)}
    return {
        "input": spans(r.address for r in registers_for_model(family)),
        "holding": spans(r.address for r in holding_registers_for_model(family)),
        "battery offsets": spans(r.offset for r in BATTERY_REGISTERS),
    }


# --------------------------------------------------------------------- controls


def controls(owner: type) -> dict[str, Callable[..., Awaitable[Any]]]:
    """Public coroutine methods that read or change a setting."""
    return {
        name: member
        for name, member in inspect.getmembers(owner, inspect.iscoroutinefunction)
        if not name.startswith(("_", "from_")) and name not in SKIPPED
    }


def calls(name: str, method: Callable[..., Any]) -> list[dict[str, Any]]:
    """Argument sets for one method: the first of each list, plus one change at a time."""
    chosen: dict[str, list[Any]] = {}
    for parameter in inspect.signature(method).parameters.values():
        if parameter.name in ("self", "inverter_sn", "midbox_sn", "client_type"):
            continue
        if parameter.name == "validate_battery_limits":
            continue
        if parameter.name == "mode":
            chosen["mode"] = _modes(name)
        else:
            chosen[parameter.name] = VOLTAGE_METHODS.get(name, ARGUMENTS)[parameter.name]
    base = {key: options[0] for key, options in chosen.items()}
    more = [base | {key: value} for key, options in chosen.items() for value in options[1:]]
    return [base, *more]


def _modes(name: str) -> list[Any]:
    if name == "set_operating_mode":
        return list(OperatingMode)
    if name == "set_smart_port_mode":
        return [0, 1, 2]
    return list(BatteryControlMode)


def call_name(name: str, arguments: dict[str, Any]) -> str:
    return f"{name}({', '.join(f'{key}={text(value)}' for key, value in arguments.items())})"


async def outcome(call: Awaitable[Any]) -> str:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        try:
            return text(await call)
        except Exception as error:
            return _error(error)


def _requests(log: list[tuple[str, str]], *, reads_as_bytes: bool = False) -> str:
    """Writes with their exact bytes; reads by address unless asked otherwise."""
    return " | ".join(
        what if what.startswith("read") and not reads_as_bytes else f"{what} [{raw}]"
        for what, raw in log
    )


async def control_section(
    owners: dict[str, Any], take_log: Callable[[], list[tuple[str, str]]], reset: Callable[[], None]
) -> Section:
    """Run every control and record requests and result."""
    out: Section = {}
    for prefix, owner in owners.items():
        for name, method in controls(type(owner)).items():
            if prefix == "HybridInverter" and name not in vars(HybridInverter):
                continue
            for arguments in calls(name, method):
                reset()
                take_log()
                extra = {}
                if isinstance(owner, ControlEndpoints):
                    first = next(iter(list(inspect.signature(method).parameters)[1:]))
                    extra = {first: "SERIAL0000"}
                result = await outcome(getattr(owner, name)(**extra, **arguments))
                sent = _requests(take_log())
                out[f"{prefix}.{call_name(name, arguments)}"] = (
                    f"{sent or 'nothing sent'} -> {result}"
                )
    reset()  # the reads recorded next must see the words of the device
    return out


async def register_access_section(
    owners: dict[str, Any],
    take_log: Callable[[], list[tuple[str, str]]],
    reset: Callable[[], None],
    refuse: Callable[[], None],
) -> Section:
    """Reads and writes by address or name, also when the device refuses the write."""
    on_device: list[tuple[str, tuple[Any, ...]]] = [
        ("read_transport_register", (66,)),
        ("read_parameters", (66, 2)),
        ("write_parameters", ({66: 50},)),
        ("write_parameters", ({66: 50, 67: 90},)),
        ("write_parameters", ({21: 512},)),
        ("write_transport_register", (66, 50)),
        ("write_transport_bit", (21, 7, True)),
        ("write_transport_bit", (110, 8, False)),
        ("write_transport_bit", (67, 0, True)),
        ("enable_ac_charge_mode", ()),
    ]
    on_client: list[tuple[str, tuple[Any, ...]]] = [
        ("read_parameters", (66, 2)),
        ("read_device_parameters_ranges", ()),
        ("write_parameter", ("HOLD_AC_CHARGE_SOC_LIMIT", "90")),
        ("write_parameters", ({66: 50},)),
        ("write_parameters", ({21: 512},)),
        ("write_time_parameter", ("HOLD_AC_CHARGE_START_TIME", 5, 15)),
        ("control_function", ("FUNC_EPS_EN", True)),
        ("control_bit_param", ("BIT_MIDBOX_SP_MODE_1", 2)),
    ]
    out: Section = {}
    for prefix, owner in owners.items():
        client = isinstance(owner, ControlEndpoints)
        for refused in (False, True):
            for name, arguments in on_client if client else on_device:
                if refused and name.startswith("read"):
                    continue
                reset()
                take_log()
                if refused:
                    refuse()
                serial = ("SERIAL0000",) if client else ()
                result = await outcome(getattr(owner, name)(*serial, *arguments))
                state = "device refuses: " if refused else ""
                shown = ", ".join(map(text, arguments))
                out[f"{state}{prefix}.{name}({shown})"] = (
                    f"{_requests(take_log()) or 'nothing sent'} -> {result}"
                )
    reset()
    return out


async def named_write_section(
    transport: BaseTransport,
    take_log: Callable[[], list[tuple[str, str]]],
    reset: Callable[[], None],
) -> Section:
    """Write every known parameter name once: which are accepted, and as what frame."""
    by_register, by_name = transport._resolve_register_mappings()
    # A transport that knows its device is a GridBOSS leaves out inverter names.
    # Smart port names belong to a GridBOSS, the rest to an inverter. Both are
    # tried on both kinds, so that a refusal is in the snapshot.
    inverter_names = get_register_to_param_mapping()
    by_name = get_param_to_register_mapping() | by_name
    smart_port, smart_port_names = transport._resolve_register_mappings(["BIT_MIDBOX_SP_MODE_1"])
    out: Section = {}
    for name in sorted(by_name, key=lambda key: (by_name[key], key)):
        together = by_register.get(by_name[name], [])
        if name not in together:
            together = inverter_names.get(by_name[name], [])
        is_bit = transport._is_bit_field_register(together)
        tried: tuple[Any, ...] = (True, False) if is_bit else (7,)
        if name in LOCAL_PARAM_SCALE_DIV10:
            tried += (4.67,)  # sent in tenths, so rounding shows
        for value in tried:
            reset()
            take_log()
            result = await outcome(transport.write_named_parameters({name: value}))
            out[f"H{by_name[name]} {name}={value}"] = (
                f"{_requests(take_log()) or 'nothing sent'} -> {result}"
            )
    for name in sorted(MIDBOX_BIT_FIELD_LAYOUT):
        reset()
        take_log()
        result = await outcome(transport.write_named_parameters({name: 2}))
        register = f"H{smart_port_names[name]}" if name in smart_port_names else "unmapped"
        out[f"GridBOSS name {register} {name}=2"] = (
            f"{_requests(take_log()) or 'nothing sent'} -> {result}"
        )
    assert by_register.keys() <= smart_port.keys()
    return out


async def named_read_section(transport: BaseTransport) -> Section:
    """Names returned for the words the parameter refresh reads."""
    out: Section = {}
    for start in (0, 125):
        out |= {
            name: text(value)
            for name, value in (await transport.read_named_parameters(start, 125)).items()
        }
    return out


# ----------------------------------------------------------------------- limits


class MemoryTransport(BaseTransport):
    """Accepts every write. Used only to find which values the library refuses."""

    capabilities = MODBUS_CAPABILITIES

    def __init__(self, capture: Capture) -> None:
        super().__init__(capture.serial)
        self._connected = True
        self._words = capture.holding
        self.inverter_family: Any = None

    async def read_parameters(self, start_address: int, count: int) -> dict[int, int]:
        return {start_address + i: self._words.get(start_address + i, 0) for i in range(count)}

    async def write_parameters(self, parameters: dict[int, int]) -> bool:
        return all(0 <= word <= 0xFFFF for word in parameters.values())


class MemoryClient(LuxpowerClient):
    """A portal without a network that says yes to everything."""

    def __init__(self, capture: Capture) -> None:
        super().__init__("user", "password")
        self._portal = CloudPortal(capture)

    async def _ensure_authenticated(self) -> None:
        return

    async def _request(self, method: str, endpoint: str, **options: Any) -> dict[str, Any]:
        form = {key: str(value) for key, value in (options.get("data") or {}).items()}
        return self._portal.reply(endpoint.removeprefix("/WManage"), form)


PROBES = (
    -1, 0, 1, 2, 5, 7, 12, 20, 24, 25, 30, 40, 48, 50, 53, 56, 59, 60, 64, 70, 80, 90, 95, 100,
    101, 110, 130, 145, 150, 200, 240, 250, 255, 256, 300, 500, 1000, 5000, 10000, 25500, 40000,
    65535, 65536,
)  # fmt: skip


async def limit_section(owners: dict[str, Any]) -> Section:
    """Exact accepted ranges of every numeric argument, found by bisection."""
    out: Section = {}
    for prefix, owner in owners.items():
        for name, method in controls(type(owner)).items():
            if prefix == "HybridInverter" and name not in vars(HybridInverter):
                continue
            base = calls(name, method)[0]
            for key, usual in base.items():
                if isinstance(usual, (bool, Enum)) or not name.startswith("set_"):
                    continue
                decimal = "float" in str(inspect.signature(method).parameters[key].annotation)
                out[f"{prefix}.{name}.{key}"] = await _accepted_range(
                    owner, name, base, key, decimal
                )
    return out


async def _accepted_range(
    owner: Any, name: str, base: dict[str, Any], key: str, decimal: bool
) -> str:
    extra = {}
    if isinstance(owner, ControlEndpoints):
        extra = {list(inspect.signature(getattr(owner, name)).parameters)[0]: "SERIAL0000"}

    async def accepted(value: float) -> bool:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            try:
                result = await getattr(owner, name)(**extra, **base | {key: value})
            except Exception:
                return False
        return bool(getattr(result, "success", result))

    # Work in steps (tenths for decimals) so the edges are exact.
    unit = 10 if decimal else 1

    async def step(position: int) -> bool:
        return await accepted(position / unit if decimal else position)

    ranges: list[list[int]] = []
    previous: tuple[int, bool] | None = None
    for probe in PROBES:
        position, ok = probe * unit, await step(probe * unit)
        if previous is not None and previous[1] != ok:
            low, high = previous[0], position
            while high - low > 1:
                middle = (low + high) // 2
                low, high = (middle, high) if await step(middle) == previous[1] else (low, middle)
            if ok:
                ranges.append([high, high])
            else:
                ranges[-1][1] = low
        elif ok and previous is None:
            ranges.append([position, position])
        if ok:
            ranges[-1][1] = position
        previous = (position, ok)
    shown = ", ".join(f"{low / unit:g} to {high / unit:g}" for low, high in ranges) or "none"
    if decimal and ranges:
        middle = (ranges[0][0] + ranges[0][1]) // 2 // unit
        finest = [step for step in (0.5, 0.1, 0.05, 0.01) if await accepted(middle + step)]
        shown += f", finest step {min(finest, default=1)}"
    return shown


# ------------------------------------------------------------------ whole device


def _against(reference: Section, other: Section) -> Section:
    """Only what differs from the Modbus path, with a count so a gap shows."""
    different = {key: value for key, value in other.items() if reference.get(key) != value}
    missing = {key: "missing on this path" for key in reference if key not in other}
    equal = len(other) - len(different)
    return {SAME: f"{equal} of {len(reference)} values", **different, **missing}


def _without_bytes(section: Section) -> Section:
    """Writes as addresses and words, so paths with other framing can be compared."""
    return {key: re.sub(r" \[[0-9a-f]+\]", "", value) for key, value in section.items()}


async def record_modbus(capture: Capture) -> dict[str, Section]:
    memory = RegisterDevice(capture)
    async with ModbusTcpServer(memory) as server:
        transport = modbus_transport(capture, server.port)
        device = await local_device(transport, capture)
        connect = _requests(memory.log.take(), reads_as_bytes=True)
        created = identity(device)
        await refresh(device)
        poll = _requests(memory.log.take(), reads_as_bytes=True)
        family = created.get("model_family", "UNKNOWN")
        sections = {
            "identity/modbus": created,
            "register set": register_set(capture, family),
            "requests/modbus": {"connect": connect, "refresh with parameters": poll},
            "values/modbus": await values(transport, device, capture),
        }
        sections["writes/modbus"] = await control_section(
            local_owners(device, transport), memory.log.take, memory.reset
        )
        if not capture.is_gridboss:
            sections["register access/modbus"] = await register_access_section(
                {"inverter": device},
                memory.log.take,
                memory.reset,
                lambda: setattr(memory, "refuse_writes", True),
            )
        sections["named reads/modbus"] = await named_read_section(transport)
        sections["named writes/modbus"] = await named_write_section(
            transport, memory.log.take, memory.reset
        )
        await transport.disconnect()
    return sections


def local_owners(device: BaseDevice, transport: BaseTransport) -> dict[str, Any]:
    """The objects whose control methods are tried on a local connection."""
    if isinstance(device, MIDDevice):
        return {"gridboss": device}
    return {"inverter": device, "HybridInverter": hybrid_twin(device, transport)}


def hybrid_twin(device: BaseDevice, transport: BaseTransport | None) -> HybridInverter:
    """The HybridInverter class on the same connection, for the setters only it has."""
    twin = HybridInverter(
        client=device._client, serial_number=device.serial_number, model=device.model,
        transport=transport,  # type: ignore[arg-type]
    )  # fmt: skip
    twin._features = device._features  # type: ignore[attr-defined]
    twin._features_detected = True
    return twin


async def record_dongle(capture: Capture, modbus: dict[str, Section]) -> dict[str, Section]:
    memory = RegisterDevice(capture)
    async with DongleServer(memory) as server:
        transport = dongle_transport(capture, server.port)
        device = await local_device(transport, capture)
        connect = _requests(memory.log.take(), reads_as_bytes=True)
        created = identity(device)
        await refresh(device)
        poll = _requests(memory.log.take(), reads_as_bytes=True)
        sections = {
            "identity/dongle": _against(modbus["identity/modbus"], created),
            "requests/dongle": {"connect": connect, "refresh with parameters": poll},
            "values/dongle": _against(
                modbus["values/modbus"], await values(transport, device, capture)
            ),
        }
        sections["writes/dongle"] = await control_section(
            local_owners(device, transport), memory.log.take, memory.reset
        )
        sections["named reads/dongle"] = _against(
            modbus["named reads/modbus"], await named_read_section(transport)
        )
        named = await named_write_section(transport, memory.log.take, memory.reset)
        sections["named writes/dongle"] = _against(
            _without_bytes(modbus["named writes/modbus"]), _without_bytes(named)
        )
        await transport.disconnect()
    return sections


async def record_cloud(capture: Capture) -> dict[str, Section]:
    portal = CloudPortal(capture)
    async with portal, cloud_client(portal) as client:
        await client.login()
        login = _requests(portal.log.take(), reads_as_bytes=True)
        device = cloud_device(client, capture)
        await refresh(device)
        poll = " | ".join(sorted(f"{what} [{body}]" for what, body in portal.log.take()))
        sections = {
            "identity/cloud": identity(device),
            "requests/cloud": {"login": login, "refresh with parameters": poll},
            "values/cloud": await values(None, device, capture),
        }
        owners: dict[str, Any] = {"client.api.control": client.api.control}
        if capture.is_gridboss:
            owners["gridboss"] = device
        else:
            owners |= {"inverter": device, "HybridInverter": hybrid_twin(device, None)}
        sections["writes/cloud"] = await control_section(
            owners, portal.log.take, client.clear_cache
        )
        del owners["gridboss" if capture.is_gridboss else "HybridInverter"]

        def accept() -> None:
            portal.refuse_writes = False
            client.clear_cache()

        sections["register access/cloud"] = await register_access_section(
            owners, portal.log.take, accept, lambda: setattr(portal, "refuse_writes", True)
        )
    return sections


async def record_hybrid(capture: Capture, modbus: dict[str, Section]) -> dict[str, Section]:
    """A cloud device with a local link attached, and HybridTransport up and down."""
    memory, portal = RegisterDevice(capture), CloudPortal(capture)

    def take() -> list[tuple[str, str]]:
        return memory.log.take() + portal.log.take()

    def reset() -> None:
        memory.reset()
        client.clear_cache()

    async with ModbusTcpServer(memory) as server, portal, cloud_client(portal) as client:
        await client.login()
        transport = modbus_transport(capture, server.port)
        device = cloud_device(client, capture)
        await refresh(device)
        await device.attach_local_transport(transport)
        take()
        await refresh(device)
        poll = " | ".join(what for what, _ in memory.log.take())
        cloud = " | ".join(sorted(what for what, _ in portal.log.take()))
        sections = {
            "identity/hybrid": _against(modbus["identity/modbus"], identity(device)),
            "requests/hybrid": {"local refresh": poll, "cloud refresh": cloud or "nothing sent"},
            "values/hybrid": _against(
                modbus["values/modbus"], await values(transport, device, capture)
            ),
        }
        if capture.is_gridboss:
            sections["writes/hybrid"] = await control_section({"gridboss": device}, take, reset)
        else:
            owners = {"inverter": device, "HybridInverter": hybrid_twin(device, transport)}
            sections["writes/hybrid"] = _against(
                modbus["writes/modbus"], await control_section(owners, take, reset)
            )
        await device.detach_local_transport()

        pair = HybridTransport(
            modbus_transport(capture, server.port), HTTPTransport(client, capture.serial)
        )
        await pair.connect()
        section: Section = {}
        for state in ("local link up", "local link down"):
            if state == "local link down":
                await pair.local_transport.disconnect()
                pair._mark_local_failed()
            for name, arguments in (
                ("read_battery", ()),
                ("read_named_parameters", (64, 4)),
                ("write_parameters", ({67: 90},)),
                ("write_named_parameters", ({"FUNC_AC_CHARGE": True},)),
                ("write_named_parameters", ({"HOLD_AC_CHARGE_SOC_LIMIT": 90},)),
            ):
                reset()
                take()
                result = await outcome(getattr(pair, name)(*arguments))
                section[f"{state}: {name}{text(arguments)}"] = (
                    f"{_requests(take()) or 'nothing sent'} -> {result}"
                )
        sections["HybridTransport"] = section
        await pair.disconnect()
    return sections


async def record_limits(capture: Capture) -> dict[str, Section]:
    client = MemoryClient(capture)
    cloud = cloud_device(client, capture)
    owners: dict[str, Any] = {"client.api.control": client.api.control}
    if capture.is_gridboss:
        return {"limits/cloud": await limit_section(owners | {"gridboss": cloud})}
    await refresh(cloud)
    owners |= {"inverter": cloud, "HybridInverter": hybrid_twin(cloud, None)}
    limits = {"limits/cloud": await limit_section(owners)}
    transport = MemoryTransport(capture)
    local = await local_device(transport, capture)
    limits["limits/local"] = await limit_section(
        {"inverter": local, "HybridInverter": hybrid_twin(local, transport)}
    )
    return limits
