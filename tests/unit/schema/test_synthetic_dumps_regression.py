"""Synthetic regression tests against all real hardware dumps in pylxpweb."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from pylxpweb.catalog import CatalogClient, DeviceCatalog
from pylxpweb.devices.inverters._features import InverterFamily
from pylxpweb.schema import (
    DeviceKind,
    WritePolicy,
    resolve_profile,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
INVERTER_DUMPS = sorted((REPO_ROOT / "docs" / "inverters").glob("*.json"))


class _FakeStreamContent:
    def __init__(self, data: bytes) -> None:
        self._data = data

    async def read(self, n: int = -1) -> bytes:
        return self._data if n < 0 else self._data[:n]


class _FakeResponse:
    def __init__(self, status: int, body: bytes = b"", etag: str | None = None) -> None:
        self.status = status
        self.content = _FakeStreamContent(body)
        self.headers = {"ETag": etag} if etag else {}

    async def __aenter__(self) -> _FakeResponse:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None


@pytest.mark.parametrize("dump_path", INVERTER_DUMPS, ids=lambda p: p.name)
def test_real_hardware_dump_resolves_profile_and_catalog_cleanly(dump_path: Path) -> None:
    """Every saved real-world inverter/GridBOSS dump resolves without regressions."""
    payload: dict[str, Any] = json.loads(dump_path.read_text(encoding="utf-8"))
    info = payload.get("device_info") or payload.get("info") or payload
    fw = (
        info.get("fwCode")
        or info.get("firmware_version")
        or (payload.get("runtime") or {}).get("fwCode")
    )
    device_type = info.get("deviceType")
    is_gridboss = "GridBoss" in dump_path.name or device_type == 9
    type_code: int | None = 50 if is_gridboss else None
    if not is_gridboss:
        if "SNA" in dump_path.name:
            type_code = 54
        elif "FlexBOSS" in dump_path.name:
            type_code = 10284
        elif "12KPV" in dump_path.name:
            type_code = 2092
        elif "LXP" in dump_path.name:
            type_code = 44

    profile = resolve_profile(
        kind=DeviceKind.MID if is_gridboss else DeviceKind.INVERTER,
        type_code=type_code,
        firmware_version=str(fw) if fw else None,
        model_name=dump_path.stem.split("_")[0],
    )
    # Profile memoization returns identical cached object on second lookup
    profile_2 = resolve_profile(
        kind=DeviceKind.MID if is_gridboss else DeviceKind.INVERTER,
        type_code=type_code,
        firmware_version=str(fw) if fw else None,
        model_name=dump_path.stem.split("_")[0],
    )
    assert profile is profile_2

    if is_gridboss:
        assert profile.kind == DeviceKind.MID
        # Hard danger guard: GB-H225 Remote Turn On/Off stays REFUSED
        gb225 = profile.get_field("mid_gen_remote_start")
        assert gb225 is not None
        assert gb225.write_policy == WritePolicy.REFUSED
    else:
        assert profile.kind == DeviceKind.INVERTER
        assert len(profile.holding_fields()) > 10
        assert len(profile.input_fields()) > 10
        if "SNA" in dump_path.name:
            assert profile.family == InverterFamily.EG4_OFFGRID
            # Off-grid H161 active; H66 disputed remains READ_ONLY
            assert profile.get_field("ac_charge_end_battery_soc") is not None
            h66 = profile.get_field("ac_charge_power")
            assert h66 is not None and h66.write_policy == WritePolicy.READ_ONLY


class TestCatalogHardeningAndCaching:
    def test_bundled_catalog_is_memoized(self) -> None:
        assert DeviceCatalog.bundled() is DeviceCatalog.bundled()

    def test_rejects_non_https_remote_url(self) -> None:
        with pytest.raises(ValueError, match="https://"):
            CatalogClient(base_url="http://example.com/catalog")
        # Loopback HTTP allowed for local testing
        client = CatalogClient(base_url="http://127.0.0.1:8080/catalog")
        assert client.catalog is DeviceCatalog.bundled()

    @pytest.mark.asyncio
    async def test_rejects_oversized_remote_catalog_payload(self) -> None:
        session = MagicMock()
        oversized = b"x" * 2048
        session.get = MagicMock(return_value=_FakeResponse(200, oversized))
        client = CatalogClient(session=session, max_bytes=1024)
        assert await client.refresh() is False

    @pytest.mark.asyncio
    async def test_single_file_200_with_sibling_304_updates_catalog(self) -> None:
        _, bundled_fw = DeviceCatalog._bundled_payloads()
        updated_fw = {**bundled_fw, "catalog_version": "2027.02.0"}
        body = json.dumps(updated_fw).encode("utf-8")

        responses = [
            _FakeResponse(304),  # devices.json unchanged
            _FakeResponse(200, body, etag='"v2"'),  # firmware_releases.json updated
        ]
        session = MagicMock()
        session.get = MagicMock(side_effect=responses)
        client = CatalogClient(session=session)

        assert await client.refresh() is True
        assert client.catalog.catalog_version == "2027.02.0"
        assert AsyncMock is not None
