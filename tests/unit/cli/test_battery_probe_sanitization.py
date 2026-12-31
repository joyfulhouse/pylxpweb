"""The battery probe and error messages must not reveal serial numbers."""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

import pytest

from pylxpweb.cli import collectors, modbus_diag
from pylxpweb.cli.collectors.base import CollectionResult, compare_collections
from pylxpweb.cli.formatters.base import DiagnosticData
from pylxpweb.cli.formatters.csv_fmt import CSVFormatter
from pylxpweb.cli.formatters.json_fmt import JSONFormatter
from pylxpweb.cli.formatters.markdown import MarkdownFormatter
from pylxpweb.cli.utils.github import generate_issue_body
from pylxpweb.cli.utils.sanitize import sanitize_text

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
    assert "serial='battery 1 (16 characters)'" in text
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


@pytest.mark.parametrize(
    ("text", "hidden"),
    [
        # Without four digits in a row, in lower case, and as part of a host name
        ("[1A2B3C4D5E] Timeout", "1A2B3C4D5E"),
        ("[ce12a45b78] Timeout", "ce12a45b78"),
        ("Cannot connect to BA12345678.local:8000", "BA12345678"),
        ("Cannot connect to dongle-ba12345678.lan", "ba12345678"),
        ("batterySn=BAT9876543210001", BATTERY_SERIAL),
        # Damaged on the way, so it doesn't look like one
        ("Unparseable response serial 'CE1234567\\x01' (func=0x04)", "CE1234567"),
        ("Response serial mismatch: expected CE12345678, got CE1234 56 (func=0x04)", "CE1234"),
        # Raw data
        ("Raw response: a11a05000d0043453132333435363738ffff", "43453132333435363738"),
        ("Full response: {'success': False, 'valueFrame': 'Q0UxMjM0NTY3OA=='}", "Q0UxMjM0"),
        ("Bad frame Q0UxMjM0NTY3OENFMTIzNDU2Nzg=", "Q0UxMjM0"),
    ],
)
def test_sanitize_text_hides(text: str, hidden: str) -> None:
    masked = sanitize_text(text)
    assert hidden not in masked
    assert hidden[2:-2] not in masked
    assert sanitize_text(text, enabled=False) == text


def test_sanitize_text_leaves_other_words() -> None:
    """Error messages stay readable, and addresses stay as they are."""
    for text in (
        "Error reading input registers 5000-5124: TIMEOUT after 3 retries",
        "CRC verification failed: computed 0x1A2B, received 0x3C4D",
        "Cannot connect to 192.168.100.123:8000",
        "https://monitor.eg4electronics.com/WManage/api/inverter/getInverterRuntime",
    ):
        assert sanitize_text(text) == text
    assert "abc-12345" not in sanitize_text("no answer from abc-12345", ["abc-12345"])


def test_partial_battery_serials_do_not_add_up() -> None:
    """Each short read would show other characters at its end."""
    labels: dict[str, str] = {}
    shown = ""
    for count in range(1, 9):
        slot = {5002: 0xC003, **dict(enumerate(SERIAL_WORDS[:count], 5019))}
        detail, serial, _, dump = modbus_diag._parse_battery_slot(slot, 5002, labels)
        shown += detail.split("serial=")[1] + serial + dump
    assert len(labels) == 8
    for start in range(len(BATTERY_SERIAL) - 2):
        assert BATTERY_SERIAL[start : start + 3] not in shown.replace("0x0000", "")


def test_log_messages_are_masked(capsys: pytest.CaptureFixture[str]) -> None:
    """The dongle transport logs a damaged answer with both serials."""
    options = ["--host", "192.0.2.1", "--serial", INVERTER_SERIAL]
    root = logging.getLogger()
    before = root.handlers[:]
    frame = f"\x01{OTHER_SERIAL}{INVERTER_SERIAL}".encode().hex()
    try:
        root.handlers.clear()
        modbus_diag._mask_log_output(modbus_diag.create_parser().parse_args(options))
        logging.getLogger("pylxpweb.transports.dongle").warning(
            "[%s] CRC mismatch. Raw response: %s", INVERTER_SERIAL, frame
        )
        output = capsys.readouterr().err
        assert "CRC mismatch" in output
        assert INVERTER_SERIAL not in output
        assert INVERTER_SERIAL.encode().hex() not in output

        root.handlers.clear()
        options.append("--no-sanitize")
        modbus_diag._mask_log_output(modbus_diag.create_parser().parse_args(options))
        assert not root.handlers  # Python's own output, as before
    finally:
        root.handlers[:] = before


@pytest.mark.parametrize("formatter", [JSONFormatter, MarkdownFormatter])
def test_host_names_are_masked(
    formatter: type[JSONFormatter] | type[MarkdownFormatter],
) -> None:
    """Some routers use the dongle's serial as its host name."""
    now = datetime(2026, 1, 25)
    host = f"{OTHER_SERIAL}.local"
    collection = CollectionResult(
        source="dongle",
        timestamp=now,
        serial_number=INVERTER_SERIAL,
        connection_params={"host": host, "port": 8000, "dongle_serial": OTHER_SERIAL},
    )
    data = DiagnosticData(collections=[collection], metadata={"host": host}, timestamp=now)
    assert OTHER_SERIAL not in formatter(sanitize=True).format(data)
    assert host in formatter(sanitize=False).format(data)


def test_masked_registers_still_show_a_difference() -> None:
    now = datetime(2026, 1, 25)
    data = DiagnosticData(
        collections=[
            CollectionResult(
                source=source, timestamp=now, serial_number="", holding_registers={3: value}
            )
            for source, value in (("modbus", 0x3231), ("cloud", 0x3837))
        ],
        timestamp=now,
    )
    assert "holding,3,0,0x0000,0,0x0000,false" in CSVFormatter().format(data)
    assert "| 3 | 0 | 0 | **No** |" in MarkdownFormatter().format(data)


def test_issue_text_does_not_reveal_serial_registers() -> None:
    """Its mismatch table showed three words of each serial, the rest is not masked."""
    now = datetime(2026, 1, 25)

    def collect(source: str, serial: str) -> CollectionResult:
        words = [int.from_bytes(serial[i : i + 2].encode(), "little") for i in range(0, 10, 2)]
        return CollectionResult(
            source=source,
            timestamp=now,
            serial_number=serial,
            firmware_version="FAAB-2525",
            input_registers=dict(enumerate(words, 115)),
            holding_registers={**dict(enumerate(words, 2)), 64: len(source)},
        )

    first, second = collect("modbus", INVERTER_SERIAL), collect("cloud", "CE87654378")
    data = DiagnosticData(
        collections=[first, second],
        comparison=compare_collections(first, second),
        timestamp=now,
    )
    raw = {str(value) for result in (first, second) for value in result.input_registers.values()}

    def cells(text: str) -> set[str]:
        return {cell.strip() for line in text.splitlines() for cell in line.split("|")}

    assert not raw & cells(generate_issue_body(data))
    assert raw & cells(generate_issue_body(data, sanitize=False))


class _FullCollector(_FakeCollector):
    async def collect(self, **_: object) -> CollectionResult:
        words = [
            int.from_bytes(INVERTER_SERIAL[i : i + 2].encode(), "little") for i in range(0, 10, 2)
        ]
        return CollectionResult(
            source="modbus",
            timestamp=datetime(2026, 1, 25),
            serial_number=INVERTER_SERIAL,
            firmware_version="FAAB-2525",
            input_registers=dict(enumerate(words, 115)),
            holding_registers=dict(enumerate(words, 2)),
            errors=[f"[{INVERTER_SERIAL}] Socket error"],
        )


class _FailingCollector(_FakeCollector):
    async def connect(self) -> None:
        raise RuntimeError(f"[{INVERTER_SERIAL}] Socket error")


@pytest.mark.parametrize("sanitize", [True, False])
async def test_a_normal_run_masks_the_console(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    sanitize: bool,
) -> None:
    """People paste the console output into issues."""
    monkeypatch.setattr(collectors, "ModbusCollector", _FullCollector)
    monkeypatch.setattr(collectors, "DongleCollector", _FailingCollector)
    args = modbus_diag.create_parser().parse_args(
        ["--host", "192.0.2.1", "--transport", "both", "--dongle-serial", OTHER_SERIAL]
        + ["--output-dir", str(tmp_path), *([] if sanitize else ["--no-sanitize"])]
    )
    args.port = 502
    assert await modbus_diag.run_collection(args) == 0
    output = capsys.readouterr().out + "".join(path.name for path in tmp_path.iterdir())
    assert "Dongle collection failed" in output
    assert "Detected serial" in output
    assert (INVERTER_SERIAL in output) is not sanitize
