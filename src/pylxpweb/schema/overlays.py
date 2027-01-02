"""Declarative, evidence-backed overlays for the v4 baseline register schema.

Overlays apply in ascending specificity:
  family (10) -> type_code (20) -> firmware_line (40) -> firmware_version (80)

Every overlay modifies ONLY the exact properties proven to differ — never
demoting unrelated controls or adjacent registers.
"""

from __future__ import annotations

from pylxpweb.devices.inverters._features import InverterFamily
from pylxpweb.schema.models import (
    Absent,
    Add,
    Choice,
    DeviceKind,
    EvidenceGrade,
    FieldSpec,
    Narrow,
    Overlay,
    RegisterSpace,
    Replace,
    RiskClass,
    ScaledInt,
    WritePolicy,
)

OVERLAYS: tuple[Overlay, ...] = (
    # -----------------------------------------------------------------------
    # Family-level overlays (specificity = 10)
    # -----------------------------------------------------------------------
    Overlay(
        name="family:eg4_hybrid",
        kind=DeviceKind.INVERTER,
        families=frozenset({InverterFamily.EG4_HYBRID}),
        reason="Hybrid-specific input masks (I131/I132 DSP words) and bounds",
        source="HYBRID_EPS_REGISTERS.md; FAMILIES.md",
        operations=(
            (
                "eps_apparent_power_l1",
                Absent("I131 is a directional DSP word on FAAB hybrids, not apparent power"),
            ),
            (
                "eps_apparent_power_l2",
                Absent("I132 is an event counter on FAAB hybrids, not apparent power"),
            ),
            (
                "ac_charge_start_voltage",
                Narrow(min_value=40.0, max_value=57.0, source="FAAB-27 firmware trace"),
            ),
        ),
    ),
    Overlay(
        name="family:eg4_offgrid",
        kind=DeviceKind.INVERTER,
        families=frozenset({InverterFamily.EG4_OFFGRID}),
        reason=(
            "Off-grid capability masks (no grid export/sellback/peak shaving) "
            "& H161/H177/H66 overlays"
        ),
        source="FAMILIES.md; #135; #197; #289; #331; #563; #570; #817; #893",
        operations=(
            # Grid-export / sellback / peak-shaving features do not exist off-grid
            ("feed_in_grid_en", Absent("Off-grid inverters have no grid sell-back (#135)")),
            ("pv_sell_to_grid_en", Absent("Off-grid inverters have no PV sell-to-grid (#135)")),
            ("fast_zero_export", Absent("Off-grid inverters have no grid export (#135)")),
            ("grid_sell_back_power", Absent("Off-grid inverters have no grid export (#135)")),
            ("grid_peak_shaving", Absent("Off-grid inverters do not blend grid/peak shave (#197)")),
            ("grid_peak_shaving_power", Absent("No peak shaving off-grid (#197)")),
            ("grid_peak_shaving_power_2", Absent("No peak shaving off-grid (#197)")),
            ("grid_peak_shaving_soc", Absent("No peak shaving off-grid (#197)")),
            ("grid_peak_shaving_soc_2", Absent("No peak shaving off-grid (#197)")),
            ("grid_peak_shaving_volt", Absent("No peak shaving off-grid (#197)")),
            ("grid_peak_shaving_volt_2", Absent("No peak shaving off-grid (#197)")),
            ("peak_shaving_start_time_1", Absent("No peak shaving off-grid (#197)")),
            ("peak_shaving_end_time_1", Absent("No peak shaving off-grid (#197)")),
            ("peak_shaving_start_time_2", Absent("No peak shaving off-grid (#197)")),
            ("peak_shaving_end_time_2", Absent("No peak shaving off-grid (#197)")),
            ("forced_dischg_en", Absent("Forced discharge has no effect off-grid (#197)")),
            ("forced_discharge_power", Absent("Forced discharge has no effect off-grid (#197)")),
            (
                "forced_discharge_soc_limit",
                Absent("Forced discharge has no effect off-grid (#197)"),
            ),
            ("forced_discharge_start_time_1", Absent("No forced discharge schedule off-grid")),
            ("forced_discharge_end_time_1", Absent("No forced discharge schedule off-grid")),
            ("forced_discharge_start_time_2", Absent("No forced discharge schedule off-grid")),
            ("forced_discharge_end_time_2", Absent("No forced discharge schedule off-grid")),
            ("forced_discharge_start_time_3", Absent("No forced discharge schedule off-grid")),
            ("forced_discharge_end_time_3", Absent("No forced discharge schedule off-grid")),
            (
                "forced_charge_start_time_1",
                Absent("Portal rejects HOLD_FORCED_CHARGE_* off-grid (#295)"),
            ),
            (
                "forced_charge_end_time_1",
                Absent("Portal rejects HOLD_FORCED_CHARGE_* off-grid (#295)"),
            ),
            (
                "forced_charge_start_time_2",
                Absent("Portal rejects HOLD_FORCED_CHARGE_* off-grid (#295)"),
            ),
            (
                "forced_charge_end_time_2",
                Absent("Portal rejects HOLD_FORCED_CHARGE_* off-grid (#295)"),
            ),
            (
                "forced_charge_start_time_3",
                Absent("Portal rejects HOLD_FORCED_CHARGE_* off-grid (#295)"),
            ),
            (
                "forced_charge_end_time_3",
                Absent("Portal rejects HOLD_FORCED_CHARGE_* off-grid (#295)"),
            ),
            (
                "start_discharge_power_threshold",
                Absent("No parallel CT grid import steering (#272)"),
            ),
            (
                "start_charge_power_threshold",
                Absent("No parallel CT grid import steering (#272)"),
            ),
            ("battery_backup_ctrl", Absent("Rejected by 12000XP firmware (#289)")),
            ("ac_charge", Absent("H21 b7 stored but unused in off-grid firmware (#563; #570)")),
            ("ac_charge_soc_limit", Absent("H67 inactive off-grid; uses H161 instead (#331)")),
            (
                "pv_start_voltage",
                Replace(
                    write_policy=WritePolicy.READ_ONLY,
                    local_write_supported=False,
                    hazard_note="No write handler in CEAA/CCAA firmware",
                ),
            ),
            # Active off-grid AC charge stop at H161
            (
                "ac_charge_end_battery_soc",
                Add(
                    FieldSpec(
                        key="ac_charge_end_battery_soc",
                        space=RegisterSpace.HOLDING,
                        address=161,
                        codec=ScaledInt(scale=1.0, unit="%"),
                        min_value=20,
                        max_value=100,
                        local_name="HOLD_AC_CHARGE_END_BATTERY_SOC",
                        portal_key="HOLD_AC_CHARGE_END_BATTERY_SOC",
                        risk=RiskClass.ROUTINE,
                        write_policy=WritePolicy.ALLOWED,
                        grade=EvidenceGrade.FIRMWARE_PROVEN,
                        source="CEAA-05/CCAA-15 trace; #331; #570",
                    )
                ),
            ),
            # Unit overrides proven off-grid
            (
                "max_generator_input_power",
                Replace(
                    codec=ScaledInt(scale=1.0, unit="W"),
                    min_value=0.0,
                    max_value=30000.0,
                    grade=EvidenceGrade.OWNER_REPORTED,
                    source="FAMILIES.md; #289; #893 (1 W steps off-grid)",
                ),
            ),
            # Disputed unit (#817) stays read-only ONLY for H66 (never blocks other controls)
            (
                "ac_charge_power",
                Replace(
                    write_policy=WritePolicy.READ_ONLY,
                    hazard_note="Unit disputed on off-grid (% vs 0.1 kW, #817)",
                ),
            ),
            # Off-grid H20 modes (0/3/4 per CEAA-05/CCAA-15 & #893)
            (
                "pv_input_mode",
                Replace(
                    codec=Choice(
                        options=(
                            (0, "DC source input"),
                            (3, "Same for 2 MPPTs"),
                            (4, "PV1, PV2 independent"),
                        )
                    ),
                    grade=EvidenceGrade.OWNER_REPORTED,
                    source="CEAA-05 trace; #815; #893",
                ),
            ),
        ),
    ),
    # -----------------------------------------------------------------------
    # Firmware-line overlays (specificity = 40)
    # -----------------------------------------------------------------------
    Overlay(
        name="fw_line:CEAA",
        kind=DeviceKind.INVERTER,
        firmware_lines=frozenset({"CEAA"}),
        reason=(
            "12000XP / 15KXP CEAA firmware: H233 absent, I123-I126 & I171-I173 masked, "
            "H606 buzzer, #893 verified controls"
        ),
        source="CEAA-05/0709 firmware trace; #296; #544; #818; #893",
        operations=(
            ("quick_charge", Absent("CEAA firmware rejects H233 (#296; firmware trace)")),
            ("generator_power", Absent("I123 is an ARM-local 1 Hz seconds counter on CEAA (#544)")),
            ("generator_energy_today", Absent("I124 is a status bitfield on CEAA, not energy")),
            (
                "generator_energy_total",
                Absent("I125-I126 are status bitfields on CEAA, not energy"),
            ),
            ("load_energy_today", Absent("I171 absent in CEAA firmware; reads 0 (#818)")),
            ("load_energy_total", Absent("I172-I173 absent in CEAA firmware; reads 0 (#818)")),
            (
                "buzzer_excfg_enable",
                Add(
                    FieldSpec(
                        key="buzzer_excfg_enable",
                        space=RegisterSpace.HOLDING,
                        address=606,
                        codec=Choice(options=((0, "Disabled"), (1, "Enabled"))),
                        risk=RiskClass.ROUTINE,
                        write_policy=WritePolicy.ALLOWED,
                        grade=EvidenceGrade.OWNER_REPORTED,
                        source="#893 (standalone H606 buzzer on CEAA, not weekly schedule)",
                    )
                ),
            ),
        ),
    ),
    Overlay(
        name="fw_line:CCAA",
        kind=DeviceKind.INVERTER,
        firmware_lines=frozenset({"CCAA"}),
        reason="6000XP CCAA firmware: H234 standalone quick charge, H233 b0 unproven",
        source="CCAA-xx15 trace; #745",
        operations=(
            (
                "quick_charge",
                Replace(
                    address=234,
                    codec=ScaledInt(scale=1.0, unit="min"),
                    min_value=0,
                    max_value=60,
                    grade=EvidenceGrade.LIVE_CONFIRMED,
                    source="#745 (H234 1-60 starts, 0 stops on CCAA)",
                ),
            ),
            ("generator_energy_today", Absent("I124 is a status word on CCAA")),
            ("generator_energy_total", Absent("I125-I126 are status words on CCAA")),
        ),
    ),
    Overlay(
        name="fw_line:CHAA",
        kind=DeviceKind.INVERTER,
        firmware_lines=frozenset({"CHAA"}),
        reason=(
            "SNA PRO-EU 6.5K (H19=16390, CHAA): 0.01 Hz grid limits, "
            "1 W H177, H168 1 A, H161 active, I127 1 Hz counter"
        ),
        source="#760; FAMILIES.md",
        operations=(
            (
                "grid_freq_high_limit",
                Replace(
                    codec=ScaledInt(scale=0.01, unit="Hz"),
                    grade=EvidenceGrade.OWNER_REPORTED,
                    source="#760 (5020 = 50.20 Hz on CHAA)",
                ),
            ),
            (
                "grid_freq_low_limit",
                Replace(
                    codec=ScaledInt(scale=0.01, unit="Hz"),
                    grade=EvidenceGrade.OWNER_REPORTED,
                    source="#760 (4980 = 49.80 Hz on CHAA)",
                ),
            ),
            (
                "max_generator_input_power",
                Replace(
                    codec=ScaledInt(scale=1.0, unit="W"),
                    min_value=0.0,
                    max_value=15000.0,
                    grade=EvidenceGrade.OWNER_REPORTED,
                    source="#760 (7370 = 7370 W on CHAA)",
                ),
            ),
            (
                "ac_charge_power",
                Replace(
                    write_policy=WritePolicy.READ_ONLY,
                    hazard_note="Raw 100 fits percent on CHAA (#760; #817)",
                ),
            ),
            (
                "ac_charge_end_battery_soc",
                Add(
                    FieldSpec(
                        key="ac_charge_end_battery_soc",
                        space=RegisterSpace.HOLDING,
                        address=161,
                        codec=ScaledInt(scale=1.0, unit="%"),
                        min_value=20,
                        max_value=100,
                        local_name="HOLD_AC_CHARGE_END_BATTERY_SOC",
                        portal_key="HOLD_AC_CHARGE_END_BATTERY_SOC",
                        risk=RiskClass.ROUTINE,
                        write_policy=WritePolicy.ALLOWED,
                        grade=EvidenceGrade.OWNER_REPORTED,
                        source="#760 (CHAA active stop at H161, mirrored in H67)",
                    )
                ),
            ),
            ("eps_voltage_l1", Absent("I127 is a 1 Hz counter on CHAA-0606 (#760)")),
        ),
    ),
    Overlay(
        name="fw_line:AAAA",
        kind=DeviceKind.INVERTER,
        firmware_lines=frozenset({"AAAA"}),
        reason=(
            "LXP 3.6K (H19=0, H0=6822, H1=1, AAAA-221D): baseline controls active, "
            "power-unit % vs kW disputed on H66/H74/H82/H103"
        ),
        source="#767; FAMILIES.md",
        operations=(
            (
                "ac_charge_power",
                Replace(
                    write_policy=WritePolicy.READ_ONLY,
                    hazard_note="LXP 3.6K reads raw 100 (likely %, #767)",
                ),
            ),
            (
                "pv_charge_power",
                Replace(
                    write_policy=WritePolicy.READ_ONLY,
                    hazard_note="LXP 3.6K reads raw 100 (likely %, #767)",
                ),
            ),
            (
                "forced_discharge_power",
                Replace(
                    write_policy=WritePolicy.READ_ONLY,
                    hazard_note="LXP 3.6K reads raw 100 (likely %, #767)",
                ),
            ),
            (
                "grid_sell_back_power",
                Replace(
                    write_policy=WritePolicy.READ_ONLY,
                    hazard_note="LXP 3.6K reads raw 100 (likely %, #767)",
                ),
            ),
        ),
    ),
    # -----------------------------------------------------------------------
    # Firmware-version specific overlays (specificity = 80)
    # -----------------------------------------------------------------------
    Overlay(
        name="fw_version:EAAB-2A2B",
        kind=DeviceKind.INVERTER,
        firmware_versions=frozenset({"EAAB-2A2B"}),
        reason=(
            "LXP-LB-BR EAAB-2A2B sets high byte 0x02 on H20; "
            "keep H20 read-only locally until high byte is understood"
        ),
        source="#798; REGISTERS.md H20",
        operations=(
            (
                "pv_input_mode",
                Replace(
                    codec=Choice(
                        options=(
                            (0, "No PV"),
                            (1, "PV1"),
                            (2, "PV2"),
                            (3, "PV3"),
                            (4, "PV1 + PV2"),
                            (5, "PV1 + PV3"),
                            (6, "PV2 + PV3"),
                            (7, "PV1 + PV2 + PV3"),
                        ),
                        low_byte_only=True,
                    ),
                    write_policy=WritePolicy.READ_ONLY,
                    local_write_supported=False,
                    grade=EvidenceGrade.OWNER_REPORTED,
                    source="#798 (0x02 high byte observed on EAAB-2A2B)",
                    hazard_note="High byte 0x02 semantics unknown; local write of 0 stayed 512",
                ),
            ),
        ),
    ),
)
