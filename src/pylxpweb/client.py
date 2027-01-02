"""Luxpower/EG4 Inverter API Client.

This module provides a comprehensive async client for interacting with the
Luxpower/EG4 inverter web monitoring API.

Key Features:
- Async/await support with aiohttp
- Session management with auto-reauthentication
- Request caching with configurable TTL
- Exponential backoff for rate limiting
- Automatic retry for transient errors (DATAFRAME_TIMEOUT, BUSY, etc.)
- Support for injected aiohttp.ClientSession (Platinum tier requirement)
- Comprehensive error handling

Retry Behavior:
- Transient errors (hardware communication timeouts) are automatically retried
  up to MAX_TRANSIENT_ERROR_RETRIES times with exponential backoff
- Non-transient errors (permissions, invalid parameters) fail immediately
- Session expiration triggers automatic re-authentication and retry
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import quote, urljoin

import aiohttp
from aiohttp import ClientTimeout
from yarl import URL

from .api_namespace import APINamespace
from .constants import (
    BACKOFF_BASE_DELAY_SECONDS,
    BACKOFF_MAX_DELAY_SECONDS,
    HTTP_OK,
    HTTP_UNAUTHORIZED,
    MAX_LOGIN_RETRIES,
    MAX_TRANSIENT_ERROR_RETRIES,
    TRANSIENT_ERROR_MESSAGES,
)
from .endpoints import (
    AnalyticsEndpoints,
    ControlEndpoints,
    DeviceEndpoints,
    ExportEndpoints,
    FirmwareEndpoints,
    ForecastingEndpoints,
    PlantEndpoints,
)
from .exceptions import (
    LuxpowerAPIBlockedError,
    LuxpowerAPIError,
    LuxpowerAuthError,
    LuxpowerConnectionError,
    LuxpowerSessionClosedError,
)
from .models import LoginResponse
from .provenance import _HTTPResponse, _utc_now

_LOGGER = logging.getLogger(__name__)


def _session_is_closed(session: aiohttp.ClientSession) -> bool:
    """Return True only when an aiohttp session reports itself closed.

    Compared with ``is True`` so injected test doubles (``Mock().closed`` is a
    truthy Mock) are not mistaken for a closed session.
    """
    return session.closed is True


def _raise_if_session_closed(
    session: aiohttp.ClientSession, cause: BaseException | None = None
) -> None:
    """Raise :class:`LuxpowerSessionClosedError` when ``session`` is closed.

    Called before a request outcome is recorded as an error or retried: once
    the session is closed (client shutting down), a retry, backoff or
    re-authentication cannot succeed and must not be scheduled (#442).
    """
    if _session_is_closed(session):
        raise LuxpowerSessionClosedError("HTTP session was closed during the request") from cause


# Middleware of an injected session may send the same request again (its digest
# authentication does, on a 401).
_REQUEST_ONCE: dict[str, Any] = {"middlewares": ()}

_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_MAX_REDIRECTS = 10  # As in aiohttp.

# The portals answer a request without a valid session with a redirect to this page.
_LOGIN_PAGE_PATH = "/WManage/web/login"


class _RedirectError(LuxpowerAPIError):
    """A redirect was not followed."""

    def __init__(self, message: str, *, to_login_page: bool = False) -> None:
        super().__init__(message)
        self.to_login_page = to_login_page


def _remaining(timeout: ClientTimeout, elapsed: float) -> ClientTimeout:
    """Return ``timeout`` with its total reduced, so redirects share one time limit."""
    if not timeout.total:
        return timeout
    return ClientTimeout(
        total=max(timeout.total - elapsed, 0.001),
        connect=timeout.connect,
        sock_read=timeout.sock_read,
        sock_connect=timeout.sock_connect,
        ceil_threshold=timeout.ceil_threshold,
    )


def _origin(url: URL) -> tuple[str, str | None, int | None]:
    return url.scheme, url.host, url.port


def _origin_text(url: URL) -> str:
    """Return the address for a message, without credentials, path and query."""
    if not url.host:
        return "an address without a host"
    return str(URL.build(scheme=url.scheme, host=url.host, port=url.port))


def _redirect_target(url: URL, location: str) -> URL:
    """Return where ``location`` leads, or raise if that is not the origin of ``url``."""
    try:
        target = url.join(URL(location))
        target_text = _origin_text(target)
    except (ValueError, IndexError):  # yarl raises both.
        raise _RedirectError(
            f"The server at {_origin_text(url)} redirects to an invalid address"
        ) from None
    if _origin(target) != _origin(url):
        raise _RedirectError(
            f"The server at {_origin_text(url)} redirects to {target_text}. "
            "Redirects to another address are not followed. If you trust that address, "
            "use it as the base URL",
            # Java servers may append ";jsessionid=...".
            to_login_page=target.path.partition(";")[0] == _LOGIN_PAGE_PATH,
        )
    if url.user is not None and target.user is None:
        # A base URL with a user name and password for a proxy.
        target = target.with_user(url.user).with_password(url.password)
    return target


# Portal refusal for an operation the account may not perform. Not transient:
# replaying it immediately cannot succeed and still counts against the account.
_API_BLOCKED_MESSAGE = "apiBlocked"

# Largest exponent _handle_request_error evaluates; beyond it the delay is
# saturated at max_delay for any sane base/factor configuration.
_MAX_BACKOFF_EXPONENT = 64


class LuxpowerClient:
    """Luxpower/EG4 Inverter API Client.

    This client provides async access to the Luxpower/EG4 inverter web monitoring API.

    Example:
        ```python
        async with LuxpowerClient(username, password) as client:
            plants = await client.get_plants()
            for plant in plants.rows:
                devices = await client.get_devices(plant.plantId)
                for device in devices.rows:
                    runtime = await client.get_inverter_runtime(device.serialNum)
                    print(f"Power: {runtime.ppv}W, SOC: {runtime.soc}%")
        ```
    """

    def __init__(
        self,
        username: str,
        password: str,
        *,
        base_url: str = "https://monitor.eg4electronics.com",
        verify_ssl: bool = True,
        timeout: int = 30,
        session: aiohttp.ClientSession | None = None,
        iana_timezone: str | None = None,
    ) -> None:
        """Initialize the Luxpower API client.

        Args:
            username: API username for authentication
            password: API password for authentication
            base_url: Base URL for the API (default: EG4 Electronics endpoint).
                Use the server's final address: a redirect to another scheme,
                host or port raises an error.
            verify_ssl: Whether to verify SSL certificates
            timeout: Request timeout in seconds (default: 30)
            session: Optional aiohttp ClientSession for session injection
            iana_timezone: Optional IANA timezone (e.g., "America/Los_Angeles")
                for DST auto-detection. If not provided, DST auto-detection
                will be disabled. This is required because the API doesn't
                provide sufficient location data to reliably determine timezone.
        """
        self.username = username
        self.password = password
        self.base_url = base_url.rstrip("/")
        self.verify_ssl = verify_ssl
        self.timeout = ClientTimeout(total=timeout)
        self.iana_timezone = iana_timezone

        # Session management
        self._session: aiohttp.ClientSession | None = session
        self._owns_session: bool = session is None
        self._session_id: str | None = None
        self._session_expires: datetime | None = None
        self._user_id: int | None = None
        self._user_role: str | None = None  # VIEWER, INSTALLER, I_ASSISTANT, ADMIN
        # Account level: "guest", "viewer", "operator", "owner", "installer"
        self._account_level: str | None = None
        self._authentication_task: asyncio.Task[LoginResponse] | None = None
        self._authentication_generation: int = 0
        self._authentication_close_lock = asyncio.Lock()
        self._authentication_closing: bool = False
        # Cloud reads that a device started without waiting for them.
        # close() cancels them, so none can log in again afterwards.
        self._background_tasks: set[asyncio.Task[None]] = set()
        self._reactive_authentication_replay: ContextVar[bool] = ContextVar(
            f"pylxpweb_reactive_authentication_replay_{id(self)}",
            default=False,
        )

        # Response cache with TTL configuration
        self._response_cache: dict[str, dict[str, Any]] = {}
        # Singleflight table coalescing concurrent identical cacheable reads
        # onto a single in-flight wire request (prevents burst duplicates).
        # Maps cache_key -> (future, owner_task) so re-entrant retries from the
        # same task (e.g. reactive 401 re-auth replay) never deadlock on self.
        self._inflight_requests: dict[
            str, tuple[asyncio.Future[dict[str, Any]], asyncio.Task[Any] | None]
        ] = {}
        self._cache_ttl_config: dict[str, timedelta] = {
            "device_discovery": timedelta(minutes=15),
            "battery_info": timedelta(seconds=60),
            "parameter_read": timedelta(minutes=2),
            "quick_charge_status": timedelta(minutes=1),
            "inverter_runtime": timedelta(seconds=20),
            "inverter_energy": timedelta(seconds=20),
            "midbox_runtime": timedelta(seconds=20),
        }

        # Backoff configuration
        self._backoff_config: dict[str, float] = {
            "base_delay": BACKOFF_BASE_DELAY_SECONDS,
            "max_delay": BACKOFF_MAX_DELAY_SECONDS,
            "exponential_factor": 2.0,
            "jitter": 0.1,
        }
        self._current_backoff_delay: float = 0.0
        self._consecutive_errors: int = 0

        # Hour tracking for automatic cache invalidation at boundaries
        # Invalidates cache on first request after hour changes to ensure
        # fresh data at date boundaries (especially midnight for daily energy values)
        self._last_request_hour: int | None = None

        # API request rate tracking — sliding window of timestamps (monotonic)
        # for calculating requests/minute and peak rates. Only real HTTP calls
        # are tracked, not cache hits. maxlen=2000 covers an hour of heavy use.
        self._request_timestamps: deque[float] = deque(maxlen=2000)

        # Daily request counter — resets at midnight (local system time).
        # Uses (year, month, day) tuple to detect day changes.
        self._daily_request_count: int = 0
        self._daily_reset_ymd: tuple[int, int, int] = time.localtime()[:3]

        # API namespace (new v0.2.0 interface)
        self._api_namespace: APINamespace | None = None

        # Endpoint modules (lazy-loaded) - kept for backward compatibility during transition
        self._plants_endpoints: PlantEndpoints | None = None
        self._devices_endpoints: DeviceEndpoints | None = None
        self._control_endpoints: ControlEndpoints | None = None
        self._analytics_endpoints: AnalyticsEndpoints | None = None
        self._forecasting_endpoints: ForecastingEndpoints | None = None
        self._export_endpoints: ExportEndpoints | None = None
        self._firmware_endpoints: FirmwareEndpoints | None = None

    async def __aenter__(self) -> LuxpowerClient:
        """Async context manager entry."""
        await self.login()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: Any,
    ) -> None:
        """Async context manager exit."""
        await self.close()

    async def _get_session(self) -> aiohttp.ClientSession:
        """Get or create aiohttp session.

        Returns:
            aiohttp.ClientSession: The session to use for requests.
        """
        if self._session is not None and not self._owns_session:
            if _session_is_closed(self._session):
                # Never replace a caller-owned session behind its back; issuing a
                # request on it would fail inside aiohttp (#442).
                raise LuxpowerSessionClosedError("Injected HTTP session is closed")
            return self._session

        if self._session is None or self._session.closed:
            connector = aiohttp.TCPConnector(ssl=self.verify_ssl)
            self._session = aiohttp.ClientSession(connector=connector, timeout=self.timeout)
            self._owns_session = True

        return self._session

    async def close(self) -> None:
        """Drain authentication work and close an owned HTTP session.

        Cloud reads that devices started in the background are cancelled first.

        Authentication renewal tasks are always created and owned by this client,
        even when the HTTP session was injected. Authentication attempts that begin
        while this method is awaiting cleanup fail with ``LuxpowerConnectionError``.

        Injected sessions remain open. The client remains reusable after this method
        returns; a later login recreates an owned session or reuses an injected one.
        """
        async with self._authentication_close_lock:
            self._authentication_closing = True
            try:
                background_tasks = self._background_tasks - {asyncio.current_task()}
                for task in background_tasks:
                    task.cancel()
                await asyncio.gather(*background_tasks, return_exceptions=True)

                authentication_task = self._authentication_task
                if authentication_task is asyncio.current_task():
                    raise RuntimeError("Cannot close client from its authentication task")
                if authentication_task is not None:
                    authentication_task.cancel()
                    await asyncio.gather(authentication_task, return_exceptions=True)
                    if self._authentication_task is authentication_task:
                        self._authentication_task = None

                if self._session and not self._session.closed and self._owns_session:
                    await self._session.close()
            finally:
                self._authentication_closing = False

    # API Namespace (v0.2.0+)

    @property
    def api(self) -> APINamespace:
        """Access all API endpoints through the api namespace.

        This is the recommended way to access API endpoints in v0.2.0+.
        It provides a clear separation between:
        - Low-level API calls: `client.api.plants.get_plants()`
        - High-level object interface: `client.get_station(plant_id)` (coming in Phase 1)

        Returns:
            APINamespace: The API namespace providing access to all endpoint groups.

        Example:
            ```python
            async with LuxpowerClient(username, password) as client:
                # Access plants endpoint
                plants = await client.api.plants.get_plants()

                # Access devices endpoint
                runtime = await client.api.devices.get_inverter_runtime(serial)

                # Access control endpoint
                await client.api.control.start_quick_charge(serial)
            ```
        """
        if self._api_namespace is None:
            self._api_namespace = APINamespace(self)
        return self._api_namespace

    # Endpoint Module Properties (Deprecated - use client.api.* instead)

    @property
    def plants(self) -> PlantEndpoints:
        """Access plant/station management endpoints."""
        if self._plants_endpoints is None:
            self._plants_endpoints = PlantEndpoints(self)
        return self._plants_endpoints

    @property
    def devices(self) -> DeviceEndpoints:
        """Access device discovery and runtime data endpoints."""
        if self._devices_endpoints is None:
            self._devices_endpoints = DeviceEndpoints(self)
        return self._devices_endpoints

    @property
    def control(self) -> ControlEndpoints:
        """Access parameter control and device function endpoints."""
        if self._control_endpoints is None:
            self._control_endpoints = ControlEndpoints(self)
        return self._control_endpoints

    @property
    def analytics(self) -> AnalyticsEndpoints:
        """Access analytics, charts, and event log endpoints."""
        if self._analytics_endpoints is None:
            self._analytics_endpoints = AnalyticsEndpoints(self)
        return self._analytics_endpoints

    @property
    def forecasting(self) -> ForecastingEndpoints:
        """Access solar and weather forecasting endpoints."""
        if self._forecasting_endpoints is None:
            self._forecasting_endpoints = ForecastingEndpoints(self)
        return self._forecasting_endpoints

    @property
    def export(self) -> ExportEndpoints:
        """Access data export endpoints."""
        if self._export_endpoints is None:
            self._export_endpoints = ExportEndpoints(self)
        return self._export_endpoints

    @property
    def firmware(self) -> FirmwareEndpoints:
        """Access firmware update endpoints."""
        if self._firmware_endpoints is None:
            self._firmware_endpoints = FirmwareEndpoints(self)
        return self._firmware_endpoints

    @property
    def account_level(self) -> str | None:
        """Get detected account permission level.

        Returns:
            Account level: "guest", "viewer", "operator", "owner", "installer",
            or None if not detected.

        Note:
            This is automatically detected after login by checking device endUser fields.
            - "guest": Read-only access, parameter read/write blocked
            - "viewer"/"operator": Limited access, control operations may be blocked
            - "owner"/"installer": Full access to all operations

        Example:
            >>> async with LuxpowerClient(username, password) as client:
            >>>     print(f"Account level: {client.account_level}")
            >>>     if client.account_level in ("guest", "viewer", "operator"):
            >>>         print("Control operations may be restricted")
        """
        return self._account_level

    @property
    def api_requests_per_minute(self) -> float:
        """Return the number of real API requests made in the last 60 seconds.

        Only counts actual HTTP calls, not cache hits. Uses a sliding window
        of monotonic timestamps for accuracy.
        """
        if not self._request_timestamps:
            return 0.0
        cutoff = time.monotonic() - 60.0
        count = sum(1 for ts in self._request_timestamps if ts >= cutoff)
        return float(count)

    @property
    def api_requests_last_hour(self) -> int:
        """Return total API requests in the last 60 minutes (sliding window)."""
        if not self._request_timestamps:
            return 0
        cutoff = time.monotonic() - 3600.0
        return sum(1 for ts in self._request_timestamps if ts >= cutoff)

    @property
    def api_peak_rate_per_hour(self) -> float:
        """Return the peak 1-minute request rate within the last hour.

        Scans all timestamps from the last 60 minutes using a two-pointer
        sliding window to find the densest 60-second burst.
        """
        now = time.monotonic()
        hour_cutoff = now - 3600.0
        hourly = [ts for ts in self._request_timestamps if ts >= hour_cutoff]
        if not hourly:
            return 0.0
        # Two-pointer: slide a 60s window across sorted timestamps
        max_count = 0
        right = 0
        for left in range(len(hourly)):
            while right < len(hourly) and hourly[right] - hourly[left] < 60.0:
                right += 1
            max_count = max(max_count, right - left)
        return float(max_count)

    @property
    def api_requests_today(self) -> int:
        """Return total API requests since midnight (local system time).

        Resets to 0 when the local date changes.
        """
        today = time.localtime()[:3]
        if today != self._daily_reset_ymd:
            self._daily_request_count = 0
            self._daily_reset_ymd = today
        return self._daily_request_count

    async def _apply_backoff(self) -> None:
        """Apply exponential backoff delay before API requests."""
        if self._current_backoff_delay > 0:
            jitter = random.uniform(0, self._backoff_config["jitter"])
            delay = self._current_backoff_delay + jitter
            _LOGGER.debug("Applying backoff delay: %.2f seconds", delay)
            await asyncio.sleep(delay)

    def _handle_request_success(self) -> None:
        """Reset backoff on successful request."""
        if self._consecutive_errors > 0:
            _LOGGER.debug(
                "Request successful, resetting backoff after %d errors",
                self._consecutive_errors,
            )
        self._consecutive_errors = 0
        self._current_backoff_delay = 0.0

    def _handle_request_error(self, error: Exception | None = None) -> None:
        """Increase backoff delay on request error.

        Args:
            error: The exception that caused the error (for logging)
        """
        self._consecutive_errors += 1
        base_delay = self._backoff_config["base_delay"]
        max_delay = self._backoff_config["max_delay"]
        factor = self._backoff_config["exponential_factor"]

        # Saturate before exponentiating: a long run of errors (for example a
        # day of apiBlocked refusals) would otherwise overflow the float power
        # (OverflowError at ~1025 consecutive errors) and escape the
        # LuxpowerError hierarchy (joyfulhouse/eg4_web_monitor#734 review).
        exponent = min(self._consecutive_errors - 1, _MAX_BACKOFF_EXPONENT)
        try:
            delay = base_delay * (factor**exponent)
        except OverflowError:
            delay = max_delay
        self._current_backoff_delay = min(delay, max_delay)

        error_msg = f": {error}" if error else ""
        _LOGGER.warning(
            "API request error #%d%s, next backoff delay: %.2f seconds",
            self._consecutive_errors,
            error_msg,
            self._current_backoff_delay,
        )

    def _get_cache_key(self, endpoint_key: str, **params: Any) -> str:
        """Generate a cache key for an endpoint and parameters."""
        param_str = "&".join(f"{k}={v}" for k, v in sorted(params.items()))
        return f"{endpoint_key}:{param_str}"

    def _is_cache_valid(self, cache_key: str, endpoint_key: str) -> bool:
        """Check if cached response is still valid."""
        if cache_key not in self._response_cache:
            return False

        cache_entry = self._response_cache[cache_key]
        cache_time = cache_entry.get("timestamp")
        if not isinstance(cache_time, datetime):
            return False

        ttl = self._cache_ttl_config.get(endpoint_key, timedelta(seconds=30))
        return datetime.now() < cache_time + ttl

    def _cache_response(self, cache_key: str, response: dict[str, Any]) -> None:
        """Cache a response with timestamp."""
        self._response_cache[cache_key] = {
            "timestamp": datetime.now(),
            "response": response,
        }

    def _get_cached_response(self, cache_key: str) -> dict[str, Any] | None:
        """Get cached response if valid."""
        if cache_key in self._response_cache:
            return self._response_cache[cache_key].get("response")
        return None

    # ============================================================================
    # Public Cache Management Methods
    # ============================================================================

    # Cache key prefixes for slow/static endpoints that do NOT reset on
    # non-midnight hour ticks. Preserving them across hour boundaries eliminates
    # 23 redundant top-of-hour burst storms per day while still flushing daily
    # energy/runtime counters cleanly across timezone & midnight rollovers.
    _HOUR_BOUNDARY_PRESERVED_PREFIXES: tuple[str, ...] = (
        "devices:",
        "inverter_info:",
        "params:",
        "battery:",
        "quick_charge:",
    )

    def clear_cache(self) -> None:
        """Clear all cached API responses.

        This forces fresh data retrieval on the next API calls.
        Useful when you know data has changed and need immediate updates.

        Example:
            >>> client.clear_cache()
            >>> # Next API calls will fetch fresh data
        """
        count = len(self._response_cache)
        self._response_cache.clear()
        _LOGGER.debug("Cache cleared (%d entries removed)", count)

    def clear_volatile_caches(self) -> int:
        """Evict daily/volatile cache entries while keeping slow/static caches.

        Called at hour boundaries so daily energy counters refresh promptly
        across midnight/timezone rollovers without wiping static discovery,
        device info, or holding-parameter caches every hour.
        """
        to_remove = [
            key
            for key in self._response_cache
            if not key.startswith(self._HOUR_BOUNDARY_PRESERVED_PREFIXES)
        ]
        for key in to_remove:
            self._response_cache.pop(key, None)
        if to_remove:
            _LOGGER.debug(
                "Cleared %d volatile cache entries (%d slow/static preserved)",
                len(to_remove),
                len(self._response_cache),
            )
        return len(to_remove)

    def invalidate_cache_for_device(self, serial_num: str) -> None:
        """Invalidate all cached responses for a specific device.

        Args:
            serial_num: Device serial number (inverter, battery, or GridBOSS)

        Example:
            >>> # After changing device settings
            >>> client.invalidate_cache_for_device("1234567890")
            >>> # Next calls for this device will fetch fresh data
        """
        keys_to_remove = [key for key in self._response_cache if serial_num in key]

        for key in keys_to_remove:
            del self._response_cache[key]

        _LOGGER.debug(
            "Cache invalidated for device %s (%d entries removed)",
            serial_num,
            len(keys_to_remove),
        )

    @property
    def cache_stats(self) -> dict[str, int | dict[str, int]]:
        """Get cache statistics.

        Returns:
            dict with statistics:
                - total_entries: Number of cached responses
                - endpoints: Dict of endpoint types to entry counts

        Example:
            >>> stats = client.cache_stats
            >>> print(f"Cache size: {stats['total_entries']}")
            >>> for endpoint, count in stats['endpoints'].items():
            >>>     print(f"  {endpoint}: {count} entries")
        """
        endpoints: dict[str, int] = {}

        for key in self._response_cache:
            # Extract endpoint type from cache key (format: "endpoint:params")
            endpoint = key.split(":")[0] if ":" in key else key
            endpoints[endpoint] = endpoints.get(endpoint, 0) + 1

        return {
            "total_entries": len(self._response_cache),
            "endpoints": endpoints,
        }

    def _is_transient_error(self, error_msg: str) -> bool:
        """Check if an error message indicates a transient error.

        Args:
            error_msg: The error message to check

        Returns:
            bool: True if the error is transient and should be retried
        """
        return any(transient in error_msg for transient in TRANSIENT_ERROR_MESSAGES)

    @asynccontextmanager
    async def _send(
        self,
        session: aiohttp.ClientSession,
        method: str,
        url: str,
        *,
        data: dict[str, Any] | str | None = None,
        headers: dict[str, str] | None = None,
        single_attempt: bool = False,
    ) -> AsyncIterator[aiohttp.ClientResponse]:
        """Send a request and yield the reply. Every request to the portal goes through here.

        A redirect is followed only within the same scheme, host and port, so a
        password, session cookie or other data never reaches another server.
        aiohttp follows any redirect, and repeats the body on a 307 or 308.

        Args:
            session: From ``_get_session``. A caller that sends several requests
                keeps one session, so that closing the client stops it (#442).
            method: HTTP method (GET, POST, etc.)
            url: Absolute URL
            data: Request data
            headers: Request headers
            single_attempt: Send one request only. A redirect is not followed,
                and middleware of an injected session is bypassed.

        Raises:
            LuxpowerAPIError: If the server redirects to another scheme, host or
                port, or redirects too often.
        """
        options = dict(_REQUEST_ONCE) if single_attempt else {}
        target: str | URL = url
        started = time.monotonic()
        for _ in range(_MAX_REDIRECTS):
            async with session.request(
                method, target, data=data, headers=headers, allow_redirects=False, **options
            ) as response:
                redirected = response.status in _REDIRECT_STATUSES
                location = response.headers.get("Location") if redirected else None
                if not location:
                    yield response
                    return
                target = _redirect_target(URL(target), location)
                if single_attempt:
                    raise LuxpowerAPIError(f"HTTP {response.status}: redirect not followed")
                # The same method and body as aiohttp and browsers use.
                if response.status == 303 or (response.status in (301, 302) and method == "POST"):
                    method, data = "GET", None
                options["timeout"] = _remaining(session.timeout, time.monotonic() - started)
        raise _RedirectError(f"The server at {_origin_text(URL(url))} redirects too often")

    async def _request(
        self,
        method: str,
        endpoint: str,
        *,
        data: dict[str, Any] | None = None,
        cache_key: str | None = None,
        cache_endpoint: str | None = None,
        single_attempt: bool = False,
        _retry_count: int = 0,
    ) -> dict[str, Any]:
        """Make an HTTP request to the API.

        Automatically invalidates cache on first request after hour boundary
        to ensure fresh data at date rollovers (especially midnight for daily
        energy values).

        Automatically retries transient errors (e.g., DATAFRAME_TIMEOUT, BUSY)
        with exponential backoff up to MAX_TRANSIENT_ERROR_RETRIES attempts.

        Args:
            method: HTTP method (GET, POST, etc.)
            endpoint: API endpoint (will be joined with base_url)
            data: Request data (will be form-encoded for POST)
            cache_key: Optional cache key for response caching
            cache_endpoint: Optional endpoint key for cache TTL lookup
            single_attempt: Send this request at most once. Transient errors,
                an expired session and redirects are raised instead of being
                handled by another request. For a write, any error then means
                the outcome is unknown.
            _retry_count: Internal retry counter (do not set manually)

        Returns:
            dict: JSON response from the API

        Raises:
            LuxpowerAuthError: If authentication fails
            LuxpowerConnectionError: If connection fails
            LuxpowerAPIError: If API returns an error (non-transient or max retries exceeded)
        """
        # Auto-invalidate volatile/daily caches on first request after hour change
        # (preserving static discovery/info/parameter caches to avoid hourly bursts)
        current_hour = datetime.now().hour
        if self._last_request_hour is not None and current_hour != self._last_request_hour:
            _LOGGER.debug(
                "Hour boundary crossed (hour %d → %d), invalidating volatile caches",
                self._last_request_hour,
                current_hour,
            )
            self.clear_volatile_caches()

        self._last_request_hour = current_hour

        # Check cache if enabled
        if cache_key and cache_endpoint and self._is_cache_valid(cache_key, cache_endpoint):
            cached = self._get_cached_response(cache_key)
            if cached:
                _LOGGER.debug("Using cached response for %s", cache_key)
                return cached

        # Singleflight coalescing: if another coroutine is already fetching the
        # exact same cache_key, await its shared result instead of sending a
        # duplicate wire request (outer non-single_attempt calls only, never
        # re-entering on the owning task during transient retries or reactive
        # re-authentication replay).
        coalesce = bool(
            cache_key
            and cache_endpoint
            and not single_attempt
            and _retry_count == 0
            and not self._reactive_authentication_replay.get()
        )
        if coalesce and cache_key is not None:
            current_task = asyncio.current_task()
            inflight_entry = self._inflight_requests.get(cache_key)
            if inflight_entry is not None:
                inflight, owner_task = inflight_entry
                if not inflight.done() and owner_task is not current_task:
                    _LOGGER.debug("Coalescing concurrent request onto in-flight %s", cache_key)
                    return await asyncio.shield(inflight)
            if inflight_entry is None or inflight_entry[0].done():
                loop = asyncio.get_running_loop()
                flight_future: asyncio.Future[dict[str, Any]] = loop.create_future()
                self._inflight_requests[cache_key] = (flight_future, current_task)
                try:
                    result = await self._execute_request(
                        method,
                        endpoint,
                        data=data,
                        cache_key=cache_key,
                        cache_endpoint=cache_endpoint,
                        single_attempt=single_attempt,
                        _retry_count=_retry_count,
                    )
                except BaseException as exc:
                    if not flight_future.done():
                        flight_future.set_exception(exc)
                        # Retrieve exception so Python never logs an unretrieved
                        # future exception when there were no secondary waiters.
                        flight_future.exception()
                    raise
                else:
                    if not flight_future.done():
                        flight_future.set_result(result)
                    return result
                finally:
                    existing = self._inflight_requests.get(cache_key)
                    if existing is not None and existing[0] is flight_future:
                        self._inflight_requests.pop(cache_key, None)

        return await self._execute_request(
            method,
            endpoint,
            data=data,
            cache_key=cache_key,
            cache_endpoint=cache_endpoint,
            single_attempt=single_attempt,
            _retry_count=_retry_count,
        )

    async def _execute_request(
        self,
        method: str,
        endpoint: str,
        *,
        data: dict[str, Any] | None = None,
        cache_key: str | None = None,
        cache_endpoint: str | None = None,
        single_attempt: bool = False,
        _retry_count: int = 0,
    ) -> dict[str, Any]:
        """Execute one HTTP request attempt (with backoff, caching, and retry)."""
        # Apply backoff if needed.  Resolve the session first so a closed injected
        # session fails fast instead of sleeping, and again afterwards in case it
        # was closed (or an owned one needs recreating) during the sleep (#442).
        if self._current_backoff_delay > 0:
            await self._get_session()
        await self._apply_backoff()

        session = await self._get_session()
        url = urljoin(self.base_url, endpoint)

        headers = {
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "Accept": "application/json",
        }

        _LOGGER.debug("API %s %s (data_keys=%s)", method, endpoint, list(data) if data else [])
        self._request_timestamps.append(time.monotonic())
        # Increment daily counter (resets on date change)
        today = time.localtime()[:3]
        if today != self._daily_reset_ymd:
            self._daily_request_count = 0
            self._daily_reset_ymd = today
        self._daily_request_count += 1
        authentication_generation = self._authentication_generation

        try:
            async with self._send(
                session, method, url, data=data, headers=headers, single_attempt=single_attempt
            ) as response:
                response.raise_for_status()
                if single_attempt and response.status != HTTP_OK:
                    raise LuxpowerAPIError(f"HTTP {response.status}: unexpected reply")
                json_data: dict[str, Any] = await response.json()
                # A reply decoded after the session closed (client shutting down)
                # must not drive a retry, backoff, re-auth or a usable login
                # (#442); every outcome below is dispatched only on an open session.
                _raise_if_session_closed(session)

                # Handle API-level errors (HTTP 200 but success=false in JSON)
                if isinstance(json_data, dict) and not json_data.get("success", True):
                    error_msg = json_data.get("message") or json_data.get("msg")
                    if not error_msg:
                        # No standard error message, show entire response
                        error_msg = f"No error message. Full response: {json_data}"

                    # Check if this is a transient error that should be retried
                    is_transient = self._is_transient_error(error_msg)
                    can_retry = not single_attempt and _retry_count < MAX_TRANSIENT_ERROR_RETRIES
                    if is_transient and can_retry:
                        self._handle_request_error()
                        _LOGGER.warning(
                            "Transient API error '%s' (attempt %d/%d), retrying with backoff...",
                            error_msg,
                            _retry_count + 1,
                            MAX_TRANSIENT_ERROR_RETRIES,
                        )
                        # Retry with incremented counter
                        return await self._request(
                            method,
                            endpoint,
                            data=data,
                            cache_key=cache_key,
                            cache_endpoint=cache_endpoint,
                            _retry_count=_retry_count + 1,
                        )

                    if _API_BLOCKED_MESSAGE in error_msg:
                        # Never retried, but recorded as a request error so the
                        # client backs off before its next request instead of
                        # letting a polling caller replay the refusal at full
                        # rate (joyfulhouse/eg4_web_monitor#734).
                        self._handle_request_error()
                        raise LuxpowerAPIBlockedError(
                            f"API error (HTTP {response.status}): {error_msg}"
                        )

                    # Non-transient error or max retries exceeded
                    raise LuxpowerAPIError(f"API error (HTTP {response.status}): {error_msg}")

                if single_attempt and not (
                    isinstance(json_data, dict) and json_data.get("success") is True
                ):
                    raise LuxpowerAPIError("Reply does not say whether the request succeeded")

                # Metadata travels with this payload, including cache hits and retries.
                # Receipt of cloud JSON does not establish the device measurement day.
                if isinstance(json_data, dict):
                    source_id = url
                    if data is not None and "serialNum" in data:
                        source_id += "?serialNum=" + quote(str(data["serialNum"]), safe="")
                    json_data = _HTTPResponse(
                        json_data, source_id=source_id, acquired_at=_utc_now()
                    )

                # Cache successful response
                if cache_key and cache_endpoint:
                    self._cache_response(cache_key, json_data)

                self._handle_request_success()
                return json_data

        except aiohttp.ContentTypeError as err:
            # Session expired and API returned HTML login page instead of JSON
            _raise_if_session_closed(session, err)
            self._handle_request_error(err)
            if single_attempt:
                raise LuxpowerAPIError(f"Reply is not JSON (HTTP {err.status})") from err
            _LOGGER.warning(
                "Got HTML response instead of JSON (session expired), attempting to re-authenticate"
            )
            return await self._retry_request_after_authentication(
                authentication_generation,
                method,
                endpoint,
                data=data,
                cache_key=cache_key,
                cache_endpoint=cache_endpoint,
                retry_count=_retry_count,
            )

        except aiohttp.ClientResponseError as err:
            _raise_if_session_closed(session, err)
            self._handle_request_error(err)
            if err.status == 429 and err.headers:
                retry_raw = err.headers.get("Retry-After")
                if retry_raw is not None:
                    try:
                        retry_s = max(5.0, min(300.0, float(str(retry_raw).strip())))
                        self._current_backoff_delay = max(self._current_backoff_delay, retry_s)
                    except ValueError:
                        pass
            if err.status == HTTP_UNAUTHORIZED and not single_attempt:
                # Session expired - try to re-authenticate once
                _LOGGER.warning("Got 401 Unauthorized, attempting to re-authenticate")
                return await self._retry_request_after_authentication(
                    authentication_generation,
                    method,
                    endpoint,
                    data=data,
                    cache_key=cache_key,
                    cache_endpoint=cache_endpoint,
                    retry_count=_retry_count,
                )
            raise LuxpowerAPIError(f"HTTP {err.status}: {err.message}") from err

        except _RedirectError as err:
            if single_attempt:
                raise
            _raise_if_session_closed(session, err)
            self._handle_request_error(err)
            # A login page at another scheme or port still means an expired session.
            # Log in again at the configured address; nothing goes to the other one.
            if (
                err.to_login_page
                and not self._reactive_authentication_replay.get()
                and self._authentication_task is not asyncio.current_task()
            ):
                return await self._retry_request_after_authentication(
                    authentication_generation,
                    method,
                    endpoint,
                    data=data,
                    cache_key=cache_key,
                    cache_endpoint=cache_endpoint,
                    retry_count=_retry_count,
                )
            raise

        except LuxpowerAPIError:
            # Re-raise our own exceptions (from transient error handling, etc)
            raise

        except LuxpowerSessionClosedError:
            # From a nested transient-retry replay; already classified.
            raise

        except Exception as err:
            if _session_is_closed(session):
                # The session was closed while this request was in flight (e.g.
                # client.close() during an integration reload). aiohttp then fails
                # with ClientConnectionError, RuntimeError or an AttributeError on
                # its released connector (#442). This is shutdown, not an API
                # failure: do not arm the backoff or report it as a request error.
                _LOGGER.debug("API %s %s aborted: HTTP session closed (%r)", method, endpoint, err)
                _raise_if_session_closed(session, err)
            self._handle_request_error(err)
            if isinstance(err, aiohttp.ClientError):
                raise LuxpowerConnectionError(f"Connection error: {err}") from err
            raise LuxpowerAPIError(f"Unexpected error: {err}") from err

    async def _retry_request_after_authentication(
        self,
        observed_generation: int,
        method: str,
        endpoint: str,
        *,
        data: dict[str, Any] | None,
        cache_key: str | None,
        cache_endpoint: str | None,
        retry_count: int,
    ) -> dict[str, Any]:
        """Log in again and replay one request, once.

        Raises:
            LuxpowerAuthError: If the credentials or the new session are rejected
            LuxpowerConnectionError: For any other failure, so that a caller such
                as Home Assistant tries again and does not ask for credentials (#70)
        """
        try:
            return await self._renew_authentication_and_replay(
                observed_generation,
                method,
                endpoint,
                data=data,
                cache_key=cache_key,
                cache_endpoint=cache_endpoint,
                retry_count=retry_count,
            )
        except LuxpowerAuthError:
            _LOGGER.error("Re-authentication failed: invalid credentials")
            raise
        except LuxpowerConnectionError as err:
            _LOGGER.warning("Re-authentication failed due to connection issue: %s", err)
            raise
        except Exception as err:
            _LOGGER.error("Re-authentication failed unexpectedly: %s", err)
            raise LuxpowerConnectionError(f"Re-authentication failed: {err}") from err

    async def _renew_authentication_and_replay(
        self,
        observed_generation: int,
        method: str,
        endpoint: str,
        *,
        data: dict[str, Any] | None,
        cache_key: str | None,
        cache_endpoint: str | None,
        retry_count: int,
    ) -> dict[str, Any]:
        """Renew once and replay one request without changing its public signature."""
        if self._reactive_authentication_replay.get():
            raise LuxpowerAuthError("Session remained unauthorized after re-authentication")

        await self._renew_authentication(observed_generation)
        _LOGGER.debug("Re-authentication successful, retrying request")
        replay_token = self._reactive_authentication_replay.set(True)
        try:
            return await self._request(
                method,
                endpoint,
                data=data,
                cache_key=cache_key,
                cache_endpoint=cache_endpoint,
                _retry_count=retry_count,
            )
        finally:
            self._reactive_authentication_replay.reset(replay_token)

    # Authentication

    async def login(self, _retry_count: int = 0) -> LoginResponse:
        """Authenticate through the client-wide single-flight task.

        Concurrent direct calls, proactive expiry checks, and reactive recovery all
        share the same task and advance the authentication generation exactly once.
        ``_retry_count`` remains accepted for backward compatibility as an internal
        connection-retry offset.
        """
        if self._authentication_task is asyncio.current_task():
            return await self._login_raw(_retry_count)

        response = await self._renew_authentication(authentication_retry_count=_retry_count)
        assert response is not None
        return response

    async def _login_raw(self, _retry_count: int = 0) -> LoginResponse:
        """Perform authentication with bounded connection retries.

        This method includes automatic retry logic for transient failures
        (network issues, temporary server errors) with exponential backoff.
        This allows recovery from temporary issues without requiring manual
        user intervention (fixes issue #70).

        Args:
            _retry_count: Internal retry counter (do not set manually)

        Returns:
            LoginResponse: Login response with user and plant information

        Raises:
            LuxpowerAuthError: If authentication fails due to invalid credentials
            LuxpowerConnectionError: If connection fails after all retries
        """
        _LOGGER.debug(
            "Logging in as %s (attempt %d/%d)",
            self.username,
            _retry_count + 1,
            MAX_LOGIN_RETRIES,
        )

        data = {
            "account": self.username,
            "password": self.password,
            "language": "ENGLISH",
        }

        try:
            response = await self._request("POST", "/WManage/api/login", data=data)
            login_data = LoginResponse.model_validate(response)

            # Store session info (session cookie is automatically handled by aiohttp)
            self._session_expires = datetime.now() + timedelta(hours=2)
            self._user_id = login_data.userId
            self._user_role = login_data.role.value if login_data.role else None
            _LOGGER.debug(
                "Login successful (role=%s), session expires at %s",
                self._user_role,
                self._session_expires,
            )

            # Detect account level from endUser field
            await self._detect_account_level()

            # The session cookie lives in this session: never report a login as
            # successful once it has been closed (#442).
            if self._session is not None:
                _raise_if_session_closed(self._session)

            return login_data

        except LuxpowerAuthError:
            # True authentication failure (wrong password, account locked)
            # Don't retry - re-raise immediately
            raise

        except LuxpowerAPIError:
            # API-level error (not transient) - don't retry
            raise

        except LuxpowerSessionClosedError:
            # The HTTP session is closed (client shutting down) - retrying cannot help
            raise

        except LuxpowerConnectionError as err:
            # Transient connection issue - retry with backoff
            if _retry_count < MAX_LOGIN_RETRIES - 1:
                delay = self._backoff_config["base_delay"] * (2**_retry_count)
                _LOGGER.warning(
                    "Login failed due to connection error (attempt %d/%d): %s. "
                    "Retrying in %.1f seconds...",
                    _retry_count + 1,
                    MAX_LOGIN_RETRIES,
                    err,
                    delay,
                )
                await asyncio.sleep(delay)
                return await self._login_raw(_retry_count=_retry_count + 1)
            # Max retries exceeded
            _LOGGER.error(
                "Login failed after %d attempts due to connection errors: %s",
                MAX_LOGIN_RETRIES,
                err,
            )
            raise

    async def _ensure_authenticated(self) -> None:
        """Ensure we have a valid session, re-authenticating if needed."""
        if not self._session_expires or datetime.now() >= self._session_expires:
            _LOGGER.debug("Session expired or missing, re-authenticating")
            await self._renew_authentication()

    async def _renew_authentication(
        self,
        observed_generation: int | None = None,
        *,
        authentication_retry_count: int = 0,
    ) -> LoginResponse | None:
        """Force one shared renewal unless a stale response predates a completed one."""
        if self._authentication_closing:
            raise LuxpowerConnectionError("Cannot authenticate while client is closing")

        if (
            observed_generation is not None
            and observed_generation != self._authentication_generation
        ):
            return None

        task = self._authentication_task
        if task is None:
            task = asyncio.create_task(
                self._login_and_advance_authentication(authentication_retry_count)
            )
            self._authentication_task = task
            task.add_done_callback(self._authentication_task_done)
        elif task is asyncio.current_task():
            raise LuxpowerAuthError("Session was rejected while authentication was in progress")

        return await asyncio.shield(task)

    async def _login_and_advance_authentication(
        self, authentication_retry_count: int = 0
    ) -> LoginResponse:
        """Run one owned login and advance the cookie generation on success."""
        response = await self.login(_retry_count=authentication_retry_count)
        self._authentication_generation += 1
        return response

    def _authentication_task_done(self, task: asyncio.Task[LoginResponse]) -> None:
        """Clear a completed shared login and consume an unobserved failure."""
        if self._authentication_task is task:
            self._authentication_task = None
        if not task.cancelled():
            task.exception()

    @property
    def is_installer_role(self) -> bool:
        """Check if the logged-in user has an installer role.

        Installer roles (INSTALLER, I_ASSISTANT) use different API endpoints
        for plant listing than viewer/admin roles.

        Returns:
            True if user has an installer role, False otherwise.
        """
        return self._user_role in ("INSTALLER", "I_ASSISTANT")

    async def _detect_account_level(self) -> None:
        """Detect account permission level from device list endUser field.

        This checks the endUser field from the first available device to determine
        the account type. The detection is done once after login and cached.

        Account levels:
        - "guest": Read-only access, parameter read/write blocked
        - "viewer" or username: Limited access, control operations may be blocked
        - "installer": Full access to all operations

        Note:
            If endUser is a username (not "guest"), we classify it as "viewer/operator"
            level since it's neither guest nor installer. This may indicate limited
            control permissions.
        """
        if self._account_level is not None:
            return  # Already detected

        try:
            # Get plants to find a valid plant ID
            plants_response = await self.api.plants.get_plants()
            if not plants_response.rows:
                _LOGGER.warning("No plants found, cannot detect account level")
                return

            # Get devices for first plant
            devices_response = await self.api.devices.get_devices(plants_response.rows[0].plantId)
            if not devices_response.rows:
                _LOGGER.warning("No devices found, cannot detect account level")
                return

            # Check endUser field from first device and user role
            end_user = devices_response.rows[0].endUser
            if end_user == "guest":
                self._account_level = "guest"
            elif self.is_installer_role or (end_user and "installer" in end_user.lower()):
                # User role or endUser indicates installer
                self._account_level = "installer"
            elif end_user and end_user != "":
                # Has endUser value but not guest or installer - likely viewer/operator
                self._account_level = "viewer"
            else:
                # No endUser field or empty - assume owner (backward compatibility)
                self._account_level = "owner"

            _LOGGER.debug(
                "Detected account level: %s (endUser=%s, role=%s)",
                self._account_level,
                end_user,
                self._user_role,
            )

        except LuxpowerSessionClosedError:
            # Shutdown, not a detection failure: login must not report success
            # on a session that is already closed (#442).
            raise
        except Exception as err:
            _LOGGER.warning("Failed to detect account level: %s", err)
