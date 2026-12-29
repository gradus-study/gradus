import asyncio
from concurrent.futures import ThreadPoolExecutor

import pytest

from deeptutor.multi_user.notes import api as notes_api
from deeptutor.multi_user.notes.storage import CoWriterStorage, RevisionConflict


class Paths:
    def __init__(self, root):
        self.root = root

    def get_co_writer_docs_dir(self):
        return self.root / "documents"

    def get_co_writer_doc_root(self, did):
        return self.get_co_writer_docs_dir() / f"doc_{did}"

    def get_co_writer_doc_manifest(self, did):
        return self.get_co_writer_doc_root(did) / "manifest.json"


@pytest.fixture
def store(tmp_path):
    return CoWriterStorage(Paths(tmp_path))


def test_compare_and_swap_serializes_writers(store):
    doc = store.create_document(title="Notes", content="Hello")

    def write(text):
        try:
            return store.update_document(doc.id, content=text, expected_revision=0)
        except RevisionConflict:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(write, ["one", "two"]))
    assert sum(r is not None for r in results) == 1
    assert store.load_document(doc.id).revision == 1


def test_workspaces_are_independent(tmp_path):
    one = CoWriterStorage(Paths(tmp_path / "one"))
    two = CoWriterStorage(Paths(tmp_path / "two"))
    doc = one.create_document(title="Notes", content="Hello")
    assert two.load_document(doc.id) is None


def _clip(store, monkeypatch, doc_id, **fields):
    monkeypatch.setattr(notes_api, "get_co_writer_storage", lambda: store)
    request = notes_api.ClipRequest(**{"title": "Original", "markdown": "**Source**", **fields})
    return asyncio.run(notes_api.append_note_clip(doc_id, request))


def test_clip_into_an_empty_page_becomes_its_markdown(store, monkeypatch):
    doc = store.create_document(title="Favorite")
    _clip(store, monkeypatch, doc.id, source_url="/notebooks/inbox?record=r1")
    reopened = store.load_document(doc.id)
    assert reopened.content == (
        "## Original\n\n**Source**\n\n[Source](/notebooks/inbox?record=r1)"
    )
    assert reopened.revision == 1


def test_clip_is_appended_after_existing_markdown(store, monkeypatch):
    doc = store.create_document(title="Notes", content="Earlier text")
    _clip(store, monkeypatch, doc.id)
    assert store.load_document(doc.id).content == "Earlier text\n\n## Original\n\n**Source**"


def test_clip_with_a_script_link_is_refused(store, monkeypatch):
    doc = store.create_document(title="Notes", content="Earlier text")
    with pytest.raises(notes_api.HTTPException) as caught:
        _clip(store, monkeypatch, doc.id, source_url="javascript:alert(1)")
    assert caught.value.status_code == 400
    assert store.load_document(doc.id).content == "Earlier text"
