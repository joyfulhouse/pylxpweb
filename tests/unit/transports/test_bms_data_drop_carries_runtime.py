"""A dropped bms_data read must not blank the runtime's BMS-derived fields.

Regression for joyfulhouse/pylxpweb#441. ``read_all_input_data`` treats a failed
or short ``bms_data`` group read (input registers 80-112) as non-fatal and still
returns a runtime built from the remaining groups. Before the fix
``BaseInverter._fetch_combined_input_data`` installed that runtime, so every
80-112-derived field (``battery_current`` reg 98, ``temperature_t1`` reg 108,
the BMS charge/discharge limits 81-82, ...) went to None and the BMS fallback in
``fault_code`` / ``warning_code`` (regs 99/100) collapsed to the inverter code.

The fix carries those fields forward from the last *accepted* runtime (one
that passed validation, from either read path). The fault/warning codes are
re-merged from the current inverter code and the last accepted raw BMS code.
With no earlier runtime the fields stay None.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from pylxpweb.devices.inverters.base import BaseInverter
from pylxpweb.transports.data import (
    InverterEnergyData,
    InverterRuntimeData,
    _bms_runtime_field_names,
)
from pylxpweb.transports.modbus import ModbusTransport

_BMS_SPAN = range(80, 113)


def _regs(
    *,
    soc: int = 82,
    bms: dict[int, int] | None = None,
    inverter_fault: int = 0,
    inverter_warning: int = 0,
) -> dict[int, int]:
    """Input-register snapshot: groups 0-79 always, 80-112 only when ``bms``."""
    regs = dict.fromkeys(range(80), 0)
    regs[4] = 534  # battery voltage 53.4 V
    regs[5] = (100 << 8) | soc  # SOH 100 / SOC
    regs[60] = inverter_fault  # fault_code low word (regs 60-61)
    regs[62] = inverter_warning  # warning_code low word (regs 62-63)
    if bms is not None:
        regs.update(dict.fromkeys(_BMS_SPAN, 0))
        regs.update(bms)
    return regs


_GOOD_BMS = {
    81: 1000,  # bms_charge_current_limit 100.0 A
    82: 1500,  # bms_discharge_current_limit 150.0 A
    96: 1,  # one battery
    98: 150,  # battery_current 15.0 A
    99: 4,  # BMS-only fault
    100: 8,  # BMS-only warning
    103: 300,  # bms_max_cell_temperature 30.0 C
    108: 254,  # temperature_t1 25.4 C
}


def _frame(**kwargs: object) -> InverterRuntimeData:
    return InverterRuntimeData.from_modbus_registers(_regs(**kwargs))  # type: ignore[arg-type]


async def _inverter() -> tuple[BaseInverter, MagicMock]:
    transport = MagicMock(serial="CE12345678")
    transport.read_parameters = AsyncMock(side_effect=[{19: 2092}, {0: 0, 1: 0}])
    inverter = await BaseInverter.from_dongle_transport(transport, model="18kPV")
    inverter.validate_data = True
    return inverter, transport


async def _combined(
    inverter: BaseInverter, transport: MagicMock, runtime: InverterRuntimeData, today: float
) -> InverterEnergyData:
    energy = InverterEnergyData(pv_energy_today=today, pv_energy_total=1000.0)
    transport.read_all_input_data = AsyncMock(return_value=(runtime, energy, None))
    await inverter._fetch_combined_input_data()
    return energy


def _installed(inverter: BaseInverter) -> InverterRuntimeData:
    runtime = inverter.transport_runtime
    assert runtime is not None
    return runtime


class TestRuntimeFrameBookkeeping:
    def test_dropped_bms_group_is_flagged(self) -> None:
        assert _frame(bms=_GOOD_BMS).bms_data_missing is False
        assert _frame(bms=None).bms_data_missing is True

    def test_carried_field_set_covers_every_bms_derived_field(self) -> None:
        """Every runtime field that changes when 80-112 is removed is carried."""
        busy = {address: 1 + (address % 7) for address in _BMS_SPAN}
        for family in ("EG4_HYBRID", "EG4_OFFGRID", "LXP"):
            full = InverterRuntimeData.from_modbus_registers(_regs(bms=busy), family)
            dropped = InverterRuntimeData.from_modbus_registers(_regs(bms=None), family)
            changed = {
                name
                for name in vars(full)
                if not name.startswith("_")
                and name != "timestamp"
                and getattr(full, name) != getattr(dropped, name)
            }
            carried = set(_bms_runtime_field_names()) | {"fault_code", "warning_code"}
            assert changed <= carried, changed - carried


class TestCombinedReadCarriesLastAcceptedBms:
    @pytest.mark.asyncio
    async def test_drop_keeps_bms_fields_and_updates_the_rest(self) -> None:
        inverter, transport = await _inverter()
        await _combined(inverter, transport, _frame(soc=82, bms=_GOOD_BMS), today=1.0)

        energy = await _combined(inverter, transport, _frame(soc=74, bms=None), today=1.5)

        runtime = _installed(inverter)
        assert runtime.battery_current == pytest.approx(15.0)
        assert runtime.temperature_t1 == pytest.approx(25.4)
        assert runtime.bms_charge_current_limit == pytest.approx(100.0)
        assert runtime.bms_discharge_current_limit == pytest.approx(150.0)
        assert runtime.bms_max_cell_temperature == pytest.approx(30.0)
        assert runtime.fault_code == 4  # BMS-only fault must not become 0
        assert runtime.warning_code == 8
        # Non-BMS fields come from this cycle, and energy is committed.
        assert runtime.battery_soc == 74
        assert inverter._transport_energy is energy

    @pytest.mark.asyncio
    async def test_drop_without_previous_runtime_stays_none(self) -> None:
        inverter, transport = await _inverter()

        await _combined(inverter, transport, _frame(bms=None), today=1.0)

        runtime = _installed(inverter)
        assert runtime.battery_current is None
        assert runtime.temperature_t1 is None
        assert runtime.bms_charge_current_limit is None
        assert runtime.bms_discharge_current_limit is None
        assert runtime.fault_code == 0  # known-healthy inverter code (#261)
        assert runtime.warning_code == 0

    @pytest.mark.asyncio
    async def test_rejected_corrupt_frame_is_never_carried(self) -> None:
        inverter, transport = await _inverter()
        await _combined(inverter, transport, _frame(soc=82, bms=_GOOD_BMS), today=1.0)

        corrupt = {**_GOOD_BMS, 103: 2000, 98: 990}  # 200.0 C -> canary rejects
        await _combined(inverter, transport, _frame(soc=80, bms=corrupt), today=1.2)
        assert _installed(inverter).battery_soc == 82  # rejected, cache kept

        energy = await _combined(inverter, transport, _frame(soc=74, bms=None), today=1.5)

        runtime = _installed(inverter)
        assert runtime.bms_max_cell_temperature == pytest.approx(30.0)
        assert runtime.battery_current == pytest.approx(15.0)
        assert runtime.battery_soc == 74
        assert inverter._transport_energy is energy

    @pytest.mark.asyncio
    async def test_individual_runtime_read_becomes_the_carry_source(self) -> None:
        inverter, transport = await _inverter()
        await _combined(inverter, transport, _frame(bms=_GOOD_BMS), today=1.0)

        # e.g. a link-recovery probe installs a fresh individual runtime read
        recovered = {**_GOOD_BMS, 98: 50, 99: 0, 100: 0}  # 5.0 A, BMS fault cleared
        transport.read_runtime = AsyncMock(return_value=_frame(bms=recovered))
        await inverter._fetch_runtime()

        await _combined(inverter, transport, _frame(bms=None), today=1.5)

        runtime = _installed(inverter)
        assert runtime.battery_current == pytest.approx(5.0)
        assert runtime.fault_code == 0  # cleared BMS fault is not resurrected
        assert runtime.warning_code == 0

    @pytest.mark.asyncio
    async def test_status_codes_use_current_inverter_half(self) -> None:
        inverter, transport = await _inverter()
        healthy_bms = {**_GOOD_BMS, 99: 0, 100: 0}
        await _combined(
            inverter, transport, _frame(bms=healthy_bms, inverter_fault=0x10), today=1.0
        )
        assert _installed(inverter).fault_code == 0x10

        # Inverter fault cleared on the dropped cycle: not resurrected.
        await _combined(inverter, transport, _frame(bms=None), today=1.1)
        assert _installed(inverter).fault_code == 0

        # Active inverter fault on a dropped cycle wins over the carried BMS code.
        await _combined(inverter, transport, _frame(bms=_GOOD_BMS), today=1.2)
        await _combined(inverter, transport, _frame(bms=None, inverter_warning=0x20), today=1.3)
        runtime = _installed(inverter)
        assert runtime.fault_code == 4  # carried BMS fault, inverter fault 0
        assert runtime.warning_code == 0x20  # current inverter warning first

    @pytest.mark.asyncio
    async def test_newer_good_read_replaces_carried_values(self) -> None:
        inverter, transport = await _inverter()
        await _combined(inverter, transport, _frame(bms=_GOOD_BMS), today=1.0)
        newer = {**_GOOD_BMS, 98: 0xFFFF - 49, 99: 0}  # -5.0 A, fault cleared
        await _combined(inverter, transport, _frame(bms=newer), today=1.1)

        await _combined(inverter, transport, _frame(bms=None), today=1.2)

        runtime = _installed(inverter)
        assert runtime.battery_current == pytest.approx(-5.0)
        assert runtime.fault_code == 0


@pytest.mark.asyncio
async def test_real_transport_flags_dropped_and_short_bms_reads() -> None:
    """ModbusTransport.read_all_input_data marks a dropped/short 80-112 read."""
    transport = ModbusTransport(host="192.168.1.100", serial="CE12345678")
    transport.pv_string_count = 3

    def reader(mode: str):  # type: ignore[no-untyped-def]
        async def read(start: int, count: int) -> list[int]:
            if start == 80 and mode == "fail":
                raise OSError("simulated dropped Modbus request")
            n = 5 if (start == 80 and mode == "short") else count
            return [0] * n

        return read

    for mode, missing in (("ok", False), ("fail", True), ("short", True)):
        with (
            patch.object(transport, "_read_input_registers", side_effect=reader(mode)),
            patch.object(transport, "_read_battery_header_registers", return_value=None),
            patch.object(transport, "_read_individual_battery_registers", return_value=None),
        ):
            runtime, _energy, _battery = await transport.read_all_input_data()
        assert runtime.bms_data_missing is missing, mode
