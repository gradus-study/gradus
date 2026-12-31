# Modified by the Gradus project, 2026.
"""Resource selections preserve old access and narrow every runtime entry point."""

from fastapi import HTTPException
import pytest

from deeptutor.core.errors import AccessError
from deeptutor.multi_user.knowledge_access import (
    current_kb_manager,
    list_visible_knowledge_bases,
    resolve_kb,
)
from deeptutor.services.skill.runtime import runtime_skills, skill_manifest
from deeptutor.services.skill.service import get_skill_service
from deeptutor.services.workspace import WorkspaceError
from deeptutor.services.workspace.context import workspace_context
from deeptutor.services.workspace.knowledge import (
    knowledge_catalog,
    knowledge_catalog_names,
    library_request,
    qualified_kb_id,
    resolve_selected,
)
from deeptutor.services.workspace.resources import (
    current_resources,
    resource_catalog,
    turn_resource_selection,
)
from deeptutor.tools.builtin import ReadSkillTool
from tests._support.libraries import create_library


@pytest.fixture(autouse=True)
def shared_skill_owner(make_user):
    make_user("catalog-admin", role="admin")


def write_skill(root, name, text, *, always=False):
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(
        f"---\ndescription: {text}\nalways: {str(always).lower()}\n---\n{text}"
    )


def test_skill_sources_rejects_legacy_workspace_scope():
    from deeptutor.services.skill.runtime import skill_sources

    with pytest.raises(WorkspaceError, match="no longer supported"):
        list(skill_sources(workspace_id="legacy"))


@pytest.mark.asyncio
async def test_account_skills_and_per_turn_selection(as_user):
    with as_user("alice"):
        write_skill(get_skill_service().root, "research", "account version", always=True)
        write_skill(get_skill_service().root, "other", "other version")
        with workspace_context():
            assert current_resources().skills is None
            assert "account version" in skill_manifest()
        with turn_resource_selection(skills=["research"]):
            assert set(runtime_skills()) == {"research"}
            assert "account version" in skill_manifest()
            assert not (await ReadSkillTool().execute(name="other")).success
            assert "account version" in (await ReadSkillTool().execute(name="research")).content
        with turn_resource_selection(skills=["other"]):
            assert "account version" not in skill_manifest()
            assert not (await ReadSkillTool().execute(name="research")).success
        with workspace_context():
            assert "account version" in skill_manifest()


def test_default_word_never_replaces_an_unselected_library(as_user):
    with as_user("alice"):
        for name in ("Algebra", "默认"):
            create_library(current_kb_manager(), name)
        with workspace_context():
            for reference in ("默认", "user:kb:默认", "account:kb:默认"):
                assert resolve_kb(reference, require_write=True).name == "默认"
                with pytest.raises(AccessError, match="not assigned"):
                    resolve_selected(reference, ["account:kb:Algebra"], require_write=True)
            assert resolve_selected("default", ["account:kb:Algebra"]).name == "Algebra"


def test_name_catalog_lists_only_the_default_account_library(as_user):
    with as_user("alice"):
        create_library(current_kb_manager(), "account-notes")

        assert knowledge_catalog_names() == ["account-notes"]


def test_an_id_that_ends_in_a_default_word_opens_nothing_else(as_user):
    with as_user("alice"):
        create_library(current_kb_manager(), "Algebra")
        references = ("account:kb:默认", "user:kb:默认")
        for reference in references:
            with pytest.raises(AccessError):
                resolve_kb(reference, require_write=True)
        assert resolve_kb("默认").name == "Algebra"
        with workspace_context():
            for reference in references:
                with pytest.raises(AccessError):
                    resolve_selected(reference, ["account:kb:Algebra"], require_write=True)
            assert resolve_selected("默认", ["account:kb:Algebra"]).name == "Algebra"


def test_knowledge_origins_selection_and_grants(as_user):
    with as_user("alice"):
        create_library(current_kb_manager(), "same")
        global_id = qualified_kb_id("same")
        local_id = "workspace:retired:kb:same"
        assert global_id == "account:kb:same"
        assert global_id in {r["id"] for r in knowledge_catalog()}
        assert local_id not in {r["id"] for r in knowledge_catalog()}
        with workspace_context():
            assert [r["name"] for r in list_visible_knowledge_bases()] == ["same"]
            account_root = resolve_kb(global_id).base_dir
            assert resolve_kb("same").base_dir == account_root
            with pytest.raises(AccessError):
                resolve_kb(local_id)
            with pytest.raises(AccessError):
                resolve_kb("admin:kb:same")
            token = library_request.set(True)
            try:
                assert [r["name"] for r in list_visible_knowledge_bases()] == ["same"]
                assert resolve_kb(global_id).base_dir == account_root
                with pytest.raises(AccessError):
                    resolve_kb(local_id)
            finally:
                library_request.reset(token)
    with as_user("bob"):
        with pytest.raises(AccessError):
            resolve_kb(global_id)
        with pytest.raises(AccessError):
            resolve_kb(local_id)


def test_inherited_workspace_does_not_share_account_kbs(as_user):
    import json

    with as_user("alice"):
        account_manager = current_kb_manager()
        create_library(account_manager, "notes")
        # Persist a retired account-level subagent entry directly to verify that
        # inherited workspaces no longer surface it from account storage.
        config_path = account_manager.base_dir / "kb_config.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config.setdefault("knowledge_bases", {})["my-agent"] = {
            "type": "subagent",
            "agent_kind": "codex",
        }
        config_path.write_text(json.dumps(config), encoding="utf-8")

        with workspace_context():
            assert [r["name"] for r in list_visible_knowledge_bases()] == ["notes"]


@pytest.mark.parametrize("kind", ["subagent", "unknown_external", "book", None])
def test_visible_catalog_hides_unsupported_pointers_without_blocking_owner_removal(as_user, kind):
    with as_user("alice"):
        manager = current_kb_manager()
        create_library(manager, "notes")
        manager.register_linked_kb(
            "linked-notes", str(manager.base_dir / "notes"), "library_search"
        )
        local = manager.base_dir / "retired" / "raw"
        local.mkdir(parents=True)
        document = local / "unrelated.txt"
        document.write_text("Synthetic local document.", encoding="utf-8")
        entry = {"external_path": str(manager.base_dir / "notes")}
        if kind is not None:
            entry["type"] = kind
        manager.config["knowledge_bases"]["retired"] = entry
        manager._save_config()

        with workspace_context():
            assert [r["name"] for r in list_visible_knowledge_bases()] == [
                "linked-notes",
                "notes",
            ]
            assert [r["name"] for r in knowledge_catalog()] == ["linked-notes", "notes"]

        assert manager.list_knowledge_bases() == ["linked-notes", "notes", "retired"]
        resource = resolve_kb("user:kb:retired", require_write=True)
        assert resource.name == "retired"
        with pytest.raises(ValueError, match="Unsupported knowledge base type"):
            manager.get_knowledge_base_path(resource.name)
        assert manager.delete_knowledge_base(resource.name, confirm=True)
        assert manager.get_kb_entry("retired") is None
        assert document.read_text(encoding="utf-8") == "Synthetic local document."
        assert (manager.base_dir / "notes").is_dir()


def test_explicit_learning_sources_allow_reads_without_changing_workspace_or_write_access(as_user):
    from deeptutor.services.workspace.context import current_workspace_id
    from deeptutor.services.workspace.knowledge import learning_source_access

    with as_user("alice"):
        create_library(current_kb_manager(), "notes")
        source = qualified_kb_id("notes")
        with workspace_context():
            assert resolve_kb(source).name == "notes"
            with learning_source_access([source]):
                assert resolve_kb(source).name == "notes"
                assert current_workspace_id() == ""
                assert resolve_kb(source, require_write=True).name == "notes"
            assert resolve_kb(source).name == "notes"
    with as_user("bob"), learning_source_access([source, "workspace:retired:kb:notes"]):
        with pytest.raises(AccessError):
            resolve_kb(source)
        with pytest.raises(AccessError):
            resolve_kb(source, require_write=True)
        with pytest.raises(AccessError):
            resolve_kb("workspace:retired:kb:notes")


def test_selection_persistence_missing_and_default(as_user):
    with as_user("alice"):
        inherited_manifest = skill_manifest()
        write_skill(get_skill_service().root, "one", "one")
        with turn_resource_selection(skills=["one"]):
            assert current_resources().skills == ["one"]
            assert current_resources().mcp is None
        get_skill_service().delete("one")
        with turn_resource_selection(skills=["one"]):
            assert runtime_skills() == {}
        with workspace_context():
            assert skill_manifest() == inherited_manifest
            assert current_resources().skills is None
        assert isinstance(resource_catalog()["mcp"], list)


@pytest.mark.asyncio
async def test_delete_kb_file_in_workspace(as_user, monkeypatch):
    from unittest.mock import AsyncMock, MagicMock

    from deeptutor.api.routers.knowledge import _record_material_adders, delete_kb_file
    from deeptutor.services.rag import factory
    from deeptutor.services.workspace import ContentWorkspaceService
    from deeptutor.services.workspace.context import workspace_context

    pipeline = MagicMock()
    pipeline.remove_document = AsyncMock(return_value=True)
    monkeypatch.setattr(factory, "get_pipeline", lambda *_args, **_kwargs: pipeline)

    with as_user("alice"):
        kb_name = "初中化学"

        with workspace_context():
            mgr = current_kb_manager()
            kb_dir = mgr.base_dir / kb_name
            kb_dir.mkdir(parents=True, exist_ok=True)
            mgr.config.setdefault("knowledge_bases", {})[kb_name] = {
                "rag_provider": "library_search",
                "status": "ready",
            }
            mgr._save_config()
            raw_dir = kb_dir / "raw"
            raw_dir.mkdir(parents=True, exist_ok=True)
            doc_file = raw_dir / "chapter1.pdf"
            doc_file.write_text("chemical equations")
            from tests._support.document_registry import register_documents

            doc_id = register_documents(
                kb_dir / "metadata.json", ["chapter1.pdf"], raw_dir=raw_dir
            )["chapter1.pdf"]
            _record_material_adders(kb_dir, ["chapter1.pdf"], "alice")

        assert doc_file.exists()
        qualified_ref = f"account:kb:{kb_name}"
        result = await delete_kb_file(qualified_ref, doc_id)
        assert result["status"] == "ok"
        assert not doc_file.exists()
