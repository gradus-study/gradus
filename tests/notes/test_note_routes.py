# Modified by the Gradus project, 2026.

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from deeptutor.multi_user.notes import api as co_writer
from deeptutor.multi_user.notes.storage import CoWriterStorage
from tests.notes.test_block_pages import Paths, block


@pytest.fixture
def storage(tmp_path):
    return CoWriterStorage(Paths(tmp_path))


@pytest.fixture
def client(storage, monkeypatch):
    monkeypatch.setattr(co_writer, "get_co_writer_storage", lambda: storage)
    app = FastAPI()
    app.include_router(co_writer.router, prefix="/api")
    return TestClient(app)


def test_invalid_blocks_and_parent_are_client_errors(client):
    assert client.post("/api/documents", json={"parent_id": "aaaaaaaa"}).status_code == 400
    assert (
        client.post("/api/documents", json={"blocks": [{"type": "paragraph"}]}).status_code == 400
    )
    bad = {**block(), "type": "heading", "props": {"level": "bad"}}
    assert client.post("/api/documents", json={"blocks": [bad]}).status_code == 400
    bad = {**block(), "content": [{"type": "link", "href": "javascript:alert(1)", "content": []}]}
    assert client.post("/api/documents", json={"blocks": [bad]}).status_code == 400


def test_assets_are_scoped_and_cannot_escape(client, storage):
    page = storage.create_document(blocks=[block()])
    other = storage.create_document(blocks=[block()])
    response = client.post(
        f"/api/documents/{page.id}/assets", files={"file": ("x.png", b"png-data", "image/png")}
    )
    assert response.status_code == 200
    url = response.json()["url"]
    assert client.get(url).content == b"png-data"
    assert client.get(url.replace(page.id, other.id)).status_code == 404
    assert (
        client.post(
            f"/api/documents/{page.id}/assets", files={"file": ("x.html", "<script/>", "text/html")}
        ).status_code
        == 400
    )


def test_markdown_crud_and_chat_clip_are_independent_copies(client):
    page = client.post("/api/documents", json={"title": "Notes"}).json()
    root = f"/api/documents/{page['id']}"
    clipped = client.post(
        root + "/clips",
        json={"title": "Chat", "markdown": "**Saved copy**", "source_url": "/chat/deleted"},
    )
    assert clipped.status_code == 200
    assert "**Saved copy**" in client.get(root).json()["content"]
    assert (
        client.post(
            root + "/clips", json={"markdown": "bad", "source_url": "javascript:alert(1)"}
        ).status_code
        == 400
    )
    saved = client.put(root, json={"content": "# Edited", "expected_revision": 1})
    assert saved.status_code == 200
    assert saved.json()["blocks"] is None
    assert client.get(root).json()["content"] == "# Edited"
    assert any(row["id"] == page["id"] for row in client.get("/api/documents").json()["documents"])
    assert client.delete(root).json() == {"deleted": True}
    assert client.get(root).status_code == 404


def test_clip_source_link_only_for_safe_targets(client):
    from deeptutor.multi_user.notes.blocks import blocks_to_markdown

    for url, expected in (("/chat/abc", True), ("", False)):
        page = client.post("/api/documents", json={"title": "Notes"}).json()
        root = f"/api/documents/{page['id']}"
        client.post(root + "/clips", json={"markdown": "Body", "source_url": url})
        content = client.get(root).json()["content"]
        assert ("[Source](/chat/abc)" in content) is expected

    def clip(url):
        return [{"id": "a", "type": "clip", "props": {"markdown": "Body", "sourceUrl": url}}]

    assert "[Source]" not in blocks_to_markdown(clip("9725"))
    assert "[Source](/chat/9725)" in blocks_to_markdown(clip("/chat/9725"))


def test_removed_routes_are_absent():
    paths = {route.path for route in co_writer.router.routes}
    assert not any(
        word in path
        for path in paths
        for word in ("suggestions", "threads", "flashcards", "review")
    )


@pytest.mark.parametrize(
    ("target", "call"),
    [
        ("get_co_writer_storage", lambda c: c.get("/api/documents")),
        ("get_co_writer_storage", lambda c: c.post("/api/documents", json={"title": "x"})),
        ("get_co_writer_storage", lambda c: c.get("/api/documents/aaaaaaaa")),
        ("get_co_writer_storage", lambda c: c.delete("/api/documents/aaaaaaaa")),
        ("docx_to_markdown_isolated", lambda c: _import(c)),
        ("get_co_writer_storage", lambda c: _import(c)),
        ("markdown_to_docx", lambda c: c.post("/api/documents/export/docx", json={"content": "x"})),
    ],
)
def test_an_unexpected_error_shows_a_reference_and_logs_the_cause(
    client, monkeypatch, caplog, target, call
):
    async def converted(*_args):
        return "text"

    monkeypatch.setattr(co_writer, "docx_to_markdown_isolated", converted)

    def broken(*_args):
        raise OSError(13, "Permission denied", "/srv/data/notes.db")

    monkeypatch.setattr(co_writer, target, broken)
    response = call(client)
    assert response.status_code == 500
    detail = response.json()["detail"]
    assert "/srv" not in detail
    reference = detail.split("Reference: ")[1].rstrip(")")
    assert any(
        reference in record.getMessage() and "/srv/data/notes.db" in record.getMessage()
        for record in caplog.records
    )


def _import(client):
    return client.post("/api/documents/import/docx", files={"file": ("a.docx", b"x")})
