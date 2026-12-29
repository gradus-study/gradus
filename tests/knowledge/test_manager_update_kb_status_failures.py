# Modified by the Gradus project, 2026.
"""Failure-visibility tests for ``KnowledgeBaseManager.update_kb_status``.

A bare ``except Exception: pass`` around the ready-transition metadata
refresh meant that when refreshing embedding signatures or
``index_versions`` failed, the failure left no trace and the persisted KB
entry silently diverged from the on-disk index state that the UI renders.

These tests pin the contract that (a) a metadata refresh failure is logged
but stays best-effort, (b) a config-persist failure is logged at error level
and still reaches the caller as an exception, and (c) a successful update
persists the new status.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
import socket

import pytest

from deeptutor.knowledge.manager import KnowledgeBaseManager


def test_successful_update_persists_status(tmp_path: Path) -> None:
    manager = KnowledgeBaseManager(base_dir=str(tmp_path))

    manager.update_kb_status(name="kb1", status="processing")

    assert manager.get_kb_status("kb1")["status"] == "processing"


def test_persist_failure_is_logged_and_raised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    manager = KnowledgeBaseManager(base_dir=str(tmp_path))

    def _fail_save() -> None:
        raise OSError("disk full")

    monkeypatch.setattr(manager, "_save_config", _fail_save)

    with caplog.at_level(logging.ERROR, logger="deeptutor.knowledge.manager"):
        with pytest.raises(OSError, match="disk full"):
            manager.update_kb_status(name="kb1", status="error")

    assert any(
        "kb1" in record.message and record.levelno == logging.ERROR for record in caplog.records
    )


def test_ready_metadata_failure_is_logged(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    library_search,
) -> None:
    manager = KnowledgeBaseManager(base_dir=str(tmp_path))
    kb_dir = tmp_path / "kb1"
    kb_dir.mkdir()
    label = library_search.fresh_label()
    (kb_dir / "metadata.json").write_text(
        json.dumps({"library_search_label": label}), encoding="utf-8"
    )
    with socket.socket() as port:
        port.bind(("127.0.0.1", 0))
        monkeypatch.setenv(
            "LIBRARY_SEARCH_SERVICE_URL",
            f"http://127.0.0.1:{port.getsockname()[1]}",
        )

    with caplog.at_level(logging.WARNING, logger="deeptutor.knowledge.manager"):
        manager.update_kb_status(name="kb1", status="ready")

    # The metadata refresh is best-effort: the status write itself still lands.
    assert manager.get_kb_status("kb1")["status"] == "ready"
    assert any(
        "kb1" in record.message and record.levelno == logging.WARNING for record in caplog.records
    )


def test_save_merges_into_a_fresh_read_and_drops_deleted_entries(tmp_path: Path) -> None:
    import json

    from deeptutor.knowledge.manager import _merge_catalog

    base = {"knowledge_bases": {"a": {"x": 1}, "gone": {"x": 1}}, "defaults": {"k": 1}}
    ours = {"knowledge_bases": {"a": {"x": 2}}, "defaults": {"k": 1}}
    current = {
        "knowledge_bases": {"a": {"x": 1, "y": 3}, "gone": {"x": 1}, "new": {}},
        "defaults": {"k": 9},
    }
    assert _merge_catalog(base, ours, current) == {
        "knowledge_bases": {"a": {"x": 2, "y": 3}, "new": {}},
        "defaults": {"k": 9},
    }

    stale = KnowledgeBaseManager(base_dir=str(tmp_path))
    stale.update_kb_status(name="kb1", status="processing")
    other = KnowledgeBaseManager(base_dir=str(tmp_path))
    other.update_kb_status(name="kb2", status="ready")
    # ``stale`` still holds a snapshot without kb2 and edits kb1 in place.
    stale.config["knowledge_bases"]["kb1"]["status"] = "error"
    stale._save_config()
    saved = json.loads((tmp_path / "kb_config.json").read_text())["knowledge_bases"]
    assert saved["kb1"]["status"] == "error"
    assert saved["kb2"]["status"] == "ready"


def test_save_refuses_to_replace_an_unreadable_catalog(tmp_path: Path) -> None:
    manager = KnowledgeBaseManager(base_dir=str(tmp_path))
    manager.update_kb_status(name="kb1", status="processing")
    (tmp_path / "kb_config.json").write_text("{not json", encoding="utf-8")
    manager.config["knowledge_bases"]["kb1"]["status"] = "ready"
    with pytest.raises(ValueError):
        manager._save_config()
    assert (tmp_path / "kb_config.json").read_text(encoding="utf-8") == "{not json"


def test_concurrent_registration_never_erases_a_completed_hide(tmp_path: Path) -> None:
    """Worker A prepares an unregistered library while worker B registers and hides it."""
    import json

    from deeptutor.services.config.knowledge_base_config import KnowledgeBaseConfigService

    (tmp_path / "lib").mkdir()
    worker_a = KnowledgeBaseManager(base_dir=str(tmp_path))
    assert "lib" not in worker_a.config["knowledge_bases"]
    worker_a.config["knowledge_bases"]["lib"] = {"path": "lib", "status": "ready"}
    KnowledgeBaseConfigService(tmp_path / "kb_config.json").set_kb_config(
        "lib", {"path": "lib", "description": "B", "visible_to_students": False}
    )
    worker_a._save_config()
    saved = json.loads((tmp_path / "kb_config.json").read_text())["knowledge_bases"]["lib"]
    assert saved["visible_to_students"] is False
    assert saved["description"] == "B"
    assert saved["status"] == "ready"
