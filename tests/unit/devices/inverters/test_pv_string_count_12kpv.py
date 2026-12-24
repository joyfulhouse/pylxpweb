"""The 12kPV has two MPPTs, the 18kPV with the same type code has three."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from pylxpweb.constants import DEVICE_TYPE_CODE_PV_SERIES
from pylxpweb.devices.inverters.base import BaseInverter
from pylxpweb.devices.inverters.generic import GenericInverter

# HOLD_MODEL words (H0, H1) from the portal dumps in docs/inverters
WORDS = {"12KPV": (0x8640, 0x0009), "18KPV": (0x86C0, 0x0009)}


def make_transport(words: tuple[int, int] | None) -> MagicMock:
    async def read_parameters(start: int, count: int) -> dict[int, int]:
        if start == 19:
            return {19: DEVICE_TYPE_CODE_PV_SERIES}
        if words is None:
            raise TimeoutError
        return {0: words[0], 1: words[1]}

    transport = MagicMock()
    transport.serial = "1234567890"
    transport.is_connected = True
    transport.pv_string_count = 3
    transport.read_parameters = AsyncMock(side_effect=read_parameters)
    return transport


def cloud_parameters(rating: int) -> dict[str, Any]:
    return {
        "HOLD_DEVICE_TYPE_CODE": str(DEVICE_TYPE_CODE_PV_SERIES),
        "HOLD_MODEL": "0x98640" if rating == 2 else "0x986C0",
        "HOLD_MODEL_powerRating": rating,
    }


@pytest.mark.parametrize(("model", "count"), [("12KPV", 2), ("18KPV", 3)])
async def test_local_inverter(model: str, count: int) -> None:
    transport = make_transport(WORDS[model])

    inverter = await BaseInverter.from_modbus_transport(transport)

    assert inverter.model == model
    assert inverter.pv_string_count == count
    assert transport.pv_string_count == count


async def test_unread_rating_keeps_three() -> None:
    """Without HOLD_MODEL it may be an 18kPV, whose PV3 must not disappear."""
    inverter = await BaseInverter.from_modbus_transport(make_transport(None))

    assert inverter.pv_string_count == 3


@pytest.mark.parametrize(("rating", "count"), [(2, 2), (6, 3)])
async def test_cloud_inverter(rating: int, count: int) -> None:
    inverter = GenericInverter(MagicMock(), "1234567890", "PV")
    inverter.parameters = cloud_parameters(rating)

    features = await inverter.detect_features()

    assert features.pv_string_count == count


async def test_detecting_again_without_the_rating_keeps_two() -> None:
    """Parameters read locally have no HOLD_MODEL."""
    transport = make_transport(WORDS["12KPV"])
    inverter = await BaseInverter.from_modbus_transport(transport)
    inverter.parameters = {"HOLD_DEVICE_TYPE_CODE": DEVICE_TYPE_CODE_PV_SERIES}

    features = await inverter.detect_features(force=True)

    assert features.pv_string_count == 2
    assert transport.pv_string_count == 2
