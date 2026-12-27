# Modified by the Gradus project, 2026.
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from deeptutor.services.rag.factory import RETIRED_PROVIDER_MESSAGE
from deeptutor.services.rag.index_probe import (
    has_ready_provider_index,
    inspect_kb_versions,
    inspect_provider_index,
    inspect_provider_version,
    provider_failure_summary,
)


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


@pytest.mark.parametrize("provider", ["lightrag", "graphrag"])
def test_an_index_of_a_retired_engine_is_never_ready(tmp_path: Path, provider: str) -> None:
    version_dir = tmp_path / "version-1"
    version_dir.mkdir()
    _write_meta(version_dir, provider=provider)

    probe = inspect_provider_index(provider, version_dir)

    assert probe.ready is False
    assert probe.provider == provider
    assert probe.failure_summary == RETIRED_PROVIDER_MESSAGE


def test_provider_mismatch_is_not_ready(tmp_path: Path) -> None:
    version_dir = tmp_path / "version-1"
    version_dir.mkdir()
    _write_meta(version_dir, provider="lightrag-server")
    entry = {
        "provider": "lightrag-server",
        "signature": "lightrag-server",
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
