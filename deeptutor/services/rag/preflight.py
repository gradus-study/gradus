# Modified by the Gradus project, 2026.
"""Per-engine environment preflight checks.

Powers the "check whether this engine can run right now" affordance on each
engine's detail page. Every check is best-effort and never raises — a failed
import or missing config becomes a failed/optional check, not an exception.

A check is ``{key, label, ok, detail, optional}``. Overall ``ok`` is true when
every *required* (non-optional) check passes.
"""

from __future__ import annotations

from typing import Any

from .factory import (
    DEFAULT_PROVIDER,
    IMA_PROVIDER,
    LIGHTRAG_SERVER_PROVIDER,
    RETIRED_PROVIDER_MESSAGE,
    RETIRED_PROVIDERS,
    normalize_provider_name,
)


def _check(key: str, label: str, ok: bool, detail: str = "", *, optional: bool = False) -> dict:
    return {"key": key, "label": label, "ok": bool(ok), "detail": detail, "optional": optional}


def _lightrag_server_preflight() -> dict:
    try:
        from deeptutor.services.config import load_lightrag_server_settings

        settings = load_lightrag_server_settings()
        server_url = str(settings.get("server_url") or "").strip()
    except Exception:
        server_url = ""
    return _finalize(
        [
            _check(
                "server_url",
                "Default server configured",
                bool(server_url),
                server_url or "Add a server URL under Connection defaults.",
            )
        ]
    )


def _ima_preflight() -> dict:
    try:
        from .pipelines.ima.config import get_account_credentials

        credentials = get_account_credentials()
    except Exception:
        from .pipelines.ima.config import ImaCredentials

        credentials = ImaCredentials()
    return _finalize(
        [
            _check(
                "credentials",
                "IMA Client ID and API key configured",
                credentials.complete,
                credentials.client_id
                if credentials.complete
                else "Add them under Credentials, or supply a pair per knowledge base "
                "when connecting one.",
            )
        ]
    )


def _finalize(checks: list[dict]) -> dict:
    ok = all(c["ok"] for c in checks if not c["optional"])
    return {"ok": ok, "checks": checks}


_PREFLIGHTS = {
    DEFAULT_PROVIDER: lambda: _finalize([_check("fts", "Local FTS retrieval", True)]),
    LIGHTRAG_SERVER_PROVIDER: _lightrag_server_preflight,
    IMA_PROVIDER: _ima_preflight,
}


def engine_preflight(provider: str) -> dict[str, Any]:
    """Run the requirement checks for ``provider`` and return the report."""
    provider = normalize_provider_name(provider)
    if provider in RETIRED_PROVIDERS:
        return _finalize([_check("supported", "Engine supported", False, RETIRED_PROVIDER_MESSAGE)])
    return _PREFLIGHTS[provider]()


__all__ = ["engine_preflight"]
