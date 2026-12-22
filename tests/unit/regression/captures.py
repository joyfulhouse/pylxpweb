"""Device captures for the family regression baseline.

Each file in ``devices/`` is one product line. Words listed there were read from
a real device. Every other word comes from the made-up images below and is
marked ``synthetic`` in the snapshots, so nobody mistakes it for evidence.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any

HERE = Path(__file__).parent
REPO = HERE.parents[2]

MASTER_WORDS = 850
INPUT_WORDS = 500


def _packed_time(address: int) -> int:
    """Hour in the low byte, minute in the high byte."""
    return address % 24 | (address * 7 % 60) << 8


def _made_up_holding() -> dict[int, int]:
    """Every word is nonzero and differs from its neighbours, so a moved address shows."""
    words = {address: 100 + address for address in range(MASTER_WORDS)}
    for first, last in ((68, 73), (76, 81), (84, 89), (152, 157), (209, 212), (256, 259)):
        words |= {address: _packed_time(address) for address in range(first, last + 1)}
    words |= {address: _packed_time(address) for address in range(269, 275)}
    # Bit fields: a mix of set and clear bits, so a read-modify-write that
    # loses a neighbouring bit changes the word.
    words |= {21: 0xA5C3, 110: 0x5A35, 120: 0x009A, 179: 0x96A5, 233: 0x6959}
    words |= {12: 0x0C1A, 13: 0x0B0A, 14: 0x1E05}  # clock: 2026-12-10 11:05:30
    return words


def _made_up_input() -> dict[int, int]:
    """Plausible enough to pass the corruption checks, distinct per address."""
    words = {address: 100 + address for address in range(INPUT_WORDS)}
    # High words of the 32-bit counters: 1, so word order matters and lifetime
    # energy stays below the sanity limit.
    high = (41, 43, 45, 47, 49, 51, 53, 55, 57, 59, 61, 63, 70, 126, 136, 138, 173, 225, 228, 231)
    words |= dict.fromkeys(high, 1)
    words |= {4: 532, 5: 98 << 8 | 57, 15: 5998, 23: 5997, 122: 5996}
    words |= {64: 41, 65: 42, 66: 43, 67: 24, 68: 25}
    words |= {96: 2, 97: 560, 98: 0xFF85, 101: 3352, 102: 3321, 103: 251, 104: 243, 107: 531}
    words |= {113: 0x0205, 127: 1199, 128: 1198, 193: 1201, 194: 1202}
    for slot in range(2):
        base = 5002 + 30 * slot
        block = [0xC002, 280, 560, 2000, 2010, 448, 5321 + slot, 0xFFF1 - slot, 98 << 8 | 57 + slot]
        block += [123 + slot, 251, 243, 3352, 3321, 3 | 4 << 8, 5 | 6 << 8, 0x0211]
        serial = f"BATT{slot}REGRESS00".encode()  # a shorter one is dropped as truncated
        block += [int.from_bytes(serial[i : i + 2], "little") for i in range(0, 14, 2)]
        words |= {base + offset: word for offset, word in enumerate(block)}
    return words


def _made_up_gridboss_input() -> dict[int, int]:
    words = {address: 100 + address for address in range(INPUT_WORDS)}
    words |= dict.fromkeys((*range(69, 84, 2), *range(89, 120, 2)), 1)
    words |= {1: 2411, 2: 2412, 3: 2413, 128: 6001, 129: 5998, 130: 5997}
    return words


def _serial_words(serial: str) -> list[int]:
    raw = serial.encode()
    return [raw[i] | raw[i + 1] << 8 for i in range(0, 10, 2)]


@dataclass(frozen=True)
class Capture:
    """One product line: recorded words over a made-up image."""

    path: Path

    @cached_property
    def data(self) -> dict[str, Any]:
        loaded: dict[str, Any] = json.loads(self.path.read_text())
        return loaded

    @property
    def id(self) -> str:
        return self.path.stem

    @property
    def serial(self) -> str:
        return str(self.data["serial"])

    @property
    def type_code(self) -> int:
        return int(self.data["type_code"])

    @property
    def is_gridboss(self) -> bool:
        return self.type_code == 50

    def recorded(self, space: str) -> dict[int, int]:
        return {int(address): word for address, word in self.data[space]["recorded"].items()}

    @cached_property
    def holding(self) -> dict[int, int]:
        words = _made_up_holding()
        if not self.is_gridboss:
            # Without a recorded model word, use bits that decode to no rating.
            words |= {0: 0, 1: 0}
        else:
            words |= {20: 0x0092}
        words |= dict(enumerate(_serial_words("AAAA000000")[:2], 7)) | {9: 0x1200, 10: 0x0034}
        words |= {19: self.type_code} | self.recorded("holding")
        return words | dict(enumerate(_serial_words(self.serial), 2))

    @cached_property
    def input(self) -> dict[int, int]:
        if self.is_gridboss:
            return _made_up_gridboss_input() | self.recorded("input")
        words = _made_up_input() | self.recorded("input")
        return words | dict(enumerate(_serial_words(self.serial), 115))

    @cached_property
    def cloud_blocks(self) -> list[tuple[int, dict[str, Any]]]:
        """(first register, named values) as the portal returned them."""
        info = self.data["cloud_parameters"]
        path = REPO / info["file"]
        blocks = _json_blocks(path) if path.suffix == ".json" else _markdown_blocks(path)
        replace = {"HOLD_SERIAL_NUM": self.serial}
        if not info["recorded_from_this_device"]:
            replace["HOLD_DEVICE_TYPE_CODE"] = str(self.type_code)
        return [
            (start, {key: replace.get(key, value) for key, value in values.items()})
            for start, values in blocks
        ]

    def cloud_parameters(self, start: int, count: int) -> dict[str, Any]:
        found: dict[str, Any] = {}
        for first, values in self.cloud_blocks:
            if start <= first < start + count:
                found |= values
        return found

    def cloud_reply(self, kind: str) -> dict[str, Any]:
        """Runtime, energy, battery or midbox reply, with this capture's serial."""
        path = REPO / "tests/samples" / f"{kind}_1234567890.json"
        if kind == "midbox":
            path = path.with_name("midbox_0987654321.json")
        elif kind == "runtime" and self.id == "FlexBOSS21":
            path = REPO / "tests/unit/devices/inverters/samples/runtime_44300E0585.json"
        reply: dict[str, Any] = json.loads(path.read_text())
        return reply | {"serialNum": self.serial}

    def provenance(self) -> list[str]:
        """Say plainly what was recorded and what was made up."""
        cloud = self.data["cloud_parameters"]
        runtime = {
            "18KPV": "recorded (tests/samples)",
            "FlexBOSS21": "runtime recorded, energy and battery from an 18KPV",
            "GridBOSS": "recorded (tests/samples)",
        }.get(self.id, "SYNTHETIC: an 18KPV's replies under this serial")
        lines = [f"type code = {'recorded' if self.data['type_code_recorded'] else 'SYNTHETIC'}"]
        for space in ("holding", "input"):
            count = len(self.recorded(space))
            source = self.data[space]["source"]
            lines.append(
                f"{space} words = {count} recorded, the rest SYNTHETIC ({source})"
                if count
                else f"{space} words = all SYNTHETIC"
            )
        lines.append(
            f"cloud parameters = recorded ({cloud['file']})"
            if cloud["recorded_from_this_device"]
            else f"cloud parameters = SYNTHETIC: {cloud['file']} with this type code"
        )
        return [*lines, f"cloud runtime = {runtime}"]


def _json_blocks(path: Path) -> list[tuple[int, dict[str, Any]]]:
    blocks = json.loads(path.read_text())["register_blocks"]
    return [
        (block["boundary_validation"]["actual_start"], block["sample_values"]) for block in blocks
    ]


def _markdown_blocks(path: Path) -> list[tuple[int, dict[str, Any]]]:
    blocks = []
    for line in path.read_text().splitlines():
        cells = [cell.strip() for cell in line.strip("|").split(" | ")]
        if len(cells) != 5 or not cells[1].isdigit() or "<EMPTY>" in cells[3]:
            continue
        names = re.findall(r"`([^`]+)`", cells[3])
        values = [_markdown_value(value.strip()) for value in cells[4].split("<br>")]
        blocks.append((int(cells[1]), dict(zip(names, values, strict=True))))
    return blocks


def _markdown_value(text: str) -> Any:
    lowered = text.lower()
    return lowered == "true" if lowered in ("true", "false") else json.loads(text)


CAPTURES = [Capture(path) for path in sorted((HERE / "devices").glob("*.json"))]
