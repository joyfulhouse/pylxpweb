"""Sanitization utilities for masking sensitive data.

Provides deterministic sanitization that replaces sensitive portions
with realistic-looking characters while preserving format validity.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from collections.abc import Iterable
from typing import Literal

from pylxpweb.registers.battery import (
    BATTERY_BASE_ADDRESS,
    BATTERY_MAX_COUNT,
    BATTERY_REGISTER_COUNT,
)
from pylxpweb.transports._register_readers import (
    SERIAL_NUMBER_HOLDING_START_REGISTER,
    SERIAL_NUMBER_REGISTER_COUNT,
    SERIAL_NUMBER_START_REGISTER,
)

# Battery serial number occupies offsets 17-24 (8 registers, 2 ASCII chars each)
# within each 30-register battery slot starting at BATTERY_BASE_ADDRESS (5002).
_BATTERY_SERIAL_OFFSET_START = 17
_BATTERY_SERIAL_REGISTER_COUNT = 8

SENSITIVE_HOLDING_REGISTERS: frozenset[int] = frozenset(
    range(
        SERIAL_NUMBER_HOLDING_START_REGISTER,
        SERIAL_NUMBER_HOLDING_START_REGISTER + SERIAL_NUMBER_REGISTER_COUNT,
    )
)

SENSITIVE_INPUT_REGISTERS: frozenset[int] = frozenset(
    range(
        SERIAL_NUMBER_START_REGISTER,
        SERIAL_NUMBER_START_REGISTER + SERIAL_NUMBER_REGISTER_COUNT,
    )
) | frozenset(
    BATTERY_BASE_ADDRESS + slot * BATTERY_REGISTER_COUNT + offset
    for slot in range(BATTERY_MAX_COUNT)
    for offset in range(
        _BATTERY_SERIAL_OFFSET_START,
        _BATTERY_SERIAL_OFFSET_START + _BATTERY_SERIAL_REGISTER_COUNT,
    )
)


# The replacement of a serial number differs in each run. Without this, anyone could try
# all serial numbers with the visible characters until one gives the same replacement.
_SALT = secrets.token_bytes(16)

# What an error message may contain besides a serial number that is spelled out.
_HIDDEN_IN_TEXT = (
    # The portal's whole answer
    (re.compile(r"\{.*\}", re.DOTALL), "{...}"),
    # A serial number that was damaged on the way
    (
        re.compile(r"((?:Unparseable response serial|Response serial mismatch:) ).*?(?= \(|$)"),
        r"\1***",
    ),
    # Raw frames, as hex or base64
    (re.compile(r"(?<![0-9A-Za-z+=])(?=[A-Za-z+=]*[0-9])[0-9A-Za-z+=]{24,}"), "..."),
)
# Serial numbers have 10 characters or more, with some digits.
_SERIAL_IN_TEXT = r"(?<![0-9A-Za-z])(?=(?:[A-Za-z]*[0-9]){2})[0-9A-Za-z]{10,}(?![0-9A-Za-z])"


def sanitize_serial(serial: str, enabled: bool = True) -> str:
    """Mask serial number with realistic-looking replacement characters.

    Replaces the middle portion of a serial number with
    pseudo-random alphanumeric characters, keeping the first 2 and last 2
    characters. In one run, the same input gives the same output, so sanitized
    values remain consistent across outputs. Another run gives another output.

    Args:
        serial: Serial number to sanitize
        enabled: Whether sanitization is enabled (if False, returns unchanged)

    Returns:
        Sanitized serial number like "CE93847560" (if original was "CE12345678")

    Examples:
        >>> sanitize_serial("CE12345678")
        'CE93847560'
        >>> sanitize_serial("CE12345678", enabled=False)
        'CE12345678'
        >>> sanitize_serial("AB")  # Too short
        'AB'
    """
    if not enabled or not serial or len(serial) < 4:
        return serial

    # Keep first 2 and last 2 characters
    prefix = serial[:2]
    suffix = serial[-2:]
    middle_len = len(serial) - 4

    if middle_len <= 0:
        return serial

    # Generate deterministic replacement using hash of original
    # This ensures same serial always produces same sanitized output
    replacement = _generate_replacement(serial, middle_len)

    return f"{prefix}{replacement}{suffix}"


def sanitize_username(username: str, enabled: bool = True) -> str:
    """Mask username while preserving some recognizability.

    Args:
        username: Username/email to sanitize
        enabled: Whether sanitization is enabled

    Returns:
        Sanitized username like "use***er" or "***" if too short
    """
    if not enabled:
        return username
    if not username or len(username) <= 5:
        return "***"
    return f"{username[:3]}***{username[-2:]}"


def _generate_replacement(original: str, length: int) -> str:
    """Generate deterministic replacement characters from original string.

    Uses SHA-256 hash of the original to generate pseudo-random but
    deterministic alphanumeric characters.

    Args:
        original: Original string to derive replacement from
        length: Number of replacement characters needed

    Returns:
        String of alphanumeric replacement characters
    """
    # Characters that look like valid serial number content
    # Mix of uppercase letters and digits
    charset = "0123456789ABCDEFGHJKLMNPQRSTUVWXYZ"  # Excluding I, O to avoid confusion

    # Hash the original serial to get deterministic bytes
    hash_bytes = hashlib.sha256(_SALT + original.encode("utf-8")).digest()

    # Convert hash bytes to replacement characters
    result = []
    for i in range(length):
        # Use modulo to wrap around hash bytes if needed
        byte_idx = i % len(hash_bytes)
        char_idx = hash_bytes[byte_idx] % len(charset)
        result.append(charset[char_idx])

    return "".join(result)


def sanitize_register_value(
    address: int,
    value: int,
    register_type: Literal["input", "holding"],
    enabled: bool = True,
) -> int:
    """Zero a raw Modbus register word if it holds serial number characters.

    Redacts inverter serial words (holding 2-6, input 115-119) and individual
    battery module serial words (input 5002+ slot offsets 17-24) when
    sanitization is enabled.

    Args:
        address: Modbus register address
        value: Raw 16-bit register word
        register_type: Register bank ("input" or "holding")
        enabled: Whether sanitization is enabled

    Returns:
        0 if the register is sensitive and sanitization is enabled, else value
    """
    if not enabled:
        return value
    sensitive = (
        SENSITIVE_INPUT_REGISTERS if register_type == "input" else SENSITIVE_HOLDING_REGISTERS
    )
    return 0 if address in sensitive else value


def sanitize_registers(
    registers: dict[int, int],
    register_type: Literal["input", "holding"],
    enabled: bool = True,
) -> dict[int, int]:
    """Return register mapping with raw serial number register words zeroed.

    Args:
        registers: Mapping of Modbus register address to raw 16-bit word
        register_type: Register bank ("input" or "holding")
        enabled: Whether sanitization is enabled

    Returns:
        Sanitized copy of registers (or original mapping if disabled)
    """
    if not enabled:
        return registers
    sensitive = (
        SENSITIVE_INPUT_REGISTERS if register_type == "input" else SENSITIVE_HOLDING_REGISTERS
    )
    return {addr: (0 if addr in sensitive else val) for addr, val in registers.items()}


def sanitize_text(text: str, serials: Iterable[str] = (), enabled: bool = True) -> str:
    """Mask serial numbers inside free text, such as an error message or a host name.

    Args:
        text: Text that may contain serial numbers
        serials: Known serial numbers, masked whatever their format
        enabled: Whether sanitization is enabled

    Returns:
        Text without raw data. The known serials, and anything else that looks like a
        serial number, are masked as sanitize_serial() does.
    """
    if not enabled:
        return text
    for pattern, replacement in _HIDDEN_IN_TEXT:
        text = pattern.sub(replacement, text)
    # One pass, so that a masked serial is not masked again.
    known = sorted({serial for serial in serials if len(serial) > 4}, key=len, reverse=True)
    either = "|".join([*(re.escape(serial) for serial in known), _SERIAL_IN_TEXT])
    return re.sub(either, lambda match: sanitize_serial(match.group()), text)
