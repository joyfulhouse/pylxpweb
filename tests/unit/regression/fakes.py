"""Loopback servers that answer from a capture and log every request they get.

They speak the real protocols, so the snapshots hold the bytes the library puts
on the wire and not what a mock was told.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import struct
from dataclasses import dataclass, field
from typing import Any, Self
from urllib.parse import parse_qsl

from aiohttp import web
from aiohttp.test_utils import TestServer

from .captures import Capture

READS = {3: "H", 4: "I"}


@dataclass
class Log:
    """Requests in order: (readable text, exact bytes as hex)."""

    entries: list[tuple[str, str]] = field(default_factory=list)
    bytes_in: int = 0
    bytes_out: int = 0

    def take(self) -> list[tuple[str, str]]:
        taken, self.entries = self.entries, []
        return taken


class RegisterDevice:
    """Register memory shared by the Modbus TCP and dongle servers."""

    def __init__(self, capture: Capture) -> None:
        self.capture = capture
        self.log = Log()
        self.refuse_writes = False
        self.reset()

    def reset(self) -> None:
        """Undo earlier writes and accept new ones."""
        self.refuse_writes = False
        self.holding = dict(self.capture.holding)
        self.input = dict(self.capture.input)

    def answer(self, function: int, address: int, body: list[int], raw: bytes) -> list[int]:
        """Apply one request. *body* is the count for a read, the words for a write."""
        if function in READS:
            memory = self.holding if function == 3 else self.input
            self.log.entries.append((f"read {READS[function]}{address} x{body[0]}", raw.hex()))
            return [memory.get(address + i, 0) for i in range(body[0])]
        words = ",".join(map(str, body))
        self.log.entries.append((f"write H{address}={words} (FC{function:02d})", raw.hex()))
        if not self.refuse_writes:
            self.holding |= {address + i: word for i, word in enumerate(body)}
        return body


class _TcpServer:
    port = 0

    def __init__(self, device: RegisterDevice) -> None:
        self.device = device
        self._writers: set[asyncio.StreamWriter] = set()

    async def __aenter__(self) -> Self:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *_: object) -> None:
        self._server.close()
        for writer in self._writers:
            writer.close()
        await self._server.wait_closed()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._writers.add(writer)
        with contextlib.suppress(asyncio.IncompleteReadError, ConnectionError):
            while True:
                request, reply = await self._exchange(reader)
                self.device.log.bytes_in += request
                self.device.log.bytes_out += len(reply)
                writer.write(reply)
                await writer.drain()

    async def _exchange(self, reader: asyncio.StreamReader) -> tuple[int, bytes]:
        raise NotImplementedError


class ModbusTcpServer(_TcpServer):
    """Modbus TCP. The logged bytes are unit ID and PDU; the transaction ID is left out."""

    async def _exchange(self, reader: asyncio.StreamReader) -> tuple[int, bytes]:
        header = await reader.readexactly(6)
        transaction, _, length = struct.unpack(">HHH", header)
        frame = await reader.readexactly(length)
        unit, function, address = struct.unpack(">BBH", frame[:4])
        if function == 16:
            count = frame[4] << 8 | frame[5]
            body = list(struct.unpack(f">{count}H", frame[7:]))
        else:
            body = [frame[4] << 8 | frame[5]]
        words = self.device.answer(function, address, body, frame)
        if function in READS:
            pdu = bytes([function, 2 * len(words)]) + struct.pack(f">{len(words)}H", *words)
        elif self.device.refuse_writes:
            pdu = bytes([function | 0x80, 4])  # exception: device failure
        else:
            pdu = frame[1:6]
        reply = struct.pack(">HHHB", transaction, 0, len(pdu) + 1, unit) + pdu
        return len(header) + length, reply


def crc16(data: bytes) -> int:
    """Modbus CRC, written out here so the library's own is checked against it."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = crc >> 1 ^ 0xA001 if crc & 1 else crc >> 1
    return crc


class DongleServer(_TcpServer):
    """WiFi dongle. The logged bytes are the whole packet."""

    async def _exchange(self, reader: asyncio.StreamReader) -> tuple[int, bytes]:
        header = await reader.readexactly(6)
        assert header[:2] == b"\xa1\x1a", header
        rest = await reader.readexactly(struct.unpack("<H", header[4:6])[0])
        data, crc = rest[14:-2], struct.unpack("<H", rest[-2:])[0]
        assert crc == crc16(data), "request CRC"
        function, serial = data[1], data[2:12]
        address, value = struct.unpack("<HH", data[12:16])
        body = [value]
        if function == 16:
            body = list(struct.unpack(f"<{value}H", data[17:]))
        words = self.device.answer(function, address, body, header + rest)
        if function in READS:
            payload = bytes([2 * len(words)]) + struct.pack(f"<{len(words)}H", *words)
        else:
            payload = data[14:16]
        answer = bytes([1, function]) + serial + data[12:14] + payload
        answer += struct.pack("<H", crc16(answer))
        body_bytes = bytes([1, rest[1]]) + rest[2:12] + struct.pack("<H", len(answer)) + answer
        reply = header[:4] + struct.pack("<H", len(body_bytes)) + body_bytes
        return len(header) + len(rest), reply


class CloudPortal:
    """The EG4 portal, answering from the capture's recorded replies."""

    REPLIES = {
        "getInverterRuntime": "runtime",
        "getInverterEnergyInfo": "energy",
        "getBatteryInfo": "battery",
        "getMidboxRuntime": "midbox",
    }

    def __init__(self, capture: Capture) -> None:
        self.capture = capture
        self.log = Log()
        self.refuse_writes = False

    async def __aenter__(self) -> Self:
        app = web.Application()
        app.router.add_route("*", "/{path:.*}", self._handle)
        self._server = TestServer(app)
        await self._server.start_server()
        self.url = str(self._server.make_url(""))
        return self

    async def __aexit__(self, *_: object) -> None:
        await self._server.close()

    async def _handle(self, request: web.Request) -> web.Response:
        body = await request.text()
        path = request.path.removeprefix("/WManage")
        self.log.entries.append((f"{request.method} {path}", body))
        reply = json.dumps(self.reply(path, dict(parse_qsl(body))))
        self.log.bytes_in += len(body)
        self.log.bytes_out += len(reply)
        return web.Response(text=reply, content_type="application/json")

    def reply(self, path: str, form: dict[str, str]) -> dict[str, Any]:
        name = path.rsplit("/", 1)[-1]
        if name in self.REPLIES:
            return self.capture.cloud_reply(self.REPLIES[name])
        if self.refuse_writes and "/remoteSet/" in path:
            return {"success": False, "message": "DEVICE_REFUSED"}
        if path.endswith("remoteRead/read"):
            start, count = int(form["startRegister"]), int(form["pointNumber"])
            meta = {"success": True, "inverterSn": form["inverterSn"]}
            meta["deviceType"] = 9 if self.capture.is_gridboss else 6
            meta |= {"startRegister": start, "pointNumber": count, "valueFrame": ""}
            return meta | self.capture.cloud_parameters(start, count)
        if name == "login":
            sample = self.capture.path.parents[3] / "samples/login.json"
            loaded: dict[str, Any] = json.loads(sample.read_text())
            return loaded
        if name == "getStatusInfo":
            return {"success": True, "hasUnclosedQuickChargeTask": False}
        return {"success": True, "total": 0, "rows": []}
