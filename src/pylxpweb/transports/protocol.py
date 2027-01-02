"""Transport protocol definition.

This module defines the InverterTransport protocol that all transport
implementations must follow. Using Protocol allows for structural subtyping
(duck typing) while still providing type safety.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import re
import weakref
from collections.abc import AsyncIterator, Callable, Coroutine
from typing import TYPE_CHECKING, Any, Protocol, Self, cast, runtime_checkable

from pylxpweb.device_kind import (
    GRIDBOSS_OWN_HOLDING_REGISTERS,
    DeviceKind,
    check_parameters_fit,
    combine_device_kinds,
)

from .observation import RegisterObservation, RegisterObserver, _RegisterCapture

if TYPE_CHECKING:
    from .capabilities import TransportCapabilities
    from .data import BatteryBankData, InverterEnergyData, InverterRuntimeData

_LOGGER = logging.getLogger(__name__)

# Response budget (seconds) for the cheap link-down probe (``check_link``).
# A deaf endpoint — TCP accepts but never answers — must be detectable in a
# bounded couple of seconds, never the transport's full read timeout chain,
# because devices probe from inside every coordinator refresh while the link
# is down (eg4_web_monitor#587).
LINK_PROBE_TIMEOUT_SECONDS = 2.0

# FUNC_<register>_BIT<n> keys name bit positions whose function has never been
# hardware-verified. They exist so reads decode the whole register honestly
# rather than mislabelling unknown bits — writing one would flip an unknown
# device setting, which is the failure mode of eg4_web_monitor #476.
_PLACEHOLDER_PARAM_RE = re.compile(r"FUNC_\d+_BIT\d+")


@runtime_checkable
class RegisterObserverControl(Protocol):
    """Optional capability for synchronous runtime observer replacement."""

    def set_register_observer(self, observer: RegisterObserver | None) -> None:
        """Replace or detach the synchronous, non-blocking observer callback."""
        ...


class _ReentrantAsyncLock:
    """Task-reentrant asyncio lock for serialising multi-step transport operations.

    Unlike a plain ``asyncio.Lock``, this lock can be re-acquired by the *same*
    asyncio task without deadlocking.  This is necessary because high-level
    operations like ``write_named_parameters`` hold the lock for their entire
    read-modify-write sequence, but then call ``read_parameters`` /
    ``write_parameters`` internally — which also try to acquire the same lock.

    Concurrency model:
        - One operation at a time per transport instance.
        - A second task that needs the lock suspends at ``await __aenter__``
          until the current holder releases (``__aexit__``).
        - The same task can re-enter the lock without blocking (depth counter).

    This is safe in asyncio because context switches only happen at ``await``
    points.  The check-and-set of ``_owner`` / ``_depth`` is always atomic
    within a single event-loop turn.
    """

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._owner: asyncio.Task[object] | None = None
        self._depth: int = 0

    def held_by_current_task(self) -> bool:
        """Whether the running task already holds this lock (re-entry would not wait)."""
        return self._owner is not None and self._owner is asyncio.current_task()

    async def __aenter__(self) -> _ReentrantAsyncLock:
        task = asyncio.current_task()
        if self._owner is task:
            self._depth += 1
            return self
        await self._lock.acquire()
        self._owner = task
        self._depth = 1
        return self

    async def __aexit__(self, *_: object) -> None:
        self._depth -= 1
        if self._depth == 0:
            self._owner = None
            self._lock.release()


@runtime_checkable
class InverterTransport(Protocol):
    """Protocol defining the interface for inverter communication.

    All transport implementations (HTTP, Modbus) must implement this interface.
    This enables the same device code to work with any transport type.

    The protocol is runtime-checkable, allowing isinstance() checks:
        if isinstance(transport, InverterTransport):
            await transport.read_runtime()
    """

    @property
    def serial(self) -> str:
        """Get the inverter serial number.

        Returns:
            10-digit serial number string
        """
        ...

    @property
    def is_connected(self) -> bool:
        """Check if transport is currently connected.

        Returns:
            True if connected and ready for operations
        """
        ...

    @property
    def capabilities(self) -> TransportCapabilities:
        """Get transport capabilities.

        Returns:
            Capabilities indicating what operations are supported
        """
        ...

    async def connect(self) -> None:
        """Establish connection to the device.

        For HTTP: Validates credentials and establishes session
        For Modbus: Opens TCP connection to the adapter

        Raises:
            TransportConnectionError: If connection fails
        """
        ...

    async def disconnect(self) -> None:
        """Close the connection.

        Should be called when done with the transport.
        Safe to call multiple times.
        """
        ...

    async def read_runtime(self) -> InverterRuntimeData:
        """Read real-time operating data from inverter.

        Returns:
            Runtime data with all values properly scaled

        Raises:
            TransportReadError: If read operation fails
            TransportConnectionError: If not connected
        """
        ...

    async def read_energy(self) -> InverterEnergyData:
        """Read energy statistics from inverter.

        Returns:
            Energy data with all values in kWh

        Raises:
            TransportReadError: If read operation fails
            TransportConnectionError: If not connected
        """
        ...

    async def read_battery(self) -> BatteryBankData | None:
        """Read battery bank information.

        Returns:
            Battery bank data if batteries present, None otherwise

        Raises:
            TransportReadError: If read operation fails
            TransportConnectionError: If not connected
        """
        ...

    async def read_parameters(
        self,
        start_address: int,
        count: int,
    ) -> dict[int, int]:
        """Read configuration parameters (hold registers).

        Args:
            start_address: Starting register address
            count: Number of registers to read (max 127 for HTTP, 40 for Modbus)

        Returns:
            Dict mapping register address to raw integer value

        Raises:
            TransportReadError: If read operation fails
            TransportConnectionError: If not connected
        """
        ...

    async def write_parameters(
        self,
        parameters: dict[int, int],
    ) -> bool:
        """Write configuration parameters (hold registers).

        Args:
            parameters: Dict mapping register address to value to write

        Returns:
            True if write succeeded

        Raises:
            TransportWriteError: If write operation fails
            TransportConnectionError: If not connected
        """
        ...

    async def read_named_parameters(
        self,
        start_address: int,
        count: int,
    ) -> dict[str, Any]:
        """Read configuration parameters as named key-value pairs.

        Args:
            start_address: Starting register address
            count: Number of registers to read

        Returns:
            Dict mapping parameter name to value

        Raises:
            TransportReadError: If read operation fails
            TransportConnectionError: If not connected
        """
        ...

    async def write_named_parameters(
        self,
        parameters: dict[str, Any],
    ) -> bool:
        """Write configuration parameters using named keys.

        Args:
            parameters: Dict mapping parameter name to value

        Returns:
            True if write succeeded

        Raises:
            TransportWriteError: If write operation fails
            TransportConnectionError: If not connected
        """
        ...


@runtime_checkable
class TerminalTransport(Protocol):
    """Optional capability for terminal transport shutdown.

    Terminal shutdown must drain or interrupt in-flight work and make the
    capability unusable. Its implementation must be cancellation-safe and
    complete within the implementation's documented finite upper bound. Device
    detach and replacement invoke it while holding the per-device lifecycle lock,
    wait for completion, and may defer caller cancellation. Exceeding the bound
    therefore blocks subsequent lifecycle operations on that device.
    """

    async def async_shutdown(self) -> None:
        """Terminally close within the implementation's documented finite bound."""
        ...


@runtime_checkable
class ExclusiveTransport(Protocol):
    """Optional capability: hold the transport's operation lock across calls.

    Kept separate from ``InverterTransport`` on purpose. That protocol is
    ``runtime_checkable`` and gates device attachment, so widening it would
    make existing third-party transports fail the check. Code that needs an
    atomic read-check-write sequence (``pylxpweb.clock``) checks for this
    capability instead. ``BaseTransport`` and the built-in local transports
    implement it.
    """

    def exclusive(self) -> contextlib.AbstractAsyncContextManager[None]:
        """Return a task-reentrant exclusive section (see ``BaseTransport.exclusive``)."""
        ...


@runtime_checkable
class TerminalInverterTransport(InverterTransport, TerminalTransport, Protocol):
    """Public caller-owned inverter capability with terminal shutdown.

    ``async_shutdown()`` is the ownership boundary: it must remain safe under
    cancellation, make the capability permanently unusable, and finish within
    the implementation's documented finite upper bound. Pylxpweb invokes it while
    holding the device lifecycle lock, so exceeding that bound blocks later
    attachment, replacement, and detachment on the same device.
    """


class BaseTransport:
    """Base class providing common transport functionality.

    Transport implementations can inherit from this class to get
    common utilities while implementing the InverterTransport protocol.

    Supports async context manager for automatic connection management:
        async with transport:
            data = await transport.read_runtime()
    """

    def __init__(
        self,
        serial: str,
        *,
        register_observer: RegisterObserver | None = None,
    ) -> None:
        """Initialize base transport.

        Args:
            serial: Inverter serial number
            register_observer: Optional callback for immutable terminal raw-register
                segments from successful public reads.
        """
        self._serial = serial
        self._connected = False
        self._device_kind = DeviceKind.UNKNOWN
        self._device_kind_contradicted = False  # the last clear reading did
        self._same_device: BaseTransport | None = None  # set by HybridTransport
        self._op_lock = _ReentrantAsyncLock()
        self._register_observer = register_observer
        self._register_observer_generation = 0
        # Captures inherit list and are unhashable, so WeakSet cannot track them.
        self._register_observer_captures: weakref.WeakValueDictionary[int, _RegisterCapture] = (
            weakref.WeakValueDictionary()
        )
        self._register_observation_error_count = 0

    @property
    def serial(self) -> str:
        """Get the inverter serial number."""
        return self._serial

    @property
    def device_kind(self) -> DeviceKind:
        """Inverter or GridBOSS, as read from the device.

        UNKNOWN until the device type was read, and for type codes the library
        does not know. Also UNKNOWN after a reading that contradicts the one
        before it, until the next clear one, and while the two transports of a
        :class:`HybridTransport` contradict each other.
        """
        other = self._same_device
        if other is None:
            return self._device_kind
        if self._device_kind_contradicted or other._device_kind_contradicted:
            # Not the same as "never read": the other side may be the wrong one.
            return DeviceKind.UNKNOWN
        return combine_device_kinds(self._device_kind, other._device_kind)

    def _note_device_kind(self, kind: DeviceKind) -> None:
        """Take in one reading. A single wrong one must not flip a known kind."""
        self._device_kind = combine_device_kinds(self._device_kind, kind)
        if kind is not DeviceKind.UNKNOWN:
            self._device_kind_contradicted = self._device_kind is DeviceKind.UNKNOWN

    @property
    def is_connected(self) -> bool:
        """Check if transport is connected."""
        return self._connected

    @contextlib.asynccontextmanager
    async def exclusive(self) -> AsyncIterator[None]:
        """Hold the transport's operation lock across several calls.

        The lock is task-reentrant. On transports whose public reads and
        writes serialise on it (Modbus TCP, serial, dongle), the holder's own
        calls inside the block run normally while other tasks wait. Use it to
        keep a read-check-write sequence atomic (for example the clock reads
        in ``pylxpweb.clock``). Keep the block short and never sleep inside
        it.
        """
        async with self._op_lock:
            yield

    @property
    def register_observation_error_count(self) -> int:
        """Return the monotonic count of suppressed register-observer errors."""
        return self._register_observation_error_count

    def set_register_observer(self, observer: RegisterObserver | None) -> None:
        """Synchronously replace or detach the non-blocking register observer.

        The callback must complete synchronously and must not return awaitable
        work. Passing ``None`` detaches observation without reconnecting or
        otherwise changing transport operation.
        """
        if observer is self._register_observer:
            return
        for capture in tuple(self._register_observer_captures.values()):
            capture.revoke()
        self._register_observer_captures.clear()
        self._register_observer = observer
        self._register_observer_generation += 1

    def _new_register_capture(self) -> _RegisterCapture:
        """Create and track an enabled capture for synchronous revocation."""
        capture = _RegisterCapture()
        self._register_observer_captures[id(capture)] = capture
        return capture

    async def _notify_register_observer(
        self,
        observations: tuple[RegisterObservation, ...],
    ) -> None:
        """Notify the observer without affecting transport behavior."""
        if self._register_observer is None or not observations:
            return
        generation = self._register_observer_generation

        async def invoke_observer() -> None:
            observer = self._register_observer
            if observer is None or generation != self._register_observer_generation:
                return
            runtime_observer = cast(Callable[[tuple[RegisterObservation, ...]], object], observer)
            result = runtime_observer(observations)
            if result is None:
                return
            if inspect.iscoroutine(result):
                result.close()
            elif isinstance(result, asyncio.Future):
                if result.done():
                    with contextlib.suppress(asyncio.CancelledError):
                        result.exception()
            elif isinstance(result, Coroutine) or (
                inspect.isawaitable(result) and inspect.isgenerator(result)
            ):
                result.close()
            raise TypeError("register observer must return None")

        try:
            await asyncio.create_task(invoke_observer())
        except asyncio.CancelledError:
            polling_task = asyncio.current_task()
            if polling_task is not None and polling_task.cancelling():
                raise
            self._register_observation_error_count += 1
        except Exception:
            self._register_observation_error_count += 1

    async def __aenter__(self) -> Self:
        """Enter async context manager, connecting the transport.

        Returns:
            Self after connecting
        """
        await self.connect()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: object,
    ) -> None:
        """Exit async context manager, disconnecting the transport."""
        await self.disconnect()

    async def connect(self) -> None:
        """Establish connection. Must be implemented by subclasses."""
        raise NotImplementedError

    async def disconnect(self) -> None:
        """Close connection. Must be implemented by subclasses."""
        raise NotImplementedError

    async def read_parameters(
        self,
        start_address: int,
        count: int,
    ) -> dict[int, int]:
        """Read configuration parameters. Must be implemented by subclasses."""
        raise NotImplementedError

    async def write_parameters(
        self,
        parameters: dict[int, int],
    ) -> bool:
        """Write configuration parameters. Must be implemented by subclasses."""
        raise NotImplementedError

    def _ensure_connected(self) -> None:
        """Ensure transport is connected.

        Raises:
            TransportConnectionError: If not connected
        """
        if not self._connected:
            from .exceptions import TransportConnectionError

            raise TransportConnectionError(
                f"Transport not connected for inverter {self._serial}. Call connect() first."
            )

    # -------------------------------------------------------------------------
    # Named Parameter Methods (Transport-Agnostic)
    # -------------------------------------------------------------------------
    # These methods provide a consistent API for reading/writing parameters
    # by name, regardless of whether using HTTP, Modbus, or Hybrid transport.
    # The library handles all register-to-parameter mapping internally.

    def _get_inverter_family(self) -> str | None:
        """Get the inverter family for this transport.

        Subclasses that support family-specific parameter mapping (Modbus, Dongle)
        should set self._inverter_family in their __init__.

        Returns:
            Inverter family string (e.g., "PV_SERIES", "SNA") or None if not set.
        """
        family = getattr(self, "_inverter_family", None)
        if family is None:
            return None
        # Handle both InverterFamily enum and string values
        if hasattr(family, "value"):
            return str(family.value)
        return str(family)

    def _is_bit_field_register(self, param_keys: list[str]) -> bool:
        """Check if parameter keys represent a bit field register.

        Bit field registers contain multiple boolean parameters packed into
        a single 16-bit value, where each bit represents a separate parameter.
        These are identified by FUNC_* and BIT_* prefixes.

        Args:
            param_keys: List of parameter key names for a register

        Returns:
            True if this is a bit field register
        """
        return len(param_keys) > 1 and all(k.startswith(("FUNC_", "BIT_")) for k in param_keys)

    def _get_device_type(self) -> str | None:
        """Get the device type for this transport.

        Returns:
            ``"MIDBOX"`` for a device that is known to be a GridBOSS, else ``None``.
        """
        if self.device_kind is DeviceKind.GRIDBOSS:
            return "MIDBOX"
        return getattr(self, "_device_type", None)

    def _resolve_register_mappings(
        self,
        param_names: list[str] | None = None,
    ) -> tuple[dict[int, list[str]], dict[str, int]]:
        """Resolve register-to-param and param-to-register mappings.

        Checks whether any param names require MIDBOX-specific mappings and
        merges them with the standard inverter mapping as needed.

        Args:
            param_names: Optional list of parameter names to resolve.
                If any are MIDBOX multi-bit fields, the MIDBOX mapping is included.

        Returns:
            Tuple of (register_to_params, param_to_register) dicts.
        """
        from pylxpweb.constants.registers import (
            MIDBOX_BIT_FIELD_LAYOUT,
            get_param_to_register_mapping,
            get_register_to_param_mapping,
        )

        family = self._get_inverter_family()
        device_type = self._get_device_type()

        # A GridBOSS has its own settings in some registers. The portal gives the
        # others the same names as on an inverter.
        if device_type == "MIDBOX":
            own = GRIDBOSS_OWN_HOLDING_REGISTERS
            shared_reg = get_register_to_param_mapping(family)
            shared_param = get_param_to_register_mapping(family)
            midbox_reg = get_register_to_param_mapping(family, device_type="MIDBOX")
            midbox_param = get_param_to_register_mapping(family, device_type="MIDBOX")
            return (
                {reg: keys for reg, keys in shared_reg.items() if reg not in own} | midbox_reg,
                {key: reg for key, reg in shared_param.items() if reg not in own} | midbox_param,
            )

        # Check if any requested names belong to the MIDBOX-only mapping.
        needs_midbox = param_names and any(p in MIDBOX_BIT_FIELD_LAYOUT for p in param_names)

        reg_to_params = get_register_to_param_mapping(family)
        param_to_reg = get_param_to_register_mapping(family)

        if needs_midbox:
            # Merge MIDBOX mappings for the requested params
            midbox_reg = get_register_to_param_mapping(family, device_type="MIDBOX")
            midbox_param = get_param_to_register_mapping(family, device_type="MIDBOX")
            reg_to_params = {**reg_to_params, **midbox_reg}
            param_to_reg = {**param_to_reg, **midbox_param}

        return reg_to_params, param_to_reg

    def decode_raw_parameters(self, raw_params: dict[int, int]) -> dict[str, Any]:
        """Decode raw holding-register values into named parameter keys."""
        from pylxpweb.constants.registers import (
            BIT_FIELD_LAYOUT,
            LOCAL_PARAM_SCALE_DIV10,
            format_deci_as_cloud_string,
        )

        register_mapping, _ = self._resolve_register_mappings()
        result: dict[str, Any] = {}

        for addr, value in raw_params.items():
            param_keys = register_mapping.get(addr)
            if not param_keys:
                result[str(addr)] = value
                continue

            if self._is_bit_field_register(param_keys):
                for bit_index, param_key in enumerate(param_keys):
                    explicit_layout = BIT_FIELD_LAYOUT.get(param_key)
                    if explicit_layout is not None:
                        offset, width = explicit_layout
                        field_mask = (1 << width) - 1
                        field_value = (value >> offset) & field_mask
                        result[param_key] = field_value if width > 1 else bool(field_value)
                    else:
                        result[param_key] = bool((value >> bit_index) & 1)
            elif len(param_keys) == 1:
                result[param_keys[0]] = value
            else:
                for param_key in param_keys:
                    result[param_key] = value

        # Deci-unit value registers (peak-shaving power/voltage) surface their
        # raw local value scaled to the cloud's engineering string, so a
        # LOCAL/HYBRID named read matches the cloud (reg 206 raw 120 -> "12" kW,
        # reg 208 raw 520 -> "52" V) and feeds float()-based consumers unchanged.
        for scaled_key in LOCAL_PARAM_SCALE_DIV10 & result.keys():
            result[scaled_key] = format_deci_as_cloud_string(int(result[scaled_key]))

        return result

    async def read_named_parameters(
        self,
        start_address: int,
        count: int,
    ) -> dict[str, Any]:
        """Read configuration parameters and return as named key-value pairs."""
        raw_params = await self.read_parameters(start_address, count)
        return self.decode_raw_parameters(raw_params)

    async def read_parameters_batch(
        self,
        ranges: list[tuple[int, int]],
        *,
        max_gap: int = 0,
        max_block_size: int = 40,
        respect_block_boundary: bool = True,
    ) -> tuple[dict[int, int], list[tuple[int, int]]]:
        """Read multiple holding-register spans in coalesced FC03 blocks.

        Automatically falls back to individual member spans if a coalesced
        block read fails, returning ``(raw_registers, failed_spans)``.
        """
        from pylxpweb.transports._batch import coalesce_holding_ranges

        blocks = coalesce_holding_ranges(
            ranges,
            max_block_size=max_block_size,
            max_gap=max_gap,
            respect_block_boundary=respect_block_boundary,
        )
        raw: dict[int, int] = {}
        failed: list[tuple[int, int]] = []
        for block in blocks:
            try:
                raw.update(await self.read_parameters(block.start, block.count))
            except Exception:  # noqa: BLE001
                if not block.coalesced:
                    failed.append((block.start, block.count))
                    continue
                for member_start, member_count in block.members:
                    try:
                        raw.update(await self.read_parameters(member_start, member_count))
                    except Exception:  # noqa: BLE001
                        failed.append((member_start, member_count))
        return raw, failed

    async def read_named_parameters_batch(
        self,
        ranges: list[tuple[int, int]],
        *,
        max_gap: int = 0,
        max_block_size: int = 40,
        respect_block_boundary: bool = True,
    ) -> tuple[dict[str, Any], list[tuple[int, int]]]:
        """Coalesce holding reads across ``ranges`` and decode into named params."""
        raw, failed = await self.read_parameters_batch(
            ranges,
            max_gap=max_gap,
            max_block_size=max_block_size,
            respect_block_boundary=respect_block_boundary,
        )
        return self.decode_raw_parameters(raw), failed

    async def write_named_parameters(
        self,
        parameters: dict[str, Any],
    ) -> bool:
        """Write configuration parameters using named keys.

        This method provides transport-agnostic parameter access. The library
        handles mapping parameter names to register addresses and combining
        bit fields into register values, using the appropriate mapping for
        the inverter family.

        Multi-bit fields (e.g., register-120 selectors and GridBOSS smart port
        modes) are handled with proper masking instead of single-bit set/clear.

        Args:
            parameters: Dict mapping parameter name to value. For standard bit
                fields (FUNC_*, BIT_*), values should be boolean. For multi-bit
                fields (BIT_MIDBOX_SP_MODE_*), values should be integers.
                For other parameters, values should be integers.

        Returns:
            True if write succeeded

        Raises:
            TransportWriteError: If write operation fails
            TransportConnectionError: If not connected
            ValueError: If parameter name is not recognized.
            WrongDeviceKindError: A ``ValueError``, if a name belongs only to the
                other kind of device (inverter or GridBOSS) and the kind of this
                one is known. Do not try it on another route. Raw writes by
                address (``write_parameters``) and direct calls to
                ``client.api.control`` are not checked.

        Example:
            # Write a simple parameter
            await transport.write_named_parameters({"HOLD_AC_CHARGE_POWER_CMD": 50})

            # Write bit field parameters (will read-modify-write register 21)
            await transport.write_named_parameters({
                "FUNC_EPS_EN": True,
                "FUNC_AC_CHARGE": False,
            })

            # Write a multi-bit field (GridBOSS smart port mode)
            await transport.write_named_parameters({
                "BIT_MIDBOX_SP_MODE_1": 2,  # AC Couple
            })
        """
        from pylxpweb.constants.registers import (
            BIT_FIELD_LAYOUT,
            DISPUTED_WRITE_BLOCKED_PARAMS,
            LOCAL_PARAM_SCALE_DIV10,
        )

        from .exceptions import TransportReadError

        check_parameters_fit(self.device_kind, parameters)

        register_to_params, param_to_register = self._resolve_register_mappings(
            param_names=list(parameters.keys()),
        )

        registers_to_write: dict[int, int] = {}
        bit_field_registers: dict[int, dict[str, Any]] = {}

        for param_name, value in parameters.items():
            if param_name not in param_to_register:
                raise ValueError(f"Unknown parameter name: {param_name}")

            if _PLACEHOLDER_PARAM_RE.fullmatch(param_name):
                raise ValueError(
                    f"Refusing to write placeholder parameter '{param_name}': this bit's "
                    "function is not hardware-verified, and writing it would alter an "
                    "unknown device setting. Placeholders are decode-only."
                )

            if param_name in DISPUTED_WRITE_BLOCKED_PARAMS:
                raise ValueError(
                    f"Refusing to write '{param_name}': two credible sources disagree "
                    "about which bit it occupies, and no toggle test has separated "
                    "them. A write to the wrong bit is ACKed by the firmware and "
                    "silently changes a different setting. Reads are unaffected."
                )

            register_addr = param_to_register[param_name]
            param_keys = register_to_params.get(register_addr, [])

            if self._is_bit_field_register(param_keys):
                if register_addr not in bit_field_registers:
                    bit_field_registers[register_addr] = {}
                bit_field_registers[register_addr][param_name] = value
            elif param_name in LOCAL_PARAM_SCALE_DIV10:
                # Inverse of the read scaling: the caller passes cloud
                # engineering units (kW / V), the register holds deci-units.
                registers_to_write[register_addr] = round(float(value) * 10)
            else:
                registers_to_write[register_addr] = int(value)

        # Handle bit field registers with read-modify-write
        for register_addr, bit_updates in bit_field_registers.items():
            current_values = await self.read_parameters(register_addr, 1)
            if register_addr not in current_values:
                # 0 would clear every other setting in this register.
                raise TransportReadError(
                    f"Register {register_addr} was missing from the answer, so its other "
                    "bits are unknown. Nothing was written to it."
                )
            current_value = current_values[register_addr]
            param_keys = register_to_params.get(register_addr, [])

            new_value = current_value
            for param_name, value in bit_updates.items():
                if param_name not in param_keys:
                    raise ValueError(
                        f"Bit field '{param_name}' not in register {register_addr} mapping"
                    )
                explicit_layout = BIT_FIELD_LAYOUT.get(param_name)
                if explicit_layout is not None:
                    # Explicit field: mask out the old value, then OR in the
                    # requested value at its documented (possibly sparse)
                    # offset.  Width-one fields retain boolean semantics.
                    offset, width = explicit_layout
                    field_mask = (1 << width) - 1
                    int_value = int(value) if width > 1 else int(bool(value))
                    if width > 1 and (int_value < 0 or int_value > field_mask):
                        raise ValueError(
                            f"Value {int_value} out of range for {param_name} (0-{field_mask})"
                        )
                    new_value = (new_value & ~(field_mask << offset)) | (
                        (int_value & field_mask) << offset
                    )
                else:
                    # Standard 1-bit field
                    bit_index = param_keys.index(param_name)
                    if bool(value):
                        new_value |= 1 << bit_index
                    else:
                        new_value &= ~(1 << bit_index)

            registers_to_write[register_addr] = new_value

        if registers_to_write:
            return await self.write_parameters(registers_to_write)

        return True
