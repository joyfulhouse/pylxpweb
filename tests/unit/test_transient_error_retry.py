"""Unit tests for transient error retry functionality."""

from __future__ import annotations

from unittest.mock import AsyncMock, Mock, patch

import pytest

from pylxpweb import LuxpowerClient
from pylxpweb.constants import MAX_TRANSIENT_ERROR_RETRIES, TRANSIENT_ERROR_MESSAGES
from pylxpweb.exceptions import LuxpowerAPIBlockedError, LuxpowerAPIError


@pytest.fixture
def mock_session():
    """Create a mock aiohttp session."""
    session = Mock()
    return session


@pytest.fixture
def client(mock_session: Mock) -> LuxpowerClient:
    """Create a LuxpowerClient for testing."""
    client = LuxpowerClient(
        username="test_user",
        password="test_pass",
        session=mock_session,
    )
    # Set session to avoid auto-creation
    client._session = mock_session
    client._session_id = "test_session"
    return client


class TestTransientErrorDetection:
    """Test transient error detection."""

    def test_is_transient_error_dataframe_timeout(self, client: LuxpowerClient) -> None:
        """Test DATAFRAME_TIMEOUT is detected as transient."""
        assert client._is_transient_error("DATAFRAME_TIMEOUT")

    def test_is_transient_error_timeout(self, client: LuxpowerClient) -> None:
        """Test TIMEOUT is detected as transient."""
        assert client._is_transient_error("TIMEOUT")

    def test_is_transient_error_busy(self, client: LuxpowerClient) -> None:
        """Test BUSY is detected as transient."""
        assert client._is_transient_error("BUSY")

    def test_is_transient_error_device_busy(self, client: LuxpowerClient) -> None:
        """Test DEVICE_BUSY is detected as transient."""
        assert client._is_transient_error("DEVICE_BUSY")

    def test_is_transient_error_communication_error(self, client: LuxpowerClient) -> None:
        """Test COMMUNICATION_ERROR is detected as transient."""
        assert client._is_transient_error("COMMUNICATION_ERROR")

    def test_is_not_transient_error_api_blocked(self, client: LuxpowerClient) -> None:
        """Test apiBlocked is NOT detected as transient."""
        assert not client._is_transient_error("apiBlocked")

    def test_is_not_transient_error_other(self, client: LuxpowerClient) -> None:
        """Test other errors are NOT detected as transient."""
        assert not client._is_transient_error("Some other error")


class TestTransientErrorRetry:
    """Test automatic retry behavior for transient errors."""

    @pytest.mark.asyncio
    async def test_transient_error_retries_and_succeeds(
        self, client: LuxpowerClient, mock_session: Mock
    ) -> None:
        """Test that transient errors are retried and succeed on retry."""
        # Mock responses: first call returns DATAFRAME_TIMEOUT, second succeeds
        response1 = Mock()
        response1.status = 200
        response1.json = AsyncMock(return_value={"success": False, "msg": "DATAFRAME_TIMEOUT"})
        response1.raise_for_status = Mock()

        response2 = Mock()
        response2.status = 200
        response2.json = AsyncMock(return_value={"success": True, "data": "test_data"})
        response2.raise_for_status = Mock()

        # Create async context managers
        cm1 = AsyncMock()
        cm1.__aenter__.return_value = response1
        cm1.__aexit__.return_value = None

        cm2 = AsyncMock()
        cm2.__aenter__.return_value = response2
        cm2.__aexit__.return_value = None

        mock_session.request = Mock(side_effect=[cm1, cm2])

        # Should succeed after retry
        result = await client._request("POST", "/test/endpoint")
        assert result == {"success": True, "data": "test_data"}
        assert mock_session.request.call_count == 2

    @pytest.mark.asyncio
    async def test_transient_error_max_retries_exceeded(
        self, client: LuxpowerClient, mock_session: Mock
    ) -> None:
        """Test that transient errors raise exception after max retries."""
        # Mock response that always returns DATAFRAME_TIMEOUT
        response = Mock()
        response.status = 200
        response.json = AsyncMock(return_value={"success": False, "msg": "DATAFRAME_TIMEOUT"})
        response.raise_for_status = Mock()

        # Create async context manager
        cm = AsyncMock()
        cm.__aenter__.return_value = response
        cm.__aexit__.return_value = None

        mock_session.request = Mock(return_value=cm)

        # Should raise after MAX_TRANSIENT_ERROR_RETRIES attempts
        with pytest.raises(LuxpowerAPIError, match="DATAFRAME_TIMEOUT"):
            await client._request("POST", "/test/endpoint")

        # Should have tried MAX_TRANSIENT_ERROR_RETRIES + 1 times (initial + retries)
        assert mock_session.request.call_count == MAX_TRANSIENT_ERROR_RETRIES + 1

    @pytest.mark.asyncio
    async def test_non_transient_error_not_retried(
        self, client: LuxpowerClient, mock_session: Mock
    ) -> None:
        """Test that non-transient errors are not retried."""
        # Mock response with non-transient error
        response = Mock()
        response.status = 200
        response.json = AsyncMock(return_value={"success": False, "msg": "apiBlocked"})
        response.raise_for_status = Mock()

        # Create async context manager
        cm = AsyncMock()
        cm.__aenter__.return_value = response
        cm.__aexit__.return_value = None

        mock_session.request = Mock(return_value=cm)

        # Should raise immediately without retry
        with pytest.raises(LuxpowerAPIError, match="apiBlocked"):
            await client._request("POST", "/test/endpoint")

        # Should only be called once (no retry)
        assert mock_session.request.call_count == 1

    @pytest.mark.asyncio
    async def test_transient_error_triggers_backoff(
        self, client: LuxpowerClient, mock_session: Mock
    ) -> None:
        """Test that transient errors trigger exponential backoff."""
        # Mock responses: first returns error, second succeeds
        response1 = Mock()
        response1.status = 200
        response1.json = AsyncMock(return_value={"success": False, "msg": "BUSY"})
        response1.raise_for_status = Mock()

        response2 = Mock()
        response2.status = 200
        response2.json = AsyncMock(return_value={"success": True, "data": "test_data"})
        response2.raise_for_status = Mock()

        # Create async context managers
        cm1 = AsyncMock()
        cm1.__aenter__.return_value = response1
        cm1.__aexit__.return_value = None

        cm2 = AsyncMock()
        cm2.__aenter__.return_value = response2
        cm2.__aexit__.return_value = None

        mock_session.request = Mock(side_effect=[cm1, cm2])

        # Patch _apply_backoff to verify it's called
        with patch.object(client, "_apply_backoff", new_callable=AsyncMock) as mock_backoff:
            result = await client._request("POST", "/test/endpoint")
            assert result == {"success": True, "data": "test_data"}

            # Backoff should be called twice (once per request attempt)
            assert mock_backoff.call_count == 2

    @pytest.mark.asyncio
    async def test_multiple_transient_errors(
        self, client: LuxpowerClient, mock_session: Mock
    ) -> None:
        """Test retry with multiple different transient errors."""
        # Mock responses with different transient errors
        response1 = Mock()
        response1.status = 200
        response1.json = AsyncMock(return_value={"success": False, "msg": "DATAFRAME_TIMEOUT"})
        response1.raise_for_status = Mock()

        response2 = Mock()
        response2.status = 200
        response2.json = AsyncMock(return_value={"success": False, "msg": "BUSY"})
        response2.raise_for_status = Mock()

        response3 = Mock()
        response3.status = 200
        response3.json = AsyncMock(return_value={"success": True, "data": "test_data"})
        response3.raise_for_status = Mock()

        # Create async context managers
        cm1 = AsyncMock()
        cm1.__aenter__.return_value = response1
        cm1.__aexit__.return_value = None

        cm2 = AsyncMock()
        cm2.__aenter__.return_value = response2
        cm2.__aexit__.return_value = None

        cm3 = AsyncMock()
        cm3.__aenter__.return_value = response3
        cm3.__aexit__.return_value = None

        mock_session.request = Mock(side_effect=[cm1, cm2, cm3])

        # Should succeed after multiple retries
        result = await client._request("POST", "/test/endpoint")
        assert result == {"success": True, "data": "test_data"}
        assert mock_session.request.call_count == 3


def _blocked_response_cm() -> AsyncMock:
    """One HTTP 200 ``apiBlocked`` portal refusal as an async context manager."""
    response = Mock()
    response.status = 200
    response.json = AsyncMock(return_value={"success": False, "msg": "apiBlocked"})
    response.raise_for_status = Mock()
    cm = AsyncMock()
    cm.__aenter__.return_value = response
    cm.__aexit__.return_value = None
    return cm


class TestApiBlocked:
    """apiBlocked is terminal per call but must slow the client down.

    joyfulhouse/eg4_web_monitor#734: blocked replies used to leave the backoff
    state untouched, so a caller polling every few seconds replayed the refusal
    at full rate (~51k requests/day), each one counted against the account.
    """

    @pytest.mark.asyncio
    async def test_api_blocked_raises_dedicated_subclass(
        self, client: LuxpowerClient, mock_session: Mock
    ) -> None:
        """Existing ``LuxpowerAPIError`` handlers keep catching it."""
        mock_session.request = Mock(return_value=_blocked_response_cm())

        with pytest.raises(LuxpowerAPIBlockedError, match="apiBlocked") as excinfo:
            await client._request("POST", "/test/endpoint")

        assert isinstance(excinfo.value, LuxpowerAPIError)
        assert mock_session.request.call_count == 1

    @pytest.mark.asyncio
    async def test_repeated_api_blocked_replies_escalate_backoff(
        self, client: LuxpowerClient, mock_session: Mock
    ) -> None:
        """Each blocked call makes one request and backs the next one off."""
        mock_session.request = Mock(side_effect=lambda *a, **kw: _blocked_response_cm())

        with patch("pylxpweb.client.asyncio.sleep", new_callable=AsyncMock) as sleep:
            delays: list[float] = []
            for _ in range(4):
                with pytest.raises(LuxpowerAPIBlockedError):
                    await client._request("POST", "/test/endpoint")
                delays.append(client._current_backoff_delay)

        # One network request per call: never replayed immediately.
        assert mock_session.request.call_count == 4
        assert client._consecutive_errors == 4
        assert delays == [1.0, 2.0, 4.0, 8.0]
        # The backoff is applied before every request after the first refusal.
        slept = [call.args[0] for call in sleep.await_args_list]
        assert len(slept) == 3
        for applied, expected in zip(slept, delays[:3], strict=True):
            assert expected <= applied <= expected + client._backoff_config["jitter"]

    @pytest.mark.asyncio
    async def test_api_blocked_backoff_is_capped(
        self, client: LuxpowerClient, mock_session: Mock
    ) -> None:
        """A long run of refusals settles at the configured maximum delay."""
        mock_session.request = Mock(side_effect=lambda *a, **kw: _blocked_response_cm())

        with patch("pylxpweb.client.asyncio.sleep", new_callable=AsyncMock):
            for _ in range(12):
                with pytest.raises(LuxpowerAPIBlockedError):
                    await client._request("POST", "/test/endpoint")

        assert client._current_backoff_delay == client._backoff_config["max_delay"]

    @pytest.mark.asyncio
    async def test_sustained_api_blocked_never_escapes_the_error_hierarchy(
        self, client: LuxpowerClient, mock_session: Mock
    ) -> None:
        """A day of refusals must keep raising the typed error (no OverflowError).

        The unbounded ``factor ** errors`` overflowed a float at the 1,025th
        consecutive error, and the generic handler re-entered the same
        computation, so a raw OverflowError escaped ``LuxpowerAPIError``.
        """
        mock_session.request = Mock(side_effect=lambda *a, **kw: _blocked_response_cm())

        with patch("pylxpweb.client.asyncio.sleep", new_callable=AsyncMock):
            for _ in range(1100):
                with pytest.raises(LuxpowerAPIBlockedError):
                    await client._request("POST", "/test/endpoint")

        assert mock_session.request.call_count == 1100
        assert client._consecutive_errors == 1100
        assert client._current_backoff_delay == client._backoff_config["max_delay"]

    def test_backoff_saturates_for_any_error_count(self, client: LuxpowerClient) -> None:
        """The delay helper itself is bounded for very long error runs."""
        client._consecutive_errors = 10_000_000
        client._handle_request_error()
        assert client._current_backoff_delay == client._backoff_config["max_delay"]

        client._backoff_config["exponential_factor"] = 1e300
        client._consecutive_errors = 5
        client._handle_request_error()
        assert client._current_backoff_delay == client._backoff_config["max_delay"]

    @pytest.mark.asyncio
    async def test_success_after_api_blocked_resets_backoff(
        self, client: LuxpowerClient, mock_session: Mock
    ) -> None:
        """Recovery: the first successful request clears the blocked backoff."""
        ok = Mock()
        ok.status = 200
        ok.json = AsyncMock(return_value={"success": True, "data": "test_data"})
        ok.raise_for_status = Mock()
        ok_cm = AsyncMock()
        ok_cm.__aenter__.return_value = ok
        ok_cm.__aexit__.return_value = None
        mock_session.request = Mock(side_effect=[_blocked_response_cm(), ok_cm])

        with patch("pylxpweb.client.asyncio.sleep", new_callable=AsyncMock):
            with pytest.raises(LuxpowerAPIBlockedError):
                await client._request("POST", "/test/endpoint")
            assert client._current_backoff_delay > 0
            result = await client._request("POST", "/test/endpoint")

        assert result == {"success": True, "data": "test_data"}
        assert client._consecutive_errors == 0
        assert client._current_backoff_delay == 0.0

    @pytest.mark.asyncio
    async def test_other_non_transient_errors_do_not_back_off(
        self, client: LuxpowerClient, mock_session: Mock
    ) -> None:
        """Scope: only apiBlocked changes; e.g. REMOTE_SET_ERROR is unchanged."""
        response = Mock()
        response.status = 200
        response.json = AsyncMock(return_value={"success": False, "msg": "REMOTE_SET_ERROR"})
        response.raise_for_status = Mock()
        cm = AsyncMock()
        cm.__aenter__.return_value = response
        cm.__aexit__.return_value = None
        mock_session.request = Mock(return_value=cm)

        with pytest.raises(LuxpowerAPIError) as excinfo:
            await client._request("POST", "/test/endpoint")

        assert not isinstance(excinfo.value, LuxpowerAPIBlockedError)
        assert client._current_backoff_delay == 0.0


class TestTransientErrorConstants:
    """Test transient error constants configuration."""

    def test_transient_error_messages_defined(self) -> None:
        """Test that TRANSIENT_ERROR_MESSAGES is properly defined."""
        assert len(TRANSIENT_ERROR_MESSAGES) > 0
        assert "DATAFRAME_TIMEOUT" in TRANSIENT_ERROR_MESSAGES
        assert "TIMEOUT" in TRANSIENT_ERROR_MESSAGES
        assert "BUSY" in TRANSIENT_ERROR_MESSAGES

    def test_max_retries_defined(self) -> None:
        """Test that MAX_TRANSIENT_ERROR_RETRIES is properly defined."""
        assert MAX_TRANSIENT_ERROR_RETRIES > 0
        assert MAX_TRANSIENT_ERROR_RETRIES <= 5  # Reasonable upper bound
