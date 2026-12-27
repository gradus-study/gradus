# MIT-licensed project file (not derived from DeepTutor sources).
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import shutil
import sqlite3

from deeptutor.services.rag.index_probe import (
    inspect_provider_version,
    latest_published_fulltext_index_version,
    latest_ready_provider_version,
)
from deeptutor.services.rag.index_versioning import list_kb_versions
from deeptutor.services.rag.pipelines.library_search.coverage import audit_kb_coverage
from deeptutor.services.rag.pipelines.library_search.fulltext_index.pipeline import FulltextIndex


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _build(tmp_path: Path, name: str, files: list[str]) -> tuple[FulltextIndex, Path]:
    base = tmp_path / "knowledge_bases"
    raw = base / name / "raw"
    paths = [
        _write(raw / file_name, f"# Heading\n\n{file_name} content alpha gamma.\n")
        for file_name in files
    ]
    pipeline = FulltextIndex(str(base))
    assert asyncio.run(pipeline.initialize(name, [str(path) for path in paths]))
    return pipeline, base / name


def test_complete_coverage_compares_raw_keys_with_chunks(tmp_path: Path) -> None:
    _pipeline, kb_dir = _build(tmp_path, "books", ["a.md", "nested/b.txt"])
    coverage = audit_kb_coverage(kb_dir)

    assert coverage["status"] == "complete"
    assert coverage["source_documents"] == 2
    assert coverage["indexed_documents"] == 2
    assert coverage["covered_documents"] == 2
    assert coverage["coverage_ratio"] == 1.0
    assert coverage["missing_document_keys"] == []
    assert coverage["unsupported_document_keys"] == []
    assert coverage["storage_dir"].endswith("version-1")


def test_missing_index_is_not_an_empty_success(tmp_path: Path) -> None:
    kb_dir = tmp_path / "knowledge_bases" / "books"
    _write(kb_dir / "raw" / "a.md", "# A\n\nalpha")
    coverage = audit_kb_coverage(kb_dir)

    assert coverage["status"] == "missing_index"
    assert coverage["missing_document_keys"] == ["a.md"]
    assert coverage["coverage_ratio"] == 0.0


def test_partial_coverage_lists_supported_raw_file_without_chunks(tmp_path: Path) -> None:
    _pipeline, kb_dir = _build(tmp_path, "books", ["a.md"])
    _write(kb_dir / "raw" / "b.txt", "beta text that was never indexed")

    coverage = audit_kb_coverage(kb_dir)

    assert coverage["status"] == "partial"
    assert coverage["missing_document_keys"] == ["b.txt"]
    assert coverage["missing_document_count"] == 1
    assert coverage["covered_documents"] == 1


def test_stale_index_documents_are_not_complete(tmp_path: Path) -> None:
    _pipeline, kb_dir = _build(tmp_path, "books", ["a.md", "b.md"])
    (kb_dir / "raw" / "b.md").unlink()

    coverage = audit_kb_coverage(kb_dir)

    assert coverage["status"] == "partial"
    assert coverage["missing_document_keys"] == []
    assert coverage["stale_document_keys"] == ["b.md"]
    assert coverage["stale_document_count"] == 1
    assert "stale" in coverage["detail"]


def test_unsupported_raw_file_is_counted_but_nothing_is_missing(tmp_path: Path) -> None:
    _pipeline, kb_dir = _build(tmp_path, "books", ["a.md"])
    _write(kb_dir / "raw" / "table.csv", "x,y\n1,2\n")

    coverage = audit_kb_coverage(kb_dir)

    assert coverage["status"] == "complete"
    assert coverage["unsupported_document_keys"] == ["table.csv"]
    assert coverage["coverage_ratio"] == 1.0


def test_hidden_files_are_ignored_but_hidden_directories_are_not_scanned(tmp_path: Path) -> None:
    _pipeline, kb_dir = _build(tmp_path, "books", ["a.md"])
    _write(kb_dir / "raw" / ".hidden.md", "hidden")
    _write(kb_dir / "raw" / ".cache" / "ignored.txt", "ignored")

    coverage = audit_kb_coverage(kb_dir)

    assert coverage["status"] == "complete"
    assert coverage["unsupported_document_keys"] == []


def test_building_newer_version_does_not_shadow_old_ready_version(tmp_path: Path) -> None:
    _pipeline, kb_dir = _build(tmp_path, "books", ["a.md"])
    ready = kb_dir / "version-1"
    building = kb_dir / "version-2"
    shutil.copytree(ready, building)
    (building / ".building.json").write_text("{}", encoding="utf-8")
    meta = json.loads((building / "meta.json").read_text(encoding="utf-8"))
    meta.update({"version": "version-2", "state": "published", "readiness_verified": True})
    (building / "meta.json").write_text(json.dumps(meta), encoding="utf-8")

    coverage = audit_kb_coverage(kb_dir)
    assert coverage["status"] == "complete"
    assert coverage["storage_dir"] == str(ready)

    versions = list_kb_versions(kb_dir)
    building_entry = next(entry for entry in versions if Path(entry["storage_path"]) == building)
    assert inspect_provider_version(building_entry, "library_search").ready is False
    latest = latest_ready_provider_version(kb_dir, "library_search")
    assert latest is not None
    assert Path(latest["storage_path"]) == ready


def test_meta_building_without_sentinel_uses_old_version_for_audit_and_search(
    tmp_path: Path,
) -> None:
    _pipeline, kb_dir = _build(tmp_path, "books", ["a.md", "b.md"])
    old_partial = kb_dir / "version-1"
    new_complete = kb_dir / "version-2"
    shutil.copytree(old_partial, new_complete)
    with sqlite3.connect(old_partial / "fulltext_index.sqlite3") as connection:
        connection.execute("DELETE FROM chunks WHERE document_key = 'b.md'")
        connection.execute("DELETE FROM chunks_fts WHERE document_key = 'b.md'")
        connection.commit()

    meta = json.loads((new_complete / "meta.json").read_text(encoding="utf-8"))
    meta.update({"version": "version-2", "state": "building"})
    (new_complete / "meta.json").write_text(json.dumps(meta), encoding="utf-8")

    old_audit = audit_kb_coverage(kb_dir)
    old_latest = latest_ready_provider_version(kb_dir, "library_search")
    old_published = latest_published_fulltext_index_version(kb_dir)
    assert old_audit["storage_dir"] == str(old_partial)
    assert old_audit["status"] == "partial"
    assert old_latest is not None
    assert Path(old_latest["storage_path"]) == old_partial
    assert old_published is not None
    assert Path(old_published["storage_path"]) == old_partial

    meta.update({"state": "published", "readiness_verified": True})
    (new_complete / "meta.json").write_text(json.dumps(meta), encoding="utf-8")

    new_audit = audit_kb_coverage(kb_dir)
    new_latest = latest_ready_provider_version(kb_dir, "library_search")
    assert new_audit["storage_dir"] == str(new_complete)
    assert new_audit["status"] == "complete"
    assert new_latest is not None
    assert Path(new_latest["storage_path"]) == new_complete


def test_old_schema_is_reported_as_schema_mismatch(tmp_path: Path) -> None:
    _pipeline, kb_dir = _build(tmp_path, "books", ["a.md"])
    db_path = kb_dir / "version-1" / "fulltext_index.sqlite3"
    with sqlite3.connect(db_path) as connection:
        connection.execute("PRAGMA user_version=1")
        connection.commit()

    coverage = audit_kb_coverage(kb_dir)

    assert coverage["status"] == "schema_mismatch"
    assert coverage["missing_document_keys"] == ["a.md"]
    assert "schema" in coverage["detail"].lower()


def test_missing_raw_layout_is_unsupported_layout(tmp_path: Path) -> None:
    kb_dir = tmp_path / "knowledge_bases" / "books"
    kb_dir.mkdir(parents=True)
    coverage = audit_kb_coverage(kb_dir)

    assert coverage["status"] == "unsupported_layout"
    assert "raw/" in coverage["detail"]
