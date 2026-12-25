#!/usr/bin/env python3
"""Device Data Collection Tool for pylxpweb.

This script automatically discovers and collects comprehensive device information
from all Luxpower/EG4 inverters in your account. It's designed to help developers
add support for new/unknown inverter models.

The tool:
1. Discovers all plants and devices in your account
2. Reads all register values from each device
3. Generates JSON and Markdown reports for each device

Usage:
    pylxpweb-collect -u YOUR_USERNAME -p YOUR_PASSWORD

    # For EU Luxpower portal users:
    pylxpweb-collect -u YOUR_USERNAME -p YOUR_PASSWORD -b https://eu.luxpowertek.com

    # For US Luxpower portal users:
    pylxpweb-collect -u YOUR_USERNAME -p YOUR_PASSWORD -b https://us.luxpowertek.com

For detailed instructions, see: https://github.com/joyfulhouse/pylxpweb/blob/main/docs/COLLECT_DEVICE_DATA.md
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import json
import re
import sys
import zipfile
from collections.abc import Collection
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

# Handle imports whether run as module or directly
try:
    from pylxpweb import __version__
    from pylxpweb.client import LuxpowerClient
except ImportError:
    # Running directly from source
    sys.path.insert(0, str(Path(__file__).parent.parent.parent.parent / "src"))
    from pylxpweb import __version__
    from pylxpweb.client import LuxpowerClient


GITHUB_ISSUES_URL = "https://github.com/joyfulhouse/pylxpweb/issues/new"
GITHUB_DISCUSSIONS_URL = "https://github.com/joyfulhouse/pylxpweb/discussions"


def sanitize_serial(serial: str) -> str:
    """Mask a serial number for privacy.

    Example: "1234567890" -> "12******90"
    """
    if len(serial) >= 6:
        return f"{serial[:2]}{'*' * (len(serial) - 4)}{serial[-2:]}"
    elif len(serial) > 2:
        return f"{serial[0]}{'*' * (len(serial) - 2)}{serial[-1]}"
    return "*" * len(serial)


# Names of fields that hold serial numbers: serialNum, batterySn, inverterSns, snList, ...
_SERIAL_KEY = re.compile(r"sn(?:s|list)?$|serial", re.IGNORECASE)

# Values of such a field that only number the battery and identify nobody
_BATTERY_POSITION = re.compile(r"Battery_ID_\d{1,3}")

# A battery key starts with the serial of the inverter
_BATTERY_KEY = re.compile(r"([A-Za-z0-9]{6,})_Battery_ID_\d")

# Shorter values could match unrelated text when replaced everywhere
_MIN_SERIAL_LENGTH = 6

# Fields with the name or ID of a plant, a location or the account
_PLANT_NAME_KEYS = {"plantname", "plant_name", "stationname", "station_name"}
_PLANT_ID_KEYS = {"plantid", "plant_id", "stationid", "station_id"}
_LOCATION_KEYS = {"address", "latitude", "longitude", "lat", "lng", "lon"}
_ACCOUNT_KEYS = {"username", "realname", "email", "phone", "phonenumber", "ip"}

_PLANT_PLACEHOLDER = "My Solar System"

# The client puts this before an answer that it quotes in an error text
_QUOTED_ANSWER = "Full response: "

# What a shell reports for a program stopped with Ctrl+C
_EXIT_INTERRUPTED = 130


def add_serial(serial: str, serial_map: dict[str, str]) -> str:
    """Put a serial number into ``serial_map`` (in upper case) and return its mask.

    Two serials never get the same mask, so that two devices stay distinguishable.
    """
    key = serial.upper()
    if key not in serial_map:
        first = mask = sanitize_serial(serial)
        number = 1
        while mask in serial_map.values():
            number += 1
            mask = f"{first}_{number}"
        serial_map[key] = mask
    return serial_map[key]


def _serials_in(text: str) -> list[str]:
    """Return the serial numbers in the value of a serial field.

    It can hold several. Text without a digit ("Unknown") and zeros are none.
    """
    parts = [part for part in re.split(r"[\s,;:|/]+", text) if len(part) >= _MIN_SERIAL_LENGTH]
    return [
        part
        for part in parts or [text.strip()]
        if len(part) >= _MIN_SERIAL_LENGTH
        and "*" not in part
        and re.search(r"[1-9]", part)
        and not _BATTERY_POSITION.fullmatch(part)
    ]


def _quoted_answer(text: str) -> tuple[str, Any]:
    """Split an error text into its own words and the answer it quotes, or None.

    Only as data can the answer be sanitized by its field names. If it can't be
    read, it is left out.
    """
    words, marker, answer = text.partition(_QUOTED_ANSWER)
    if not marker:
        return text, None
    try:
        return words + marker, ast.literal_eval(answer)
    except (ValueError, SyntaxError, MemoryError, RecursionError):
        return words + marker, "left out"


def collect_serials(value: Any, serial_map: dict[str, str], key: str = "") -> None:
    """Add every serial number in ``value`` to ``serial_map``.

    Serials are the values of serial fields (text, a number or a list) and the
    first part of a battery key ("1234567890_Battery_ID_01").
    """
    if isinstance(value, dict):
        for name, item in value.items():
            collect_serials(str(name), serial_map)
            collect_serials(item, serial_map, str(name))
    elif isinstance(value, list):
        for item in value:
            collect_serials(item, serial_map, key)
    elif isinstance(value, (str, int)) and not isinstance(value, bool):
        text = str(value)
        answer = _quoted_answer(text)[1]
        if answer is not None:
            collect_serials(answer, serial_map)
        found = _BATTERY_KEY.findall(text)
        if _SERIAL_KEY.search(key):
            found += _serials_in(text)
        elif key.lower() == "batterykey":
            found += _serials_in(text.split("_")[0])
        for serial in found:
            add_serial(serial, serial_map)


def mask_serials(obj: Any, serial_map: dict[str, str]) -> Any:
    """Return a copy of ``obj`` with every serial number masked.

    A serial also appears inside other values, for example in a battery key, and
    a device can name one that isn't in the account (``masterInverterSn``). So
    this first adds all serials of ``obj`` to ``serial_map``, and then replaces
    everything in ``serial_map`` everywhere, in upper and lower case.
    """
    collect_serials(obj, serial_map)
    masks = {k.upper(): v for k, v in serial_map.items() if len(k) >= _MIN_SERIAL_LENGTH}
    # Longest first, so that a serial inside a longer one can't leave a part of it
    longest_first = sorted(masks, key=len, reverse=True)
    pattern = re.compile("|".join(map(re.escape, longest_first)), re.IGNORECASE | re.ASCII)

    def replace(value: Any, key: str = "") -> Any:
        if isinstance(value, str):
            if masks:
                value = pattern.sub(lambda match: masks[match.group().upper()], value)
            # Too short to be replaced everywhere
            if _SERIAL_KEY.search(key) and 2 < len(value) < _MIN_SERIAL_LENGTH:
                return sanitize_serial(value)
            return value
        if isinstance(value, int) and not isinstance(value, bool):
            return masks.get(str(value), value)
        if isinstance(value, dict):
            return {replace(name): replace(item, str(name)) for name, item in value.items()}
        if isinstance(value, list):
            return [replace(item, key) for item in value]
        return value

    return replace(obj)


def sanitize_plant_name(_name: str) -> str:
    """Replace plant name with generic placeholder."""
    return _PLANT_PLACEHOLDER


def sanitize_location(value: Any) -> Any:
    """Sanitize location-related values (lat/long, addresses)."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        # Latitude/longitude - replace with 0.0
        return 0.0
    if isinstance(value, str):
        # Address string - replace with placeholder
        return "123 Example Street"
    return value


def sanitize_output(
    data: dict[str, Any],
    serial_map: dict[str, str],
    plant_names: Collection[str] = (),
) -> dict[str, Any]:
    """Return a copy of a collected file without data that identifies the owner.

    Args:
        data: The content of the file
        serial_map: Serial (upper case) -> mask. Serials found in ``data`` are added
        plant_names: Names to replace in error texts, which can quote an answer

    Returns:
        Copy with masked serial numbers, plant names and IDs, location and account
    """

    def hide(value: Any, key: str = "") -> Any:
        name = key.lower()
        if isinstance(value, dict):
            if key == "_errors":
                return {endpoint: hide_in_error(str(text)) for endpoint, text in value.items()}
            return {item_key: hide(item, str(item_key)) for item_key, item in value.items()}
        if isinstance(value, list):
            return [hide(item, key) for item in value]
        if value is None or value == "":
            return value
        if name in _PLANT_NAME_KEYS:
            return sanitize_plant_name(str(value))
        if name in _PLANT_ID_KEYS:
            return "0" if isinstance(value, str) else 0
        if name in _LOCATION_KEYS:
            return sanitize_location(value)
        if name in _ACCOUNT_KEYS:
            return "hidden"
        return value

    # An error text can quote an answer as Python shows it. Longest first, so that
    # "Smith" can't leave a part of "Smith Home"
    quoted = {form for name in plant_names if name for form in (name, repr(name)[1:-1])}
    plants = re.compile("|".join(map(re.escape, sorted(quoted, key=len, reverse=True))))

    def hide_plants(text: str) -> str:
        return plants.sub(_PLANT_PLACEHOLDER, text) if quoted else text

    def hide_in_error(text: str) -> str:
        words, answer = _quoted_answer(text)
        return hide_plants(words if answer is None else f"{words}{hide(answer)}")

    masked: dict[str, Any] = mask_serials(hide(data), serial_map)
    return masked


async def _fetch_raw_endpoint(
    client: LuxpowerClient,
    endpoint: str,
    serial_num: str,
) -> tuple[dict[str, Any] | None, str | None]:
    """Fetch raw JSON from an API endpoint, bypassing Pydantic validation.

    Returns (raw_dict, None) on success, or (None, error_string) on failure.
    Bypasses model_validate() so we always capture the full API response,
    even for device types with schemas our Pydantic models don't cover
    (e.g. GridBOSS runtime vs InverterRuntime).
    """
    try:
        await client._ensure_authenticated()
        response = await client._request(
            "POST",
            endpoint,
            data={"serialNum": serial_num},
        )
        return (response, None)
    except Exception as exc:
        return (None, f"{type(exc).__name__}: {exc}")


# API endpoint paths for the collect tool
_API_ENDPOINTS: dict[str, str] = {
    "battery_info": "/WManage/api/battery/getBatteryInfo",
    "runtime": "/WManage/api/inverter/getInverterRuntime",
    "energy": "/WManage/api/inverter/getInverterEnergyInfo",
    "midbox_runtime": "/WManage/api/midbox/getMidboxRuntime",
}


async def collect_api_responses(
    client: LuxpowerClient,
    serial_num: str,
) -> dict[str, Any]:
    """Fetch raw cloud API responses for a device.

    Uses raw HTTP calls (bypassing Pydantic validation) so the full API
    response is always captured regardless of device type.  Each endpoint
    is called independently so partial results are returned even if some
    endpoints fail.  Errors are recorded per-endpoint so failures are
    never silent.
    """
    results: dict[str, Any] = {}
    errors: dict[str, str] = {}

    for name, endpoint in _API_ENDPOINTS.items():
        data, err = await _fetch_raw_endpoint(client, endpoint, serial_num)
        results[name] = data
        if err:
            errors[name] = err
            # The text can quote the answer, so only the file gets it
            print(f"      {name}: FAILED ({err.partition(':')[0]})")
        else:
            print(f"      {name}: OK")

    if errors:
        results["_errors"] = errors

    return results


def merge_ranges(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Merge overlapping register ranges into consolidated ranges."""
    if not ranges:
        return []

    intervals = [(start, start + length - 1) for start, length in ranges]
    intervals.sort(key=lambda x: x[0])

    merged = [intervals[0]]
    for current_start, current_end in intervals[1:]:
        last_start, last_end = merged[-1]
        if current_start <= last_end + 1:
            merged[-1] = (last_start, max(last_end, current_end))
        else:
            merged.append((current_start, current_end))

    return [(start, end - start + 1) for start, end in merged]


async def find_min_block_size(
    client: LuxpowerClient,
    serial_num: str,
    start_register: int,
    max_size: int = 127,
) -> tuple[int | None, dict[str, Any]]:
    """Find minimum block size needed to get data from a register."""
    for block_size in range(1, max_size + 1):
        try:
            response = await client.api.control.read_parameters(
                serial_num,
                start_register=start_register,
                point_number=block_size,
            )

            if response.success and response.parameters:
                return (block_size, response.parameters)

            await asyncio.sleep(0.1)

        except Exception:
            await asyncio.sleep(0.1)
            continue

    return (None, {})


async def validate_block_boundaries(
    client: LuxpowerClient,
    serial_num: str,
    start_register: int,
    block_size: int,
    baseline_params: dict[str, Any],
) -> dict[str, Any]:
    """Detect leading empty registers in a multi-register block."""
    if block_size <= 1:
        return {
            "original_start": start_register,
            "original_size": block_size,
            "actual_start": start_register,
            "actual_size": block_size,
            "leading_empty_registers": 0,
        }

    baseline_param_keys = sorted(baseline_params.keys())
    leading_empty = 0

    for offset in range(1, block_size):
        test_start = start_register + offset
        test_size = block_size - offset

        try:
            test_response = await client.api.control.read_parameters(
                serial_num,
                start_register=test_start,
                point_number=test_size,
            )

            if not test_response.success or not test_response.parameters:
                break

            test_param_keys = sorted(test_response.parameters.keys())

            if test_param_keys == baseline_param_keys:
                leading_empty = offset
                await asyncio.sleep(0.1)
            else:
                break

        except Exception:
            break

    actual_start = start_register + leading_empty
    actual_size = block_size - leading_empty

    return {
        "original_start": start_register,
        "original_size": block_size,
        "actual_start": actual_start,
        "actual_size": actual_size,
        "leading_empty_registers": leading_empty,
    }


async def map_register_range(
    client: LuxpowerClient,
    serial_num: str,
    start: int,
    length: int,
    validate_boundaries: bool = True,
    indent: str = "    ",
) -> list[dict[str, Any]]:
    """Map a register range using dynamic block sizing."""
    print(f"{indent}Mapping registers {start} to {start + length - 1}")

    blocks = []
    range_end = start + length
    current_reg = start

    while current_reg < range_end:
        print(f"{indent}  Register {current_reg:4d}: ", end="", flush=True)

        block_size, params = await find_min_block_size(
            client, serial_num, current_reg, max_size=127
        )

        if block_size is None:
            print("No data - stopping scan")
            break

        param_keys = sorted(params.keys())
        print(f"Block size={block_size:2d}, {len(param_keys):3d} params")

        boundary_info: dict[str, Any] = {}
        if validate_boundaries and block_size > 1:
            boundary_info = await validate_block_boundaries(
                client, serial_num, current_reg, block_size, params
            )

            if boundary_info["leading_empty_registers"] > 0:
                print(
                    f"{indent}    -> Actual: register {boundary_info['actual_start']}, "
                    f"size {boundary_info['actual_size']} "
                    f"({boundary_info['leading_empty_registers']} leading empty)"
                )
        else:
            boundary_info = {
                "original_start": current_reg,
                "original_size": block_size,
                "actual_start": current_reg,
                "actual_size": block_size,
                "leading_empty_registers": 0,
            }

        blocks.append(
            {
                "start_register": current_reg,
                "block_size": block_size,
                "end_register": current_reg + block_size - 1,
                "parameter_count": len(param_keys),
                "parameter_keys": param_keys,
                "sample_values": params,
                "boundary_validation": boundary_info,
            }
        )

        current_reg += block_size

    return blocks


def format_sample_value(value: Any) -> str:
    """Format a sample value for markdown table."""
    if isinstance(value, (bool, int, float)):
        return str(value)
    elif isinstance(value, str):
        return f'"{value}"'
    else:
        return str(value)


def create_markdown_report(data: dict[str, Any]) -> str:
    """Create markdown report from register data."""
    metadata = data.get("metadata", {})
    statistics = data.get("statistics", {})
    register_blocks = data.get("register_blocks", [])

    lines = []

    # Title
    device_type = metadata.get("device_type", "Unknown Device")
    serial_num = metadata.get("serial_num", "Unknown")
    lines.append(f"# {device_type} Register Map")
    lines.append(f"## Serial Number: {serial_num}")
    lines.append("")

    # Metadata
    lines.append("## Metadata")
    lines.append("")
    lines.append(f"- **Timestamp**: {metadata.get('timestamp', 'N/A')}")
    lines.append(f"- **pylxpweb Version**: {metadata.get('pylxpweb_version', 'N/A')}")
    lines.append(f"- **Base URL**: {metadata.get('base_url', 'N/A')}")
    lines.append(f"- **Device Type**: {device_type}")
    lines.append("")

    # Statistics
    lines.append("### Statistics")
    lines.append("")
    lines.append(f"- **Total Register Blocks**: {statistics.get('total_blocks', 'N/A')}")
    lines.append(f"- **Total Parameters**: {statistics.get('total_parameters', 'N/A')}")
    lines.append(
        f"- **Blocks with Leading Empty**: {statistics.get('blocks_with_leading_empty', 'N/A')}"
    )
    lines.append("")

    # Register table
    lines.append("## Register Map")
    lines.append("")
    lines.append("| Register | Start | Length | Parameters | Sample Values |")
    lines.append("|----------|-------|--------|------------|---------------|")

    for block in register_blocks:
        original_start = block["start_register"]
        original_size = block["block_size"]
        params = block["parameter_keys"]
        samples = block["sample_values"]

        boundary = block.get("boundary_validation", {})
        actual_start = boundary.get("actual_start", original_start)
        actual_size = boundary.get("actual_size", original_size)
        leading_empty = boundary.get("leading_empty_registers", 0)

        # Add row for leading empty registers
        if leading_empty > 0:
            empty_start = original_start
            if leading_empty == 1:
                empty_display = str(empty_start)
            else:
                empty_end = empty_start + leading_empty - 1
                empty_display = f"{empty_start}-{empty_end}"
            lines.append(f"| {empty_display} | {empty_start} | {leading_empty} | `<EMPTY>` | - |")

        # Format register display
        if actual_size == 1:
            reg_display = str(actual_start)
        else:
            end_reg = actual_start + actual_size - 1
            reg_display = f"{actual_start}-{end_reg}"

        if len(params) == 0:
            lines.append(f"| {reg_display} | {actual_start} | {actual_size} | `<EMPTY>` | - |")
        elif len(params) == 1:
            param = params[0]
            value = format_sample_value(samples.get(param, "N/A"))
            lines.append(
                f"| {reg_display} | {actual_start} | {actual_size} | `{param}` | {value} |"
            )
        else:
            param_list = "<br>".join([f"`{p}`" for p in params])
            value_list = "<br>".join([format_sample_value(samples.get(p, "N/A")) for p in params])
            lines.append(
                f"| {reg_display} | {actual_start} | {actual_size} | {param_list} | {value_list} |"
            )

    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append(f"*Generated by pylxpweb v{__version__}*")

    return "\n".join(lines)


def get_default_ranges(device_type: str) -> list[tuple[int, int]]:
    """Get default register ranges based on device type."""
    device_lower = device_type.lower()

    if "gridboss" in device_lower or "grid boss" in device_lower or "mid" in device_lower:
        # GridBOSS/MID devices have extended register ranges
        return [(0, 381), (2032, 127)]
    else:
        # Standard inverters (18KPV, etc.)
        return [(0, 127), (127, 127), (240, 127)]


async def discover_all_devices(
    client: LuxpowerClient,
) -> list[dict[str, Any]]:
    """Discover all plants and devices in the account."""
    devices: list[dict[str, Any]] = []

    plants = await client.api.plants.get_plants()

    for plant in plants.rows:
        plant_devices = await client.api.devices.get_devices(plant.plantId)
        for device in plant_devices.rows:
            devices.append(
                {
                    "serial_num": device.serialNum,
                    "device_type": device.deviceTypeText,
                    "plant_id": plant.plantId,
                    "plant_name": plant.name,
                    "status": device.statusText,
                }
            )

    return devices


async def collect_single_device(
    client: LuxpowerClient,
    serial_num: str,
    device_type: str,
    include_api: bool = True,
) -> tuple[dict[str, Any], dict[str, Any] | None] | None:
    """Collect data from a single device.

    Returns:
        The register data and the API responses, both unmasked, or None
    """
    # Get register ranges for this device type
    ranges = get_default_ranges(device_type)
    merged_ranges = merge_ranges(ranges)

    print(f"    Register ranges: {len(merged_ranges)}")
    for start, length in merged_ranges:
        print(f"      - {start} to {start + length - 1}")

    # Map all register ranges
    all_blocks: list[dict[str, Any]] = []
    for range_idx, (start, length) in enumerate(merged_ranges, 1):
        print(f"    Scanning range {range_idx}/{len(merged_ranges)}...")
        try:
            blocks = await map_register_range(
                client, serial_num, start, length, validate_boundaries=True, indent="      "
            )
            all_blocks.extend(blocks)
        except Exception as e:
            print(f"      Error scanning range: {e}")
            continue

    if not all_blocks:
        print("    No data collected - device may be offline")
        return None

    # Calculate statistics
    all_params: set[str] = set()
    for block in all_blocks:
        all_params.update(block["parameter_keys"])

    blocks_with_leading_empty = [
        b for b in all_blocks if b["boundary_validation"]["leading_empty_registers"] > 0
    ]

    # Build output structure
    output = {
        "metadata": {
            "timestamp": datetime.now().astimezone().isoformat(),
            "pylxpweb_version": __version__,
            "base_url": client.base_url,
            "serial_num": serial_num,
            "device_type": device_type,
            "merged_ranges": [
                {"start": start, "length": length, "end": start + length - 1}
                for start, length in merged_ranges
            ],
        },
        "statistics": {
            "total_blocks": len(all_blocks),
            "total_parameters": len(all_params),
            "blocks_with_leading_empty": len(blocks_with_leading_empty),
        },
        "register_blocks": all_blocks,
        "all_parameter_names": sorted(all_params),
    }

    # Collect cloud API responses
    api_output: dict[str, Any] | None = None
    if include_api:
        print("    Collecting cloud API responses...")
        try:
            api_data = await collect_api_responses(client, serial_num)
            api_output = {
                "metadata": {
                    "timestamp": datetime.now().astimezone().isoformat(),
                    "serial_num": serial_num,
                    "device_type": device_type,
                    "pylxpweb_version": __version__,
                },
                **api_data,
            }
        except Exception as e:
            print(f"    Warning: Failed to collect API responses: {e}")

    return output, api_output


def write_device_files(
    output: dict[str, Any], api_output: dict[str, Any] | None, output_dir: Path
) -> tuple[Path, ...]:
    """Write the files of one device, named after the serial in the metadata."""
    metadata = output["metadata"]
    device_type_clean = metadata["device_type"].replace(" ", "").replace("-", "")
    # Windows doesn't allow "*" in a file name
    base_name = f"{device_type_clean}_{metadata['serial_num']}".replace("*", "x")

    json_path = output_dir / f"{base_name}.json"
    md_path = output_dir / f"{base_name}.md"
    print(f"  Writing {json_path.name}...")
    json_path.write_text(json.dumps(output, indent=2, default=str), encoding="utf-8")
    print(f"  Writing {md_path.name}...")
    md_path.write_text(create_markdown_report(output), encoding="utf-8")
    if api_output is None:
        return json_path, md_path

    api_path = output_dir / f"{base_name}_api_responses.json"
    print(f"  Writing {api_path.name}...")
    api_path.write_text(json.dumps(api_output, indent=2, default=str), encoding="utf-8")
    return json_path, md_path, api_path


def write_all_files(
    collected: list[tuple[dict[str, Any], dict[str, Any] | None]],
    output_dir: Path,
    serial_map: dict[str, str] | None = None,
    plant_names: Collection[str] = (),
) -> list[tuple[Path, ...]]:
    """Write the files of all devices, sanitized if there is a ``serial_map``.

    All serials are collected before the first file is written, because one file
    can name a serial that only another one shows to be a serial.
    """
    if serial_map is not None:
        for output, api_output in collected:
            collect_serials([output, api_output], serial_map)
        collected = [
            (
                sanitize_output(output, serial_map, plant_names),
                api_output and sanitize_output(api_output, serial_map, plant_names),
            )
            for output, api_output in collected
        ]
    return [write_device_files(output, api, output_dir) for output, api in collected]


def create_zip_archive(
    created_files: list[tuple[Path, ...]],
    output_dir: Path,
    sanitize: bool = False,
) -> Path:
    """Create a zip archive of all generated files.

    Args:
        created_files: List of file path tuples (json, md, and optionally api_responses)
        output_dir: Directory where zip should be created
        sanitize: Whether files were sanitized (affects filename)

    Returns:
        Path to the created zip file
    """
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    suffix = "_sanitized" if sanitize else ""
    zip_name = f"pylxpweb_device_data_{timestamp}{suffix}.zip"
    zip_path = output_dir / zip_name

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for file_paths in created_files:
            for file_path in file_paths:
                zf.write(file_path, file_path.name)

    return zip_path


def generate_issue_url(
    devices: list[dict[str, Any]],
    zip_filename: str,
    sanitized: bool = False,
) -> str:
    """Generate a pre-filled GitHub issue URL.

    Args:
        devices: List of device info dicts with device_type, serial_num, status
        zip_filename: Name of the zip file to attach
        sanitized: Whether data was sanitized

    Returns:
        URL string with pre-filled title and body
    """
    # Build title from device types
    device_types = sorted({d["device_type"] for d in devices})
    if len(device_types) == 1:
        title = f"Add support for {device_types[0]}"
    else:
        title = f"Add support for {', '.join(device_types)}"

    # Build body with device info
    body_lines = [
        "## Device Information",
        "",
        "| Device Type | Serial | Status |",
        "|-------------|--------|--------|",
    ]

    for device in devices:
        dtype = device["device_type"]
        serial = device.get("display_serial", device["serial_num"])
        status = device["status"]
        body_lines.append(f"| {dtype} | {serial} | {status} |")

    body_lines.extend(
        [
            "",
            "## Features Needed",
            "",
            "<!-- Please describe what features you need supported -->",
            "- [ ] Battery monitoring and control",
            "- [ ] Grid export/import limits",
            "- [ ] Time-of-use scheduling",
            "- [ ] Other: ",
            "",
            "## Inverter Details",
            "",
            "- **Firmware Version**: <!-- Check your inverter's display or web portal -->",
            "- **Inverter Type**: <!-- Hybrid / Grid-tie / Off-grid -->",
            "- **Battery Type**: <!-- LiFePO4 / Lead-acid / None -->",
            "",
            "## Attached Data",
            "",
            f"Please attach the zip file: `{zip_filename}`",
            "",
            "---",
            f"*Collected with pylxpweb v{__version__}*",
        ]
    )

    if sanitized:
        body_lines.insert(0, "> Note: Serial numbers have been sanitized for privacy.\n")

    body = "\n".join(body_lines)

    # Build URL with query parameters
    params = {
        "title": title,
        "body": body,
        "labels": "new-device",
    }

    return f"{GITHUB_ISSUES_URL}?{urlencode(params, quote_via=quote)}"


def print_upload_instructions(
    devices: list[dict[str, Any]],
    created_files: list[tuple[Path, ...]],
    zip_path: Path | None = None,
    sanitized: bool = False,
) -> None:
    """Print instructions for uploading the data."""
    print("\n" + "=" * 70)
    print("  UPLOAD INSTRUCTIONS")
    print("=" * 70)
    print()

    # Generate pre-filled issue URL
    if zip_path:
        issue_url = generate_issue_url(devices, zip_path.name, sanitized)
        print("CLICK THIS LINK to create a pre-filled GitHub issue:")
        print()
        print(f"  {issue_url}")
        print()
        print("-" * 70)
        print()
        print("After the page opens:")
        print()
        print("1. Review the pre-filled information (edit if needed)")
        print()
        print("2. ATTACH this zip file by dragging it into the description:")
        print(f"   >>> {zip_path.name} <<<")
        print()
        print("3. Click 'Submit new issue'")
    else:
        print("Create a new GitHub issue at:")
        print(f"   {GITHUB_ISSUES_URL}")
        print()
        print("Attach these files:")
        for file_paths in created_files:
            for file_path in file_paths:
                print(f"   - {file_path.name}")

    print()
    print("-" * 70)
    if sanitized:
        print("NOTE: Serial numbers, plant names and locations have been SANITIZED.")
        print("      Please still look through the files before you share them publicly.")
    else:
        print("NOTE: Serial numbers are NOT sanitized. Re-run with --sanitize if needed.")
    print()
    print("Questions? Start a discussion at:")
    print(f"   {GITHUB_DISCUSSIONS_URL}")
    print("=" * 70)


async def main_async(args: argparse.Namespace) -> int:
    """Async main entry point."""
    username = args.username
    password = args.password
    base_url = args.base_url or "https://monitor.eg4electronics.com"
    sanitize = args.sanitize
    include_api = not args.no_api

    # Create output directory
    output_dir = Path(args.output_dir) if args.output_dir else Path.cwd()
    output_dir.mkdir(parents=True, exist_ok=True)

    print()
    print("=" * 70)
    print("  pylxpweb Device Data Collection Tool")
    print(f"  Version: {__version__}")
    print("=" * 70)
    print()
    print(f"Base URL: {base_url}")
    print(f"Output Directory: {output_dir.absolute()}")
    if sanitize:
        print("Sanitization: ENABLED (serial numbers, plant names and locations will be masked)")
    if not include_api:
        print("API Collection: DISABLED (--no-api)")
    print()

    try:
        async with LuxpowerClient(username, password, base_url=base_url) as client:
            # Discover all devices
            print("Discovering devices in your account...")
            devices = await discover_all_devices(client)

            if not devices:
                print("\nNo devices found in your account.")
                print("Please check your credentials and try again.")
                return 1

            # Build serial map for sanitization (all serials discovered)
            serial_map: dict[str, str] = {}
            if sanitize:
                for device in devices:
                    add_serial(device["serial_num"], serial_map)

            # Add display_serial to each device for use in issue URL
            for device in devices:
                serial = device["serial_num"]
                device["display_serial"] = serial_map[serial.upper()] if sanitize else serial

            print(f"\nFound {len(devices)} device(s):")
            for i, device in enumerate(devices, 1):
                dtype = device["device_type"]
                display_serial = device["display_serial"]
                status = device["status"]
                print(f"  {i}. {dtype} ({display_serial}) - {status}")
            print()

            # Collect data from each device
            collected: list[tuple[dict[str, Any], dict[str, Any] | None]] = []
            interrupted = False
            try:
                for i, device in enumerate(devices, 1):
                    print(f"\n[{i}/{len(devices)}] Processing: {device['device_type']}")
                    print(f"  Serial: {device['display_serial']}")
                    print(f"  Status: {device['status']}")

                    result = await collect_single_device(
                        client,
                        device["serial_num"],
                        device["device_type"],
                        include_api=include_api,
                    )

                    if result:
                        collected.append(result)
                        print("  Done!")
            except asyncio.CancelledError:
                # Ctrl+C: asyncio.run() cancels this task once
                interrupted = True
                print("\nInterrupted.")
                if not collected:
                    print("No device was finished, so there is nothing to save.")
                    return _EXIT_INTERRUPTED
                print(f"Saving the {len(collected)} finished device(s) of {len(devices)}.")

            if not collected:
                print("\nNo data was collected. All devices may be offline.")
                return 1

            print("\nWriting files...")
            created_files = write_all_files(
                collected,
                output_dir,
                serial_map if sanitize else None,
                {device["plant_name"] for device in devices},
            )

            # Create zip archive
            print("\nCreating zip archive...")
            zip_path = create_zip_archive(created_files, output_dir, sanitize)
            print(f"  Created: {zip_path.name}")

            # Print summary
            print()
            print("=" * 70)
            print("  Collection Interrupted" if interrupted else "  Collection Complete!")
            print("=" * 70)
            print()
            print(f"Files created in: {output_dir.absolute()}")
            print()
            print("  ZIP FILE (attach this):")
            print(f"    >>> {zip_path.name} <<<")
            print()
            print("  Individual files (included in zip):")
            for file_paths in created_files:
                for file_path in file_paths:
                    print(f"    - {file_path.name}")

            # Print upload instructions with pre-filled issue link
            print_upload_instructions(devices, created_files, zip_path, sanitize)

            return _EXIT_INTERRUPTED if interrupted else 0

    except Exception as e:
        print(f"\nError: {e}")
        import traceback

        traceback.print_exc()
        return 1


def main() -> None:
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description="Automatically collect device data from all inverters in your account",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Standard usage (EG4 users)
  pylxpweb-collect -u your@email.com -p YourPassword

  # EU Luxpower portal users
  pylxpweb-collect -u your@email.com -p YourPassword -b https://eu.luxpowertek.com

  # US Luxpower portal users
  pylxpweb-collect -u your@email.com -p YourPassword -b https://us.luxpowertek.com

  # Save files to a specific folder
  pylxpweb-collect -u your@email.com -p YourPassword -o ./my_inverter_data

Regional API Endpoints:
  - EG4 (US):      https://monitor.eg4electronics.com (default)
  - Luxpower (US): https://us.luxpowertek.com
  - Luxpower (EU): https://eu.luxpowertek.com

The tool will automatically:
  1. Discover all plants and devices in your account
  2. Read all register values from each device
  3. Generate JSON and Markdown reports for each device

For detailed instructions: https://github.com/joyfulhouse/pylxpweb/blob/main/docs/COLLECT_DEVICE_DATA.md
        """,
    )

    parser.add_argument(
        "--username",
        "-u",
        required=True,
        help="Your EG4/Luxpower web portal username (email)",
    )
    parser.add_argument(
        "--password",
        "-p",
        required=True,
        help="Your EG4/Luxpower web portal password",
    )
    parser.add_argument(
        "--base-url",
        "-b",
        help="API base URL (default: https://monitor.eg4electronics.com)",
    )
    parser.add_argument(
        "--output-dir",
        "-o",
        help="Output directory for generated files (default: current directory)",
    )
    parser.add_argument(
        "--sanitize",
        "-S",
        action="store_true",
        help="Sanitize sensitive data (serial numbers, plant names, locations) in output files",
    )
    parser.add_argument(
        "--no-api",
        action="store_true",
        help="Skip cloud API response collection (battery, runtime, energy)",
    )

    args = parser.parse_args()
    sys.exit(asyncio.run(main_async(args)))


if __name__ == "__main__":
    main()
