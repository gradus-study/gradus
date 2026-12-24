"""The sidebar's course map reads only the current user's stores (real user contexts, no fakes)."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio

from deeptutor.api.routers.course_map import CourseMapRouter
from deeptutor.learning.course_store import CourseStore
from deeptutor.services.session import get_session_store


def _seed(name: str) -> str:
    async def create() -> str:
        session = await get_session_store().create_session(title=f"{name} chat")
        return str(session.get("id") or session.get("session_id"))

    session_id = asyncio.run(create())
    CourseStore().create_course(discipline="math", canonical_name=name, session_id=session_id)
    return session_id


def test_each_user_sees_only_their_own_courses_and_conversations(as_user) -> None:
    router = CourseMapRouter()  # the app's default stores, resolved per request
    with as_user("u_alice"):
        alice_chat = _seed("Alice algebra")
    with as_user("u_bob"):
        bob_chat = _seed("Bob biology")

    with as_user("u_alice"):
        seen_by_alice = asyncio.run(router.session_map())
    with as_user("u_bob"):
        seen_by_bob = asyncio.run(router.session_map())

    assert [course["name"] for course in seen_by_alice["courses"]] == ["Alice algebra"]
    assert list(seen_by_alice["sessions"]) == [alice_chat]
    assert [course["name"] for course in seen_by_bob["courses"]] == ["Bob biology"]
    assert list(seen_by_bob["sessions"]) == [bob_chat]


def test_a_new_user_sees_an_empty_map(as_user) -> None:
    with as_user("u_carol"):
        assert asyncio.run(CourseMapRouter().session_map()) == {"courses": [], "sessions": {}}
