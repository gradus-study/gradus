"""Course references and learner choices follow a document, never its displayed path."""

import pytest

from deeptutor.evidence import catalog
from deeptutor.learning.course_draft import CourseDraft
from deeptutor.learning.course_store import CourseStore
from deeptutor.learning.storage import LearningStore
from deeptutor.learning.topic_generation import _ground_file_source
from tests.api.course_draft.conftest import CourseEnv, add_book, create_course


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
