"""Unit tests for the v4 Versions & Device Catalog (pylxpweb.catalog)."""

from __future__ import annotations

import aiohttp
import pytest
from aioresponses import aioresponses

from pylxpweb.catalog import CatalogClient, DeviceCatalog


class TestDeviceCatalogBundled:
    def test_loads_bundled_devices_and_mid_aliases(self) -> None:
        cat = DeviceCatalog.bundled()
        assert len(cat.devices) >= 10
        mid = cat.resolve_device(type_code=50, firmware_version="IAAB-1600")
        assert mid is not None
        assert mid.kind == "mid"
        assert "EG4 GridBOSS" in mid.aliases
        assert "Luxpower PowerHub" in mid.aliases

    def test_resolves_composite_and_type44_devices(self) -> None:
        cat = DeviceCatalog.bundled()
        kpv44 = cat.resolve_device(type_code=44, firmware_version="FAAB-2525")
        assert kpv44 is not None
        assert kpv44.id == "eg4_18kpv"

        lxp36 = cat.resolve_device(type_code=0, firmware_version="AAAA-221D", h0=6822, h1=1)
        assert lxp36 is not None
        assert lxp36.id == "lxp_3_6k"

        chaa = cat.resolve_device(type_code=16390, firmware_version="CHAA-0606")
        assert chaa is not None
        assert chaa.id == "lxp_sna_pro_eu_6_5k"

    def test_firmware_check_never_falsely_claims_current_for_unknown(self) -> None:
        cat = DeviceCatalog.bundled()
        res = cat.check_firmware_update(firmware_version="ZZZZ-0102", type_code=9999)
        assert res.state == "unknown"
        assert res.latest_version is None

        # Channel with only 'observed' (no 'offered') stays unknown
        obs = cat.check_firmware_update(firmware_version="CHAA-0606", type_code=16390)
        assert obs.state == "unknown"

    def test_firmware_check_detects_update_and_current(self) -> None:
        cat = DeviceCatalog.bundled()
        update = cat.check_firmware_update(firmware_version="FAAB-2525", type_code=2092)
        assert update.state == "update"
        assert update.latest_version == "FAAB-2727"
        assert update.release is not None
        assert len(update.release.file_sha256s) == 1

        current = cat.check_firmware_update(firmware_version="FAAB-2727", type_code=2092)
        assert current.state == "current"
        assert current.latest_version == "FAAB-2727"

        # Newer than catalog returns unknown (catalog is behind)
        ahead = cat.check_firmware_update(firmware_version="FAAB-2A2B", type_code=2092)
        assert ahead.state == "unknown"

    def test_firmware_check_6000xp_3_component_channel(self) -> None:
        cat = DeviceCatalog.bundled()
        current = cat.check_firmware_update(
            firmware_version="ccaa-1E1515",
            type_code=38,
            holding_words={9: 0x151E, 10: 0x0115},
        )
        assert current.state == "current"
        assert current.latest_version == "ccaa-1E1515"

        update = cat.check_firmware_update(
            firmware_version="ccaa-1E1414",
            type_code=38,
        )
        assert update.state == "update"
        assert update.latest_version == "ccaa-1E1515"


class TestCatalogClientRefresh:
    @pytest.mark.asyncio
    async def test_etag_refresh_updates_and_handles_304(self) -> None:
        base = "https://example.test/catalog"
        devices_json = {
            "schema_version": 1,
            "catalog_version": "2027.02.0",
            "devices": [],
        }
        fw_json = {
            "schema_version": 1,
            "catalog_version": "2027.02.0",
            "channels": [],
        }
        with aioresponses() as mocked:
            mocked.get(
                f"{base}/devices.json",
                payload=devices_json,
                headers={"ETag": '"dev-v2"'},
            )
            mocked.get(
                f"{base}/firmware_releases.json",
                payload=fw_json,
                headers={"ETag": '"fw-v2"'},
            )
            mocked.get(f"{base}/devices.json", status=304)
            mocked.get(f"{base}/firmware_releases.json", status=304)

            async with aiohttp.ClientSession() as session:
                client = CatalogClient(session=session, base_url=base)
                assert await client.refresh() is True
                assert client.catalog.catalog_version == "2027.02.0"
                # 304 Not Modified returns False without losing state
                assert await client.refresh() is False
                assert client.catalog.catalog_version == "2027.02.0"

    @pytest.mark.asyncio
    async def test_offline_refresh_returns_false_safely(self) -> None:
        client = CatalogClient(session=None)
        assert await client.refresh() is False
        assert len(client.catalog.devices) >= 10
