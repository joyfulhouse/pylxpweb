"""Regression tests for serial register redaction across all CLI formatters."""

from __future__ import annotations

import csv
import io
import json
from datetime import datetime

from pylxpweb.cli.collectors.base import CollectionResult, ComparisonResult, RegisterMismatch
from pylxpweb.cli.formatters.base import DiagnosticData
from pylxpweb.cli.formatters.binary import BinaryFormatter, BinaryReader
from pylxpweb.cli.formatters.csv_fmt import CSVFormatter
from pylxpweb.cli.formatters.json_fmt import JSONFormatter
from pylxpweb.cli.formatters.markdown import MarkdownFormatter
from pylxpweb.cli.utils.serial_detect import detect_serial_from_registers

INVERTER_SERIAL = "CE12345678"
BATTERY_SERIAL = "BAT9876543210000"


def _encode_ascii_registers(
    text: str, start_addr: int, *, little_endian: bool = False
) -> dict[int, int]:
    """Encode an ASCII string into 16-bit Modbus register words."""
    padded = text.encode("ascii")
    if len(padded) % 2:
        padded += b"\x00"
    result: dict[int, int] = {}
    for i in range(len(padded) // 2):
        b0, b1 = padded[2 * i], padded[2 * i + 1]
        result[start_addr + i] = (b0 | (b1 << 8)) if little_endian else ((b0 << 8) | b1)
    return result


def _decode_ascii_registers(
    registers: dict[int, int], start_addr: int, count: int, *, little_endian: bool = False
) -> str:
    """Decode consecutive 16-bit Modbus register words to ASCII."""
    chars: list[str] = []
    for addr in range(start_addr, start_addr + count):
        val = registers.get(addr, 0)
        hi = (val >> 8) & 0xFF
        lo = val & 0xFF
        first, second = (lo, hi) if little_endian else (hi, lo)
        if first:
            chars.append(chr(first))
        if second:
            chars.append(chr(second))
    return "".join(chars)


def _make_diagnostic_data() -> DiagnosticData:
    """Create DiagnosticData containing inverter and battery serial register words."""
    holding_serial = _encode_ascii_registers(INVERTER_SERIAL, 2)
    input_serial = _encode_ascii_registers(INVERTER_SERIAL, 115)
    # Battery slot 0 serial registers: 5002 + 0*30 + 17..24 = 5019..5026
    bat0_serial = _encode_ascii_registers(BATTERY_SERIAL, 5019, little_endian=True)
    # Battery slot 1 serial registers: 5002 + 1*30 + 17..24 = 5049..5056
    bat1_serial = _encode_ascii_registers("BAT1122334455667", 5049, little_endian=True)

    input_regs = {0: 100, 1: 200, **input_serial, **bat0_serial, **bat1_serial}
    holding_regs = {0: 50, 1: 75, **holding_serial}

    ts = datetime(2026, 1, 25, 12, 0, 0)
    collection = CollectionResult(
        source="modbus",
        timestamp=ts,
        serial_number=INVERTER_SERIAL,
        firmware_version="FAAB-2525",
        input_registers=input_regs,
        holding_registers=holding_regs,
    )
    comparison = ComparisonResult(
        sources=["modbus", "dongle"],
        timestamp=ts,
        input_mismatches=[
            RegisterMismatch(
                register_type="input",
                address=115,
                source_a="modbus",
                value_a=input_serial[115],
                source_b="dongle",
                value_b=0x4142,
            ),
            RegisterMismatch(
                register_type="input",
                address=0,
                source_a="modbus",
                value_a=100,
                source_b="dongle",
                value_b=101,
            ),
        ],
        holding_mismatches=[
            RegisterMismatch(
                register_type="holding",
                address=2,
                source_a="modbus",
                value_a=holding_serial[2],
                source_b="dongle",
                value_b=0x4344,
            ),
        ],
        input_match_count=10,
        holding_match_count=5,
    )
    return DiagnosticData(
        collections=[collection],
        comparison=comparison,
        timestamp=ts,
    )


class TestRegisterSanitization:
    """Verify raw serial register words are redacted when sanitization is enabled."""

    def test_json_formatter_redacts_serial_registers(self) -> None:
        """JSON formatter masks H2-H6, I115-I119, battery 5000+ serials, and mismatches."""
        data = _make_diagnostic_data()
        parsed = json.loads(JSONFormatter(sanitize=True).format(data))

        coll = parsed["collections"][0]
        input_regs = {int(k): v for k, v in coll["input_registers"].items()}
        holding_regs = {int(k): v for k, v in coll["holding_registers"].items()}

        assert detect_serial_from_registers(input_regs) is None
        assert _decode_ascii_registers(holding_regs, 2, 5) == ""
        assert _decode_ascii_registers(input_regs, 115, 5) == ""
        assert _decode_ascii_registers(input_regs, 5019, 8, little_endian=True) == ""
        assert _decode_ascii_registers(input_regs, 5049, 8, little_endian=True) == ""
        # Non-serial registers remain intact
        assert input_regs[0] == 100
        assert input_regs[1] == 200
        assert holding_regs[0] == 50
        assert holding_regs[1] == 75
        # Comparison mismatches on serial registers are also redacted
        in_mm = {m["address"]: m for m in parsed["comparison"]["input_mismatches"]}
        assert in_mm[115]["value_a"] == 0
        assert in_mm[115]["value_b"] == 0
        assert in_mm[0]["value_a"] == 100
        assert in_mm[0]["value_b"] == 101
        hold_mm = {m["address"]: m for m in parsed["comparison"]["holding_mismatches"]}
        assert hold_mm[2]["value_a"] == 0
        assert hold_mm[2]["value_b"] == 0

    def test_json_formatter_preserves_registers_when_unsanitized(self) -> None:
        """JSON formatter keeps raw serial registers when sanitize=False."""
        data = _make_diagnostic_data()
        parsed = json.loads(JSONFormatter(sanitize=False).format(data))

        coll = parsed["collections"][0]
        input_regs = {int(k): v for k, v in coll["input_registers"].items()}
        holding_regs = {int(k): v for k, v in coll["holding_registers"].items()}

        assert detect_serial_from_registers(input_regs) == INVERTER_SERIAL
        assert _decode_ascii_registers(holding_regs, 2, 5) == INVERTER_SERIAL
        assert _decode_ascii_registers(input_regs, 5019, 8, little_endian=True) == BATTERY_SERIAL

    def test_csv_formatter_redacts_serial_registers(self) -> None:
        """CSV formatter masks H2-H6, I115-I119, and battery serial registers."""
        data = _make_diagnostic_data()
        output = CSVFormatter(sanitize=True).format(data)

        input_regs: dict[int, int] = {}
        holding_regs: dict[int, int] = {}
        reader = csv.reader(io.StringIO(output))
        for row in reader:
            if not row or row[0].startswith("#") or row[0] == "register_type":
                continue
            reg_type, addr_str, val_str = row[0], row[1], row[2]
            if reg_type == "input":
                input_regs[int(addr_str)] = int(val_str)
            elif reg_type == "holding":
                holding_regs[int(addr_str)] = int(val_str)

        assert detect_serial_from_registers(input_regs) is None
        assert _decode_ascii_registers(holding_regs, 2, 5) == ""
        assert _decode_ascii_registers(input_regs, 115, 5) == ""
        assert _decode_ascii_registers(input_regs, 5019, 8, little_endian=True) == ""
        assert _decode_ascii_registers(input_regs, 5049, 8, little_endian=True) == ""
        assert input_regs[0] == 100
        assert holding_regs[0] == 50

    def test_markdown_formatter_redacts_serial_registers(self) -> None:
        """Markdown formatter masks serial register words in tables and mismatches."""
        data = _make_diagnostic_data()
        output = MarkdownFormatter(sanitize=True, max_registers_per_table=500).format(data)

        # Raw encoded words for "CE" (0x4345 / 17221) and "BA" (0x4142 / 16706) must not appear
        assert "0x4345" not in output
        assert "17221" not in output
        assert "0x4142" not in output
        assert "16706" not in output
        # Non-serial register values still present
        assert "| 0 | 100 | 0x0064 |" in output
        assert "| 0 | 50 | 0x0032 |" in output

    def test_binary_formatter_redacts_serial_registers(self) -> None:
        """Binary formatter masks H2-H6, I115-I119, and battery serial registers."""
        data = _make_diagnostic_data()
        raw = BinaryFormatter(sanitize=True).format(data)
        parsed = BinaryReader().parse(raw)

        collections = parsed["collections"]
        assert isinstance(collections, list)
        coll = collections[0]
        assert isinstance(coll, dict)
        input_regs = coll["input_registers"]
        holding_regs = coll["holding_registers"]
        assert isinstance(input_regs, dict)
        assert isinstance(holding_regs, dict)

        assert detect_serial_from_registers(input_regs) is None
        assert _decode_ascii_registers(holding_regs, 2, 5) == ""
        assert _decode_ascii_registers(input_regs, 115, 5) == ""
        assert _decode_ascii_registers(input_regs, 5019, 8, little_endian=True) == ""
        assert _decode_ascii_registers(input_regs, 5049, 8, little_endian=True) == ""
        assert input_regs[0] == 100
        assert holding_regs[0] == 50
