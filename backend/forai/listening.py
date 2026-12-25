"""The address the server listens on: taken before anything else is done, and asked, before
a browser is opened there, whether it is this server that answers.

The only connection made here goes to the address this server itself listens on, and
carries nothing but the question.
"""

from __future__ import annotations

import errno
import http.client
import json
import os
import socket
import ssl

from forai.config import said

SET_ANOTHER_PORT = "set another port (port in forai.toml, or the variable FORAI_PORT)"


class CannotListen(RuntimeError):
    """Why the server cannot take its address, in a sentence, and the exit code for it."""

    def __init__(self, message: str, code: int):
        super().__init__(message)
        self.code = code


def listen(host: str, port: int) -> list[socket.socket]:
    """The sockets the server will answer on, bound and listening, as ``asyncio`` would make
    them. Made here, before the application is, so that a port somebody else uses is found
    before anything in the data directory is touched, and is said in a sentence.

    SO_REUSEADDR is set where it means "also right after the last server ended", and not
    on Windows, where it means "also when another program is listening". There the port is
    asked for exclusively instead (SO_EXCLUSIVEADDRUSE): without that, a server on every
    address of the machine leaves each single address of it to whoever asks for one later.
    Whose answer a browser gets is asked again all the same before one is opened
    (``answers_as``)."""
    name = host.strip().strip("[]")
    host = said(host)
    try:
        found = dict.fromkeys(socket.getaddrinfo(name or None, port, type=socket.SOCK_STREAM,
                                                 flags=socket.AI_PASSIVE))
    except (OSError, UnicodeError) as exc:      # also a name that is none: "a..b", a part too long
        raise CannotListen(f"The address {host} is not known on this machine. Set host to an address of "
                           "this machine, or to 127.0.0.1.", 4) from exc
    sockets: list[socket.socket] = []
    not_here: OSError | None = None
    try:
        for family, kind, protocol, _, address in found:
            try:
                sock = socket.socket(family, kind, protocol)
            except OSError as exc:            # e.g. no IPv6 on this machine
                not_here = exc
                continue
            sockets.append(sock)
            if os.name == "posix":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            elif hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            if family == socket.AF_INET6:
                sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            try:
                sock.bind(address)
            except OSError as exc:
                if exc.errno != errno.EADDRNOTAVAIL:
                    raise
                sockets.remove(sock)
                sock.close()
                not_here = exc
                continue
            sock.listen(2048)
        if not sockets:
            raise CannotListen(f"The address {host} is not one of this machine. Set host to an address of "
                               "this machine, or to 127.0.0.1.", 4) from not_here
        return sockets
    except BaseException as exc:
        for sock in sockets:
            sock.close()
        if not isinstance(exc, OSError):
            raise
        if exc.errno == errno.EADDRINUSE:
            message = (f"Another program is using port {port} on {host}. Close that program, or "
                       f"{SET_ANOTHER_PORT}.")
        elif exc.errno == errno.EACCES:
            message = (f"This machine does not let the workbench use port {port} on {host}: another program "
                       f"holds it, or it is reserved. Close that program, or {SET_ANOTHER_PORT}.")
        else:
            message = (f"Port {port} on {host} cannot be used ({exc.strerror or type(exc).__name__}). "
                       f"Check host, and {SET_ANOTHER_PORT}.")
        raise CannotListen(message, 5) from exc


def answers_as(url: str, started_as: str, allowed_host: str) -> bool:
    """Whether what a browser would reach at this address is the server that was started
    as ``started_as``. The certificate is not checked: it is made for the name examiners
    type, and the question is who answers, which the value shows."""
    secure, _, rest = url.partition("://")
    host, _, port = rest.rstrip("/").rpartition(":")
    try:
        if secure == "https":
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
            connection: http.client.HTTPConnection = http.client.HTTPSConnection(
                host.strip("[]"), int(port), timeout=10, context=context)
        else:
            connection = http.client.HTTPConnection(host.strip("[]"), int(port), timeout=10)
        try:
            connection.request("GET", "/api/health", headers={"Host": allowed_host})
            answer = json.loads(connection.getresponse().read(10_000))
        finally:
            connection.close()
    except (OSError, ValueError, RecursionError, http.client.HTTPException):
        return False
    return isinstance(answer, dict) and answer.get("started_as") == started_as
