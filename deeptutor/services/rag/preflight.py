# Modified by the Gradus project, 2026.
"""Preflight checks for the core retrieval pipeline."""

from __future__ import annotations

from typing import Any

from .factory import DEFAULT_PROVIDER, resolve_provider_name


def engine_preflight(provider: str) -> dict[str, Any]:
    """Return the requirement report for the supported provider."""
    if resolve_provider_name(provider) != DEFAULT_PROVIDER:
        raise ValueError(f"Unknown RAG provider: {provider}")
    return {
        "ok": True,
        "checks": [
            {
                "key": "fts",
                "label": "Local FTS retrieval",
                "ok": True,
                "detail": "",
                "optional": False,
            }
        ],
    }


__all__ = ["engine_preflight"]
