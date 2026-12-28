"""Book references survive permission and catalogue changes on both reading routes."""

import pytest

from tests.api.course_draft.conftest import STUDENT, CourseEnv, add_book, create_course


async def read_books(env: CourseEnv, path_id: str):
    draft = await env.api.get(f"/api/mastery-paths/topics/{path_id}/draft")
    assert draft.status_code == 200, draft.text
    courses = await env.api.get("/api/courses")
    assert courses.status_code == 200, courses.text
    course = next(c for c in courses.json()["courses"] if c["path_id"] == path_id)
    attached = next(s for s in draft.json()["attached"] if s["source_id"] == "la")
    assert attached["label"] == "Synthetic textbook"
    return [attached, *draft.json()["course"]["books"], *course["books"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["revoke", "delete", "restore"])
async def test_book_availability_is_current_on_both_routes(env: CourseEnv, change: str):
    path_id = await create_course(env)
    library = env.shelf["math_tb"]
    added = await add_book(
        env, path_id, kb_id=library.ref, document_key="la", title="Synthetic textbook"
    )
    assert added.status_code == 200, added.text
    if change in {"revoke", "restore"}:
        env.libraries.revoke(STUDENT, library.ref)
        reason = "revoked"
    else:
        (library.raw / "la").unlink()
        reason = "deleted"
    for row in await read_books(env, path_id):
        assert row["available"] is False, f"{change}: stale availability: {row}"
        assert row["unavailable_reason"] == reason
    if change == "restore":
        env.libraries.grant(STUDENT, library.ref)
    elif change == "delete":
        library.add({"la": b"%PDF synthetic restored book"})
    else:
        return
    for row in await read_books(env, path_id):
        assert row["available"] is True, f"restored book remains unavailable: {row}"
        assert row["unavailable_reason"] is None
