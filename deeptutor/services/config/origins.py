# Modified by the Gradus project, 2026.
from __future__ import annotations

import os
import re
from typing import Any, Iterable
from urllib.parse import urlparse

_ORIGIN_SEPARATORS = re.compile(r"[,;\n]+")


def _raw_origin_items(value: Any) -> Iterable[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        items: list[str] = []
        for item in value:
            items.extend(_raw_origin_items(item))
        return items
    return _ORIGIN_SEPARATORS.split(str(value))


def normalize_origin(value: Any) -> str:
    """Normalize a browser Origin value for CORS allowlists.

    Operators often paste values as ``host:port`` or separate multiple origins
    with semicolons. Browsers always send an Origin as ``scheme://host[:port]``.
    This helper makes common deployment input tolerant while keeping the output
    as exact origins for Starlette's CORSMiddleware.
    """

    origin = str(value or "").strip().rstrip("/")
    if not origin:
        return ""
    if origin in {"*", "null"}:
        return origin
    if "://" not in origin:
        origin = f"http://{origin}"

    try:
        parsed = urlparse(origin)
    except ValueError:
        return origin
    if parsed.scheme in {"http", "https"} and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}".rstrip("/")
    return origin


def normalize_origins(value: Any) -> list[str]:
    origins: list[str] = []
    seen: set[str] = set()
    for raw in _raw_origin_items(value):
        origin = normalize_origin(raw)
        if origin and origin not in seen:
            origins.append(origin)
            seen.add(origin)
    return origins


def allowed_browser_origins(settings: dict[str, Any] | None = None) -> list[str]:
    """Use the same explicit browser origins for CORS, cookie mutations and WS."""
    if settings is None:
        from deeptutor.services.config import load_system_settings

        settings = load_system_settings()
    port = str(settings["frontend_port"])
    configured = normalize_origins(
        [
            settings["cors_origin"],
            settings["cors_origins"],
            # The public site origin(s) behind the reverse proxy. Read straight
            # from the process environment: deployments ignore settings-file
            # environment overrides, and without this entry the browser's own
            # origin fails the WebSocket and cookie-mutation checks.
            os.environ.get("GRADUS_BROWSER_ORIGINS", ""),
        ]
    )
    return list(
        dict.fromkeys(
            [
                f"http://localhost:{port}",
                f"http://127.0.0.1:{port}",
                "http://localhost:3000",
                "http://127.0.0.1:3000",
                # Wildcard and opaque origins are dropped from every source: with
                # credentials enabled they would let any site read responses.
                *(origin for origin in configured if origin not in {"*", "null"}),
            ]
        )
    )


def browser_origin_allowed(origin: str | None) -> bool:
    # Do not normalize untrusted headers: paths, opaque origins and wildcards deny.
    return bool(origin and origin not in {"null", "*"} and origin in allowed_browser_origins())
