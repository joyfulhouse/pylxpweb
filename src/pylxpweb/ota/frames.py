"""Local WiFi dongle OTA wire protocol frame codec (0x21 / 0x22 / 0x23).

Wire layout verified across all 3,392 request and reply frames from live
18kPV and FlexBOSS21 firmware upgrade captures (server0 S3 verification):

- Bytes 0..1:   Magic prefix ``0xA1 0x1A``
- Bytes 2..3:   Protocol version (uint16 LE, typically 1 or 2)
- Bytes 4..5:   Remaining frame length after byte 6 (uint16 LE)
- Byte 6:       Address / unit byte (typically 1)
- Byte 7:       TCP function (``0xC2`` translated)
- Bytes 8..17:  10-byte ASCII dongle serial
- Bytes 18..19: Data length (uint16 LE, length of ``bytes[20:]``)
- Byte 20:      Inner address / direction byte
- Byte 21:      OTA function (``0x21`` init, ``0x22`` data, ``0x23`` finish)
- Bytes 22..31: 10-byte ASCII inverter serial
- Bytes 32..-2: Function-specific payload:
                - ``0x21`` init (10 bytes): ``tag`` (4B ASCII, e.g. ``EAA1`` /
                  ``a2ea`` / ``A2EA``) + ``chunk_count`` (uint16 LE) +
                  ``portal_crc32`` (uint32 LE).
                - ``0x22`` data: ``seq`` (uint16 LE, 1-indexed ``1..chunk_count``)
                  + ``component_type`` (uint8: ``0x42`` App, ``0x02`` Para)
                  + ``length`` (uint16 LE: ``4 + len(firmware_chunk)``)
                  + ``address`` (uint32 LE: flash load address)
                  + ``firmware_chunk`` (bytes 41..-2).
                - ``0x23`` finish (7 bytes): ``0x02`` (1B) + ``chunk_count``
                  (uint16 LE) + ``portal_crc32`` (uint32 LE) — equal to
                  ``b"\x02" + init_body[4:]``.
- Bytes -2..:   Modbus CRC-16 (uint16 LE) computed over ``frame[20:-2]``.
                There is NO separate payload-only header CRC.
"""

from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass
from enum import IntEnum

from pylxpweb.transports.dongle import (
    PACKET_PREFIX,
    TCP_FUNC_TRANSLATED,
    compute_crc16,
)

_MIN_OTA_FRAME_LEN = 34  # 20-byte dongle header + 12-byte inner header + 2-byte CRC
_INNER_HEADER_OFFSET = 20
_PAYLOAD_OFFSET = 32
_DATA_SUBHEADER_LEN = 9  # seq(2) + type(1) + length(2) + addr(4)


class OTAFunction(IntEnum):
    """Dongle-wrapped OTA function codes."""

    INIT = 0x21
    DATA = 0x22
    FINISH = 0x23


class OTAComponentType(IntEnum):
    """Firmware component type byte inside 0x22 data frames."""

    PARA = 0x02
    APP = 0x42


@dataclass(frozen=True, slots=True)
class OTAInitFrame:
    """Decoded ``0x21`` OTA initialization frame (exact 10-byte body).

    Verified across 3,392 live capture frames (server0 S2/S3):
    ``tag`` (4 bytes ASCII, e.g. ``b"EAA1"`` / ``b"a2ea"`` / ``b"A2EA"``) +
    ``chunk_count`` (uint16 LE) + ``portal_crc32`` (uint32 LE).
    """

    dongle_serial: str
    inverter_serial: str
    portal_crc32: int
    tag: bytes = b"EAA1"
    chunk_count: int = 0
    protocol_version: int = 1
    inner_addr: int = 0

    @property
    def digest_bytes(self) -> bytes:
        """4-byte little-endian wire representation of ``portal_crc32``."""
        return (self.portal_crc32 & 0xFFFFFFFF).to_bytes(4, "little")


@dataclass(frozen=True, slots=True)
class OTAFinishFrame:
    """Decoded ``0x23`` OTA finish/verify frame (exact 7-byte body).

    Verified across both captures: ``0x02`` + ``chunk_count`` (uint16 LE) +
    ``portal_crc32`` (uint32 LE), matching ``b"\\x02" + init_body[4:]``.
    """

    dongle_serial: str
    inverter_serial: str
    chunk_count: int
    portal_crc32: int
    marker: int = 0x02
    protocol_version: int = 1
    inner_addr: int = 0

    @property
    def digest_bytes(self) -> bytes:
        """4-byte little-endian wire representation of ``portal_crc32``."""
        return (self.portal_crc32 & 0xFFFFFFFF).to_bytes(4, "little")


@dataclass(frozen=True, slots=True)
class OTADataFrame:
    """Decoded ``0x22`` OTA firmware data chunk frame (1-indexed ``seq``)."""

    dongle_serial: str
    inverter_serial: str
    seq: int
    component_type: OTAComponentType
    address: int
    payload: bytes
    protocol_version: int = 1
    inner_addr: int = 0

    @property
    def advertised_length(self) -> int:
        """Byte 35-36 length field (4-byte address + chunk payload bytes)."""
        return 4 + len(self.payload)


def _encode_serial10(serial: str, label: str) -> bytes:
    raw = serial.encode("ascii")
    if len(raw) != 10:
        raise ValueError(f"{label} must be exactly 10 ASCII characters, got {len(raw)}")
    return raw


def validate_ota_frame_crc(frame: bytes) -> bool:
    """Validate the little-endian Modbus CRC-16 trailer over ``frame[20:-2]``."""
    if len(frame) < _MIN_OTA_FRAME_LEN:
        return False
    if frame[:2] != PACKET_PREFIX:
        return False
    expected = compute_crc16(frame[_INNER_HEADER_OFFSET:-2])
    actual = int.from_bytes(frame[-2:], "little")
    return expected == actual


def encode_ota_envelope(
    *,
    dongle_serial: str,
    inverter_serial: str,
    ota_func: OTAFunction,
    body: bytes,
    protocol_version: int = 2,
    unit_addr: int = 1,
    inner_addr: int = 0,
) -> bytes:
    """Wrap an OTA body in the verified dongle envelope with trailing Modbus CRC-16."""
    dongle_bytes = _encode_serial10(dongle_serial, "dongle_serial")
    inv_bytes = _encode_serial10(inverter_serial, "inverter_serial")

    inner_without_crc = bytes([inner_addr & 0xFF, int(ota_func)]) + inv_bytes + body
    crc = compute_crc16(inner_without_crc)
    inner_with_crc = inner_without_crc + crc.to_bytes(2, "little")

    data_len = len(inner_with_crc)
    # Remaining length after byte 6: unit(1) + tcp_func(1) + dongle(10) + data_len(2) + data
    remaining_len = 14 + data_len
    header = (
        PACKET_PREFIX
        + struct.pack("<HHBB", protocol_version, remaining_len, unit_addr, TCP_FUNC_TRANSLATED)
        + dongle_bytes
        + struct.pack("<H", data_len)
    )
    return header + inner_with_crc


def encode_ota_init_frame(frame: OTAInitFrame) -> bytes:
    """Encode a ``0x21`` OTA init frame (4B tag + chunk_count LE16 + portal_crc32 LE32)."""
    if len(frame.tag) != 4:
        raise ValueError(f"OTA init tag must be exactly 4 bytes, got {len(frame.tag)}")
    if not 0 <= frame.chunk_count <= 0xFFFF:
        raise ValueError(f"chunk_count {frame.chunk_count} out of uint16 range")
    if not 0 <= frame.portal_crc32 <= 0xFFFFFFFF:
        raise ValueError(f"portal_crc32 0x{frame.portal_crc32:X} out of uint32 range")
    body = frame.tag + struct.pack("<HI", frame.chunk_count, frame.portal_crc32)
    return encode_ota_envelope(
        dongle_serial=frame.dongle_serial,
        inverter_serial=frame.inverter_serial,
        ota_func=OTAFunction.INIT,
        body=body,
        protocol_version=frame.protocol_version,
        inner_addr=frame.inner_addr,
    )


def decode_ota_init_frame(raw: bytes) -> OTAInitFrame:
    """Decode and CRC-verify a ``0x21`` OTA init frame."""
    if len(raw) < _PAYLOAD_OFFSET + 10 + 2:
        raise ValueError(f"OTA init frame too short ({len(raw)} bytes)")
    if not validate_ota_frame_crc(raw):
        raise ValueError("OTA init frame failed Modbus CRC-16 check over bytes[20:-2]")
    if raw[7] != TCP_FUNC_TRANSLATED:
        raise ValueError(f"Unexpected TCP function 0x{raw[7]:02X}")
    if raw[21] != OTAFunction.INIT:
        raise ValueError(f"Expected OTA function 0x21, got 0x{raw[21]:02X}")

    protocol_version = int.from_bytes(raw[2:4], "little")
    dongle_serial = raw[8:18].decode("ascii")
    inner_addr = raw[20]
    inverter_serial = raw[22:32].decode("ascii")
    body = raw[_PAYLOAD_OFFSET:-2]
    if len(body) != 10:
        raise ValueError(f"Expected 10-byte 0x21 init body, got {len(body)} bytes")
    tag = body[:4]
    chunk_count, portal_crc32 = struct.unpack_from("<HI", body, 4)
    return OTAInitFrame(
        dongle_serial=dongle_serial,
        inverter_serial=inverter_serial,
        portal_crc32=portal_crc32,
        tag=tag,
        chunk_count=chunk_count,
        protocol_version=protocol_version,
        inner_addr=inner_addr,
    )


def encode_ota_finish_frame(frame: OTAFinishFrame) -> bytes:
    """Encode a ``0x23`` OTA finish frame (0x02 + chunk_count LE16 + portal_crc32 LE32)."""
    if not 0 <= frame.chunk_count <= 0xFFFF:
        raise ValueError(f"chunk_count {frame.chunk_count} out of uint16 range")
    if not 0 <= frame.portal_crc32 <= 0xFFFFFFFF:
        raise ValueError(f"portal_crc32 0x{frame.portal_crc32:X} out of uint32 range")
    body = struct.pack("<BHI", frame.marker & 0xFF, frame.chunk_count, frame.portal_crc32)
    return encode_ota_envelope(
        dongle_serial=frame.dongle_serial,
        inverter_serial=frame.inverter_serial,
        ota_func=OTAFunction.FINISH,
        body=body,
        protocol_version=frame.protocol_version,
        inner_addr=frame.inner_addr,
    )


def decode_ota_finish_frame(raw: bytes) -> OTAFinishFrame:
    """Decode and CRC-verify a ``0x23`` OTA finish frame."""
    if len(raw) < _PAYLOAD_OFFSET + 7 + 2:
        raise ValueError(f"OTA finish frame too short ({len(raw)} bytes)")
    if not validate_ota_frame_crc(raw):
        raise ValueError("OTA finish frame failed Modbus CRC-16 check over bytes[20:-2]")
    if raw[7] != TCP_FUNC_TRANSLATED:
        raise ValueError(f"Unexpected TCP function 0x{raw[7]:02X}")
    if raw[21] != OTAFunction.FINISH:
        raise ValueError(f"Expected OTA function 0x23, got 0x{raw[21]:02X}")

    protocol_version = int.from_bytes(raw[2:4], "little")
    dongle_serial = raw[8:18].decode("ascii")
    inner_addr = raw[20]
    inverter_serial = raw[22:32].decode("ascii")
    body = raw[_PAYLOAD_OFFSET:-2]
    if len(body) != 7:
        raise ValueError(f"Expected 7-byte 0x23 finish body, got {len(body)} bytes")
    marker, chunk_count, portal_crc32 = struct.unpack_from("<BHI", body, 0)
    return OTAFinishFrame(
        dongle_serial=dongle_serial,
        inverter_serial=inverter_serial,
        chunk_count=chunk_count,
        portal_crc32=portal_crc32,
        marker=marker,
        protocol_version=protocol_version,
        inner_addr=inner_addr,
    )


def encode_ota_data_frame(frame: OTADataFrame) -> bytes:
    """Encode a ``0x22`` OTA data chunk frame with exact verified field layout."""
    if not 0 <= frame.seq <= 0xFFFF:
        raise ValueError(f"OTA sequence {frame.seq} out of uint16 range")
    if not 0 <= frame.address <= 0xFFFFFFFF:
        raise ValueError(f"OTA flash address 0x{frame.address:X} out of uint32 range")
    length_with_addr = 4 + len(frame.payload)
    if length_with_addr > 0xFFFF:
        raise ValueError(f"OTA chunk too large ({len(frame.payload)} bytes)")

    body = (
        struct.pack(
            "<HBHI",
            frame.seq,
            int(frame.component_type),
            length_with_addr,
            frame.address,
        )
        + frame.payload
    )
    return encode_ota_envelope(
        dongle_serial=frame.dongle_serial,
        inverter_serial=frame.inverter_serial,
        ota_func=OTAFunction.DATA,
        body=body,
        protocol_version=frame.protocol_version,
        inner_addr=frame.inner_addr,
    )


def decode_ota_data_frame(raw: bytes) -> OTADataFrame:
    """Decode and CRC-verify a ``0x22`` OTA data chunk frame."""
    if len(raw) < _PAYLOAD_OFFSET + _DATA_SUBHEADER_LEN + 2:
        raise ValueError(f"OTA data frame too short ({len(raw)} bytes)")
    if not validate_ota_frame_crc(raw):
        raise ValueError("OTA data frame failed Modbus CRC-16 check over bytes[20:-2]")
    if raw[7] != TCP_FUNC_TRANSLATED:
        raise ValueError(f"Unexpected TCP function 0x{raw[7]:02X}")
    if raw[21] != OTAFunction.DATA:
        raise ValueError(f"Expected OTA function 0x22, got 0x{raw[21]:02X}")

    protocol_version = int.from_bytes(raw[2:4], "little")
    dongle_serial = raw[8:18].decode("ascii")
    inner_addr = raw[20]
    inverter_serial = raw[22:32].decode("ascii")

    seq, comp_raw, length_with_addr, address = struct.unpack_from("<HBHI", raw, _PAYLOAD_OFFSET)
    payload = raw[_PAYLOAD_OFFSET + _DATA_SUBHEADER_LEN : -2]
    if length_with_addr != 4 + len(payload):
        raise ValueError(
            f"OTA length mismatch: header declares {length_with_addr} "
            f"(4 + {length_with_addr - 4}), actual payload is {len(payload)} bytes"
        )
    return OTADataFrame(
        dongle_serial=dongle_serial,
        inverter_serial=inverter_serial,
        seq=seq,
        component_type=OTAComponentType(comp_raw),
        address=address,
        payload=payload,
        protocol_version=protocol_version,
        inner_addr=inner_addr,
    )


def verify_image_sha256(payload: bytes, expected_sha256: str) -> bool:
    """Verify a clean firmware payload against a catalog SHA-256 hex digest."""
    actual = hashlib.sha256(payload).hexdigest().lower()
    return actual == expected_sha256.strip().lower()
