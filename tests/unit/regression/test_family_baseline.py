"""Nothing a family sees may change by accident. See README.md."""

from __future__ import annotations

import pytest

from . import library, recorder, snapshot
from .captures import CAPTURES, Capture

PATHS = ["modbus", "dongle", "hybrid", "cloud", "limits"]
_modbus: dict[str, dict[str, snapshot.Section]] = {}


async def _modbus_sections(capture: Capture) -> dict[str, snapshot.Section]:
    """The other local paths are stored as differences from this one."""
    if capture.id not in _modbus:
        _modbus[capture.id] = await recorder.record_modbus(capture)
    return _modbus[capture.id]


def _check(
    name: str,
    sections: dict[str, snapshot.Section],
    *,
    path: str | None = None,
    additions_ok: bool = False,
) -> None:
    found = snapshot.changes(name, sections, path=path, additions_ok=additions_ok)
    if found:
        pytest.fail(snapshot.report(found), pytrace=False)


@pytest.mark.timeout(300)  # the default of 60 s is too short on a busy host
@pytest.mark.parametrize("path", PATHS)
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
    _check(capture.id, sections, path=path)


@pytest.mark.parametrize("name", library.SNAPSHOTS)
def test_library(name: str) -> None:
    _check(name, library.SNAPSHOTS[name]())


def test_public_names() -> None:
    """Names may be added, but none may go away or change."""
    _check(library.PUBLIC_NAMES, library.public_names(), additions_ok=True)


def test_a_missing_section_or_value_is_reported() -> None:
    recorded = snapshot.read("18KPV")
    assert not snapshot.changes("18KPV", recorded)
    for title in snapshot.read("18KPV"):
        rest = {key: section for key, section in recorded.items() if key != title}
        found = snapshot.changes("18KPV", rest, path=snapshot.path_of(title))
        assert len(found) == 1, title
        assert "(section gone)" in found[0], title
    key = next(iter(recorded["writes/modbus"]))
    shorter = recorded["writes/modbus"] | {}
    del shorter[key]
    assert key in snapshot.changes("18KPV", recorded | {"writes/modbus": shorter})[0]


@pytest.mark.parametrize("capture", CAPTURES, ids=lambda capture: capture.id)
def test_batteries_are_decoded_on_the_local_path(capture: Capture) -> None:
    """Two made-up battery blocks are read. The library drops one it cannot use."""
    if not capture.is_gridboss:
        values = snapshot.read(capture.id)["values/modbus"]
        assert {"battery.batteries[0].voltage", "battery.batteries[1].voltage"} <= values.keys()


def test_every_snapshot_section_is_checked() -> None:
    """Each section belongs to a path that a test records."""
    expected = {"identity", "requests", "values", "named reads", "named writes", "writes", "limits"}
    for capture in CAPTURES:
        titles = snapshot.read(capture.id)
        assert expected <= {title.split("/")[0] for title in titles}, capture.id
        assert {snapshot.path_of(title) for title in titles} == set(PATHS), capture.id


def test_captures_name_their_source() -> None:
    for capture in CAPTURES:
        for space in ("holding", "input"):
            if len(capture.recorded(space)) > 1:
                assert capture.data[space]["source"], (capture.id, space)
