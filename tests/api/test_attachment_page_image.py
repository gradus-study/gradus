# MIT-licensed project file (not derived from DeepTutor sources).
"""A page of a sent PDF as a picture, for whoever may read the file itself."""

from io import BytesIO

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
import pytest

from deeptutor.api.routers import attachments
from deeptutor.services.storage.attachment_store import LocalDiskAttachmentStore
from tests._support.pdf_fixtures import PDFBuilder

NAME = "指导 书.pdf"


@pytest.fixture
def client(tmp_path, monkeypatch):
    builder = PDFBuilder()
    for text in ("first", "second"):
        builder.add_page().text((72, 72), text)
    store = LocalDiskAttachmentStore(tmp_path)
    for session, name, data in (
        ("mine", NAME, builder.to_bytes()),
        ("theirs", NAME, builder.to_bytes()),
        ("theirs", "private.pdf", builder.to_bytes()),
        ("mine", "broken.pdf", b"%PDF-1.4 broken"),
        ("mine", "notes.txt", b"text"),
    ):
        folder = tmp_path / session
        folder.mkdir(exist_ok=True)
        (folder / f"a_{name}").write_bytes(data)
        assert store.resolve_path(session_id=session, attachment_id="a", filename=name)
    monkeypatch.setattr(attachments, "get_attachment_store", lambda: store)
    monkeypatch.setattr(attachments, "attachments_open", lambda owner: owner == "mine")
    copies = {}
    monkeypatch.setattr(
        "deeptutor.services.rag.library_copy_state", lambda session, _id: copies.get(session)
    )
    app = FastAPI()
    app.include_router(attachments.router, prefix="/files/attachments")
    test_client = TestClient(app)
    test_client.copies = copies
    return test_client


def ask(client, page, *, session="mine", filename=NAME):
    return client.get(f"/files/attachments/{session}/a/pages/{page}", params={"filename": filename})


def test_a_page_is_a_sharp_picture_that_nobody_else_keeps(client):
    response = ask(client, 2)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "image/jpeg"
    assert response.headers["cache-control"] == "private, no-store"
    with Image.open(BytesIO(response.content)) as image:
        assert max(image.size) == 1700
    assert ask(client, 1).content != response.content


@pytest.mark.parametrize(
    "page,filename,status",
    [
        (3, NAME, 422),
        (0, NAME, 422),
        (1, "broken.pdf", 422),
        (1, "notes.txt", 422),
        (1, "gone.pdf", 404),
        (1, "../theirs/a_private.pdf", 404),
    ],
)
def test_what_has_no_such_page_is_refused(client, page, filename, status):
    assert ask(client, page, filename=filename).status_code == status


def test_the_page_is_closed_wherever_the_file_is(client):
    def both(session):
        file = client.get(f"/files/attachments/{session}/a/{NAME}")
        return ask(client, 1, session=session).status_code, file.status_code

    assert both("mine") == (200, 200)
    assert both("theirs") == (404, 404)
    client.copies["mine"] = "deleted"
    assert both("mine") == (404, 404)
