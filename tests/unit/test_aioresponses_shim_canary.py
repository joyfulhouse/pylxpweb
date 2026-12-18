"""Canary for the aioresponses / aiohttp >= 3.14 conftest shim (#189).

``tests/conftest.py`` patches ``aioresponses.core.ClientResponse`` because
aioresponses (0.7.9 and earlier) omits the ``stream_writer`` argument that
aiohttp 3.14 made required. This test bypasses the shim and drives the
installed aioresponses directly. While the upstream bug remains it passes. Once
a released aioresponses supplies ``stream_writer`` itself (for example via
pnuckowski/aioresponses#288), it fails and names the cleanup steps, so the
trigger in #189 cannot be missed. No network request is made: the URL is
registered with aioresponses and uses the reserved ``.invalid`` TLD.
"""

from __future__ import annotations

import inspect
from importlib.metadata import version

import aiohttp
import pytest
from aiohttp import ClientResponse
from aioresponses import aioresponses
from aioresponses import core as aioresponses_core

_URL = "https://example.invalid/shim-canary"

pytestmark = pytest.mark.skipif(
    "stream_writer" not in inspect.signature(ClientResponse.__init__).parameters,
    reason="aiohttp < 3.14 needs no shim",
)


async def test_conftest_shim_is_still_required(monkeypatch: pytest.MonkeyPatch) -> None:
    # Restore the class aioresponses would use without tests/conftest.py.
    monkeypatch.setitem(aioresponses_core.__dict__, "ClientResponse", ClientResponse)
    try:
        with aioresponses() as mocked:
            mocked.get(_URL, payload={"ok": True})
            async with aiohttp.ClientSession() as session, session.get(_URL) as response:
                await response.json()
    except TypeError as err:
        assert "stream_writer" in str(err)
        return
    pytest.fail(
        f"aioresponses {version('aioresponses')} now builds responses for aiohttp "
        f"{aiohttp.__version__} without the conftest shim. Remove the shim from "
        "tests/conftest.py, raise the aioresponses floor to this release, delete "
        "this canary and close #189."
    )


async def test_shim_makes_mocked_requests_work() -> None:
    with aioresponses() as mocked:
        mocked.get(_URL, payload={"ok": True})
        async with aiohttp.ClientSession() as session, session.get(_URL) as response:
            assert await response.json() == {"ok": True}
