# Modified by the Gradus project, 2026.
"""Tests for KnowledgeBaseManager.list_knowledge_bases() orphan pruning.

When a KB entry remains in ``kb_config.json`` but its on-disk directory has
been removed (failed init, manual ``rm -rf``, etc.), the entry must be
pruned from the list — and from the persisted config — so the UI does not
keep surfacing zombie KBs the user cannot act on.
"""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import shutil
import socket
import sqlite3

import httpx

from deeptutor.knowledge.document_registry import document_registry
from deeptutor.knowledge.manager import KnowledgeBaseManager
from deeptutor.services.rag import library_search_readers
from deeptutor.services.rag.library_search_client import LibrarySearchClient
from tests._support.library_seed import seed_library


def test_metadata_preserves_listing_discovery_without_writing(tmp_path, library_search):
    manager = KnowledgeBaseManager(base_dir=tmp_path)
    _seed_kb(manager, "registered", library_search)
    manager.config["knowledge_bases"].update(
        {
            "missing": {"path": "missing"},
            "initializing": {"updated_at": datetime(2030, 1, 1).isoformat()},
            "connected": {"type": "unknown_external", "external_path": "/unused-fixture"},
        }
    )
    manager._save_config()
    _seed_kb(manager, "discovered", library_search)

    def snapshot():
        return {
            p: p.read_bytes()
            for p in tmp_path.rglob("*")
            if p.is_file() and not p.name.endswith(("-shm", "-wal"))
        }

    before = snapshot()

    candidates = KnowledgeBaseManager.metadata_candidates(tmp_path)

    assert snapshot() == before
    assert set(candidates) == set(manager.list_knowledge_bases())
    assert {"registered", "discovered", "initializing"} <= candidates.keys()
    assert "missing" not in candidates


def _seed_kb(manager: KnowledgeBaseManager, name: str, service) -> Path:
    kb_dir = manager.base_dir / name
    (kb_dir / "raw").mkdir(parents=True, exist_ok=True)
    seed_library(kb_dir, service.fresh_label(), {"book.txt": "Synthetic service passage."})
    manager.config.setdefault("knowledge_bases", {})[name] = {
        "path": name,
        "description": "",
        "status": "ready",
        "rag_provider": "library_search",
    }
    manager._save_config()
    return kb_dir


def _read_config(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_list_prunes_orphan_config_entries(tmp_path: Path, library_search) -> None:
    manager = KnowledgeBaseManager(base_dir=str(tmp_path))
    _seed_kb(manager, "alive", library_search)
    _seed_kb(manager, "ghost", library_search)
    shutil.rmtree(manager.base_dir / "ghost")

    listed = manager.list_knowledge_bases()

    assert listed == ["alive"]
    persisted = _read_config(manager.config_file).get("knowledge_bases", {})
    assert "ghost" not in persisted
    assert "alive" in persisted


def test_list_keeps_entries_when_directory_present(tmp_path: Path, library_search) -> None:
    manager = KnowledgeBaseManager(base_dir=str(tmp_path))
    _seed_kb(manager, "kept", library_search)

    assert manager.list_knowledge_bases() == ["kept"]
    assert "kept" in _read_config(manager.config_file).get("knowledge_bases", {})


def test_get_default_reuses_available_names(monkeypatch, tmp_path: Path) -> None:
    manager = KnowledgeBaseManager(base_dir=str(tmp_path))

    def _unexpected_rescan() -> list[str]:
        raise AssertionError("available names should avoid another KB scan")

    monkeypatch.setattr(manager, "list_knowledge_bases", _unexpected_rescan)

    assert manager.get_default(available_names=["first", "second"]) == "first"


def test_list_keeps_recent_entry_with_missing_dir(tmp_path: Path) -> None:
    """During KB creation the config entry is written before the directory
    exists. A concurrent ``list`` must not delete that in-flight entry —
    a recent ``updated_at`` keeps it in the list.
    """
    manager = KnowledgeBaseManager(base_dir=str(tmp_path))
    manager.config.setdefault("knowledge_bases", {})["in-flight"] = {
        "path": "in-flight",
        "status": "initializing",
        "updated_at": datetime(2030, 1, 1).isoformat(),
    }
    manager._save_config()

    assert manager.list_knowledge_bases() == ["in-flight"]
    assert "in-flight" in _read_config(manager.config_file).get("knowledge_bases", {})


def test_catalog_listing_batches_service_status_and_returns_independent_results(
    tmp_path, monkeypatch, library_search
):
    manager = KnowledgeBaseManager(base_dir=str(tmp_path))
    first_dir = _seed_kb(manager, "first-book", library_search)
    second_dir = _seed_kb(manager, "second-book", library_search)
    assert not list(tmp_path.rglob("version-*"))
    requests = []

    class CountingTransport(httpx.AsyncHTTPTransport):
        async def handle_async_request(self, request):
            requests.append((request.url.path, json.loads(request.content)))
            return await super().handle_async_request(request)

    monkeypatch.setattr(
        library_search_readers,
        "from_env",
        lambda: LibrarySearchClient(
            library_search.url, library_search.token, transport=CountingTransport()
        ),
    )
    names = manager.list_knowledge_bases()
    assert names == ["first-book", "second-book"]
    assert len(requests) == 1
    assert requests[0][0] == "/internal/lib/status"
    payload = requests[0][1]
    assert len(payload["library_ids"]) == 2
    first_info = manager.get_info("first-book", refresh_config=False, default_name=names[0])
    second_info = manager.get_info("second-book", refresh_config=False, default_name=names[0])
    assert first_info["statistics"]["index_versions"][0]["doc_count"] == 1
    assert second_info["statistics"]["index_versions"][0]["doc_count"] == 1
    assert not list(first_dir.rglob("version-*"))
    assert not list(second_dir.rglob("version-*"))
    first_info["statistics"]["index_versions"].clear()
    names = manager.list_knowledge_bases()
    fresh = manager.get_info("first-book", refresh_config=False, default_name=names[0])
    assert fresh["statistics"]["index_versions"]
    assert len(requests) == 2

    # A background process publishes status in the atomic registry.
    config = _read_config(manager.config_file)
    config["knowledge_bases"]["first-book"]["description"] = "updated elsewhere"
    manager.config_file.write_text(json.dumps(config), encoding="utf-8")
    manager.list_knowledge_bases()
    fresh = manager.get_info("first-book", refresh_config=False, default_name="first-book")
    assert fresh["metadata"]["description"] == "updated elsewhere"
    assert len(requests) == 3


def test_catalog_rechecks_manual_index_changes_after_snapshot_expires(
    tmp_path, monkeypatch, library_search
):
    from deeptutor.knowledge import manager as module

    now = [100.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: now[0])
    manager = KnowledgeBaseManager(base_dir=str(tmp_path))
    kb_dir = _seed_kb(manager, "book", library_search)
    manager.list_knowledge_bases()
    manager.get_info("book", refresh_config=False, default_name="book")
    label = json.loads((kb_dir / "metadata.json").read_text())["library_search_label"]
    database = Path(library_search.environment["LIBRARY_SEARCH_DATA_DIR"]) / f"{label}.sqlite3"
    assert document_registry(kb_dir / "metadata.json")
    with sqlite3.connect(database) as connection:
        connection.execute("DROP TABLE chunks")
        connection.commit()
    now[0] += module._CATALOG_CACHE_SECONDS + 1
    manager.list_knowledge_bases()
    fresh = manager.get_info("book", refresh_config=False, default_name="book")
    assert fresh["statistics"]["index_versions"][0]["ready"] is False


def test_registered_library_without_service_label_has_no_index(tmp_path):
    manager = KnowledgeBaseManager(base_dir=str(tmp_path))
    directory = tmp_path / "unlabelled"
    directory.mkdir()
    (directory / "metadata.json").write_text("{}", encoding="utf-8")
    manager.config["knowledge_bases"]["unlabelled"] = {
        "path": "unlabelled",
        "status": "ready",
        "rag_provider": "library_search",
    }
    manager._save_config()

    info = manager.get_info("unlabelled", refresh_config=False, default_name="unlabelled")

    assert info["status"] == "unknown"
    assert info["statistics"]["rag_initialized"] is False
    assert info["statistics"]["index_versions"] == []


def test_service_unseen_library_is_listed_without_index(tmp_path, library_search):
    manager = KnowledgeBaseManager(base_dir=str(tmp_path))
    directory = tmp_path / "empty"
    directory.mkdir()
    (directory / "metadata.json").write_text(
        json.dumps({"library_search_label": library_search.fresh_label()}), encoding="utf-8"
    )
    manager.config["knowledge_bases"]["empty"] = {
        "path": "empty",
        "status": "ready",
        "rag_provider": "library_search",
    }
    manager._save_config()

    names = manager.list_knowledge_bases()
    info = manager.get_info("empty", refresh_config=False, default_name=names[0])

    assert names == ["empty"]
    assert info["status"] == "unknown"
    assert info["statistics"]["rag_initialized"] is False
    assert info["statistics"]["index_versions"] == []


def test_service_failure_is_shown_as_manager_error_state(tmp_path, monkeypatch, library_search):
    manager = KnowledgeBaseManager(base_dir=str(tmp_path))
    _seed_kb(manager, "offline", library_search)
    with socket.socket() as port:
        port.bind(("127.0.0.1", 0))
        monkeypatch.setenv(
            "LIBRARY_SEARCH_SERVICE_URL",
            f"http://127.0.0.1:{port.getsockname()[1]}",
        )

    names = manager.list_knowledge_bases()
    info = manager.get_info("offline", refresh_config=False, default_name=names[0])

    assert info["status"] == "error"
    assert info["progress"]["stage"] == "error"
    assert "status_unavailable" in info["progress"]["error"]
    assert info["statistics"]["rag_initialized"] is False
