# Modified by the Gradus project, 2026.
"""Library readiness reported by the library search service."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from deeptutor.services.rag.library_search_readers import (
    has_library_identity,
    read_library_statuses,
    status_version_entry,
)


@dataclass(frozen=True)
class ProviderIndexProbe:
    """Service verdict for the library identified by backend metadata."""

    provider: str
    storage_dir: str | None
    ready: bool
    failure_summary: str = ""
    doc_count: int | None = None
    diagnostics: dict[str, Any] = field(default_factory=dict)


def inspect_provider_index(
    provider: str | None,
    storage_dir: str | Path | None,
    *,
    immutable: bool = False,
) -> ProviderIndexProbe:
    """Ask the service whether the containing library is usable; errors propagate."""
    from deeptutor.services.rag import factory

    resolved = factory.normalize_provider_name(provider)
    if storage_dir is None:
        return ProviderIndexProbe(resolved, None, False, "No library directory recorded.")
    if resolved != factory.LIBRARY_SEARCH_PROVIDER:
        return ProviderIndexProbe(resolved, str(storage_dir), False, "No service index for this provider.")
    directory = Path(storage_dir)
    if not directory.is_dir():
        return ProviderIndexProbe(resolved, str(directory), False, "Library directory is unavailable.")
    if not has_library_identity(directory):
        return ProviderIndexProbe(resolved, str(directory), False, "Library identity is not registered.")
    status = read_library_statuses([directory])[directory]
    entry = status_version_entry(directory, status, resolved)
    return ProviderIndexProbe(
        resolved,
        str(directory),
        status["usable"],
        entry["failure_summary"],
        status["document_count"],
        entry["probe_diagnostics"],
    )


def inspect_kb_versions(
    kb_dir: str | Path, provider: str | None, *, immutable: bool = False
) -> list[dict[str, Any]]:
    """Return current service status in the entry shape required by catalog callers."""
    from deeptutor.services.rag import factory

    resolved = factory.normalize_provider_name(provider)
    if resolved != factory.LIBRARY_SEARCH_PROVIDER:
        return []
    directory = Path(kb_dir)
    if not directory.is_dir() or not has_library_identity(directory):
        return []
    status = read_library_statuses([directory])[directory]
    if (
        not status["usable"]
        and status["fulltext_schema_version"] is None
        and status["reason_code"] == "vector_index_missing"
    ):
        return []
    return [status_version_entry(directory, status, resolved)]


def latest_ready_provider_version(
    kb_dir: str | Path, provider: str | None, *, immutable: bool = False
) -> dict[str, Any] | None:
    """Return current usable service status for callers that consume version entries."""
    return next(
        (entry for entry in inspect_kb_versions(kb_dir, provider, immutable=immutable) if entry["ready"]),
        None,
    )


def latest_published_fulltext_index_version(
    kb_dir: str | Path, *, immutable: bool = False
) -> dict[str, Any] | None:
    """Return service status when an index exists, including an unusable index."""
    from deeptutor.services.rag import factory

    return next(iter(inspect_kb_versions(kb_dir, factory.LIBRARY_SEARCH_PROVIDER, immutable=immutable)), None)


def has_ready_provider_index(kb_dir: str | Path, provider: str | None) -> bool:
    """Return full-text usability; service and validation failures propagate."""
    return inspect_provider_index(provider, kb_dir).ready


def require_index_for_adding(kb_dir: str | Path, provider: str | None) -> None:
    """Allow a usable or never-seen library; reject an existing unusable service index."""
    from deeptutor.services.rag import factory

    entries = inspect_kb_versions(kb_dir, provider)
    if entries and not entries[0]["ready"]:
        raise ValueError(
            f"Knowledge base has no ready {factory.normalize_provider_name(provider)} index; reindex "
            f"required: {provider_failure_summary(kb_dir, provider, versions=entries)}"
        )


def provider_failure_summary(
    kb_dir: str | Path,
    provider: str | None,
    *,
    limit: int = 3,
    versions: list[dict[str, Any]] | None = None,
) -> str:
    """Return service failure text, reusing a supplied status snapshot when available."""
    entries = versions if versions is not None else inspect_kb_versions(kb_dir, provider)
    failures = [str(entry["failure_summary"]) for entry in entries if entry.get("failure_summary")]
    return "; ".join(failures[:limit])
