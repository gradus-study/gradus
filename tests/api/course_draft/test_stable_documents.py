"""Course references and learner choices follow a document, never its displayed path."""

import pytest

from deeptutor.evidence import catalog
from deeptutor.learning.course_draft import CourseDraft
from deeptutor.learning.course_store import CourseStore
from deeptutor.learning.models import TopicSource
from deeptutor.learning.storage import LearningStore
from deeptutor.learning.topic_generation import _ground_file_source
from tests.api.course_draft.conftest import (
    STUDENT,
    CourseEnv,
    add_book,
    build,
    create_course,
    shelve,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["rename", "move"])
async def test_course_draft_choice_and_route_keep_identity_after_relocation(env: CourseEnv, change):
    original = env.shelf["math_tb"]
    original.add({"original.md": "Synthetic original document"})
    original.describe("original.md", kind="book", display_label="Synthetic", discipline="math")
    identity = original.document_id("original.md")
    path_id = await create_course(env)
    response = await add_book(
        env, path_id, kb_id=original.ref, document_id=identity, title="Synthetic"
    )
    assert response.status_code == 200, response.text
    before = CourseDraft.build_draft(LearningStore(), path_id)
    candidate = next(
        candidate
        for group in before["groups"]
        for candidate in group["candidates"]
        if candidate["source_id"] == identity
    )
    store = LearningStore()
    CourseDraft.record_choices(store, path_id, {candidate["id"]: False})
    stored_before = CourseStore(store).course_for_path(path_id).books

    destination = original if change == "rename" else env.shelf["phys_tb"]
    original.move("original.md", "nested/renamed.md", destination=destination)
    destination.describe(
        "nested/renamed.md", kind="book", display_label="Synthetic", discipline="math"
    )
    original.add({"original.md": "Replacement must never be read as the original"})

    after = CourseDraft.build_draft(store, path_id)
    relocated = next(
        item
        for group in after["groups"]
        for item in group["candidates"]
        if item["source_id"] == identity
    )
    assert relocated["id"] == candidate["id"]
    assert relocated["attached"] is True
    assert relocated["kb_id"] == destination.ref
    assert CourseDraft.load_choices(store, path_id)[candidate["id"]] is False
    attached = next(item for item in after["attached"] if item["source_id"] == identity)
    assert attached["candidate_id"] == candidate["id"]
    assert attached["available"] is True
    assert attached["kb_id"] == destination.ref
    book = next(book for book in after["course"]["books"] if book["document_id"] == identity)
    assert book["available"] is True
    assert book["kb_name"] == destination.ref
    # GET projects current location but never migrates persisted course references.
    assert CourseStore(store).course_for_path(path_id).books == stored_before
    listed = await env.api.get("/api/courses")
    assert listed.status_code == 200, listed.text
    course = next(c for c in listed.json()["courses"] if c["path_id"] == path_id)
    assert next(b for b in course["books"] if b["document_id"] == identity)["available"] is True

    source = next(
        source for source in store.get_topic(path_id).sources if source.source_id == identity
    )
    grounded = await _ground_file_source(source)
    assert grounded.available is True
    assert grounded.excerpt == "Synthetic original document"
    assert grounded.metadata["documents"] == [identity]
    assert grounded.metadata["kb_name"] == destination.ref
    assert catalog.book_by_id(destination.ref, identity).document_key == "nested/renamed.md"
    assert original.document_id("original.md") != identity


@pytest.mark.asyncio
async def test_draft_attachment_rejects_path_fields_and_does_not_guess_an_id(env: CourseEnv):
    path_id = await create_course(env)
    response = await add_book(env, path_id, kb_id=env.shelf["math_tb"].ref, document_key="la")
    assert response.status_code == 422, response.text
    assert [source.kind.value for source in LearningStore().get_topic(path_id).sources] == ["goal"]


@pytest.mark.asyncio
async def test_grounding_refuses_duplicate_visible_id_instead_of_reading_either_book(monkeypatch):
    monkeypatch.setattr(
        catalog,
        "list_books",
        lambda: [
            catalog.BookEntry("admin:kb:a", "a.pdf", "A", document_id="doc-shared"),
            catalog.BookEntry("admin:kb:b", "b.pdf", "B", document_id="doc-shared"),
        ],
    )
    monkeypatch.setattr(
        catalog,
        "document_text_by_id",
        lambda *_args, **_kwargs: pytest.fail("ambiguous identity must not be read"),
    )
    source = TopicSource(
        id="source-a",
        kind="file",
        source_id="doc-shared",
        label="Synthetic",
        metadata={"kb_name": "admin:kb:a"},
    )

    grounded = await _ground_file_source(source)

    assert grounded.available is False
    assert grounded.metadata["unavailable_during_generation"] is True


@pytest.mark.asyncio
async def test_whole_library_choice_keeps_its_saved_id_after_draft_reload(env: CourseEnv):
    library = shelve(
        env.libraries,
        "unclassified",
        {"misc.pdf": ("other", "Unclassified document", "")},
    )
    path_id = await create_course(env)
    # Stored before document choices switched to stable document identities.
    saved_id = "cand_ad11d6f0c87dfdad"
    CourseDraft.record_choices(LearningStore(), path_id, {saved_id: True})
    after = CourseDraft.build_draft(LearningStore(), path_id)
    reloaded = next(
        item
        for group in after["groups"]
        for item in group["candidates"]
        if item["source_kind"] == "knowledge_base" and item["source_id"] == library.ref
    )
    assert reloaded["id"] == saved_id
    assert reloaded["checked"] is True
    assert reloaded["attached"] is False

    await build(path_id)
    sources = LearningStore().get_topic(path_id).sources
    attached = next(source for source in sources if source.source_id == library.ref)
    assert attached.kind.value == "knowledge_base"
    assert attached.metadata["course_draft_candidate"] == saved_id
    assert CourseDraft.load_choices(LearningStore(), path_id)[saved_id] is True


@pytest.mark.asyncio
async def test_duplicate_id_in_two_readable_libraries_is_rejected_until_ownership_is_unique(
    env: CourseEnv,
):
    from deeptutor.knowledge.document_registry import register_library_document

    original, duplicate = env.shelf["math_tb"], env.shelf["math_tb2"]
    original.add({"original.md": "Synthetic original"})
    identity = original.document_id("original.md")
    path_id = await create_course(env)
    added = await add_book(env, path_id, kb_id=original.ref, document_id=identity)
    assert added.status_code == 200, added.text
    source = next(
        source
        for source in LearningStore().get_topic(path_id).sources
        if source.source_id == identity
    )
    register_library_document(
        duplicate.folder / "metadata.json", "duplicate.md", document_id=identity
    )
    duplicate.add({"duplicate.md": "Synthetic conflicting document"})
    assert sum(book.document_id == identity for book in catalog.list_books()) == 2

    draft = CourseDraft.build_draft(LearningStore(), path_id)
    assert all(
        candidate["source_id"] != identity
        for group in draft["groups"]
        for candidate in group["candidates"]
    )
    attached = next(item for item in draft["attached"] if item["source_id"] == identity)
    assert attached["available"] is False and attached["candidate_id"] is None
    book = next(book for book in draft["course"]["books"] if book["document_id"] == identity)
    assert book["available"] is False
    listed = await env.api.get("/api/courses")
    assert listed.status_code == 200, listed.text
    course = next(c for c in listed.json()["courses"] if c["path_id"] == path_id)
    assert next(book for book in course["books"] if book["document_id"] == identity)[
        "available"
    ] is False
    assert (await _ground_file_source(source)).available is False

    other_path = await create_course(
        env, course={"discipline": "math", "canonical_name": "Synthetic separate course"}
    )
    refused = await add_book(env, other_path, kb_id=original.ref, document_id=identity)
    assert refused.status_code == 400, refused.text
    assert all(
        item.source_id != identity for item in LearningStore().get_topic(other_path).sources
    )

    # An unreadable duplicate does not participate in the readable ownership set.
    env.libraries.revoke(STUDENT, duplicate.ref)
    restored = CourseDraft.build_draft(LearningStore(), path_id)
    assert next(book for book in restored["course"]["books"] if book["document_id"] == identity)[
        "available"
    ] is True
    grounded = await _ground_file_source(source)
    assert grounded.available is True and grounded.excerpt == "Synthetic original"
