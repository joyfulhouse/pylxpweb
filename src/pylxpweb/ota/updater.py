"""Safe local WiFi dongle OTA transfer orchestrator (0x21 / 0x22 / 0x23).

Implements dry-run planning, catalog integrity enforcement, and chunked
local OTA delivery over an injectable transport protocol using the wire
format verified across 3,392 live capture frames (server0 S2/S3).

Safety invariants:
- Defaults to ``dry_run=True`` so callers must opt in to transmit frames.
- Refuses encrypted firmware (``encrypted=True``) until a verified key
  exchange is proven.
- Enforces catalog SHA-256 checksum matching whenever ``expected_sha256`` is
  present.
- Validates every outgoing and incoming frame's Modbus CRC-16 over
  ``frame[20:-2]``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, Protocol

from pylxpweb.ota.frames import (
    OTAComponentType,
    OTADataFrame,
    OTAFinishFrame,
    OTAFunction,
    OTAInitFrame,
    encode_ota_data_frame,
    encode_ota_finish_frame,
    encode_ota_init_frame,
    validate_ota_frame_crc,
    verify_image_sha256,
)

DEFAULT_OTA_CHUNK_SIZE = 1024
DEFAULT_OTA_BASE_ADDRESS = 0x08000000
MAX_OTA_CHUNK_SIZE = 4096


class OTAError(Exception):
    """Base error raised by local OTA planning or execution."""


class OTAUnsupportedImageError(OTAError):
    """Raised when an image cannot be safely flashed locally (e.g. encrypted)."""


class OTAIntegrityError(OTAError):
    """Raised when a firmware payload fails SHA-256 or CRC verification."""


class OTATransportError(OTAError):
    """Raised when local OTA frame transmission fails after retries."""


class OTATransportProtocol(Protocol):
    """Minimal async frame transport for local dongle OTA delivery."""

    async def send_ota_frame(self, frame: bytes) -> bytes:
        """Send one framed OTA request and return the raw reply frame."""
        ...


@dataclass(frozen=True, slots=True)
class OTAImagePlan:
    """Validated specification for one local OTA firmware component transfer."""

    dongle_serial: str
    inverter_serial: str
    firmware_version: str
    component_type: OTAComponentType
    payload: bytes
    portal_crc32: int
    expected_sha256: str | None = None
    encrypted: bool = False
    base_address: int = DEFAULT_OTA_BASE_ADDRESS
    chunk_size: int = DEFAULT_OTA_CHUNK_SIZE
    protocol_version: int = 1
    image_tag: bytes = b"EAA1"


@dataclass(frozen=True, slots=True)
class OTAProgress:
    """Progress snapshot reported during local OTA transfer."""

    phase: Literal["init", "data", "finish"]
    chunks_sent: int
    total_chunks: int
    bytes_sent: int
    total_bytes: int


@dataclass(frozen=True, slots=True)
class OTAResult:
    """Structured outcome of a dry-run or live local OTA transfer."""

    dry_run: bool
    firmware_version: str
    component_type: OTAComponentType
    total_chunks: int
    total_bytes: int
    frames_planned: int
    init_frame_crc_ok: bool
    finish_frame_crc_ok: bool
    retries_used: int = 0


class LocalOTAUpdater:
    """Plans and executes local 0x21/0x22/0x23 dongle OTA transfers."""

    @staticmethod
    def validate_plan(plan: OTAImagePlan) -> None:
        """Validate safety, integrity, and framing preconditions for ``plan``."""
        if plan.encrypted:
            raise OTAUnsupportedImageError(
                f"Refusing local OTA for {plan.firmware_version}: encrypted firmware "
                "is not supported for local push"
            )
        if not plan.payload:
            raise OTAIntegrityError("Refusing local OTA: firmware payload is empty")
        if not (1 <= plan.chunk_size <= MAX_OTA_CHUNK_SIZE):
            raise ValueError(
                f"chunk_size must be in 1..{MAX_OTA_CHUNK_SIZE}, got {plan.chunk_size}"
            )
        if not (0 < plan.portal_crc32 <= 0xFFFFFFFF):
            raise OTAIntegrityError(
                f"portal_crc32 must be a non-zero uint32, got 0x{plan.portal_crc32:X}"
            )
        if plan.expected_sha256 is not None and not verify_image_sha256(
            plan.payload, plan.expected_sha256
        ):
            raise OTAIntegrityError(
                f"Firmware payload SHA-256 mismatch for {plan.firmware_version}"
            )
        # Validate serial lengths upfront via ASCII check
        for label, value in (
            ("dongle_serial", plan.dongle_serial),
            ("inverter_serial", plan.inverter_serial),
        ):
            if len(value.encode("ascii")) != 10:
                raise ValueError(f"{label} must be 10 ASCII characters")

    def build_frames(self, plan: OTAImagePlan) -> tuple[bytes, list[bytes], bytes]:
        """Build and CRC-verify ``(init_frame, data_frames, finish_frame)``.

        Matches the exact verified capture wire format (server0 S2/S3):
        - ``0x21`` init: 4-byte ``image_tag`` + ``chunk_count`` LE16 + ``portal_crc32`` LE32
        - ``0x22`` data: 1-indexed ``seq`` (``1..chunk_count``) + type + len + addr + chunk
        - ``0x23`` finish: ``0x02`` + ``chunk_count`` LE16 + ``portal_crc32`` LE32
        """
        self.validate_plan(plan)

        data_frames: list[bytes] = []
        total_len = len(plan.payload)
        for seq, offset in enumerate(range(0, total_len, plan.chunk_size), start=1):
            chunk = plan.payload[offset : offset + plan.chunk_size]
            frame = encode_ota_data_frame(
                OTADataFrame(
                    dongle_serial=plan.dongle_serial,
                    inverter_serial=plan.inverter_serial,
                    seq=seq,
                    component_type=plan.component_type,
                    address=plan.base_address + offset,
                    payload=chunk,
                    protocol_version=plan.protocol_version,
                )
            )
            if not validate_ota_frame_crc(frame):
                raise OTAIntegrityError(
                    f"Generated 0x22 data frame seq={seq} failed CRC-16 self-check"
                )
            data_frames.append(frame)

        chunk_count = len(data_frames)
        init_frame = encode_ota_init_frame(
            OTAInitFrame(
                dongle_serial=plan.dongle_serial,
                inverter_serial=plan.inverter_serial,
                portal_crc32=plan.portal_crc32,
                tag=plan.image_tag,
                chunk_count=chunk_count,
                protocol_version=plan.protocol_version,
            )
        )
        if not validate_ota_frame_crc(init_frame):
            raise OTAIntegrityError("Generated 0x21 init frame failed CRC-16 self-check")

        finish_frame = encode_ota_finish_frame(
            OTAFinishFrame(
                dongle_serial=plan.dongle_serial,
                inverter_serial=plan.inverter_serial,
                chunk_count=chunk_count,
                portal_crc32=plan.portal_crc32,
                protocol_version=plan.protocol_version,
            )
        )
        if not validate_ota_frame_crc(finish_frame):
            raise OTAIntegrityError("Generated 0x23 finish frame failed CRC-16 self-check")

        return init_frame, data_frames, finish_frame

    async def execute(
        self,
        plan: OTAImagePlan,
        *,
        transport: OTATransportProtocol | None = None,
        dry_run: bool = True,
        on_progress: Callable[[OTAProgress], None] | None = None,
        max_retries: int = 3,
    ) -> OTAResult:
        """Plan and optionally stream a local OTA update over ``transport``.

        Defaults to ``dry_run=True`` so frames are built and self-verified
        without transmitting anything unless explicitly requested.
        """
        if max_retries < 1:
            raise ValueError(f"max_retries must be >= 1, got {max_retries}")

        init_frame, data_frames, finish_frame = self.build_frames(plan)
        total_chunks = len(data_frames)
        total_bytes = len(plan.payload)
        frames_planned = 2 + total_chunks

        if dry_run:
            return OTAResult(
                dry_run=True,
                firmware_version=plan.firmware_version,
                component_type=plan.component_type,
                total_chunks=total_chunks,
                total_bytes=total_bytes,
                frames_planned=frames_planned,
                init_frame_crc_ok=validate_ota_frame_crc(init_frame),
                finish_frame_crc_ok=validate_ota_frame_crc(finish_frame),
                retries_used=0,
            )

        if transport is None:
            raise ValueError("transport is required when dry_run=False")

        retries_used = 0

        async def _send_with_retry(
            frame: bytes,
            label: str,
            expected_func: OTAFunction,
            *,
            expected_seq: int | None = None,
        ) -> None:
            nonlocal retries_used
            last_error: str = "no reply"
            for attempt in range(max_retries):
                try:
                    reply = await transport.send_ota_frame(frame)
                except Exception as err:  # noqa: BLE001
                    last_error = f"{type(err).__name__}: {err}"
                else:
                    if not validate_ota_frame_crc(reply):
                        last_error = "reply failed Modbus CRC-16 validation"
                    elif len(reply) > 21 and reply[21] != int(expected_func):
                        last_error = (
                            f"unexpected reply function 0x{reply[21]:02X} "
                            f"(expected 0x{int(expected_func):02X})"
                        )
                    else:
                        body = reply[32:-2]
                        body_err = self._validate_reply_body(
                            expected_func,
                            body,
                            component_type=plan.component_type,
                            expected_seq=expected_seq,
                        )
                        if body_err is None:
                            return
                        last_error = body_err
                if attempt + 1 < max_retries:
                    retries_used += 1
            raise OTATransportError(
                f"Local OTA {label} failed after {max_retries} attempts: {last_error}"
            )

        await _send_with_retry(init_frame, "0x21 init", OTAFunction.INIT)
        if on_progress is not None:
            on_progress(
                OTAProgress(
                    phase="init",
                    chunks_sent=0,
                    total_chunks=total_chunks,
                    bytes_sent=0,
                    total_bytes=total_bytes,
                )
            )

        bytes_sent = 0
        for idx, frame in enumerate(data_frames, start=1):
            await _send_with_retry(
                frame,
                f"0x22 chunk seq={idx}",
                OTAFunction.DATA,
                expected_seq=idx,
            )
            chunk_len = min(plan.chunk_size, total_bytes - bytes_sent)
            bytes_sent += chunk_len
            if on_progress is not None:
                on_progress(
                    OTAProgress(
                        phase="data",
                        chunks_sent=idx,
                        total_chunks=total_chunks,
                        bytes_sent=bytes_sent,
                        total_bytes=total_bytes,
                    )
                )

        await _send_with_retry(finish_frame, "0x23 finish", OTAFunction.FINISH)
        if on_progress is not None:
            on_progress(
                OTAProgress(
                    phase="finish",
                    chunks_sent=total_chunks,
                    total_chunks=total_chunks,
                    bytes_sent=total_bytes,
                    total_bytes=total_bytes,
                )
            )

        return OTAResult(
            dry_run=False,
            firmware_version=plan.firmware_version,
            component_type=plan.component_type,
            total_chunks=total_chunks,
            total_bytes=total_bytes,
            frames_planned=frames_planned,
            init_frame_crc_ok=True,
            finish_frame_crc_ok=True,
            retries_used=retries_used,
        )

    @staticmethod
    def _validate_reply_body(
        expected_func: OTAFunction,
        body: bytes,
        *,
        component_type: OTAComponentType,
        expected_seq: int | None = None,
    ) -> str | None:
        """Validate capture-verified ``0x21``/``0x22``/``0x23`` reply payloads.

        Verified against 3,392 live capture frames (server0 S3):
        - ``0x21`` reply: ``0x41`` (App) or ``0x01`` (Para) + ``0x01 0x00``
        - ``0x22`` reply: ``status8`` (``0`` = NAK/retry) + ``seq16LE``
        - ``0x23`` reply: ``0x01``
        """
        if expected_func == OTAFunction.INIT:
            expected_comp = 0x41 if component_type == OTAComponentType.APP else 0x01
            if len(body) < 3 or body[0] != expected_comp or body[1:3] != b"\x01\x00":
                return (
                    f"0x21 init rejected (reply body={body.hex()}, "
                    f"expected {expected_comp:02x}0100)"
                )
            return None
        if expected_func == OTAFunction.DATA:
            if len(body) < 3:
                return f"0x22 data reply too short ({len(body)} bytes)"
            status = body[0]
            reply_seq = int.from_bytes(body[1:3], "little")
            if status == 0:
                return f"0x22 chunk seq={reply_seq} NAK (status=0)"
            if expected_seq is not None and reply_seq != expected_seq:
                return f"0x22 reply seq mismatch (got {reply_seq}, expected {expected_seq})"
            return None
        if expected_func == OTAFunction.FINISH:
            if len(body) < 1 or body[0] != 0x01:
                return f"0x23 finish rejected (reply body={body.hex()}, expected 01)"
            return None
        return None
