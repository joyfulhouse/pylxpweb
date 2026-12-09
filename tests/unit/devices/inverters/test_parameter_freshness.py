"""Per-setting freshness of the inverter parameter cache (eg4_web_monitor#724).

``BaseInverter.parameters`` mixes two readers: the local transport (raw
register values under the register-map names) and the cloud named-parameter
read (portal names and formats). A HYBRID inverter falls back to the cloud
while its link is down, and a partial read carries last-known values forward
(#282). ``parameter_freshness`` records, without changing ``parameters``,
which read last returned each key, from which source and for which register,
so a carried alias of a setting can be told apart from the fresh value.

The scenario tests drive the real ``_fetch_parameters`` with scripted
transport/cloud range responses.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

from pylxpweb import (
    LuxpowerClient,
    ParameterFreshness,
    parameter_keys_for_register,
    parameter_register,
)
from pylxpweb.devices.base import TRANSPORT_LINK_DOWN_THRESHOLD
from pylxpweb.devices.inverters.hybrid import HybridInverter

CAPTURES = Path(__file__).resolve().parents[4] / "docs" / "inverters"


def _pack(hour: int, minute: int) -> int:
    return hour | (minute << 8)


# Local read_named_parameters output (register-map names, raw values).
LOCAL_0 = {
    "HOLD_AC_CHARGE_POWER_CMD": 71,  # reg 66
    "HOLD_AC_CHARGE_START_HOUR_1": _pack(1, 30),  # reg 68: window-1 start
    "HOLD_AC_CHARGE_START_MINUTE_1": _pack(5, 0),  # reg 69: window-1 end
    "HOLD_AC_CHARGE_END_HOUR_1": _pack(13, 45),  # reg 70: window-2 start
    "HOLD_AC_CHARGE_END_MINUTE_1": _pack(16, 0),  # reg 71: window-2 end
    "HOLD_FORCED_CHARGE_TIME_0_START": _pack(2, 0),  # reg 76
    "HOLD_PTOUSER_START_DISCHARGE": 300,  # reg 116
    "FUNC_AC_CHARGE": True,  # reg 21 bit 7
}
LOCAL_125 = {"HOLD_SYSTEM_CHARGE_SOC_LIMIT": 95}  # reg 227

# Cloud named-parameter read of the same device (portal names, strings).
CLOUD_0 = {
    "HOLD_AC_CHARGE_POWER_CMD": "7.1",
    "HOLD_AC_CHARGE_START_HOUR": "01",
    "HOLD_AC_CHARGE_START_MINUTE": "30",
    "HOLD_AC_CHARGE_START_HOUR_1": "13",  # window-2 start hour: reg 70
    "HOLD_AC_CHARGE_START_MINUTE_1": "45",
    "HOLD_FORCED_CHARGE_START_HOUR": "06",
    "HOLD_FORCED_CHARGE_START_MINUTE": "45",
    "HOLD_P_TO_USER_START_DISCHG": "800",
    "FUNC_AC_CHARGE": True,
    "CLOUD_ONLY_FIELD": "x",  # no known register
}
CLOUD_127 = {"HOLD_SYSTEM_CHARGE_SOC_LIMIT": "90"}


class Rig:
    """Real HybridInverter; scripted per-range local and cloud responses."""

    def __init__(self) -> None:
        self.local: dict[int, Any] = {0: dict(LOCAL_0), 125: dict(LOCAL_125)}
        self.cloud: dict[int, Any] = {0: dict(CLOUD_0), 127: dict(CLOUD_127), 240: {}}
        client = Mock(spec=LuxpowerClient)
        client.username = "user@example.com"
        client.api = Mock()
        client.api.control = Mock()
        client.api.control.read_parameters = AsyncMock(side_effect=self._cloud)
        self.inverter = HybridInverter(
            client=client, serial_number="1234567890", model="FlexBOSS21"
        )
        transport = Mock()
        transport.read_named_parameters = AsyncMock(side_effect=self._local)
        self.inverter._transport = transport

    async def _local(self, start: int, count: int) -> dict[str, Any]:
        entry = self.local[start]
        if isinstance(entry, BaseException):
            raise entry
        return dict(entry)

    async def _cloud(self, serial: str, start: int, count: int) -> Any:
        entry = self.cloud[start]
        if isinstance(entry, BaseException):
            raise entry
        response = Mock()
        response.parameters = dict(entry)
        return response

    def link(self, *, up: bool) -> None:
        self.inverter._transport_consecutive_failures = 0 if up else TRANSPORT_LINK_DOWN_THRESHOLD

    async def fetch(self) -> ParameterFreshness:
        await self.inverter._fetch_parameters()
        freshness = self.inverter.parameter_freshness
        assert freshness is not None
        return freshness


class TestCanonicalMapping:
    def test_register_68_to_71_names_resolve_per_source(self) -> None:
        """The collision: reg 68-70's local names are cloud window-2 fields."""
        assert parameter_register("HOLD_AC_CHARGE_START_HOUR_1", "local") == 68
        assert parameter_register("HOLD_AC_CHARGE_START_HOUR_1", "cloud") == 70
        assert parameter_register("HOLD_AC_CHARGE_START_MINUTE_1", "local") == 69
        assert parameter_register("HOLD_AC_CHARGE_START_MINUTE_1", "cloud") == 70
        assert parameter_register("HOLD_AC_CHARGE_END_HOUR_1", "local") == 70
        assert parameter_register("HOLD_AC_CHARGE_END_HOUR_1", "cloud") == 71
        # Reg 71: one name, the same boundary in both sources.
        assert parameter_register("HOLD_AC_CHARGE_END_MINUTE_1", "local") == 71
        assert parameter_register("HOLD_AC_CHARGE_END_MINUTE_1", "cloud") == 71

    def test_aliases_of_one_setting(self) -> None:
        assert parameter_keys_for_register(68, "cloud") == {
            "HOLD_AC_CHARGE_START_HOUR",
            "HOLD_AC_CHARGE_START_MINUTE",
        }
        assert {"HOLD_AC_CHARGE_START_HOUR_1", "68"} <= parameter_keys_for_register(68, "local")
        assert parameter_keys_for_register(116, "cloud") == {"HOLD_P_TO_USER_START_DISCHG"}
        assert "HOLD_PTOUSER_START_DISCHARGE" in parameter_keys_for_register(116, "local")
        assert parameter_keys_for_register(66, "cloud") == {"HOLD_AC_CHARGE_POWER_CMD"}
        assert parameter_keys_for_register(209, "cloud") == {
            "LSP_HOLD_DIS_CHG_POWER_TIME_37",
            "LSP_HOLD_DIS_CHG_POWER_TIME_38",
        }

    def test_other_names(self) -> None:
        assert parameter_register("HOLD_P_TO_USER_START_DISCHG", "cloud") == 116
        assert parameter_register("HOLD_PTOUSER_START_DISCHARGE", "local") == 116
        assert parameter_register("HOLD_FORCED_CHARGE_START_HOUR", "cloud") == 76
        assert parameter_register("HOLD_GEN_END_MINUTE_2", "cloud") == 259
        assert parameter_register("FUNC_AC_CHARGE", "cloud") == 21
        # Local-only spellings of registers the cloud names its own way.
        assert parameter_register("HOLD_PTOUSER_START_DISCHARGE", "cloud") is None
        assert parameter_register("HOLD_FORCED_CHARGE_TIME_0_START", "cloud") is None
        assert parameter_register("300", "local") == 300
        assert parameter_register("300", "cloud") is None
        assert parameter_register("CLOUD_ONLY_FIELD", "cloud") is None

    @pytest.mark.parametrize("capture", sorted(CAPTURES.glob("*.json")), ids=lambda p: p.stem)
    def test_cloud_names_resolve_inside_their_probe_block(self, capture: Path) -> None:
        """Every cloud name the mapping resolves lies in the register block
        the live cloud probe returned it for — evidence for the cloud side."""
        data = json.loads(capture.read_text())
        resolved = 0
        for block in data.get("register_blocks", []):
            for key in block["parameter_keys"]:
                register = parameter_register(key, "cloud")
                if register is None:
                    continue
                resolved += 1
                assert block["start_register"] <= register <= block["end_register"], (
                    key,
                    register,
                    block["start_register"],
                    block["end_register"],
                )
        assert resolved > 0


class TestReadRecords:
    @pytest.mark.asyncio
    async def test_complete_local_read(self) -> None:
        rig = Rig()
        freshness = await rig.fetch()

        assert rig.inverter.parameters == {**LOCAL_0, **LOCAL_125}  # shape unchanged
        read = freshness.last_read
        assert (read.generation, read.source, read.complete) == (1, "local", True)
        assert read.registers == frozenset(range(250))
        assert read.keys == {*LOCAL_0, *LOCAL_125}
        assert freshness.keys() == rig.inverter.parameters.keys()
        observation = freshness.observation("HOLD_AC_CHARGE_START_HOUR_1")
        assert observation is not None
        assert (observation.source, observation.register) == ("local", 68)
        assert freshness.register_source(68) == "local"
        assert freshness.superseded_keys() == frozenset()

    @pytest.mark.asyncio
    async def test_unresolved_cloud_key_keeps_its_range_span(self) -> None:
        rig = Rig()
        rig.link(up=False)
        rig.cloud[127] = {"SHARED_FIELD": "1"}
        rig.cloud[240] = {"SHARED_FIELD": "1"}
        freshness = await rig.fetch()

        only = freshness.observation("CLOUD_ONLY_FIELD")
        assert only is not None and only.register is None and only.span == (0, 126)
        shared = freshness.observation("SHARED_FIELD")
        assert shared is not None and shared.span == (240, 253)  # both ranges

    @pytest.mark.asyncio
    async def test_total_failure_installs_nothing(self) -> None:
        rig = Rig()
        before = await rig.fetch()
        rig.local = {0: TimeoutError(), 125: TimeoutError()}

        await rig.inverter._fetch_parameters()

        assert rig.inverter.parameter_freshness is before

    @pytest.mark.asyncio
    async def test_external_replacement_or_key_change_drops_the_snapshot(self) -> None:
        rig = Rig()
        await rig.fetch()
        assert rig.inverter.parameters is not None
        rig.inverter.parameters["EXTRA"] = 1
        assert rig.inverter.parameter_freshness is None
        del rig.inverter.parameters["EXTRA"]
        assert rig.inverter.parameter_freshness is not None
        rig.inverter.parameters = dict(rig.inverter.parameters)
        assert rig.inverter.parameter_freshness is None

        # The next read after an external dict has no history for carried keys.
        rig.local[125] = TimeoutError()
        freshness = await rig.fetch()
        assert freshness.observation("HOLD_SYSTEM_CHARGE_SOC_LIMIT") is None
        assert freshness.is_current("HOLD_SYSTEM_CHARGE_SOC_LIMIT") is False
        assert freshness.unknown_keys() == {"HOLD_SYSTEM_CHARGE_SOC_LIMIT"}

    @pytest.mark.asyncio
    async def test_in_place_value_change_drops_the_snapshot(self) -> None:
        """Codex #416 L1: replacing an existing value in place (no key added
        or removed) must not keep provenance the library never read — here
        a cloud-format window-2 hour under reg 68's local name."""
        rig = Rig()
        await rig.fetch()
        params = rig.inverter.parameters
        assert params is not None
        original = params["HOLD_AC_CHARGE_START_HOUR_1"]

        params["HOLD_AC_CHARGE_START_HOUR_1"] = "13"
        assert rig.inverter.parameter_freshness is None
        params["HOLD_AC_CHARGE_START_HOUR_1"] = original + 1  # same type
        assert rig.inverter.parameter_freshness is None
        params["HOLD_AC_CHARGE_START_HOUR_1"] = float(original)  # equal, new type
        assert rig.inverter.parameter_freshness is None
        params["HOLD_AC_CHARGE_START_HOUR_1"] = original  # restored exactly
        assert rig.inverter.parameter_freshness is not None

        # An edited value is not carried forward with the old provenance.
        params["HOLD_SYSTEM_CHARGE_SOC_LIMIT"] = 50
        rig.local[125] = TimeoutError()
        freshness = await rig.fetch()
        assert freshness.observation("HOLD_SYSTEM_CHARGE_SOC_LIMIT") is None
        assert freshness.unknown_keys() == {"HOLD_SYSTEM_CHARGE_SOC_LIMIT"}
        assert rig.inverter.parameters["HOLD_SYSTEM_CHARGE_SOC_LIMIT"] == 50  # type: ignore[index]

    @pytest.mark.asyncio
    async def test_write_during_read_is_flagged(self) -> None:
        rig = Rig()

        async def _local(start: int, count: int) -> dict[str, Any]:
            rig.inverter._invalidate_parameters_cache()
            return dict(rig.local[start])

        rig.inverter._transport.read_named_parameters = AsyncMock(side_effect=_local)
        freshness = await rig.fetch()

        assert freshness.last_read.write_during_read is True

    @pytest.mark.asyncio
    async def test_concurrent_fetches_serialize_and_describe_the_final_dict(self) -> None:
        rig = Rig()
        await asyncio.gather(rig.inverter._fetch_parameters(), rig.inverter._fetch_parameters())

        freshness = rig.inverter.parameter_freshness
        assert freshness is not None
        assert freshness.generation == 2
        assert freshness.keys() == rig.inverter.parameters.keys()  # type: ignore[union-attr]


class TestTransitions:
    @pytest.mark.asyncio
    async def test_partial_cloud_read_supersedes_the_carried_local_aliases(self) -> None:
        """Codex PR #737 round 2: link down, only the cloud base range
        succeeds; #282 merges it over the local dict. The carried local
        aliases of the re-read registers are superseded, the cloud fields are
        current, and registers the failed range covers keep their values."""
        rig = Rig()
        await rig.fetch()
        rig.link(up=False)
        rig.cloud[127] = OSError("DATAFRAME_TIMEOUT")
        rig.cloud[240] = OSError("DATAFRAME_TIMEOUT")

        freshness = await rig.fetch()

        params = rig.inverter.parameters
        assert params is not None
        assert params["HOLD_FORCED_CHARGE_TIME_0_START"] == _pack(2, 0)  # carried
        assert rig.inverter.parameters_complete is False
        assert freshness.last_read.complete is False
        assert freshness.is_current("HOLD_FORCED_CHARGE_TIME_0_START") is False
        assert freshness.is_current("HOLD_PTOUSER_START_DISCHARGE") is False
        assert freshness.current_keys_for_register(76) == {
            "HOLD_FORCED_CHARGE_START_HOUR",
            "HOLD_FORCED_CHARGE_START_MINUTE",
        }
        assert freshness.current_keys_for_register(116) == {"HOLD_P_TO_USER_START_DISCHG"}
        # Reg 227 lies in the failed cloud range: the local value is current.
        assert freshness.is_current("HOLD_SYSTEM_CHARGE_SOC_LIMIT") is True
        assert freshness.register_source(227) == "local"
        # HOLD_AC_CHARGE_START_{HOUR,MINUTE}_1 were overwritten by the cloud
        # (its window-2 start fields): current, now describing reg 70.
        assert freshness.superseded_keys() == {
            "HOLD_AC_CHARGE_END_HOUR_1",  # reg 70 (local)
            "HOLD_AC_CHARGE_END_MINUTE_1",  # reg 71 (local)
            "HOLD_FORCED_CHARGE_TIME_0_START",
            "HOLD_PTOUSER_START_DISCHARGE",
        }

    @pytest.mark.asyncio
    async def test_collision_name_follows_the_source_that_wrote_it(self) -> None:
        """Codex PR #737 round 3 F1, library level: one name, two settings."""
        rig = Rig()
        local = await rig.fetch()
        first = local.observation("HOLD_AC_CHARGE_START_HOUR_1")
        assert first is not None and first.register == 68

        rig.link(up=False)
        cloud = await rig.fetch()
        second = cloud.observation("HOLD_AC_CHARGE_START_HOUR_1")
        assert second is not None
        assert (second.source, second.register) == ("cloud", 70)
        assert cloud.current_keys_for_register(68) == {
            "HOLD_AC_CHARGE_START_HOUR",
            "HOLD_AC_CHARGE_START_MINUTE",
        }

    @pytest.mark.asyncio
    async def test_complete_cloud_read_refreshes_registers_without_local_aliases(self) -> None:
        """Codex PR #737 round 3 F2, library level: a complete cloud read
        refreshed reg 68 although no local alias for it came back — absence
        of the local key is not a stale observation of it."""
        rig = Rig()
        await rig.fetch()
        rig.link(up=False)
        freshness = await rig.fetch()

        assert freshness.last_read.complete is True
        assert 68 in freshness.last_read.registers
        assert freshness.register_source(68) == "cloud"
        assert "HOLD_FORCED_CHARGE_TIME_0_START" not in rig.inverter.parameters  # type: ignore[operator]
        assert freshness.current_keys_for_register(76) == {
            "HOLD_FORCED_CHARGE_START_HOUR",
            "HOLD_FORCED_CHARGE_START_MINUTE",
        }

    @pytest.mark.asyncio
    async def test_link_flap_back_to_a_partial_local_read(self) -> None:
        """local → cloud → partial local (range 125 fails): local keys win
        where re-read; cloud keys beyond the re-read registers stay current."""
        rig = Rig()
        await rig.fetch()
        rig.link(up=False)
        await rig.fetch()
        rig.link(up=True)
        rig.local[125] = TimeoutError()

        freshness = await rig.fetch()

        assert freshness.last_read.source == "local"
        assert freshness.current_keys_for_register(76) == {"HOLD_FORCED_CHARGE_TIME_0_START"}
        assert freshness.is_current("HOLD_FORCED_CHARGE_START_HOUR") is False
        assert freshness.is_current("HOLD_P_TO_USER_START_DISCHG") is False
        # Cloud reg 227 (range 127-253) was not re-read locally.
        assert freshness.is_current("HOLD_SYSTEM_CHARGE_SOC_LIMIT") is True
        assert freshness.register_source(227) == "cloud"
        # Unresolved cloud key (span 0-126): regs 125-126 were not re-read.
        assert freshness.is_current("CLOUD_ONLY_FIELD") is True

        # A complete local read leaves only local keys, all current.
        rig.local[125] = dict(LOCAL_125)
        freshness = await rig.fetch()
        assert rig.inverter.parameters == {**LOCAL_0, **LOCAL_125}
        assert freshness.superseded_keys() == frozenset()
        assert freshness.generation == 4

    @pytest.mark.asyncio
    async def test_retired_aliases_return_when_their_source_reads_again(self) -> None:
        rig = Rig()
        await rig.fetch()
        rig.link(up=False)
        rig.cloud[127] = OSError("x")
        await rig.fetch()
        rig.link(up=True)
        rig.local[125] = TimeoutError()

        freshness = await rig.fetch()

        assert freshness.is_current("HOLD_PTOUSER_START_DISCHARGE") is True
        assert freshness.is_current("HOLD_P_TO_USER_START_DISCHG") is False
        assert freshness.current_keys_for_register(116) == {"HOLD_PTOUSER_START_DISCHARGE"}
