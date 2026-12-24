"""Course.books sync from topic book and file sources.

course.books is what the course detail's 本课书籍 reads. It follows the book and file sources of the topic and
nothing else. The sync must not change any other course field.
"""

from __future__ import annotations

import pytest

from tests.acceptance.course_draft.helpers import (
    book_entries,
    candidate_source,
    candidates_of,
    create_topic,
    course_of,
    draft_card,
    mode_kwargs,
    preview_id_of,
    tool_named,
)

pytestmark = pytest.mark.asyncio

UNTOUCHED = ("canonical_name", "discipline", "discipline_sub", "path_id", "path_status", "aliases", "status", "kind", "origin")


async def test_book_source_fills_books(cc_env, library):
    """A book source on the topic appears in course.books."""
    book = {"kind": "book", "source_id": "bk-a", "label": "Textbook A"}
    created = await create_topic(cc_env, name="线性代数", sources=[book])
    books = book_entries(await course_of(cc_env, created["path_id"]))
    assert len(books) == 1 and books[0] in ("bk-a", "Textbook A"), books


async def test_knowledge_base_source_is_not_a_book(cc_env, library):
    """Only book and file sources sync. A knowledge_base source leaves course.books empty."""
    kb_source = {"kind": "knowledge_base", "source_id": "tb_a", "label": "tb_a"}
    created = await create_topic(cc_env, name="线性代数", sources=[kb_source])
    assert book_entries(await course_of(cc_env, created["path_id"])) == []


async def test_file_source_fills_books(cc_env, library):
    """A file source counts as a book for course.books."""
    file_source = {"kind": "file", "source_id": "f-1", "label": "Notes.pdf", "metadata": {"kb_name": "my_upload"}}
    created = await create_topic(cc_env, name="线性代数", sources=[file_source])
    books = book_entries(await course_of(cc_env, created["path_id"]))
    assert len(books) == 1 and books[0] in ("f-1", "Notes.pdf"), books


async def test_adding_and_removing_a_book_source_updates_books(cc_env, library):
    """A committed add or remove of a book source updates course.books."""
    created = await create_topic(cc_env, name="线性代数")
    path_id = created["path_id"]
    assert book_entries(await course_of(cc_env, path_id)) == []
    candidates = candidates_of(await draft_card(cc_env, path_id))
    book = candidate_source(next(c for c in candidates if c["kb_name"] == "tb_b"))
    tool = tool_named("mastery_sources")
    added = await tool.execute(**mode_kwargs(path_id, mode="outline", action="preview", add=[book]))
    assert (await tool.execute(**mode_kwargs(path_id, mode="outline", action="commit", preview_id=preview_id_of(added)))).success
    assert len(book_entries(await course_of(cc_env, path_id))) == 1
    sources = (await cc_env.api.get(f"/api/mastery-paths/topics/{path_id}")).json()["sources"]
    entry = next(s for s in sources if s.get("source_id") == book["source_id"])
    removed = await tool.execute(**mode_kwargs(path_id, mode="outline", action="preview", remove=[entry["id"]]))
    assert (await tool.execute(**mode_kwargs(path_id, mode="outline", action="commit", preview_id=preview_id_of(removed)))).success
    assert book_entries(await course_of(cc_env, path_id)) == []


async def test_sync_leaves_every_other_course_field_alone(cc_env, library):
    """The sync writes books only. Name, discipline, path, status and origin stay the same."""
    book = {"kind": "book", "source_id": "bk-a", "label": "Textbook A"}
    created = await create_topic(cc_env, name="线性代数", sources=[book])
    path_id = created["path_id"]
    before = await course_of(cc_env, path_id)
    candidates = candidates_of(await draft_card(cc_env, path_id))
    extra = candidate_source(next(c for c in candidates if c["kb_name"] == "tb_c"))
    tool = tool_named("mastery_sources")
    added = await tool.execute(**mode_kwargs(path_id, mode="outline", action="preview", add=[extra]))
    assert (await tool.execute(**mode_kwargs(path_id, mode="outline", action="commit", preview_id=preview_id_of(added)))).success
    after = await course_of(cc_env, path_id)
    assert len(book_entries(after)) > len(book_entries(before)), "sync did not add the new book"
    for field in UNTOUCHED:
        assert after.get(field) == before.get(field), f"sync changed course.{field}"
