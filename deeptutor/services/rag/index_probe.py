# Modified by the Gradus project, 2026.
"""Library readiness reported by the library search service."""

from __future__ import annotations

from pathlib import Path

from deeptutor.services.rag.library_search_readers import read_library_statuses


def require_index_for_adding(kb_dir: str | Path, provider: str | None) -> None:
    """Allow first writes and usable indexes; reject a known broken service index."""
    from deeptutor.services.rag import factory

    if factory.normalize_provider_name(provider) != factory.LIBRARY_SEARCH_PROVIDER:
        return
    status = read_library_statuses([kb_dir])[Path(kb_dir)]
    if status["reason_code"] == "vector_index_missing":
        return
    if not status["usable"]:
        reason = status["reason_code"]
        raise ValueError(
            f"Knowledge base has no ready {factory.normalize_provider_name(provider)} index; "
            f"reindex required: {reason}"
        )
