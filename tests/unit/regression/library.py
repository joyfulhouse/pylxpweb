"""Snapshot of what does not depend on a device: definitions, names, timing."""

from __future__ import annotations

import ast
import hashlib
import importlib
import inspect
import pkgutil
import re
import sys
import warnings
from dataclasses import MISSING, fields, is_dataclass
from enum import Enum
from types import ModuleType
from typing import Any

import pylxpweb
from pylxpweb.constants.registers import get_register_to_param_mapping
from pylxpweb.devices.base import BaseDevice
from pylxpweb.devices.inverters._features import (
    _DEPRECATED_FAMILY_NAMES,
    InverterFamily,
    InverterFeatures,
    get_family_features,
    get_inverter_family,
    resolve_family,
)
from pylxpweb.devices.inverters.base import BaseInverter
from pylxpweb.devices.parallel_group import ParallelGroup
from pylxpweb.endpoints.control import ControlEndpoints
from pylxpweb.registers import (
    BATTERY_REGISTERS,
    GRIDBOSS_REGISTERS,
    INVERTER_HOLDING_REGISTERS,
    INVERTER_INPUT_REGISTERS,
    SCHEDULE_REGISTERS,
)
from pylxpweb.transports import _field_mappings, _register_data
from pylxpweb.transports._modbus_client import resolve_backend
from pylxpweb.transports._register_readers import is_midbox_device
from pylxpweb.transports.battery_modbus import BatteryModbusTransport
from pylxpweb.transports.discovery import get_model_family_name, is_gridboss_device

from .captures import CAPTURES
from .recorder import Section, dongle_transport, modbus_transport, text
from .snapshot import read

# Private names eg4_web_monitor relies on (list from its cleanup session,
# 2026-12-22). They are kept like public ones until it stops using them.
PRIVATE_BUT_USED: dict[Any, tuple[str, ...]] = {
    BaseInverter: (
        "_battery_bank", "_battery_cache_time", "_cloud_fallback_available", "_energy",
        "_features", "_features_detected", "_fetch_parameters", "_last_refresh", "_model",
        "_runtime", "_transport", "_transport_runtime",
    ),
    ParallelGroup: ("_fetch_energy_data", "_has_local_energy"),
    BatteryModbusTransport: ("_detected_protocols",),
}  # fmt: skip


def _definition(register: Any) -> str:
    """Every field that differs from its default, without the description."""
    parts = []
    for item in fields(register):
        value = getattr(register, item.name)
        if item.name in ("address", "offset", "description") or value == item.default:
            continue
        if isinstance(value, frozenset):
            value = "+".join(sorted(value))
        parts.append(f"{item.name}={text(value)}")
    return " ".join(parts)


def registers() -> dict[str, Section]:
    sections: dict[str, Section] = {}
    for title, table in (
        ("inverter input", INVERTER_INPUT_REGISTERS),
        ("inverter holding", INVERTER_HOLDING_REGISTERS),
        ("gridboss input", GRIDBOSS_REGISTERS),
        ("battery input, by offset", BATTERY_REGISTERS),
        ("weekly schedule holding", SCHEDULE_REGISTERS),
    ):
        section: Section = {}
        for register in table:
            address = getattr(register, "address", None)
            address = register.offset if address is None else address
            bit = getattr(register, "bit_position", None)
            key = f"{address}{'' if bit is None else f' bit {bit}'} {register.canonical_name}"
            assert key not in section, key
            section[key] = _definition(register)
        sections[title] = section
    return sections


def parameter_names() -> dict[str, Section]:
    """Holding register -> parameter names, per family, and the cloud write form."""
    shared = get_register_to_param_mapping()
    sections = {
        "parameter names, inverter": {
            f"H{address}": " ".join(names) for address, names in sorted(shared.items())
        },
        "parameter names, GridBOSS": {
            f"H{address}": " ".join(names)
            for address, names in get_register_to_param_mapping(device_type="MIDBOX").items()
        },
        "parameter names, families that differ": {},
    }
    for family in ("EG4_OFFGRID", "EG4_HYBRID", "LXP", "UNKNOWN"):
        mapping = get_register_to_param_mapping(family)
        different = {a for a in shared.keys() | mapping if shared.get(a) != mapping.get(a)}
        sections["parameter names, families that differ"][family] = str(sorted(different))
    cloud: Section = {}
    for address in range(850):
        try:
            name, value = ControlEndpoints._resolve_named_write(address, 123)
            cloud[f"H{address}=123"] = f"{name} = {value!r}"
        except ValueError as error:
            if "not mapped" not in str(error):
                cloud[f"H{address}=123"] = "refused: " + " ".join(str(error).split())[:70]
    return sections | {"cloud write by register (others: not mapped)": cloud}


def families() -> dict[str, Section]:
    """Every way to get from a type code or a stored name to a family or a kind."""
    by_code: Section = {}
    codes = {code for code in range(65536) if get_inverter_family(code) != InverterFamily.UNKNOWN}
    codes |= {code for code in range(65536) if get_model_family_name(code) != "UNKNOWN"}
    for code in sorted(codes | {0, 1, 9999} | {capture.type_code for capture in CAPTURES}):
        by_code[f"type code {code}"] = (
            f"family {get_inverter_family(code)}, name {get_model_family_name(code)!r}, "
            f"GridBOSS {is_gridboss_device(code)}/{is_midbox_device(code)}, "
            f"features {text(InverterFeatures.from_device_type_code(code))}"
        )
    by_name: Section = {}
    for name in [*InverterFamily.__members__.values(), *_DEPRECATED_FAMILY_NAMES, "GridBOSS", ""]:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            try:
                family = resolve_family(str(name))
                shown = f"{family}, features {text(InverterFeatures.from_family(family))}"
            except ValueError as error:
                shown = f"refused, {error}"
        by_name[f"name {str(name)!r}"] = shown + (", with a warning" if caught else "")
    return {
        "families by type code (others: UNKNOWN)": by_code,
        "families by name": by_name,
        "family defaults": {str(f): text(get_family_features(f)) for f in InverterFamily},
    }


def read_plan() -> dict[str, Section]:
    capture = CAPTURES[0]
    # The recorder turns waits off on its transports, so read the defaults
    # from fresh objects.
    modbus = type(modbus_transport(capture, 1))(host="h", serial=capture.serial)
    dongle = type(dongle_transport(capture, 1))("h", "DONGLE0001", capture.serial)
    names = ("_inter_register_delay", "_timeout", "_retries", "_retry_delay", "_connection_retries")
    names += ("_write_retries", "_write_step_delay", "_verify_writes", "_max_input_block_size")
    timing = {
        f"{label}.{name}": text(getattr(transport, name))
        for label, transport in (("modbus", modbus), ("dongle", dongle))
        for name in names
        if hasattr(transport, name)
    }
    groups = {name: text(group) for name, group in _register_data.INPUT_REGISTER_GROUPS.items()}
    groups["gridboss"] = text(_register_data.MIDBOX_REGISTER_GROUPS)
    return {"transport timing": timing, "input read groups": groups}


def field_mappings() -> dict[str, Section]:
    return {
        f"field mapping {name}": {
            key: text(value) for key, value in getattr(_field_mappings, name).items()
        }
        for name in ("RUNTIME_FIELD", "ENERGY_FIELD", "BATTERY_FIELD", "GRIDBOSS_FIELD")
    }


# ----------------------------------------------------------------- public names


def _modules() -> list[ModuleType]:
    found = [pylxpweb]
    for info in pkgutil.walk_packages(pylxpweb.__path__, "pylxpweb."):
        parts = info.name.split(".")[1:]
        if parts[0] == "cli" or any(part.startswith("_") for part in parts):
            continue
        found.append(importlib.import_module(info.name))
    return found


def _only_imported(module: ModuleType) -> set[str]:
    """Names a module imports for its own use: no public names of that module.

    A package, or a module that lists the name in ``__all__``, offers it to others.
    """
    if hasattr(module, "__path__"):
        return set()
    imported = {
        alias.asname or alias.name
        for node in ast.walk(ast.parse(inspect.getsource(module)))
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    return imported - set(getattr(module, "__all__", ()))


def _signature(value: Any) -> str:
    try:
        shown = str(inspect.signature(value))
    except (TypeError, ValueError):
        return "(...)"
    return _stable(shown)


def _stable(shown: str) -> str:
    """Set order and memory addresses differ from one run to the next."""
    shown = re.sub(r" at 0x[0-9a-f]+", "", shown)
    return re.sub(
        r"frozenset\(\{([^{}]*)\}\)",
        lambda found: "frozenset({" + ", ".join(sorted(found[1].split(", "))) + "})",
        shown,
    )


def _members(owner: type) -> Section:
    out: Section = {}
    for name, value in vars(owner).items():
        if name.startswith("_") and name != "__init__":
            continue
        if isinstance(value, (classmethod, staticmethod)):
            out[name] = f"{type(value).__name__} {_signature(value.__func__)}"
        elif isinstance(value, property):
            out[name] = "property"
        elif inspect.isfunction(value):
            kind = "async " if inspect.iscoroutinefunction(value) else ""
            out[name] = f"{kind}method {_signature(value)}"
        elif isinstance(value, (int, float, str, tuple, frozenset)):
            out[name] = _constant(value)
    if is_dataclass(owner):
        for item in fields(owner):
            if not item.name.startswith("_"):
                default = "" if item.default is MISSING else f" = {text(item.default)}"
                out[item.name] = f"field {item.type}{default}"
    for name in getattr(owner, "model_fields", {}):
        out[name] = f"model field {owner.model_fields[name].annotation}"  # type: ignore[attr-defined]
    return out


def _constant(value: Any) -> str:
    shown = _stable(text(value))
    if len(shown) <= 300:
        return shown
    return f"{type(value).__name__} of {len(value)}, {_digest(shown)}, {shown[:80]}..."


def _digest(shown: str) -> str:
    """So that a change in what is not printed still shows."""
    return f"sha256 {hashlib.sha256(shown.encode()).hexdigest()[:12]}"


def public_names() -> dict[str, Section]:
    """Every public module-level name, with signature or value."""
    sections: dict[str, Section] = {}
    recorded = read(PUBLIC_NAMES)
    home: dict[int, str] = {}
    for module in _modules():
        section: Section = {}
        exported = getattr(module, "__all__", None)
        # A name that moved and is imported back can still be imported from here.
        only_imported = _only_imported(module) - recorded.get(module.__name__, {}).keys()
        for name, value in vars(module).items():
            if inspect.ismodule(value) or name in only_imported | {"annotations", "TYPE_CHECKING"}:
                continue
            if name.startswith("_") and not (exported and name in exported):
                continue
            origin = getattr(value, "__module__", None)
            if (inspect.isclass(value) or inspect.isfunction(value)) and origin != module.__name__:
                if str(origin).startswith("pylxpweb"):
                    section[name] = f"from {origin}"
                continue
            if inspect.isfunction(value):
                section[name] = f"function {_signature(value)}"
            elif inspect.isclass(value):
                section[name] = f"class({', '.join(base.__name__ for base in value.__bases__)})"
                section |= {f"{name}.{key}": item for key, item in _members(value).items()}
            elif isinstance(value, dict):
                # Print each table once; elsewhere say where it lives.
                if id(value) in home:
                    section[name] = f"same table as {home[id(value)]}"
                    continue
                home[id(value)] = f"{module.__name__}.{name}"
                section[name] = f"dict of {len(value)}"
                if all(
                    isinstance(k, (str, int, Enum))
                    and not is_dataclass(v)
                    and not isinstance(v, tuple)
                    for k, v in value.items()
                ):
                    section |= {f"{name}[{text(k)}]": _constant(v) for k, v in value.items()}
                else:
                    shown = "\n".join(sorted(f"{text(k)}: {text(v)}" for k, v in value.items()))
                    section[name] += f", {_digest(shown)}"
            elif isinstance(
                value, (int, float, str, tuple, list, set, frozenset, bytes, type(None))
            ):
                section[name] = _constant(value)
            elif origin is not None or is_dataclass(value):
                instance_type = type(value).__name__
                # Python 3.14 names the runtime union type ``Union``.
                if instance_type == "Union":
                    instance_type = "UnionType"
                section[name] = f"instance of {instance_type}"
        if exported is not None:
            section["__all__"] = " ".join(sorted(exported))
        sections[module.__name__] = section
    private: Section = {"transports._modbus_client.resolve_backend": _signature(resolve_backend)}
    base = inspect.getsource(sys.modules[BaseDevice.__module__])
    source = {
        owner: base + inspect.getsource(sys.modules[owner.__module__]) for owner in PRIVATE_BUT_USED
    }
    for owner, names in PRIVATE_BUT_USED.items():
        for name in names:
            present = hasattr(owner, name) or f"self.{name}" in source[owner]
            private[f"{owner.__name__}.{name}"] = "present" if present else "MISSING"
    sections["private names used by eg4_web_monitor"] = private
    return sections


SNAPSHOTS = {
    "library-registers": lambda: families() | registers() | parameter_names() | field_mappings(),
    "library-reads": read_plan,
}
PUBLIC_NAMES = "library-public-names"
