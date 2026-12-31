"""The battery probe and error messages must not reveal serial numbers."""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

import pytest

from pylxpweb.cli import collectors, modbus_diag
from pylxpweb.cli.collectors.base import CollectionResult
from pylxpweb.cli.formatters.base import DiagnosticData
from pylxpweb.cli.formatters.json_fmt import JSONFormatter
from pylxpweb.cli.formatters.markdown import MarkdownFormatter
from pylxpweb.cli.utils.github import generate_issue_body
from pylxpweb.cli.utils.sanitize import sanitize_serial, sanitize_text

INVERTER_SERIAL = "CE12345678"
OTHER_SERIAL = "43940T9876"
BATTERY_SERIAL = "BAT9876543210001"
SERIAL_WORDS = [
    BATTERY_SERIAL.encode()[i] | (BATTERY_SERIAL.encode()[i + 1] << 8) for i in range(0, 16, 2)
]


class _FakeTransport:
    """Answers register 96 and one battery slot; every third battery read fails."""

    def __init__(self) -> None:
        self.battery_reads = 0

    async def _read_input_registers(self, start: int, count: int) -> list[int]:
        if start == 96:
            return [1]
        if start == 5000:
            return [0, 0]
        self.battery_reads += 1
        if self.battery_reads == 3:
            raise RuntimeError(f"[{INVERTER_SERIAL}] Socket error, answer from '{OTHER_SERIAL}'")
        slot = [0xC003, 0, 0, 0, 0, 0, 5327, 0, 0x6446] + [0] * 8 + SERIAL_WORDS + [0] * 5
        return (slot + [0] * 90)[:count]


class _FakeCollector:
    def __init__(self, **_: object) -> None:
        self._transport = _FakeTransport()

    async def connect(self) -> None: ...

    async def disconnect(self) -> None: ...

    async def detect_serial(self) -> str:
        return INVERTER_SERIAL


async def _probe(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *options: str) -> tuple[str, str]:
    monkeypatch.setattr(collectors, "ModbusCollector", _FakeCollector)
    args = modbus_diag.create_parser().parse_args(
        ["--host", "192.0.2.1", "--battery-probe", "--battery-iterations", "3", *options]
        + ["--battery-delay", "0", "--output-dir", str(tmp_path), "--transport", "modbus"]
    )
    args.port = 502
    assert await modbus_diag.run_battery_probe(args) == 0
    (file,) = tmp_path.iterdir()
    return file.name, file.read_text()


async def test_probe_masks_serials(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """No serial is left in the file, its name or the console, as text or raw words."""
    name, text = await _probe(monkeypatch, tmp_path)
    output = name + text + capsys.readouterr().out

    for serial in (INVERTER_SERIAL, OTHER_SERIAL, BATTERY_SERIAL):
        assert serial not in output
        assert serial[2:-2] not in output
    for word in SERIAL_WORDS:
        assert f"0x{word:04X}" not in output
    # What the probe is for still works
    assert sanitize_serial(BATTERY_SERIAL) in text
    assert "Unique serials seen: 1" in text
    assert "V=53.27 SoC=70% SoH=100% pos=49" in text
    assert "Read failed at reg 5002" in text


async def test_probe_keeps_serials_without_sanitizing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """--no-sanitize writes them unchanged."""
    name, text = await _probe(monkeypatch, tmp_path, "--no-sanitize")
    assert INVERTER_SERIAL in name
    assert BATTERY_SERIAL in text
    assert f"0x{SERIAL_WORDS[0]:04X}" in text


@pytest.mark.parametrize("formatter", [JSONFormatter, MarkdownFormatter])
def test_error_messages_are_masked(
    formatter: type[JSONFormatter] | type[MarkdownFormatter],
) -> None:
    """The dongle transport puts serials into its error messages."""
    now = datetime(2026, 1, 25)
    error = f"[{INVERTER_SERIAL}] Unparseable response serial '{OTHER_SERIAL}'"
    collection = CollectionResult(
        source="dongle",
        timestamp=now,
        serial_number=INVERTER_SERIAL,
        firmware_version="FAAB-2525",
        input_registers={},
        holding_registers={},
        errors=[error],
    )
    data = DiagnosticData(collections=[collection], comparison=None, timestamp=now)

    masked = formatter(sanitize=True).format(data)
    assert INVERTER_SERIAL not in masked
    assert OTHER_SERIAL not in masked
    assert "Unparseable response serial" in masked
    assert error in formatter(sanitize=False).format(data)

    body = generate_issue_body(data)
    assert INVERTER_SERIAL not in body
    assert OTHER_SERIAL not in body
    assert error in generate_issue_body(data, sanitize=False)


def test_sanitize_text_leaves_other_words() -> None:
    """Only serials change, also one with an unusual format."""
    text = "Error reading input registers 5000-5124: TIMEOUT after 3 retries at 1735603200"
    # A Unix time has 10 digits, so it is masked too. That is the safe side.
    assert re.sub(r"17\S{6}00$", "1735603200", sanitize_text(text)) == text
    assert "abc-12345" not in sanitize_text("no answer from abc-12345", ["abc-12345"])
    assert json.dumps(sanitize_text(f"x{INVERTER_SERIAL}")) == f'"x{INVERTER_SERIAL}"'
