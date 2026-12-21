"""Regression tests for requests racing a closed HTTP session (joyfulhouse/pylxpweb#442).

During a Home Assistant config-entry reload the integration closes the client
while a refresh request is still in flight. aiohttp's ``ClientSession.close()``
sets ``_connector = None``; the in-flight request then resumes after
``connector.connect()`` and dereferences ``self._connector._timeout_ceil_threshold``
on ``None``. The client used to report that ``AttributeError`` as
"API request error #1", arm the backoff and raise a generic ``LuxpowerAPIError``.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from pylxpweb import LuxpowerClient, LuxpowerConnectionError, LuxpowerSessionClosedError


def _client(session: aiohttp.ClientSession | None = None) -> LuxpowerClient:
    client = LuxpowerClient(
        username="test_user",
        password="test_pass",
        base_url="http://pylxpweb.invalid",
        session=session,
    )
    # Pretend we are authenticated so no login round trip is attempted.
    client._session_id = "test_session"
    return client


class TestRequestRacingSessionClose:
    """A request in flight while ``close()`` runs on the owned session."""

    @pytest.mark.asyncio
    async def test_close_during_connect_raises_typed_error_without_backoff(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        client = _client()
        session = await client._get_session()
        assert client._owns_session

        connect_started = asyncio.Event()
        release_connect = asyncio.Event()

        async def slow_connect(*_args: Any, **_kwargs: Any) -> Mock:
            connect_started.set()
            await release_connect.wait()
            conn = Mock()
            conn.protocol = Mock()
            return conn

        assert session.connector is not None
        with patch.object(session.connector, "connect", side_effect=slow_connect):
            request = asyncio.create_task(client._request("POST", "/WManage/api/test"))
            await connect_started.wait()
            # Integration unload: close the client while the request is in flight.
            await client.close()
            assert session.closed
            release_connect.set()

            with (
                caplog.at_level(logging.DEBUG, logger="pylxpweb.client"),
                pytest.raises(LuxpowerSessionClosedError) as exc_info,
            ):
                await request

        # Typed and backward compatible with existing connection-error handlers.
        assert isinstance(exc_info.value, LuxpowerConnectionError)
        # Not treated as a transient API error: no backoff armed, no error count.
        assert client._consecutive_errors == 0
        assert client._current_backoff_delay == 0.0
        assert "API request error" not in caplog.text
        assert "_timeout_ceil_threshold" not in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_owned_session_closed_before_request_is_recreated(self) -> None:
        """An owned session that is already closed is transparently replaced."""
        client = _client()
        old_session = await client._get_session()
        await client.close()
        assert old_session.closed

        new_session = await client._get_session()
        try:
            assert new_session is not old_session
            assert not new_session.closed
        finally:
            await client.close()


class TestInjectedClosedSession:
    """An injected (caller-owned) session that the caller already closed."""

    @pytest.mark.asyncio
    async def test_request_on_closed_injected_session_raises_typed_error(self) -> None:
        session = aiohttp.ClientSession()
        await session.close()
        client = _client(session)

        with pytest.raises(LuxpowerSessionClosedError):
            await client._request("POST", "/WManage/api/test")

        assert client._consecutive_errors == 0
        assert client._current_backoff_delay == 0.0
        # The client must not silently swap out a session it does not own.
        assert client._session is session
        assert not client._owns_session

    @pytest.mark.asyncio
    async def test_login_does_not_retry_on_closed_session(self) -> None:
        """Login's connection-retry loop must not sleep/retry a closed session."""
        session = aiohttp.ClientSession()
        await session.close()
        client = _client(session)

        with (
            patch("pylxpweb.client.asyncio.sleep") as sleep,
            pytest.raises(LuxpowerSessionClosedError),
        ):
            await client.login()
        sleep.assert_not_called()


# ---------------------------------------------------------------------------
# Review round 1: closure noticed on the response, backoff and login paths
# ---------------------------------------------------------------------------

_LOGIN_SAMPLE = Path(__file__).parent.parent / "samples" / "login.json"


def _closing_trace(*, on: str, skip_path: str | None = None) -> aiohttp.TraceConfig:
    """Trace config that closes the session from inside a request hook."""
    trace = aiohttp.TraceConfig()

    async def close_session(session: aiohttp.ClientSession, _ctx: Any, params: Any) -> None:
        if skip_path is None or params.url.path != skip_path:
            await session.close()

    getattr(trace, on).append(close_session)
    return trace


def _app(handler: Callable[[web.Request], Awaitable[web.StreamResponse]]) -> web.Application:
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", handler)
    return app


_RESPONSES: dict[str, Callable[[], web.StreamResponse]] = {
    "401": lambda: web.Response(status=401),
    "html_login_page": lambda: web.Response(text="<html>login</html>", content_type="text/html"),
    "transient_busy": lambda: web.json_response({"success": False, "msg": "DEVICE_BUSY"}),
    "api_blocked": lambda: web.json_response({"success": False, "msg": "apiBlocked"}),
    "success": lambda: web.json_response({"success": True, "data": 1}),
    "503": lambda: web.Response(status=503),
}


class TestResponseRacingSessionClose:
    """A genuine response arrives, but the session was closed meanwhile."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("kind", sorted(_RESPONSES))
    async def test_no_retry_reauth_or_backoff_once_closed(self, kind: str) -> None:
        async def handler(_request: web.Request) -> web.StreamResponse:
            return _RESPONSES[kind]()

        async with TestServer(_app(handler)) as server:
            session = aiohttp.ClientSession(trace_configs=[_closing_trace(on="on_request_end")])
            client = _client(session)
            client.base_url = str(server.make_url("")).rstrip("/")
            with (
                patch("pylxpweb.client.asyncio.sleep") as sleep,
                patch.object(client, "_renew_authentication") as renew,
                pytest.raises(LuxpowerSessionClosedError),
            ):
                await client._request("POST", "/WManage/api/test")

        assert session.closed
        sleep.assert_not_called()
        renew.assert_not_called()
        assert client._consecutive_errors == 0
        assert client._current_backoff_delay == 0.0


class TestBackoffWithClosedInjectedSession:
    @pytest.mark.asyncio
    async def test_fails_fast_without_consuming_pending_backoff(self) -> None:
        session = aiohttp.ClientSession()
        await session.close()
        client = _client(session)
        client._current_backoff_delay = 1.0  # left over from an earlier error

        with (
            patch("pylxpweb.client.asyncio.sleep") as sleep,
            pytest.raises(LuxpowerSessionClosedError),
        ):
            await client._request("POST", "/WManage/api/test")
        sleep.assert_not_called()


class TestLoginWithSessionClosedDuringAccountDetection:
    @pytest.mark.asyncio
    async def test_login_does_not_report_success_on_closed_session(self) -> None:
        login_payload = json.loads(_LOGIN_SAMPLE.read_text())

        async def handler(request: web.Request) -> web.StreamResponse:
            if request.path == "/WManage/api/login":
                return web.json_response(login_payload)
            return web.json_response({"success": True, "total": 0, "rows": []})

        async with TestServer(_app(handler)) as server:
            # Close the caller-owned session as the plant lookup starts.
            session = aiohttp.ClientSession(
                trace_configs=[
                    _closing_trace(on="on_request_start", skip_path="/WManage/api/login")
                ]
            )
            client = _client(session)
            client._session_id = None
            client.base_url = str(server.make_url("")).rstrip("/")
            generation = client._authentication_generation

            with pytest.raises(LuxpowerSessionClosedError):
                await client.login()

        assert session.closed
        assert client._authentication_generation == generation


class TestLoginWithSessionClosedOnResponse:
    """A valid reply buffered before closure must not yield a usable login."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("close_on", ["plant_list", "login_with_known_level"])
    async def test_login_rejects_session_closed_on_request_end(self, close_on: str) -> None:
        login_payload = json.loads(_LOGIN_SAMPLE.read_text())

        async def handler(request: web.Request) -> web.StreamResponse:
            if request.path == "/WManage/api/login":
                return web.json_response(login_payload)
            return web.json_response({"success": True, "total": 0, "rows": []})

        async with TestServer(_app(handler)) as server:
            skip = "/WManage/api/login" if close_on == "plant_list" else None
            trace = _closing_trace(on="on_request_end", skip_path=skip)
            session = aiohttp.ClientSession(trace_configs=[trace])
            client = _client(session)
            client._session_id = None
            if close_on == "login_with_known_level":
                client._account_level = "owner"  # no plant lookup after login
            client.base_url = str(server.make_url("")).rstrip("/")
            generation = client._authentication_generation

            with pytest.raises(LuxpowerSessionClosedError):
                await client.login()

        assert session.closed
        assert client._authentication_generation == generation


class TestDirectSessionEndpoints:
    """Endpoints that use the aiohttp session directly translate closure too."""

    @staticmethod
    async def _race(client: LuxpowerClient, call: Callable[[], Awaitable[Any]]) -> None:
        session = await client._get_session()
        connect_started = asyncio.Event()
        release_connect = asyncio.Event()

        async def slow_connect(*_args: Any, **_kwargs: Any) -> Mock:
            connect_started.set()
            await release_connect.wait()
            conn = Mock()
            conn.protocol = Mock()
            return conn

        assert session.connector is not None
        with patch.object(session.connector, "connect", side_effect=slow_connect):
            task = asyncio.create_task(call())
            await connect_started.wait()
            await client.close()
            release_connect.set()
            with pytest.raises(LuxpowerSessionClosedError):
                await task

    @pytest.mark.asyncio
    async def test_export_data(self) -> None:
        client = _client()
        client._session_expires = datetime.now() + timedelta(hours=1)
        await self._race(client, lambda: client.api.export.export_data("1234567890", "2026-12-01"))

    @pytest.mark.asyncio
    async def test_locale_lookup(self) -> None:
        client = _client()
        await self._race(
            client, lambda: client.api.plants._fetch_country_location_from_api("Atlantis")
        )
