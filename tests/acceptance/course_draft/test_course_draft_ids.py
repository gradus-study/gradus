"""PUT /map keeps node ids.

Learning progress and objective relations refer to module and knowledge point ids. A map edit that keeps a node
must keep its id. Renamed, moved and untouched nodes keep their id, a deleted node's id is gone, and a new
node gets a new id.

The fixture outline has two modules of two knowledge points each. The map edit renames the first point,
swaps the two modules, deletes the last point of module 2 and appends one new point. Ids are read from
GET /topics/{path_id} (map.modules[].id and map.modules[].knowledge_points[].id) and sent back in PUT /map.
"""

from __future__ import annotations

import pytest

from tests.acceptance.course_draft.helpers import (
    MAP_ROUTE,
    create_topic,
    mode_kwargs,
    tool_named,
    topic,
)

pytestmark = pytest.mark.asyncio

RULING = "node ids"

TWO_MODULES = [
    {
        "name": "Module 1",
        "knowledge_points": [
            {"name": "Point 1A", "type": "memory", "kind": "concept", "weight": "normal", "learning_objective": "Explain this idea in your own words."},
            {"name": "Point 1B", "type": "concept", "kind": "concept", "weight": "normal", "learning_objective": "Explain this idea in your own words."},
        ],
    },
    {
        "name": "Module 2",
        "knowledge_points": [
            {"name": "Point 2A", "type": "memory", "kind": "concept", "weight": "normal", "learning_objective": "Explain this idea in your own words."},
            {"name": "Point 2B", "type": "concept", "kind": "concept", "weight": "normal", "learning_objective": "Explain this idea in your own words."},
        ],
    },
]


def _point_out(kp: dict, name: str | None = None) -> dict:
    """A knowledge point as sent back in PUT /map: its id as GET returned it, plus name and type."""
    return {"id": kp["id"], "name": name or kp["name"], "type": kp["type"]}


async def test_put_map_preserves_node_ids(cc_env):
    """PUT /topics/{id}/map keeps the ids of kept modules and knowledge points."""
    created = await create_topic(cc_env, name="线性代数")
    path_id = created["path_id"]
    built = await tool_named("mastery_build").execute(
        **mode_kwargs(path_id, modules=TWO_MODULES, mode="replace")
    )
    assert built.success is True, f"{RULING}: fixture outline did not build: {built.content}"

    before = (await topic(cc_env, path_id))["map"]["modules"]
    assert len(before) == 2, f"{RULING}: fixture needs two modules, got {len(before)}"
    m1, m2 = before
    assert len(m1["knowledge_points"]) == 2 and len(m2["knowledge_points"]) == 2, (
        f"{RULING}: fixture needs two knowledge points per module"
    )

    old_module_ids = {m1["id"], m2["id"]}
    old_point_ids = {kp["id"] for m in before for kp in m["knowledge_points"]}
    renamed_id = m1["knowledge_points"][0]["id"]
    deleted_id = m2["knowledge_points"][-1]["id"]
    kept_point_ids = old_point_ids - {deleted_id}

    # Module 2 first (moved), its last point deleted. Module 1 second (moved), first point renamed,
    # and one new point (no id) appended.
    m1_points = [
        _point_out(kp, "Edited A" if kp["id"] == renamed_id else None) for kp in m1["knowledge_points"]
    ]
    m1_points.append({"name": "Added point", "type": "concept", "kind": "concept", "weight": "normal", "learning_objective": "Explain this idea in your own words."})
    body = {
        "modules": [
            {
                "id": m2["id"],
                "name": m2["name"],
                "objective": m2.get("objective", ""),
                "knowledge_points": [_point_out(kp) for kp in m2["knowledge_points"][:-1]],
            },
            {
                "id": m1["id"],
                "name": m1["name"],
                "objective": m1.get("objective", ""),
                "knowledge_points": m1_points,
            },
        ]
    }

    response = await cc_env.api.put(MAP_ROUTE.format(path_id=path_id), json=body)
    assert response.status_code == 200, f"{RULING}: PUT /map returned {response.status_code}: {response.text}"

    after = (await topic(cc_env, path_id))["map"]["modules"]
    new_module_ids = {m["id"] for m in after}
    new_point_list = [kp for m in after for kp in m["knowledge_points"]]
    new_point_ids = {kp["id"] for kp in new_point_list}

    lost_modules = old_module_ids - new_module_ids
    assert not lost_modules, f"{RULING}: kept module ids changed or lost: {sorted(lost_modules)}"

    lost_points = kept_point_ids - new_point_ids
    assert not lost_points, f"{RULING}: kept knowledge point ids changed or lost: {sorted(lost_points)}"

    renamed = [kp for kp in new_point_list if kp["id"] == renamed_id]
    assert renamed and renamed[0]["name"] == "Edited A", (
        f"{RULING}: renamed point {renamed_id} not found with its new name: {renamed}"
    )

    assert deleted_id not in new_point_ids, (
        f"{RULING}: deleted knowledge point id is still present: {deleted_id}"
    )

    added = [kp["id"] for kp in new_point_list if kp["id"] not in old_point_ids]
    assert len(added) == 1, f"{RULING}: expected exactly one new knowledge point id, got {added}"
