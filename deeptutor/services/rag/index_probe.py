# Modified by the Gradus project, 2026.
"""Provider-owned index readiness probes.

DeepTutor owns KB lifecycle/status, but each RAG provider owns the shape of its
persisted index. This module is the narrow read-only seam between those worlds:
callers ask "is this provider index really queryable?" and get a structured
answer without knowing provider-specific filenames.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any

from deeptutor.services.rag.factory import (
    CHEAP_FIRST_PROVIDER,
    GRAPHRAG_PROVIDER,
    LIGHTRAG_PROVIDER,
    TM_FTS_PROVIDER,
    normalize_provider_name,
    version_matches_provider,
)


@dataclass(frozen=True)
class ProviderIndexProbe:
    """Read-only verdict for one provider storage directory."""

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
    """Inspect one provider storage directory using real provider artifacts.

    ``immutable`` is for read-only diagnostics that must not create journal
    sidecars; live readers keep the default.
    """
    resolved = normalize_provider_name(provider)
    path = Path(storage_dir) if storage_dir is not None else None
    if path is None:
        return ProviderIndexProbe(resolved, None, False, "No storage path recorded.")
    if resolved == GRAPHRAG_PROVIDER:
        return _inspect_graphrag(path)
    if resolved == LIGHTRAG_PROVIDER:
        return _inspect_lightrag(path)
    if resolved in {TM_FTS_PROVIDER, CHEAP_FIRST_PROVIDER}:
        return _inspect_tm_fts(path, provider=resolved, immutable=immutable)
    return ProviderIndexProbe(resolved, str(path), False, "No local index probe for this provider.")


def inspect_provider_version(
    entry: dict[str, Any], provider: str | None, *, immutable: bool = False
) -> ProviderIndexProbe:
    """Inspect a version-list entry for ``provider``."""
    resolved = normalize_provider_name(provider)
    storage_path = entry.get("storage_path")
    if not storage_path:
        return ProviderIndexProbe(resolved, None, False, "No storage path recorded.")
    if not version_matches_provider(entry, resolved):
        return ProviderIndexProbe(
            resolved,
            str(storage_path),
            False,
            diagnostics={
                "version_provider": entry.get("provider"),
                "version_signature": entry.get("signature"),
                "provider_mismatch": True,
            },
        )
    if resolved in {TM_FTS_PROVIDER, CHEAP_FIRST_PROVIDER} and entry.get("ready") is False:
        return ProviderIndexProbe(
            resolved,
            str(storage_path),
            False,
            "Index version is not published and ready.",
            diagnostics={"version_ready": False},
        )
    return inspect_provider_index(resolved, Path(str(storage_path)), immutable=immutable)


def inspect_kb_versions(
    kb_dir: str | Path, provider: str | None, *, immutable: bool = False
) -> list[dict[str, Any]]:
    """Return version entries annotated with provider-probe readiness."""
    from deeptutor.services.rag.index_versioning import list_kb_versions

    versions: list[dict[str, Any]] = []
    for entry in list_kb_versions(Path(kb_dir)):
        adjusted = dict(entry)
        probe = inspect_provider_version(adjusted, provider, immutable=immutable)
        adjusted["ready"] = probe.ready
        if probe.failure_summary:
            adjusted["failure_summary"] = probe.failure_summary
        if probe.doc_count is not None:
            adjusted["doc_count"] = probe.doc_count
        if probe.diagnostics:
            adjusted["probe_diagnostics"] = probe.diagnostics
        versions.append(adjusted)
    return versions


def latest_ready_provider_version(
    kb_dir: str | Path, provider: str | None, *, immutable: bool = False
) -> dict[str, Any] | None:
    """Return the newest provider-ready version, if any."""
    for entry in inspect_kb_versions(kb_dir, provider, immutable=immutable):
        if entry.get("ready"):
            return entry
    return None


def latest_published_tm_fts_version(
    kb_dir: str | Path, *, immutable: bool = False
) -> dict[str, Any] | None:
    """Return the newest published tm_fts layout, even if its schema is old.

    Readiness probes correctly reject an outdated schema. Coverage and search
    still need that published candidate's identity so they can report an
    explicit ``needs_reindex`` instead of pretending the KB has no index.
    """
    from deeptutor.services.rag.index_versioning import list_kb_versions
    from deeptutor.services.rag.pipelines.tm_fts import storage

    for entry in list_kb_versions(Path(kb_dir)):
        if not version_matches_provider(entry, CHEAP_FIRST_PROVIDER):
            continue
        storage_dir = Path(str(entry.get("storage_path") or ""))
        if (storage_dir / ".building.json").exists():
            continue
        meta = _read_json(storage_dir / "meta.json")
        if isinstance(meta, dict) and meta.get("state") not in (None, "published"):
            continue
        if not storage.database_path(storage_dir).is_file():
            continue
        adjusted = dict(entry)
        probe = inspect_provider_index(CHEAP_FIRST_PROVIDER, storage_dir, immutable=immutable)
        adjusted["ready"] = probe.ready
        if probe.failure_summary:
            adjusted["failure_summary"] = probe.failure_summary
        if probe.doc_count is not None:
            adjusted["doc_count"] = probe.doc_count
        if probe.diagnostics:
            adjusted["probe_diagnostics"] = probe.diagnostics
        return adjusted
    return None


def has_ready_provider_index(kb_dir: str | Path, provider: str | None) -> bool:
    """Return whether ``kb_dir`` has a genuinely ready index for ``provider``."""
    return latest_ready_provider_version(kb_dir, provider) is not None


def require_index_for_adding(kb_dir: str | Path, provider: str | None) -> None:
    """Refuse to add files to a broken index; one without any version is built on adding."""
    if latest_ready_provider_version(kb_dir, provider) is not None:
        return
    if versions := inspect_kb_versions(kb_dir, provider):
        summary = provider_failure_summary(kb_dir, provider, versions=versions)
        raise ValueError(
            f"Knowledge base has no ready {normalize_provider_name(provider)} index; reindex "
            f"required: {summary or 'stored index version is incomplete'}"
        )


def provider_failure_summary(
    kb_dir: str | Path,
    provider: str | None,
    *,
    limit: int = 3,
    versions: list[dict[str, Any]] | None = None,
) -> str:
    """Return the first provider-specific failure summary under ``kb_dir``.

    ``versions`` may carry a pre-computed :func:`inspect_kb_versions` result so
    bulk callers (e.g. ``KnowledgeBaseManager.get_info``) do not rescan and
    re-parse every index version just to collect failure text.

    """
    entries = versions if versions is not None else inspect_kb_versions(kb_dir, provider)
    failures: list[str] = []
    for entry in entries:
        summary = str(entry.get("failure_summary") or "").strip()
        if summary:
            failures.append(summary)
        if len(failures) >= limit:
            break
    return "; ".join(failures[:limit])




def _inspect_graphrag(storage_dir: Path) -> ProviderIndexProbe:
    from deeptutor.services.rag.pipelines.graphrag import storage

    out = storage.output_dir(storage_dir)
    tables = [name for name in storage.OUTPUT_TABLES if (out / f"{name}.parquet").exists()]
    if not storage.has_output(storage_dir):
        return ProviderIndexProbe(
            GRAPHRAG_PROVIDER,
            str(storage_dir),
            False,
            "GraphRAG output has no core parquet tables.",
            diagnostics={"output_tables": tables},
        )
    return ProviderIndexProbe(
        GRAPHRAG_PROVIDER,
        str(storage_dir),
        True,
        diagnostics={"output_tables": tables},
    )


def _inspect_lightrag(storage_dir: Path) -> ProviderIndexProbe:
    from deeptutor.services.rag.pipelines.lightrag import storage

    failure = storage.failure_summary(storage_dir)
    ready = storage.has_output(storage_dir)
    return ProviderIndexProbe(
        LIGHTRAG_PROVIDER,
        str(storage_dir),
        ready,
        failure_summary="" if ready else failure,
        doc_count=_lightrag_doc_count(storage_dir),
    )


def _inspect_tm_fts(
    storage_dir: Path, *, provider: str = TM_FTS_PROVIDER, immutable: bool = False
) -> ProviderIndexProbe:
    import sqlite3

    from deeptutor.services.rag.pipelines.tm_fts import storage

    target = Path(storage_dir) / "tm_fts.sqlite3"
    if (Path(storage_dir) / ".building.json").exists():
        return ProviderIndexProbe(
            provider,
            str(storage_dir),
            False,
            "tm_fts candidate index is still building.",
            diagnostics={"building": True},
        )
    meta = _read_json(Path(storage_dir) / "meta.json")
    if isinstance(meta, dict) and meta.get("state") not in (None, "published"):
        return ProviderIndexProbe(
            provider,
            str(storage_dir),
            False,
            "tm_fts index metadata is not published.",
            diagnostics={"state": meta.get("state")},
        )
    if not target.is_file():
        return ProviderIndexProbe(provider, str(storage_dir), False, "Missing tm_fts index.")
    try:
        with storage.connect_database(target, read_only=True, immutable=immutable) as connection:
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            if version != storage.SCHEMA_VERSION:
                return ProviderIndexProbe(
                    provider,
                    str(storage_dir),
                    False,
                    (
                        f"tm_fts index schema {version} is outdated "
                        f"(expected {storage.SCHEMA_VERSION}); rebuild this knowledge base."
                    ),
                    diagnostics={"schema_version": version},
                )
            docs = int(
                connection.execute("SELECT count(DISTINCT document_key) FROM chunks").fetchone()[0]
            )
    except (sqlite3.Error, storage.FtsStorageError) as exc:
        return ProviderIndexProbe(provider, str(storage_dir), False, str(exc))
    # A library whose files hold no text has an index without rows.
    return ProviderIndexProbe(provider, str(storage_dir), True, doc_count=docs)


def _lightrag_doc_count(storage_dir: Path) -> int | None:
    payload = _read_json(storage_dir / "kv_store_doc_status.json")
    if not isinstance(payload, dict):
        return None
    count = 0
    for item in payload.values():
        if not isinstance(item, dict):
            continue
        chunks = item.get("chunks_list")
        status = str(item.get("status") or "").lower()
        if (isinstance(chunks, list) and chunks) or status in {
            "processed",
            "completed",
            "done",
            "success",
            "indexed",
        }:
            count += 1
    return count


def _read_json(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            payload = json.load(handle)
        return payload if isinstance(payload, dict) else None
    except Exception:
        return None


__all__ = [
    "ProviderIndexProbe",
    "inspect_provider_index",
    "inspect_provider_version",
    "inspect_kb_versions",
    "latest_ready_provider_version",
    "latest_published_tm_fts_version",
    "has_ready_provider_index",
    "provider_failure_summary",
    "require_index_for_adding",
]
