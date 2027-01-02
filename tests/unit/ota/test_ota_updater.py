"""Unit tests for the safe LocalOTAUpdater orchestrator (0x21/0x22/0x23)."""

from __future__ import annotations

import hashlib

import pytest

from pylxpweb.ota import (
    LocalOTAUpdater,
    OTAComponentType,
    OTAFunction,
    OTAImagePlan,
    OTAIntegrityError,
    OTAProgress,
    OTATransportError,
    OTAUnsupportedImageError,
    decode_ota_data_frame,
    decode_ota_finish_frame,
    decode_ota_init_frame,
    encode_ota_envelope,
    validate_ota_frame_crc,
)

DONGLE = "BA12345678"
INVERTER = "5412345678"


def _make_ack(request: bytes, *, data_status: int = 1, seq_override: int | None = None) -> bytes:
    """Build a capture-faithful CRC-16 reply matching the request's OTA function code."""
    func = OTAFunction(request[21])
    if func == OTAFunction.INIT:
        body = bytes([0x41, 0x01, 0x00])  # App ACK per server0 S3 capture
    elif func == OTAFunction.DATA:
        req_seq = int.from_bytes(request[32:34], "little")
        seq = req_seq if seq_override is None else seq_override
        body = bytes([data_status & 0xFF]) + seq.to_bytes(2, "little")
    else:
        body = b"\x01"  # 0x23 Finish ACK per server0 S3 capture
    return encode_ota_envelope(
        dongle_serial=DONGLE,
        inverter_serial=INVERTER,
        ota_func=func,
        body=body,
        protocol_version=5,
        inner_addr=1,
    )


class FakeOTATransport:
    """In-memory fake dongle transport for unit testing local OTA streaming."""

    def __init__(
        self,
        *,
        fail_once_on_call: int | None = None,
        nak_once_on_call: int | None = None,
        bad_crc_forever: bool = False,
    ):
        self.sent: list[bytes] = []
        self._fail_once_on_call = fail_once_on_call
        self._nak_once_on_call = nak_once_on_call
        self._bad_crc_forever = bad_crc_forever
        self._failed_once = False
        self._naked_once = False

    async def send_ota_frame(self, frame: bytes) -> bytes:
        idx = len(self.sent)
        self.sent.append(frame)
        if self._bad_crc_forever:
            ack = bytearray(_make_ack(frame))
            ack[-1] ^= 0xFF
            return bytes(ack)
        if self._fail_once_on_call == idx and not self._failed_once:
            self._failed_once = True
            raise TimeoutError("simulated WiFi dongle timeout")
        if self._nak_once_on_call == idx and not self._naked_once:
            self._naked_once = True
            return _make_ack(frame, data_status=0)
        return _make_ack(frame)


def _sample_plan(**overrides: object) -> OTAImagePlan:
    payload = b"EAA1" + bytes(range(256)) * 10  # 2,564 bytes -> 3 chunks @ 1024
    defaults: dict[str, object] = {
        "dongle_serial": DONGLE,
        "inverter_serial": INVERTER,
        "firmware_version": "FAAB-2727",
        "component_type": OTAComponentType.APP,
        "payload": payload,
        "portal_crc32": 0x3725146E,  # server0 S2 verified App #252 digest
        "expected_sha256": hashlib.sha256(payload).hexdigest(),
        "encrypted": False,
        "chunk_size": 1024,
    }
    defaults.update(overrides)
    return OTAImagePlan(**defaults)  # type: ignore[arg-type]


class TestLocalOTAUpdater:
    @pytest.mark.asyncio
    async def test_dry_run_builds_and_validates_without_transport(self) -> None:
        updater = LocalOTAUpdater()
        plan = _sample_plan()

        result = await updater.execute(plan)  # dry_run defaults to True

        assert result.dry_run is True
        assert result.total_chunks == 3
        assert result.total_bytes == len(plan.payload)
        assert result.frames_planned == 5  # 0x21 + 3*0x22 + 0x23
        assert result.init_frame_crc_ok is True
        assert result.finish_frame_crc_ok is True

    def test_build_frames_preserves_le_portal_crc32_and_contiguous_addresses(self) -> None:
        updater = LocalOTAUpdater()
        plan = _sample_plan(base_address=0x08008000, chunk_size=1024)
        init_frame, data_frames, finish_frame = updater.build_frames(plan)

        decoded_init = decode_ota_init_frame(init_frame)
        assert decoded_init.tag == b"EAA1"
        assert decoded_init.chunk_count == 3
        assert decoded_init.portal_crc32 == 0x3725146E
        assert decoded_init.digest_bytes == bytes.fromhex("6e142537")

        assert len(data_frames) == 3
        reconstructed = bytearray()
        expected_addr = 0x08008000
        for expected_seq, raw in enumerate(data_frames, start=1):
            decoded = decode_ota_data_frame(raw)
            assert decoded.seq == expected_seq
            assert decoded.component_type == OTAComponentType.APP
            assert decoded.address == expected_addr
            assert decoded.advertised_length == 4 + len(decoded.payload)
            reconstructed.extend(decoded.payload)
            expected_addr += len(decoded.payload)
        assert bytes(reconstructed) == plan.payload
        assert validate_ota_frame_crc(finish_frame) is True
        decoded_finish = decode_ota_finish_frame(finish_frame)
        assert decoded_finish.marker == 0x02
        assert decoded_finish.chunk_count == 3
        assert decoded_finish.portal_crc32 == 0x3725146E
        assert finish_frame[32:-2] == b"\x02" + init_frame[36:-2]

    @pytest.mark.asyncio
    async def test_refuses_encrypted_firmware(self) -> None:
        updater = LocalOTAUpdater()
        plan = _sample_plan(encrypted=True)
        with pytest.raises(OTAUnsupportedImageError, match="encrypted"):
            await updater.execute(plan, dry_run=True)

    @pytest.mark.asyncio
    async def test_refuses_sha256_mismatch(self) -> None:
        updater = LocalOTAUpdater()
        plan = _sample_plan(expected_sha256="0" * 64)
        with pytest.raises(OTAIntegrityError, match="SHA-256 mismatch"):
            await updater.execute(plan, dry_run=True)

    @pytest.mark.asyncio
    async def test_live_stream_succeeds_with_progress_and_retry(self) -> None:
        updater = LocalOTAUpdater()
        plan = _sample_plan()
        transport = FakeOTATransport(fail_once_on_call=2)
        progress: list[OTAProgress] = []

        result = await updater.execute(
            plan,
            transport=transport,
            dry_run=False,
            on_progress=progress.append,
            max_retries=3,
        )

        assert result.dry_run is False
        assert result.retries_used == 1
        assert result.total_chunks == 3
        # 1 init + 3 chunks + 1 retry + 1 finish = 6 sent frames
        assert len(transport.sent) == 6
        assert [p.phase for p in progress] == ["init", "data", "data", "data", "finish"]
        assert progress[-1].bytes_sent == len(plan.payload)
        assert progress[-1].chunks_sent == 3

    @pytest.mark.asyncio
    async def test_bad_reply_crc_exhausts_retries_and_raises(self) -> None:
        updater = LocalOTAUpdater()
        plan = _sample_plan()
        transport = FakeOTATransport(bad_crc_forever=True)

        with pytest.raises(OTATransportError, match="CRC-16"):
            await updater.execute(plan, transport=transport, dry_run=False, max_retries=2)
        assert len(transport.sent) == 2

    @pytest.mark.asyncio
    async def test_status_zero_data_nak_retries_and_recovers(self) -> None:
        """Matches the 35 status-zero NAK retries observed in the 18kPV capture."""
        updater = LocalOTAUpdater()
        plan = _sample_plan()
        transport = FakeOTATransport(nak_once_on_call=2)

        result = await updater.execute(plan, transport=transport, dry_run=False, max_retries=3)

        assert result.dry_run is False
        assert result.retries_used == 1
        assert len(transport.sent) == 6
