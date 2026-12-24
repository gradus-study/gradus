# Modified by the Gradus project, 2026.
"""Contract tests for notebook document and DOCX routes."""

from __future__ import annotations

from pathlib import Path
import re

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

import deeptutor.services.config as _dt_config

_dt_config.load_config_with_main = lambda *_a, **_k: {
    "paths": {},
    "logging": {},
    "system": {"language": "en"},
}

from deeptutor.multi_user.notes import api as co_writer_router
from deeptutor.multi_user.notes.docx_converter import DocxConversionError
from deeptutor.multi_user.notes.storage import CoWriterStorage

MAX_DOC_CHARS = co_writer_router._MAX_DOC_CHARS

_DOC_ID_RE = re.compile(r"^[0-9a-f]{8,32}$")


class _StubPathService:
    def __init__(self, root: Path):
        self.root = root

    def get_co_writer_dir(self) -> Path:
        return self.root


    def get_co_writer_docs_dir(self) -> Path:
        return self.root / "documents"

    def get_co_writer_doc_root(self, doc_id: str) -> Path:
        return self.get_co_writer_docs_dir() / f"doc_{doc_id}"

    def get_co_writer_doc_manifest(self, doc_id: str) -> Path:
        return self.get_co_writer_doc_root(doc_id) / "manifest.json"


@pytest.fixture()
def storage(tmp_path):
    return CoWriterStorage(path_service=_StubPathService(tmp_path))


@pytest.fixture()
def client(monkeypatch, storage):
    monkeypatch.setattr(co_writer_router, "get_co_writer_storage", lambda: storage)
    app = FastAPI()
    app.include_router(co_writer_router.router)
    with TestClient(app) as test_client:
        yield test_client


# ── Document CRUD: request/response shapes ───────────────────────────────


def test_create_document_returns_full_document_shape(client, storage):
    response = client.post("/documents", json={"title": "My Draft", "content": "# Hi\nBody"})
    assert response.status_code == 200, response.text
    payload = response.json()
    assert set(payload) == {
        "id",
        "title",
        "content",
        "created_at",
        "updated_at",
        "blocks",
        "schema_version",
        "revision",
        "parent_id",
        "icon",
        "cover",
        "pinned",
    }
    assert payload["blocks"] is None and payload["revision"] == 0
    assert payload["schema_version"] == 1
    assert _DOC_ID_RE.fullmatch(payload["id"])
    assert payload["title"] == "My Draft"
    assert payload["content"] == "# Hi\nBody"
    assert isinstance(payload["created_at"], float)
    assert isinstance(payload["updated_at"], float)
    stored = storage.load_document(payload["id"])
    assert stored is not None and stored.title == "My Draft"


def test_create_document_without_title_derives_it_from_first_heading(client):
    payload = client.post("/documents", json={"content": "# Derived Title\nbody text"}).json()
    assert payload["title"] == "Derived Title"


def test_create_document_with_empty_body_uses_defaults(client):
    response = client.post("/documents", json={})
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["title"] == "Untitled draft"
    assert payload["content"] == ""


def test_create_document_rejects_non_string_fields(client):
    assert client.post("/documents", json={"title": 123}).status_code == 422
    assert client.post("/documents", json={"content": ["not", "a", "string"]}).status_code == 422


def test_list_documents_returns_summary_views_without_content(client, storage):
    first = storage.create_document(title="first", content="alpha body")
    second = storage.create_document(title="second", content="beta body")
    storage.update_document(first.id, content="alpha body v2")

    response = client.get("/documents")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert set(payload) == {"documents"}
    summaries = payload["documents"]
    assert {s["id"] for s in summaries} == {first.id, second.id}
    assert summaries[0]["id"] == first.id, "most recently updated document must sort first"
    for summary in summaries:
        assert set(summary) == {
            "id",
            "title",
            "created_at",
            "updated_at",
            "preview",
            "parent_id",
            "icon",
            "cover",
            "pinned",
            "revision",
        }
        assert "content" not in summary


def test_list_documents_previews_readable_text_not_markdown(client, storage):
    storage.create_document(
        title="Water cycle",
        content=(
            "# Water cycle\n"
            "## Evidence\n"
            "Heat drives **evaporation**; see [the source](/notebooks/x?record=y).\n"
            "![chart](/api/documents/a/assets/b.png)\n"
            "| Stage | Energy |\n| --- | --- |\n| Evaporation | absorbs |\n"
            "```python\nprint('hidden')\n```\n"
            "- [ ] Check the units"
        ),
    )
    preview = client.get("/documents").json()["documents"][0]["preview"]
    assert preview == (
        "Evidence  Heat drives evaporation; see the source.  "
        "Stage · Energy  Evaporation · absorbs  Check the units"
    )


def test_list_documents_truncates_preview_at_160_chars(client, storage):
    storage.create_document(title="long", content="x" * 300)
    summary = client.get("/documents").json()["documents"][0]
    assert summary["preview"].endswith("…")
    assert len(summary["preview"]) <= 161


def test_get_document_returns_persisted_content(client, storage):
    created = storage.create_document(title="Get me", content="# Get\nbody")
    response = client.get(f"/documents/{created.id}")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["id"] == created.id
    assert payload["title"] == "Get me"
    assert payload["content"] == "# Get\nbody"


def test_update_document_applies_title_and_content(client, storage):
    created = storage.create_document(title="Before", content="old body")
    response = client.put(
        f"/documents/{created.id}", json={"title": "After", "content": "new body"}
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["title"] == "After"
    assert payload["content"] == "new body"
    assert storage.load_document(created.id).content == "new body"


def test_update_document_with_empty_object_keeps_fields(client, storage):
    created = storage.create_document(title="Stable", content="keep me")
    before = storage.load_document(created.id)
    response = client.put(f"/documents/{created.id}", json={})
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["title"] == "Stable"
    assert payload["content"] == "keep me"
    after = storage.load_document(created.id)
    assert after.updated_at >= before.updated_at


def test_update_document_rejects_non_string_title(client, storage):
    created = storage.create_document(title="Typed", content="body")
    response = client.put(f"/documents/{created.id}", json={"title": [1]})
    assert response.status_code == 422


def test_delete_document_returns_deleted_true_then_404(client, storage):
    created = storage.create_document(title="Doomed", content="body")
    response = client.delete(f"/documents/{created.id}")
    assert response.status_code == 200, response.text
    assert response.json() == {"deleted": True}
    assert storage.load_document(created.id) is None
    assert client.delete(f"/documents/{created.id}").status_code == 404


# ── Unknown / malformed doc ids → 404 on every route ─────────────────────


@pytest.mark.parametrize(
    "bad_id",
    [
        "ffffffffffff",  # well-formed shape, no such document
        "A1B2C3D4E5F6",  # uppercase is not a generated id
        "g1b2c3d4e5f6",  # non-hex
        "abc123",  # too short
        "a" * 40,  # too long
    ],
)
def test_unknown_or_malformed_doc_ids_return_404_on_crud_routes(client, bad_id):
    assert client.get(f"/documents/{bad_id}").status_code == 404
    assert client.put(f"/documents/{bad_id}", json={"title": "x"}).status_code == 404
    assert client.delete(f"/documents/{bad_id}").status_code == 404


def test_not_found_details_name_the_document(client):
    missing = "ffffffffffff"
    assert client.get(f"/documents/{missing}").json()["detail"] == "Document not found"
    assert client.delete(f"/documents/{missing}").json()["detail"] == "Document not found"


def test_export_docx_rejects_oversized_content(client):
    response = client.post(
        "/documents/export/docx",
        json={"title": "big", "content": "x" * (MAX_DOC_CHARS + 1)},
    )
    assert response.status_code == 422


def test_import_docx_rejects_missing_unsupported_and_empty_files(client, storage):
    doc = client.post(
        "/documents/import/docx",
        files={"file": ("legacy.doc", b"OLE2", "application/msword")},
    )
    assert doc.status_code == 400
    assert "docx" in doc.json()["detail"].lower()

    txt = client.post(
        "/documents/import/docx",
        files={"file": ("notes.txt", b"hello", "text/plain")},
    )
    assert txt.status_code == 400

    empty = client.post(
        "/documents/import/docx",
        files={
            "file": (
                "empty.docx",
                b"",
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert empty.status_code == 400
    assert "empty" in empty.json()["detail"].lower()
    assert storage.list_documents() == []


# ── Export / import failure branches ─────────────────────────────────────


def test_export_docx_returns_400_when_converter_reports_bad_input(client, monkeypatch):
    def _raise(content, title):
        raise DocxConversionError("simulated converter rejection")

    monkeypatch.setattr(co_writer_router, "markdown_to_docx", _raise)
    response = client.post("/documents/export/docx", json={"title": "T", "content": "# hi"})
    assert response.status_code == 400
    assert "simulated converter rejection" in response.json()["detail"]


def test_export_docx_returns_500_on_unexpected_converter_error(client, monkeypatch):
    def _raise(content, title):
        raise RuntimeError("converter exploded")

    monkeypatch.setattr(co_writer_router, "markdown_to_docx", _raise)
    response = client.post("/documents/export/docx", json={"title": "T", "content": "# hi"})
    assert response.status_code == 500
    assert "converter exploded" not in response.json()["detail"]
    assert "Reference: " in response.json()["detail"]


def test_export_docx_sanitizes_unsafe_title_in_content_disposition(client):
    response = client.post(
        "/documents/export/docx",
        json={"title": 'a"b/c:d*e?f<g>h|i', "content": "# hi"},
    )
    assert response.status_code == 200, response.text
    disposition = response.headers["content-disposition"]
    assert 'filename="a-b-c-d-e-f-g-h-i.docx"' in disposition


def test_import_docx_returns_400_for_corrupt_upload(client, storage):
    response = client.post(
        "/documents/import/docx",
        files={"file": ("broken.docx", b"not-a-real-docx", "application/octet-stream")},
    )
    assert response.status_code == 400
    assert storage.list_documents() == []


def test_import_docx_returns_500_on_unexpected_conversion_error(client, monkeypatch):
    async def _raise(data, filename):
        raise RuntimeError("parser exploded")

    monkeypatch.setattr(co_writer_router, "docx_to_markdown_isolated", _raise)
    response = client.post(
        "/documents/import/docx",
        files={"file": ("ok.docx", b"PK\x03\x04payload", "application/octet-stream")},
    )
    assert response.status_code == 500
    assert "parser exploded" not in response.json()["detail"]
    assert "Reference: " in response.json()["detail"]
