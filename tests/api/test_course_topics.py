"""The stored outline prompt and creating a topic together with its course.

Reuses the course identity harness by import (read-only).
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
import sqlite3

import pytest

from deeptutor.learning.course_models import CourseExistsError, CourseNotFoundError
from deeptutor.learning.course_store import CourseStore
from deeptutor.learning.course_topic import CourseTopicLink
from deeptutor.learning.storage import LearningStore
from tests.acceptance.course_identity.harness import CourseEnv, build_env

pytestmark = pytest.mark.asyncio


@pytest.fixture
def course_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[CourseEnv]:
    yield build_env(monkeypatch, tmp_path)


def _path_count(env: CourseEnv) -> int:
    if not env.db_path.exists():
        return 0
    with sqlite3.connect(env.db_path) as conn:
        return int(conn.execute("SELECT COUNT(*) FROM mastery_paths").fetchone()[0])


def _topic_body(**course: str) -> dict:
    body: dict = {
        "goal": "学会线性代数的特征值",
        "emoji": "🧭",
        "sources": [{"kind": "goal", "label": "Learning goal", "excerpt": "学会线性代数的特征值"}],
        "modules": [],
    }
    if course:
        body["course"] = course
    return body


async def test_store_mark_keeps_revision_and_rejects_unknown(tmp_path: Path) -> None:
    store = CourseStore(LearningStore(root=tmp_path / "learning"))
    course, _binding, _ = store.create_course(discipline="math", canonical_name="线性代数")
    marked = store.mark_outline_prompted(course.course_id)
    assert marked.outline_prompted_at is not None
    assert marked.revision == course.revision, "marking the prompt is not a course edit"
    again = store.mark_outline_prompted(course.course_id)
    assert again.outline_prompted_at == marked.outline_prompted_at
    with pytest.raises(CourseNotFoundError):
        store.mark_outline_prompted("crs_missing")


async def test_topic_with_a_new_course_is_that_course_path(course_env: CourseEnv) -> None:
    response = await course_env.api.post(
        "/api/mastery-paths/topics",
        json=_topic_body(discipline="math", canonical_name="线性代数"),
    )
    assert response.status_code == 200, response.text
    topic = response.json()
    course = topic["course"]
    assert course["path_id"] == topic["path_id"]
    assert course["canonical_name"] == "线性代数"
    assert course["origin"] == "user_create"
    assert course["path_status"] == "draft"
    assert course["outline_prompted_at"] is None
    assert topic["name"] == "线性代数", "the course name names the topic (no naming call)"
    assert course_env.namer.calls == []

    listed = await course_env.api.get("/api/courses", params={"status": "active"})
    assert [c["course_id"] for c in listed.json()["courses"]] == [course["course_id"]]
    # The new path is a course path, never a legacy plan path.
    store = CourseStore(LearningStore(root=course_env.root))
    assert not store.is_legacy_plan_path(topic["path_id"])


async def test_medical_sub_discipline_is_kept(course_env: CourseEnv) -> None:
    response = await course_env.api.post(
        "/api/mastery-paths/topics",
        json=_topic_body(discipline="medical", discipline_sub="physiology", canonical_name="生理学"),
    )
    assert response.status_code == 200, response.text
    assert response.json()["course"]["discipline_sub"] == "physiology"


async def test_existing_course_name_is_refused_before_any_path(course_env: CourseEnv) -> None:
    existing = await course_env.create_course("线性代数")
    before = _path_count(course_env)
    response = await course_env.api.post(
        "/api/mastery-paths/topics",
        json=_topic_body(discipline="math", canonical_name="线性代数"),
    )
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "course_exists"
    assert detail["existing"]["course_id"] == existing["course_id"]
    assert _path_count(course_env) == before, "a refused course must not leave a topic path"


async def test_invalid_course_fields_are_refused_before_any_path(course_env: CourseEnv) -> None:
    before = _path_count(course_env)
    response = await course_env.api.post(
        "/api/mastery-paths/topics",
        json=_topic_body(discipline="astrology", canonical_name="星座"),
    )
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "invalid_course_input"
    sub = await course_env.api.post(
        "/api/mastery-paths/topics",
        json=_topic_body(discipline="math", discipline_sub="physiology", canonical_name="线代"),
    )
    assert sub.status_code == 422, sub.text
    assert _path_count(course_env) == before


async def test_any_attach_failure_removes_the_new_path(
    course_env: CourseEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not only CourseError — any failure after the path exists removes it."""

    def boom(self, *args, **kwargs):
        raise RuntimeError("attach exploded")

    monkeypatch.setattr(CourseTopicLink, "attach", boom)
    before = _path_count(course_env)
    try:
        response = await course_env.api.post(
            "/api/mastery-paths/topics",
            json=_topic_body(discipline="math", canonical_name="线性代数"),
        )
    except RuntimeError as exc:  # the ASGI transport re-raises unhandled app errors
        assert "attach exploded" in str(exc)
    else:
        assert response.status_code == 500, response.text
    assert _path_count(course_env) == before, "a failed course must not leave a topic path"


async def test_failing_cleanup_does_not_mask_the_course_error(
    course_env: CourseEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    def taken(self, *args, **kwargs):
        raise CourseExistsError("a racing writer took the name")

    def cannot_delete(self, path_id):
        raise OSError("disk says no")

    monkeypatch.setattr(CourseTopicLink, "attach", taken)
    monkeypatch.setattr(LearningStore, "delete", cannot_delete)
    response = await course_env.api.post(
        "/api/mastery-paths/topics",
        json=_topic_body(discipline="math", canonical_name="线性代数"),
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "course_exists"


async def test_course_name_is_stripped_before_its_length_check(course_env: CourseEnv) -> None:
    """Surrounding spaces neither count toward 80 nor make a name."""
    padded = "  " + "线" * 80 + "  "
    response = await course_env.api.post(
        "/api/mastery-paths/topics",
        json=_topic_body(discipline="math", canonical_name=padded),
    )
    assert response.status_code == 200, response.text
    assert response.json()["course"]["canonical_name"] == "线" * 80
    before = _path_count(course_env)
    blank = await course_env.api.post(
        "/api/mastery-paths/topics",
        json=_topic_body(discipline="math", canonical_name="   "),
    )
    assert blank.status_code == 422, blank.text
    assert _path_count(course_env) == before


async def test_topic_without_course_keeps_the_old_shape(course_env: CourseEnv) -> None:
    body = _topic_body()
    body["name"] = "旧式主题"
    response = await course_env.api.post("/api/mastery-paths/topics", json=body)
    assert response.status_code == 200, response.text
    assert "course" not in response.json()
    listed = await course_env.api.get("/api/courses", params={"status": "active"})
    assert listed.json()["courses"] == []
