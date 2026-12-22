"""Rewrite the snapshots: ``python -m tests.unit.regression.update [name ...]``."""

from __future__ import annotations

import asyncio
import logging
import sys

from . import library, recorder, snapshot
from .captures import CAPTURES, Capture


async def device_sections(capture: Capture) -> dict[str, snapshot.Section]:
    modbus = await recorder.record_modbus(capture)
    return (
        modbus
        | await recorder.record_dongle(capture, modbus)
        | await recorder.record_hybrid(capture, modbus)
        | await recorder.record_cloud(capture)
        | await recorder.record_limits(capture)
    )


def main(names: list[str]) -> None:
    logging.disable(logging.CRITICAL)
    for capture in CAPTURES:
        if not names or capture.id in names:
            header = [f"{capture.data['title']}, type code {capture.type_code}"]
            header += [f"{line}" for line in capture.provenance()]
            snapshot.write(capture.id, header, asyncio.run(device_sections(capture)))
            print(capture.id)
    if not names or "library" in names:
        for name, record in library.SNAPSHOTS.items():
            snapshot.write(name, ["The same for every device"], record())
        snapshot.write(
            library.PUBLIC_NAMES,
            ["Public names, signatures and constants. Additions are allowed."],
            library.public_names(),
        )
        print("library")


if __name__ == "__main__":
    main(sys.argv[1:])
