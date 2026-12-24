# Modified by the Gradus project, 2026.
from concurrent.futures import ThreadPoolExecutor
import json

import pytest

from deeptutor.multi_user.notes.storage import CoWriterStorage, RevisionConflict
from deeptutor.multi_user.notes.blocks import blocks_to_markdown, validate_blocks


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


def block(bid="a", text="Hello"):
    return {
        "id": bid,
        "type": "paragraph",
        "props": {},
        "content": [{"type": "text", "text": text, "styles": {}}],
        "children": [],
    }


def page(store):
    return store.create_document(title="Notes", blocks=[block(), block("b", "Other")])


def test_legacy_migration_backs_up_exact_original_once(store):
    doc = store.create_document(content="Old title\n====\n【original】")
    migrated = store.update_document(doc.id, blocks=[block()], expected_revision=0)
    assert migrated.content == "Hello" and migrated.revision == 1
    backup = store.doc_root(doc.id) / "legacy.md"
    assert backup.read_text() == doc.content
    store.update_document(doc.id, blocks=[block(text="Changed")], expected_revision=1)
    assert backup.read_text() == doc.content
    with pytest.raises(RevisionConflict):
        store.update_document(doc.id, content="Stale textarea")


@pytest.mark.parametrize("legacy_blocks", [None, [block()]])
def test_legacy_fields_are_ignored_when_loading_and_saving(store, legacy_blocks):
    doc = store.create_document(content="Keep this note")
    manifest = store.manifest_path(doc.id)
    payload = json.loads(manifest.read_text())
    payload.update(
        blocks=legacy_blocks,
        flashcards=[{"front": "old"}],
        threads=[{"session_id": "old"}],
        suggestions=[{"status": "pending"}],
        applied_suggestion_ids=["retired"],
    )
    manifest.write_text(json.dumps(payload))
    loaded = store.load_document(doc.id)
    assert loaded is not None
    assert loaded.content == "Keep this note"
    for filename in ("threads.json", "suggestions.json", "review.json"):
        (store.doc_root(doc.id) / filename).write_text('{"legacy": true}')
    saved = store.update_document(doc.id, content="Edited note", expected_revision=0)
    assert saved.content == "Edited note"
    assert saved.blocks is None
    assert store.load_document(doc.id).content == "Edited note"
    assert not {"flashcards", "threads", "suggestions", "applied_suggestion_ids"} & set(
        json.loads(manifest.read_text())
    )
    for filename in ("threads.json", "suggestions.json", "review.json"):
        assert (store.doc_root(doc.id) / filename).read_text() == '{"legacy": true}'


def test_compare_and_swap_serializes_writers(store):
    doc = page(store)

    def write(text):
        try:
            return store.update_document(doc.id, blocks=[block(text=text)], expected_revision=0)
        except RevisionConflict:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(write, ["one", "two"]))
    assert sum(r is not None for r in results) == 1
    assert store.load_document(doc.id).revision == 1


def test_page_hierarchy_prevents_cycles_and_preserves_children(store):
    root = page(store)
    child = store.create_document(parent_id=root.id)
    leaf = store.create_document(parent_id=child.id)
    with pytest.raises(ValueError):
        store.update_document(root.id, parent_id=leaf.id)
    store.delete_document(child.id)
    assert store.load_document(leaf.id).parent_id == root.id


def test_projection_keeps_nested_links_tables_and_learning_content():
    heading = block("h", "Title")
    heading.update(type="heading", props={"level": 2}, children=[block("c", "Nested")])
    link = block("l")
    link["content"] = [
        {
            "type": "link",
            "href": "https://example.com",
            "content": [{"type": "text", "text": "Source", "styles": {"bold": True}}],
        }
    ]
    table = {
        "id": "t",
        "type": "table",
        "props": {},
        "content": {"rows": [{"cells": [[{"type": "text", "text": "A", "styles": {}}]]}]},
    }
    learning = {
        "id": "quiz",
        "type": "learning",
        "props": {"markdown": "Question?", "kind": "quiz"},
    }
    md = blocks_to_markdown(validate_blocks([heading, link, table, learning]))
    assert (
        "## Title" in md
        and "  Nested" in md
        and "[**Source**](https://example.com)" in md
        and "| --- |" in md
        and "Question?" in md
    )


def test_rejects_duplicate_block_ids_and_traversal(store):
    with pytest.raises(ValueError):
        validate_blocks([block(), block()])
    with pytest.raises(ValueError):
        store.load_document("../../other")


def test_workspaces_are_independent(tmp_path):
    one = CoWriterStorage(Paths(tmp_path / "one"))
    two = CoWriterStorage(Paths(tmp_path / "two"))
    doc = page(one)
    assert two.load_document(doc.id) is None


def test_rich_blocks_round_trip_and_readable_projection(tmp_path):
    from deeptutor.multi_user.notes.blocks import blocks_to_markdown, validate_blocks

    rich = [
        {
            "id": "columns",
            "type": "noteColumns",
            "children": [
                {
                    "id": "left",
                    "type": "noteColumn",
                    "children": [{"id": "tip", "type": "callout", "content": "Key idea"}],
                },
                {
                    "id": "right",
                    "type": "noteColumn",
                    "children": [
                        {
                            "id": "fold",
                            "type": "toggleHeading",
                            "props": {"level": 2, "collapsed": True},
                            "content": "Details",
                            "children": [
                                {"id": "body", "type": "paragraph", "content": "Still exported"}
                            ],
                        }
                    ],
                },
            ],
        },
        {
            "id": "link",
            "type": "webCard",
            "props": {"url": "https://example.org", "title": "Reference"},
        },
        {"id": "html", "type": "htmlEmbed", "props": {"source": "<h2>Example</h2>"}},
        {"id": "toc", "type": "tableOfContents"},
    ]
    validate_blocks(rich)
    text = blocks_to_markdown(rich)
    assert "> Key idea" in text and "## Details" in text and "Still exported" in text
    assert "[Reference](https://example.org)" in text and "```html" in text
    store = CoWriterStorage(Paths(tmp_path))
    page = store.create_document(blocks=rich)
    assert store.load_document(page.id).blocks == rich
    with pytest.raises(ValueError):
        validate_blocks([{"id": "bad", "type": "webCard", "props": {"url": "javascript:alert(1)"}}])


def test_clip_into_empty_page_stays_a_source_block_after_reopen(store, monkeypatch):
    import asyncio

    from deeptutor.multi_user.notes import api as co_writer

    monkeypatch.setattr(co_writer, "get_co_writer_storage", lambda: store)
    doc = store.create_document(title="Favorite")
    asyncio.run(
        co_writer.append_note_clip(
            doc.id,
            co_writer.ClipRequest(
                title="Original",
                markdown="**Source**",
                source_url="/notebooks/inbox?record=r1",
                source_id="r1",
                favorite_type="reading",
                summary="Saved summary",
                favorite_metadata={"video_url": "/clip.mp4"},
            ),
        )
    )
    reopened = store.load_document(doc.id)
    assert len(reopened.blocks) == 1
    assert reopened.blocks[0]["type"] == "clip"
    assert reopened.blocks[0]["props"]["markdown"] == "**Source**"
    assert reopened.blocks[0]["props"]["sourceUrl"] == "/notebooks/inbox?record=r1"

    assert reopened.blocks[0]["props"]["favoriteType"] == "reading"
    assert reopened.blocks[0]["props"]["summary"] == "Saved summary"
    assert reopened.blocks[0]["props"]["expanded"] is False
    assert __import__("json").loads(reopened.blocks[0]["props"]["metadata"]) == {
        "video_url": "/clip.mp4"
    }
