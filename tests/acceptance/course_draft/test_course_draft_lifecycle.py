"""Path_status lifecycle.

draft -> designing on the first successful mastery_build; designing -> final when the learner confirms.
Every other transition is refused. The status is read from the course the topic belongs to (GET /api/courses).
"""

from __future__ import annotations

import pytest

from tests.acceptance.course_draft.helpers import (
    CONFIRM_ROUTE,
    build_outline,
    course_of,
    create_topic,
)

pytestmark = pytest.mark.asyncio


async def _status(cc_env, path_id: str) -> str:
    return (await course_of(cc_env, path_id))["path_status"]


async def _confirm(cc_env, course_id: str):
    return await cc_env.api.post(CONFIRM_ROUTE.format(course_id=course_id))


async def test_new_course_is_draft(cc_env):
    """A course created from the wizard starts as a draft."""
    created = await create_topic(cc_env, name="线性代数")
    assert await _status(cc_env, created["path_id"]) == "draft"


async def test_first_build_moves_draft_to_designing(cc_env):
    """The first successful mastery_build moves the course draft -> designing."""
    created = await create_topic(cc_env, name="线性代数")
    path_id = created["path_id"]
    built = await build_outline(path_id, mode="replace")
    assert built.success is True, built.content
    assert await _status(cc_env, path_id) == "designing"


async def test_second_build_keeps_designing(cc_env):
    """A later build does not move designing anywhere else."""
    created = await create_topic(cc_env, name="线性代数")
    path_id = created["path_id"]
    assert (await build_outline(path_id, mode="replace")).success is True
    assert (await build_outline(path_id, mode="replace")).success is True
    assert await _status(cc_env, path_id) == "designing"


async def test_learner_confirm_moves_designing_to_final(cc_env):
    """The learner confirms the draft; the course becomes a formal course (final)."""
    created = await create_topic(cc_env, name="线性代数")
    path_id = created["path_id"]
    assert (await build_outline(path_id, mode="replace")).success is True
    course = await course_of(cc_env, path_id)
    response = await _confirm(cc_env, course["course_id"])
    assert response.status_code == 200, response.text
    assert await _status(cc_env, path_id) == "final"


async def test_confirming_a_draft_is_refused(cc_env):
    """Draft -> final is not a transition; the confirm is refused and the course stays draft."""
    created = await create_topic(cc_env, name="线性代数")
    path_id = created["path_id"]
    course = await course_of(cc_env, path_id)
    response = await _confirm(cc_env, course["course_id"])
    assert 400 <= response.status_code < 500, f"draft confirm answered {response.status_code}"
    assert response.status_code != 404, "confirm route missing"
    assert await _status(cc_env, path_id) == "draft"


async def test_build_after_final_does_not_regress(cc_env):
    """Once final, a mastery_build does not move the course back to designing."""
    created = await create_topic(cc_env, name="线性代数")
    path_id = created["path_id"]
    assert (await build_outline(path_id, mode="replace")).success is True
    course = await course_of(cc_env, path_id)
    assert (await _confirm(cc_env, course["course_id"])).status_code == 200
    assert (await build_outline(path_id, mode="replace")).success is True
    assert await _status(cc_env, path_id) == "final"
