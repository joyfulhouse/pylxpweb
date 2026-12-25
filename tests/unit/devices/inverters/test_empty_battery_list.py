"""What happens to the known batteries when the portal reports none (#505)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

from pylxpweb import LuxpowerClient
from pylxpweb.devices.inverters.generic import GenericInverter
from pylxpweb.exceptions import LuxpowerConnectionError
from pylxpweb.models import BatteryInfo, BatteryModule

# What the portal sent for an inverter that was offline, with its batteries connected
OFFLINE = Path(__file__).parents[3] / "samples" / "battery_offline.json"


class Portal:
    """A portal with one inverter whose batteries come and go."""

    def __init__(self) -> None:
        self.keys: list[str] = ["BAT1"]
        self.parallel_num: str | None = "1"
        self.reads = 0
        self.offline = self.failing = False
        client = Mock(spec=LuxpowerClient)
        client.api = Mock()
        client.api.devices.get_inverter_runtime = AsyncMock(side_effect=self._runtime)
        client.api.devices.get_inverter_energy = AsyncMock(return_value=Mock())
        client.api.devices.get_battery_info = AsyncMock(side_effect=self._batteries)
        self.inverter = GenericInverter(client=client, serial_number="1234567890", model="18KPV")

    async def _runtime(self, _serial: str) -> Any:
        return Mock(batParallelNum=self.parallel_num)

    async def _batteries(self, _serial: str) -> BatteryInfo:
        self.reads += 1
        if self.failing:
            raise LuxpowerConnectionError("no answer")
        if self.offline:
            return BatteryInfo.model_validate(json.loads(OFFLINE.read_text()))
        modules = [
            BatteryModule.model_construct(batteryKey=key, batterySn=key, batIndex=0)
            for key in self.keys
        ]
        return BatteryInfo.model_construct(batteryArray=modules, totalNumber=len(modules))

    async def refresh(self, *, later: timedelta = timedelta(0)) -> list[str]:
        """Refresh as if ``later`` had passed, and return the known batteries."""
        if self.inverter._battery_cache_time is not None:
            self.inverter._battery_cache_time -= later
        since: float | None = getattr(self.inverter, "_no_batteries_since", None)
        if since is not None:
            self.inverter._no_batteries_since = since - later.total_seconds()
        await self.inverter.refresh(force=True)
        assert self.inverter._battery_bank is not None
        return [battery.battery_key for battery in self.inverter._battery_bank.batteries]


@pytest.fixture
async def portal() -> Portal:
    portal = Portal()
    # The second refresh gives the bank the count from the runtime data
    assert await portal.refresh() == await portal.refresh() == ["BAT1"]
    portal.keys, portal.parallel_num = [], "0"
    await portal.refresh()
    return portal


async def test_batteries_are_dropped_when_none_is_reported_for_a_while(portal: Portal) -> None:
    assert await portal.refresh(later=timedelta(minutes=4)) == ["BAT1"]
    assert await portal.refresh(later=timedelta(minutes=2)) == []


async def test_a_short_gap_changes_nothing(portal: Portal) -> None:
    assert await portal.refresh(later=timedelta(minutes=4)) == ["BAT1"]
    portal.keys, portal.parallel_num = ["BAT1"], "1"
    assert await portal.refresh() == ["BAT1"]
    portal.keys, portal.parallel_num = [], "0"
    await portal.refresh()

    # The time counts from the start of the second gap
    assert await portal.refresh(later=timedelta(minutes=4)) == ["BAT1"]


async def test_batteries_stay_while_the_inverter_still_counts_them(portal: Portal) -> None:
    """The list is empty, but the runtime data say that there is a battery."""
    portal.parallel_num = "1"
    await portal.refresh()

    for _ in range(3):
        assert await portal.refresh(later=timedelta(hours=1)) == ["BAT1"]


@pytest.mark.parametrize("parallel_num", ["0", "", None])
async def test_batteries_of_an_offline_inverter_stay(
    portal: Portal, parallel_num: str | None
) -> None:
    """The list is empty, and no count says that there are batteries."""
    portal.offline, portal.parallel_num = True, parallel_num

    for _ in range(3):
        assert await portal.refresh(later=timedelta(hours=1)) == ["BAT1"]


async def test_a_failed_read_restarts_the_time(portal: Portal) -> None:
    portal.failing = True
    await portal.refresh(later=timedelta(minutes=4))
    portal.failing = False

    assert await portal.refresh(later=timedelta(minutes=4)) == ["BAT1"]
    assert await portal.refresh(later=timedelta(minutes=4)) == ["BAT1"]
    assert await portal.refresh(later=timedelta(minutes=2)) == []


async def test_an_inverter_without_batteries_is_asked_now_and_then(portal: Portal) -> None:
    assert await portal.refresh(later=timedelta(minutes=6)) == []
    portal.reads = 0
    for _ in range(5):
        await portal.refresh()
    await portal.refresh(later=timedelta(minutes=7))
    assert portal.reads == 0

    portal.keys, portal.parallel_num = ["BAT2"], "1"
    assert await portal.refresh(later=timedelta(minutes=4)) == ["BAT2"]
    assert portal.reads == 1


async def test_hybrid_reads_the_portal_until_the_batteries_are_dropped(portal: Portal) -> None:
    inverter = portal.inverter
    inverter._supplemental_battery_http_time = datetime.now()
    assert inverter._wants_hybrid_supplemental_battery is True

    assert await portal.refresh(later=timedelta(minutes=6)) == []
    assert inverter._wants_hybrid_supplemental_battery is False
    inverter._supplemental_battery_http_time -= timedelta(minutes=11)
    assert inverter._wants_hybrid_supplemental_battery is True
