"""Raw register words from a portal read, and portal writes sent exactly once."""

from __future__ import annotations

import base64
from collections.abc import AsyncIterator, Callable
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from pylxpweb.client import LuxpowerClient
from pylxpweb.exceptions import LuxpowerAPIError, LuxpowerConnectionError
from pylxpweb.models import ParameterReadResponse

SERIAL = "1234567890"


def _reply(payload: dict[str, Any]) -> AsyncMock:
    context = AsyncMock()
    context.__aenter__.return_value = Mock(status=200, json=AsyncMock(return_value=payload))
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


async def test_uncached_read_always_asks_the_portal(client: LuxpowerClient) -> None:
    frames = iter([b"\x04\x00", b"\x00\x02", b"\x01\x00"])
    request = _serve(client, lambda: _reply(_read_payload(next(frames))))
    read = client.api.control.read_parameters

    assert (await read(SERIAL, 20, 1)).raw_registers == {20: 4}
    assert (await read(SERIAL, 20, 1)).raw_registers == {20: 4}
    assert request.call_count == 1
    assert (await read(SERIAL, 20, 1, use_cache=False)).raw_registers == {20: 0x0200}
    # The older cached response is gone too: it is known to be out of date.
    assert (await read(SERIAL, 20, 1)).raw_registers == {20: 1}
    assert request.call_count == 3


async def test_uncached_read_ignores_a_response_cached_while_it_retries(
    client: LuxpowerClient,
) -> None:
    """A concurrent cached read may finish between this read's two attempts."""
    replies = iter(
        [
            _reply({"success": False, "msg": "DEVICE_BUSY"}),
            _reply(_read_payload(b"\x04\x00")),
            _reply(_read_payload(b"\x00\x02")),
        ]
    )
    request = _serve(client, lambda: next(replies))
    read = client.api.control.read_parameters

    interrupted = False

    async def concurrent_read(*_: object) -> None:
        nonlocal interrupted
        if request.call_count == 1 and not interrupted:
            interrupted = True
            assert (await read(SERIAL, 20, 1)).raw_registers == {20: 4}

    with patch("pylxpweb.client.asyncio.sleep", side_effect=concurrent_read):
        response = await read(SERIAL, 20, 1, use_cache=False)
    assert interrupted
    assert response.raw_registers == {20: 0x0200}


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("inverterSn", "0987654321"),
        ("startRegister", 21),
        ("startRegister", "20"),
        ("pointNumber", 2),
        ("pointNumber", True),
        ("success", "true"),
        ("success", 1),
    ],
)
async def test_uncached_read_rejects_a_reply_to_another_request(
    client: LuxpowerClient, field: str, value: object
) -> None:
    _serve(client, lambda: _reply(_read_payload(b"\x04\x00") | {field: value}))
    with pytest.raises(LuxpowerAPIError, match=f"does not match the request: {field}") as caught:
        await client.api.control.read_parameters(SERIAL, 20, 1, use_cache=False)
    assert "0987654321" not in str(caught.value)


@pytest.mark.parametrize("payload", [[], None, 123, "x"])
async def test_uncached_read_rejects_a_reply_that_is_not_an_object(
    client: LuxpowerClient, payload: Any
) -> None:
    _serve(client, lambda: _reply(payload))
    with pytest.raises(LuxpowerAPIError, match="not a JSON object"):
        await client.api.control.read_parameters(SERIAL, 20, 1, use_cache=False)


@pytest.mark.parametrize(("start", "count"), [(20, 0), (-1, 1), (0xFFFF, 2)])
def test_raw_registers_rejects_an_impossible_range(start: int, count: int) -> None:
    payload = _read_payload(b"\x00\x00" * count) | {"startRegister": start, "pointNumber": count}
    with pytest.raises(ValueError, match="Not a register range"):
        _ = ParameterReadResponse.model_validate(payload).raw_registers


async def test_transient_error_repeats_a_write_by_default(client: LuxpowerClient) -> None:
    request = _serve(client, lambda: _reply({"success": False, "msg": "DEVICE_BUSY"}))
    with (
        patch("pylxpweb.client.asyncio.sleep", AsyncMock()),
        pytest.raises(LuxpowerAPIError, match="DEVICE_BUSY"),
    ):
        await client.api.control.write_parameter(SERIAL, "HOLD_PV_INPUT_MODE", "4")
    assert request.call_count == 4


class TestSingleAttemptWriteOnTheWire:
    """Against a real HTTP server, so redirects and aiohttp's own behaviour count."""

    @pytest.fixture
    async def portal(self) -> AsyncIterator[tuple[LuxpowerClient, list[str], dict[str, Any]]]:
        seen: list[str] = []
        behaviour: dict[str, Any] = {}

        async def handle(request: web.Request) -> web.StreamResponse:
            seen.append(request.path)
            return await behaviour["reply"](request)

        app = web.Application()
        app.router.add_route("*", "/{path:.*}", handle)
        server = TestServer(app)
        await server.start_server()
        client = LuxpowerClient(username="user", password="pass", base_url=str(server.make_url("")))
        client._ensure_authenticated = AsyncMock()  # type: ignore[method-assign]
        try:
            yield client, seen, behaviour
        finally:
            await client.close()
            await server.close()

    @pytest.mark.parametrize(
        "reply",
        [
            lambda _: web.json_response({"success": False, "msg": "DEVICE_BUSY"}),
            lambda _: web.Response(text="<html>login</html>", content_type="text/html"),
            lambda _: web.Response(status=401),
            lambda _: web.Response(status=502),
            lambda _: web.Response(status=307, headers={"Location": "/elsewhere"}),
            lambda _: web.Response(status=308, headers={"Location": "/elsewhere"}),
            lambda _: web.Response(status=302, headers={"Location": "/login"}),
            lambda _: web.json_response([]),
            lambda _: web.json_response({}),
            lambda _: web.json_response({"success": "true"}),
        ],
        ids=["busy", "html", "401", "502", "307", "308", "302", "list", "empty", "text"],
    )
    async def test_any_failure_is_raised_after_one_request(self, portal: Any, reply: Any) -> None:
        client, seen, behaviour = portal
        behaviour["reply"] = AsyncMock(side_effect=reply)
        with pytest.raises(LuxpowerAPIError):
            await client.api.control.write_parameter(
                SERIAL, "HOLD_PV_INPUT_MODE", "4", single_attempt=True
            )
        assert seen == ["/WManage/web/maintain/remoteSet/write"]

    async def test_session_middleware_cannot_repeat_the_write(self, portal: Any) -> None:
        client, seen, behaviour = portal
        challenge = 'Digest realm="demo", nonce="1234567890", qop="auth", algorithm=SHA-256'
        behaviour["reply"] = AsyncMock(
            side_effect=lambda _: (
                web.Response(status=401, headers={"WWW-Authenticate": challenge})
                if len(seen) == 1
                else web.json_response({"success": True})
            )
        )
        digest = aiohttp.DigestAuthMiddleware(login="user", password="pass")
        async with aiohttp.ClientSession(middlewares=(digest,)) as session:
            injected = LuxpowerClient(
                username="user", password="pass", base_url=client.base_url, session=session
            )
            injected._ensure_authenticated = AsyncMock()  # type: ignore[method-assign]
            with pytest.raises(LuxpowerAPIError):
                await injected.api.control.write_parameter(
                    SERIAL, "HOLD_PV_INPUT_MODE", "4", single_attempt=True
                )
        assert len(seen) == 1

    async def test_dropped_connection_is_raised_after_one_request(self, portal: Any) -> None:
        client, seen, behaviour = portal

        async def drop(request: web.Request) -> web.StreamResponse:
            assert request.transport is not None
            request.transport.close()
            return web.Response()

        behaviour["reply"] = drop
        with pytest.raises(LuxpowerConnectionError):
            await client.api.control.write_parameter(
                SERIAL, "HOLD_PV_INPUT_MODE", "4", single_attempt=True
            )
        assert len(seen) == 1

    async def test_success(self, portal: Any) -> None:
        client, seen, behaviour = portal
        behaviour["reply"] = AsyncMock(side_effect=lambda _: web.json_response({"success": True}))
        result = await client.api.control.write_parameter(
            SERIAL, "HOLD_PV_INPUT_MODE", "4", single_attempt=True
        )
        assert result.success
        assert len(seen) == 1
