# MIT-licensed project file (not derived from DeepTutor sources).
"""A library whose progress file cannot be read or cleared answers 500 without the cause."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from deeptutor.api.routers import knowledge as knowledge_router
from deeptutor.multi_user.models import KnowledgeResource


def _client(monkeypatch, base_dir: Path) -> TestClient:
    # Access checks have their own tests; these cases are about a broken progress file.
    monkeypatch.setattr(
        knowledge_router,
        "resolve_kb",
        lambda ref: KnowledgeResource(
            id=f"user:kb:{ref}", name=ref, base_dir=base_dir, source="user"
        ),
    )
    monkeypatch.setattr(knowledge_router, "_writable_kb", lambda ref: (None, ref, base_dir))
    app = FastAPI()
    app.include_router(knowledge_router.router, prefix="/api")
    return TestClient(app, raise_server_exceptions=False)


class _BrokenDisk:
    """A progress store on a disk that fails, as an I/O error would."""

    def __init__(self, *_args) -> None:
        pass

    def get_progress(self):
        raise OSError("disk detail that must not reach the student")

    def clear(self):
        raise OSError("disk detail that must not reach the student")


def _broken_progress(monkeypatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(knowledge_router, "ProgressTracker", _BrokenDisk)
    return tmp_path / "knowledge_bases"


def test_an_unreadable_progress_file_is_a_500_without_the_cause(monkeypatch, tmp_path, caplog):
    client = _client(monkeypatch, _broken_progress(monkeypatch, tmp_path))

    response = client.get("/api/knowledge-bases/kb/progress")

    assert response.status_code == 500
    assert response.json()["detail"] == knowledge_router._INTERNAL_ERROR
    assert "disk detail" not in response.text
    assert "Error reading progress for KB 'kb'" in caplog.text


def test_a_progress_file_that_cannot_be_cleared_is_a_500_without_the_cause(
    monkeypatch, tmp_path, caplog
):
    client = _client(monkeypatch, _broken_progress(monkeypatch, tmp_path))

    response = client.post("/api/knowledge-bases/kb/progress/clear")

    assert response.status_code == 500
    assert response.json()["detail"] == knowledge_router._INTERNAL_ERROR
    assert "disk detail" not in response.text
    assert "Error clearing progress for KB 'kb'" in caplog.text
