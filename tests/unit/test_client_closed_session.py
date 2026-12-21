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
import logging
from typing import Any
from unittest.mock import Mock, patch

import aiohttp
import pytest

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
