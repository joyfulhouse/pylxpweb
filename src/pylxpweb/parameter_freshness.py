"""Per-setting freshness and provenance for the inverter parameter cache.

``BaseInverter.parameters`` is one flat ``{name: value}`` dict filled by two
very different readers:

- the LOCAL transport (Modbus/dongle) names each holding register through
  :data:`~pylxpweb.constants.registers.REGISTER_TO_PARAM_KEYS` and returns raw
  register values (ints, decoded bit fields as bools);
- the CLOUD named-parameter read returns the portal's names and formats
  (scaled engineering strings, separated hour/minute schedule fields).

A HYBRID inverter switches between them (cloud fallback while the local link
is down, eg4_web_monitor#724), and the sticky carry-forward of a partial read
(eg4_web_monitor#282) merges a fresh read over the last-known dict. The dict
alone therefore cannot say which value was just read, from which source, or
which spellings describe the same setting: a stale local alias can sit beside
fresh cloud fields for the same register, and some local names are also cloud
names for a DIFFERENT register (AC Charge registers 68-71).

This module records that evidence without changing ``parameters``:

- every installed read gets a monotonic ``generation``
  (:class:`ParameterReadResult`): its source, completeness, the registers its
  successful ranges covered and the keys it returned;
- every key in ``parameters`` carries a :class:`ParameterKeyObservation`: the
  source and generation of the read that last returned it, and the holding
  register its value belongs to in that source's naming;
- a register refreshed by a newer read SUPERSEDES every older key for that
  register, in either representation, so aliases of one setting are retired
  together (:meth:`ParameterFreshness.is_current`).

Register resolution is per source (:func:`parameter_register`): local names
come from the transport's register map; cloud names from the schedule tables
and an explicit spelling table, then from the shared register map, which the
checked-in cloud register probes (``docs/inverters/*.json``) agree with
outside the AC Charge collision. A key whose register cannot be resolved
inside the range that returned it keeps that range's register span instead,
and is only superseded once a newer read has refreshed the whole span.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import cache
from types import MappingProxyType
from typing import Literal

ParameterSource = Literal["local", "cloud"]
"""Which reader produced a parameter value: ``"local"`` raw register reads or
``"cloud"`` named-parameter reads (portal names and formats)."""

# Cloud spellings that differ from the local register map and are not
# schedule fields (those are derived from SCHEDULE_CONFIGS). Each entry is
# backed by a cloud register probe in docs/inverters/.
CLOUD_PARAM_REGISTERS: Mapping[str, int] = MappingProxyType(
    {
        # Start-discharge P_import threshold: local name
        # HOLD_PTOUSER_START_DISCHARGE (REGISTER_TO_PARAM_KEYS[116]); the
        # portal names it HOLD_P_TO_USER_START_DISCHG (GridBoss probes, block
        # 114-116; eg4_web_monitor#272).
        "HOLD_P_TO_USER_START_DISCHG": 116,
    }
)


@cache
def _schedule_cloud_registers() -> Mapping[str, int]:
    """Cloud schedule hour/minute field name -> packed holding register."""
    from pylxpweb.constants.registers import SCHEDULE_CONFIGS

    names: dict[str, int] = {}
    for config in SCHEDULE_CONFIGS.values():
        for period, suffix in enumerate(config.period_suffixes):
            for offset, boundary in ((0, "START"), (1, "END")):
                register = config.base_register + period * 2 + offset
                if config.read_lsp_base is not None:
                    lsp = config.read_lsp_base + period * 4 + offset * 2
                    names[f"LSP_HOLD_DIS_CHG_POWER_TIME_{lsp}"] = register
                    names[f"LSP_HOLD_DIS_CHG_POWER_TIME_{lsp + 1}"] = register
                else:
                    names[f"{config.cloud_prefix}_{boundary}_HOUR{suffix}"] = register
                    names[f"{config.cloud_prefix}_{boundary}_MINUTE{suffix}"] = register
    return MappingProxyType(names)


@cache
def _cloud_named_registers() -> frozenset[int]:
    """Registers the cloud names with its own spelling (not the register map's)."""
    return frozenset(_schedule_cloud_registers().values()) | frozenset(
        CLOUD_PARAM_REGISTERS.values()
    )


@cache
def _local_param_registers() -> Mapping[str, int]:
    from pylxpweb.constants.registers import get_param_to_register_mapping

    return MappingProxyType(get_param_to_register_mapping())


def parameter_register(key: str, source: ParameterSource) -> int | None:
    """Holding register a parameter key's value belongs to, per source naming.

    The same name can mean different registers per source: pylxpweb's local
    name for register 68 (AC Charge window-1 start, packed) is
    ``HOLD_AC_CHARGE_START_HOUR_1``, which the cloud uses for the window-2
    start HOUR (register 70).

    Args:
        key: Parameter name as it appears in ``BaseInverter.parameters``.
        source: The reader that produced the value.

    Returns:
        The holding register address, or None when the name is unknown for
        that source (the caller should then rely on the read range).
    """
    if source == "local":
        register = _local_param_registers().get(key)
        if register is not None:
            return register
        # Unmapped registers surface under their plain address string.
        return int(key) if key.isdigit() else None
    register = _schedule_cloud_registers().get(key)
    if register is not None:
        return register
    register = CLOUD_PARAM_REGISTERS.get(key)
    if register is not None:
        return register
    # Outside the cloud's own spellings the portal uses the register map's
    # names (checked against every docs/inverters probe by the test suite).
    register = _local_param_registers().get(key)
    if register is None or register in _cloud_named_registers():
        return None
    return register


def parameter_keys_for_register(register: int, source: ParameterSource) -> frozenset[str]:
    """Every known key naming ``register`` in ``source``'s naming.

    For schedule registers the cloud returns separate hour and minute fields,
    so one register has two cloud keys.

    Args:
        register: Holding register address.
        source: The reader whose naming to use.

    Returns:
        The known names (possibly empty). Local names include the plain
        address string used for unmapped registers.
    """
    if source == "local":
        names = {key for key, reg in _local_param_registers().items() if reg == register}
        names.add(str(register))
        return frozenset(names)
    names = {key for key, reg in _schedule_cloud_registers().items() if reg == register}
    names.update(key for key, reg in CLOUD_PARAM_REGISTERS.items() if reg == register)
    names.update(
        key
        for key, reg in _local_param_registers().items()
        if reg == register and parameter_register(key, "cloud") == register
    )
    return frozenset(names)


@dataclass(frozen=True)
class ParameterKeyObservation:
    """Where one key's current value in ``parameters`` came from.

    Attributes:
        source: The reader that last returned this key.
        generation: :attr:`ParameterReadResult.generation` of that read.
        register: Holding register the value belongs to in that source's
            naming, or None when unresolved.
        span: Inclusive register range the value is known to lie in: just
            ``(register, register)`` when resolved, else the read range.
    """

    source: ParameterSource
    generation: int
    register: int | None
    span: tuple[int, int]


@dataclass(frozen=True)
class ParameterReadResult:
    """One parameter read that installed values into ``parameters``.

    Attributes:
        generation: Monotonic per-inverter read generation (starts at 1).
        source: Which reader ran.
        complete: Every register range succeeded (``parameters`` was
            replaced). False means a #282 carry-forward merged this read over
            last-known values.
        acquired_at: When the library installed the result (UTC). Cloud
            values can be older device state than this.
        registers: Registers covered by the read's SUCCESSFUL ranges. A
            register in here was refreshed even if no key for it came back.
        keys: Keys this read returned (fresh in this generation).
        failed_ranges: Failed ranges as ``"start-end"`` strings.
        write_during_read: A device write was acknowledged while the read was
            in flight, so its values may predate that write.
    """

    generation: int
    source: ParameterSource
    complete: bool
    acquired_at: datetime
    registers: frozenset[int]
    keys: frozenset[str]
    failed_ranges: tuple[str, ...] = ()
    write_during_read: bool = False


@dataclass(frozen=True)
class ParameterFreshness:
    """Immutable freshness snapshot describing one ``parameters`` dict.

    Obtain it from ``BaseInverter.parameter_freshness``; it describes exactly
    the dict currently in ``BaseInverter.parameters`` (the inverter returns
    None when the dict was replaced or mutated outside the library).

    Attributes:
        last_read: The read that installed the described dict.
    """

    last_read: ParameterReadResult
    _described: frozenset[str] = field(repr=False)
    _values: Mapping[str, object] = field(repr=False)
    _keys: Mapping[str, ParameterKeyObservation] = field(repr=False)
    _register_generations: Mapping[int, int] = field(repr=False)
    _register_sources: Mapping[int, ParameterSource] = field(repr=False)

    @property
    def generation(self) -> int:
        """Generation of the newest installed read."""
        return self.last_read.generation

    def describes(self, parameters: Mapping[str, object]) -> bool:
        """Whether ``parameters`` still holds exactly the values described.

        False once a key was added or removed or any value was changed in
        place (including a same-value change of type, e.g. ``13`` to
        ``"13"``): the snapshot only vouches for values the library read.
        """
        if parameters.keys() != self._described:
            return False
        for key, value in self._values.items():
            current = parameters[key]
            if current is not value and (type(current) is not type(value) or current != value):
                return False
        return True

    def keys(self) -> frozenset[str]:
        """Keys of the described dict (some may lack an observation)."""
        return self._described

    def observation(self, key: str) -> ParameterKeyObservation | None:
        """Provenance of ``key``'s current value, or None when unknown."""
        return self._keys.get(key)

    def register_generation(self, register: int) -> int | None:
        """Newest read generation whose successful ranges covered ``register``."""
        return self._register_generations.get(register)

    def register_source(self, register: int) -> ParameterSource | None:
        """Source of the newest read that refreshed ``register``."""
        return self._register_sources.get(register)

    def is_current(self, key: str) -> bool:
        """Whether ``key``'s value is the newest observation of its setting.

        False when a newer read refreshed the key's register (in either
        representation) without returning this key — the key is a carried,
        superseded alias — and for keys of unknown provenance. A key with an
        unresolved register is superseded only once newer reads have
        refreshed its whole span.
        """
        observation = self._keys.get(key)
        if observation is None:
            return False
        first, last = observation.span
        return any(
            self._register_generations.get(register, 0) <= observation.generation
            for register in range(first, last + 1)
        )

    def current_keys_for_register(self, register: int) -> frozenset[str]:
        """Current keys whose value belongs to ``register`` (any source)."""
        return frozenset(
            key
            for key, observation in self._keys.items()
            if observation.register == register and self.is_current(key)
        )

    def superseded_keys(self) -> frozenset[str]:
        """Keys still in ``parameters`` that a newer read superseded."""
        return frozenset(key for key in self._keys if not self.is_current(key))

    def unknown_keys(self) -> frozenset[str]:
        """Keys carried from a dict the library has no history for."""
        return self._described - self._keys.keys()

    @classmethod
    def from_read(
        cls,
        previous: ParameterFreshness | None,
        *,
        generation: int,
        source: ParameterSource,
        range_results: Iterable[tuple[int, int, Mapping[str, object]]],
        failed_ranges: Iterable[str],
        installed: Mapping[str, object],
        write_during_read: bool = False,
    ) -> ParameterFreshness:
        """Build the snapshot for a read that installed ``installed``.

        Args:
            previous: Snapshot describing the dict this read merged over, or
                None when unknown (carried keys then have no observation).
            generation: The new read generation.
            source: The reader that ran.
            range_results: ``(start, count, values)`` per SUCCESSFUL range.
            failed_ranges: Failed ranges as ``"start-end"`` strings.
            installed: The dict being installed (fresh plus any carried-forward
                values); the snapshot keeps a shallow copy to detect later
                in-place edits (:meth:`describes`).
            write_during_read: See :attr:`ParameterReadResult.write_during_read`.
        """
        failed = tuple(failed_ranges)
        fresh: dict[str, ParameterKeyObservation] = {}
        registers: set[int] = set()
        for start, count, values in range_results:
            last = start + count - 1
            registers.update(range(start, last + 1))
            for key in values:
                register = parameter_register(key, source)
                if register is not None and start <= register <= last:
                    span = (register, register)
                else:
                    register = None
                    span = (start, last)
                    earlier = fresh.get(key)
                    if earlier is not None and earlier.register is None:
                        # Returned by two overlapping ranges: it lies in both.
                        low, high = max(span[0], earlier.span[0]), min(span[1], earlier.span[1])
                        if low <= high:
                            span = (low, high)
                fresh[key] = ParameterKeyObservation(source, generation, register, span)

        described = frozenset(installed)
        keys: dict[str, ParameterKeyObservation] = {}
        for key in described:
            observation = fresh.get(key)
            if observation is None and previous is not None:
                observation = previous.observation(key)
            if observation is not None:
                keys[key] = observation

        register_generations = dict(previous._register_generations) if previous else {}
        register_sources = dict(previous._register_sources) if previous else {}
        for register in registers:
            register_generations[register] = generation
            register_sources[register] = source

        return cls(
            last_read=ParameterReadResult(
                generation=generation,
                source=source,
                complete=not failed,
                acquired_at=datetime.now(UTC),
                registers=frozenset(registers),
                keys=frozenset(fresh),
                failed_ranges=failed,
                write_during_read=write_during_read,
            ),
            _described=described,
            _values=MappingProxyType(dict(installed)),
            _keys=MappingProxyType(keys),
            _register_generations=MappingProxyType(register_generations),
            _register_sources=MappingProxyType(register_sources),
        )
