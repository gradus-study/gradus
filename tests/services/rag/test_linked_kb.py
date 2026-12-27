# Modified by the Gradus project, 2026.
"""Probing and resolving externally-linked knowledge bases.

A *linked* KB points at a self-contained engine index the user built elsewhere.
These tests cover the three load-bearing pieces: the storage-dir seam
(:func:`resolve_kb_dir`), the connect-time probe (ready index? right engine?),
and the optional path-jail guard.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from deeptutor.services.rag.kb_paths import resolve_kb_dir
from deeptutor.services.rag.linked_kb import (
    assert_path_allowed,
    probe_linked_folder,
    provider_is_linkable,
)
from tests.rag_fixtures import seed_ready_fts


def _write_ready_index(root: Path) -> None:
    version = root / "version-1"
    version.mkdir(parents=True)
    (version / "docstore.json").write_text("{}", encoding="utf-8")
    (version / "index_store.json").write_text("{}", encoding="utf-8")
    (version / "meta.json").write_text(
        json.dumps(
            {
                "version": "version-1",
                "signature": "cheap_first",
                "provider": "cheap_first",
                "layout": "flat",
            }
        ),
        encoding="utf-8",
    )
    seed_ready_fts(version)


def test_provider_is_linkable_for_local_engines() -> None:
    assert provider_is_linkable("cheap_first")
    assert provider_is_linkable("pageindex")  # Unknown names resolve to cheap_first.
    assert not provider_is_linkable("lightrag-server")
    # A folder of a retired engine cannot be linked: nothing could search it.
    assert not provider_is_linkable("lightrag")
    assert not provider_is_linkable("graphrag")


def test_resolve_kb_dir_points_at_external_for_linked(tmp_path: Path) -> None:
    base = tmp_path / "kbs"
    base.mkdir()
    external = tmp_path / "external_kb"
    external.mkdir()
    (base / "kb_config.json").write_text(
        json.dumps(
            {
                "knowledge_bases": {
                    "linked": {"type": "linked", "external_path": str(external)},
                    "plain": {"path": "plain"},
                }
            }
        ),
        encoding="utf-8",
    )
    assert resolve_kb_dir(str(base), "linked") == external
    assert resolve_kb_dir(str(base), "plain") == base / "plain"
    # Unknown KB falls back to the conventional layout.
    assert resolve_kb_dir(str(base), "missing") == base / "missing"


def test_probe_errors_when_no_index(tmp_path: Path) -> None:
    result = probe_linked_folder(str(tmp_path), "cheap_first")
    assert not result.ok
    assert result.error


def test_probe_finds_ready_index(tmp_path: Path) -> None:
    _write_ready_index(tmp_path)

    result = probe_linked_folder(str(tmp_path), "cheap_first")
    assert result.ok
    assert result.version == "version-1"
    assert result.doc_count == 1  # The seeded index holds one document.
    assert result.warnings == []


@pytest.mark.parametrize("engine", ["lightrag-server", "lightrag", "graphrag"])
def test_probe_rejects_engines_that_cannot_link(tmp_path: Path, engine: str) -> None:
    _write_ready_index(tmp_path)
    result = probe_linked_folder(str(tmp_path), engine)
    assert not result.ok
    assert "does not support linking" in result.error


def test_assert_path_allowed_default_permissive(tmp_path: Path) -> None:
    folder = tmp_path / "vault"
    folder.mkdir()
    assert assert_path_allowed(str(folder)) == folder.resolve()


def test_assert_path_allowed_rejects_missing(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        assert_path_allowed(str(tmp_path / "nope"))


def test_assert_path_allowed_enforces_allowlist(tmp_path: Path, monkeypatch) -> None:
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.setenv("DEEPTUTOR_LINKED_FOLDER_ROOTS", str(allowed))

    inside = allowed / "kb"
    inside.mkdir()
    assert assert_path_allowed(str(inside)) == inside.resolve()
    with pytest.raises(ValueError):
        assert_path_allowed(str(outside))
