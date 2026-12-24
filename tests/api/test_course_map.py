"""The sidebar's conversation → course map (``GET /api/courses/session-map``)."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from contextvars import ContextVar
import json
from pathlib import Path
import sqlite3
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from deeptutor.api.routers.course_map import CourseMapRouter, SessionCourseIndex
from deeptutor.learning.course_store import CourseStore
from deeptutor.learning.storage import LearningStore

ROOT = Path(__file__).resolve().parents[2]


class FakeSessionStore:
    """The session store surface the map reads: paged ``list_sessions``."""

    def __init__(self, sessions: list[dict[str, Any]]) -> None:
        self.sessions = sessions
        self.list_calls = 0

    async def list_sessions(self, limit: int = 50, offset: int = 0, **_: Any) -> list[dict[str, Any]]:
        self.list_calls += 1
        return self.sessions[offset : offset + limit]

    async def get_session(self, session_id: str) -> dict[str, Any] | None:  # pragma: no cover
        raise AssertionError("the map must not read conversations one by one")


def session(session_id: str, **preferences: Any) -> dict[str, Any]:
    return {"session_id": session_id, "id": session_id, "title": session_id, "preferences": preferences}


class Learner:
    """One learner's own stores, as the app resolves them per request."""

    def __init__(self, root: Path) -> None:
        self.course_store = CourseStore(LearningStore(root))
        self.sessions = FakeSessionStore([])

    def course(self, name: str, *session_ids: str) -> dict[str, Any]:
        first, *rest = session_ids or ("",)
        course, _binding, _ = self.course_store.create_course(
            discipline="math", canonical_name=name, session_id=first
        )
        for session_id in rest:
            self.course_store.resolve(session_id, course.course_id)
        return course.model_dump()


CURRENT: ContextVar[str] = ContextVar("current_learner", default="")


@pytest.fixture
def learners(tmp_path: Path) -> dict[str, Learner]:
    return {name: Learner(tmp_path / name) for name in ("ana", "ben")}


@pytest.fixture
def client(learners: dict[str, Learner]) -> TestClient:
    router = CourseMapRouter(
        course_store=lambda: learners[CURRENT.get()].course_store,
        session_store=lambda: learners[CURRENT.get()].sessions,
    ).router
    app = FastAPI()
    app.include_router(router, prefix="/api/courses/session-map")
    return TestClient(app)


def get_map(client: TestClient, learner: str) -> dict[str, Any]:
    token = CURRENT.set(learner)
    try:
        response = client.get("/api/courses/session-map")
    finally:
        CURRENT.reset(token)
    assert response.status_code == 200, response.text
    return response.json()


def test_maps_each_conversation_to_its_course(client: TestClient, learners: dict[str, Learner]) -> None:
    ana = learners["ana"]
    algebra = ana.course("线性代数", "s1", "s2")
    calculus = ana.course("微积分")
    ana.sessions.sessions = [session("s1"), session("s2"), session("s3")]

    body = get_map(client, "ana")

    assert [course["name"] for course in body["courses"]] == ["微积分", "线性代数"]
    first = body["courses"][1]
    assert first == {
        "course_id": algebra["course_id"],
        "name": "线性代数",
        "discipline": "math",
        "path_id": algebra["path_id"],
        "path_status": "draft",
        "status": "active",
        "updated_at": pytest.approx(first["updated_at"]),
    }
    assert body["sessions"] == {
        "s1": {"course_id": algebra["course_id"], "path_id": algebra["path_id"], "folder_id": None},
        "s2": {"course_id": algebra["course_id"], "path_id": algebra["path_id"], "folder_id": None},
    }
    assert calculus["course_id"] not in {row["course_id"] for row in body["sessions"].values()}


def test_a_study_conversation_without_a_binding_follows_its_path(
    client: TestClient, learners: dict[str, Learner]
) -> None:
    ana = learners["ana"]
    algebra = ana.course("线性代数")
    ana.sessions.sessions = [
        session("study", workspace_mode="mastery_path", mastery_path_id=algebra["path_id"]),
        # A path id alone does not file a conversation that is not a study conversation.
        session("chat", mastery_path_id=algebra["path_id"]),
    ]

    assert get_map(client, "ana")["sessions"] == {
        "study": {"course_id": algebra["course_id"], "path_id": algebra["path_id"], "folder_id": None}
    }


def test_a_learner_sees_only_their_own_courses_and_conversations(
    client: TestClient, learners: dict[str, Learner]
) -> None:
    ana, ben = learners["ana"], learners["ben"]
    ana.course("线性代数", "a1")
    ben.course("生理学", "b1")
    ana.sessions.sessions = [session("a1")]
    ben.sessions.sessions = [session("b1")]

    seen_by_ana = get_map(client, "ana")
    seen_by_ben = get_map(client, "ben")

    assert [course["name"] for course in seen_by_ana["courses"]] == ["线性代数"]
    assert list(seen_by_ana["sessions"]) == ["a1"]
    assert [course["name"] for course in seen_by_ben["courses"]] == ["生理学"]
    assert list(seen_by_ben["sessions"]) == ["b1"]


def test_a_binding_without_a_listed_conversation_is_left_out(
    client: TestClient, learners: dict[str, Learner]
) -> None:
    ana = learners["ana"]
    ana.course("线性代数", "kept", "deleted")
    ana.sessions.sessions = [session("kept")]

    assert list(get_map(client, "ana")["sessions"]) == ["kept"]


def test_empty_states(client: TestClient, learners: dict[str, Learner]) -> None:
    assert get_map(client, "ana") == {"courses": [], "sessions": {}}

    ana = learners["ana"]
    ana.sessions.sessions = [session("loose")]
    assert get_map(client, "ana") == {"courses": [], "sessions": {}}

    ana.course("线性代数")
    body = get_map(client, "ana")
    assert [course["name"] for course in body["courses"]] == ["线性代数"]
    assert body["sessions"] == {}


def test_declined_and_ended_bindings_do_not_file_a_conversation(
    client: TestClient, learners: dict[str, Learner]
) -> None:
    ana = learners["ana"]
    ana.course("线性代数", "bound")
    ana.course_store.decline("declined")
    ana.sessions.sessions = [session("bound"), session("declined")]

    assert list(get_map(client, "ana")["sessions"]) == ["bound"]


@pytest.mark.parametrize("conversations", [3, 250])
def test_reads_are_batched_whatever_the_number_of_conversations(
    tmp_path: Path, conversations: int
) -> None:
    learner = Learner(tmp_path / "many")
    ids = [f"s{index}" for index in range(conversations)]
    learner.course("线性代数", *ids)
    learner.sessions.sessions = [session(session_id) for session_id in ids]

    statements: list[str] = []
    with learner.course_store.learning_store._connect() as conn:  # noqa: SLF001
        conn.set_trace_callback(statements.append)
        courses, bound = SessionCourseIndex.read(conn)
        conn.set_trace_callback(None)
    assert len(statements) == 2
    assert len(bound) == conversations

    router = CourseMapRouter(
        course_store=lambda: learner.course_store, session_store=lambda: learner.sessions
    )
    app = FastAPI()
    app.include_router(router.router, prefix="/api/courses/session-map")
    body = TestClient(app).get("/api/courses/session-map").json()
    assert len(body["sessions"]) == conversations
    # One paged read of the index (200 rows a page), never one read per conversation.
    assert learner.sessions.list_calls == conversations // 200 + 1


def test_the_route_is_declared_by_the_mastery_module() -> None:
    manifest = json.loads((ROOT / "deeptutor/modules/manifests/mastery.json").read_text("utf-8"))
    routes = {route["reference"]: route for route in manifest["routes"]}
    route = routes["deeptutor.api.routers.course_map:router"]
    assert route["options"]["prefix"] == "/api/courses/session-map"
    # Same guard as the course routes: a learning account reaches it through the "reading" surface.
    assert route["auth"] == routes["deeptutor.api.routers.courses:router"]["auth"]
    assert "deeptutor/api/routers/course_map.py" in manifest["paths"]


def test_the_index_reads_rows_from_a_plain_connection(tmp_path: Path) -> None:
    learner = Learner(tmp_path / "plain")
    learner.course("线性代数", "s1")
    conn = sqlite3.connect(learner.course_store.learning_store.db_path)
    try:
        courses, bound = SessionCourseIndex.read(conn)
    finally:
        conn.close()
    assert [course["name"] for course in courses] == ["线性代数"]
    assert bound == {"s1": courses[0]["course_id"]}


def test_a_conversation_taken_out_of_its_course_is_not_filed_by_its_path(
    client: TestClient, learners: dict[str, Learner]
) -> None:
    ana = learners["ana"]
    algebra = ana.course("线性代数", "out")
    ana.course_store.unbind("out")
    # Even if the remembered path were still there, the declined binding wins.
    ana.sessions.sessions = [
        session("out", workspace_mode="mastery_path", mastery_path_id=algebra["path_id"])
    ]

    assert get_map(client, "ana")["sessions"] == {}
