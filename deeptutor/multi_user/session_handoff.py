# Modified by the Gradus project, 2026.
"""Loopback host checks for local render-storage access."""

import ipaddress


def is_loopback_host(host: str) -> bool:
    if host.startswith("["):
        host = host.split("]", 1)[0][1:]
    elif host.count(":") == 1:
        host = host.split(":", 1)[0]
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return host == "localhost"
    return address.is_loopback
