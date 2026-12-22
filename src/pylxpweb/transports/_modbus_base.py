"""Shared Modbus transport logic for TCP and Serial transports.

This module provides the BaseModbusTransport class containing Modbus-specific
register read/write logic with retry handling and adaptive inter-group delays.

Data interpretation methods (read_runtime, read_energy, etc.) are inherited
from ``RegisterDataMixin`` in ``_register_data.py``.

Wire I/O goes through the backend-neutral ``RegisterClient`` seam in
``_modbus_client.py`` (pymodbus, or Home Assistant's ``modbus-connection``),
so nothing here depends on a particular Modbus library.

Subclasses must implement:
- _connect_locked() / disconnect() — protocol-specific connection management
- capabilities property — transport capability flags

and may override _reconnect() for protocol-specific recycling and logging.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator, Awaitable
from dataclasses import replace
from typing import TYPE_CHECKING, Any, ClassVar

from ._modbus_client import (
    ModbusBackend,
    ModbusUnitLike,
    RegisterClient,
    RegisterClientError,
    RegisterExceptionResponse,
    RegisterInvalidResponse,
    RegisterLinkError,
    RegisterSingleAttemptUnsupported,
    RegisterTimeoutError,
)
from ._register_data import (
    DEFAULT_INPUT_BLOCK_SIZE,
    INPUT_REGISTER_GROUPS,
    RegisterDataMixin,
)
from .exceptions import (
    SingleAttemptWriteUnsupportedError,
    TransportConnectionError,
    TransportError,
    TransportReadError,
    TransportTimeoutError,
    TransportWriteError,
)
from .observation import RegisterObserver
from .protocol import LINK_PROBE_TIMEOUT_SECONDS, BaseTransport
from .timing import TransportTiming

if TYPE_CHECKING:
    from pylxpweb.devices.inverters._features import InverterFamily
    from pylxpweb.transports.data import (
        BatteryBankData,
        InverterEnergyData,
        InverterRuntimeData,
        MidboxRuntimeData,
    )

_LOGGER = logging.getLogger(__name__)

__all__ = ["BaseModbusTransport", "INPUT_REGISTER_GROUPS"]


def _chain(error: TransportError, cause: BaseException | None) -> TransportError:
    """Chain ``cause`` as ``raise error from cause`` would; without one, chain nothing.

    Assigning ``__cause__ = None`` would still set ``__suppress_context__`` and
    hide a caller's in-flight exception, which pre-seam errors built from a
    response object never did.
    """
    if cause is not None:
        error.__cause__ = cause
    return error


class BaseModbusTransport(RegisterDataMixin, BaseTransport):
    """Base class for Modbus-based transports (TCP and Serial).

    Provides Modbus wire-level register read/write with retry handling,
    adaptive inter-group delays, and auto-reconnect on consecutive errors.

    Data interpretation methods are inherited from ``RegisterDataMixin``.

    Subclasses must set ``self._client`` to the raw backend handle and
    ``self._unit`` to the :class:`RegisterClient` adapter over it, and
    implement ``_connect_locked()`` and ``disconnect()``.
    """

    # Error-recycle WARNING wording and logger, so a subclass keeps its own.
    _recycle_label: ClassVar[str] = "Modbus client"
    _recycle_logger: ClassVar[logging.Logger] = _LOGGER

    # Set by subclasses from their ``backend`` / ``unit`` arguments.
    _backend: ModbusBackend
    _external_unit: ModbusUnitLike | None

    def __init__(
        self,
        serial: str,
        *,
        unit_id: int = 1,
        timeout: float = 10.0,
        inverter_family: InverterFamily | None = None,
        retries: int = 2,
        retry_delay: float = 0.5,
        inter_register_delay: float = 0.05,
        pymodbus_retries: int = 3,
        max_input_block_size: int = DEFAULT_INPUT_BLOCK_SIZE,
        register_observer: RegisterObserver | None = None,
        session_max_age: float | None = None,
    ) -> None:
        """Initialize base Modbus transport.

        Args:
            serial: Inverter serial number (for identification)
            unit_id: Modbus unit/slave ID (default 1)
            timeout: Connection and operation timeout in seconds
            inverter_family: Inverter model family for correct register mapping
            retries: Application-level retries per register read (default 2)
            retry_delay: Initial delay between retries in seconds, doubles each
                attempt (default 0.5)
            inter_register_delay: Delay between register group reads in seconds
                (default 0.05)
            pymodbus_retries: Number of retries passed to pymodbus client
                (default 3)
            max_input_block_size: Maximum registers per coalesced input-register
                read, 40..125 (default 40 = no coalescing, the plain per-group
                reads).  Larger values (multiples of 40 recommended; 120 is
                field-proven on newer dongles) consolidate adjacent register
                groups into fewer reads for faster polling; hardware that
                rejects large reads automatically falls back to the plain
                grouped reads (eg4_web_monitor#254).
            register_observer: Optional callback for terminal raw-register segments.
            session_max_age: Maximum connection age in seconds, or None to
                disable proactive recycling. The base default keeps serial
                transports from reopening their ports periodically.
        """
        super().__init__(serial, register_observer=register_observer)
        self._unit_id = unit_id
        self._timeout = timeout
        self._inverter_family = inverter_family
        self._split_phase: bool = False
        self._pv_string_count: int = 3
        self._retries = retries
        self._retry_delay = retry_delay
        self._inter_register_delay = inter_register_delay
        self._pymodbus_retries = pymodbus_retries
        self._session_max_age = session_max_age
        self._init_input_coalescing(max_input_block_size)
        # Raw backend handle (pymodbus client or modbus_connection
        # connection) — lifecycle only, never used for I/O directly.
        self._client: Any = None
        # Backend-neutral I/O surface over ``_client``.
        self._unit: RegisterClient | None = None
        self._lock = asyncio.Lock()
        self._consecutive_errors: int = 0
        self._max_consecutive_errors: int = 3
        # Errors that implicate the *link* (timeouts, connection/protocol
        # failures) since the last success. Exception responses — the device
        # answered — are excluded, so a shared link is never recycled for
        # other units' sake because one unit refused a read.
        self._consecutive_link_errors: int = 0
        self._last_read_retried: bool = False
        self._op_guard_depth: int = 0
        self._shutdown_requested = False
        self._draining_units: list[RegisterClient] = []
        # Diagnostic counters only (see timing.py); nothing reads them back.
        self._timing = TransportTiming()

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def unit_id(self) -> int:
        """Get the Modbus unit/slave ID."""
        return self._unit_id

    @property
    def inverter_family(self) -> InverterFamily | None:
        """Get the inverter family for register mapping."""
        return self._inverter_family

    @inverter_family.setter
    def inverter_family(self, value: InverterFamily | None) -> None:
        """Set the inverter family for register mapping."""
        if value != self._inverter_family:
            _LOGGER.debug(
                "Updating inverter family from %s to %s for %s",
                self._inverter_family,
                value,
                self._serial,
            )
        self._inverter_family = value

    @property
    def split_phase(self) -> bool:
        """Whether this inverter uses split-phase (L1/L2) output."""
        return self._split_phase

    @split_phase.setter
    def split_phase(self, value: bool) -> None:
        """Set the split-phase flag for per-leg power fallback."""
        self._split_phase = value

    @property
    def backend(self) -> ModbusBackend:
        """The wire backend this transport dials with."""
        return self._backend

    @property
    def pv_string_count(self) -> int:
        """Number of PV (MPPT) strings the inverter model exposes (0..n)."""
        return self._pv_string_count

    @pv_string_count.setter
    def pv_string_count(self, value: int) -> None:
        """Set the PV string count (gates pv4-6 register reads/parsing)."""
        self._pv_string_count = int(value)

    # ------------------------------------------------------------------
    # Register Read/Write (with retry and error tracking)
    # ------------------------------------------------------------------

    def _require_active_unit(self) -> RegisterClient:
        """Return the active register client or raise a typed connection error."""
        if self._unit is None or self._shutdown_requested:
            raise TransportConnectionError(f"Transport not connected for {self._serial}")
        return self._unit

    def timing_snapshot(self) -> TransportTiming:
        """Return this transport's operation-lock and frame timing counters.

        Diagnostic only (see :mod:`pylxpweb.transports.timing`): a host can
        compare ``operation_wait`` (queueing behind another operation on this
        transport) with ``frame_round_trip`` (time on the wire, plus any wait
        in a shared connection's request lock) to find where a slow call
        spent its time.
        """
        return self._timing

    def reset_timing(self) -> None:
        """Zero the timing counters returned by :meth:`timing_snapshot`."""
        self._timing = TransportTiming()

    def _record_frame(self, started: float, *, failed: bool) -> None:
        elapsed = time.monotonic() - started
        timing = replace(self._timing, frame_round_trip=self._timing.frame_round_trip.add(elapsed))
        if failed:
            timing = replace(timing, frame_failure=timing.frame_failure.add(elapsed))
        self._timing = timing

    async def _request[T](self, call: Awaitable[T]) -> T:
        """Await a register request, checking the session before reading the reply.

        A refusal or register-less reply object (no backend exception as its
        cause) that lands after disconnect() or async_shutdown() reports the
        dropped session, as before the seam, rather than a read/write error.
        """
        try:
            started = time.monotonic()
            try:
                result = await call
            except Exception:
                self._record_frame(started, failed=True)
                raise
            self._record_frame(started, failed=False)
            return result
        except (RegisterExceptionResponse, RegisterInvalidResponse) as err:
            if err.__cause__ is not None or (
                self._unit is not None and not self._shutdown_requested
            ):
                raise
        # Raised outside the handler, so nothing is chained, as before the seam.
        raise TransportConnectionError(f"Transport not connected for {self._serial}")

    async def connect(self) -> None:
        """Establish the connection under the operation lock."""
        async with self._op_lock:
            await self._connect_locked()

    async def _connect_locked(self) -> None:
        """Dial while the caller owns the operation lock (subclass hook)."""
        raise NotImplementedError

    def _mark_connected(self) -> None:
        """Record a successful connect; error accounting starts afresh."""
        self._connected = True
        self._consecutive_errors = 0
        self._consecutive_link_errors = 0

    def _drop_session(self) -> None:
        """Release the adapter and forget it; closes settle in :meth:`_drain_closes`.

        Owned links close through the adapter (pymodbus synchronously,
        modbus_connection in a background task); a host-shared unit is only
        detached, never closed.
        """
        unit = self._unit
        if unit is not None:
            unit.close()
            self._draining_units.append(unit)
        self._client = None
        self._unit = None
        self._connected = False

    async def _drain_closes(self) -> None:
        """Keep adapters tracked until their link is released, even if a waiter cancels.

        Each wait is bounded (see ``aclose()``). An adapter whose link is still
        held afterwards stays tracked, so :meth:`_require_links_released`
        refuses a replacement dial until a later drain sees the release.
        """
        held: list[RegisterClient] = []
        while (unit := next((u for u in self._draining_units if u not in held), None)) is not None:
            try:
                await unit.aclose()
            except Exception:
                # A failed close is finished, not pending: forget it so later
                # disconnect()/connect() calls do not re-raise it forever. A
                # cancelled waiter (CancelledError) keeps it tracked instead.
                self._forget_drained(unit)
                raise
            if unit.released:
                self._forget_drained(unit)
            else:
                held.append(unit)

    def _require_links_released(self) -> None:
        """Refuse to dial while a previously owned link is still held."""
        if self._draining_units:
            raise TransportConnectionError(
                f"Previous Modbus link for {self._serial} is still being released; "
                "not dialing a replacement"
            )

    def _forget_drained(self, unit: RegisterClient) -> None:
        # Concurrent shutdown waiters may have completed the same close.
        if unit in self._draining_units:
            self._draining_units.remove(unit)

    @property
    def backend_shares_link(self) -> bool:
        """Whether the wire link is shared with (owned by) a host, not this transport."""
        return self._unit is not None and not self._unit.owns_link

    async def check_link(self) -> bool:
        """Cheap link-down probe: one read, bounded by a short timeout.

        Issues a single input-register read (no application retries) capped
        at LINK_PROBE_TIMEOUT_SECONDS, so probing a deaf endpoint — TCP
        session up but the gateway never answers — costs a bounded couple of
        seconds instead of the full ``(retries+1) x timeout + backoff``
        chain (eg4_web_monitor#587).  Any decoded response, including a
        Modbus exception response, proves the link is alive.

        Failed probes advance the consecutive-error counter so the standard
        ``_reconnect()`` error-recycle gate dials a fresh session after the
        usual threshold — the only way a wedged gateway session recovers.
        """
        try:
            async with self._op_guard(), self._lock:
                unit = self._require_active_unit()
                # An exception response means the device decoded and refused
                # the request, and a response without registers still came
                # back: either way the link is alive. Ordinary reads keep
                # validating the payload.
                with contextlib.suppress(RegisterExceptionResponse, RegisterInvalidResponse):
                    await asyncio.wait_for(
                        unit.read_input_registers(0, 1),
                        timeout=LINK_PROBE_TIMEOUT_SECONDS,
                    )
        except (TimeoutError, OSError, RegisterClientError, TransportError) as err:
            self._consecutive_errors += 1
            self._consecutive_link_errors += 1
            _LOGGER.debug("[%s] Link probe failed: %s", self._serial, err)
            return False
        self._consecutive_errors = 0
        self._consecutive_link_errors = 0
        return True

    async def _read_registers(
        self,
        address: int,
        count: int,
        *,
        input_registers: bool,
    ) -> list[int]:
        """Read Modbus registers with retry and error tracking.

        Args:
            address: Starting register address
            count: Number of registers to read (max 125 per Modbus FC 03/04 spec)
            input_registers: True for input registers (FC4), False for holding (FC3)

        Returns:
            List of register values

        Raises:
            TransportReadError: If read fails after all retries
            TransportTimeoutError: If operation times out
        """
        self._ensure_connected()

        reg_type = "input" if input_registers else "holding"
        last_err: Exception | None = None
        self._last_read_retried = False

        for attempt in range(self._retries + 1):
            async with self._lock:
                try:
                    unit = self._require_active_unit()
                    read_fn = (
                        unit.read_input_registers
                        if input_registers
                        else unit.read_holding_registers
                    )
                    registers = await self._request(read_fn(address, count))
                    self._require_active_unit()

                    # A backend decodes registers from the response's own
                    # byte count and may not check it against the requested
                    # count, so a device reporting fewer registers than asked
                    # returns a short list without error.  On the holding /
                    # parameter path that silently drops registers (skipping
                    # the sticky-merge that keeps last-known parameters), so
                    # reject it inside the retry loop: a transient short read
                    # recovers on retry and, once exhausted, raises rather
                    # than returning partial data.  Input reads keep their
                    # existing higher-layer short-read handling (#261).
                    if not input_registers and len(registers) < count:
                        raise TransportReadError(
                            f"Short holding read at address {address}: "
                            f"expected {count} registers, got {len(registers)}"
                        )

                    self._consecutive_errors = 0
                    self._consecutive_link_errors = 0
                    return registers

                except RegisterExceptionResponse as err:
                    # The device answered with an exception response.  Reads
                    # keep counting it (a refused read yields no data, and
                    # the historical accounting was the same), unlike writes.
                    # Seam errors chain the raw backend exception (or None
                    # for one synthesized from a response object), and the
                    # typed transport error keeps exposing that as its cause.
                    self._consecutive_errors += 1
                    last_err = _chain(TransportReadError(str(err)), err.__cause__)
                except RegisterTimeoutError as err:
                    self._consecutive_errors += 1
                    self._consecutive_link_errors += 1
                    last_err = _chain(
                        TransportTimeoutError(f"Timeout reading {reg_type} registers at {address}"),
                        err.__cause__,
                    )
                except RegisterInvalidResponse as err:
                    # A response object without registers: same message and
                    # (absent) cause as before the seam.
                    self._consecutive_errors += 1
                    self._consecutive_link_errors += 1
                    last_err = TransportReadError(str(err))
                except RegisterLinkError as err:
                    # Covers the backend's "not connected" fast-fail too, so a
                    # dropped session advances the consecutive-error gate and
                    # _reconnect() heals it once the network is back (eg4-57g).
                    self._consecutive_errors += 1
                    self._consecutive_link_errors += 1
                    last_err = _chain(
                        TransportReadError(
                            f"Failed to read {reg_type} registers at {address}: {err}"
                        ),
                        err.__cause__,
                    )
                except TimeoutError as err:
                    self._consecutive_errors += 1
                    self._consecutive_link_errors += 1
                    last_err = TransportTimeoutError(
                        f"Timeout reading {reg_type} registers at {address}"
                    )
                    last_err.__cause__ = err
                except (TransportReadError, TransportTimeoutError) as err:
                    self._consecutive_errors += 1
                    self._consecutive_link_errors += 1
                    last_err = err
                except OSError as err:
                    self._consecutive_errors += 1
                    self._consecutive_link_errors += 1
                    last_err = TransportReadError(
                        f"Failed to read {reg_type} registers at {address}: {err}"
                    )
                    last_err.__cause__ = err

            # Retry with exponential backoff (skip on last attempt)
            if attempt < self._retries:
                self._last_read_retried = True
                delay = self._retry_delay * (2**attempt)
                _LOGGER.debug(
                    "[%s] Retry %d/%d reading %s registers at %d after %.1fs",
                    self._serial,
                    attempt + 1,
                    self._retries,
                    reg_type,
                    address,
                    delay,
                )
                await asyncio.sleep(delay)

        _LOGGER.error(
            "[%s] Failed to read %s registers at %d after %d attempts: %s",
            self._serial,
            reg_type,
            address,
            self._retries + 1,
            last_err,
        )
        raise last_err  # type: ignore[misc]

    async def _read_input_registers(
        self,
        address: int,
        count: int,
    ) -> list[int]:
        """Read input registers (read-only runtime data)."""
        return await self._read_registers(address, count, input_registers=True)

    async def _read_holding_registers(
        self,
        address: int,
        count: int,
    ) -> list[int]:
        """Read holding registers (configuration parameters)."""
        return await self._read_registers(address, count, input_registers=False)

    async def _write_holding_registers(
        self,
        address: int,
        values: list[int],
        *,
        single_attempt: bool = False,
    ) -> bool:
        """Write holding registers.

        Args:
            address: Starting register address
            values: List of values to write
            single_attempt: Put exactly one frame on the wire. Without it the
                backend may resend an unanswered frame inside this call
                (pymodbus: up to ``pymodbus_retries`` more times).

        Returns:
            True if write succeeded

        Raises:
            TransportWriteError: If write fails
            TransportTimeoutError: If operation times out
        """
        self._ensure_connected()

        async with self._lock:
            try:
                unit = self._require_active_unit()
                if single_attempt:
                    await self._request(unit.write_once(address, values))
                elif len(values) == 1:
                    await self._request(unit.write_register(address, values[0]))
                else:
                    await self._request(unit.write_registers(address, values))
                self._require_active_unit()

                self._consecutive_errors = 0
                self._consecutive_link_errors = 0
                return True

            except RegisterExceptionResponse as err:
                # Functional exception response: the device answered, so
                # the link is fine — NOT a transport failure.  Propagates
                # untouched (no consecutive-error accounting).
                _LOGGER.error(
                    "[%s] Modbus error writing registers at %d: %s",
                    self._serial,
                    address,
                    err.detail if err.detail is not None else err,
                )
                failure: TransportError = TransportWriteError(str(err))
                cause = err.__cause__
            except RegisterSingleAttemptUnsupported as err:
                # Nothing was sent, so this says nothing about the link.
                raise SingleAttemptWriteUnsupportedError(
                    f"[{self._serial}] Single-attempt write not available: {err}"
                ) from err
            except RegisterTimeoutError as err:
                self._consecutive_errors += 1
                self._consecutive_link_errors += 1
                _LOGGER.error("[%s] Timeout writing registers at %d", self._serial, address)
                failure = TransportTimeoutError(
                    f"[{self._serial}] Timeout writing registers at {address}"
                )
                cause = err.__cause__
            except RegisterLinkError as err:
                # A write on a dropped session must surface through the typed
                # TransportWriteError contract the upstream write retry /
                # fallback machinery (#201) keys on, and must advance the
                # consecutive-error accounting so the _reconnect() gate fires
                # for write-only ops too (eg4-1cxn).
                self._consecutive_errors += 1
                self._consecutive_link_errors += 1
                _LOGGER.error(
                    "[%s] Failed to write registers at %d: %s", self._serial, address, err
                )
                failure = TransportWriteError(
                    f"[{self._serial}] Failed to write registers at {address}: {err}"
                )
                cause = err.__cause__
            except TimeoutError as err:
                self._consecutive_errors += 1
                self._consecutive_link_errors += 1
                _LOGGER.error("[%s] Timeout writing registers at %d", self._serial, address)
                raise TransportTimeoutError(
                    f"[{self._serial}] Timeout writing registers at {address}"
                ) from err
            except OSError as err:
                self._consecutive_errors += 1
                self._consecutive_link_errors += 1
                _LOGGER.error(
                    "[%s] Failed to write registers at %d: %s", self._serial, address, err
                )
                raise TransportWriteError(
                    f"[{self._serial}] Failed to write registers at {address}: {err}"
                ) from err

            # Raised outside the seam handler so the wrapper is never chained.
            # A refused write has no cause: raise it plainly, as before the seam.
            _chain(failure, cause)
            if cause is None:
                raise failure
            # Before the seam this was `raise ... from err` inside the backend
            # exception's own handler, so __context__ was that raw exception
            # even when the caller was already handling another. A bare
            # re-raise keeps a context set here and leaves the cause untouched.
            try:
                raise failure
            except TransportError:
                failure.__context__ = cause
                raise

    # ------------------------------------------------------------------
    # Operation guard: reconnect gate + op lock
    # ------------------------------------------------------------------

    @contextlib.asynccontextmanager
    async def exclusive(self) -> AsyncIterator[None]:
        """Hold the operation boundary (reconnect gate and op lock) across calls."""
        async with self._op_guard():
            yield

    @contextlib.asynccontextmanager
    async def _op_guard(self) -> AsyncIterator[None]:
        """Check reconnect once while holding the outermost operation boundary."""
        outermost = not self._op_lock.held_by_current_task()
        requested = time.monotonic()
        async with self._op_lock:
            acquired = time.monotonic()
            if outermost:
                self._record_operation(wait=acquired - requested)
            self._op_guard_depth += 1
            try:
                if self._op_guard_depth == 1:
                    await self._reconnect()
                yield
            finally:
                self._op_guard_depth -= 1
                if outermost:
                    self._record_operation(hold=time.monotonic() - acquired)

    def _record_operation(self, *, wait: float | None = None, hold: float | None = None) -> None:
        timing = self._timing
        if wait is not None:
            timing = replace(timing, operation_wait=timing.operation_wait.add(wait))
        if hold is not None:
            timing = replace(timing, operation_hold=timing.operation_hold.add(hold))
        self._timing = timing

    # ------------------------------------------------------------------
    # Public operation boundaries: one reconnect check per complete operation
    # ------------------------------------------------------------------

    async def read_runtime(self) -> InverterRuntimeData:
        """Read the complete runtime snapshot under one operation boundary."""
        async with self._op_guard():
            return await super().read_runtime()

    async def read_energy(self) -> InverterEnergyData:
        """Read all energy and supplementary groups under one operation boundary."""
        async with self._op_guard():
            return await super().read_energy()

    async def read_all_input_data(
        self,
    ) -> tuple[InverterRuntimeData, InverterEnergyData, BatteryBankData | None]:
        """Read all input registers under one guarded public operation boundary."""
        async with self._op_guard():
            return await super().read_all_input_data()

    async def read_battery(
        self,
        include_individual: bool = True,
    ) -> BatteryBankData | None:
        """Read battery information with reconnect on consecutive errors."""
        async with self._op_guard():
            return await super().read_battery(include_individual)

    async def read_midbox_runtime(self) -> MidboxRuntimeData:
        """Read MID/GridBOSS runtime data with reconnect and op-level lock.

        The MID read issues 5 INPUT register reads followed by 1 HOLD register
        read, with inter-register sleeps between each.  Without op-level
        serialisation, concurrent writes (e.g. smart-port mode changes) can
        interleave during those sleeps and cause protocol errors.
        """
        async with self._op_guard():
            return await super().read_midbox_runtime()

    async def read_parameters(
        self,
        start_address: int,
        count: int,
    ) -> dict[int, int]:
        """Read holding registers with reconnect gate and op-level lock."""
        async with self._op_guard():
            return await super().read_parameters(start_address, count)

    async def read_named_parameters(
        self,
        start_address: int,
        count: int,
    ) -> dict[str, Any]:
        """Read and decode named parameters under one operation boundary."""
        async with self._op_guard():
            return await super().read_named_parameters(start_address, count)

    async def read_quick_charge_remaining_seconds(self) -> int | None:
        """Read quick-charge remaining seconds (input reg 210) with op lock."""
        async with self._op_guard():
            return await super().read_quick_charge_remaining_seconds()

    async def write_parameters(
        self,
        parameters: dict[int, int],
    ) -> bool:
        """Write holding registers with reconnect gate and op-level lock.

        The reconnect check mirrors the input-data read ops: after enough
        consecutive transport errors (reads or writes), the next write heals
        the link first instead of failing on the dead session (eg4-1cxn).
        """
        async with self._op_guard():
            return await super().write_parameters(parameters)

    async def write_registers_once(self, address: int, values: list[int]) -> bool:
        """Write one FC06/FC16 frame, never resent (see the base class).

        A reconnect due from earlier errors happens before the frame is sent,
        never after it. The link is also renewed first when an earlier request
        on it may still be answered: a late acknowledgement of that request
        could otherwise be taken for this one's.
        """
        async with self._op_guard():
            await self._discard_late_replies()
            return await super().write_registers_once(address, values)

    async def _discard_late_replies(self) -> None:
        """Renew the link if a reply to an earlier request may still arrive on it."""
        async with self._lock:
            unit = self._unit
            if unit is None or not unit.late_reply_possible:
                return
            _LOGGER.debug("[%s] Renewing the Modbus link before a write", self._serial)
            await self._recycle_link()
            unit = self._require_active_unit()
            if unit.late_reply_possible:
                raise TransportConnectionError(
                    f"[{self._serial}] An earlier Modbus request has not finished; nothing was sent"
                )

    async def write_named_parameters(
        self,
        parameters: dict[str, Any],
    ) -> bool:
        """Read-modify-write named parameters with reconnect gate and op lock.

        Acquires op_lock for the full call so the RMW is atomic relative to
        concurrent reads.  The internal calls to read_parameters /
        write_parameters re-enter the reentrant lock without blocking.
        """
        async with self._op_guard():
            return await super().write_named_parameters(parameters)

    async def read_serial_number(self) -> str:
        """Read the serial number under one operation boundary."""
        async with self._op_guard():
            return await super().read_serial_number()

    async def read_firmware_version(self) -> str:
        """Read the firmware version under one operation boundary."""
        async with self._op_guard():
            return await super().read_firmware_version()

    async def read_device_type(self) -> int:
        """Read the device type under one operation boundary."""
        async with self._op_guard():
            return await super().read_device_type()

    async def read_parallel_config(self) -> int:
        """Read the parallel configuration under one operation boundary."""
        async with self._op_guard():
            return await super().read_parallel_config()

    async def validate_serial(self, expected_serial: str) -> bool:
        """Validate the serial number under one operation boundary."""
        async with self._op_guard():
            return await super().validate_serial(expected_serial)

    # ------------------------------------------------------------------
    # Reconnect (subclasses may override for custom logging)
    # ------------------------------------------------------------------

    async def _reconnect(self) -> None:
        """Reconnect Modbus client to reset state after consecutive errors.

        Uses lock with double-check to prevent concurrent reconnection.
        """
        async with self._lock:
            if self.backend_shares_link:
                if not self._shared_link_needs_recycle():
                    return
            elif self._consecutive_errors < self._max_consecutive_errors:
                return

            self._recycle_logger.warning(
                "Reconnecting %s for %s after %d consecutive errors",
                self._recycle_label,
                self._serial,
                self._consecutive_errors,
            )
            await self._recycle_link()
            self._consecutive_errors = 0
            self._consecutive_link_errors = 0

    def _shared_link_needs_recycle(self) -> bool:
        """Whether a host-shared link has failed enough to be recycled.

        Gated on *link* errors only: an exception response proves the device
        answered, and recycling a shared link disconnects every other unit and
        host consumer on that endpoint, so a refused read must not do that.
        """
        return self._consecutive_link_errors >= self._max_consecutive_errors

    async def _recycle_link(self) -> None:
        """Heal a wedged link: re-dial an owned link, or recycle a shared one.

        A link shared by a host (Home Assistant's ``async_get_unit``) is never
        closed here; the unit's own ``disconnect()`` drops it so the host's
        connection re-dials on the next request, which is that library's
        documented recovery path.
        """
        unit = self._unit
        if unit is not None and not unit.owns_link:
            await unit.recycle()
            return
        await self.disconnect()
        await self.connect()
