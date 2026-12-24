# Modified by the Gradus project, 2026.
"""
Network guards for remote MCP servers (SSRF protection).

Two postures, because the two kinds of server carry different trust:

**Deployment servers** (an administrator's ``mcp.json``) keep the original,
permissive rules. A self-hosted deployment legitimately runs MCP servers on
localhost or its own LAN, and the administrator already has host access, so the
guard only has to stop *accidental* dangerous targets: link-local /
cloud-metadata ranges (169.254.0.0/16 — 169.254.169.254 is the classic
credential-theft target — and fe80::/10) plus the 0.0.0.0/8 "this network"
range.

**Self-service servers** (a user's own, ``strict=True``) additionally lose
loopback and private ranges. The request is made by the *app process*, which
holds every provider API key and shares a network with the
sandbox runner; a URL a user supplies must not be able to aim it inward. An explicit
``allow_private_network`` selection can use RFC1918 addresses only for an
origin approved in the administrator-owned registry; metadata and loopback
remain blocked for self-service callers. This
is what makes per-user MCP configuration safe to offer at all.

Validation is deliberately re-run at connect time, not only when a server is
saved: a check that happens once at save time is defeated by a DNS record that
changes afterwards. For self-service servers the connection is also made to
the very address that was checked (:func:`checked_transport`).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable
import ipaddress
import socket
import time
from urllib.parse import urlparse

import httpcore
import httpx

#: The one answer for a user-supplied address that is unknown or not public.
NOT_PUBLIC = (
    "This address cannot be used. A server you configure yourself must be "
    "reachable on the public internet."
)

_BLOCKED_NETWORKS = [
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),  # link-local / cloud metadata
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("fd00:ec2::254/128"),
    ipaddress.ip_network("100.100.100.200/32"),
    ipaddress.ip_network("::/128"),  # link-local v6
]

# Additionally blocked for user-supplied URLs: everything that points back at
# the deployment itself or its private network.
_STRICT_EXTRA_NETWORKS = [
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("100.64.0.0/10"),  # carrier-grade NAT / tailscale
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),  # unique-local v6
]


def _normalize_addr(
    addr: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    """Normalize IPv6-mapped IPv4 addresses (``::ffff:169.254.x.x``) to IPv4."""
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        return addr.ipv4_mapped
    return addr


def _is_blocked(
    addr: ipaddress.IPv4Address | ipaddress.IPv6Address,
    *,
    strict: bool,
) -> bool:
    normalized = _normalize_addr(addr)
    networks = _BLOCKED_NETWORKS + (_STRICT_EXTRA_NETWORKS if strict else [])
    if any(normalized in net for net in networks):
        return True
    # Ranges no public server uses, some of which embed or relay to an IPv4
    # address (NAT64, 6to4, site-local, multicast, reserved).
    return strict and (
        not normalized.is_global
        or normalized.is_multicast
        or normalized.is_reserved
        or getattr(normalized, "is_site_local", False)
    )


def _check_url(url: str, *, strict: bool, trusted_origin: str | None) -> tuple[list[str], str]:
    """``(addresses to connect to, error message)``; exactly one of them is empty.

    One refused address refuses the whole host.
    """
    try:
        parsed = urlparse(url)
    except Exception as exc:
        return [], str(exc)

    if parsed.scheme not in ("http", "https"):
        return [], f"Only http/https allowed, got {parsed.scheme or 'none'!r}"
    try:
        _ = parsed.port
    except ValueError as exc:
        return [], str(exc)
    hostname = parsed.hostname
    if not hostname:
        return [], "Missing hostname"

    if parsed.username or parsed.password or parsed.fragment:
        return [], "MCP URLs must not contain embedded credentials or fragments"
    private_allowed = trusted_origin is not None and mcp_origin(url) == trusted_origin
    try:
        infos = socket.getaddrinfo(hostname, None, socket.AF_UNSPEC, socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return [], NOT_PUBLIC if strict else f"Cannot resolve hostname: {hostname}"

    addresses = []
    for info in infos:
        try:
            addr = ipaddress.ip_address(info[4][0])
        except ValueError:
            continue
        normalized = _normalize_addr(addr)
        approved_rfc1918 = private_allowed and any(normalized in network for network in _RFC1918)
        if _is_blocked(addr, strict=False) or (
            _is_blocked(addr, strict=strict) and not approved_rfc1918
        ):
            return [], (
                NOT_PUBLIC
                if strict
                else f"Blocked: {hostname} resolves to link-local/metadata address {addr}"
            )
        addresses.append(normalized)
    if not addresses:
        return [], NOT_PUBLIC if strict else "No usable address resolved for this MCP host"
    # IPv4 first: a host without an IPv6 route would otherwise wait for a failure.
    ordered = sorted(dict.fromkeys(addresses), key=lambda address: address.version)
    return [str(address) for address in ordered], ""


def validate_mcp_url(
    url: str, *, strict: bool = False, trusted_origin: str | None = None
) -> tuple[bool, str]:
    """Validate a remote MCP server URL: scheme, hostname, resolved IPs.

    ``strict`` applies the self-service posture (see the module docstring): a
    user-supplied URL must resolve to public addresses only. Its message is the
    same whether the name is unknown or private, so it does not tell the caller
    which internal hosts exist.

    Returns ``(ok, error_message)``; ``error_message`` is empty when ok.
    """
    error = _check_url(url, strict=strict, trusted_origin=trusted_origin)[1]
    return not error, error


async def validate_mcp_url_async(
    url: str, *, strict: bool = False, trusted_origin: str | None = None
) -> tuple[bool, str]:
    """:func:`validate_mcp_url` off the event loop.

    The check resolves DNS with a blocking call, which on a slow or dead
    resolver stalls for seconds. On the event loop that is not one slow request
    — it is every request in the process, so any caller already inside async
    code uses this.
    """
    return await asyncio.to_thread(
        validate_mcp_url, url, strict=strict, trusted_origin=trusted_origin
    )


def _check_request(
    target: str, url: str, *, self_service: bool, allow_private_network: bool
) -> tuple[list[str], str]:
    """:func:`_check_url` for a request to ``target`` made on behalf of the server at ``url``."""
    trusted_origin = (
        (approved_private_origin(url) if self_service else mcp_origin(url))
        if allow_private_network
        else None
    )
    if self_service and allow_private_network and trusted_origin is None:
        return [], "Private-network MCP origin approval was revoked"
    return _check_url(
        target,
        strict=(self_service or (allow_private_network and mcp_origin(target) != mcp_origin(url))),
        trusted_origin=trusted_origin,
    )


def request_guard(
    url: str, *, self_service: bool, allow_private_network: bool
) -> Callable[[httpx.Request], Awaitable[None]]:
    """httpx request hook for a connection to the server at ``url``.

    Revalidates every request and redirect, and rechecks the revocable
    administrator approval of a private origin. It cannot decide which address
    is then dialled; for a user-supplied ``url`` pair it with
    :func:`checked_transport`.
    """

    async def guard(request: httpx.Request) -> None:
        _, error = await asyncio.to_thread(
            _check_request,
            str(request.url),
            url,
            self_service=self_service,
            allow_private_network=allow_private_network,
        )
        if error:
            raise ValueError(error)

    return guard


class _CheckedBackend(httpcore.AsyncNetworkBackend):
    """Dials only addresses that passed the self-service check in the same step.

    Resolving here, and handing the socket layer an address instead of a name,
    leaves no second DNS answer to trust. The request itself is untouched, so
    the ``Host`` header, TLS server name and certificate check keep the host
    name, also when an OAuth flow sends the same request twice.
    """

    def __init__(self, url: str, *, allow_private_network: bool) -> None:
        self._url = url
        self._allow_private_network = allow_private_network
        self._backend = httpcore.AnyIOBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        deadline = None if timeout is None else time.monotonic() + timeout
        scheme = urlparse(self._url).scheme
        try:
            async with asyncio.timeout(timeout):
                addresses, error = await asyncio.to_thread(
                    _check_request,
                    f"{scheme}://{f'[{host}]' if ':' in host else host}:{port}",
                    self._url,
                    self_service=True,
                    allow_private_network=self._allow_private_network,
                )
        except TimeoutError as exc:
            raise httpcore.ConnectTimeout("Name resolution timed out") from exc
        if error:
            raise ValueError(error)
        while True:
            address = addresses.pop(0)
            # A silent address may not use up the time the remaining ones need.
            share = (
                None
                if deadline is None
                else max(deadline - time.monotonic(), 0.0) / (len(addresses) + 1)
            )
            try:
                return await self._backend.connect_tcp(
                    address,
                    port,
                    timeout=share,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout):
                if not addresses:
                    raise

    async def sleep(self, seconds: float) -> None:
        await self._backend.sleep(seconds)


def checked_transport(url: str, *, allow_private_network: bool = False) -> httpx.AsyncHTTPTransport:
    """The transport for every request to a server an ordinary account supplied.

    Proxies named in the environment are not used: a proxy resolves the host
    name itself, so the address checked here would not be the one connected to.
    httpx only reads those variables when it builds the transport itself.
    """
    tls = httpx.create_ssl_context()
    transport = httpx.AsyncHTTPTransport(verify=tls)
    # httpx has no parameter for the network backend, so its pool is replaced.
    # Under another name the assignment would be ignored and nothing checked.
    if not isinstance(getattr(transport, "_pool", None), httpcore.AsyncConnectionPool):
        raise RuntimeError("This httpx version does not support checked connections")
    transport._pool = httpcore.AsyncConnectionPool(
        ssl_context=tls,
        max_connections=100,
        max_keepalive_connections=20,
        keepalive_expiry=5.0,
        network_backend=_CheckedBackend(url, allow_private_network=allow_private_network),
    )
    return transport


__all__ = ["checked_transport", "request_guard", "validate_mcp_url", "validate_mcp_url_async"]


_RFC1918 = tuple(
    ipaddress.ip_network(value) for value in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)


def mcp_origin(url: str) -> str:
    parsed = urlparse(url)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise ValueError(
            "A trusted MCP origin must be an http(s) server without embedded credentials"
        )
    host = parsed.hostname.casefold().rstrip(".")
    if ":" in host:
        host = f"[{host}]"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    return f"{parsed.scheme}://{host}:{port}"


def approved_private_origin(url: str) -> str | None:
    """An admin-owned server approval grants only its exact scheme/host/port."""
    from deeptutor.services.mcp.config import load_mcp_config

    origin = mcp_origin(url)
    for cfg in load_mcp_config().servers.values():
        if not cfg.allow_private_network or cfg.resolved_type() not in {"sse", "streamableHttp"}:
            continue
        try:
            if mcp_origin(cfg.url) == origin:
                return origin
        except ValueError:
            continue
    return None
