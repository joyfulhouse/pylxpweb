"""``pylxpweb-collect --sanitize`` must leave no serial number in a shared file."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import signal
import zipfile
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aioresponses import aioresponses

from pylxpweb import LuxpowerClient
from pylxpweb.cli import collect_device_data
from pylxpweb.cli.collect_device_data import (
    add_serial,
    collect_serials,
    main_async,
    mask_serials,
    sanitize_output,
    sanitize_serial,
)
from pylxpweb.exceptions import LuxpowerAPIError

SERIAL = "1234567890"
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

    result = sanitize_output(data, SERIAL_MAP)

    text = json.dumps(result)
    assert SERIAL not in text
    assert "BAT0012345" not in text
    first = result["battery_info"]["batteryArray"][0]
    assert first == {"batteryKey": "12******90_Battery_ID_01", "batterySn": "Battery_ID_01"}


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


@pytest.mark.parametrize(
    "data",
    [
        {"inverterSns": ["52123E4578"], "snList": ["BA12345678"]},
        {"datalogSn": "52123E4578, BA12345678"},
        {"datalogSn": " 52123E4578 ", "batterySn": "BA12345678", "note": "ba12345678_01"},
        {"batterySn": "52123E4578", "deep": [{"dongleSn": "BA12345678"}], "BA12345678": 1},
    ],
)
def test_serials_in_lists_joined_texts_keys_and_lower_case(data: dict[str, Any]) -> None:
    text = json.dumps(sanitize_output(data, {})).upper()

    assert "52123E4578" not in text
    assert "BA12345678" not in text


def test_serial_stored_as_a_number() -> None:
    data = {"serialNum": 1234567890, "batteryKey": "1234567890_1", "ePv": 1234567, "on": True}

    assert mask_serials(data, {}) == {
        "serialNum": "12******90",
        "batteryKey": "12******90_1",
        "ePv": 1234567,
        "on": True,
    }


def test_input_is_not_changed() -> None:
    data = {"serialNum": SERIAL, "count": 3, "flag": True, "none": None}

    assert mask_serials(data, {}) == {**data, "serialNum": "12******90"}
    assert data["serialNum"] == SERIAL


@pytest.mark.parametrize(
    "data",
    [
        {"serialNum": SERIAL, "batteryKey": f"{SERIAL}_Battery_ID_01"},
        {"sn": SERIAL, "note": f"{SERIAL} offline"},
        {"HOLD_SERIAL_NUM": SERIAL, "other": f"{SERIAL}_1"},
        {"HOLD_DATALOG_SN": SERIAL, "other": f"{SERIAL}_1"},
        {"batteryKey": f"{SERIAL}_Battery_ID_01", "note": SERIAL},
        {"batteryKey": f"{SERIAL}_BAT0012345", "note": SERIAL},
        {f"{SERIAL}_Battery_ID_01": {"note": SERIAL}},
        {"batterySn": "1234 5678 90", "note": "1234 5678 90"},
        {"batterySn": f"AB12345678:{SERIAL}", "note": SERIAL},
    ],
)
def test_serial_that_is_not_in_the_account(data: dict[str, Any]) -> None:
    text = json.dumps(sanitize_output(data, {}))

    assert SERIAL not in text
    assert "1234 5678 90" not in text


def test_two_serials_never_get_the_same_mask() -> None:
    serial_map: dict[str, str] = {}

    assert add_serial("52123E4578", serial_map) == "52******78"
    assert add_serial("52993E4578", serial_map) == "52******78_2"
    assert add_serial("52993e4578", serial_map) == "52******78_2"
    result = sanitize_output({"52123E4578": 1, "52993E4578": 2}, serial_map)
    assert result == {"52******78": 1, "52******78_2": 2}


def test_placeholders_and_other_values_stay_readable() -> None:
    data = {
        "batterySn": "Unknown",
        "datalogSn": "000000",
        "state": "unknown state",
        "raw": "0000000000",
        "HOLD_MODEL": "0x986C0",
        "fwCode": "FAAB-2525",
    }

    assert sanitize_output(data, {}) == data


def test_short_serial_is_masked_in_its_field_only() -> None:
    data = {"batterySn": "A1234", "other": "A1234"}

    assert sanitize_output(data, {}) == {"batterySn": "A***4", "other": "A1234"}


def test_plant_location_and_account_are_hidden() -> None:
    data = {
        "plantName": "Smith Home",
        "plantId": 99999,
        "deep": [{"stationId": "99999", "address": "1 Real Road", "latitude": 12.5}],
        "email": "someone@example.org",
        "_errors": {
            "runtime": f"LuxpowerAPIError: {{'plantName': 'Smith Home', 'sn': '{SERIAL}'}}"
        },
    }

    result = sanitize_output(data, dict(SERIAL_MAP), {"Smith Home"})

    assert result == {
        "plantName": "My Solar System",
        "plantId": 0,
        "deep": [{"stationId": "0", "address": "123 Example Street", "latitude": 0.0}],
        "email": "hidden",
        "_errors": {
            "runtime": "LuxpowerAPIError: {'plantName': 'My Solar System', 'sn': '12******90'}"
        },
    }


@pytest.mark.parametrize("names", [("Smith", "Smith Home"), ("Smith Home", "Smith")])
def test_plant_name_inside_another_one(names: tuple[str, ...]) -> None:
    """No order of the names may leave "Home" readable."""
    data = {"_errors": {"runtime": "{'a': 'Smith Home', 'b': 'Smith'}", "energy": "Smith Home"}}

    assert sanitize_output(data, {}, names) == {
        "_errors": {
            "runtime": "{'a': 'My Solar System', 'b': 'My Solar System'}",
            "energy": "My Solar System",
        }
    }


def test_plant_name_quoted_with_escapes() -> None:
    name = 'Zoë\'s "Home"'
    data = {"_errors": {"runtime": f"Full response: {{'plantName': {name!r}}}"}}

    result = sanitize_output(data, {}, {name, ""})

    assert result["_errors"]["runtime"] == "Full response: {'plantName': 'My Solar System'}"


async def test_no_file_of_a_run_has_a_serial(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Every serial is hidden in all files, also in those of the devices before it."""
    account = ["52123E4578", "52993E4578"]
    outside = ["4100112233", "BA12345678"]
    devices = [
        {
            "serial_num": serial,
            "device_type": "18K PV",
            "plant_id": 1,
            "plant_name": "Smith Home",
            "status": "Online",
        }
        for serial in account
    ]

    def files(serial: str, values: dict[str, Any], api: dict[str, Any]) -> Any:
        block = {
            "start_register": 0,
            "block_size": 1,
            "parameter_count": len(values),
            "parameter_keys": list(values),
            "sample_values": values,
            "boundary_validation": {
                "leading_empty_registers": 0,
                "original_start": 0,
                "actual_start": 0,
            },
        }
        metadata = {"serial_num": serial, "device_type": "18K PV"}
        register_file = {
            "metadata": {
                **metadata,
                "timestamp": "2026-01-01T00:00:00",
                "base_url": "https://example.org",
                "pylxpweb_version": "0",
                "merged_ranges": [{"start": 0, "length": 1, "end": 0}],
            },
            "statistics": {
                "total_blocks": 1,
                "total_parameters": len(values),
                "blocks_with_leading_empty": 0,
            },
            "register_blocks": [block],
            "all_parameter_names": list(values),
        }
        return register_file, {"metadata": metadata, **api}

    collected = [
        files(account[0], {"note": outside[0]}, {"note": f"{account[1]} {outside[1]}"}),
        files(account[1], {"masterInverterSn": outside[0]}, {"batterySn": outside[1]}),
    ]
    monkeypatch.setattr(collect_device_data, "LuxpowerClient", MagicMock())
    monkeypatch.setattr(
        collect_device_data, "discover_all_devices", AsyncMock(return_value=devices)
    )
    monkeypatch.setattr(
        collect_device_data, "collect_single_device", AsyncMock(side_effect=collected)
    )
    args = argparse.Namespace(
        username="u", password="p", base_url=None, output_dir=str(tmp_path), sanitize=True,
        no_api=False,
    )  # fmt: skip

    assert await main_async(args) == 0

    (archive,) = tmp_path.glob("*.zip")
    with zipfile.ZipFile(archive) as zipped:
        contents = {name: zipped.read(name).decode() for name in zipped.namelist()}
    assert sorted(contents) == [
        "18KPV_52xxxxxx78.json",
        "18KPV_52xxxxxx78.md",
        "18KPV_52xxxxxx78_2.json",
        "18KPV_52xxxxxx78_2.md",
        "18KPV_52xxxxxx78_2_api_responses.json",
        "18KPV_52xxxxxx78_api_responses.json",
    ]
    everything = "".join(contents.values()) + capsys.readouterr().out
    for secret in (*account, *outside, "Smith Home"):
        assert secret not in everything


async def test_answer_quoted_in_an_error_text() -> None:
    """An answer without a message is quoted in full, with everything it holds."""
    answer = {
        "success": False,
        "batterySn": "BA12345678",
        "note": "BA12345678 of Smith Home",
        "address": "1 Real Road",
        "email": None,
    }
    client = LuxpowerClient("user", "password")
    with aioresponses() as mocked:
        mocked.post(re.compile(".*"), payload=answer, repeat=True)
        with pytest.raises(LuxpowerAPIError) as error:
            await client._request("POST", "/x")
    await client.close()
    data = {"_errors": {"runtime": f"LuxpowerAPIError: {error.value}"}}
    serial_map: dict[str, str] = {}
    collect_serials(data, serial_map)
    assert list(serial_map) == ["BA12345678"]

    text = sanitize_output(data, {}, {"Smith Home"})["_errors"]["runtime"]

    expected = {
        **answer,
        "batterySn": "BA******78",
        "note": "BA******78 of My Solar System",
        "address": "123 Example Street",
    }
    assert text.endswith(f"No error message. Full response: {expected}")


def test_unreadable_quoted_answer_is_left_out() -> None:
    data = {"_errors": {"runtime": "Error: Full response: {'address': '1 Real Road', 'a': nan}"}}

    assert sanitize_output(data, {}) == {"_errors": {"runtime": "Error: Full response: left out"}}


@pytest.mark.parametrize("finished", [1, 0])
def test_ctrl_c_saves_the_finished_devices(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    finished: int,
) -> None:
    devices = [
        {
            "serial_num": serial,
            "device_type": "18K PV",
            "plant_id": 1,
            "plant_name": "Smith Home",
            "status": "Online",
        }
        for serial in ("52123E4578", "52993E4578", "4100112233")
    ]
    started: list[str] = []

    async def collect(_client: Any, serial: str, device_type: str, include_api: bool) -> Any:
        started.append(serial)
        if len(started) > finished:
            os.kill(os.getpid(), signal.SIGINT)
            await asyncio.sleep(30)
        return {"metadata": {"serial_num": serial, "device_type": device_type}}, None

    monkeypatch.setattr(collect_device_data, "LuxpowerClient", MagicMock())
    monkeypatch.setattr(
        collect_device_data, "discover_all_devices", AsyncMock(return_value=devices)
    )
    monkeypatch.setattr(collect_device_data, "collect_single_device", collect)
    monkeypatch.setattr(collect_device_data, "create_markdown_report", lambda data: str(data))
    args = argparse.Namespace(
        username="u", password="p", base_url=None, output_dir=str(tmp_path), sanitize=True,
        no_api=True,
    )  # fmt: skip

    assert asyncio.run(main_async(args)) == 130

    assert len(started) == finished + 1
    archives = list(tmp_path.glob("*.zip"))
    assert len(archives) == finished
    for archive in archives:
        with zipfile.ZipFile(archive) as zipped:
            assert sorted(zipped.namelist()) == ["18KPV_52xxxxxx78.json", "18KPV_52xxxxxx78.md"]
            assert b"52123E4578" not in b"".join(map(zipped.read, zipped.namelist()))
    assert "Collection Complete" not in capsys.readouterr().out
