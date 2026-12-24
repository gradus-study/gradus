"""Course identity, uniqueness and the default path.

Interface assumptions beyond harness.py A1-A12:
  I1  Normalization: NFKC, casefold, then whitespace and the listed punctuation removed. Names that
      differ only by these rules collide inside one discipline. The collision answer is 409 course_exists with
      detail.existing (a Course). Only the listed examples are asserted here, not the full rule.
  I2  Alias collisions: an alias equal (after normalization) to another course's canonical name or alias is a 409
      course_exists. The same name in a different discipline is allowed (the unique index is per discipline).
  I3  An empty normalized name is 422.
  I4  Concurrent creates of one name leave exactly one row. Exactly one response is 201, the other 409.
  I5  Default path: path_id is set on creation, present in mastery_paths, path_status "draft", and
      owner_session_id ''. DELETE /api/mastery-paths/progress/{path_id} is rejected with a 4xx and the path survives.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio

import pytest

from tests.acceptance.course_identity.harness import CourseEnv, error_code, rows

pytestmark = pytest.mark.asyncio


async def test_name_variants_collide_within_a_discipline(course_env: CourseEnv):
    env = course_env
    linalg = await env.create_course("线性代数", "math")

    for variant in ["《线性代数》", " 线性 代数 ", "线性代数。", "线性代数（）"]:
        response = await env.api.post(
            "/api/courses", json={"discipline": "math", "canonical_name": variant}
        )
        assert response.status_code == 409, (variant, response.status_code, response.text)
        assert error_code(response) == "course_exists", (variant, response.text)
        existing = response.json()["detail"]["existing"]
        assert existing["course_id"] == linalg["course_id"], variant


async def test_latin_names_collide_after_nfkc_and_casefold(course_env: CourseEnv):
    env = course_env
    linear = await env.create_course("Linear Algebra", "math")

    for variant in ["linear algebra", "ＬＩＮＥＡＲ　ＡＬＧＥＢＲＡ"]:
        response = await env.api.post("/api/courses", json={"discipline": "math", "canonical_name": variant})
        assert response.status_code == 409, (variant, response.text)
        assert error_code(response) == "course_exists"
        assert response.json()["detail"]["existing"]["course_id"] == linear["course_id"]


async def test_same_name_in_another_discipline_is_allowed(course_env: CourseEnv):
    env = course_env
    await env.create_course("线性代数", "math")
    other = await env.create_course("线性代数", "cs")
    assert other["discipline"] == "cs"


async def test_alias_collides_with_other_course_name(course_env: CourseEnv):
    env = course_env
    linalg = await env.create_course("线性代数", "math", aliases=["线代"])

    # A new canonical name equal to an existing alias of another course.
    response = await env.api.post("/api/courses", json={"discipline": "math", "canonical_name": "线代"})
    assert response.status_code == 409, response.text
    assert error_code(response) == "course_exists"
    assert response.json()["detail"]["existing"]["course_id"] == linalg["course_id"]

    # A new course whose alias equals an existing canonical name.
    response = await env.api.post(
        "/api/courses",
        json={"discipline": "math", "canonical_name": "数学分析", "aliases": ["《线性代数》"]},
    )
    assert response.status_code == 409, response.text
    assert error_code(response) == "course_exists"

    # PATCH: adding an alias that equals another course's canonical name.
    prob = await env.create_course("概率论", "math")
    response = await env.api.patch(
        f"/api/courses/{prob['course_id']}",
        json={"revision": prob["revision"], "add_aliases": ["线性代数"]},
    )
    assert response.status_code == 409, response.text
    assert error_code(response) == "course_exists"


async def test_empty_normalized_name_is_422(course_env: CourseEnv):
    env = course_env
    response = await env.api.post("/api/courses", json={"discipline": "math", "canonical_name": "《》 ·"})
    assert response.status_code == 422, response.text


async def test_lookup_finds_the_exact_course_for_a_variant(course_env: CourseEnv):
    env = course_env
    linalg = await env.create_course("线性代数", "math", aliases=["线代"])
    response = await env.api.post("/api/courses/lookup", json={"name": "《线代》", "discipline": "math"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["alias_hit"] is not None and body["alias_hit"]["course_id"] == linalg["course_id"]


async def test_concurrent_creates_leave_one_row(course_env: CourseEnv):
    env = course_env
    body = {"discipline": "math", "canonical_name": "微积分"}
    first, second = await asyncio.gather(
        env.api.post("/api/courses", json=body),
        env.api.post("/api/courses", json=body),
    )
    assert sorted([first.status_code, second.status_code]) == [201, 409], (first.text, second.text)
    loser = first if first.status_code == 409 else second
    assert error_code(loser) == "course_exists"
    count = rows(env.db_path, "SELECT COUNT(*) AS n FROM tm_courses WHERE canonical_name = ? AND discipline = ?", ("微积分", "math"))
    assert count[0]["n"] == 1


async def test_course_owns_a_draft_default_path(course_env: CourseEnv):
    env = course_env
    course = await env.create_course("线性代数", "math")
    assert course["path_id"], "a course must have a default path from creation"
    assert course["path_status"] == "draft"

    path_rows = rows(env.db_path, "SELECT owner_session_id FROM mastery_paths WHERE path_id = ?", (course["path_id"],))
    assert len(path_rows) == 1, "the default path must exist in mastery_paths at creation"
    assert path_rows[0]["owner_session_id"] == "", "a course path is never owned by a conversation"

    from deeptutor.learning.storage import LearningStore

    assert LearningStore().exists(course["path_id"])


async def test_deleting_a_course_path_is_rejected(course_env: CourseEnv):
    env = course_env
    course = await env.create_course("线性代数", "math")
    response = await env.api.delete(f"/api/mastery-paths/progress/{course['path_id']}")
    assert 400 <= response.status_code < 500, response.text

    from deeptutor.learning.storage import LearningStore

    assert LearningStore().exists(course["path_id"]), "the rejected delete must leave the course path intact"
