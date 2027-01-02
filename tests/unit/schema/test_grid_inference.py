"""Unit tests for HA-location + live-register grid/phase/voltage corroboration."""

from __future__ import annotations

from pylxpweb.devices.inverters._features import GridType
from pylxpweb.schema import (
    RegisterGridReadings,
    country_from_timezone,
    infer_grid_configuration,
)


class TestGridInferenceAndMixedVoltageRegions:
    def test_brazil_mixed_voltage_corroborates_split_vs_single_127_vs_single_220(self) -> None:
        # Brazil bifásico (127V L1 + 127V L2, 220V L-L, 60 Hz)
        bifasico = infer_grid_configuration(
            country_code="BR",
            readings=RegisterGridReadings(
                grid_voltage_r=221.0,
                grid_l1_voltage=127.2,
                grid_l2_voltage=126.8,
                grid_frequency=60.0,
            ),
        )
        assert bifasico.grid_type == GridType.SPLIT_PHASE
        assert bifasico.nominal_voltage_v == 220
        assert bifasico.nominal_frequency_hz == 60
        assert bifasico.mixed_voltage_region is True
        assert bifasico.corroborated is True
        assert bifasico.confidence == "high"
        assert bifasico.source == "registers_corroborated"

        # Brazil monofásico 220 V (no L1/L2 split legs, 60 Hz)
        mono_220 = infer_grid_configuration(
            country_code="BR",
            readings=RegisterGridReadings(
                grid_voltage_r=222.5,
                grid_voltage_s=0.0,
                grid_voltage_t=0.0,
                grid_frequency=60.0,
            ),
        )
        assert mono_220.grid_type == GridType.SINGLE_PHASE
        assert mono_220.nominal_voltage_v == 220
        assert mono_220.nominal_frequency_hz == 60
        assert mono_220.corroborated is True
        assert mono_220.confidence == "high"

        # Brazil monofásico 127 V
        mono_127 = infer_grid_configuration(
            time_zone="America/Sao_Paulo",
            readings=RegisterGridReadings(
                grid_voltage_r=126.5,
                grid_frequency=60.0,
            ),
        )
        assert mono_127.country_code == "BR"
        assert mono_127.grid_type == GridType.SINGLE_PHASE
        assert mono_127.nominal_voltage_v == 127
        assert mono_127.nominal_frequency_hz == 60
        assert mono_127.corroborated is True

        # Brazil offline (no live grid readings) -> low confidence warning for mixed voltage
        offline_br = infer_grid_configuration(
            country_code="BR",
            readings=RegisterGridReadings(),
        )
        assert offline_br.mixed_voltage_region is True
        assert offline_br.confidence == "low"
        assert offline_br.disagreement_note is not None

    def test_us_split_phase_and_eu_three_phase_corroboration(self) -> None:
        us = infer_grid_configuration(
            country_code="US",
            readings=RegisterGridReadings(
                grid_voltage_r=241.2,
                grid_l1_voltage=120.5,
                grid_l2_voltage=120.7,
                grid_frequency=60.0,
            ),
        )
        assert us.grid_type == GridType.SPLIT_PHASE
        assert us.nominal_voltage_v == 240
        assert us.nominal_frequency_hz == 60
        assert us.corroborated is True
        assert us.confidence == "high"

        de_3p = infer_grid_configuration(
            time_zone="Europe/Berlin",
            readings=RegisterGridReadings(
                grid_voltage_r=231.0,
                grid_voltage_s=230.5,
                grid_voltage_t=232.0,
                grid_frequency=50.0,
            ),
        )
        assert de_3p.country_code == "DE"
        assert de_3p.grid_type == GridType.THREE_PHASE
        assert de_3p.nominal_voltage_v == 230
        assert de_3p.nominal_frequency_hz == 50
        assert de_3p.corroborated is True

    def test_disagreement_between_location_and_registers_is_flagged(self) -> None:
        # HA says US (60 Hz), but live inverter reports 50 Hz 230 V single-phase
        res = infer_grid_configuration(
            country_code="US",
            readings=RegisterGridReadings(
                grid_voltage_r=231.0,
                grid_frequency=50.0,
            ),
        )
        assert res.grid_type == GridType.SINGLE_PHASE
        assert res.nominal_frequency_hz == 50
        assert res.corroborated is False
        assert res.source == "registers_only"
        assert res.disagreement_note is not None

    def test_user_override_wins_and_flags_register_mismatch(self) -> None:
        res = infer_grid_configuration(
            country_code="BR",
            readings=RegisterGridReadings(
                grid_voltage_r=220.0,
                grid_l1_voltage=127.0,
                grid_l2_voltage=127.0,
                grid_frequency=60.0,
            ),
            user_override_grid_type=GridType.SINGLE_PHASE,
        )
        assert res.grid_type == GridType.SINGLE_PHASE
        assert res.source == "user_override"
        assert res.disagreement_note is not None
        assert country_from_timezone("America/Fortaleza") == "BR"
