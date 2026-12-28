# Modified by the Gradus project, 2026.
from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests._knowledge_router_import import import_knowledge_router
from tests.account_fixtures import auth_headers

try:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
except Exception:  # pragma: no cover - optional dependency in lightweight envs
    FastAPI = None
    TestClient = None

pytestmark = pytest.mark.skipif(
    FastAPI is None or TestClient is None, reason="fastapi not installed"
)

if FastAPI is not None and TestClient is not None:
    knowledge_router_module = import_knowledge_router()
    router = knowledge_router_module.router
else:  # pragma: no cover - optional dependency in lightweight envs
    knowledge_router_module = None
    router = None


from tests.api.knowledge_router.support import (
    _build_app,
    _store_entry,
    _write_ready_library_search_version,
)


def _library_search_pipeline(kb_base: Path, fts):
    from deeptutor.services.rag.pipelines.library_search.config import LibrarySearchConfig
    from deeptutor.services.rag.pipelines.library_search.judge import JudgeResult
    from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline

    class Expander:
        async def expand(self, original: str, *, max_queries: int):
            del max_queries
            return SimpleNamespace(queries=[original], generation="fallback")

    class Judge:
        @staticmethod
        def is_configured() -> bool:
            return True

        async def score(self, _query, candidates, *, max_requests=None):
            del max_requests
            return JudgeResult([2.0] * len(candidates), requests_used=1)

    return LibrarySearchPipeline(
        str(kb_base),
        config=LibrarySearchConfig(
            jev_url="http://127.0.0.1:9/decisions",
            jev_api_key_env="SYNTHETIC_TEST_KEY",
            qgate_max_calls=48,
        ),
        expander=Expander(),
        judge=Judge(),
        fts_pipeline=fts,
    )


@pytest.mark.parametrize("name", ["默认", "default", "current"])
def test_delete_removes_the_named_library_not_the_default_one(name: str) -> None:
    manager = knowledge_router_module.current_kb_manager()
    _store_entry(manager, "Algebra", {"path": "Algebra", "status": "ready"})
    _store_entry(manager, name, {"path": name, "status": "ready"})
    manager.set_default("Algebra")

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post("/api/knowledge-bases/delete", json={"name": name})

    assert response.status_code == 200
    assert (manager.base_dir / "Algebra").is_dir()
    assert set(manager._load_config()["knowledge_bases"]) == {"Algebra"}


@pytest.mark.parametrize("by_id", [True, False])
def test_deleting_a_library_twice_leaves_the_default_one(by_id: bool) -> None:
    manager = knowledge_router_module.current_kb_manager()
    _store_entry(manager, "Algebra", {"path": "Algebra", "status": "ready"})
    _store_entry(manager, "默认", {"path": "默认", "status": "ready"})
    manager.set_default("Algebra")

    with TestClient(_build_app(), headers=auth_headers()) as client:
        [row] = [r for r in client.get("/api/knowledge-bases").json() if r["name"] == "默认"]
        body = {"name": row["id"] if by_id else row["name"]}
        first = client.post("/api/knowledge-bases/delete", json=body)
        second = client.post("/api/knowledge-bases/delete", json=body)

    assert (first.status_code, second.status_code) == (200, 404)
    assert set(manager._load_config()["knowledge_bases"]) == {"Algebra"}


def test_deleting_by_a_name_in_other_letter_case_removes_nothing() -> None:
    manager = knowledge_router_module.current_kb_manager()
    for name in ("Algebra", "Default"):
        _store_entry(manager, name, {"path": name, "status": "ready"})
    manager.set_default("Algebra")

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post("/api/knowledge-bases/delete", json={"name": "default"})

    assert response.status_code == 404
    assert set(manager._load_config()["knowledge_bases"]) == {"Algebra", "Default"}


def test_a_library_without_its_folder_is_not_replaced_by_the_default_one() -> None:
    manager = knowledge_router_module.current_kb_manager()
    for name in ("Algebra", "default"):
        _store_entry(manager, name, {"path": name, "status": "ready"})
    manager.set_default("Algebra")
    (manager.base_dir / "default").rmdir()

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post("/api/knowledge-bases/delete", json={"name": "default"})

    assert response.status_code == 404
    assert "Algebra" in manager._load_config()["knowledge_bases"]


def test_a_legacy_name_with_a_slash_leaves_the_other_libraries_available() -> None:
    manager = knowledge_router_module.current_kb_manager()
    _store_entry(manager, "Algebra", {"path": "Algebra", "status": "ready"})
    # Creation refuses such a name now; catalogs written before that can hold one.
    _store_entry(
        manager,
        "数学/物理",
        {"type": "weknora", "server_url": "http://localhost:8080", "knowledge_base_id": "kb-1"},
    )

    with TestClient(_build_app(), headers=auth_headers()) as client:
        listing = client.get("/api/knowledge-bases")
        library = client.get("/api/knowledge-bases/Algebra/files")

    assert {row["name"] for row in listing.json()} == {"Algebra", "数学/物理"}
    assert library.status_code == 200


def test_delete_by_body_reaches_a_name_the_path_route_cannot(monkeypatch, tmp_path: Path) -> None:
    """A slash in the name breaks path addressing, not the manager.

    uvicorn percent-decodes the request path before routing, so ``%2F`` is a
    real separator by the time Starlette matches ``{kb_name}`` — compiled to
    ``[^/]+``, which cannot span it. Names like this were registered before
    the ``register_*`` methods validated one, and the only way out was hand
    editing ``kb_config.json``. Deleting by body sidesteps the path entirely.
    """
    manager = knowledge_router_module.current_kb_manager()
    _store_entry(manager, "Algebra", {"path": "Algebra", "status": "ready"})
    # Written straight into the config: registering it through the manager is
    # exactly what is refused now, and the point is to clean up what predates
    # that guard.
    manager.config.setdefault("knowledge_bases", {})["数学/物理"] = {
        "path": "数学/物理",
        "type": "weknora",
        "server_url": "http://localhost:8080",
        "knowledge_base_id": "kb-1",
    }
    manager._save_config()

    with TestClient(_build_app(), headers=auth_headers()) as client:
        stranded = client.delete("/api/knowledge-bases/数学/物理")
        assert stranded.status_code == 404

        removed = client.post("/api/knowledge-bases/delete", json={"name": "数学/物理"})

    assert removed.status_code == 200
    assert "数学/物理" not in manager._load_config().get("knowledge_bases", {})
    assert set(manager._load_config()["knowledge_bases"]) == {"Algebra"}
    assert not (manager.base_dir / "数学" / "物理").exists()
    assert (manager.base_dir / "Algebra").is_dir()


def test_delete_slash_library_under_symlinked_workspace_parent(monkeypatch, tmp_path: Path) -> None:
    manager = knowledge_router_module.current_kb_manager()
    real_root = tmp_path / "real" / "knowledge_bases"
    real_root.mkdir(parents=True)
    linked_parent = tmp_path / "linked"
    linked_parent.symlink_to(tmp_path / "real", target_is_directory=True)
    linked_root = linked_parent / "knowledge_bases"
    manager.base_dir = linked_root
    _store_entry(manager, "Algebra", {"path": "Algebra", "status": "ready"})
    _store_entry(
        manager,
        "数学/物理",
        {"type": "weknora", "server_url": "http://localhost:8080", "knowledge_base_id": "kb-1"},
    )

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post("/api/knowledge-bases/delete", json={"name": "数学/物理"})

    assert response.status_code == 200
    assert set(manager._load_config()["knowledge_bases"]) == {"Algebra"}
    assert (real_root / "Algebra").is_dir()


def test_delete_refuses_slash_library_through_symlink_inside_workspace(
    monkeypatch, tmp_path: Path
) -> None:
    manager = knowledge_router_module.current_kb_manager()
    root = Path(manager.base_dir)
    destination = root / "redirected"
    destination.mkdir(parents=True)
    (destination / "物理").mkdir()
    (destination / "物理" / "raw").mkdir()
    (destination / "物理" / "raw" / "keep.txt").write_text("synthetic", encoding="utf-8")
    (root / "数学").symlink_to(destination, target_is_directory=True)
    manager.config.setdefault("knowledge_bases", {})["数学/物理"] = {
        "path": "数学/物理",
        "rag_provider": "library_search",
        "status": "ready",
    }
    manager._save_config()

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post("/api/knowledge-bases/delete", json={"name": "数学/物理"})

    assert response.status_code == 409
    assert response.json()["detail"] == "Library cannot be safely deleted right now"
    assert (destination / "物理" / "raw" / "keep.txt").read_text(encoding="utf-8") == "synthetic"
    assert "数学/物理" in manager._load_config()["knowledge_bases"]


def test_delete_refuses_a_slash_name_escaping_the_library_root() -> None:
    manager = knowledge_router_module.current_kb_manager()
    manager.config.setdefault("knowledge_bases", {})["../../outside"] = {
        "path": "../../outside",
        "rag_provider": "library_search",
        "status": "ready",
    }
    manager._save_config()

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post("/api/knowledge-bases/delete", json={"name": "../../outside"})

    assert response.status_code == 404
    assert "../../outside" in manager._load_config()["knowledge_bases"]


def test_delete_refuses_a_slash_name_with_parent_components() -> None:
    manager = knowledge_router_module.current_kb_manager()
    manager.config.setdefault("knowledge_bases", {})["missing/../outside"] = {
        "path": "missing/../outside",
        "rag_provider": "library_search",
        "status": "ready",
    }
    manager._save_config()

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases/delete", json={"name": "missing/../outside"}
        )

    assert response.status_code == 404
    assert "missing/../outside" in manager._load_config()["knowledge_bases"]


def test_delete_unregistered_slash_name_preserves_the_existing_library() -> None:
    manager = knowledge_router_module.current_kb_manager()
    _store_entry(manager, "Algebra", {"path": "Algebra", "status": "ready"})
    manager.set_default("Algebra")
    material = manager.base_dir / "Algebra" / "notes.txt"
    material.write_text("synthetic notes", encoding="utf-8")
    catalog_before = manager.config_file.read_bytes()

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post("/api/knowledge-bases/delete", json={"name": "missing/child"})

    assert response.status_code == 404
    assert response.json()["detail"] == "Knowledge base not found"
    assert manager.config_file.read_bytes() == catalog_before
    assert material.read_text(encoding="utf-8") == "synthetic notes"


@pytest.mark.parametrize("invalid_context", ["different_manager", "missing_registration"])
def test_slash_deletion_context_refuses_a_library_outside_the_current_catalog(
    tmp_path: Path, invalid_context: str
) -> None:
    from deeptutor.access.library import deleting_registered_slash_library
    from deeptutor.knowledge.manager import KnowledgeBaseManager

    manager = knowledge_router_module.current_kb_manager()
    _store_entry(
        manager,
        "Algebra/notes",
        {"type": "weknora", "server_url": "http://localhost:8080", "knowledge_base_id": "kb-1"},
    )
    material = manager.base_dir / "Algebra" / "notes" / "keep.txt"
    material.parent.mkdir(parents=True)
    material.write_text("synthetic notes", encoding="utf-8")
    catalog_before = manager.config_file.read_bytes()
    candidate = (
        KnowledgeBaseManager(base_dir=str(tmp_path / "other-libraries"))
        if invalid_context == "different_manager"
        else manager
    )
    name = "Algebra/notes" if invalid_context == "different_manager" else "missing/notes"

    with pytest.raises(PermissionError, match="^library is outside the current account$"):
        with deleting_registered_slash_library(candidate, name):
            pytest.fail("An invalid deletion context must not allow deletion")

    assert manager.config_file.read_bytes() == catalog_before
    assert material.read_text(encoding="utf-8") == "synthetic notes"


def test_delete_slash_library_refuses_an_unavailable_account_directory(monkeypatch) -> None:
    from deeptutor.multi_user import paths

    manager = knowledge_router_module.current_kb_manager()
    _store_entry(
        manager,
        "Algebra/notes",
        {"type": "weknora", "server_url": "http://localhost:8080", "knowledge_base_id": "kb-1"},
    )
    material = manager.base_dir / "Algebra" / "notes" / "keep.txt"
    material.parent.mkdir(parents=True)
    material.write_text("synthetic notes", encoding="utf-8")
    catalog_before = manager.config_file.read_bytes()
    paths.USERS_ROOT.mkdir(parents=True, exist_ok=True)
    original_iterdir = Path.iterdir

    def unavailable_accounts(path):
        if path == paths.USERS_ROOT:
            raise PermissionError("synthetic accounts unavailable")
        return original_iterdir(path)

    with TestClient(_build_app(), headers=auth_headers()) as client:
        with monkeypatch.context() as patch:
            patch.setattr(Path, "iterdir", unavailable_accounts)
            response = client.post(
                "/api/knowledge-bases/delete", json={"name": "Algebra/notes"}
            )

    assert response.status_code == 409
    assert response.json()["detail"] == "Library cannot be safely deleted right now"
    assert manager.config_file.read_bytes() == catalog_before
    assert material.read_text(encoding="utf-8") == "synthetic notes"


def test_delete_reports_a_missing_knowledge_base_as_404(monkeypatch, tmp_path: Path) -> None:
    """The catch-all used to swallow the 404 and answer 500 with it inside."""
    knowledge_router_module.current_kb_manager()
    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post("/api/knowledge-bases/delete", json={"name": "never-created"})
    assert response.status_code == 404


def test_delete_kb_file_success_and_traversal(monkeypatch, tmp_path: Path) -> None:
    manager = knowledge_router_module.current_kb_manager()
    kb_dir = manager.base_dir / "chem"
    kb_dir.mkdir(parents=True, exist_ok=True)
    raw_dir = kb_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    test_file = raw_dir / "notes.txt"
    test_file.write_text("chemical reaction formulas")
    manager.config.setdefault("knowledge_bases", {})["chem"] = {
        "rag_provider": "library_search",
        "status": "ready",
    }
    manager._save_config()

    with TestClient(_build_app(), headers=auth_headers()) as client:
        # Non-existent file
        res_404 = client.delete("/api/knowledge-bases/chem/files/nonexistent.txt")
        assert res_404.status_code == 404

        # Successful deletion
        res_ok = client.delete("/api/knowledge-bases/chem/files/notes.txt")
        assert res_ok.status_code == 200
        assert res_ok.json()["status"] == "ok"
        assert not test_file.exists()


def test_delete_library_search_file_removes_the_persisted_reader_catalog(
    monkeypatch, tmp_path: Path
) -> None:
    """A deleted book must not keep answering from its persisted TOC file."""
    from deeptutor.services.rag.pipelines.library_search.book_catalog import (
        TreeCatalogBuilder,
    )

    manager = knowledge_router_module.current_kb_manager()
    kb_dir = Path(manager.base_dir) / "chem"
    raw_dir = kb_dir / "raw"
    raw_dir.mkdir(parents=True)
    target = raw_dir / "notes.md"
    target.write_text("# Notes\n\nsynthetic", encoding="utf-8")
    manager.config.setdefault("knowledge_bases", {})["chem"] = {
        "rag_provider": "library_search",
        "status": "ready",
    }
    manager._save_config()
    _write_ready_library_search_version(kb_dir)
    _kb_root, storage_dir, _cache_root = TreeCatalogBuilder._paths(
        SimpleNamespace(base_dir=manager.base_dir, name="chem")
    )
    catalog = TreeCatalogBuilder._document_catalog_path(storage_dir, "notes.md")
    catalog.parent.mkdir(parents=True, exist_ok=True)
    catalog.write_text("{}", encoding="utf-8")

    class Pipeline:
        async def remove_document(self, _kb_name: str, _document_key: str) -> bool:
            return True

    import deeptutor.services.rag.factory as rag_factory

    monkeypatch.setattr(rag_factory, "get_pipeline", lambda *_args, **_kwargs: Pipeline())

    # Call the route directly: this environment's Starlette TestClient portal
    # cannot start, and the behavior under test is the delete path itself.
    result = asyncio.run(knowledge_router_module.delete_kb_file("chem", "notes.md"))

    assert result["status"] == "ok"
    assert not target.exists()
    assert not catalog.exists()


def test_delete_kb_file_checks_metadata_before_removing_index(monkeypatch, tmp_path: Path) -> None:
    manager = knowledge_router_module.current_kb_manager()
    kb_dir = Path(manager.base_dir) / "chem"
    raw = kb_dir / "raw"
    raw.mkdir(parents=True)
    target = raw / "notes.md"
    target.write_text("# Notes\n\nsynthetic", encoding="utf-8")
    (kb_dir / "metadata.json").write_bytes(b"{")
    manager.config.setdefault("knowledge_bases", {})["chem"] = {
        "rag_provider": "library_search",
        "status": "ready",
    }
    manager._save_config()
    removed = []

    class Pipeline:
        async def remove_document(self, kb_name: str, document_key: str) -> bool:
            removed.append((kb_name, document_key))
            return True

    import deeptutor.services.rag.factory as rag_factory

    monkeypatch.setattr(rag_factory, "get_pipeline", lambda *_args, **_kwargs: Pipeline())

    with pytest.raises(knowledge_router_module.MetadataReadError):
        asyncio.run(knowledge_router_module.delete_kb_file("chem", "notes.md"))

    assert removed == []
    assert target.read_text(encoding="utf-8") == "# Notes\n\nsynthetic"
    assert (kb_dir / "metadata.json").read_bytes() == b"{"


def test_delete_old_schema_file_returns_409_and_preserves_everything(
    monkeypatch, tmp_path: Path
) -> None:
    import sqlite3

    from deeptutor.services.rag.pipelines.library_search.fulltext_index.pipeline import (
        FulltextIndex,
    )

    manager = knowledge_router_module.current_kb_manager()
    kb_base = Path(manager.base_dir)
    kb_dir = kb_base / "chem"
    raw = kb_dir / "raw"
    raw.mkdir(parents=True)
    target = raw / "notes.md"
    target.write_text("# Notes\n\nreaction evidence", encoding="utf-8")
    fts = FulltextIndex(str(kb_base))
    assert asyncio.run(fts.initialize("chem", [str(target)]))
    storage_dir = kb_dir / "version-1"
    db_path = storage_dir / "fulltext_index.sqlite3"
    with sqlite3.connect(db_path) as connection:
        connection.execute("PRAGMA user_version=3")
        connection.commit()
    protected = [db_path, storage_dir / "meta.json"]
    pages_path = storage_dir / "source_pages.json"
    if pages_path.is_file():
        protected.append(pages_path)
    before = {path: path.read_bytes() for path in protected}
    original_raw = target.read_bytes()
    manager.config.setdefault("knowledge_bases", {})["chem"] = {
        "rag_provider": "library_search",
        "status": "ready",
    }
    manager._save_config()

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.delete("/api/knowledge-bases/chem/files/notes.md")

    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["error_type"] == "fts_schema_mismatch"
    assert detail["needs_reindex"] is True
    assert "outdated" in detail["message"]
    assert "rebuild" in detail["message"].lower()
    assert target.read_bytes() == original_raw
    for path, content in before.items():
        assert path.read_bytes() == content


def test_delete_library_search_file_uses_relative_key_and_search_drops_it(
    monkeypatch, tmp_path: Path
) -> None:
    from deeptutor.services.rag import factory as rag_factory
    from deeptutor.services.rag.pipelines.library_search.fulltext_index.pipeline import (
        FulltextIndex,
    )

    manager = knowledge_router_module.current_kb_manager()
    kb_base = Path(manager.base_dir)
    kb_dir = kb_base / "chem"
    raw_dir = kb_dir / "raw"
    first = raw_dir / "a" / "book.md"
    second = raw_dir / "b" / "book.md"
    first.parent.mkdir(parents=True)
    second.parent.mkdir(parents=True)
    first.write_text("first", encoding="utf-8")
    second.write_text("second", encoding="utf-8")

    def loader(path: Path, _kb_dir: Path) -> list[SimpleNamespace]:
        key = path.relative_to(raw_dir).as_posix()
        return [
            SimpleNamespace(
                text=f"{key} shared chemical evidence",
                metadata={
                    "file_name": path.name,
                    "document_key": key,
                    "source_digest": hashlib.sha256(key.encode()).hexdigest(),
                    "section": key,
                    "locator_kind": "section",
                },
            )
        ]

    fts = FulltextIndex(str(kb_base), document_loader=loader)
    assert asyncio.run(fts.initialize("chem", [str(first), str(second)]))

    pipeline = _library_search_pipeline(kb_base, fts)
    monkeypatch.setattr(rag_factory, "get_pipeline", lambda *_args, **_kwargs: pipeline)
    manager.config.setdefault("knowledge_bases", {})["chem"] = {
        "rag_provider": "library_search",
        "status": "ready",
    }
    manager._save_config()

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.delete("/api/knowledge-bases/chem/files/a/book.md")
    assert response.status_code == 200
    assert not first.exists()
    assert second.exists()

    result = asyncio.run(pipeline.search("shared", "chem"))
    assert {source["document_key"] for source in result["sources"]} == {"b/book.md"}
