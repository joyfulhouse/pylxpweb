"""I/O boundary for clock reads (and, in a later phase, writes).

``TransportClockPort`` reads H12-H14 with one fresh FC03 through a *local*
transport. A hybrid transport is resolved to its local side so a clock read
never silently falls back to the cloud, whose read has no usable timing.

Phase 0: ``write_words`` always raises ``ClockWriteNotPermitted``. There is no
public clock setter, and holding registers 12-14 are deliberately absent from
the named-parameter write map.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, nullcontext
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable

from .codec import HOLD_CLOCK_COUNT, HOLD_CLOCK_START
from .config import TransportKind
from .errors import ClockUnavailable, ClockWriteNotPermitted
from .model import RawClockRead

_KINDS = {
    "modbus_tcp": TransportKind.MODBUS_TCP,
    "modbus_serial": TransportKind.SERIAL,
    "wifi_dongle": TransportKind.DONGLE,
}


def _utc_now() -> datetime:
    return datetime.now(UTC)


@runtime_checkable
class ClockPort(Protocol):
    """What the clock manager needs from a device."""

    @property
    def transport_kind(self) -> TransportKind:
        """The local transport class (sets the trim floor)."""
        ...

    async def read_words(self) -> RawClockRead:
        """Read H12-H14 fresh, with wall and monotonic timestamps."""
        ...

    async def write_words(self, words: tuple[int, int, int]) -> None:  # noqa: ARG002
        """Write H12-H14 in one FC16 (refused in Phase 0)."""
        ...

    def transaction(self) -> AbstractAsyncContextManager[None]:
        """Exclusive use of the transport for read, guards and write."""
        ...

    def readback_admission(self) -> AbstractAsyncContextManager[None]:
        """Admission for the single post-write readback (outside ``transaction``)."""
        ...


def resolve_local_transport(transport: Any) -> Any:
    """Return the local transport behind ``transport``.

    Raises:
        ClockUnavailable: No transport, or only the cloud.
    """
    from pylxpweb.transports.http import HTTPTransport
    from pylxpweb.transports.hybrid import HybridTransport

    if transport is None:
        raise ClockUnavailable("no transport")
    if isinstance(transport, HybridTransport):
        transport = transport.local_transport
    if isinstance(transport, HTTPTransport):
        raise ClockUnavailable("clock reads need a local transport, not the cloud API")
    if not callable(getattr(transport, "read_parameters", None)):
        raise ClockUnavailable("transport cannot read holding registers")
    return transport


class TransportClockPort:
    """``ClockPort`` over a pylxpweb local transport."""

    def __init__(
        self,
        transport: Any,
        *,
        wall: Callable[[], datetime] = _utc_now,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        """Wrap a transport.

        Args:
            transport: A Modbus, serial, dongle or hybrid transport.
            wall: UTC wall-clock source (injectable for tests).
            monotonic: Monotonic clock source (injectable for tests).

        Raises:
            ClockUnavailable: The transport has no local side.
        """
        self._transport = resolve_local_transport(transport)
        self._wall = wall
        self._monotonic = monotonic

    @property
    def transport_kind(self) -> TransportKind:
        """The local transport class."""
        return _KINDS.get(
            str(getattr(self._transport, "transport_type", "")), TransportKind.UNKNOWN
        )

    async def read_words(self) -> RawClockRead:
        """Read H12-H14 in one request.

        Raises:
            ClockUnavailable: The response lacks a clock register.
        """
        sent_utc = self._wall()
        sent_mono = self._monotonic()
        values = await self._transport.read_parameters(HOLD_CLOCK_START, HOLD_CLOCK_COUNT)
        received_mono = self._monotonic()
        received_utc = self._wall()
        try:
            words = (
                int(values[HOLD_CLOCK_START]),
                int(values[HOLD_CLOCK_START + 1]),
                int(values[HOLD_CLOCK_START + 2]),
            )
        except (KeyError, TypeError, ValueError) as err:
            raise ClockUnavailable("clock registers missing from response") from err
        return RawClockRead(
            words=words,
            sent_utc=sent_utc,
            received_utc=received_utc,
            sent_mono=sent_mono,
            received_mono=received_mono,
        )

    async def write_words(self, words: tuple[int, int, int]) -> None:  # noqa: ARG002
        """Refuse: clock writes are not permitted in this release.

        Raises:
            ClockWriteNotPermitted: Always.
        """
        raise ClockWriteNotPermitted(
            "inverter clock writes are not enabled (write semantics unproven; "
            "see eg4_web_monitor#728)"
        )

    def transaction(self) -> AbstractAsyncContextManager[None]:
        """Hold the transport's operation lock (see ``BaseTransport.exclusive``).

        Raises:
            ClockUnavailable: The transport has no exclusive section.
        """
        from pylxpweb.transports.protocol import ExclusiveTransport

        transport = self._transport
        if not isinstance(transport, ExclusiveTransport):
            raise ClockUnavailable("transport has no exclusive() section")
        return transport.exclusive()

    def readback_admission(self) -> AbstractAsyncContextManager[None]:
        """No admission control without a host scheduler; hosts override this."""
        return nullcontext()
