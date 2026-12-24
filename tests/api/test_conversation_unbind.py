"""Take a conversation out of its course ("移出课程") through the REST API.

Reuses the course identity harness (offline, in-process app, scripted JEV, real turn runtime with a fake
orchestrator). The session store of the harness stands for the caller's own conversations.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path

import pytest

from deeptutor.learning.course_binding import CourseBindingService
from deeptutor.learning.storage import LearningStore
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from tests.acceptance.course_identity.harness import (
    CourseEnv,
    build_env,
    error_code,
    one,
    rows,
)

pytestmark = pytest.mark.asyncio


@pytest.fixture
def course_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[CourseEnv]:
    env = build_env(monkeypatch, tmp_path)
    monkeypatch.setattr(CourseBindingService, "session_store_provider", lambda: env.turns.store)
    yield env


async def _bound_session(env: CourseEnv) -> tuple[dict, str, str]:
    course = await env.create_course("线性代数", "math")
    env.jev.probs = {"线性代数": 0.95}
    turn = await env.turns.send(None, "请讲讲线性代数里的特征值分解")
    binding = await env.binding(turn.session_id)
    assert binding is not None and binding["state"] == "bound"
    return course, turn.session_id, turn.turn_id


def _membership(env: CourseEnv, session_id: str) -> int:
    return rows(
        env.db_path,
        "SELECT COUNT(*) AS n FROM mastery_path_sessions WHERE session_id = ?",
        (session_id,),
    )[0]["n"]


async def test_bound_to_unbound_to_next_turn(course_env: CourseEnv) -> None:
    env = course_env
    course, sid, first_turn = await _bound_session(env)
    # Seed membership and a lease explicitly (a finished turn leaves neither reliably).
    with LearningStore(root=env.root)._connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO mastery_path_sessions (path_id, session_id, created_at, last_seen_at)"
            " VALUES (?, ?, 1, 1)",
            (course["path_id"], sid),
        )
        conn.commit()
    assert _membership(env, sid) == 1
    await env.turns.store.update_session_preferences(sid, {"mastery_path_id": course["path_id"]})
    jev_calls = len(env.jev.bodies)

    response = await env.api.post(f"/api/courses/sessions/{sid}/unbind")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["unbound"] is True
    assert body["previous_course_id"] == course["course_id"]
    assert body["binding"]["state"] == "declined"
    assert body["binding"]["course_id"] == ""

    view = await env.session_view(sid)
    assert view["binding"]["state"] == "declined" and view["course"] is None
    # Path membership and the remembered course path are gone; the history keeps the course.
    assert _membership(env, sid) == 0
    session = await env.turns.store.get_session(sid)
    assert (session["preferences"].get("mastery_path_id") or "") == ""
    history = env.binding_rows(sid)
    assert [row["state"] for row in history] == ["ended", "declined"]
    assert history[0]["course_id"] == course["course_id"]
    assert env.turn_record(first_turn)["course_id"] == course["course_id"], "recorded turns stay"

    # The next turn runs unbound and is not matched again, even though the message fits the course.
    nxt = await env.turns.send(sid, "再讲讲线性代数里的特征向量")
    assert nxt.course.get("status") == "declined"
    assert not nxt.course.get("course_id")
    assert len(env.jev.bodies) == jev_calls, "no JEV call after unbinding"
    assert env.turn_record(nxt.turn_id) is None, "course_context writes no turn record"
    assert (await env.binding(sid))["state"] == "declined"
    assert env.turn_record(first_turn)["course_id"] == course["course_id"]


async def test_unbind_is_idempotent(course_env: CourseEnv) -> None:
    env = course_env
    _course, sid, _turn = await _bound_session(env)
    first = (await env.api.post(f"/api/courses/sessions/{sid}/unbind")).json()
    second_response = await env.api.post(f"/api/courses/sessions/{sid}/unbind")
    assert second_response.status_code == 200
    second = second_response.json()
    assert second["unbound"] is False
    assert second["previous_course_id"] == ""
    assert second["binding"]["binding_id"] == first["binding"]["binding_id"]
    assert len(env.binding_rows(sid)) == 2


async def test_unbind_of_a_conversation_without_a_binding_changes_nothing(
    course_env: CourseEnv,
) -> None:
    env = course_env
    # A conversation with no binding row (empty first message: no matching, no binding).
    turn = await env.turns.send(None, "")
    response = await env.api.post(f"/api/courses/sessions/{turn.session_id}/unbind")
    assert response.status_code == 200, response.text
    assert response.json() == {"unbound": False, "previous_course_id": "", "binding": None}
    assert env.binding_rows(turn.session_id) == []


async def test_unbound_conversation_can_be_bound_again(course_env: CourseEnv) -> None:
    env = course_env
    course, sid, _turn = await _bound_session(env)
    await env.api.post(f"/api/courses/sessions/{sid}/unbind")
    response = await env.api.put(
        f"/api/courses/sessions/{sid}",
        json={"course_id": course["course_id"], "mode": "resolve"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["binding"]["state"] == "bound"
    assert response.json()["binding"]["course_id"] == course["course_id"]


async def test_unbind_during_a_running_turn_returns_409(course_env: CourseEnv) -> None:
    env = course_env
    _course, sid, _turn = await _bound_session(env)
    env.turns.gate = asyncio.Event()
    entered = env.turns.entered
    _sid, running = await env.turns.start(sid, "再问一次线性代数")
    for _ in range(100):
        if env.turns.entered > entered:
            break
        await asyncio.sleep(0.03)
    try:
        response = await env.api.post(f"/api/courses/sessions/{sid}/unbind")
        assert response.status_code == 409, response.text
        assert error_code(response) == "turn_running"
    finally:
        env.turns.gate.set()
        await env.turns.drain(running)
        env.turns.gate = None
    assert (await env.binding(sid))["state"] == "bound"


async def test_unbind_unknown_conversation_is_404(course_env: CourseEnv) -> None:
    response = await course_env.api.post("/api/courses/sessions/no-such-session/unbind")
    assert response.status_code == 404
    assert error_code(response) == "session_not_found"


async def test_unbind_is_owner_only(
    course_env: CourseEnv, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Another user's session store does not know the conversation: 404, and the binding is untouched."""
    env = course_env
    course, sid, _turn = await _bound_session(env)
    other_store = SQLiteSessionStore(tmp_path / "other_user_chat_history.db")
    monkeypatch.setattr(CourseBindingService, "session_store_provider", lambda: other_store)

    response = await env.api.post(f"/api/courses/sessions/{sid}/unbind")
    assert response.status_code == 404, response.text
    assert error_code(response) == "session_not_found"

    monkeypatch.setattr(CourseBindingService, "session_store_provider", lambda: env.turns.store)
    binding = await env.binding(sid)
    assert binding["state"] == "bound" and binding["course_id"] == course["course_id"]
    assert one(env.db_path, "SELECT 1 AS n FROM mastery_path_sessions WHERE session_id = ?", (sid,))


async def test_unbind_with_an_admitted_but_uncommitted_turn_returns_409(
    course_env: CourseEnv,
) -> None:
    """A turn after begin_turn and before the course commit has no turn record yet."""
    env = course_env
    _course, sid, _turn = await _bound_session(env)
    started = await env.turns.store.begin_turn(sid, "tm_mastery")
    response = await env.api.post(f"/api/courses/sessions/{sid}/unbind")
    assert response.status_code == 409, response.text
    assert error_code(response) == "turn_running"
    assert (await env.binding(sid))["state"] == "bound"
    assert started["id"]


async def test_unbind_reports_a_failed_preference_clear_and_a_retry_fixes_it(
    course_env: CourseEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = course_env
    course, sid, _turn = await _bound_session(env)
    await env.turns.store.update_session_preferences(sid, {"mastery_path_id": course["path_id"]})
    store = env.turns.store
    real = store.update_session_preferences

    async def failing(*_args, **_kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(store, "update_session_preferences", failing)
    response = await env.api.post(f"/api/courses/sessions/{sid}/unbind")
    assert response.status_code == 500, response.text
    assert error_code(response) == "preference_clear_failed"
    assert (await env.binding(sid))["state"] == "declined"

    monkeypatch.setattr(store, "update_session_preferences", real)
    retry = await env.api.post(f"/api/courses/sessions/{sid}/unbind")
    assert retry.status_code == 200 and retry.json()["unbound"] is False
    session = await store.get_session(sid)
    assert (session["preferences"].get("mastery_path_id") or "") == ""


async def test_unbind_of_a_pending_conversation_is_a_no_op(course_env: CourseEnv) -> None:
    env = course_env
    await env.create_course("线性代数", "math")
    await env.create_course("概率论", "math")
    env.jev.probs = {"线性代数": 0.6, "概率论": 0.5}
    turn = await env.turns.send(None, "线性代数和概率论")
    before = (await env.binding(turn.session_id))["state"]
    assert before == "pending"
    response = await env.api.post(f"/api/courses/sessions/{turn.session_id}/unbind")
    assert response.status_code == 200 and response.json()["unbound"] is False
    assert (await env.binding(turn.session_id))["state"] == "pending"
