"""Resolve the client address used for login throttle keys.

Forwarded headers come from the caller and can be forged. Trust them only when
the direct peer is a configured trusted proxy.
"""

from __future__ import annotations

from collections.abc import Sequence
from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network, ip_address

from starlette.requests import Request

IPAddress = IPv4Address | IPv6Address
IPNetwork = IPv4Network | IPv6Network


def _parse_address(raw: str) -> IPAddress | None:
    """Parse an address token. Accept ``ip``, ``ip:port``, and ``[ipv6]:port``."""
    token = raw.strip()
    if not token:
        return None
    if token.startswith("["):
        end = token.find("]")
        if end == -1:
            return None
        token = token[1:end]
    elif token.count(":") == 1:
        host, _, port = token.partition(":")
        if port.isdigit():
            token = host
    try:
        return ip_address(token)
    except ValueError:
        return None


def _is_trusted(address: IPAddress, trusted_proxies: Sequence[IPNetwork]) -> bool:
    for network in trusted_proxies:
        if address.version == network.version and address in network:
            return True
    return False


def _forwarded_tokens(request: Request) -> list[str]:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")
    real_ip = request.headers.get("x-real-ip")
    if real_ip:
        return [real_ip]
    return []


def resolve_client_ip(request: Request, trusted_proxies: Sequence[IPNetwork]) -> str:
    """Return the client address for throttle keys.

    A direct caller always gets its own peer address, so it cannot change the
    key with headers. When the peer is a trusted proxy, walk the forwarded
    chain from the right and return the first address that is not a trusted
    proxy. Malformed entries stop the walk at the last trusted hop.
    """
    peer_raw = request.client.host if request.client is not None else None
    peer = _parse_address(peer_raw) if peer_raw else None
    if peer is None:
        # Unknown or unparseable peer: fail closed and use it as-is.
        return peer_raw or "unknown"
    if not _is_trusted(peer, trusted_proxies):
        return str(peer)

    current = peer
    for token in reversed(_forwarded_tokens(request)):
        address = _parse_address(token)
        if address is None:
            break
        current = address
        if not _is_trusted(address, trusted_proxies):
            break
    return str(current)
