"""Which inference endpoints the application is allowed to contact.

Loopback is always allowed. Private-network addresses require ``allow_lan_inference``
and anything else requires ``allow_public_inference``; both are configuration-file
settings that cannot be changed from the UI. Cloud inference is therefore off by default.
"""

from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import urlsplit

from forai.errors import AppError


class EndpointRejected(AppError):
    status_code = 422
    code = "endpoint_rejected"


@dataclass(frozen=True)
class Endpoint:
    url: str
    host: str
    port: int
    network: str  # 'loopback' | 'private' | 'public'


def _classify(address: str) -> str:
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if ip.is_loopback:  # checked first: ::1 also lies inside an IETF "reserved" block
        return "loopback"
    if ip.is_unspecified or ip.is_multicast or ip.is_reserved:
        raise EndpointRejected(f"address {address} is not a usable inference endpoint")
    if ip.is_private or ip.is_link_local:
        return "private"
    return "public"


def check_endpoint(url: str, *, allow_lan: bool, allow_public: bool) -> Endpoint:
    try:
        parts = urlsplit(url)
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError as exc:
        raise EndpointRejected("endpoint URL is not valid") from exc
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise EndpointRejected("endpoint URL must start with http:// or https:// and name a host")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise EndpointRejected("endpoint URL must not contain credentials, a query or a fragment")
    host = parts.hostname
    try:
        networks = {_classify(host)}
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise EndpointRejected(f"host {host!r} cannot be resolved") from exc
        networks = {_classify(info[4][0].split("%")[0]) for info in infos}
        if not networks:
            raise EndpointRejected(f"host {host!r} cannot be resolved") from None
    network = "public" if "public" in networks else "private" if "private" in networks else "loopback"
    if network == "private" and not allow_lan:
        raise EndpointRejected(
            "this endpoint is on a private network. Only loopback endpoints are allowed unless "
            "allow_lan_inference is enabled in the configuration file."
        )
    if network == "public" and not allow_public:
        raise EndpointRejected(
            "this endpoint is on a public network. Cloud or internet inference is disabled; "
            "case data must stay on local or isolated systems."
        )
    return Endpoint(url=url.rstrip("/"), host=host, port=port, network=network)
