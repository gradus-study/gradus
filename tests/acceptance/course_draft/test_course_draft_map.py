"""Direct node editing and mastery_revise coexist.

PUT /api/mastery-paths/topics/{path_id}/map keeps working. A stale mastery_revise commit must not silently
erase a learner edit made after its preview: it is either refused, or the edit is still there afterwards.
The rule is A11 in helpers.py: serialisation and a version check are both accepted.

Knowledge points are read by their position in the outline (module order, then point order) and their ids are
re-read right before each call, because the map endpoint may re-issue ids on a rewrite.
"""

from __future__ import annotations

import pytest

from deeptutor.learning.storage import LearningStore
from tests.acceptance.course_draft.helpers import (
    MAP_ROUTE,
    build_outline,
    create_topic,
    mode_kwargs,
    preview_id_of,
    tool_named,
)

pytestmark = pytest.mark.asyncio


def _progress(path_id: str):
    progress = LearningStore().load(path_id)
    assert progress is not None, f"no progress for {path_id!r}"
    return progress


def _points(path_id: str) -> list:
    return [kp for module in _progress(path_id).modules for kp in module.knowledge_points]


def _names(path_id: str) -> list[str]:
    return [kp.name for kp in _points(path_id)]


def _map_body(path_id: str, renames: dict[str, str]) -> dict:
    modules = []
    for module in _progress(path_id).modules:
        points = [
            {
                "id": kp.id,
                "name": renames.get(kp.id, kp.name),
                "type": getattr(kp.type, "value", kp.type),
            }
            for kp in module.knowledge_points
        ]
        modules.append(
            {"id": module.id, "name": module.name, "objective": module.objective or "", "knowledge_points": points}
        )
    return {"modules": modules}


async def _put_rename_first(cc_env, path_id: str, new_name: str):
    """PUT /map with the first knowledge point renamed; everything else as it stands."""
    first = _points(path_id)[0]
    return await cc_env.api.put(MAP_ROUTE.format(path_id=path_id), json=_map_body(path_id, {first.id: new_name}))


async def _revise_preview(path_id: str, kp_index: int, name: str):
    progress = _progress(path_id)
    module = progress.modules[0]
    kp = _points(path_id)[kp_index]
    return await tool_named("mastery_revise").execute(
        **mode_kwargs(
            path_id,
            mode="outline",
            action="preview",
            modules=[
                {
                    "module_id": module.id,
                    "rewrite": [{"knowledge_point_id": kp.id, "name": name, "type": "concept", "kind": "concept", "weight": "normal"}],
                }
            ],
        )
    )


async def _commit(path_id: str, preview: object):
    return await tool_named("mastery_revise").execute(
        **mode_kwargs(path_id, mode="outline", action="commit", preview_id=preview_id_of(preview))
    )


async def _ready_path(cc_env) -> str:
    created = await create_topic(cc_env, name="线性代数")
    path_id = created["path_id"]
    built = await build_outline(path_id, mode="replace")
    assert built.success is True, built.content
    assert len(_points(path_id)) >= 2, "fixture outline needs two knowledge points"
    return path_id


async def test_direct_map_edit_still_works(cc_env):
    """PUT /topics/{id}/map persists a node rename."""
    path_id = await _ready_path(cc_env)
    response = await _put_rename_first(cc_env, path_id, "Edited A")
    assert response.status_code == 200, response.text
    assert _names(path_id)[0] == "Edited A", _names(path_id)


async def test_edit_then_revise_keeps_both(cc_env):
    """Without concurrency: a learner edit followed by a fresh revise leaves both changes in the map."""
    path_id = await _ready_path(cc_env)
    assert (await _put_rename_first(cc_env, path_id, "Edited A")).status_code == 200
    preview = await _revise_preview(path_id, 1, "Revised B")
    assert preview.success is True, preview.content
    commit = await _commit(path_id, preview)
    assert commit.success is True, commit.content
    names = _names(path_id)
    assert names[0] == "Edited A" and names[1] == "Revised B", names


async def test_stale_revise_commit_does_not_lose_the_edit(cc_env):
    """Preview, then a learner edit, then commit. The edit must survive or the commit is refused."""
    path_id = await _ready_path(cc_env)
    preview = await _revise_preview(path_id, 1, "Revised B")
    assert preview.success is True, preview.content
    assert preview_id_of(preview) is not None, "preview returned no preview_id"
    assert (await _put_rename_first(cc_env, path_id, "Edited A")).status_code == 200
    commit = await _commit(path_id, preview)
    names = _names(path_id)
    if commit.success:
        assert names[0] == "Edited A", f"stale commit erased the learner edit: {names}"
    else:
        assert names[0] == "Edited A", f"refused commit must not undo the learner edit: {names}"


async def test_map_edit_after_revise_still_succeeds(cc_env):
    """After a revise commit the direct edit route still answers 200 and keeps the revised name."""
    path_id = await _ready_path(cc_env)
    preview = await _revise_preview(path_id, 1, "Revised B")
    assert preview.success is True, preview.content
    commit = await _commit(path_id, preview)
    assert commit.success is True, commit.content
    response = await _put_rename_first(cc_env, path_id, "Edited A")
    assert response.status_code == 200, response.text
    names = _names(path_id)
    assert names[0] == "Edited A" and names[1] == "Revised B", names
