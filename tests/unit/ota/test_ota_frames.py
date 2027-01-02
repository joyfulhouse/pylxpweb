"""Unit tests for the verified local OTA wire protocol codec (pylxpweb.ota)."""

from __future__ import annotations

import hashlib

import pytest

from pylxpweb.ota import (
    OTAComponentType,
    OTADataFrame,
    OTAFunction,
    decode_ota_data_frame,
    encode_ota_data_frame,
    encode_ota_envelope,
    validate_ota_frame_crc,
    verify_image_sha256,
)


class TestOTAFrameCodec:
    def test_data_frame_round_trip_app_and_para(self) -> None:
        chunk = b"\xaa\x55" * 128
        for comp, addr in (
            (OTAComponentType.APP, 0x08010000),
            (OTAComponentType.PARA, 0x00080000),
        ):
            frame_obj = OTADataFrame(
                dongle_serial="BA12345678",
                inverter_serial="1234567890",
                seq=42,
                component_type=comp,
                address=addr,
                payload=chunk,
            )
            raw = encode_ota_data_frame(frame_obj)
            # Verify exact offsets from server0 3,392-frame proof
            assert raw[:2] == b"\xa1\x1a"
            assert raw[7] == 0xC2
            assert raw[21] == 0x22
            assert int.from_bytes(raw[32:34], "little") == 42
            assert raw[34] == int(comp)
            assert int.from_bytes(raw[35:37], "little") == 4 + len(chunk)
            assert int.from_bytes(raw[37:41], "little") == addr
            assert validate_ota_frame_crc(raw) is True

            decoded = decode_ota_data_frame(raw)
            assert decoded == frame_obj
            assert decoded.advertised_length == 4 + len(chunk)

    def test_corrupted_crc_is_rejected(self) -> None:
        raw = bytearray(
            encode_ota_data_frame(
                OTADataFrame(
                    dongle_serial="BA12345678",
                    inverter_serial="1234567890",
                    seq=1,
                    component_type=OTAComponentType.APP,
                    address=0x08010000,
                    payload=b"\x01\x02\x03\x04",
                )
            )
        )
        raw[42] ^= 0xFF
        assert validate_ota_frame_crc(bytes(raw)) is False
        with pytest.raises(ValueError, match="CRC-16"):
            decode_ota_data_frame(bytes(raw))

    def test_init_and_finish_envelopes_validate_crc(self) -> None:
        init_raw = encode_ota_envelope(
            dongle_serial="BA12345678",
            inverter_serial="1234567890",
            ota_func=OTAFunction.INIT,
            body=bytes.fromhex("6e142537"),
        )
        assert init_raw[21] == 0x21
        assert validate_ota_frame_crc(init_raw) is True

        finish_raw = encode_ota_envelope(
            dongle_serial="BA12345678",
            inverter_serial="1234567890",
            ota_func=OTAFunction.FINISH,
            body=b"\x00",
        )
        assert finish_raw[21] == 0x23
        assert validate_ota_frame_crc(finish_raw) is True

    def test_verify_image_sha256(self) -> None:
        data = b"EAA1" + b"\xff" * 64
        digest = hashlib.sha256(data).hexdigest()
        assert verify_image_sha256(data, digest) is True
        assert verify_image_sha256(data, "0" * 64) is False
