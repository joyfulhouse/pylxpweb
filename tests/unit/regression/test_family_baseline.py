"""Nothing a family sees may change by accident. See README.md."""

from __future__ import annotations

import pytest

from . import library, recorder, snapshot
from .captures import CAPTURES, Capture

_modbus: dict[str, dict[str, snapshot.Section]] = {}


async def _modbus_sections(capture: Capture) -> dict[str, snapshot.Section]:
    """The other local paths are stored as differences from this one."""
    if capture.id not in _modbus:
        _modbus[capture.id] = await recorder.record_modbus(capture)
    return _modbus[capture.id]


def _check(name: str, sections: dict[str, snapshot.Section], *, additions_ok: bool = False) -> None:
    found = snapshot.changes(name, sections, additions_ok=additions_ok)
    if found:
        pytest.fail(snapshot.report(found), pytrace=False)


@pytest.mark.parametrize("path", ["modbus", "dongle", "hybrid", "cloud", "limits"])
@pytest.mark.parametrize("capture", CAPTURES, ids=lambda capture: capture.id)
async def test_device(capture: Capture, path: str) -> None:
    if path == "modbus":
        sections = await _modbus_sections(capture)
    elif path == "dongle":
        sections = await recorder.record_dongle(capture, await _modbus_sections(capture))
    elif path == "hybrid":
        sections = await recorder.record_hybrid(capture, await _modbus_sections(capture))
    elif path == "cloud":
        sections = await recorder.record_cloud(capture)
    else:
        sections = await recorder.record_limits(capture)
    _check(capture.id, sections)


@pytest.mark.parametrize("name", library.SNAPSHOTS)
def test_library(name: str) -> None:
    _check(name, library.SNAPSHOTS[name]())


def test_public_names() -> None:
    """Names may be added, but none may go away or change."""
    _check(library.PUBLIC_NAMES, library.public_names(), additions_ok=True)


def test_every_snapshot_section_is_checked() -> None:
    """A section nothing records any more would pass silently."""
    expected = {"identity", "requests", "values", "named reads", "named writes", "writes", "limits"}
    for capture in CAPTURES:
        titles = {title.split("/")[0] for title in snapshot.read(capture.id)}
        assert expected <= titles, capture.id


def test_captures_name_their_source() -> None:
    for capture in CAPTURES:
        for space in ("holding", "input"):
            if len(capture.recorded(space)) > 1:
                assert capture.data[space]["source"], (capture.id, space)
