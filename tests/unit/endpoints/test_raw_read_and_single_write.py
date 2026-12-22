"""Raw register words from a portal read, and portal writes that are not replayed."""

from __future__ import annotations

import base64
from collections.abc import Callable
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

import aiohttp
import pytest

from pylxpweb.client import LuxpowerClient
from pylxpweb.exceptions import LuxpowerAPIError, LuxpowerConnectionError
from pylxpweb.models import ParameterReadResponse

SERIAL = "1234567890"


def _reply(payload: dict[str, Any], *, status: int = 200) -> AsyncMock:
    response = Mock(status=status, json=AsyncMock(return_value=payload))
    if status == 401:
        response.raise_for_status = Mock(
            side_effect=aiohttp.ClientResponseError(Mock(), (), status=401, message="Unauthorized")
        )
    context = AsyncMock()
    context.__aenter__.return_value = response
    context.__aexit__.return_value = None
    return context


def _read_payload(frame: bytes, count: int = 1) -> dict[str, Any]:
    return {
        "success": True,
        "inverterSn": SERIAL,
        "deviceType": 6,
        "startRegister": 20,
        "pointNumber": count,
        "valueFrame": base64.b64encode(frame).decode(),
        "HOLD_PV_INPUT_MODE": "0",
    }


@pytest.fixture
def client() -> LuxpowerClient:
    client = LuxpowerClient(username="user", password="pass", session=Mock(closed=False))
    client._ensure_authenticated = AsyncMock()  # type: ignore[method-assign]
    return client


def _serve(client: LuxpowerClient, reply: Callable[[], AsyncMock]) -> Mock:
    request = Mock(side_effect=lambda *a, **kw: reply())
    client._session.request = request  # type: ignore[union-attr]
    return request


def test_raw_words_are_little_endian_and_keep_what_the_portal_hides() -> None:
    response = ParameterReadResponse.model_validate(_read_payload(b"\x00\x02\x34\x12", 2))
    assert response.raw_registers == {20: 0x0200, 21: 0x1234}
    assert response.parameters["HOLD_PV_INPUT_MODE"] == "0"


@pytest.mark.parametrize("frame", ["", "AA==", "AAAAAA==", "not base64!"])
def test_raw_words_reject_a_frame_that_does_not_fit(frame: str) -> None:
    payload = _read_payload(b"") | {"valueFrame": frame}
    with pytest.raises(ValueError):
        _ = ParameterReadResponse.model_validate(payload).raw_registers


async def test_uncached_read_asks_the_portal_and_refreshes_the_cache(
    client: LuxpowerClient,
) -> None:
    frames = iter([b"\x04\x00", b"\x00\x02"])
    request = _serve(client, lambda: _reply(_read_payload(next(frames))))
    read = client.api.control.read_parameters

    assert (await read(SERIAL, 20, 1)).raw_registers == {20: 4}
    assert (await read(SERIAL, 20, 1)).raw_registers == {20: 4}
    assert request.call_count == 1
    assert (await read(SERIAL, 20, 1, use_cache=False)).raw_registers == {20: 0x0200}
    assert (await read(SERIAL, 20, 1)).raw_registers == {20: 0x0200}
    assert request.call_count == 2


@pytest.mark.parametrize(("retry", "requests"), [(True, 4), (False, 1)])
async def test_transient_error_replays_a_write_only_when_allowed(
    client: LuxpowerClient, retry: bool, requests: int
) -> None:
    request = _serve(client, lambda: _reply({"success": False, "msg": "DATAFRAME_TIMEOUT"}))
    with (
        patch("pylxpweb.client.asyncio.sleep", AsyncMock()),
        pytest.raises(LuxpowerAPIError, match="DATAFRAME_TIMEOUT"),
    ):
        await client.api.control.write_parameter(
            SERIAL, "HOLD_PV_INPUT_MODE", "4", retry_transient=retry
        )
    assert request.call_count == requests


async def test_expired_session_is_renewed_without_reenabling_replays(
    client: LuxpowerClient,
) -> None:
    replies = iter(
        [
            _reply({}, status=401),
            _reply({"success": False, "msg": "DATAFRAME_TIMEOUT"}),
            _reply({"success": True}),
        ]
    )
    request = _serve(client, lambda: next(replies))
    with (
        patch.object(client, "_renew_authentication", AsyncMock()),
        patch("pylxpweb.client.asyncio.sleep", AsyncMock()),
        pytest.raises(LuxpowerConnectionError, match="DATAFRAME_TIMEOUT"),
    ):
        await client.api.control.write_parameter(
            SERIAL, "HOLD_PV_INPUT_MODE", "4", retry_transient=False
        )
    assert request.call_count == 2
