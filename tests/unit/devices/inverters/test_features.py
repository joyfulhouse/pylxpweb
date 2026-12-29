"""Unit tests for inverter feature detection system."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

from pylxpweb import LuxpowerClient
from pylxpweb.constants import (
    DEVICE_TYPE_CODE_LXP_LB,
)
from pylxpweb.devices.inverters._features import (
    DEVICE_TYPE_CODE_TO_FAMILY,
    FAMILY_DEFAULT_FEATURES,
    GridType,
    InverterFamily,
    InverterFeatures,
    InverterModelInfo,
    get_family_features,
    get_inverter_family,
)
from pylxpweb.devices.inverters.base import BaseInverter
from pylxpweb.devices.models import Entity


class ConcreteInverter(BaseInverter):
    """Concrete implementation for testing feature detection."""

    def to_entities(self) -> list[Entity]:
        """Generate test entities."""
        return []


# =============================================================================
# Module-Level Fixtures
# =============================================================================


@pytest.fixture
def mock_client() -> LuxpowerClient:
    """Create a mock client for testing."""
    client = Mock(spec=LuxpowerClient)
    client.api = Mock()
    client.api.control = Mock()
    client.api.control.read_parameters = AsyncMock()
    return client


# =============================================================================
# InverterModelInfo Tests
# =============================================================================


class TestInverterModelInfo:
    """Tests for InverterModelInfo dataclass."""

    def test_from_parameters_sna12k(self) -> None:
        """Test creating model info from SNA12K-US API parameters."""
        params = {
            "HOLD_MODEL": "0x90AC1",
            "HOLD_MODEL_batteryType": 2,
            "HOLD_MODEL_leadAcidType": 0,
            "HOLD_MODEL_lithiumType": 2,  # EG4 protocol
            "HOLD_MODEL_measurement": 1,
            "HOLD_MODEL_meterBrand": 0,
            "HOLD_MODEL_meterType": 0,
            "HOLD_MODEL_powerRating": 6,  # 12kW
            "HOLD_MODEL_rule": 1,
            "HOLD_MODEL_ruleMask": 0,
            "HOLD_MODEL_usVersion": 1,
            "HOLD_MODEL_wirelessMeter": 0,
        }
        model = InverterModelInfo.from_parameters(params)

        assert model.raw_value == 0x90AC1
        assert model.battery_type == 2  # Hybrid
        assert model.lithium_type == 2  # EG4 protocol
        assert model.power_rating == 6  # 12kW code
        assert model.us_version is True
        assert model.power_rating_kw == 12
        assert model.lithium_protocol_name == "EG4"

    def test_from_parameters_18kpv(self) -> None:
        """Test creating model info from 18KPV API parameters."""
        params = {
            "HOLD_MODEL": "0x986C0",
            "HOLD_MODEL_batteryType": 0,
            "HOLD_MODEL_lithiumType": 1,  # Standard
            "HOLD_MODEL_powerRating": 6,
            "HOLD_MODEL_usVersion": 1,
        }
        model = InverterModelInfo.from_parameters(params)

        assert model.raw_value == 0x986C0
        assert model.lithium_type == 1  # Standard
        assert model.us_version is True
        assert model.lithium_protocol_name == "Standard"

    def test_from_parameters_lxp_eu(self) -> None:
        """Test creating model info from LXP-EU 12K API parameters."""
        params = {
            "HOLD_MODEL": "0x19AC0",
            "HOLD_MODEL_lithiumType": 6,  # EU protocol
            "HOLD_MODEL_powerRating": 6,
            "HOLD_MODEL_usVersion": 0,
        }
        model = InverterModelInfo.from_parameters(params)

        assert model.raw_value == 0x19AC0
        assert model.lithium_type == 6  # EU protocol
        assert model.us_version is False
        assert model.power_rating_kw == 12
        assert model.lithium_protocol_name == "EU Standard"

    def test_from_raw_preserves_value(self) -> None:
        """Test that from_raw preserves the raw value."""
        model = InverterModelInfo.from_raw(0x90AC1)

        assert model.raw_value == 0x90AC1
        # Other fields remain at defaults since bit layout varies
        assert model.battery_type == 0
        assert model.lithium_type == 0
        assert model.power_rating == 0
        assert model.us_version is False

    def test_from_registers_18kpv(self) -> None:
        """Test from_registers decodes 18KPV power_rating from register bitfield."""
        # 18KPV: raw=0x986C0, reg0=0x86C0, reg1=0x0009, power_rating=6
        model = InverterModelInfo.from_registers(0x86C0, 0x0009)

        assert model.raw_value == 0x986C0
        assert model.power_rating == 6  # bits 5-7 of low byte 0xC0
        assert model.get_model_name(2092) == "18KPV"

    def test_from_registers_flexboss21(self) -> None:
        """Test from_registers decodes FlexBOSS21 from real diagnostic data."""
        # FlexBOSS21 serial 51XX31: HOLD_MODEL=0x1098600, powerRating=8
        model = InverterModelInfo.from_registers(0x8600, 0x0109)

        assert model.raw_value == 0x1098600
        assert model.power_rating == 8  # base 0 + offset 8 (reg1 bit 8 set)
        assert model.get_model_name(10284) == "FlexBOSS21"

    def test_from_registers_flexboss21_alt_lithium(self) -> None:
        """Test FlexBOSS21 with different lithiumType (different raw value, same model)."""
        # FlexBOSS21 serial 52XX78: HOLD_MODEL=0x1098200, powerRating=8
        model = InverterModelInfo.from_registers(0x8200, 0x0109)

        assert model.raw_value == 0x1098200
        assert model.power_rating == 8  # base 0 + offset 8 (reg1 bit 8 set)
        assert model.get_model_name(10284) == "FlexBOSS21"

    def test_from_registers_flexboss18(self) -> None:
        """Test from_registers decodes FlexBOSS18 from real diagnostic data."""
        # FlexBOSS18 serial 51XX93: HOLD_MODEL=0x1098620, powerRating=9
        model = InverterModelInfo.from_registers(0x8620, 0x0109)

        assert model.raw_value == 0x1098620
        assert model.power_rating == 9  # base 1 + offset 8 (reg1 bit 8 set)
        assert model.get_model_name(10284) == "FlexBOSS18"

    def test_from_registers_12kpv(self) -> None:
        """Test from_registers decodes 12KPV from real diagnostic data."""
        # 12KPV serial 43XX39: HOLD_MODEL=0x98640, powerRating=2
        model = InverterModelInfo.from_registers(0x8640, 0x0009)

        assert model.raw_value == 0x98640
        assert model.power_rating == 2  # bits 5-7 of low byte 0x40
        assert model.get_model_name(2092) == "12KPV"

    def test_from_registers_sna12k(self) -> None:
        """Test from_registers decodes SNA 12KUS from real diagnostic data."""
        # SNA12KUS serial 52XX68: HOLD_MODEL=0x90AC1, powerRating=6
        model = InverterModelInfo.from_registers(0x0AC1, 0x0009)

        assert model.raw_value == 0x90AC1
        assert model.power_rating == 6  # bits 5-7 of low byte 0xC1
        assert model.get_model_name(54) == "EG4-12KXP"

    def test_model_name_6000xp_type_code_38(self) -> None:
        """Type code 38 (6000XP variant) uses the EG4 Off-Grid naming scheme."""
        # power_rating=4 -> 6 kW in the SNA legacy mapping
        model = InverterModelInfo(power_rating=4)
        assert model.get_power_rating_kw(38) == 6
        assert model.get_model_name(38) == "EG4-6KXP"

        # Unknown rating falls back to the generic Off-Grid name, not Unknown-38
        unrated = InverterModelInfo()
        assert unrated.get_model_name(38) == "EG4-XP"

    def test_from_registers_lxp_eu_12k(self) -> None:
        """Test from_registers decodes LXP-EU 12K from real diagnostic data."""
        # LXP-EU 12K: HOLD_MODEL=0x19AC0, powerRating=6
        model = InverterModelInfo.from_registers(0x9AC0, 0x0001)

        assert model.raw_value == 0x19AC0
        assert model.power_rating == 6  # bits 5-7 of low byte 0xC0
        assert model.get_model_name(12) == "LXP-EU-12K"

    def test_from_registers_lxp_us_10k(self) -> None:
        """Test from_registers decodes LXP-US 10K from real diagnostic data."""
        # LXP-US 10K: HOLD_MODEL=0x99A85, powerRating=4
        model = InverterModelInfo.from_registers(0x9A85, 0x0009)

        assert model.raw_value == 0x99A85
        assert model.power_rating == 4  # bits 5-7 of low byte 0x85
        assert model.get_model_name(44) == "LXP-LB-10K"

    def test_from_registers_zero_values(self) -> None:
        """Test from_registers with zero registers."""
        model = InverterModelInfo.from_registers(0, 0)

        assert model.raw_value == 0
        assert model.power_rating == 0

    def test_from_parameters_empty(self) -> None:
        """Test creating model info from empty parameters."""
        model = InverterModelInfo.from_parameters({})

        assert model.raw_value == 0
        assert model.battery_type == 0
        assert model.lithium_type == 0
        assert model.power_rating == 0
        assert model.us_version is False
        assert model.power_rating_kw == 0
        assert model.lithium_protocol_name == "None"

    def test_power_rating_mapping(self) -> None:
        """Test power rating code to kW mapping."""
        # Test various power rating codes
        test_cases = [
            (4, 6),  # 6kW
            (5, 8),  # 8kW
            (6, 12),  # 12kW
            (7, 15),  # 15kW
            (8, 18),  # 18kW
            (9, 21),  # 21kW
            (0, 0),  # Unknown
            (15, 0),  # Unknown
        ]

        for code, expected_kw in test_cases:
            model = InverterModelInfo(power_rating=code)
            msg = f"Code {code} should map to {expected_kw}kW"
            assert model.power_rating_kw == expected_kw, msg

    def test_lithium_protocol_names(self) -> None:
        """Test lithium protocol code to name mapping."""
        test_cases = [
            (0, "None"),
            (1, "Standard"),
            (2, "EG4"),
            (3, "Pylontech"),
            (4, "Growatt"),
            (5, "BYD"),
            (6, "EU Standard"),
            (99, "Unknown (99)"),
        ]

        for code, expected_name in test_cases:
            model = InverterModelInfo(lithium_type=code)
            assert model.lithium_protocol_name == expected_name

    def test_get_power_rating_kw_pv_series(self) -> None:
        """Test family-aware power rating for PV Series (2092)."""
        # 12KPV: powerRating=2 -> 12kW
        model = InverterModelInfo(power_rating=2)
        assert model.get_power_rating_kw(2092) == 12

        # 18KPV: powerRating=6 -> 18kW
        model = InverterModelInfo(power_rating=6)
        assert model.get_power_rating_kw(2092) == 18

    def test_get_power_rating_kw_flexboss_series(self) -> None:
        """Test family-aware power rating for FlexBOSS Series (10284)."""
        # FlexBOSS18: powerRating=9 -> 18kW
        model = InverterModelInfo(power_rating=9)
        assert model.get_power_rating_kw(10284) == 18

        # FlexBOSS21: powerRating=8 -> 21kW
        model = InverterModelInfo(power_rating=8)
        assert model.get_power_rating_kw(10284) == 21

    def test_get_power_rating_kw_offgrid_series(self) -> None:
        """Test family-aware power rating for Off-Grid Series (54)."""
        # SNA12K: powerRating=6 -> 12kW (uses legacy mapping)
        model = InverterModelInfo(power_rating=6)
        assert model.get_power_rating_kw(54) == 12

    def test_get_model_name_pv_series(self) -> None:
        """Test model name detection for PV Series."""
        model = InverterModelInfo(power_rating=2)
        assert model.get_model_name(2092) == "12KPV"

        model = InverterModelInfo(power_rating=6)
        assert model.get_model_name(2092) == "18KPV"

    def test_get_model_name_flexboss_series(self) -> None:
        """Test model name detection for FlexBOSS Series."""
        model = InverterModelInfo(power_rating=9)
        assert model.get_model_name(10284) == "FlexBOSS18"

        model = InverterModelInfo(power_rating=8)
        assert model.get_model_name(10284) == "FlexBOSS21"

    def test_get_model_name_gridboss(self) -> None:
        """Test model name detection for GridBOSS."""
        model = InverterModelInfo(power_rating=0)
        assert model.get_model_name(50) == "GridBOSS"

    def test_get_model_name_luxpower_eu(self) -> None:
        """Test model name detection for Luxpower EU Series (device type 12)."""
        model = InverterModelInfo(power_rating=6)
        assert model.get_model_name(12) == "LXP-EU-12K"

    def test_get_model_name_luxpower_lb(self) -> None:
        """Test model name detection for LXP-LB Series (device type 44)."""
        # Non-US version (us_version=False by default)
        model = InverterModelInfo(power_rating=4)
        # powerRating=4 confirmed as 10kW from real LXP-US 8-10K device data
        assert model.get_model_name(DEVICE_TYPE_CODE_LXP_LB) == "LXP-LB-10K"

        # US version
        model_us = InverterModelInfo(power_rating=4, us_version=True)
        assert model_us.get_model_name(DEVICE_TYPE_CODE_LXP_LB) == "LXP-LB-US-10K"

    def test_get_power_rating_kw_unknown_code_returns_zero(self) -> None:
        """Test that unknown power rating codes return 0."""
        model = InverterModelInfo(power_rating=99)

        # Unknown code in PV Series should return 0
        assert model.get_power_rating_kw(2092) == 0

        # Unknown code in FlexBOSS Series should return 0
        assert model.get_power_rating_kw(10284) == 0

    def test_get_model_name_fallback_unknown_power_rating(self) -> None:
        """Test model name fallback for unknown power ratings."""
        model = InverterModelInfo(power_rating=99)

        # PV Series with unknown power rating
        assert model.get_model_name(2092) == "PV-Unknown"

        # FlexBOSS with unknown power rating
        assert model.get_model_name(10284) == "FlexBOSS-Unknown"

        # Off-Grid with unknown power rating (0 kW from legacy mapping)
        assert model.get_model_name(54) == "EG4-XP"

    def test_get_model_name_unknown_device_type(self) -> None:
        """Test model name for completely unknown device type codes."""
        model = InverterModelInfo(power_rating=6)
        assert model.get_model_name(9999) == "Unknown-9999"


# =============================================================================
# InverterFeatures Tests
# =============================================================================


class TestInverterFeatures:
    """Tests for InverterFeatures dataclass."""

    def test_from_device_type_code_sna(self) -> None:
        """Test creating features from SNA device type code (54)."""
        features = InverterFeatures.from_device_type_code(54)

        assert features.device_type_code == 54
        assert features.model_family == InverterFamily.EG4_OFFGRID
        assert features.grid_type == GridType.SPLIT_PHASE
        assert features.split_phase is True
        assert features.off_grid_capable is True
        assert features.discharge_recovery_hysteresis is True
        assert features.quick_charge_minute is True
        assert features.three_phase_capable is False
        assert features.parallel_support is False
        assert features.volt_watt_curve is False
        assert features.drms_support is False

    def test_from_device_type_code_sna_6000xp_variant(self) -> None:
        """Code 38 (6000XP variant, GH eg4_web_monitor#222) matches code 54 features."""
        features = InverterFeatures.from_device_type_code(38)

        assert features.device_type_code == 38
        assert features.model_family == InverterFamily.EG4_OFFGRID
        assert features.grid_type == GridType.SPLIT_PHASE
        assert features.split_phase is True
        assert features.off_grid_capable is True
        assert features.discharge_recovery_hysteresis is True
        assert features.quick_charge_minute is True
        assert features.three_phase_capable is False
        assert features.parallel_support is False

        # Identical capability set to the canonical SNA code (54) except the code
        reference = InverterFeatures.from_device_type_code(54)
        for attr in (
            "model_family",
            "grid_type",
            "split_phase",
            "off_grid_capable",
            "discharge_recovery_hysteresis",
            "quick_charge_minute",
            "three_phase_capable",
            "parallel_support",
            "volt_watt_curve",
            "grid_peak_shaving",
            "drms_support",
            "pv_string_count",
        ):
            assert getattr(features, attr) == getattr(reference, attr), attr

    def test_from_device_type_code_pv_series(self) -> None:
        """Test creating features from PV Series device type code (2092).

        PV_SERIES inverters (18kPV, FlexBOSS) in US markets use split-phase
        L1/L2 registers (127-128, 140-141). The R/S/T registers (17-19, 20-22)
        contain garbage data on US split-phase installations.
        """
        features = InverterFeatures.from_device_type_code(2092)

        assert features.device_type_code == 2092
        assert features.model_family == InverterFamily.EG4_HYBRID
        assert features.grid_type == GridType.SPLIT_PHASE  # US split-phase
        assert features.split_phase is True  # Uses L1/L2 registers
        assert features.three_phase_capable is False  # R/S/T invalid in US
        assert features.parallel_support is True
        assert features.volt_watt_curve is True
        assert features.grid_peak_shaving is True
        assert features.drms_support is True

    def test_from_device_type_code_lxp_eu(self) -> None:
        """Test creating features from LXP-EU device type code (12)."""
        features = InverterFeatures.from_device_type_code(12)

        assert features.device_type_code == 12
        assert features.model_family == InverterFamily.LXP
        assert features.grid_type == GridType.SINGLE_PHASE
        assert features.split_phase is False
        assert features.three_phase_capable is True
        assert features.parallel_support is True
        assert features.eu_grid_compliance is True

    def test_from_device_type_code_lxp_lb_split_phase(self) -> None:
        """LXP-LB (device_type_code=44) should default to split-phase, not three-phase."""
        features = InverterFeatures.from_device_type_code(44)

        assert features.device_type_code == 44
        assert features.model_family == InverterFamily.LXP
        assert features.grid_type == GridType.SPLIT_PHASE
        assert features.split_phase is True
        assert features.three_phase_capable is False
        assert features.parallel_support is True

    def test_from_device_type_code_lxp_lb_eu_12k(self) -> None:
        """Device type code 2060 (LXP-LB-EU 12K / FAAB-2A2B, #512/#513)."""
        from pylxpweb.device_kind import DeviceKind, device_kind_from_type_code

        features = InverterFeatures.from_device_type_code(2060)

        assert features.device_type_code == 2060
        assert features.model_family == InverterFamily.LXP
        assert features.grid_type == GridType.SPLIT_PHASE
        assert features.split_phase is True
        assert features.three_phase_capable is False
        assert features.parallel_support is True
        assert features.pv_string_count == 3
        assert device_kind_from_type_code(2060) is DeviceKind.INVERTER

        # Reported HOLD_MODEL 0x0917A900 (H0=0xA900, H1=0x0917): rating 8 -> 16 kW.
        model = InverterModelInfo.from_registers(0xA900, 0x0917)
        assert model.raw_value == 0x0917A900
        assert model.power_rating == 8
        assert model.get_power_rating_kw(2060) == 16
        assert model.get_model_name(2060) == "LXP-LB-EU 12K"
        # Unknown power_rating values for code 2060 must not infer a numeric rating.
        other = InverterModelInfo(power_rating=6)
        assert other.get_power_rating_kw(2060) == 0

    def test_from_device_type_code_unknown(self) -> None:
        """Test creating features from unknown device type code."""
        features = InverterFeatures.from_device_type_code(9999)

        assert features.device_type_code == 9999
        assert features.model_family == InverterFamily.UNKNOWN
        assert features.grid_type == GridType.UNKNOWN
        # Unknown devices get conservative defaults
        assert features.split_phase is False
        assert features.parallel_support is False
        assert features.volt_watt_curve is False
        assert features.off_grid_capable is True  # Most inverters have this


class TestFromFamily:
    """Tests for InverterFeatures.from_family (family-only feature resolution)."""

    def test_eg4_offgrid_no_code(self) -> None:
        """EG4_OFFGRID is unambiguous from the family alone (representative SNA)."""
        features = InverterFeatures.from_family(InverterFamily.EG4_OFFGRID)
        assert features is not None
        assert features.model_family == InverterFamily.EG4_OFFGRID
        assert features.grid_type == GridType.SPLIT_PHASE
        assert features.split_phase is True
        assert features.three_phase_capable is False
        assert features.discharge_recovery_hysteresis is True
        assert features.volt_watt_curve is False

    def test_eg4_hybrid_no_code(self) -> None:
        """EG4_HYBRID is unambiguous from the family alone (representative PV series)."""
        features = InverterFeatures.from_family(InverterFamily.EG4_HYBRID)
        assert features is not None
        assert features.model_family == InverterFamily.EG4_HYBRID
        assert features.grid_type == GridType.SPLIT_PHASE
        assert features.split_phase is True
        assert features.three_phase_capable is False
        assert features.volt_watt_curve is True

    def test_matching_code_is_authoritative(self) -> None:
        """A device type code that maps to the family is used directly."""
        # FlexBOSS (10284) maps to EG4_HYBRID and must be honoured.
        features = InverterFeatures.from_family(InverterFamily.EG4_HYBRID, 10284)
        assert features is not None
        assert features.device_type_code == 10284
        assert features.model_family == InverterFamily.EG4_HYBRID

    def test_lxp_requires_code(self) -> None:
        """LXP is ambiguous (EU three-phase vs LB split-phase) without a code."""
        assert InverterFeatures.from_family(InverterFamily.LXP) is None
        assert InverterFeatures.from_family(InverterFamily.LXP, None) is None

    def test_lxp_eu_with_code(self) -> None:
        """LXP + device_type_code 12 resolves to LXP-EU three-phase."""
        features = InverterFeatures.from_family(InverterFamily.LXP, 12)
        assert features is not None
        assert features.grid_type == GridType.SINGLE_PHASE
        assert features.split_phase is False
        assert features.three_phase_capable is True

    def test_lxp_lb_with_code(self) -> None:
        """LXP + device_type_code 44 resolves to LXP-LB split-phase."""
        features = InverterFeatures.from_family(InverterFamily.LXP, 44)
        assert features is not None
        assert features.grid_type == GridType.SPLIT_PHASE
        assert features.split_phase is True
        assert features.three_phase_capable is False

    def test_lxp_unrecognized_code_returns_none(self) -> None:
        """A code that does not map to LXP cannot disambiguate -> None."""
        assert InverterFeatures.from_family(InverterFamily.LXP, 999) is None

    def test_unknown_family_returns_none(self) -> None:
        """UNKNOWN family has no representative code -> None."""
        assert InverterFeatures.from_family(InverterFamily.UNKNOWN) is None

    def test_mismatched_code_falls_back_to_family(self) -> None:
        """A code mapping to a different family falls back to the family default."""
        # 54 maps to EG4_OFFGRID; caller explicitly asked for EG4_HYBRID, so the
        # family wins via its representative code.
        features = InverterFeatures.from_family(InverterFamily.EG4_HYBRID, 54)
        assert features is not None
        assert features.model_family == InverterFamily.EG4_HYBRID

    def test_agrees_with_from_device_type_code(self) -> None:
        """For a matching code, from_family equals from_device_type_code."""
        for code in (54, 2092, 10284, 12, 44):
            family = DEVICE_TYPE_CODE_TO_FAMILY[code]
            via_family = InverterFeatures.from_family(family, code)
            via_code = InverterFeatures.from_device_type_code(code)
            assert via_family is not None
            assert via_family == via_code


# =============================================================================
# Helper Function Tests
# =============================================================================


class TestHelperFunctions:
    """Tests for feature detection helper functions."""

    def test_get_inverter_family_sna(self) -> None:
        """Test getting SNA family from device type code."""
        family = get_inverter_family(54)
        assert family == InverterFamily.EG4_OFFGRID

    def test_get_inverter_family_sna_6000xp_variant(self) -> None:
        """Code 38 (6000XP variant) maps to EG4_OFFGRID (GH eg4_web_monitor#222)."""
        family = get_inverter_family(38)
        assert family == InverterFamily.EG4_OFFGRID

    def test_get_inverter_family_pv_series(self) -> None:
        """Test getting PV Series family from device type code."""
        family = get_inverter_family(2092)
        assert family == InverterFamily.EG4_HYBRID

    def test_get_inverter_family_lxp_eu(self) -> None:
        """Test getting LXP-EU family from device type code."""
        family = get_inverter_family(12)
        assert family == InverterFamily.LXP

    def test_get_inverter_family_unknown(self) -> None:
        """Test getting UNKNOWN family from unknown device type code."""
        family = get_inverter_family(9999)
        assert family == InverterFamily.UNKNOWN

    def test_get_family_features_sna(self) -> None:
        """Test getting default features for SNA family."""
        features = get_family_features(InverterFamily.EG4_OFFGRID)

        assert features["split_phase"] is True
        assert features["discharge_recovery_hysteresis"] is True
        assert features["quick_charge_minute"] is True
        assert features["parallel_support"] is False

    def test_get_family_features_unknown(self) -> None:
        """Test getting default features for UNKNOWN family."""
        features = get_family_features(InverterFamily.UNKNOWN)

        # Unknown family gets conservative defaults
        assert features["split_phase"] is False
        assert features["parallel_support"] is False
        assert features["off_grid_capable"] is True

    def test_get_family_features_lxp(self) -> None:
        """Test getting default features for LXP family (merged LXP-EU, LXP-LV, LXP-BR)."""
        features = get_family_features(InverterFamily.LXP)

        # LXP family has parallel support and various capabilities
        # Feature availability varies by specific model but defaults are capabilities
        assert features["split_phase"] is False
        assert features["three_phase_capable"] is True  # Some LXP models support 3-phase
        assert features["parallel_support"] is True
        assert features["off_grid_capable"] is True
        assert features["volt_watt_curve"] is True  # Some LXP models support volt-watt
        assert features["eu_grid_compliance"] is True

    def test_device_type_code_mapping_completeness(self) -> None:
        """Test that all known device type codes are mapped."""
        # Known device type codes
        known_codes = [54, 2092, 12]

        for code in known_codes:
            assert code in DEVICE_TYPE_CODE_TO_FAMILY
            family = DEVICE_TYPE_CODE_TO_FAMILY[code]
            assert family != InverterFamily.UNKNOWN

    def test_family_default_features_completeness(self) -> None:
        """Test that all families have default features defined."""
        for family in InverterFamily:
            assert family in FAMILY_DEFAULT_FEATURES
            features = FAMILY_DEFAULT_FEATURES[family]
            assert isinstance(features, dict)
            assert "off_grid_capable" in features


# =============================================================================
# BaseInverter Feature Detection Integration Tests
# =============================================================================


class TestBaseInverterFeatureDetection:
    """Tests for feature detection in BaseInverter."""

    @pytest.fixture
    def sna_inverter(self, mock_client: LuxpowerClient) -> ConcreteInverter:
        """Create an SNA series inverter for testing."""
        inverter = ConcreteInverter(
            client=mock_client,
            serial_number="5200000068",
            model="SNA12K-US",
        )
        # Pre-populate parameters with SNA data (API-decoded fields)
        inverter.parameters = {
            "HOLD_DEVICE_TYPE_CODE": "54",
            "HOLD_MODEL": "0x90AC1",
            "HOLD_MODEL_batteryType": 2,
            "HOLD_MODEL_lithiumType": 2,
            "HOLD_MODEL_powerRating": 6,
            "HOLD_MODEL_usVersion": 1,
            "HOLD_DISCHG_RECOVERY_LAG_SOC": 5,
            "HOLD_DISCHG_RECOVERY_LAG_VOLT": 10,  # 1.0V after scaling
            "SNA_HOLD_QUICK_CHARGE_MINUTE": 30,
            "FUNC_DRMS_EN": False,
        }
        return inverter

    @pytest.fixture
    def pv_series_inverter(self, mock_client: LuxpowerClient) -> ConcreteInverter:
        """Create a PV Series inverter for testing."""
        inverter = ConcreteInverter(
            client=mock_client,
            serial_number="1234567890",
            model="18KPV",
        )
        # Pre-populate parameters with PV Series data (API-decoded fields)
        inverter.parameters = {
            "HOLD_DEVICE_TYPE_CODE": "2092",
            "HOLD_MODEL": "0x986C0",
            "HOLD_MODEL_batteryType": 0,
            "HOLD_MODEL_lithiumType": 1,
            "HOLD_MODEL_powerRating": 6,
            "HOLD_MODEL_usVersion": 1,
            "_12K_HOLD_GRID_PEAK_SHAVING_POWER": 7.0,
            "HOLD_VW_V1": 235,
            "FUNC_DRMS_EN": True,
        }
        return inverter

    @pytest.mark.asyncio
    async def test_detect_features_sna(self, sna_inverter: ConcreteInverter) -> None:
        """Test feature detection for SNA series inverter."""
        features = await sna_inverter.detect_features()

        assert features.device_type_code == 54
        assert features.model_family == InverterFamily.EG4_OFFGRID
        assert features.model_info.raw_value == 0x90AC1
        assert features.model_info.power_rating == 6
        assert features.model_info.power_rating_kw == 12
        assert features.model_info.lithium_type == 2
        assert features.model_info.us_version is True
        assert features.split_phase is True
        assert features.discharge_recovery_hysteresis is True
        assert features.has_sna_registers is True

    @pytest.mark.asyncio
    async def test_detect_features_pv_series(self, pv_series_inverter: ConcreteInverter) -> None:
        """Test feature detection for PV Series inverter."""
        features = await pv_series_inverter.detect_features()

        assert features.device_type_code == 2092
        assert features.model_family == InverterFamily.EG4_HYBRID
        assert features.has_pv_series_registers is True
        assert features.grid_peak_shaving is True
        assert features.volt_watt_curve is True
        assert features.drms_support is True
        # 18kPV without the quick-charge register present -> flag stays False.
        assert features.quick_charge_minute is False

    @pytest.mark.asyncio
    async def test_quick_charge_minute_detected_on_hybrid(
        self, pv_series_inverter: ConcreteInverter
    ) -> None:
        """EG4_HYBRID gains quick_charge_minute when reg 234 (param) is present.

        This is the LOCAL path: a Modbus read of reg 234 populates
        SNA_HOLD_QUICK_CHARGE_MINUTE, and detection flips the flag on even
        though the EG4_HYBRID family default is False.
        """
        pv_series_inverter.parameters["SNA_HOLD_QUICK_CHARGE_MINUTE"] = 60

        features = await pv_series_inverter.detect_features()

        assert features.model_family == InverterFamily.EG4_HYBRID
        assert features.quick_charge_minute is True

    @pytest.mark.asyncio
    async def test_grid_peak_shaving_detected_from_ps2_only(
        self, sna_inverter: ConcreteInverter
    ) -> None:
        """A device exposing only the PS2 register still gets grid_peak_shaving.

        Uses the SNA fixture because its family default leaves
        grid_peak_shaving False, so the flag can only come from the
        parameter probe.  has_pv_series_registers stays keyed on PS1 only.
        """
        assert "_12K_HOLD_GRID_PEAK_SHAVING_POWER" not in sna_inverter.parameters
        sna_inverter.parameters["_12K_HOLD_GRID_PEAK_SHAVING_POWER_2"] = 4.1

        features = await sna_inverter.detect_features()

        assert features.grid_peak_shaving is True
        assert features.has_pv_series_registers is False

    @pytest.mark.asyncio
    async def test_grid_peak_shaving_detected_from_ps1_only(
        self, sna_inverter: ConcreteInverter
    ) -> None:
        """PS1 alone still sets both flags after the PS2 any-of widening.

        Same SNA fixture as the PS2-only case (family default off), so this
        guards the PS1 branch of the any-of, not the family default.
        """
        assert "_12K_HOLD_GRID_PEAK_SHAVING_POWER_2" not in sna_inverter.parameters
        sna_inverter.parameters["_12K_HOLD_GRID_PEAK_SHAVING_POWER"] = 7.0

        features = await sna_inverter.detect_features()

        assert features.grid_peak_shaving is True
        assert features.has_pv_series_registers is True

    @pytest.mark.asyncio
    async def test_detect_features_caching(self, sna_inverter: ConcreteInverter) -> None:
        """Test that feature detection is cached."""
        features1 = await sna_inverter.detect_features()
        features2 = await sna_inverter.detect_features()

        # Should return the same cached object
        assert features1 is features2
        assert sna_inverter._features_detected is True

    @pytest.mark.asyncio
    async def test_detect_features_force_refresh(self, sna_inverter: ConcreteInverter) -> None:
        """Test force refresh of feature detection."""
        await sna_inverter.detect_features()

        # Modify the parameters
        sna_inverter.parameters["HOLD_DEVICE_TYPE_CODE"] = "12"  # Change to LXP-EU

        # Without force, should return cached
        features2 = await sna_inverter.detect_features()
        assert features2.device_type_code == 54  # Still SNA

        # With force, should re-detect
        features3 = await sna_inverter.detect_features(force=True)
        assert features3.device_type_code == 12  # Now LXP-EU

    @pytest.mark.parametrize(
        "missing", [{}, *({"HOLD_DEVICE_TYPE_CODE": code} for code in (None, "", 65535, "50"))]
    )
    async def test_missing_type_code_is_not_cached(
        self, sna_inverter: ConcreteInverter, missing: dict[str, Any]
    ) -> None:
        """A failed read of registers 0-126 must not leave the model unknown for good."""
        complete = dict(sna_inverter.parameters or {})
        sna_inverter.parameters = {"SNA_HOLD_QUICK_CHARGE_MINUTE": 30, **missing}

        features = await sna_inverter.detect_features()
        assert features.model_family == InverterFamily.UNKNOWN
        assert features.device_type_code == 0
        assert features.quick_charge_minute is True

        sna_inverter.parameters = complete
        features = await sna_inverter.detect_features()
        assert features.model_family == InverterFamily.EG4_OFFGRID
        assert features.device_type_code == 54

    async def test_missing_type_code_keeps_known_features(
        self, pv_series_inverter: ConcreteInverter
    ) -> None:
        known = await pv_series_inverter.detect_features()
        assert known.device_type_code == 2092
        pv_series_inverter.parameters = {"HOLD_VW_V1": 235}

        assert await pv_series_inverter.detect_features(force=True) is known
        assert pv_series_inverter.model_family == InverterFamily.EG4_HYBRID

    async def test_type_code_zero_is_cached(self, sna_inverter: ConcreteInverter) -> None:
        """An inverter that really reports 0 is a result, not a failed read."""
        sna_inverter.parameters = {"HOLD_DEVICE_TYPE_CODE": "0"}

        assert await sna_inverter.detect_features() is await sna_inverter.detect_features()
        assert sna_inverter._features_detected is True

    def test_feature_properties_sna(self, sna_inverter: ConcreteInverter) -> None:
        """Test feature properties for SNA inverter (before detection)."""
        # Before detection, features should be default
        assert sna_inverter.model_family == InverterFamily.UNKNOWN
        assert sna_inverter.device_type_code == 0
        assert sna_inverter.supports_split_phase is False

    @pytest.mark.asyncio
    async def test_6000xp_rating_six_limits(self, sna_inverter: ConcreteInverter) -> None:
        """A 6000XP reporting rating 6 must not inherit the 12 kW limits."""
        sna_inverter.parameters["HOLD_DEVICE_TYPE_CODE"] = "38"
        await sna_inverter.detect_features()
        assert sna_inverter.power_rating_kw == 6
        assert sna_inverter._rated_power_kw == 6
        assert sna_inverter._max_energy_delta == 9
        assert sna_inverter._max_power_watts == 12000

    @pytest.mark.asyncio
    async def test_feature_properties_after_detection(self, sna_inverter: ConcreteInverter) -> None:
        """Test feature properties after detection."""
        await sna_inverter.detect_features()

        assert sna_inverter.model_family == InverterFamily.EG4_OFFGRID
        assert sna_inverter.device_type_code == 54
        assert sna_inverter.grid_type == GridType.SPLIT_PHASE
        assert sna_inverter.power_rating_kw == 12
        assert sna_inverter.is_us_version is True
        assert sna_inverter.supports_split_phase is True
        assert sna_inverter.supports_three_phase is False
        assert sna_inverter.supports_off_grid is True
        assert sna_inverter.supports_parallel is False
        assert sna_inverter.supports_volt_watt_curve is False
        # GRID peak shaving is a grid-parallel (hybrid) function; the SNA
        # platform uses GEN peak shaving instead.  Family default flipped to
        # False in the PR #220 / issue #197 adjudication (eg4-juzg); the real
        # SNA12K-US cloud dump exposes no _12K_HOLD_GRID_PEAK_SHAVING_POWER,
        # so the register probe cannot re-enable it on this family either.
        assert sna_inverter.supports_grid_peak_shaving is False
        assert sna_inverter.supports_drms is True  # FUNC_DRMS_EN exists
        assert sna_inverter.supports_discharge_recovery_hysteresis is True

    @pytest.mark.asyncio
    async def test_model_specific_parameters_sna(self, sna_inverter: ConcreteInverter) -> None:
        """Test SNA-specific parameter access."""
        await sna_inverter.detect_features()

        # SNA-specific parameters should be accessible
        assert sna_inverter.discharge_recovery_lag_soc == 5
        assert sna_inverter.discharge_recovery_lag_volt == 1.0  # 10 / 10
        assert sna_inverter.quick_charge_minute == 30

    @pytest.mark.asyncio
    async def test_model_specific_parameters_non_sna(
        self, pv_series_inverter: ConcreteInverter
    ) -> None:
        """Test that SNA parameters return None for non-SNA inverters."""
        await pv_series_inverter.detect_features()

        # SNA-specific parameters should return None
        assert pv_series_inverter.discharge_recovery_lag_soc is None
        assert pv_series_inverter.discharge_recovery_lag_volt is None
        assert pv_series_inverter.quick_charge_minute is None


# =============================================================================
# Edge Case Tests
# =============================================================================


class TestEdgeCases:
    """Tests for edge cases and error handling."""

    @pytest.mark.asyncio
    async def test_detect_features_no_parameters(self, mock_client: LuxpowerClient) -> None:
        """Test feature detection when parameters are not available."""
        inverter = ConcreteInverter(
            client=mock_client,
            serial_number="0000000000",
            model="Unknown",
        )
        # Directly set empty parameters to test the edge case
        inverter.parameters = {}

        features = await inverter.detect_features()

        # Should return default features
        assert features.model_family == InverterFamily.UNKNOWN
        assert features.device_type_code == 0
        assert features.grid_type == GridType.UNKNOWN

    def test_model_info_from_string_hex(self) -> None:
        """Test parsing HOLD_MODEL from hex string."""
        # The API might return hex strings like "0x90AC1"
        model = InverterModelInfo.from_raw(int("0x90AC1", 16))
        assert model.raw_value == 0x90AC1

    def test_model_info_from_decimal_string(self) -> None:
        """Test parsing HOLD_MODEL from decimal integer."""
        model = InverterModelInfo.from_raw(592577)  # 0x90AC1 in decimal
        assert model.raw_value == 592577
        # from_raw only preserves raw_value, other fields need from_parameters
        assert model.us_version is False  # Default, not decoded

    def test_features_all_families_have_off_grid(self) -> None:
        """Test that all model families support off-grid by default."""
        for family in InverterFamily:
            features = FAMILY_DEFAULT_FEATURES[family]
            # All inverters in this ecosystem support off-grid/EPS
            assert features.get("off_grid_capable", True) is True

    def test_device_type_code_string_conversion(self) -> None:
        """Test that device type code can be parsed from string."""
        # Test both string and int handling
        features1 = InverterFeatures.from_device_type_code(54)
        features2 = InverterFeatures.from_device_type_code(int("54"))

        assert features1.model_family == features2.model_family
        assert features1.device_type_code == features2.device_type_code


# =============================================================================
# PV String Count Tests
# =============================================================================
#
# pv_string_count is an EXPLICIT, declarative per-inverter-model value: each
# device type code declares how many PV (MPPT) strings it has (0..n).  Models
# without an explicit entry fall back to the count implied by their Modbus
# register set (``pv_string_count_for_model``), so pv1-3 never regresses.


class TestPVStringCount:
    """pv_string_count is per-model and supports 0..n strings."""

    def test_default_features_three_strings(self) -> None:
        # Bare InverterFeatures defaults to the residential norm (3 strings).
        features = InverterFeatures()
        assert features.pv_string_count == 3

    def test_18kpv_and_flexboss21_three_strings(self) -> None:
        # 18kPV and FlexBOSS21 are live-confirmed 3-string (EG4_HYBRID).
        from pylxpweb.constants import (
            DEVICE_TYPE_CODE_FLEXBOSS,
            DEVICE_TYPE_CODE_PV_SERIES,
        )

        for code in (DEVICE_TYPE_CODE_PV_SERIES, DEVICE_TYPE_CODE_FLEXBOSS):
            features = InverterFeatures.from_device_type_code(code)
            assert features.model_family == InverterFamily.EG4_HYBRID
            assert features.pv_string_count == 3

    def test_eg4_offgrid_three_strings(self) -> None:
        from pylxpweb.constants import DEVICE_TYPE_CODE_SNA

        features = InverterFeatures.from_device_type_code(DEVICE_TYPE_CODE_SNA)
        assert features.model_family == InverterFamily.EG4_OFFGRID
        assert features.pv_string_count == 3

    def test_lxp_three_strings(self) -> None:
        features = InverterFeatures.from_device_type_code(DEVICE_TYPE_CODE_LXP_LB)
        assert features.model_family == InverterFamily.LXP
        assert features.pv_string_count == 3

    def test_unknown_model_defaults_to_three_strings(self) -> None:
        # Resolution rule (from_device_type_code):
        #   1. explicit DEVICE_TYPE_CODE_PV_STRING_COUNT entry, else
        #   2. register-derived count (pv_string_count_for_model), else
        #   3. the dataclass default of 3 when the family is genuinely UNKNOWN.
        #
        # An unknown device type code maps to InverterFamily.UNKNOWN, which has
        # NO register model — pv_string_count_for_model("UNKNOWN") == 0 (asserted
        # in test_pv456_registers.py).  Because the register-derived count is 0
        # (not >0), step 2 does NOT override, so the residential default of 3
        # stands.  This guarantees pv1-3 always work even for unrecognised models
        # (no regression).
        from pylxpweb.registers.inverter_input import pv_string_count_for_model

        # Precondition for this test's reasoning: UNKNOWN has no PV registers.
        assert pv_string_count_for_model(InverterFamily.UNKNOWN.value) == 0

        features = InverterFeatures.from_device_type_code(99999)
        assert features.model_family == InverterFamily.UNKNOWN
        # Resolved count is the dataclass default (3), NOT the register count (0).
        assert features.pv_string_count == 3

    def test_explicit_map_is_authoritative_source(self) -> None:
        from pylxpweb.constants import (
            DEVICE_TYPE_CODE_FLEXBOSS,
            DEVICE_TYPE_CODE_PV_SERIES,
        )
        from pylxpweb.devices.inverters._features import DEVICE_TYPE_CODE_PV_STRING_COUNT

        # Live-confirmed models are declared explicitly (the maintainable spot).
        assert DEVICE_TYPE_CODE_PV_STRING_COUNT[DEVICE_TYPE_CODE_PV_SERIES] == 3
        assert DEVICE_TYPE_CODE_PV_STRING_COUNT[DEVICE_TYPE_CODE_FLEXBOSS] == 3

    def test_count_supports_zero_strings(self) -> None:
        # 0 strings (battery-only / AC-coupled-only) must be representable.
        features = InverterFeatures(pv_string_count=0)
        assert features.pv_string_count == 0

    def test_count_supports_five_strings(self) -> None:
        # Flexibility for a hypothetical >3-string model.
        features = InverterFeatures(pv_string_count=5)
        assert features.pv_string_count == 5


@pytest.mark.parametrize(
    ("code", "family", "grid_type"),
    [
        (20, InverterFamily.LXP, GridType.SINGLE_PHASE),
        (2102, InverterFamily.EG4_OFFGRID, GridType.SPLIT_PHASE),
        (44, InverterFamily.LXP, GridType.SPLIT_PHASE),
        (2092, InverterFamily.EG4_HYBRID, GridType.SPLIT_PHASE),
    ],
)
def test_field_reported_codes_agree_across_discovery_and_features(
    code: int, family: InverterFamily, grid_type: GridType
) -> None:
    """Discovery and feature gating preserve the reported full register word."""
    from pylxpweb.transports.discovery import get_model_family_name

    assert get_inverter_family(code) is family
    assert get_model_family_name(code) == family.value
    features = InverterFeatures.from_device_type_code(code)
    assert features.device_type_code == code
    assert features.model_family is family
    assert features.grid_type is grid_type
    restored = InverterFeatures.from_family(family, code)
    assert restored is not None
    assert restored.device_type_code == code
    assert restored.grid_type is grid_type


@pytest.mark.parametrize("code", [0x1014, 0x1036, 0x012C])
def test_unreported_high_byte_variants_remain_unknown(code: int) -> None:
    """Low-byte collisions must not promote unverified models to writable families."""
    from pylxpweb.transports.discovery import get_model_family_name

    assert get_inverter_family(code) is InverterFamily.UNKNOWN
    assert get_model_family_name(code) == "UNKNOWN"
    features = InverterFeatures.from_device_type_code(code)
    assert features.device_type_code == code
    assert features.model_family is InverterFamily.UNKNOWN
    assert features.grid_type is GridType.UNKNOWN


def test_gen_lb_eu_rating_is_not_inferred_from_other_families() -> None:
    model = InverterModelInfo(power_rating=6)
    assert model.get_model_name(20) == "GEN-LB-EU"
    assert model.get_power_rating_kw(20) == 0
    assert model.get_model_name(2102) == "EG4-12KXP"
