"""Exceptions for Luxpower/EG4 API client."""

from __future__ import annotations


class LuxpowerError(Exception):
    """Base exception for all Luxpower errors."""


class LuxpowerAuthError(LuxpowerError):
    """Raised when authentication fails."""


class LuxpowerConnectionError(LuxpowerError):
    """Raised when connection to the API fails."""


class LuxpowerAPIError(LuxpowerError):
    """Raised when the API returns an error response."""


class LuxpowerAPIBlockedError(LuxpowerAPIError):
    """Raised when the portal refuses a request with ``apiBlocked``.

    The portal returns HTTP 200 with ``{"success": false, "msg": "apiBlocked"}``
    when the account may not perform the operation (for example remote
    parameter reads from a viewer-level account). It is a subclass of
    :class:`LuxpowerAPIError`, so existing handlers keep catching it; callers
    that need to stop retrying can catch it specifically.
    """


class LuxpowerDeviceError(LuxpowerError):
    """Raised when there's an issue with device operations."""


class LuxpowerDeviceOfflineError(LuxpowerDeviceError):
    """Raised when a device is offline or unreachable."""


class LuxpowerSessionClosedError(LuxpowerConnectionError):
    """Raised when a request is issued on, or races, a closed HTTP session.

    Typically seen while the client (or the caller-owned ``aiohttp`` session)
    is being shut down, for example during a Home Assistant config-entry
    reload. It is not a transient API failure, so the client does not retry it
    or arm its request backoff. It is a subclass of
    :class:`LuxpowerConnectionError`, so existing handlers keep catching it.
    """


class WrongDeviceKindError(ValueError):
    """Raised when a named write belongs only to the other kind of device.

    The kinds are inverter and GridBOSS, see :mod:`pylxpweb.device_kind`. Nothing
    was sent. The name is wrong for this device on every route, so a caller that
    has a second route, such as the cloud after a local write, must not try it
    there. It is a ``ValueError``, like the error for an unknown parameter name.
    """
