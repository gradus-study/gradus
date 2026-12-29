# Modified by the Gradus project, 2026.
"""The manager reports service-backed library status to callers."""

from __future__ import annotations

import json
from pathlib import Path

from deeptutor.knowledge.manager import KnowledgeBaseManager
from tests._support.library_seed import seed_library


def _ready_library(tmp_path: Path, library_search, name: str = "ready") -> Path:
    directory = tmp_path / name
    seed_library(directory, library_search.fresh_label(), {"notes.txt": "Synthetic passage."})
    return directory


def test_processing_with_ready_library_promotes_to_ready(tmp_path: Path, library_search) -> None:
    manager = KnowledgeBaseManager(base_dir=str(tmp_path))
    manager.update_kb_status(
        name="kb1",
        status="processing",
        progress={
            "stage": "processing_documents",
            "message": "Indexing passages",
            "percent": 60,
        },
    )
    _ready_library(tmp_path, library_search, "kb1")

    info = manager.get_info("kb1")

    assert info["status"] == "ready"
    assert info["progress"] is None
    assert info["statistics"]["status"] == "ready"
    assert info["statistics"]["progress"] is None
    assert info["statistics"]["rag_initialized"] is True


def test_fresh_empty_kb_stays_ready_without_service_documents(tmp_path: Path) -> None:
    manager = KnowledgeBaseManager(base_dir=str(tmp_path))
    manager.update_kb_status(name="empty", status="ready", progress=None)

    info = manager.get_info("empty")

    assert info["status"] == "ready"
    assert info["statistics"]["rag_initialized"] is False


def test_processing_with_completed_progress_and_ready_library_promotes(
    tmp_path: Path, library_search
) -> None:
    manager = KnowledgeBaseManager(base_dir=str(tmp_path))
    manager.update_kb_status(
        name="kb2",
        status="processing",
        progress={"stage": "completed", "percent": 100},
    )
    _ready_library(tmp_path, library_search, "kb2")

    info = manager.get_info("kb2")

    assert info["status"] == "ready"
    assert info["progress"] is None


def test_get_info_counts_nested_raw_documents(tmp_path: Path, library_search) -> None:
    manager = KnowledgeBaseManager(base_dir=str(tmp_path))
    _ready_library(tmp_path, library_search, "kb-nested")
    raw = tmp_path / "kb-nested" / "raw"
    (raw / "ModuleA").mkdir()
    (raw / "ModuleA" / "a.pdf").write_text("%PDF-1.4\n", encoding="utf-8")
    (raw / "root.txt").write_text("hello", encoding="utf-8")
    manager.update_kb_status(name="kb-nested", status="ready", progress=None)

    info = manager.get_info("kb-nested")

    assert info["statistics"]["raw_documents"] == 3


def test_initializing_with_ready_library_promotes(tmp_path: Path, library_search) -> None:
    manager = KnowledgeBaseManager(base_dir=str(tmp_path))
    manager.update_kb_status(name="kb3", status="initializing", progress=None)
    _ready_library(tmp_path, library_search, "kb3")

    assert manager.get_info("kb3")["status"] == "ready"


def test_processing_with_error_stage_is_not_promoted(tmp_path: Path, library_search) -> None:
    manager = KnowledgeBaseManager(base_dir=str(tmp_path))
    manager.update_kb_status(
        name="kb4",
        status="processing",
        progress={"stage": "error", "error": "synthetic service failure"},
    )
    _ready_library(tmp_path, library_search, "kb4")

    info = manager.get_info("kb4")

    assert info["status"] == "processing"
    assert info["progress"] is not None
    assert info["progress"].get("stage") == "error"


def test_processing_without_service_documents_is_not_promoted(
    tmp_path: Path, library_search
) -> None:
    manager = KnowledgeBaseManager(base_dir=str(tmp_path))
    kb_dir = tmp_path / "kb5"
    kb_dir.mkdir()
    (kb_dir / "metadata.json").write_text(
        json.dumps({"library_search_label": library_search.fresh_label()}),
        encoding="utf-8",
    )
    manager.update_kb_status(
        name="kb5",
        status="processing",
        progress={"stage": "processing_documents", "percent": 25},
    )

    info = manager.get_info("kb5")

    assert info["status"] == "processing"
    assert info["progress"] is not None
    assert info["progress"].get("stage") == "processing_documents"


def test_ready_status_unaffected(tmp_path: Path, library_search) -> None:
    manager = KnowledgeBaseManager(base_dir=str(tmp_path))
    _ready_library(tmp_path, library_search, "kb6")
    manager.update_kb_status(name="kb6", status="ready", progress=None)

    assert manager.get_info("kb6")["status"] == "ready"


def test_needs_reindex_takes_precedence(tmp_path: Path, library_search) -> None:
    _ready_library(tmp_path, library_search, "kb7")
    manager = KnowledgeBaseManager(base_dir=str(tmp_path))
    manager.update_kb_status(
        name="kb7",
        status="processing",
        progress={"stage": "completed", "percent": 100},
    )
    manager.config["knowledge_bases"]["kb7"]["needs_reindex"] = True
    manager._save_config()

    assert manager.get_info("kb7")["status"] == "needs_reindex"
