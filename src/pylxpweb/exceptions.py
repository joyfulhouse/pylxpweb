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
