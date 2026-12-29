# Modified by the Gradus project, 2026.
from __future__ import annotations

from pathlib import Path

import pytest

from deeptutor.knowledge.manager import KnowledgeBaseManager
from deeptutor.services.rag.factory import LIGHTRAG_SERVER_PROVIDER
from tests._support.library_seed import seed_library


class _Signature:
    def __init__(self, sig_hash: str = "active-signature") -> None:
        self._hash = sig_hash

    def hash(self) -> str:
        return self._hash


def _patch_active_embedding(
    monkeypatch: pytest.MonkeyPatch, sig_hash: str = "active-signature"
) -> None:
    from deeptutor.knowledge import manager as manager_module
    from deeptutor.services.rag import embedding_signature

    monkeypatch.setattr(
        manager_module, "_get_embedding_fingerprint", lambda: ("embed-active", 4096)
    )
    monkeypatch.setattr(
        embedding_signature,
        "signature_from_embedding_config",
        lambda: _Signature(sig_hash),
    )


def test_in_progress_empty_version_dir_does_not_mark_new_kb_reindex(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    library_search,
) -> None:
    _patch_active_embedding(monkeypatch)

    manager = KnowledgeBaseManager(base_dir=str(tmp_path))
    kb_dir = tmp_path / "new-kb"
    kb_dir.mkdir()
    (kb_dir / "metadata.json").write_text(
        f'{{"library_search_label": "{library_search.fresh_label()}"}}', encoding="utf-8"
    )
    manager.update_kb_status(
        name="new-kb",
        status="processing",
        progress={
            "stage": "processing_documents",
            "message": "Embedding chunks",
            "percent": 20,
        },
    )

    reloaded = KnowledgeBaseManager(base_dir=str(tmp_path))
    entry = reloaded.config["knowledge_bases"]["new-kb"]
    assert entry.get("needs_reindex", False) is False
    assert entry.get("embedding_mismatch", False) is False

    info = reloaded.get_info("new-kb")
    assert info["status"] == "processing"
    assert info["statistics"]["needs_reindex"] is False


def test_ready_service_library_ignores_active_embedding_signature(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    library_search,
) -> None:
    _patch_active_embedding(monkeypatch, sig_hash="active-signature")

    kb_dir = tmp_path / "old-kb"
    seed_library(kb_dir, library_search.fresh_label(), {"book.txt": "Synthetic service passage."})

    manager = KnowledgeBaseManager(base_dir=str(tmp_path))
    manager.config.setdefault("knowledge_bases", {})["old-kb"] = {
        "path": "old-kb",
        "rag_provider": "library_search",
        "needs_reindex": True,
        "embedding_mismatch": True,
    }
    manager._save_config()

    reloaded = KnowledgeBaseManager(base_dir=str(tmp_path))
    reloaded.list_knowledge_bases()
    entry = reloaded.config["knowledge_bases"]["old-kb"]
    assert entry.get("needs_reindex", False) is False
    assert entry.get("embedding_mismatch", False) is False


def test_remote_provider_does_not_probe_local_index_directories(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_active_embedding(monkeypatch, sig_hash="active-signature")

    manager = KnowledgeBaseManager(base_dir=str(tmp_path))
    manager.config["knowledge_bases"]["remote-kb"] = {
        "path": "remote-kb",
        "rag_provider": LIGHTRAG_SERVER_PROVIDER,
        "needs_reindex": True,
        "embedding_mismatch": True,
    }
    manager._save_config()
    entry = KnowledgeBaseManager(base_dir=str(tmp_path)).config["knowledge_bases"]["remote-kb"]
    assert entry["rag_provider"] == LIGHTRAG_SERVER_PROVIDER
    assert entry["needs_reindex"] is True
    assert entry["embedding_mismatch"] is True


def test_ready_status_records_last_indexed_only_when_index_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_active_embedding(monkeypatch)
    manager = KnowledgeBaseManager(base_dir=str(tmp_path))

    manager.update_kb_status(
        name="kb",
        status="ready",
        progress={
            "stage": "completed",
            "timestamp": "2026-05-04T10:00:00",
            "indexed_count": 2,
            "index_changed": True,
            "index_action": "upload",
        },
    )

    entry = KnowledgeBaseManager(base_dir=str(tmp_path)).config["knowledge_bases"]["kb"]
    assert entry["last_indexed_at"] == "2026-05-04T10:00:00"
    assert entry["last_indexed_count"] == 2
    assert entry["last_indexed_action"] == "upload"

    manager.update_kb_status(
        name="kb",
        status="ready",
        progress={
            "stage": "completed",
            "timestamp": "2026-05-04T11:00:00",
            "indexed_count": 0,
            "index_changed": False,
            "index_action": "upload",
        },
    )

    info = KnowledgeBaseManager(base_dir=str(tmp_path)).get_info("kb")
    assert info["metadata"]["last_indexed_at"] == "2026-05-04T10:00:00"
    assert info["metadata"]["last_indexed_count"] == 2
