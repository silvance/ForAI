"""Request-level protections for a service that listens on loopback.

* Host allow-list - defeats DNS rebinding (a hostile name resolving to 127.0.0.1).
* Origin check on state-changing requests - a web page from another origin, open in the
  examiner's browser, cannot drive the API.
* No CORS headers are ever sent, and a strict Content-Security-Policy keeps the UI from
  loading or contacting anything but this server.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any
from urllib.parse import urlsplit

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


REQUEST_HEADER = "x-forai-request"  # see RequestGuard: required on state-changing requests
_HOST_RE = re.compile(r"(?P<host>\[[0-9a-f:.]+\]|[a-z0-9.-]+)(?::(?P<port>[0-9]{1,5}))?")

log = logging.getLogger("forai.security")


def _host_only(value: str) -> str | None:
    """The host part of a Host header, or None if the header is not ``host[:port]``."""
    match = _HOST_RE.fullmatch(value.strip().lower())
    return match.group("host") if match else None


class RequestGuard:
    def __init__(self, app: Any, allowed_hosts: tuple[str, ...]):
        self.app = app
        self.allowed = {h.lower() for h in allowed_hosts}

    async def _reject(self, send: Send, status: int, message: str, code: str = "request_rejected") -> None:
        body = json.dumps({"error": {"code": code, "message": message}}).encode()
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json"),
                                (b"content-length", str(len(body)).encode()),
                                (b"cache-control", b"no-store"), *_HEADERS]})
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers: dict[str, str] = {}
        repeated = False
        for key, value in scope["headers"]:
            name = key.decode("latin-1").lower()
            repeated = repeated or (name in headers and name in ("host", "origin"))
            headers[name] = value.decode("latin-1")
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
        started = False

        async def send_with_headers(message: MutableMapping[str, Any]) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                extra = list(_HEADERS)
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
            await self._reject(send, 500, "internal error; see the application log", code="internal")
