"""A fake OS resource beneath tmodbus for hardware-free link-lifecycle tests.

``FakeWire.install`` replaces ``serialx.create_serial_connection`` (serial
links) or the running loop's ``create_connection`` (TCP links), so the real
modbus-connection ``ModbusConnection`` and real tmodbus transports run on
top. A ``HeldLink`` follows serialx's release order: the resource is
released first, then ``protocol.connection_lost`` fires; its release can be
held to model a descriptor or ESPHome connection that is slow to let go.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from tmodbus.utils.crc import calculate_crc16


class HeldLink(asyncio.WriteTransport):
    """One opened OS resource: answers register reads; its release can be held."""

    def __init__(self, wire: FakeWire, protocol: asyncio.Protocol) -> None:
        super().__init__()
        self._wire = wire
        self._protocol = protocol
        self._closing = False
        self.released = False
        self.release = asyncio.Event()
        if not wire.hold_release:
            self.release.set()
        self.desync_next = False
        self.reply_delay = 0.0
        self.requests = 0

    # -- transport API used by tmodbus -------------------------------------

    def write(self, data: bytes | bytearray | memoryview) -> None:
        if self._closing:
            return
        self.requests += 1
        reply = self._wire.reply(bytes(data), desync=self.desync_next)
        self.desync_next = False
        asyncio.get_running_loop().call_later(self.reply_delay, self._deliver, reply)

    def _deliver(self, reply: bytes) -> None:
        if not self._closing:
            self._protocol.data_received(reply)

    def is_closing(self) -> bool:
        return self._closing

    def close(self) -> None:
        if self._closing:
            return
        self._closing = True
        asyncio.get_running_loop().create_task(self._finish_close())

    def abort(self) -> None:
        self.close()

    def get_extra_info(self, name: str, default: Any = None) -> Any:
        return default

    async def _finish_close(self) -> None:
        # serialx order: release the descriptor/ESPHome connection, then
        # report connection_lost. tmodbus >= 1.1.0 close() waits for the latter.
        await self.release.wait()
        self.released = True
        self._wire.note_released()
        self._protocol.connection_lost(None)

    # -- test controls -----------------------------------------------------

    def drop(self) -> None:
        """The peer or OS takes the link away (already released when reported)."""
        self._closing = True
        self.released = True
        self._wire.note_released()
        self._protocol.connection_lost(ConnectionResetError("peer reset"))


class FakeWire:
    """The OS boundary beneath tmodbus for one test."""

    def __init__(self, kind: str) -> None:
        self.kind = kind
        self.links: list[HeldLink] = []
        self.hold_release = False
        self.fail_open: Exception | None = None
        self.max_open = 0
        self.open_attempts = 0

    @property
    def open_links(self) -> list[HeldLink]:
        return [link for link in self.links if not link.released]

    def note_released(self) -> None:
        pass

    def _open(self, protocol_factory: Any) -> tuple[HeldLink, asyncio.Protocol]:
        self.open_attempts += 1
        if self.fail_open is not None:
            # serialx drains a failed open (close + wait_closed) before raising;
            # loop.create_connection never hands out a transport on failure.
            raise self.fail_open
        protocol = protocol_factory()
        link = HeldLink(self, protocol)
        self.links.append(link)
        self.max_open = max(self.max_open, len(self.open_links))
        protocol.connection_made(link)
        return link, protocol

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        if self.kind == "serial":
            import serialx

            async def create_serial_connection(
                loop: Any, protocol_factory: Any, *args: Any, **kwargs: Any
            ) -> tuple[HeldLink, asyncio.Protocol]:
                return self._open(protocol_factory)

            monkeypatch.setattr(serialx, "create_serial_connection", create_serial_connection)
        else:

            async def create_connection(
                protocol_factory: Any, *args: Any, **kwargs: Any
            ) -> tuple[HeldLink, asyncio.Protocol]:
                return self._open(protocol_factory)

            monkeypatch.setattr(asyncio.get_running_loop(), "create_connection", create_connection)

    def reply(self, request: bytes, *, desync: bool) -> bytes:
        """A register-read response; ``desync`` makes it unattributable to the request."""
        if self.kind == "tcp":
            tid, unit, fc = request[0:2], request[6], request[7]
            count = int.from_bytes(request[10:12], "big")
            if desync:
                unit ^= 0x5A  # tmodbus TCP: HeaderMismatchError
            pdu = bytes([fc, 2 * count]) + bytes(2 * count)
            return tid + b"\x00\x00" + (len(pdu) + 1).to_bytes(2, "big") + bytes([unit]) + pdu
        unit, fc = request[0], request[1]
        count = int.from_bytes(request[4:6], "big")
        if desync:
            # A well-framed write-single-register echo answering a read:
            # tmodbus RTU raises FunctionCodeError for it.
            frame = bytes([unit, 0x06, 0x00, 0x00, 0x00, 0x00])
        else:
            frame = bytes([unit, fc, 2 * count]) + bytes(2 * count)
        return frame + calculate_crc16(frame)
