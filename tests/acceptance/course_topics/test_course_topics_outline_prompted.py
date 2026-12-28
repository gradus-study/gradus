"""The one-time outline prompt of a course.

Interface assumptions beyond the course identity harness (A1-A12):
  V1  Every REST course object (POST /api/courses, GET /api/courses, PATCH, lookup results) carries the key
      "outline_prompted_at", whose value is null or a number (never bool, never a string).
  V2  POST /api/courses/{course_id}/outline-prompted returns 200 with {"course": Course}. When the field is null it
      is set to the current epoch time. When it already has a value it is not changed (idempotent).
  V3  An unknown course_id returns 404 (the error code is not asserted).
  V4  The endpoint changes no other field of the course (discipline, canonical_name, aliases, path_id, path_status,
      kind, books, status, origin, created_at).
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import time

import pytest

from tests.acceptance.course_identity.harness import CourseEnv

pytestmark = pytest.mark.asyncio

UNCHANGED = (
    "discipline",
    "discipline_sub",
    "canonical_name",
    "aliases",
    "path_id",
    "path_status",
    "kind",
    "books",
    "status",
    "origin",
    "created_at",
)


def assert_has_outline_field(course: dict) -> None:
    assert "outline_prompted_at" in course, f"course object lacks outline_prompted_at (V1): {sorted(course)}"
    value = course["outline_prompted_at"]
    assert value is None or (isinstance(value, (int, float)) and not isinstance(value, bool)), value


async def test_v11_create_returns_outline_prompted_at_null(course_env: CourseEnv):
    course = await course_env.create_course("线性代数")
    assert_has_outline_field(course)
    assert course["outline_prompted_at"] is None


async def test_v11_field_appears_in_list_lookup_and_patch(course_env: CourseEnv):
    course = await course_env.create_course("线性代数")

    listed = await course_env.api.get("/api/courses", params={"status": "active"})
    assert listed.status_code == 200, listed.text
    courses = listed.json()["courses"]
    assert courses, "GET /api/courses returned no active course"
    for item in courses:
        assert_has_outline_field(item)

    looked = await course_env.api.post("/api/courses/lookup", json={"name": "线性代数", "discipline": "math"})
    assert looked.status_code == 200, looked.text
    exact = looked.json()["exact"]
    assert exact is not None, "lookup did not return the exact course"
    assert_has_outline_field(exact)

    patched = await course_env.api.patch(
        f"/api/courses/{course['course_id']}",
        json={"revision": course["revision"], "canonical_name": "线性代数（修订）"},
    )
    assert patched.status_code == 200, patched.text
    assert_has_outline_field(patched.json()["course"])


async def test_v11_first_call_sets_current_time(course_env: CourseEnv):
    course = await course_env.create_course("线性代数")
    before = time.time()  # noqa: TID251 -- this verifies the production timestamp is current.
    response = await course_env.api.post(f"/api/courses/{course['course_id']}/outline-prompted")
    after = time.time()  # noqa: TID251 -- this verifies the production timestamp is current.
    assert response.status_code == 200, response.text
    body = response.json()
    assert "course" in body, body
    value = body["course"]["outline_prompted_at"]
    assert isinstance(value, (int, float)) and not isinstance(value, bool), value
    assert before - 5 <= value <= after + 5, (value, before, after)


async def test_v11_second_call_is_idempotent(course_env: CourseEnv):
    course = await course_env.create_course("线性代数")
    url = f"/api/courses/{course['course_id']}/outline-prompted"
    first = await course_env.api.post(url)
    assert first.status_code == 200, first.text
    first_value = first.json()["course"]["outline_prompted_at"]
    assert first_value is not None

    await asyncio.sleep(0)
    second = await course_env.api.post(url)
    assert second.status_code == 200, second.text
    assert second.json()["course"]["outline_prompted_at"] == first_value

    listed = await course_env.api.get("/api/courses", params={"status": "active"})
    stored = [c for c in listed.json()["courses"] if c["course_id"] == course["course_id"]]
    assert stored and stored[0]["outline_prompted_at"] == first_value


async def test_v11_unknown_course_is_404(course_env: CourseEnv):
    await course_env.create_course("线性代数")
    response = await course_env.api.post("/api/courses/crs_does_not_exist/outline-prompted")
    assert response.status_code == 404, response.text
    assert "course" not in response.json()


async def test_v11_endpoint_changes_no_other_field(course_env: CourseEnv):
    course = await course_env.create_course("线性代数", aliases=["线代"])
    response = await course_env.api.post(f"/api/courses/{course['course_id']}/outline-prompted")
    assert response.status_code == 200, response.text
    after = response.json()["course"]
    for key in UNCHANGED:
        assert after.get(key) == course.get(key), f"field {key!r} changed (V4)"


async def test_v11_patch_after_mark_keeps_the_value(course_env: CourseEnv):
    course = await course_env.create_course("线性代数")
    marked = await course_env.api.post(f"/api/courses/{course['course_id']}/outline-prompted")
    value = marked.json()["course"]["outline_prompted_at"]
    assert value is not None

    patched = await course_env.api.patch(
        f"/api/courses/{course['course_id']}",
        json={"revision": marked.json()["course"]["revision"], "canonical_name": "线性代数二"},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["course"]["outline_prompted_at"] == value


async def test_v11_mark_is_per_course(course_env: CourseEnv):
    first = await course_env.create_course("线性代数")
    second = await course_env.create_course("概率论", discipline="math")
    response = await course_env.api.post(f"/api/courses/{first['course_id']}/outline-prompted")
    assert response.status_code == 200, response.text

    listed = await course_env.api.get("/api/courses", params={"status": "active"})
    by_id = {c["course_id"]: c for c in listed.json()["courses"]}
    assert by_id[first["course_id"]]["outline_prompted_at"] is not None
    assert by_id[second["course_id"]]["outline_prompted_at"] is None
