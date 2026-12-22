"""Backend-neutral register-client seam for the Modbus transports.

``BaseModbusTransport`` talks to the wire through a :class:`RegisterClient`
rather than a pymodbus client. The seam mirrors the ``ModbusUnit`` protocol
that Home Assistant's shared-connection library (``modbus-connection``)
hands out, so the same transport code can run on:

- :class:`PymodbusUnit` — the historical backend, wrapping a pymodbus async
  client and carrying the Waveshare transaction-ID workaround; or
- :class:`ModbusConnectionUnit` — a ``modbus_connection.ModbusUnit`` (tmodbus
  + serialx), either owned by the transport or shared/injected by a host
  such as Home Assistant.

Both adapters translate backend-specific failures into the four
:class:`RegisterClientError` subclasses the transport branches on, so the
retry, link-health, and reconnect logic in ``_modbus_base.py`` stays
backend-agnostic.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import struct
import time
from collections.abc import Callable
from typing import Any, Literal, Protocol, runtime_checkable

from ._late_replies import LateReplies

_LOGGER = logging.getLogger(__name__)

__all__ = [
    "BACKENDS",
    "ModbusBackend",
    "ModbusConnectionUnit",
    "ModbusUnitLike",
    "PymodbusUnit",
    "RegisterClient",
    "RegisterClientError",
    "RegisterExceptionResponse",
    "RegisterInvalidResponse",
    "RegisterLinkError",
    "RegisterTimeoutError",
    "RequestSettler",
    "normalize_backend",
    "owned_modbus_connection",
    "patch_pymodbus_tid_validation",
    "resolve_backend",
    "select_backend",
]

type ModbusBackend = Literal["pymodbus", "modbus_connection"]
"""Concrete wire backend for a Modbus transport."""

BACKENDS: tuple[str, ...] = ("auto", "pymodbus", "modbus_connection")
"""Accepted ``backend`` spellings: the two backends plus ``auto``."""

# Serial URL schemes only serialx can open; pyserial (pymodbus) cannot.
_SERIALX_ONLY_SCHEMES: tuple[str, ...] = ("esphome://",)

LINK_RELEASE_TIMEOUT_SECONDS = 5.0
"""Upper bound on waiting for an owned link's OS resource after its close."""


# ----------------------------------------------------------------------
# Errors the transports branch on
# ----------------------------------------------------------------------


class RegisterClientError(Exception):
    """Base class for failures raised by a :class:`RegisterClient`."""


class RegisterExceptionResponse(RegisterClientError):
    """The device answered with a Modbus exception response.

    The link is alive — the device decoded the request and refused it — so
    callers must not count this against link health. ``detail`` is the raw
    backend text, when the message wraps it.
    """

    def __init__(self, message: str, *, code: int | None = None, detail: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.detail = detail


class RegisterTimeoutError(RegisterClientError, TimeoutError):
    """No response arrived within the backend's timeout."""


class RegisterLinkError(RegisterClientError):
    """The link is down or the response was unusable (connection/protocol)."""


class RegisterInvalidResponse(RegisterLinkError):
    """An unusable response object, rather than a backend-thrown exception."""


class RegisterUnconfirmedWrite(RegisterLinkError):
    """A single-attempt write was sent once and got no matching acknowledgement.

    The device may or may not have applied it. The frame was not resent.
    """


class RegisterSingleAttemptUnsupported(RegisterClientError):
    """The backend cannot guarantee one frame per call; nothing was sent."""


class _ResendBlocked(Exception):
    """A backend tried to send a single-attempt frame again, or too late."""


class _UnrelatedRefusal(Exception):
    """An exception reply names another function than the write's."""


class _BroadcastRefused(Exception):
    """A single-attempt write was addressed to every unit; nothing was sent."""


# ----------------------------------------------------------------------
# Protocols
# ----------------------------------------------------------------------


@runtime_checkable
class ModbusUnitLike(Protocol):
    """Structural subset of ``modbus_connection.ModbusUnit`` the transports use.

    Any object with this shape — including a unit obtained from Home
    Assistant's ``async_get_unit`` — can be injected into a Modbus transport.
    """

    @property
    def connected(self) -> bool: ...

    async def read_holding_registers(self, address: int, count: int) -> list[int]: ...

    async def read_input_registers(self, address: int, count: int) -> list[int]: ...

    async def write_register(self, address: int, value: int) -> None: ...

    async def write_registers(self, address: int, values: list[int]) -> None: ...

    async def disconnect(self) -> None: ...


class RegisterClient(Protocol):
    """What ``BaseModbusTransport`` requires of its wire client.

    Same call shape as :class:`ModbusUnitLike`; the difference is the error
    contract: implementations raise only :class:`RegisterClientError`
    subclasses (plus ``asyncio.CancelledError``), never backend exceptions.
    """

    @property
    def owns_link(self) -> bool:
        """Whether closing this client tears down the underlying link.

        ``False`` for units shared by a host (Home Assistant); the transport
        must then never close the link, only recycle it via :meth:`recycle`.
        """
        ...

    async def read_holding_registers(self, address: int, count: int) -> list[int]: ...

    async def read_input_registers(self, address: int, count: int) -> list[int]: ...

    async def write_register(self, address: int, value: int) -> None: ...

    async def write_registers(self, address: int, values: list[int]) -> None: ...

    async def write_once(self, address: int, values: list[int]) -> None:
        """Write with exactly one FC06 (one value) or FC16 frame, never resent.

        The acknowledgement must echo the request. Raises
        :class:`RegisterUnconfirmedWrite` when the frame went out without a
        matching acknowledgement, and :class:`RegisterSingleAttemptUnsupported`,
        before sending anything, when the backend cannot promise one frame.
        """
        ...

    async def recycle(self) -> None:
        """Drop a wedged link so the next request re-dials (error recycle)."""
        ...

    def close(self) -> None:
        """Release the client synchronously; safe to call more than once."""
        ...

    async def aclose(self) -> None:
        """Release the client and wait (bounded) for the underlying close to finish."""
        ...

    @property
    def released(self) -> bool:
        """Whether the link's OS resource is known to be released after close.

        ``False`` while a closed owned link is still held (its release outlived
        :meth:`aclose`'s bound); the transport must not dial a replacement then.
        """
        ...


# ----------------------------------------------------------------------
# Backend selection
# ----------------------------------------------------------------------


def normalize_backend(backend: str) -> str:
    """Validate a ``backend`` spelling, returning it lower-cased."""
    value = str(backend).strip().lower().replace("-", "_")
    if value not in BACKENDS:
        raise ValueError(
            f"Unsupported Modbus backend {backend!r}; expected one of {', '.join(BACKENDS)}"
        )
    return value


def resolve_backend(backend: str, *, serial_port: str | None = None) -> ModbusBackend:
    """Resolve ``auto`` to a concrete backend.

    ``auto`` keeps pymodbus — the historical default, carrying the Waveshare
    transaction-ID workaround — unless the serial port is a URL only serialx
    can open (``esphome://``), where pymodbus cannot work at all.
    """
    value = normalize_backend(backend)
    if value == "auto":
        if serial_port is not None and serial_port.lower().startswith(_SERIALX_ONLY_SCHEMES):
            return "modbus_connection"
        return "pymodbus"
    if value == "modbus_connection":
        return "modbus_connection"
    return "pymodbus"


def select_backend(
    backend: str, *, unit: ModbusUnitLike | None, serial_port: str | None = None
) -> ModbusBackend:
    """Resolve a transport's backend; a host-injected ``unit`` forces ``modbus_connection``."""
    setting = normalize_backend(backend)
    if unit is None:
        return resolve_backend(setting, serial_port=serial_port)
    if setting == "pymodbus":
        raise ValueError("An injected unit cannot be used with the pymodbus backend")
    return "modbus_connection"


# ----------------------------------------------------------------------
# pymodbus adapter
# ----------------------------------------------------------------------


def patch_pymodbus_tid_validation(client: Any) -> bool:
    """Disable MBAP transaction-ID validation on a pymodbus client.

    Some RS485-to-Ethernet gateways were observed (2026-02, pylxpweb 0.6.9)
    to use MBAP framing on the TCP side without echoing the request's
    transaction ID, which makes pymodbus reject every response at two
    validation points:

    1. ``framer.handleFrame``: ``if exp_tid and tid != exp_tid``
    2. ``execute``: ``if response.transaction_id != request.transaction_id``

    ``handleFrame`` is patched to pass ``exp_tid=0`` (disabling check 1) and
    to stamp the decoded PDU with the expected TID (satisfying check 2).
    Stale responses arriving after a future is resolved are dropped to
    prevent log spam. Safe because the transport serialises one in-flight
    request per link.

    Returns ``True`` when the patch was applied; ``False`` when the client
    layout is unknown (fakes, future pymodbus) and it was left untouched.
    """
    ctx = getattr(client, "ctx", None)
    if ctx is None or not hasattr(ctx, "framer"):
        return False

    framer = ctx.framer
    original_handle_frame = framer.handleFrame

    def _patched_handle_frame(
        data: bytes,
        exp_devid: int,
        exp_tid: int,
    ) -> tuple[int, object | None]:
        used_len, pdu = original_handle_frame(data, exp_devid, 0)
        if pdu is not None:
            # Drop stale responses whose future is already resolved.
            future = getattr(ctx, "response_future", None)
            if future is not None and future.done():
                return used_len, None
            if exp_tid:
                pdu.transaction_id = exp_tid
        return used_len, pdu

    framer.handleFrame = _patched_handle_frame
    return True


class PymodbusUnit:
    """:class:`RegisterClient` over a pymodbus async client bound to one unit ID.

    Owns the client: :meth:`close` closes the socket/port. Calls use the
    keyword form ``read_*(address=..., count=..., device_id=...)``, which
    pymodbus introduced in 3.10.0; earlier releases (3.9.x and before) name
    that keyword ``slave=``.
    """

    owns_link: bool = True
    # pymodbus' close() releases the socket/port synchronously.
    released: bool = True

    def __init__(
        self, client: Any, unit_id: int, *, late_replies: LateReplies | None = None
    ) -> None:
        self._client = client
        self._unit_id = unit_id
        self._closed = False
        self._late_replies = late_replies or LateReplies()
        self._received = b""  # what the current request has received so far

    async def read_holding_registers(self, address: int, count: int) -> list[int]:
        self._late_replies.read_sent(count)
        result = await self._call(
            self._client.read_holding_registers,
            address=address,
            count=count,
            device_id=self._unit_id,
        )
        return self._registers(result, address)

    async def read_input_registers(self, address: int, count: int) -> list[int]:
        self._late_replies.read_sent(count)
        result = await self._call(
            self._client.read_input_registers,
            address=address,
            count=count,
            device_id=self._unit_id,
        )
        return self._registers(result, address)

    async def write_register(self, address: int, value: int) -> None:
        result = await self._call(
            self._client.write_register,
            address=address,
            value=value,
            device_id=self._unit_id,
        )
        self._check_write(result, address)

    async def write_registers(self, address: int, values: list[int]) -> None:
        result = await self._call(
            self._client.write_registers,
            address=address,
            values=values,
            device_id=self._unit_id,
        )
        self._check_write(result, address)

    async def write_once(self, address: int, values: list[int]) -> None:
        # Not ``retries=0``: pymodbus also resends, without counting a retry,
        # whenever a reply with another function code or unit arrives. The
        # request object itself refuses a second encoding instead, and pymodbus
        # encodes on every send, so no loop inside it can repeat the frame.
        try:
            from pymodbus.framer import FramerSocket

            context = self._client.ctx
            is_tcp = isinstance(context.framer, FramerSocket)
            encode_frame = context.framer.encode
            _ = context.trace_packet  # _call() records the reply through it
            request = _pymodbus_one_shot(address, values, self._unit_id)
            execute = self._client.execute
        except (ImportError, AttributeError, TypeError) as err:
            raise RegisterSingleAttemptUnsupported(
                f"this pymodbus version has no usable single-attempt write: {err}"
            ) from err
        if not is_tcp and self._unit_id == 0:
            raise RegisterSingleAttemptUnsupported(_BROADCAST)

        # pymodbus decodes replies leniently: it ignores surplus bytes, older
        # versions ignore the function code, unit 0 matches any unit, and TCP
        # transaction IDs are not checked (gateway workaround, see
        # patch_pymodbus_tid_validation). So compare the received bytes.
        def is_reply(pdu: bytes) -> bool:
            expected = encode_frame(pdu, self._unit_id, 0)
            skip = 2 if is_tcp else 0  # the transaction ID
            return self._received[skip:] == bytes(expected[skip:])

        try:
            result = await self._call(execute, no_response_expected=False, request=request)
        except _ResendBlocked:
            raise RegisterUnconfirmedWrite(_unconfirmed(address)) from None
        except RegisterLinkError as err:
            raise _after_send(err, address, request) from err.__cause__

        function = request.function_code
        code = getattr(result, "exception_code", None)
        if code is not None and is_reply(bytes([function | 0x80, code])):
            self._check_write(result, address)
        echo = values[0] if len(values) == 1 else len(values)
        if not is_reply(struct.pack(">BHH", function, address, echo)):
            self._late_replies.possible = True
            raise RegisterUnconfirmedWrite(_unconfirmed(address))

    async def recycle(self) -> None:
        """pymodbus links are owned: the transport recycles by close + dial."""
        return None

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._client.close()

    async def aclose(self) -> None:
        self.close()

    # -- helpers -------------------------------------------------------------

    async def _call(self, func: Any, **kwargs: Any) -> Any:
        from pymodbus.exceptions import ModbusException

        context = getattr(self._client, "ctx", None)
        trace = getattr(context, "trace_packet", None)
        sends = 0
        self._received = b""

        def record(sending: bool, data: bytes) -> bytes:
            nonlocal sends
            if sending:
                sends += 1
            else:
                self._received = bytes(data)
            traced: bytes = trace(sending, data)  # type: ignore[misc]
            return traced

        if trace is not None:
            context.trace_packet = record  # type: ignore[union-attr]
        settled = False
        try:
            result = await func(**kwargs)
            # Answered after a resend: the other frame's reply may follow.
            settled = sends <= 1
            return result
        except ModbusException as err:
            if isinstance(err.__cause__, asyncio.CancelledError):
                # pymodbus before 3.14 reports its caller's cancellation as an
                # I/O error. It is not one: let the cancellation through.
                raise err.__cause__ from None
            # Catch the pymodbus BASE class: ConnectionException ("Not
            # connected") is a SIBLING of ModbusIOException, not a subclass
            # (eg4-57g, eg4-1cxn).
            if "timeout" in str(err).lower():
                raise RegisterTimeoutError(str(err)) from err
            raise RegisterLinkError(str(err)) from err
        except TimeoutError as err:
            raise RegisterTimeoutError(str(err)) from err
        except OSError as err:
            raise RegisterLinkError(str(err)) from err
        finally:
            if trace is not None:
                context.trace_packet = trace  # type: ignore[union-attr]
            if not settled:
                self._late_replies.possible = True

    @staticmethod
    def _registers(result: Any, address: int) -> list[int]:
        if result.isError():
            raise RegisterExceptionResponse(
                f"Modbus read error at address {address}: {result}",
                code=getattr(result, "exception_code", None),
            )
        registers = getattr(result, "registers", None)
        if registers is None:
            raise RegisterInvalidResponse(
                f"Invalid Modbus response at address {address}: no registers in response"
            )
        # pymodbus decodes registers from the response's own byte_count and
        # never checks it against the requested count, so this can be short;
        # the transport decides what a short read means per register space.
        return list(registers)

    @staticmethod
    def _check_write(result: Any, address: int) -> None:
        if result.isError():
            raise RegisterExceptionResponse(
                f"Modbus write error at address {address}: {result}",
                code=getattr(result, "exception_code", None),
                detail=str(result),
            )


# ----------------------------------------------------------------------
# modbus-connection adapter
# ----------------------------------------------------------------------


def _modbus_connection_exceptions() -> Any:
    """Import ``modbus_connection.exceptions`` lazily (optional extra)."""
    try:
        from modbus_connection import exceptions
    except ImportError as err:  # pragma: no cover - exercised without the extra
        raise RegisterLinkError(
            "modbus-connection package not installed. "
            "Install with: uv add 'pylxpweb[modbus-connection]'"
        ) from err
    return exceptions


class RequestSettler:
    """Keeps requests on one owned connection running past a cancelled caller.

    modbus-connection drops a desynchronised link inside the failing request
    (``disconnect()`` clears its client, then awaits the close). If that
    request's caller is cancelled mid-close, for example by a ``wait_for``
    timeout, the close keeps running in the background while the cleared
    client lets the next request dial a replacement, so a serial or ESPHome
    link could be opened twice. Running each request as a shielded task and
    making the next request and the owned close wait for it closes that
    window without touching modbus-connection or tmodbus internals: the
    cancelled caller returns at once, and its request (and any drop it
    triggers) keeps running until the backend finishes it.

    The wait for an abandoned request is bounded, measured from the first
    wait on it, by the longest that request can legitimately take: one dial
    and one response, each capped by ``request_timeout`` (modbus-connection
    does not retry), plus ``LINK_RELEASE_TIMEOUT_SECONDS`` for any drop it
    triggers. An ordinary request abandoned on a slow peer therefore finishes
    inside the bound. A request that would start after the bound raises
    :class:`RegisterLinkError` without dialing; later requests fail at once
    until the abandoned one finishes. A release that never completes
    therefore cannot hang reads.

    One settler is shared by every adapter on the same owned connection.
    """

    def __init__(self, *, request_timeout: float = 0.0) -> None:
        self._tasks: set[asyncio.Task[Any]] = set()
        self._request_timeout = max(0.0, request_timeout)
        # Fixed by the first wait on an unsettled set; cleared once it settles,
        # so cancelling and re-waiting, or a later request, cannot restart it.
        self._deadline: float | None = None

    @property
    def bound(self) -> float:
        """Seconds an abandoned request may delay the next one (see the class)."""
        return 2 * self._request_timeout + LINK_RELEASE_TIMEOUT_SECONDS

    @property
    def pending(self) -> list[asyncio.Task[Any]]:
        """Requests still running, including ones whose caller was cancelled."""
        return [task for task in self._tasks if not task.done()]

    async def settled(self) -> bool:
        """Wait (cancellably) until no request on the connection is running.

        Returns False, leaving the requests running, if they are still
        pending at the bound (see the class docstring).
        """
        while pending := self.pending:
            if self._deadline is None:
                self._deadline = time.monotonic() + self.bound
            await _wait_until(list(pending), self._deadline)
            if self.pending and time.monotonic() >= self._deadline:
                return False
        self._deadline = None
        return True

    async def drain(self) -> None:
        """Wait (bounded) for running requests, even if cancelled again meanwhile."""
        deadline = time.monotonic() + self.bound
        while (pending := self.pending) and time.monotonic() < deadline:
            with contextlib.suppress(asyncio.CancelledError):
                await _wait_until(list(pending), deadline)

    async def run(self, func: Any, *args: Any) -> Any:
        """Run ``func(*args)`` after earlier requests settle; survive caller cancellation."""
        if not await self.settled():
            raise RegisterLinkError(
                f"an earlier Modbus request on this connection has not finished after "
                f"{self.bound:.1f}s; not starting another until it does"
            )
        task = asyncio.ensure_future(func(*args))
        self._tasks.add(task)
        task.add_done_callback(self._forget)
        return await asyncio.shield(task)

    def _forget(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        # Observe the outcome so an abandoned request never warns at shutdown.
        if not task.cancelled():
            task.exception()


class ModbusConnectionUnit:
    """:class:`RegisterClient` over a ``modbus_connection.ModbusUnit``.

    ``connection`` is the owning ``ModbusConnection`` when the transport
    created it, in which case :meth:`close` closes it permanently. When the
    unit was injected by a host (``connection=None``), the transport shares
    the link and must never close it; :meth:`recycle` drops a wedged link via
    the unit's own ``disconnect()`` so the host's connection re-dials on the
    next request, which is the documented recovery path for shared units.
    """

    def __init__(
        self,
        unit: ModbusUnitLike,
        *,
        connection: Any | None = None,
        settler: RequestSettler | None = None,
        request_timeout: float = 0.0,
        late_replies: LateReplies | None = None,
    ) -> None:
        self._unit = unit
        self._connection = connection
        # Owned links settle requests (see RequestSettler); adapters for other
        # units on the same owned connection pass the owner's settler. A
        # host-shared unit has none: its host owns that lifecycle.
        if settler is None and connection is not None:
            settler = RequestSettler(request_timeout=request_timeout)
        self._settler = settler
        self._close_task: asyncio.Task[None] | None = None
        # Fixed by the first teardown wait, so a cancelled, repeated or
        # concurrent aclose() never restarts the bound.
        self._close_deadline: float | None = None
        # Set once a bounded teardown wait has expired with the link held.
        self._release_wait_expired = False
        self._closed = False
        self._late_replies = late_replies or LateReplies()

    @property
    def owns_link(self) -> bool:
        return self._connection is not None

    @property
    def settler(self) -> RequestSettler | None:
        """The request settler shared by adapters on this owned connection."""
        return self._settler

    @property
    def released(self) -> bool:
        # The owned close awaits the link's connection-lost event (tmodbus >=
        # 1.1.0), so a finished close task means the link is released.
        return self._close_task is None or self._close_task.done()

    async def read_holding_registers(self, address: int, count: int) -> list[int]:
        self._late_replies.read_sent(count)
        return list(await self._call(self._unit.read_holding_registers, address, count))

    async def read_input_registers(self, address: int, count: int) -> list[int]:
        self._late_replies.read_sent(count)
        return list(await self._call(self._unit.read_input_registers, address, count))

    async def write_register(self, address: int, value: int) -> None:
        await self._call(self._unit.write_register, address, value)

    async def write_registers(self, address: int, values: list[int]) -> None:
        await self._call(self._unit.write_registers, address, values)

    async def write_once(self, address: int, values: list[int]) -> None:
        # modbus-connection turns off tmodbus's reconnect and response retries
        # but not its resend on a "device busy" reply (up to 60 s), so the
        # request object refuses a second encoding here too. That needs the
        # tmodbus unit; any other injected unit gives no such promise.
        try:
            send, request = _tmodbus_one_shot(
                self._unit, address, values, may_send=lambda: not self._closed
            )
        except (ImportError, AttributeError, TypeError) as err:
            raise RegisterSingleAttemptUnsupported(
                f"this Modbus unit has no single-attempt write: {err}"
            ) from err
        try:
            await self._call(send, self._unit, request)
        except _BroadcastRefused:
            raise RegisterSingleAttemptUnsupported(_BROADCAST) from None
        except _ResendBlocked:
            if request.sends == 0:
                raise RegisterLinkError("the connection was closed before the write") from None
            # The only resend left enabled follows a "device busy" exception
            # that tmodbus matched to this request (by transaction ID on TCP,
            # by function code on RTU), so the device refused; nothing was
            # applied.
            raise RegisterExceptionResponse(
                f"Modbus write error at address {address}: the device is busy", code=6
            ) from None
        except _UnrelatedRefusal:
            raise RegisterUnconfirmedWrite(_unconfirmed(address)) from None
        except RegisterExceptionResponse as err:
            raise RegisterExceptionResponse(
                f"Modbus write error at address {address}: exception code {err.code}",
                code=err.code,
            ) from err.__cause__
        except RegisterLinkError as err:
            raise _after_send(err, address, request) from err.__cause__
        except asyncio.CancelledError:
            # On an owned link the request outlives its caller (RequestSettler).
            # If it is still waiting for its turn it must not start now. Once
            # encoded it may be waiting out the serial inter-frame gap, so stay,
            # holding the caller's lease, until nothing more can be sent.
            request.abandoned = True
            if request.sends and self._settler is not None:
                await self._settler.drain()
            raise
        if not request.acknowledged:
            raise RegisterUnconfirmedWrite(_unconfirmed(address))

    async def recycle(self) -> None:
        """Drop the link (shared or owned); the next request re-dials."""
        try:
            if self._settler is not None and not await self._settler.settled():
                # Dropping now would let a redial race the abandoned release.
                _LOGGER.debug("Modbus unit recycle skipped: a previous request has not settled")
                return
            await self._unit.disconnect()
        except Exception as err:  # recycle is best-effort by contract
            _LOGGER.debug("Modbus unit recycle raised %s: %s", type(err).__name__, err)

    def close(self) -> None:
        """Release the client without blocking.

        Owned connections close asynchronously; the task is kept so
        :meth:`aclose` can await it and so it is not garbage-collected
        mid-flight. Shared units are never closed.
        """
        self._closed = True
        connection = self._connection
        if connection is None or self._close_task is not None:
            return
        self._close_task = asyncio.create_task(self._close_connection(connection))

    async def aclose(self) -> None:
        self.close()
        # One LINK_RELEASE_TIMEOUT_SECONDS budget covers the whole teardown:
        # the close task first waits out an in-flight connect, then closes the
        # link and (tmodbus >= 1.1.0) awaits its connection-lost event, which
        # serialx fires only once the descriptor or ESPHome connection is
        # released. The task is never cancelled, so on expiry it keeps running
        # and ``released`` stays False until it finishes. The deadline is fixed
        # by the first wait, so cancelling and re-awaiting, or a concurrent
        # waiter, cannot restart it; after expiry later calls only check.
        if self._close_deadline is None:
            self._close_deadline = time.monotonic() + LINK_RELEASE_TIMEOUT_SECONDS
        await _wait_until([self._close_task] if self._close_task else [], self._close_deadline)
        if not self.released and not self._release_wait_expired:
            self._release_wait_expired = True
            _LOGGER.warning(
                "Modbus link not released %.1fs after close; no replacement will dial until it is",
                LINK_RELEASE_TIMEOUT_SECONDS,
            )

    async def _close_connection(self, connection: Any) -> None:
        # A request whose caller was cancelled may still be dropping a
        # desynchronised link; close only after it settles. aclose() bounds the
        # caller's wait; this task keeps waiting so ``released`` stays honest.
        if self._settler is not None:
            while pending := self._settler.pending:
                await asyncio.wait(pending)
        try:
            await connection.close()
        except Exception as err:  # teardown must not raise
            _LOGGER.debug("Modbus connection close raised %s: %s", type(err).__name__, err)

    # -- helpers -------------------------------------------------------------

    async def _call(self, func: Any, *args: Any) -> Any:
        exc = _modbus_connection_exceptions()
        settled = False
        try:
            if self._settler is not None:
                result = await self._settler.run(func, *args)
            else:
                result = await func(*args)
            settled = True
            return result
        except (_ResendBlocked, _BroadcastRefused):
            settled = True  # answered (busy), or never sent
            raise
        except exc.ModbusExceptionError as err:
            settled = True
            code = getattr(err, "exception_code", None)
            raise RegisterExceptionResponse(str(err), code=int(code) if code else None) from err
        except exc.ModbusError as err:
            # ModbusConnectionError, ModbusProtocolError, ModbusDesyncError,
            # ClientClosedError: the link or the frame is unusable. This also
            # covers ModbusTimeoutError: a silent peer on the default pymodbus
            # path surfaces as an exhausted-retries ModbusIOException, i.e. a
            # read/write error, not TransportTimeoutError, so the public error
            # class does not depend on the backend.
            raise RegisterLinkError(str(err)) from err
        except TimeoutError as err:
            raise RegisterTimeoutError(str(err)) from err
        except OSError as err:
            raise RegisterLinkError(str(err)) from err
        finally:
            if not settled:
                self._late_replies.possible = True


_BROADCAST = "a write to unit 0 is a broadcast, which no device acknowledges"


def _unconfirmed(address: int) -> str:
    return (
        f"write at address {address} was sent once and not acknowledged; "
        "it was not resent and may have been applied"
    )


def _after_send(err: RegisterLinkError, address: int, request: Any) -> RegisterLinkError:
    """``err`` itself if it struck before the frame went out, else "unconfirmed"."""
    if request.sends == 0:
        return err
    return RegisterUnconfirmedWrite(f"{_unconfirmed(address)}: {err}")


def _pymodbus_one_shot(address: int, values: list[int], unit_id: int) -> Any:
    """A pymodbus write request that can be put on the wire only once."""
    from pymodbus.pdu.register_message import (
        WriteMultipleRegistersRequest,
        WriteSingleRegisterRequest,
    )

    base: Any = WriteSingleRegisterRequest if len(values) == 1 else WriteMultipleRegistersRequest
    # pymodbus 3.14 renamed the encoder; guard whichever one this version has.
    encoder = "x_encode" if hasattr(base, "x_encode") else "encode"
    encode = getattr(base, encoder)

    def encode_once(self: Any) -> Any:
        if self.sends:
            raise _ResendBlocked
        self.sends += 1
        return encode(self)

    one_shot: Any = type(base.__name__, (base,), {"sends": 0, encoder: encode_once})
    request = one_shot(address=address, registers=list(values), dev_id=unit_id)
    if len(values) > 1:
        request.count = len(values)
    return request


def _tmodbus_one_shot(
    unit: Any, address: int, values: list[int], *, may_send: Callable[[], bool]
) -> tuple[Any, Any]:
    """A sender and a tmodbus write PDU that can be put on the wire only once."""
    from modbus_connection.tmodbus import TmodbusUnit, _map_errors
    from tmodbus.exceptions import ModbusResponseError
    from tmodbus.pdu.holding_registers import WriteMultipleRegistersPDU, WriteSingleRegisterPDU

    if not isinstance(unit, TmodbusUnit):
        raise TypeError(f"unsupported unit type {type(unit).__name__}")

    base: Any = WriteSingleRegisterPDU if len(values) == 1 else WriteMultipleRegistersPDU

    class OneShot(base):  # type: ignore[misc]
        sends = 0
        acknowledged = False
        abandoned = False
        _decoding = False

        def get_broadcast_response(self) -> int:
            # tmodbus asks for this before sending to unit 0 on a serial link,
            # and would return it as if a device had answered.
            raise _BroadcastRefused

        def encode_request(self) -> bytes:
            # tmodbus re-encodes to compare an acknowledgement with its request.
            if not self._decoding:
                if self.sends or self.abandoned or not may_send():
                    raise _ResendBlocked
                self.sends += 1
            return bytes(super().encode_request())

        def decode_response(self, response: bytes) -> int:
            self._decoding = True
            try:
                value = int(super().decode_response(response))
            finally:
                self._decoding = False
            self.acknowledged = True
            return value

    async def write_once(self: Any, pdu: Any) -> None:
        try:
            await self._client.execute(pdu)
        except ModbusResponseError as err:
            if err.function_code != pdu.function_code:
                raise _UnrelatedRefusal from err
            raise

    return _map_errors(write_once), OneShot(address, values[0] if len(values) == 1 else values)


async def _wait_until(steps: list[asyncio.Future[Any]], deadline: float) -> None:
    """Wait for ``steps`` until ``deadline`` without cancelling them or raising."""
    pending = [step for step in steps if not step.done()]
    if pending:
        await asyncio.wait(pending, timeout=max(0.0, deadline - time.monotonic()))


def owned_modbus_connection(params: Any, *, timeout: float) -> Any:
    """Build an owned tmodbus ``ModbusConnection`` for a transport.

    No release gate wraps it: with the supported floors (tmodbus 1.1.0,
    modbus-connection 4.12.7, serialx 1.8.2) every teardown the connection
    performs — ``close()``, ``disconnect()``, and its own drop after a
    desynchronised response — awaits the transport's connection-lost event,
    which serialx fires only after the descriptor is closed or the ESPHome
    API has disconnected. A link the peer drops is already released when the
    connection hears of it. The one window left is a caller cancelled while
    the connection awaits its own drop; :class:`RequestSettler` (used by every
    adapter on an owned connection) keeps that request running so the next
    dial and the owned close wait for the release.
    """
    from modbus_connection.tmodbus import ModbusConnection

    return ModbusConnection(params, timeout=timeout)
