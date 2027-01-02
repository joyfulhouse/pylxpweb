"""Unit tests for the v4 baseline + overlay register schema and evidence fixtures."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from pylxpweb.devices.inverters._features import GridType, InverterFamily
from pylxpweb.schema import (
    INVERTER_BASELINE,
    MID_BASELINE,
    DeviceKind,
    DeviceOverride,
    RegisterSpace,
    RiskClass,
    WritePolicy,
    decode_firmware_words,
    parse_firmware_version_words,
    resolve_profile,
)
from pylxpweb.transports._register_readers import decode_firmware_from_registers

EVIDENCE_DIR = Path(__file__).resolve().parents[3] / "evidence"


class TestFirmwareVersionParsing:
    def test_6000xp_preserves_h9_low_byte(self) -> None:
        # 6000XP (#745): H7=0x6363 ('cc'), H8=0x6161 ('aa'), H9=0x151E, H10=0x0115
        words = decode_firmware_words(0x6363, 0x6161, 0x151E, 0x0115)
        assert words.prefix == "ccaa"
        assert words.h9_low_byte == 0x1E
        assert words.app_byte == 0x15
        assert words.param_byte == 0x15
        assert words.h10_high_byte == 0x01
        assert words.extended_code == "ccaa-1E1515"
        assert words.canonical_code == "ccaa-1E1515"
        assert parse_firmware_version_words(0x6363, 0x6161, 0x151E, 0x0115) == "ccaa-1E1515"
        assert decode_firmware_from_registers([0x6363, 0x6161, 0x151E, 0x0115]) == "ccaa-1E1515"

    def test_faab_keeps_4_hex_digit_format_despite_h9_low_byte(self) -> None:
        # FAAB-2525: H9=0x2503, H10=0x0125 -> portal reports FAAB-2525
        assert parse_firmware_version_words(0x4146, 0x4241, 0x2503, 0x0125) == "FAAB-2525"
        assert decode_firmware_from_registers([0x4146, 0x4241, 0x2503, 0x0125]) == "FAAB-2525"

    def test_gridboss_iaab_1600(self) -> None:
        assert decode_firmware_from_registers([0x4149, 0x4241, 0x1600, 0x0100]) == "IAAB-1600"


class TestBaselineAndOverlayResolution:
    def test_baseline_contains_both_holding_and_input_registers(self) -> None:
        profile = resolve_profile(type_code=2092, firmware_version="FAAB-2727")
        assert len(profile.holding_fields()) > 50
        assert len(profile.input_fields()) > 30
        assert "pv1_power" in profile.input_fields()
        assert "battery_charge_current" in profile.holding_fields()

    def test_mid_never_inherits_inverter_registers_or_overlays(self) -> None:
        mid = resolve_profile(type_code=50, firmware_version="IAAB-1600")
        assert mid.kind == DeviceKind.MID
        assert mid.applied_overlays == ()
        assert "mid_smart_port_functions" in mid.holding_fields()
        assert "mid_grid_voltage" in mid.input_fields()
        assert mid.get_field("battery_charge_current") is None
        assert mid.get_field("pv1_power") is None
        # GB-H225 (Remote Turn On/Off) must be hard-refused
        auth = mid.authorize_write("mid_gen_remote_start", 1, has_local=True, has_cloud=True)
        assert not auth.allowed
        assert auth.route == "refused"

    def test_ceaa_offgrid_unlocks_safe_controls_and_masks_bad_inputs(self) -> None:
        profile = resolve_profile(
            family=InverterFamily.EG4_OFFGRID,
            type_code=54,
            firmware_version="ceaa-0709",
        )
        assert "family:eg4_offgrid" in profile.applied_overlays
        assert "fw_line:CEAA" in profile.applied_overlays
        # Unlocked safe local controls (#893)
        assert profile.authorize_write("ac_charge_end_battery_soc", 95).allowed
        assert profile.authorize_write("battery_charge_current", 120).allowed
        assert profile.authorize_write("buzzer_excfg_enable", 1).allowed
        assert not profile.authorize_write("pv_input_mode", 4).allowed
        assert profile.authorize_write("pv_input_mode", 4, allow_opt_in=True).allowed
        # Disputed H66 stays read-only ONLY for H66 (no blanket ban)
        h66_auth = profile.authorize_write("ac_charge_power", 50, has_local=True, has_cloud=True)
        assert not h66_auth.allowed
        assert h66_auth.route == "refused"
        # Masked absent holding and input registers
        assert profile.get_field("quick_charge") is None
        assert profile.get_field("generator_power") is None
        assert profile.get_field("load_energy_today") is None
        assert profile.get_field("load_energy_total") is None

    def test_ccaa_6000xp_uses_h234_quick_charge(self) -> None:
        profile = resolve_profile(
            family=InverterFamily.EG4_OFFGRID,
            type_code=38,
            firmware_version="ccaa-1E1515",
        )
        qc = profile.get_field("quick_charge")
        assert qc is not None
        assert qc.address == 234
        assert profile.authorize_write("quick_charge", 30).allowed
        assert not profile.authorize_write("quick_charge", 90).allowed

    def test_composite_fingerprints_h19_0_and_44_and_16390(self) -> None:
        lxp36 = resolve_profile(
            type_code=0,
            firmware_version="AAAA-221D",
            hold_model_words=(6822, 1),
        )
        assert lxp36.family == InverterFamily.LXP
        assert lxp36.model_name == "LXP 3.6K"
        assert lxp36.grid_type == GridType.SINGLE_PHASE
        assert not lxp36.authorize_write("ac_charge_power", 50).allowed
        assert lxp36.authorize_write("battery_charge_current", 50).allowed

        kpv44 = resolve_profile(type_code=44, firmware_version="FAAB-2525")
        assert kpv44.family == InverterFamily.EG4_HYBRID
        assert kpv44.model_name == "EG4 18kPV"

        chaa = resolve_profile(type_code=16390, firmware_version="CHAA-0606")
        assert chaa.family == InverterFamily.EG4_OFFGRID
        assert chaa.grid_type == GridType.SINGLE_PHASE
        freq_spec = chaa.get_field("grid_freq_high_limit")
        assert freq_spec is not None
        assert freq_spec.codec.decode(5020) == pytest.approx(50.20)
        assert chaa.get_field("eps_voltage_l1") is None

    def test_disruptive_and_installer_and_sanity_guards(self) -> None:
        profile = resolve_profile(type_code=2092, firmware_version="FAAB-2727")
        # H112 restarts device -> READ_ONLY installer guard with restarts_device flagged
        denied = profile.authorize_write("system_type", 1)
        assert not denied.allowed
        assert denied.restarts_device

        # H90 eps_voltage_set is DISRUPTIVE/OPT_IN -> denied by default, allowed with opt-in
        assert not profile.authorize_write("eps_voltage_set", 240).allowed
        allowed = profile.authorize_write("eps_voltage_set", 240, allow_opt_in=True)
        assert allowed.allowed
        assert allowed.route == "local_first"

        # H110 b8 refuted/forced_discharge_without_grid is hard-refused
        assert not profile.authorize_write("h110_bit8_refuted", True, allow_opt_in=True).allowed

        # EAAB-2A2B H20 high-byte guard
        eaab = resolve_profile(type_code=12, firmware_version="EAAB-2A2B")
        assert not eaab.authorize_write("pv_input_mode", 1).allowed

    def test_hybrid_strictly_local_first_routing(self) -> None:
        profile = resolve_profile(type_code=2092, firmware_version="FAAB-2727")
        auth = profile.authorize_write(
            "battery_charge_current", 100, has_local=True, has_cloud=True
        )
        assert auth.allowed
        assert auth.route == "local_first"

        cloud_only = profile.authorize_write(
            "battery_charge_current", 100, has_local=False, has_cloud=True
        )
        assert cloud_only.allowed
        assert cloud_only.route == "cloud_only"

    def test_user_override_updates_profile_behavior(self) -> None:
        override = DeviceOverride(
            model_id="eg4_18kpv",
            family=InverterFamily.EG4_HYBRID,
            grid_type=GridType.THREE_PHASE,
            pv_string_count=3,
            allow_disruptive_opt_in=True,
            custom_nameplate="My Custom 18kPV",
        )
        profile = resolve_profile(type_code=9999, firmware_version="ZZZZ-0101", override=override)
        assert profile.family == InverterFamily.EG4_HYBRID
        assert profile.grid_type == GridType.THREE_PHASE
        assert profile.pv_string_count == 3
        assert profile.model_name == "My Custom 18kPV"
        assert profile.identity_source == "user_override"
        assert profile.authorize_write("eps_voltage_set", 240).allowed


class TestEvidenceFixturesMatchProfiles:
    @pytest.mark.parametrize("toml_path", sorted(EVIDENCE_DIR.glob("*.toml")))
    def test_evidence_file_assertions_pass(self, toml_path: Path) -> None:
        data = tomllib.loads(toml_path.read_text(encoding="utf-8"))
        dev = data["device"]
        family = InverterFamily(dev["family"]) if "family" in dev else None
        words = dev.get("hold_model_words")
        profile = resolve_profile(
            kind=DeviceKind(dev["kind"]),
            family=family,
            type_code=dev.get("type_code"),
            firmware_version=dev.get("firmware_version"),
            hold_model_words=(words[0], words[1]) if words else None,
            model_name=dev.get("model_name"),
        )
        if "expected_family" in dev:
            assert profile.family == InverterFamily(dev["expected_family"])
        if "expected_model" in dev:
            assert profile.model_name == dev["expected_model"]
        if "expected_grid_type" in dev:
            assert profile.grid_type == GridType(dev["expected_grid_type"])

        for assertion in data["assertions"]:
            key = assertion["field"]
            if assertion.get("absent"):
                assert profile.get_field(key) is None, f"{key} should be absent in {toml_path.name}"
                continue
            spec = profile.get_field(key)
            assert spec is not None, f"{key} missing in {toml_path.name}"
            if "space" in assertion:
                assert spec.space == RegisterSpace(assertion["space"])
            if "address" in assertion:
                assert spec.address == assertion["address"]
            if "write_policy" in assertion:
                assert spec.write_policy == WritePolicy(assertion["write_policy"])
            if "unit" in assertion:
                assert getattr(spec.codec, "unit", None) == assertion["unit"]
            if "sample_raw" in assertion:
                assert spec.codec.decode(assertion["sample_raw"]) == pytest.approx(
                    assertion["expected_decoded"]
                )
        # Sanity check baselines exist and have unique keys
        assert len(INVERTER_BASELINE) > 80
        assert len(MID_BASELINE) >= 12
        assert all(spec.risk in set(RiskClass) for spec in INVERTER_BASELINE.values())
