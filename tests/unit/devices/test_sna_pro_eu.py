"""Replay the CHAA-0606 dongle capture in eg4_web_monitor#760, comment 7725545883."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from pylxpweb.devices.inverters import GridType, InverterFamily, InverterModelInfo
from pylxpweb.devices.inverters.base import BaseInverter
from pylxpweb.transports.data import InverterEnergyData, InverterRuntimeData
from pylxpweb.transports.discovery import get_model_family_name


async def discover(code: int = 16390) -> tuple[BaseInverter, MagicMock]:
    transport = MagicMock(serial="TEST")
    transport.read_parameters = AsyncMock(side_effect=[{19: code}, {0: 6885, 1: 1}])
    inverter = await BaseInverter.from_dongle_transport(transport, model="18kPV")
    inverter.validate_data = True
    return inverter, transport


@pytest.mark.parametrize("word127", [6760, 6782, 6803])
@pytest.mark.parametrize("combined", [True, False])
async def test_capture(word127: int, combined: bool) -> None:
    inverter, transport = await discover()
    assert inverter.device_type_code == 0x4006
    assert inverter.model_family == InverterFamily.UNKNOWN
    assert get_model_family_name(16390) == "UNKNOWN"
    assert inverter.grid_type == GridType.SINGLE_PHASE
    assert inverter.model == "SNA PRO-EU 6.5K"
    assert inverter.features.model_info.raw_value == 0x00011AE5
    assert inverter.features.model_info.power_rating == 7
    assert inverter.power_rating_kw == 0
    frame = InverterRuntimeData.from_modbus_registers(
        {20: 2301, 21: 10048, 22: 4172, 127: word127, 128: 0}
    )
    if combined:
        transport.read_all_input_data = AsyncMock(return_value=(frame, InverterEnergyData(), None))
        await inverter._fetch_combined_input_data()
    else:
        transport.read_runtime = AsyncMock(return_value=frame)
        await inverter._fetch_runtime()
    assert inverter.eps_voltage_r == 230.1
    assert inverter.eps_voltage_s is None
    assert inverter.eps_voltage_t is None
    assert inverter.transport_runtime is not None
    assert inverter.transport_runtime.eps_l1_voltage is None
    assert inverter.transport_runtime.eps_l2_voltage is None
    assert frame.is_corrupt()  # original shared frame retains split-phase validation


@pytest.mark.parametrize("code", [16389, 16391, 38, 2092])
async def test_other_codes_retain_canary(code: int) -> None:
    inverter, transport = await discover(code)
    transport.read_runtime = AsyncMock(return_value=InverterRuntimeData(eps_l1_voltage=676))
    await inverter._fetch_runtime()
    assert inverter.transport_runtime is None
    assert "PRO-EU" not in inverter.model


async def test_eps_and_unrelated_canaries_keep_good_cache() -> None:
    inverter, transport = await discover()
    transport.read_runtime = AsyncMock(
        side_effect=[
            InverterRuntimeData(eps_voltage_r=230.1),
            InverterRuntimeData(eps_voltage_r=6553.5),
            InverterRuntimeData(battery_soc=255),
            InverterRuntimeData(pv1_voltage=6553.5),
        ]
    )
    for _ in range(4):
        await inverter._fetch_runtime()
        assert inverter.eps_voltage_r == 230.1
    assert InverterModelInfo(power_rating=6).get_model_name(16390) == "SNA PRO-EU"


async def test_read_only_on_redetection() -> None:
    from pylxpweb.devices.inverters import InverterFeatures

    inverter, _ = await discover()
    inverter.parameters = {
        "HOLD_DEVICE_TYPE_CODE": 16390,
        "SNA_HOLD_QUICK_CHARGE_MINUTE": 0,
        "_12K_HOLD_GRID_PEAK_SHAVING_POWER": 0,
        "FUNC_DRMS_EN": 1,
    }
    features = await inverter.detect_features(force=True)
    assert features.model_info.raw_value == 0x00011AE5
    assert not features.quick_charge_minute
    assert not features.discharge_recovery_hysteresis
    assert not features.grid_peak_shaving
    assert not features.drms_support
    for family in (InverterFamily.UNKNOWN, InverterFamily.EG4_OFFGRID):
        rebuilt = InverterFeatures.from_family(family, 16390)
        assert rebuilt is not None
        assert rebuilt.model_family == InverterFamily.UNKNOWN
        assert not rebuilt.split_phase


async def test_unknown_transport_decodes_without_leg_power(monkeypatch: pytest.MonkeyPatch) -> None:
    from pylxpweb.transports.dongle import DongleTransport

    transport = DongleTransport(
        "localhost", "TESTDONGLE", "TESTDEVICE", inverter_family=InverterFamily.UNKNOWN
    )
    transport.split_phase = True
    monkeypatch.setattr(transport, "connect", AsyncMock())
    monkeypatch.setattr(
        transport, "read_parameters", AsyncMock(side_effect=[{19: 16390}, {0: 6885, 1: 1}])
    )
    monkeypatch.setattr(
        transport,
        "_read_register_groups",
        AsyncMock(
            return_value={20: 2301, 127: 6760, 128: 0, 129: 900, 130: 900, 131: 920, 132: 920}
        ),
    )
    inverter = await BaseInverter.from_dongle_transport(transport)
    await inverter._fetch_runtime()
    assert inverter.eps_voltage_r == 230.1
    assert inverter.eps_power_l1 is inverter.eps_power_l2 is None
    assert inverter.eps_apparent_power_l1 is inverter.eps_apparent_power_l2 is None
    assert inverter.eps_power != 1800
    assert inverter.transport_runtime is not None
    assert inverter.transport_runtime.eps_l1_power is None
