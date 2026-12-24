# Modified by the Gradus project, 2026.
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from deeptutor.services.rag.index_probe import (
    has_ready_provider_index,
    inspect_kb_versions,
    inspect_provider_index,
    inspect_provider_version,
    provider_failure_summary,
)
from deeptutor.services.rag.pipelines.graphrag import storage as graphrag_storage


def _write_meta(version_dir: Path, *, provider: str, signature: str | None = None) -> None:
    (version_dir / "meta.json").write_text(
        json.dumps(
            {
                "version": version_dir.name,
                "provider": provider,
                "signature": signature or provider,
                "layout": "flat",
            }
        ),
        encoding="utf-8",
    )


def test_empty_kb_has_no_failure_summary(tmp_path: Path) -> None:
    (tmp_path / "raw").mkdir()

    assert inspect_kb_versions(tmp_path, "cheap_first") == []
    assert has_ready_provider_index(tmp_path, "cheap_first") is False
    assert provider_failure_summary(tmp_path, "cheap_first") == ""
    assert provider_failure_summary(tmp_path, "cheap_first", versions=[]) == ""






def test_graphrag_ready_requires_core_output_table(tmp_path: Path) -> None:
    version_dir = tmp_path / "version-1"
    version_dir.mkdir()
    _write_meta(version_dir, provider="graphrag")

    probe = inspect_provider_index("graphrag", version_dir)
    assert probe.ready is False
    assert "parquet" in probe.failure_summary

    out = graphrag_storage.output_dir(version_dir)
    out.mkdir()
    (out / "entities.parquet").write_bytes(b"placeholder")

    probe = inspect_provider_index("graphrag", version_dir)
    assert probe.ready is True
    assert probe.diagnostics["output_tables"] == ["entities"]


def test_lightrag_uses_doc_status_as_truth(tmp_path: Path) -> None:
    version_dir = tmp_path / "version-1"
    version_dir.mkdir()
    _write_meta(version_dir, provider="lightrag")
    (version_dir / "kv_store_doc_status.json").write_text(
        json.dumps(
            {
                "doc-1": {
                    "status": "failed",
                    "file_path": "bad.docx",
                    "error_msg": "parse failed",
                    "chunks_list": [],
                }
            }
        ),
        encoding="utf-8",
    )

    probe = inspect_provider_index("lightrag", version_dir)
    assert probe.ready is False
    assert "bad.docx" in probe.failure_summary

    (version_dir / "kv_store_doc_status.json").write_text(
        json.dumps(
            {
                "doc-1": {
                    "status": "processed",
                    "file_path": "ok.docx",
                    "chunks_list": ["chunk-1"],
                }
            }
        ),
        encoding="utf-8",
    )
    probe = inspect_provider_index("lightrag", version_dir)
    assert probe.ready is True
    assert probe.doc_count == 1


def test_provider_mismatch_is_not_ready(tmp_path: Path) -> None:
    version_dir = tmp_path / "version-1"
    version_dir.mkdir()
    _write_meta(version_dir, provider="lightrag")
    entry = {
        "provider": "lightrag",
        "signature": "lightrag",
        "ready": True,
        "storage_path": str(version_dir),
    }

    probe = inspect_provider_version(entry, "cheap_first")

    assert probe.ready is False
    assert probe.diagnostics["provider_mismatch"] is True


def test_provider_failure_summary_reuses_precomputed_versions(tmp_path: Path) -> None:
    """Pre-annotated versions must not trigger another on-disk scan (#859)."""
    versions = [
        {"storage_path": str(tmp_path / "version-1"), "ready": True},
        {
            "storage_path": str(tmp_path / "version-2"),
            "ready": False,
            "failure_summary": "Missing tm_fts index.",
        },
    ]
    # Nothing exists on disk under tmp_path; the precomputed list is the only
    # source of failure text and must be honored without a rescan.
    assert provider_failure_summary(tmp_path, "cheap_first", versions=versions) == (
        "Missing tm_fts index."
    )
