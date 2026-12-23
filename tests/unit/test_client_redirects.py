"""Redirects, against real local servers: nothing may reach another scheme, host or port.

aiohttp follows any redirect by default and repeats the body on a 307 or 308, so a
login's password would go to whatever address the configured server names.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import ClientResponse, web
from aiohttp.test_utils import TestServer
from yarl import URL

from pylxpweb import LuxpowerClient
from pylxpweb.client import _redirect_target
from pylxpweb.exceptions import (
    LuxpowerAPIError,
    LuxpowerAuthError,
    LuxpowerConnectionError,
    LuxpowerError,
    LuxpowerSessionClosedError,
)

STATUSES = [301, 302, 303, 307, 308]
LOGIN = "/WManage/api/login"
LOGIN_PAGE = "/WManage/web/login"
RUNTIME = "/WManage/api/inverter/getInverterRuntime"
WRITE = "/WManage/web/maintain/remoteSet/write"
SAMPLES = Path(__file__).parents[1] / "samples"

Reply = Callable[[web.Request], Awaitable[web.StreamResponse] | web.StreamResponse]


@dataclass
class Portal:
    """A server that records what arrives and answers per path."""

    server: TestServer
    replies: dict[str, Reply] = field(default_factory=dict)
    seen: list[tuple[str, str, str]] = field(default_factory=list)

    @property
    def url(self) -> str:
        return str(self.server.make_url("")).rstrip("/")

    def paths(self) -> list[str]:
        return [path for _, path, _ in self.seen]


async def _start() -> Portal:
    app = web.Application()
    portal = Portal(TestServer(app))

    async def handle(request: web.Request) -> web.StreamResponse:
        portal.seen.append((request.method, request.path, await request.text()))
        reply = portal.replies.get(request.path)
        if reply is None:
            return web.json_response({"success": True, "rows": []})
        result = reply(request)
        return result if isinstance(result, web.StreamResponse) else await result

    app.router.add_route("*", "/{path:.*}", handle)
    await portal.server.start_server()
    return portal


def _redirect(status: int, location: str) -> Reply:
    return lambda _: web.Response(status=status, headers={"Location": location})


@pytest.fixture
async def portal() -> AsyncIterator[Portal]:
    portal = await _start()
    portal.replies[LOGIN] = lambda _: web.json_response(
        json.loads((SAMPLES / "login.json").read_text())
    )
    yield portal
    await portal.server.close()


@pytest.fixture
async def other() -> AsyncIterator[Portal]:
    """A second address. Whatever it is sent has left the configured server."""
    portal = await _start()
    yield portal
    await portal.server.close()


@pytest.fixture
async def client(portal: Portal) -> AsyncIterator[LuxpowerClient]:
    client = LuxpowerClient("demo-user", "demo-pass", base_url=portal.url)
    client._account_level = "owner"  # No device requests after a login.
    client._backoff_config["base_delay"] = 0.0
    client._backoff_config["jitter"] = 0.0
    yield client
    await client.close()


@pytest.mark.parametrize("status", STATUSES)
class TestOtherAddress:
    async def test_login(
        self, client: LuxpowerClient, portal: Portal, other: Portal, status: int
    ) -> None:
        portal.replies[LOGIN] = _redirect(status, f"{other.url}{LOGIN}?token=secret-query")
        with pytest.raises(LuxpowerAPIError, match=f"redirects to {other.url}\\.") as err:
            await client.login()
        assert not isinstance(err.value, LuxpowerAuthError)
        assert "secret" not in str(err.value)
        assert "base URL" in str(err.value)
        assert portal.paths() == [LOGIN]
        assert other.seen == []

    async def test_request(
        self,
        client: LuxpowerClient,
        portal: Portal,
        other: Portal,
        status: int,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        location = f"{other.url}/x?token=secret-query".replace("//", "//name:secret-pass@", 1)
        portal.replies[RUNTIME] = _redirect(status, location)
        with (
            caplog.at_level(logging.DEBUG),
            pytest.raises(LuxpowerAPIError, match=f"redirects to {other.url}\\.") as err,
        ):
            await client._request("POST", RUNTIME, data={"serialNum": "1234567890"})
        assert "secret" not in str(err.value) + caplog.text
        assert client._consecutive_errors == 1
        assert portal.paths() == [RUNTIME]
        assert other.seen == []

    async def test_login_after_an_expired_session(
        self, client: LuxpowerClient, portal: Portal, other: Portal, status: int
    ) -> None:
        portal.replies[RUNTIME] = lambda _: web.Response(status=401)
        portal.replies[LOGIN] = _redirect(status, other.url + LOGIN)
        # Not LuxpowerAuthError: Home Assistant would ask for new credentials.
        with pytest.raises(LuxpowerConnectionError, match=f"redirects to {other.url}\\."):
            await client._request("POST", RUNTIME, data={"serialNum": "1234567890"})
        assert portal.paths() == [RUNTIME, LOGIN]
        assert other.seen == []

    async def test_export(
        self, client: LuxpowerClient, portal: Portal, other: Portal, status: int
    ) -> None:
        client._ensure_authenticated = AsyncMock()  # type: ignore[method-assign]
        path = "/WManage/web/analyze/data/export/1234567890/2026-01-01"
        portal.replies[path] = _redirect(status, other.url + path)
        with pytest.raises(LuxpowerAPIError, match="redirects to"):
            await client.export.export_data("1234567890", "2026-01-01")
        assert portal.paths() == [path]
        assert other.seen == []

    @pytest.mark.parametrize("step", ["region", "country"])
    async def test_locale_lookup(
        self, client: LuxpowerClient, portal: Portal, other: Portal, status: int, step: str
    ) -> None:
        portal.replies["/WManage/locale/region"] = lambda _: web.json_response(
            [{"value": "EUROPE", "text": "Europe"}]
        )
        portal.replies[f"/WManage/locale/{step}"] = _redirect(status, other.url)
        with pytest.raises(LuxpowerAPIError, match="redirects to"):
            await client.plants._fetch_country_location_from_api("Nowhere")
        assert portal.paths()[-1] == f"/WManage/locale/{step}"
        assert other.seen == []

    async def test_second_redirect(
        self, client: LuxpowerClient, portal: Portal, other: Portal, status: int
    ) -> None:
        portal.replies[LOGIN] = _redirect(status, "/moved")
        portal.replies["/moved"] = _redirect(status, other.url + LOGIN)
        with pytest.raises(LuxpowerAPIError, match="redirects to"):
            await client.login()
        assert portal.paths() == [LOGIN, "/moved"]
        assert other.seen == []

    async def test_single_attempt(
        self, client: LuxpowerClient, portal: Portal, other: Portal, status: int
    ) -> None:
        # Even to the login page: a write that is sent once is never repeated.
        portal.replies[RUNTIME] = _redirect(status, other.url + LOGIN_PAGE)
        with pytest.raises(LuxpowerAPIError, match="redirects to"):
            await client._request("POST", RUNTIME, single_attempt=True)
        assert portal.paths() == [RUNTIME]
        assert client._consecutive_errors == 0
        assert other.seen == []


@pytest.mark.parametrize("absolute", [False, True], ids=["relative", "absolute"])
@pytest.mark.parametrize("status", STATUSES)
class TestSameAddress:
    """Followed as aiohttp does: 301, 302 and 303 as GET, 307 and 308 with the body."""

    async def test_login(
        self, client: LuxpowerClient, portal: Portal, status: int, absolute: bool
    ) -> None:
        portal.replies["/moved"] = portal.replies[LOGIN]
        portal.replies[LOGIN] = _redirect(status, (portal.url if absolute else "") + "/moved")
        await client.login()
        body = portal.seen[0][2]
        assert "demo-pass" in body
        kept = status in (307, 308)
        assert portal.seen[1] == ("POST" if kept else "GET", "/moved", body if kept else "")

    async def test_request(
        self, client: LuxpowerClient, portal: Portal, status: int, absolute: bool
    ) -> None:
        portal.replies[RUNTIME] = _redirect(status, (portal.url if absolute else "") + "/moved")
        await client._request("POST", RUNTIME, data={"serialNum": "1234567890"})
        kept = status in (307, 308)
        assert portal.seen[1:] == [
            ("POST", "/moved", "serialNum=1234567890") if kept else ("GET", "/moved", "")
        ]


class TestExpiredSession:
    """The portals answer a request without a valid session with a 302 to the login page."""

    @pytest.mark.parametrize("elsewhere", [False, True], ids=["same", "other"])
    async def test_logs_in_again_at_the_configured_address(
        self, client: LuxpowerClient, portal: Portal, other: Portal, elsewhere: bool
    ) -> None:
        # Behind a proxy the page can be named with another scheme or port.
        page = (other.url if elsewhere else "") + LOGIN_PAGE

        def runtime(_: web.Request) -> web.Response:
            if LOGIN not in portal.paths():
                return web.Response(status=302, headers={"Location": page})
            return web.json_response({"success": True, "value": 1})

        portal.replies[RUNTIME] = runtime
        portal.replies[LOGIN_PAGE] = lambda _: web.Response(
            text="<html></html>", content_type="text/html"
        )
        reply = await client._request("POST", RUNTIME, data={"serialNum": "1234567890"})
        assert reply["value"] == 1
        assert portal.paths().count(LOGIN) == 1
        assert portal.paths().count(RUNTIME) == 2
        assert other.seen == []

    async def test_gives_up_after_one_login(
        self, client: LuxpowerClient, portal: Portal, other: Portal
    ) -> None:
        portal.replies[RUNTIME] = _redirect(302, f"{other.url}{LOGIN_PAGE};jsessionid=1")
        with pytest.raises(LuxpowerConnectionError, match="redirects to"):
            await client._request("POST", RUNTIME)
        assert portal.paths() == [RUNTIME, LOGIN, RUNTIME]
        assert other.seen == []

    @pytest.mark.parametrize("busy", [0, 1, 2, 3])
    @pytest.mark.parametrize("login_works", [True, False])
    async def test_transient_retries_do_not_repeat_the_login_or_the_write(
        self, client: LuxpowerClient, portal: Portal, other: Portal, busy: int, login_works: bool
    ) -> None:
        def write(_: web.Request) -> web.Response:
            if portal.paths().count(WRITE) <= busy:
                return web.json_response({"success": False, "msg": "DATAFRAME_TIMEOUT"})
            return web.Response(status=302, headers={"Location": other.url + LOGIN_PAGE})

        portal.replies[WRITE] = write
        if not login_works:
            portal.replies[LOGIN] = _redirect(302, other.url + LOGIN_PAGE)
        with pytest.raises(LuxpowerError, match=f"redirects to {other.url}\\."):
            await client._request("POST", WRITE)
        assert portal.paths() == [WRITE] * (busy + 1) + [LOGIN] + [WRITE] * login_works
        assert other.seen == []

    async def test_login_itself_sent_to_a_login_page_elsewhere(
        self, client: LuxpowerClient, portal: Portal, other: Portal
    ) -> None:
        portal.replies[LOGIN] = _redirect(302, other.url + LOGIN_PAGE)
        with pytest.raises(LuxpowerAPIError, match="redirects to"):
            await client.login()
        assert portal.paths() == [LOGIN]
        assert other.seen == []


async def test_redirect_loop_ends(client: LuxpowerClient, portal: Portal) -> None:
    portal.replies[RUNTIME] = _redirect(307, RUNTIME)
    with pytest.raises(LuxpowerAPIError, match="redirects too often"):
        await client._request("POST", RUNTIME)
    assert len(portal.seen) == 10


async def test_redirects_share_one_time_limit(portal: Portal) -> None:
    async def slow(_: web.Request) -> web.Response:
        await asyncio.sleep(0.6)
        return web.Response(status=307, headers={"Location": RUNTIME})

    portal.replies[RUNTIME] = slow
    client = LuxpowerClient("demo-user", "demo-pass", base_url=portal.url, timeout=1)
    with pytest.raises(LuxpowerAPIError):
        await client._request("POST", RUNTIME)
    await client.close()
    assert len(portal.seen) == 2


async def test_session_closed_during_a_refused_redirect() -> None:
    """Shutdown is not an API failure and must not start a new login (#442)."""
    session = Mock(closed=False)
    reply = AsyncMock()
    reply.__aenter__.return_value = Mock(
        status=302, headers={"Location": "http://other.example" + LOGIN_PAGE}
    )

    async def leave(*_: object) -> None:
        session.closed = True

    reply.__aexit__.side_effect = leave
    session.request.return_value = reply
    client = LuxpowerClient("demo-user", "demo-pass", session=session)
    with pytest.raises(LuxpowerSessionClosedError):
        await client._request("POST", RUNTIME)
    assert session.request.call_count == 1
    assert client._consecutive_errors == 0


async def test_closing_the_client_stops_a_country_lookup(
    client: LuxpowerClient, portal: Portal
) -> None:
    """Closed between two of its requests, the lookup must not open a new session (#442)."""
    portal.replies["/WManage/locale/region"] = lambda _: web.json_response(
        [{"value": "EUROPE", "text": "Europe"}]
    )
    send = client._send

    @asynccontextmanager
    async def send_then_close(*args: Any, **kwargs: Any) -> AsyncIterator[ClientResponse]:
        async with send(*args, **kwargs) as response:
            yield response
        await client.close()

    client._send = send_then_close  # type: ignore[method-assign]
    with pytest.raises(LuxpowerSessionClosedError):
        await client.plants._fetch_country_location_from_api("Nowhere")
    assert client._session is not None and client._session.closed
    assert portal.paths() == ["/WManage/locale/region"]


async def test_password_in_the_base_url_stays_on_that_server(portal: Portal) -> None:
    credentials: list[str | None] = []

    def moved(request: web.Request) -> web.Response:
        credentials.append(request.headers.get("Authorization"))
        return web.json_response({"success": True})

    # yarl keeps them for a relative address, not for an absolute one.
    portal.replies[RUNTIME] = _redirect(307, portal.url + "/moved")
    portal.replies["/moved"] = moved
    client = LuxpowerClient(
        "demo-user", "demo-pass", base_url=portal.url.replace("//", "//proxy:proxy-pass@")
    )
    await client._request("POST", RUNTIME)
    await client.close()
    assert credentials[0] is not None


@pytest.mark.parametrize(
    ("location", "shown"),
    [
        ("http://portal.example/x", "to http://portal.example."),
        ("http://portal.example:443/x", "to http://portal.example:443."),
        ("https://portal.example:8443/x", "to https://portal.example:8443."),
        ("//other.example/x", "to https://other.example."),
        ("https://portal.example@other.example/x?q=secret#secret", "to https://other.example."),
        ("https://name:secret@[2001:db8::1]/", "to https://[2001:db8::1]."),
        ("ftp://portal.example/", "to ftp://portal.example."),
        ("mailto:secret@other.example", "to an address without a host."),
        ("https://other.example /secret", "to an invalid address"),
        ("https://other.example:99999/secret", "to an invalid address"),
        ("http://[secret/", "to an invalid address"),
        ("//[::1]@", "to an "),  # The reason depends on the version of yarl.
    ],
)
def test_refused_targets(location: str, shown: str) -> None:
    with pytest.raises(LuxpowerAPIError) as err:
        _redirect_target(URL("https://name:secret@portal.example/WManage/api/login"), location)
    assert "The server at https://portal.example redirects" in str(err.value)
    assert shown in str(err.value)
    assert "secret" not in str(err.value)


@pytest.mark.parametrize(
    "location", ["/x", "https://portal.example/x", "https://PORTAL.example:443/x"]
)
def test_allowed_targets(location: str) -> None:
    source = URL("https://portal.example/WManage/api/login")
    assert str(_redirect_target(source, location)) == "https://portal.example/x"
