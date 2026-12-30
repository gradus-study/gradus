# Modified by the Gradus project, 2026.

import json

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from deeptutor.multi_user.notes import api as notes_api
from deeptutor.multi_user.notes.storage import CoWriterStorage


class Paths:
    def __init__(self, root):
        self.root = root

    def get_co_writer_docs_dir(self):
        return self.root / "documents"

    def get_co_writer_doc_root(self, doc_id):
        return self.get_co_writer_docs_dir() / f"doc_{doc_id}"

    def get_co_writer_doc_manifest(self, doc_id):
        return self.get_co_writer_doc_root(doc_id) / "manifest.json"


@pytest.fixture
def storage(tmp_path):
    return CoWriterStorage(Paths(tmp_path))


@pytest.fixture
def client(storage, monkeypatch):
    monkeypatch.setattr(notes_api, "get_co_writer_storage", lambda: storage)
    app = FastAPI()
    app.include_router(notes_api.router, prefix="/api")
    return TestClient(app)


@pytest.mark.parametrize("field", ["blocks", "parent_id"])
@pytest.mark.parametrize("method", ["post", "put"])
def test_document_requests_reject_retired_fields(client, method, field):
    existing = client.post("/api/documents", json={"content": "Existing note"}).json()
    path = "/api/documents" if method == "post" else f"/api/documents/{existing['id']}"
    response = getattr(client, method)(path, json={field: [] if field == "blocks" else "abc"})
    assert response.status_code == 422


@pytest.mark.parametrize("field", ["blocks", "parent_id"])
def test_loading_manifest_with_retired_fields_raises(storage, field):
    document = storage.create_document(title="Stored note", content="Keep this Markdown")
    manifest = storage.manifest_path(document.id)
    payload = json.loads(manifest.read_text())
    payload[field] = [] if field == "blocks" else "parent-doc"
    manifest.write_text(json.dumps(payload))

    with pytest.raises(ValueError, match=f"still has retired fields: {field}"):
        storage.load_document(document.id)


def test_markdown_crud_list_and_docx_export_work(client, storage):
    created = client.post(
        "/api/documents", json={"title": "Notes", "content": "# First\n\nBody"}
    )
    assert created.status_code == 200
    document_id = created.json()["id"]

    edited = client.put(
        f"/api/documents/{document_id}",
        json={"title": "Edited", "content": "# Edited\n\nNew body"},
    )
    assert edited.status_code == 200
    assert edited.json()["content"] == "# Edited\n\nNew body"
    assert client.get("/api/documents").json()["documents"][0]["id"] == document_id

    exported = client.post(
        "/api/documents/export/docx",
        json={"title": "Edited", "content": edited.json()["content"]},
    )
    assert exported.status_code == 200
    assert exported.headers["content-type"] == (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )
    assert exported.content[:2] == b"PK"

    assert client.delete(f"/api/documents/{document_id}").json() == {"deleted": True}


def test_note_asset_url_has_no_retired_workspace_selector(client):
    document_id = client.post("/api/documents", json={"content": "note"}).json()["id"]
    response = client.post(
        f"/api/documents/{document_id}/assets",
        files={"file": ("image.png", b"png", "image/png")},
    )
    assert response.status_code == 200
    assert "dt_workspace" not in response.json()["url"]
    assert "workspace" not in response.json()["url"]
def test_backlinks_list_the_notes_that_link_here(client, storage):
    target = client.post("/api/documents", json={"title": "Target"}).json()["id"]
    source = client.post(
        "/api/documents", json={"title": "Source", "content": f"See [it](/co-writer/{target})"}
    ).json()["id"]
    client.post("/api/documents", json={"title": "Other", "content": "nothing"})

    pages = client.get(f"/api/documents/{target}/backlinks").json()["pages"]
    assert [page["id"] for page in pages] == [source]
