"""``pylxpweb-collect --sanitize`` must leave no serial number in a shared file."""

from __future__ import annotations

import json
from typing import Any

from pylxpweb.cli.collect_device_data import (
    mask_serials,
    sanitize_api_responses,
    sanitize_output,
    sanitize_serial,
)

SERIAL = "4512670118"
SERIAL_MAP = {SERIAL: sanitize_serial(SERIAL)}


def test_api_responses_hide_serials_inside_other_values() -> None:
    data = {
        "battery_info": {
            "serialNum": SERIAL,
            "batteryArray": [
                {"batteryKey": f"{SERIAL}_Battery_ID_01", "batterySn": "Battery_ID_01"},
                {"batteryKey": f"{SERIAL}_BAT0012345", "batterySn": "BAT0012345"},
            ],
        }
    }

    result = sanitize_api_responses(data, SERIAL_MAP)

    text = json.dumps(result)
    assert SERIAL not in text
    assert "BAT0012345" not in text
    first = result["battery_info"]["batteryArray"][0]
    assert first == {"batteryKey": "45******18_Battery_ID_01", "batterySn": "Battery_ID_01"}


def test_registers_hide_a_master_inverter_outside_the_account() -> None:
    data: dict[str, Any] = {
        "metadata": {"serial_num": SERIAL},
        "register_blocks": [
            {
                "parameter_keys": ["masterInverterSn"],
                "sample_values": {
                    "HOLD_SERIAL_NUM": SERIAL,
                    "HOLD_DATALOG_SN": "BA12345678",
                    "masterInverterSn": "52123E4578",
                    "HOLD_MODEL": "0x986C0",
                    "HOLD_FW_CODE": "FAAB-2525",
                    "HOLD_DEVICE_TYPE_CODE": "2092",
                },
            }
        ],
        "all_parameter_names": ["masterInverterSn"],
    }

    result = sanitize_output(data, SERIAL_MAP)

    text = json.dumps(result)
    for secret in (SERIAL, "BA12345678", "52123E4578"):
        assert secret not in text
    # The values that identify the model stay readable
    values = result["register_blocks"][0]["sample_values"]
    assert values["HOLD_MODEL"] == "0x986C0"
    assert values["HOLD_FW_CODE"] == "FAAB-2525"
    assert values["HOLD_DEVICE_TYPE_CODE"] == "2092"
    assert result["all_parameter_names"] == ["masterInverterSn"]


def test_input_is_not_changed() -> None:
    data = {"serialNum": SERIAL, "count": 3, "flag": True, "none": None}

    assert mask_serials(data, {}) == {**data, "serialNum": "45******18"}
    assert data["serialNum"] == SERIAL
