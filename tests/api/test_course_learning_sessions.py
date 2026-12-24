""""continue learning" creates a study conversation bound to its course.

The course's planning conversation must stay exactly where it is. These tests use the course identity
in-process harness (offline, temporary learning + session stores) and go through the REST route.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
import sqlite3

import pytest

from deeptutor.learning.course_binding import CourseBindingService
from tests.acceptance.course_identity.harness import CourseEnv, build_env, error_code, rows

pytestmark = pytest.mark.asyncio


@pytest.fixture
def course_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[CourseEnv]:
    env = build_env(monkeypatch, tmp_path)
    monkeypatch.setattr(CourseBindingService, "session_store_provider", lambda: env.turns.store)
    yield env


async def _final_course(env: CourseEnv, name: str = "线性代数") -> dict:
    course = await env.create_course(name)
    with sqlite3.connect(env.db_path) as conn:
        conn.execute(
            "UPDATE tm_courses SET path_status = 'final' WHERE course_id = ?",
            (course["course_id"],),
        )
        conn.commit()
    return course


async def _planning_session(env: CourseEnv, course: dict) -> str:
    session = await env.turns.store.create_session(title="规划线性代数")
    session_id = session["session_id"]
    response = await env.api.put(
        f"/api/courses/sessions/{session_id}",
        json={"course_id": course["course_id"], "mode": "resolve"},
    )
    assert response.status_code == 200, response.text
    await env.turns.store.update_session_preferences(
        session_id,
        {
            "workspace_mode": "mastery_path",
            "capability": "tm_mastery",
            "mastery_path_id": course["path_id"],
            "mastery_session_mode": "outline",
        },
        touch=False,
    )
    return session_id


async def test_creates_a_bound_study_session_and_leaves_planning_alone(
    course_env: CourseEnv,
) -> None:
    env = course_env
    course = await _final_course(env)
    planning_id = await _planning_session(env, course)
    planning_before = await env.turns.store.get_session(planning_id)
    planning_binding_before = env.binding_rows(planning_id)

    response = await env.api.post(
        f"/api/courses/{course['course_id']}/sessions", json={"mode": "study"}
    )

    assert response.status_code == 201, response.text
    body = response.json()
    session_id = body["session"]["session_id"]
    assert session_id and session_id != planning_id
    assert body["binding"]["state"] == "bound"
    assert body["binding"]["course_id"] == course["course_id"]

    created = await env.turns.store.get_session(session_id)
    assert created["preferences"]["workspace_mode"] == "mastery_path"
    assert created["preferences"]["capability"] == "tm_mastery"
    assert created["preferences"]["mastery_path_id"] == course["path_id"]
    assert created["preferences"]["mastery_session_mode"] == "study"
    assert (await env.binding(session_id))["course_id"] == course["course_id"]

    # The planning conversation keeps its mode, its binding and its path membership.
    planning_after = await env.turns.store.get_session(planning_id)
    assert planning_after["preferences"] == planning_before["preferences"]
    assert env.binding_rows(planning_id) == planning_binding_before
    members = rows(
        env.db_path,
        "SELECT session_id FROM mastery_path_sessions WHERE path_id = ? ORDER BY session_id",
        (course["path_id"],),
    )
    assert {row["session_id"] for row in members} == {planning_id, session_id}


async def test_only_an_active_confirmed_course_can_open_a_learning_session(
    course_env: CourseEnv,
) -> None:
    env = course_env
    missing = await env.api.post("/api/courses/crs_missing/sessions", json={})
    assert missing.status_code == 404
    assert error_code(missing) == "course_not_found"

    draft = await env.create_course("草稿课程")
    refused = await env.api.post(f"/api/courses/{draft['course_id']}/sessions", json={})
    assert refused.status_code == 422
    assert error_code(refused) == "mode_not_applicable"
    assert await env.turns.store.list_sessions() == []


async def test_a_failed_binding_removes_the_conversation_it_had_created(
    course_env: CourseEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = course_env
    course = await _final_course(env)
    planning_id = await _planning_session(env, course)

    async def refuse(*_args, **_kwargs):
        raise RuntimeError("the binding could not be written")

    monkeypatch.setattr(CourseBindingService, "change_binding", refuse)

    with pytest.raises(RuntimeError, match="binding could not be written"):
        await env.api.post(f"/api/courses/{course['course_id']}/sessions", json={})

    # The half-built conversation is gone; the planning conversation never moved.
    left = await env.turns.store.list_sessions()
    assert [session["session_id"] for session in left] == [planning_id]
