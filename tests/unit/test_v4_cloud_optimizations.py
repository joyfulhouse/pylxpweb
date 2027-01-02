"""Tests for v4 Cloud API efficiency and anti-ban optimizations in pylxpweb."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest

from pylxpweb.client import LuxpowerClient
from pylxpweb.devices.inverters.generic import GenericInverter
from pylxpweb.devices.station import Station
from pylxpweb.exceptions import LuxpowerAPIError


def _make_client() -> LuxpowerClient:
    session = MagicMock()
    session.closed = False
    return LuxpowerClient(username="u", password="p", session=session)


class TestSingleflightAndSelectiveHourBoundary:
    @pytest.mark.asyncio
    async def test_singleflight_coalesces_concurrent_identical_requests(self) -> None:
        client = _make_client()
        wire_calls = 0
        gate = asyncio.Event()

        async def _fake_send(*args: object, **kwargs: object):  # type: ignore[no-untyped-def]
            nonlocal wire_calls
            wire_calls += 1
            await gate.wait()
            resp = AsyncMock()
            resp.status = 200
            resp.raise_for_status = MagicMock()
            resp.json = AsyncMock(return_value={"success": True, "ppv": 1234})
            return resp

        class _Ctx:
            async def __aenter__(self):  # type: ignore[no-untyped-def]
                return await _fake_send()

            async def __aexit__(self, *args: object) -> None:
                return None

        with patch.object(client, "_send", side_effect=lambda *a, **kw: _Ctx()):
            tasks = [
                asyncio.create_task(
                    client._request(
                        "POST",
                        "/WManage/api/inverter/getInverterRuntime",
                        data={"serialNum": "1234567890"},
                        cache_key="runtime:serialNum=1234567890",
                        cache_endpoint="inverter_runtime",
                    )
                )
                for _ in range(5)
            ]
            await asyncio.sleep(0.02)
            gate.set()
            results = await asyncio.gather(*tasks)

        assert wire_calls == 1
        assert all(r["ppv"] == 1234 for r in results)
        assert not client._inflight_requests

    @pytest.mark.asyncio
    async def test_hour_boundary_preserves_static_and_evicts_volatile_caches(self) -> None:
        client = _make_client()
        ts = datetime(2026, 5, 1, 13, 30, 0)
        client._response_cache["devices:plantId=1"] = {"timestamp": ts, "response": {"ok": 1}}
        client._response_cache["inverter_info:serialNum=1"] = {
            "timestamp": ts,
            "response": {"ok": 2},
        }
        client._response_cache["params:sn=1&start=0&count=127"] = {
            "timestamp": ts,
            "response": {"ok": 3},
        }
        client._response_cache["battery:serialNum=1"] = {"timestamp": ts, "response": {"ok": 4}}
        client._response_cache["energy:serialNum=1"] = {"timestamp": ts, "response": {"day": 10}}
        client._response_cache["runtime:serialNum=1"] = {"timestamp": ts, "response": {"ppv": 500}}
        client._last_request_hour = 13

        mock_resp = AsyncMock()
        mock_resp.status = 200
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json = AsyncMock(return_value={"success": True})

        class _Ctx:
            async def __aenter__(self):  # type: ignore[no-untyped-def]
                return mock_resp

            async def __aexit__(self, *args: object) -> None:
                return None

        with (
            patch.object(client, "_send", return_value=_Ctx()),
            patch("pylxpweb.client.datetime") as mock_dt,
        ):
            mock_dt.now.return_value = datetime(2026, 5, 1, 14, 1, 0)
            await client._request("POST", "/WManage/api/test", data={})

        # Volatile keys evicted
        assert "energy:serialNum=1" not in client._response_cache
        assert "runtime:serialNum=1" not in client._response_cache
        # Slow/static keys preserved across non-midnight hour tick
        assert "devices:plantId=1" in client._response_cache
        assert "inverter_info:serialNum=1" in client._response_cache
        assert "params:sn=1&start=0&count=127" in client._response_cache
        assert "battery:serialNum=1" in client._response_cache

    @pytest.mark.asyncio
    async def test_http_429_retry_after_sets_backoff_delay(self) -> None:
        client = _make_client()

        class _Ctx429:
            async def __aenter__(self):  # type: ignore[no-untyped-def]
                req_info = MagicMock()
                raise aiohttp.ClientResponseError(
                    request_info=req_info,
                    history=(),
                    status=429,
                    message="Too Many Requests",
                    headers={"Retry-After": "45"},
                )

            async def __aexit__(self, *args: object) -> None:
                return None

        with (
            patch.object(client, "_send", return_value=_Ctx429()),
            pytest.raises(LuxpowerAPIError, match="429"),
        ):
            await client._request("POST", "/WManage/api/test", data={})

        assert client._current_backoff_delay >= 45.0


class TestCloudDeviceAndStationOptimizations:
    @pytest.mark.asyncio
    async def test_station_load_warm_caches_false_skips_warming(self) -> None:
        client = _make_client()
        client.api.plants.get_plant_details = AsyncMock(  # type: ignore[method-assign]
            return_value={
                "name": "Home",
                "address": "",
                "country": "US",
                "timezone": "UTC",
                "createDate": "2026-01-01T00:00:00Z",
            }
        )
        with (
            patch.object(Station, "_load_devices", new_callable=AsyncMock) as mock_load_devs,
            patch.object(Station, "_warm_parameter_cache", new_callable=AsyncMock) as mock_warm_p,
            patch.object(
                Station, "_warm_parallel_group_energy_cache", new_callable=AsyncMock
            ) as mock_warm_e,
        ):
            await Station.load(client, 12345, warm_caches=False)

        mock_load_devs.assert_awaited_once()
        mock_warm_p.assert_not_awaited()
        mock_warm_e.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_offline_lost_inverter_skips_redundant_energy_and_battery_reads(self) -> None:
        client = _make_client()
        inv = GenericInverter(client=client, serial_number="1234567890", model="18kPV")
        inv._runtime = MagicMock(lost=True)
        inv._energy = MagicMock()
        inv._battery_bank = MagicMock(battery_count=2)
        # Expire all 3 caches
        old = datetime.now() - timedelta(hours=1)
        inv._runtime_cache_time = old
        inv._energy_cache_time = old
        inv._battery_cache_time = old

        inv._fetch_runtime = AsyncMock()  # type: ignore[method-assign]
        inv._fetch_energy = AsyncMock()  # type: ignore[method-assign]
        inv._fetch_battery = AsyncMock()  # type: ignore[method-assign]

        await inv.refresh()

        inv._fetch_runtime.assert_awaited_once()
        inv._fetch_energy.assert_not_awaited()
        inv._fetch_battery.assert_not_awaited()
