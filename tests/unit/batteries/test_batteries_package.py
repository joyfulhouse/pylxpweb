"""Unit tests for the standalone inverter-agnostic pylxpweb.batteries package."""

from __future__ import annotations

import pytest

from pylxpweb.batteries import (
    BatteryData,
    BatteryModbusTransport,
    EG4MasterProtocol,
    EG4SlaveProtocol,
    check_bank_capacity_consistency,
    detect_protocol,
    sanitize_bank_serials,
    validate_battery_serial,
)


class TestValidateBatterySerial:
    @pytest.mark.parametrize(
        "serial",
        ["BAT123456789", "EG4-LL-001234", "AB123456", "SN_9876543210"],
    )
    def test_accepts_plausible_serials(self, serial: str) -> None:
        assert validate_battery_serial(serial) == serial

    @pytest.mark.parametrize(
        "garbage",
        [
            None,
            "",
            "   ",
            "A" + "\ufffd" * 15,  # #574 0x41F4 + 0xFFFF padding
            "0000000000",
            "FFFFFFFF",
            "AAAAAA",
            "bad\x00serial",
            "short",
            "has spaces 123",
        ],
    )
    def test_rejects_garbage_and_placeholder_serials(self, garbage: str | None) -> None:
        assert validate_battery_serial(garbage) is None

    def test_sanitize_bank_serials_rejects_duplicates_across_packs(self) -> None:
        packs = [
            BatteryData(battery_index=0, serial_number="DUP1234567"),
            BatteryData(battery_index=1, serial_number="DUP1234567"),
            BatteryData(battery_index=2, serial_number="UNIQ987654"),
            BatteryData(battery_index=3, serial_number="A\ufffd\ufffd\ufffd\ufffd\ufffd"),
        ]
        sanitized = sanitize_bank_serials(packs)
        assert sanitized == {0: None, 1: None, 2: "UNIQ987654", 3: None}


class TestBankCapacityConsistency:
    def test_consistent_bank_reconstructs_master_soc(self) -> None:
        # 2x 280 Ah bank: total full = 560 Ah -> 56000 ticks (no wrap)
        # Master remaining = 210 Ah (75%), Slave remaining = 140 Ah (50%) -> total 35000 ticks
        master_raw = {
            26: 35000,
            27: 56000,
            33: 5600,  # 5600 / 20 = 280.0 Ah
            41: 16,
            **{113 + i: 3300 for i in range(16)},
        }
        master = EG4MasterProtocol().decode(master_raw, battery_index=0)
        slave = BatteryData(
            battery_index=1,
            max_capacity=280.0,
            current_capacity=140.0,
            soc=50,
        )
        res = check_bank_capacity_consistency(master_raw, master, [slave])
        assert res.consistent is True
        assert res.reconstruction_outcome == "reconstructed"
        assert res.master_reconstructed.soc == 75
        assert res.master_reconstructed.current_capacity == pytest.approx(210.0)

    def test_missing_pack_triggers_reg27_mismatch(self) -> None:
        # Physical bank has 3x 280 Ah (84000 mod 65536 = 18464), but only 1 slave read
        master_raw = {26: 10000, 27: 84000 % 65536, 33: 5600}
        master = EG4MasterProtocol().decode(master_raw, battery_index=0)
        slave = BatteryData(battery_index=1, max_capacity=280.0, current_capacity=140.0, soc=50)
        res = check_bank_capacity_consistency(master_raw, master, [slave])
        assert res.consistent is False
        assert res.reconstruction_outcome == "full_capacity_mismatch"
        assert res.master_reconstructed.soc is None

    def test_standalone_exports_available(self) -> None:
        assert BatteryModbusTransport is not None
        assert isinstance(detect_protocol({0: 0, 1: 0, 2: 0}), EG4MasterProtocol)
        assert isinstance(detect_protocol({0: 5300, 1: 100, 2: 3300}), EG4SlaveProtocol)
