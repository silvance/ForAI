"""Request-level protections, for a service that listens on loopback and for one that
several examiners sign in to over a local network.

* Host allow-list - defeats DNS rebinding (a hostile name resolving to 127.0.0.1).
* Origin check on state-changing requests - a web page from another origin, open in the
  examiner's browser, cannot drive the API.
* No CORS headers are ever sent, and a strict Content-Security-Policy keeps the UI from
  loading or contacting anything but this server.
* Nothing is answered to another machine unless accounts are on and the connection is
  HTTPS - however the application was started and whatever address it listens on.
* With accounts switched on: no request to the API without a session, except the few that
  make one. It is decided here, before any route, so that no route can forget it.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any
from urllib.parse import urlsplit

from forai.config import is_loopback

Scope = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[MutableMapping[str, Any]]]
Send = Callable[[MutableMapping[str, Any]], Awaitable[None]]

_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
_CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; font-src 'self'; connect-src 'self'; object-src 'none'; "
        "base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
_HEADERS = [
    (b"content-security-policy", _CSP.encode()),
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
    (b"cross-origin-opener-policy", b"same-origin"),
    (b"cross-origin-resource-policy", b"same-origin"),
]


# What can be asked without a session when accounts are on: whether the server is there,
# the session itself (is there one, sign in, sign out), and the making of the first
# account, which the route allows only from this machine and only while none exists.
_OPEN = {("GET", "/api/health"), ("GET", "/api/session"), ("POST", "/api/session"),
         ("DELETE", "/api/session"), ("POST", "/api/accounts/first")}
# What an open page asks without anybody doing anything does not keep a session from
# idling out: otherwise a workbench left open in a browser would stay signed in for the
# whole day. The page says so of each such request (TIMER_HEADER, frontend/src/api/
# client.ts); of these two it is known without being said. Whoever sends the header can
# only shorten their own session with it.
_BY_ITSELF = {("GET", "/api/status"), ("GET", "/api/session")}
TIMER_HEADER = "x-forai-timer"
SESSION_SCOPE = "forai.session"
# The account a page believes it is used by, and the one its answers are for. Two tabs of
# a browser share one cookie: after another sign-in in one of them, the other would act
# under the new account with what the former one had on the page.
ACCOUNT_HEADER = "x-forai-account"

REQUEST_HEADER = "x-forai-request"  # see RequestGuard: required on state-changing requests
_HOST_RE = re.compile(r"(?P<host>\[[0-9a-f:.]+\]|[a-z0-9.-]+)(?::(?P<port>[0-9]{1,5}))?")

log = logging.getLogger("forai.security")


def _host_only(value: str) -> str | None:
    """The host part of a Host header, or None if the header is not ``host[:port]``."""
    match = _HOST_RE.fullmatch(value.strip().lower())
    return match.group("host") if match else None


def cookie_name(tls: bool) -> str:
    """With HTTPS the name that browsers accept only from this host, over HTTPS, for the
    whole site - a page of another name on the network cannot set it."""
    return "__Host-forai_session" if tls else "forai_session"


def _cookie(header: str, name: str) -> str | None:
    found = [part.strip()[len(name) + 1:] for part in header.split(";")
             if part.strip().startswith(name + "=")]
    return found[0] if len(found) == 1 else None      # sent twice: not taken at all


class RequestGuard:
    def __init__(self, app: Any, allowed_hosts: tuple[str, ...], sessions: Any = None,
                 tls: bool = False):
        self.app = app
        self.allowed = {h.lower() for h in allowed_hosts}
        self.sessions = sessions          # forai.auth.sessions.Sessions when accounts are on
        self.cookie = cookie_name(tls)
        self.headers = [*_HEADERS, (b"strict-transport-security", b"max-age=31536000")] if tls \
            else list(_HEADERS)

    @staticmethod
    def _account(session: Any) -> list[tuple[bytes, bytes]]:
        return [] if session is None else [(ACCOUNT_HEADER.encode(), str(session.account_id).encode())]

    async def _reject(self, send: Send, status: int, message: str, code: str = "request_rejected",
                      session: Any = None) -> None:
        body = json.dumps({"error": {"code": code, "message": message}}).encode()
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json"),
                                (b"content-length", str(len(body)).encode()),
                                (b"cache-control", b"no-store"), *self.headers,
                                *self._account(session)]})
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers: dict[str, str] = {}
        cookies: list[str] = []
        repeated = False
        for key, value in scope["headers"]:
            name = key.decode("latin-1").lower()
            repeated = repeated or (name in headers and name in ("host", "origin"))
            headers[name] = value.decode("latin-1")
            if name == "cookie":
                cookies.append(headers[name])
        client = scope.get("client")
        if not is_loopback(client[0] if client else "") and (
                self.sessions is None or scope.get("scheme") != "https"):
            await self._reject(send, 403, "this workbench answers only on the machine it runs on: for "
                               "use over a network it needs accounts and HTTPS",
                               code="network_not_permitted")
            return
        host = headers.get("host", "").strip().lower()
        if repeated or _host_only(host) not in self.allowed:
            await self._reject(send, 400, "unexpected Host header")
            return
        if scope["method"] not in _SAFE_METHODS:
            origin = headers.get("origin")
            if origin is not None:
                # Exactly scheme://host[:port] of this server; "null", other schemes and
                # anything with a path, user name or query are refused.
                parts = urlsplit(origin)
                if parts.scheme not in ("http", "https") or parts.netloc.lower() != host or (
                        origin.strip().lower() != f"{parts.scheme}://{host}"):
                    await self._reject(send, 403, "cross-origin request refused")
                    return
            if headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none"):
                await self._reject(send, 403, "cross-site request refused")
                return
            # A page from another origin cannot add a custom header without a CORS preflight,
            # and this server never answers one. Protects browsers that omit Origin.
            if REQUEST_HEADER not in headers:
                await self._reject(send, 403, f"state-changing requests must carry the "
                                              f"{REQUEST_HEADER} header")
                return

        is_api = scope["path"].startswith("/api/")
        session = None
        counted = False
        if self.sessions is not None:
            counted = headers.get(TIMER_HEADER) != "1" and (scope["method"], scope["path"]) not in _BY_ITSELF
            session = self.sessions.find(_cookie("; ".join(cookies), self.cookie), used=counted,
                                         running=counted)
        try:
            await self._answer(scope, receive, send, headers, session, is_api)
        finally:
            if session is not None and counted:
                self.sessions.finished(session)

    async def _answer(self, scope: Scope, receive: Receive, send: Send, headers: dict[str, str],
                      session: Any, is_api: bool) -> None:
        if self.sessions is not None:
            scope[SESSION_SCOPE] = session
            if is_api and (scope["method"], scope["path"]) not in _OPEN:
                if session is None:
                    await self._reject(send, 401, "sign in first", code="sign_in_required")
                    return
                if headers.get(ACCOUNT_HEADER, str(session.account_id)) != str(session.account_id):
                    await self._reject(send, 409, "another account is signed in in this browser now; "
                                       "nothing was done", code="account_changed", session=session)
                    return
                if session.must_change_password and not scope["path"].startswith("/api/session"):
                    await self._reject(send, 403, "choose a password of your own first",
                                       code="password_change_required", session=session)
                    return
        started = False

        async def send_with_headers(message: MutableMapping[str, Any]) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                extra = [*self.headers, *self._account(scope.get(SESSION_SCOPE))]
                if is_api:
                    extra.append((b"cache-control", b"no-store"))
                message["headers"] = [*message.get("headers", []), *extra]
            await send(message)

        try:
            await self.app(scope, receive, send_with_headers)
        except Exception:
            # Without this the framework's own error page would go out with none of the
            # headers above. Details stay in the log, not in the response.
            log.exception("unhandled error for %s %s", scope["method"], scope["path"])
            if started:
                raise
            await self._reject(send, 500, "internal error; see the application log", code="internal",
                               session=session)
