"""A small text upload uses the real parser, index and book inventory."""

import hashlib
import json

from fastapi.testclient import TestClient
import pytest

from deeptutor.access.account import account_context, get_current_user
from deeptutor.access.knowledge import admin_kb_manager, current_kb_manager
from deeptutor.knowledge.document_registry import document_id_for_path
from deeptutor.services.kb_catalog.books import BookCatalog, CatalogRequest
from tests._support.libraries import create_library
from tests.account_fixtures import auth_headers
from tests.api.knowledge_router.support import _build_app


@pytest.mark.parametrize("role", ["admin", "user"])
def test_created_id_opens_lists_books_and_accepts_upload(make_user, role):
    from deeptutor.api.routers.auth import require_auth
    from deeptutor.api.routers.kb_catalog import router as catalog_router
    from tests.api.knowledge_router.support import knowledge_router_module

    user = make_user("creator", role=role)
    from fastapi import Depends, FastAPI

    app = FastAPI()
    app.include_router(
        knowledge_router_module.router, prefix="/api", dependencies=[Depends(require_auth)]
    )
    app.include_router(
        catalog_router, prefix="/api/kb-catalog", dependencies=[Depends(require_auth)]
    )
    with account_context(user.id), TestClient(app, headers=auth_headers()) as client:
        created = client.post(
            "/api/knowledge-bases",
            data={"name": "created", "rag_provider": "library_search"},
        )
        assert created.status_code == 200, created.text
        library_id = created.json()["id"]
        expected_id = "admin:kb:created" if role == "admin" else "user:kb:created"
        assert library_id == expected_id
        listed = client.get("/api/knowledge-bases").json()
        assert library_id in [row["id"] for row in listed], listed
        opened = client.get(f"/api/knowledge-bases/{library_id}")
        assert opened.status_code == 200, opened.text
        books = client.get("/api/kb-catalog/books", params={"kb": library_id})
        assert books.status_code == 200, books.text
        assert books.json()["items"] == []
        uploaded = client.post(
            f"/api/knowledge-bases/{library_id}/upload",
            files=[("files", ("note.txt", b"Copper conducts heat.", "text/plain"))],
        )
        assert uploaded.status_code == 200, uploaded.text
        assert uploaded.json()["files"] == ["note.txt"]
        books = client.get("/api/kb-catalog/books", params={"kb": library_id})
        assert books.status_code == 200, books.text
        assert [book["path"] for book in books.json()["items"]] == ["note.txt"]
        public_id = "admin:kb:created" if role == "admin" else f"account:{user.id}:kb:created"
        document_id = document_id_for_path(
            current_kb_manager().base_dir / "created" / "metadata.json", "note.txt"
        )
        expected_book_id = hashlib.sha256(f"{public_id}\0{document_id}".encode()).hexdigest()[:16]
        book = books.json()["items"][0]
        assert book["document_id"] == document_id
        assert book["kb_id"] == public_id
        assert book["book_id"] == expected_book_id

        opened = client.get(
            "/api/kb-catalog/book",
            params={"kb": library_id, "document_id": document_id},
        )
        assert opened.status_code == 200, opened.text
        assert opened.json()["book"]["book_id"] == expected_book_id
        saved = client.put(
            "/api/kb-catalog/book/position",
            params={"kb": library_id, "document_id": document_id},
            json={"page": 1, "read_at": 1000.0},
        )
        assert saved.status_code == 200, saved.text
        assert saved.json() == {"page": 1, "read_at": 1000.0}
        assert client.get(
            "/api/kb-catalog/book",
            params={"kb": library_id, "document_id": document_id},
        ).json()["position"] == {"page": 1, "read_at": 1000.0}


def test_text_upload_finishes_indexing_and_appears_in_book_catalog(library_search):
    manager = current_kb_manager()
    with TestClient(_build_app(), headers=auth_headers()) as client:
        created = client.post(
            "/api/knowledge-bases", data={"name": "notes", "rag_provider": "library_search"}
        )
        assert created.status_code == 200, created.text
        uploaded = client.post(
            "/api/knowledge-bases/notes/upload",
            files=[("files", ("synthetic.txt", b"A synthetic note about copper.", "text/plain"))],
        )
        assert uploaded.status_code == 200, uploaded.text
        assert uploaded.json()["files"] == ["synthetic.txt"]
    entry = manager.get_kb_entry("notes")
    assert entry["status"] == "ready", entry
    progress = json.loads((manager.base_dir / "notes" / ".progress.json").read_text())
    assert progress["stage"] == "completed"
    catalog = BookCatalog(
        is_admin=True, user_id=get_current_user().id, request=CatalogRequest()
    ).build()
    assert [(book.kb_name, book.document_key) for book in catalog.items] == [
        ("notes", "synthetic.txt")
    ]


def test_failed_parse_upload_has_an_id_and_can_be_deleted(library_search, monkeypatch):
    from deeptutor.knowledge.document_registry import document_registry

    manager = current_kb_manager()
    from tests.api.knowledge_router.support import knowledge_router_module

    monkeypatch.setattr(knowledge_router_module, "_record_material_adders", lambda *_args: None)
    with TestClient(_build_app(), headers=auth_headers()) as client:
        created = client.post(
            "/api/knowledge-bases", data={"name": "broken", "rag_provider": "library_search"}
        )
        assert created.status_code == 200, created.text
        uploaded = client.post(
            "/api/knowledge-bases/broken/upload",
            files=[
                (
                    "files",
                    ("broken.docx", b"synthetic invalid office file", "application/octet-stream"),
                )
            ],
        )
        assert uploaded.status_code == 200, uploaded.text
        kb = manager.base_dir / "broken"
        entry = manager.get_kb_entry("broken")
        assert entry["status"] == "error", entry
        registry = document_registry(kb / "metadata.json")
        assert len(registry) == 1
        document_id, record = next(iter(registry.items()))
        assert record["path"] == "broken.docx"
        listed = client.get("/api/knowledge-bases/broken/files")
        assert listed.status_code == 200, listed.text
        assert listed.json()["files"][0]["document_id"] == document_id
        removed = client.delete(f"/api/knowledge-bases/broken/documents/{document_id}")
        assert removed.status_code == 200, removed.text
        assert removed.json()["path"] == "broken.docx"
        assert removed.json()["document_id"] == document_id
        assert not (kb / "raw" / "broken.docx").exists()
        assert document_registry(kb / "metadata.json") == {}
        assert (
            client.delete(f"/api/knowledge-bases/broken/documents/{document_id}").status_code == 404
        )


def test_bare_default_upload_is_rejected_when_shared_library_has_the_same_name(
    make_user,
):
    from deeptutor.api.routers.auth import require_auth
    from deeptutor.api.routers.kb_catalog import router as catalog_router
    from tests.api.knowledge_router.support import knowledge_router_module

    user = make_user("student")
    admin = make_user("library-owner", role="admin")
    with account_context(admin.id):
        shared = admin_kb_manager()
        create_library(shared, "default")
        shared.config = shared._load_config()
        shared.config["knowledge_bases"]["default"]["visible_to_students"] = True
        shared._save_config()

    with account_context(user.id):
        own = current_kb_manager()
        create_library(own, "default")

    from fastapi import Depends, FastAPI

    app = FastAPI()
    app.include_router(
        knowledge_router_module.router, prefix="/api", dependencies=[Depends(require_auth)]
    )
    app.include_router(
        catalog_router, prefix="/api/kb-catalog", dependencies=[Depends(require_auth)]
    )
    with account_context(user.id), TestClient(app, headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases/default/upload",
            files=[("files", ("private-note.txt", b"Student's synthetic note.", "text/plain"))],
        )

    assert response.status_code == 404
    assert response.json() == {"detail": "Knowledge base 'default' not found"}
    assert not (own.base_dir / "default" / "raw" / "private-note.txt").exists()
    assert not (shared.base_dir / "default" / "raw" / "private-note.txt").exists()
