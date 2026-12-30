# Modified by the Gradus project, 2026.
"""One-KB moves retain bytes, assignments, and saved qualified references."""

from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
from types import SimpleNamespace

from fastapi import BackgroundTasks, HTTPException, UploadFile
import pytest

from deeptutor.multi_user.knowledge_access import (
    current_kb_manager,
    list_visible_knowledge_bases,
    resolve_kb,
)
from deeptutor.services.workspace import ContentWorkspaceService, WorkspaceError
from deeptutor.services.workspace.context import workspace_context
from deeptutor.services.workspace.kb_move import move_kb, preview_kb_move
from deeptutor.services.workspace.knowledge import qualified_kb_id

EXPLICIT_SCOPE_ERROR = "Explicit content workspaces are no longer supported."


@pytest.fixture(autouse=True)
def library_search_service(library_search):
    """KB moves inspect real service state even when these tests only move bytes."""
    return library_search


def _make_kb(name: str, marker: bytes) -> None:
    manager = current_kb_manager()
    folder = manager.base_dir / name
    (folder / "raw").mkdir(parents=True)
    (folder / "raw" / "source.pdf").write_bytes(marker)
    (folder / "metadata.json").write_text(json.dumps({"library_search_label": f"synthetic-{name}"}))
    from deeptutor.knowledge.document_registry import register_library_document

    register_library_document(folder / "metadata.json", "source.pdf")
    (folder / "version-1" / "index").parent.mkdir()
    (folder / "version-1" / "index").write_bytes(b"index:" + marker)
    manager.config = manager._load_config()
    manager.config.setdefault("knowledge_bases", {})[name] = {
        "path": name,
        "rag_provider": "library_search",
        "status": "ready",
        "description": "an atlas",
    }
    manager._save_config()


def test_move_one_kb_to_an_explicit_workspace_is_rejected(as_user, explicit_admin):
    with as_user("alice"):
        _make_kb("atlas", b"source-pixels")
        source_manager = current_kb_manager()
        source_manager.config = source_manager._load_config()
        source_manager.config["defaults"] = {"default_kb": "atlas"}
        source_manager._save_config()
        service = ContentWorkspaceService()
        destination = service.create_workspace("Research")
        destination_id = destination["workspace_id"]
        old_id = qualified_kb_id("atlas")
        consumer = service.create_workspace("Consumer", resources={"knowledge_bases": [old_id]})

        with pytest.raises(WorkspaceError, match=EXPLICIT_SCOPE_ERROR):
            preview_kb_move(old_id, destination_id)
        with pytest.raises(WorkspaceError, match=EXPLICIT_SCOPE_ERROR):
            move_kb(old_id, destination_id)
        assert "atlas" in current_kb_manager().list_knowledge_bases()
        assert current_kb_manager()._load_config()["defaults"]["default_kb"] == "atlas"
        assert (
            current_kb_manager().base_dir / "atlas" / "raw" / "source.pdf"
        ).read_bytes() == b"source-pixels"
        selected = next(
            row for row in service._catalog() if row["workspace_id"] == consumer["workspace_id"]
        )
        assert selected["resources"]["knowledge_bases"] == [old_id]


def test_move_to_an_explicit_workspace_does_not_touch_the_source_catalog(as_user):
    with as_user("alice"):
        _make_kb("atlas", b"source")
        service = ContentWorkspaceService()
        destination = service.create_workspace("Research")["workspace_id"]
        source_id = qualified_kb_id("atlas")
        with pytest.raises(WorkspaceError, match=EXPLICIT_SCOPE_ERROR):
            preview_kb_move(source_id, destination)
        with pytest.raises(WorkspaceError, match=EXPLICIT_SCOPE_ERROR):
            move_kb(source_id, destination)
        assert (
            current_kb_manager().base_dir / "atlas" / "raw" / "source.pdf"
        ).read_bytes() == b"source"


def test_explicit_workspace_move_leaves_source_and_assignment_unchanged(as_user, explicit_admin):
    with as_user("alice"):
        _make_kb("atlas", b"source")
        service = ContentWorkspaceService()
        destination = service.create_workspace("Research")["workspace_id"]
        old_id = qualified_kb_id("atlas")
        consumer = service.create_workspace("Consumer", resources={"knowledge_bases": [old_id]})
        with pytest.raises(WorkspaceError, match=EXPLICIT_SCOPE_ERROR):
            move_kb(old_id, destination)
        assert "atlas" in current_kb_manager().list_knowledge_bases()
        assert (
            current_kb_manager().base_dir / "atlas" / "raw" / "source.pdf"
        ).read_bytes() == b"source"
        row = next(
            row for row in service._catalog() if row["workspace_id"] == consumer["workspace_id"]
        )
        assert row["resources"]["knowledge_bases"] == [old_id]
        assert resolve_kb(old_id).base_dir == current_kb_manager().base_dir


def test_legacy_account_selection_stays_in_the_default_scope(as_user):
    from deeptutor.core.errors import AccessError

    with as_user("alice"):
        _make_kb("atlas", b"source")
        destination = ContentWorkspaceService().create_workspace("Research")["workspace_id"]
        with pytest.raises(WorkspaceError, match=EXPLICIT_SCOPE_ERROR):
            move_kb(qualified_kb_id("atlas"), destination)
        assert resolve_kb("user:kb:atlas").id == "account:alice:kb:atlas"
    with as_user("bob"):
        with pytest.raises(AccessError):
            resolve_kb("user:kb:atlas")


def test_saved_general_chat_legacy_selection_stays_in_the_default_scope(as_user):
    with as_user("alice"):
        _make_kb("atlas", b"source")
        service = ContentWorkspaceService()
        service.general_binding()
        general_id = service._builtin_id("general")
        # Older chat catalogs stored role-prefixed IDs before the qualified
        # account/workspace resource scheme existed.
        with service._catalog_connection() as conn:
            record = conn.execute(
                "SELECT payload FROM workspaces WHERE id = ?", (general_id,)
            ).fetchone()
            row = json.loads(record[0])
            row["resources"] = {"knowledge_bases": ["user:kb:atlas"]}
            conn.execute(
                "UPDATE workspaces SET payload = ? WHERE id = ?",
                (json.dumps(row), general_id),
            )
        destination = service.create_workspace("Research")["workspace_id"]
        with pytest.raises(WorkspaceError, match=EXPLICIT_SCOPE_ERROR):
            preview_kb_move(qualified_kb_id("atlas"), destination)
        with workspace_context():
            assert resolve_kb("user:kb:atlas").id == "account:alice:kb:atlas"
            assert [item["id"] for item in list_visible_knowledge_bases()] == [
                "user:kb:atlas"
            ]
        general = next(row for row in service._catalog() if row["workspace_id"] == general_id)
        assert general["resources"]["knowledge_bases"] == ["user:kb:atlas"]


def test_legacy_admin_selection_redirects_only_in_admin_account(as_user):
    with as_user("operator", role="admin"):
        _make_kb("atlas", b"source")
        destination = ContentWorkspaceService().create_workspace("Research")["workspace_id"]
        with pytest.raises(WorkspaceError, match=EXPLICIT_SCOPE_ERROR):
            move_kb(qualified_kb_id("atlas"), destination)
        assert resolve_kb("admin:kb:atlas").id == "admin:kb:atlas"


def test_explicit_workspace_move_respects_the_default_selection(as_user, explicit_admin):
    with as_user("alice"):
        _make_kb("selected", b"other")
        _make_kb("atlas", b"source")
        service = ContentWorkspaceService()
        service.update_workspace(
            service._builtin_id("general"),
            resources={"knowledge_bases": [qualified_kb_id("selected")]},
        )
        destination = service.create_workspace("Research")["workspace_id"]
        with pytest.raises(WorkspaceError, match=EXPLICIT_SCOPE_ERROR):
            preview_kb_move(qualified_kb_id("atlas"), destination)
        assert "atlas" in current_kb_manager().list_knowledge_bases()
        general = next(
            row for row in service._catalog() if row["workspace_id"] == service._builtin_id("general")
        )
        assert general["resources"]["knowledge_bases"] == [qualified_kb_id("selected")]


def test_rejected_explicit_move_does_not_reserve_the_default_kb_name(as_user):
    with as_user("alice"):
        _make_kb("atlas", b"source")
        destination = ContentWorkspaceService().create_workspace("Research")["workspace_id"]
        manager = current_kb_manager()
        with pytest.raises(WorkspaceError, match=EXPLICIT_SCOPE_ERROR):
            move_kb(qualified_kb_id("atlas"), destination)
        assert "atlas" in manager._load_config()["knowledge_bases"]
        assert resolve_kb("user:kb:atlas").id == "account:alice:kb:atlas"


@pytest.mark.asyncio
async def test_create_rejects_an_explicit_storage_workspace(as_user, monkeypatch):
    from deeptutor.services import config

    monkeypatch.setattr(config, "load_config_with_main", lambda *_args: {})
    from deeptutor.api.routers import knowledge
    from deeptutor.services.workspace.knowledge import library_request

    with as_user("alice"):
        destination = ContentWorkspaceService().create_workspace("Research")["workspace_id"]
        seen = []

        async def fake_create(*_args):
            seen.append(knowledge._current_kb_base_dir())
            return {"name": "new"}

        monkeypatch.setattr(knowledge, "_create_knowledge_base_owned", fake_create)
        token = library_request.set(True)
        try:
            with pytest.raises(HTTPException) as caught:
                await knowledge.create_knowledge_base(
                    BackgroundTasks(),
                    name="new",
                    files=[],
                    rag_provider="library_search",
                    rel_paths=[],
                    embedding_model="",
                    storage_workspace_id=destination,
                )
        finally:
            library_request.reset(token)
        assert caught.value.status_code == 400
        assert caught.value.detail == EXPLICIT_SCOPE_ERROR
        assert seen == []


@pytest.mark.asyncio
async def test_uploaded_create_rejects_an_explicit_storage_workspace(as_user, monkeypatch):
    from deeptutor.services import config

    monkeypatch.setattr(config, "load_config_with_main", lambda *_args: {})
    from deeptutor.api.routers import knowledge
    from deeptutor.knowledge.initializer import KnowledgeBaseInitializer
    from deeptutor.services.config import get_kb_config_service
    from deeptutor.services.workspace.knowledge import library_request

    with as_user("alice"):
        destination = ContentWorkspaceService().create_workspace("Research")["workspace_id"]
        account_root = current_kb_manager().base_dir
        seen = []

        async def fake_process(self):
            seen.append(knowledge._current_kb_base_dir())
            get_kb_config_service().set_kb_config(self.kb_name, {"indexed_in_scope": True})

        monkeypatch.setattr(KnowledgeBaseInitializer, "process_documents", fake_process)
        background = BackgroundTasks()
        token = library_request.set(True)
        try:
            with pytest.raises(HTTPException) as caught:
                await knowledge.create_knowledge_base(
                    background,
                    name="atlas",
                    files=[UploadFile(file=BytesIO(b"grounded text"), filename="source.txt")],
                    rag_provider="library_search",
                    rel_paths=[],
                    embedding_model="",
                    storage_workspace_id=destination,
                )
        finally:
            library_request.reset(token)

        assert caught.value.status_code == 400
        assert caught.value.detail == EXPLICIT_SCOPE_ERROR
        assert "atlas" not in current_kb_manager()._load_config()["knowledge_bases"]
        assert seen == []
        assert not (account_root / "atlas").exists()


@pytest.mark.asyncio
async def test_upload_to_a_kb_keeps_the_default_storage_scope(as_user, monkeypatch):
    from deeptutor.services import config

    monkeypatch.setattr(config, "load_config_with_main", lambda *_args: {})
    from deeptutor.api.routers import knowledge
    from deeptutor.services.config import get_kb_config_service
    from deeptutor.services.workspace.knowledge import library_request

    with as_user("alice"):
        _make_kb("atlas", b"original")
        account_root = current_kb_manager().base_dir
        seen = []

        class FakeAdder:
            rag_provider = "library_search"

            def __init__(self, **_kwargs):
                pass

            def add_documents(self, paths, **_kwargs):
                return paths

            async def process_new_documents(self, paths):
                return SimpleNamespace(
                    processed_count=len(paths), has_failures=False, failures=[], textless=[]
                )

            def update_metadata(self, _count):
                seen.append(knowledge._current_kb_base_dir())
                get_kb_config_service().set_kb_config("atlas", {"uploaded_in_scope": True})

        monkeypatch.setattr(knowledge, "DocumentAdder", FakeAdder)
        background = BackgroundTasks()
        token = library_request.set(True)
        try:
            result = await knowledge.upload_files(
                "atlas",
                background,
                files=[UploadFile(file=BytesIO(b"second source"), filename="new.txt")],
                rag_provider=None,
                rel_paths=[],
                dest_subdir=None,
            )
        finally:
            library_request.reset(token)
        assert result["task_id"]
        await background()
        assert seen == [account_root]
        assert (
            current_kb_manager()._load_config()["knowledge_bases"]["atlas"]["uploaded_in_scope"]
            is True
        )
        assert (account_root / "atlas" / "raw" / "new.txt").read_bytes() == b"second source"
