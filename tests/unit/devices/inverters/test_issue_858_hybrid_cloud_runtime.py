"""Cloud-only values of an inverter with a local connection (eg4_web_monitor#858).

Smart Load Power exists only in the portal's answer. With a healthy local link it
used to stay at the value read at start-up.
"""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

from pylxpweb import LuxpowerClient
from pylxpweb.constants.api import BACKOFF_MAX_DELAY_SECONDS
from pylxpweb.devices.inverters import _runtime_properties as properties_module
from pylxpweb.devices.inverters import base as base_module
from pylxpweb.devices.inverters._features import InverterFeatures
from pylxpweb.devices.inverters._runtime_properties import InverterRuntimePropertiesMixin
from pylxpweb.devices.inverters.generic import GenericInverter
from pylxpweb.models import InverterRuntime
from pylxpweb.transports.data import BatteryBankData, InverterEnergyData, InverterRuntimeData

SAMPLE = Path(__file__).parent / "samples" / "runtime_44300E0585.json"
PV_SERIES = 2092
FLEXBOSS = 10284
XP_6000 = 38
LXP_LB = 44  # also reported by some 18kPVs
LXP_EU = 12
UNKNOWN = 9999


class Clock:
    """Replaces time.monotonic in the two modules that use it here."""

    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock()
    monkeypatch.setattr(base_module, "time", clock)
    monkeypatch.setattr(properties_module, "time", clock)
    return clock


def cloud_runtime(**fields: Any) -> InverterRuntime:
    return InverterRuntime.model_validate({**json.loads(SAMPLE.read_text()), **fields})


def make_client(**kwargs: Any) -> Mock:
    client = Mock(spec=LuxpowerClient)
    client.username = "user@example.com"
    client._background_tasks = set()
    client.api = Mock()
    client.api.devices.get_inverter_runtime = AsyncMock(**kwargs)
    return client


def make_inverter(client: Any, code: int = PV_SERIES) -> GenericInverter:
    inverter = GenericInverter(client=client, serial_number="1234567890", model="Test")
    inverter._features = InverterFeatures.from_device_type_code(code)
    energy = Mock(spec=InverterEnergyData)
    energy.lifetime_energy_values.return_value = {}
    energy.daily_energy_values.return_value = {}
    battery = Mock(spec=BatteryBankData)
    battery.battery_count = 0
    transport = AsyncMock()
    transport.read_all_input_data = AsyncMock(
        side_effect=lambda: (InverterRuntimeData(battery_soc=55), energy, battery)
    )
    inverter._transport = transport
    return inverter


async def refresh(inverter: GenericInverter) -> None:
    """One forced refresh, and the end of the cloud read if it started one."""
    await inverter.refresh(force=True)
    if (task := inverter._hybrid_cloud_runtime_task) is not None:
        await asyncio.wait({task})
        await asyncio.sleep(0)


@pytest.mark.parametrize("code", [PV_SERIES, FLEXBOSS, LXP_LB, LXP_EU, UNKNOWN])
async def test_value_follows_the_portal_every_five_minutes(clock: Clock, code: int) -> None:
    client = make_client(return_value=cloud_runtime(smartLoadPower=2999))
    inverter = make_inverter(client, code)
    read = client.api.devices.get_inverter_runtime

    await refresh(inverter)
    assert inverter.smart_load_power == 2999

    read.return_value = cloud_runtime(smartLoadPower=0)
    for _ in range(10):  # forced local polls don't add portal requests
        clock.now += 29
        await refresh(inverter)
    assert read.await_count == 1
    assert inverter._transport.read_all_input_data.await_count == 11

    clock.now += 10
    await refresh(inverter)
    assert read.await_count == 2
    assert inverter.smart_load_power == 0


async def test_failed_reads_end_in_none_not_in_an_old_value(clock: Clock) -> None:
    client = make_client(return_value=cloud_runtime(smartLoadPower=2999, epsLoadPower=5))
    inverter = make_inverter(client)
    await refresh(inverter)

    client.api.devices.get_inverter_runtime.side_effect = OSError("portal down")
    for _ in range(3):
        clock.now += 300
        await refresh(inverter)
        assert inverter.smart_load_power == 2999
    clock.now += 1
    assert inverter.smart_load_power is None
    assert inverter.grid_load_power is None
    assert inverter.eps_load_power is None
    assert inverter.battery_soc == 55


async def test_never_read_is_none(clock: Clock) -> None:
    inverter = make_inverter(make_client(side_effect=OSError("portal down")))
    inverter._runtime = cloud_runtime(smartLoadPower=2999)

    await refresh(inverter)

    assert inverter.smart_load_power is None


async def test_repeated_old_values_of_the_portal_are_ignored(clock: Clock) -> None:
    """``lost``: the portal has no connection to the inverter and repeats old values."""
    inverter = make_inverter(make_client(return_value=cloud_runtime(smartLoadPower=1, lost=True)))

    await refresh(inverter)

    assert inverter.smart_load_power is None


async def test_hanging_portal_does_not_delay_local_reads(
    clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(base_module, "_HYBRID_CLOUD_RUNTIME_TIMEOUT_SECONDS", 0.2)
    never = asyncio.Event()

    async def hang(_serial: str) -> InverterRuntime:
        await never.wait()
        raise AssertionError

    client = make_client(side_effect=hang)
    inverter = make_inverter(client)

    async with asyncio.timeout(0.15):
        await inverter.refresh(force=True)
        await asyncio.sleep(0)
        clock.now += 301
        await inverter.refresh(force=True)  # one cloud read at a time

    assert inverter.battery_soc == 55
    assert not inverter._runtime_cache_lock.locked()
    client.api.devices.get_inverter_runtime.assert_awaited_once()

    task = inverter._hybrid_cloud_runtime_task
    assert task is not None
    await asyncio.wait_for(asyncio.wait({task}), 5)
    await asyncio.sleep(0)
    assert inverter._hybrid_cloud_runtime_task is None
    assert task.exception() is None


async def test_read_outlasts_the_longest_backoff(
    clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After a long outage the first request waits for the whole backoff.

    Only a successful request resets the backoff, so a read that gives up earlier
    would never succeed again.  Times are 1000 times shorter here.
    """
    limit = base_module._HYBRID_CLOUD_RUNTIME_TIMEOUT_SECONDS
    client = LuxpowerClient("user", "password")
    longest = BACKOFF_MAX_DELAY_SECONDS + client._backoff_config["jitter"]
    assert limit >= longest + client.timeout.total

    for _ in range(20):
        client._handle_request_error(OSError("portal down"))
    assert client._current_backoff_delay == BACKOFF_MAX_DELAY_SECONDS
    client._current_backoff_delay /= 1000
    client._backoff_config["jitter"] /= 1000
    monkeypatch.setattr(base_module, "_HYBRID_CLOUD_RUNTIME_TIMEOUT_SECONDS", limit / 1000)

    async def answer(_serial: str) -> InverterRuntime:
        await client._apply_backoff()
        client._handle_request_success()
        return cloud_runtime(smartLoadPower=2999)

    client.api.devices.get_inverter_runtime = answer  # type: ignore[method-assign]
    inverter = make_inverter(client)
    await refresh(inverter)

    assert inverter.smart_load_power == 2999
    assert client._current_backoff_delay == 0
    await client.close()


async def test_closing_the_client_cancels_the_read() -> None:
    client = LuxpowerClient("user", "password")
    started = asyncio.Event()

    async def hang(_serial: str) -> InverterRuntime:
        started.set()
        await asyncio.Event().wait()
        raise AssertionError

    client.api.devices.get_inverter_runtime = hang  # type: ignore[method-assign]
    inverter = make_inverter(client)
    await inverter.refresh(force=True)
    await started.wait()
    task = inverter._hybrid_cloud_runtime_task
    assert task is not None

    await client.close()

    assert task.cancelled()
    assert not client._background_tasks
    assert inverter._hybrid_cloud_runtime_task is None


async def test_detaching_the_transport_cancels_the_read() -> None:
    async def hang(_serial: str) -> InverterRuntime:
        await asyncio.Event().wait()
        raise AssertionError

    inverter = make_inverter(make_client(side_effect=hang))
    await inverter.refresh(force=True)
    task = inverter._hybrid_cloud_runtime_task
    assert task is not None

    await inverter.detach_local_transport()
    await asyncio.wait({task})

    assert task.cancelled()


@pytest.mark.parametrize("code", [PV_SERIES, XP_6000])
async def test_old_answer_at_start_up_is_not_current(code: int) -> None:
    client = make_client(return_value=cloud_runtime(smartLoadPower=1, lost=True))
    inverter = make_inverter(client, code)

    await inverter._fetch_runtime_http()

    assert inverter.smart_load_power is None


async def test_no_cloud_read_without_credentials_or_without_a_local_link(clock: Clock) -> None:
    local_only = make_inverter(None)
    await refresh(local_only)
    assert local_only.smart_load_power is None

    cloud_only = make_inverter(make_client(return_value=cloud_runtime(smartLoadPower=7)))
    cloud_only._transport = None
    cloud_only._runtime = cloud_runtime(smartLoadPower=7)
    cloud_only._start_hybrid_cloud_runtime_read = Mock()  # type: ignore[method-assign]
    clock.now += 10_000
    await cloud_only.refresh()
    cloud_only._start_hybrid_cloud_runtime_read.assert_not_called()
    assert cloud_only.smart_load_power == 7


async def test_off_grid_keeps_its_own_refresh(clock: Clock) -> None:
    client = make_client(return_value=cloud_runtime(smartLoadPower=2999))
    inverter = make_inverter(client, XP_6000)

    for expected in (1, 2, 3):
        await refresh(inverter)
        assert client.api.devices.get_inverter_runtime.await_count == expected
    assert inverter._hybrid_cloud_runtime_attempt is None
    assert inverter.smart_load_power == 2999


async def test_a_long_polling_interval_extends_the_limit(clock: Clock) -> None:
    client = make_client(return_value=cloud_runtime(smartLoadPower=2999))
    inverter = make_inverter(client, XP_6000)
    await refresh(inverter)
    inverter.set_cache_ttls(runtime=timedelta(minutes=10))

    clock.now += 1800
    assert inverter.smart_load_power == 2999
    clock.now += 1
    assert inverter.smart_load_power is None


async def test_new_cloud_answer_changes_no_locally_read_property() -> None:
    """Every property with a local value must ignore the newer cloud runtime."""
    inverter = make_inverter(make_client(return_value=cloud_runtime()))
    numbers = {
        name: 1.0 if "float" in str(field.type) else 1
        for name, field in InverterRuntimeData.__dataclass_fields__.items()
        if field.init and str(field.type) in ("float | None", "int | None")
    }
    inverter._transport_runtime = InverterRuntimeData(**numbers)
    names = [
        name
        for name, value in vars(InverterRuntimePropertiesMixin).items()
        if isinstance(value, property) and not name.startswith("_")
    ]

    def values() -> dict[str, Any]:
        return {name: getattr(inverter, name) for name in names}

    raw = json.loads(SAMPLE.read_text())
    changed = {
        key: value + 4321 for key, value in raw.items() if type(value) is int and key != "status"
    }
    inverter._runtime = cloud_runtime()
    inverter._cloud_runtime_monotonic = base_module.time.monotonic()
    before = values()
    inverter._runtime = cloud_runtime(**changed, fwCode="NEW")
    after = values()

    different = {name for name in names if before[name] != after[name]}
    assert {"smart_load_power", "grid_load_power", "firmware_version"} <= different
    assert different <= CLOUD_VALUES_WITH_A_LOCAL_LINK


# Values that have always come from the cloud runtime, also with a local link
CLOUD_VALUES_WITH_A_LOCAL_LINK = {
    "eps_load_power",
    "firmware_version",
    "grid_load_power",
    "smart_load_power",
}
