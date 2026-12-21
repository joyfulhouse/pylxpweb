"""A dropped bms_data read must not blank the runtime's BMS-derived fields.

Regression for joyfulhouse/pylxpweb#441. ``read_all_input_data`` treats a failed
or short ``bms_data`` group read (input registers 80-112) as non-fatal and still
returns a runtime built from the remaining groups. Before the fix that runtime
had every 80-112-derived field set to None (``battery_current`` reg 98,
``temperature_t1`` reg 108, BMS charge/discharge limits 81-82) and lost the BMS
fallback in ``fault_code`` / ``warning_code`` (regs 99/100), and
``BaseInverter._fetch_combined_input_data`` installed it. The last good
80-112 values are now carried forward; with no previous good read the fields
stay None (nothing is invented).
"""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from unittest.mock import patch

import pytest

from pylxpweb.transports.modbus import ModbusTransport

_BMS_GROUP_START = 80

# Raw register values for a healthy cycle (DIV_10 scaling on 81/82/98/108).
_GOOD_REGS: dict[int, int] = {
    4: 534,  # battery voltage 53.4 V (power group)
    5: (100 << 8) | 82,  # SOC 82 / SOH 100
    81: 1000,  # bms_charge_current_limit 100.0 A
    82: 1500,  # bms_discharge_current_limit 150.0 A
    96: 1,  # one battery in the bank
    98: 150,  # battery_current 15.0 A
    99: 4,  # BMS-only fault (inverter fault regs 60-61 stay 0)
    100: 8,  # BMS-only warning (inverter warning regs 62-63 stay 0)
    108: 254,  # temperature_t1 25.4 C
}


def _fake_read(
    *, fail_bms: bool = False, short_bms: bool = False
) -> Callable[[int, int], Coroutine[None, None, list[int]]]:
    async def fake_read(start: int, count: int) -> list[int]:
        if start == _BMS_GROUP_START and fail_bms:
            raise OSError("simulated dropped Modbus request")
        n = 5 if (start == _BMS_GROUP_START and short_bms) else count
        return [_GOOD_REGS.get(start + i, 0) for i in range(n)]

    return fake_read


def _transport() -> ModbusTransport:
    t = ModbusTransport(host="192.168.1.100", serial="CE12345678")
    t.pv_string_count = 3  # skip the pv4-6 extended read
    return t


async def _combined(transport: ModbusTransport, **kwargs: bool):  # type: ignore[no-untyped-def]
    with (
        patch.object(transport, "_read_input_registers", side_effect=_fake_read(**kwargs)),
        # The individual battery block (5000+) is irrelevant here.
        patch.object(transport, "_read_battery_header_registers", return_value=None),
        patch.object(transport, "_read_individual_battery_registers", return_value=None),
    ):
        return await transport.read_all_input_data()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [{"fail_bms": True}, {"short_bms": True}])
async def test_bms_drop_keeps_last_good_bms_runtime_fields(failure: dict[str, bool]) -> None:
    transport = _transport()

    good_runtime, _energy, good_battery = await _combined(transport)
    assert good_battery is not None
    assert good_runtime.battery_current == pytest.approx(15.0)
    assert good_runtime.temperature_t1 == pytest.approx(25.4)
    assert good_runtime.bms_charge_current_limit == pytest.approx(100.0)
    assert good_runtime.bms_discharge_current_limit == pytest.approx(150.0)
    assert good_runtime.fault_code == 4
    assert good_runtime.warning_code == 8

    runtime, energy, battery = await _combined(transport, **failure)

    # Battery bank is still suppressed so the caller keeps its cache (#261).
    assert battery is None
    assert energy is not None
    # BMS-derived runtime fields carry the last good values instead of None/0.
    assert runtime.battery_current == pytest.approx(15.0)
    assert runtime.temperature_t1 == pytest.approx(25.4)
    assert runtime.bms_charge_current_limit == pytest.approx(100.0)
    assert runtime.bms_discharge_current_limit == pytest.approx(150.0)
    assert runtime.fault_code == 4
    assert runtime.warning_code == 8
    # Non-BMS fields still come from this cycle's read.
    assert runtime.battery_soc == 82


@pytest.mark.asyncio
async def test_bms_drop_without_previous_good_read_stays_none() -> None:
    transport = _transport()

    runtime, _energy, battery = await _combined(transport, fail_bms=True)

    assert battery is None
    assert runtime.battery_current is None
    assert runtime.temperature_t1 is None
    assert runtime.bms_charge_current_limit is None
    assert runtime.bms_discharge_current_limit is None
    # Inverter-side status code alone (known healthy 0), as before (#261).
    assert runtime.fault_code == 0
    assert runtime.warning_code == 0


@pytest.mark.asyncio
async def test_fresh_bms_read_replaces_carried_values() -> None:
    transport = _transport()
    await _combined(transport)

    _GOOD_REGS_BACKUP = dict(_GOOD_REGS)
    try:
        _GOOD_REGS[98] = 0xFFFF - 49  # -5.0 A (signed), i.e. discharging
        _GOOD_REGS[99] = 0
        runtime, _energy, battery = await _combined(transport)
    finally:
        _GOOD_REGS.clear()
        _GOOD_REGS.update(_GOOD_REGS_BACKUP)

    assert battery is not None
    assert runtime.battery_current == pytest.approx(-5.0)
    assert runtime.fault_code == 0

    # A later drop now carries the newer values, not the first cycle's.
    dropped, _energy, _battery = await _combined(transport, fail_bms=True)
    assert dropped.battery_current == pytest.approx(-5.0)
    assert dropped.fault_code == 0
