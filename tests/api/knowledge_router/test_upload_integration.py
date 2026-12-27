"""A small text upload uses the real parser, index and book inventory."""

import json

from fastapi.testclient import TestClient

from deeptutor.access.account import get_current_user
from deeptutor.access.knowledge import current_kb_manager
from deeptutor.services.kb_catalog.books import BookCatalog, CatalogRequest
from tests.account_fixtures import auth_headers
from tests.api.knowledge_router.support import _build_app


def test_text_upload_finishes_indexing_and_appears_in_book_catalog():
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
