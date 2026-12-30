# MIT-licensed project file (not derived from DeepTutor sources).
"""Edits of the outline: versions, notices in the conversation, restoring, abandoning."""

from __future__ import annotations

import pytest

from deeptutor.learning.course_draft import (
    CourseDraft,
)
from deeptutor.learning.course_store import CourseStore
from deeptutor.learning.models import LearnerMasteryOverride
from deeptutor.learning.storage import LearningStore
from tests.api.course_draft.conftest import (
    CourseEnv,
    build,
    create_course,
    map_body,
    status_of,
    two_modules,
)


@pytest.mark.asyncio
async def test_stale_map_edit_is_refused_with_409(env: CourseEnv) -> None:
    path_id = await create_course(env)
    await build(path_id)
    topic = (await env.api.get(f"/api/mastery-paths/topics/{path_id}")).json()
    module = topic["map"]["modules"][0]
    body = {
        "modules": [
            {
                "id": module["id"],
                "name": "Renamed",
                "objective": module["objective"],
                "knowledge_points": [
                    {"id": kp["id"], "name": kp["name"], "type": kp["type"]}
                    for kp in module["knowledge_points"]
                ],
            }
        ],
        "base_revision": topic["path_revision"] - 1,
    }
    stale = await env.api.put(f"/api/mastery-paths/topics/{path_id}/map", json=body)
    assert stale.status_code == 409, stale.text
    body["base_revision"] = topic["path_revision"]
    fresh = await env.api.put(f"/api/mastery-paths/topics/{path_id}/map", json=body)
    assert fresh.status_code == 200, fresh.text


@pytest.mark.asyncio
async def test_map_edit_keeps_thresholds(env: CourseEnv) -> None:
    path_id = await create_course(env)
    await build(path_id)

    def tune(tx):
        tx.progress.modules[0].pass_threshold = 0.9
        tx.touch()

    LearningStore().mutate(path_id, tune)
    topic = (await env.api.get(f"/api/mastery-paths/topics/{path_id}")).json()
    module = topic["map"]["modules"][0]
    body = {
        "modules": [
            {
                "id": module["id"],
                "name": "Renamed",
                "objective": module["objective"],
                "knowledge_points": [
                    {"id": kp["id"], "name": kp["name"] + "!", "type": kp["type"]}
                    for kp in module["knowledge_points"]
                ],
            }
        ]
    }
    assert (
        await env.api.put(f"/api/mastery-paths/topics/{path_id}/map", json=body)
    ).status_code == 200
    progress = LearningStore().load(path_id)
    assert progress.modules[0].pass_threshold == 0.9


@pytest.mark.asyncio
async def test_a_learner_save_records_a_version_and_a_conversation_notice(
    env: CourseEnv, chat_store
) -> None:
    path_id = await create_course(env)
    await build(path_id, modules=two_modules())
    session = await chat_store.create_session()
    topic = (await env.api.get(f"/api/mastery-paths/topics/{path_id}")).json()
    first = topic["map"]["modules"][0]

    body = map_body(topic, rename={first["id"]: "M1 改"})
    body["edit_summary"] = "你修改了草案：第 1 节标题"
    body["session_id"] = session["id"]
    response = await env.api.put(f"/api/mastery-paths/topics/{path_id}/map", json=body)
    assert response.status_code == 200, response.text

    draft = CourseDraft.build_draft(LearningStore(), path_id)
    latest = draft["versions"][-1]
    assert latest["author"] == "user"
    assert latest["summary"] == "你修改了草案：第 1 节标题"
    assert draft["user_modified"] is True
    assert draft["outline"][0]["name"] == "M1 改"

    notices = [
        message
        for message in await chat_store.get_messages(session["id"])
        if message["metadata"].get("notice") == "draft_edit_summary"
    ]
    assert len(notices) == 1
    assert notices[0]["content"] == "你修改了草案：第 1 节标题"
    assert notices[0]["metadata"]["version"] == latest["version"]
    assert notices[0]["metadata"]["path_id"] == path_id


@pytest.mark.asyncio
async def test_restore_appends_a_new_version_and_restores_outline_and_sources(
    env: CourseEnv, chat_store
) -> None:
    path_id = await create_course(env)
    await build(path_id, modules=two_modules())
    v1 = CourseDraft.build_draft(LearningStore(), path_id)
    assert len(v1["versions"]) == 1
    topic = (await env.api.get(f"/api/mastery-paths/topics/{path_id}")).json()
    v1_outline = [module["name"] for module in v1["outline"]]

    # Drop one attached material after v1: the restore must bring it back.
    source = next(item for item in topic["sources"] if item["kind"] != "goal")
    removed = await env.api.delete(
        f"/api/mastery-paths/topics/{path_id}/draft/sources/{source['id']}"
    )
    assert removed.status_code == 200, removed.text

    session = await chat_store.create_session()
    body = map_body(topic, keep=1)
    # Removing the material bumped the path revision; the save must carry the new one.
    body["base_revision"] = removed.json()["path_revision"]
    body["edit_summary"] = "你修改了草案：删除第 2 节"
    body["session_id"] = session["id"]
    edited = await env.api.put(f"/api/mastery-paths/topics/{path_id}/map", json=body)
    assert edited.status_code == 200, edited.text
    assert len(CourseDraft.build_draft(LearningStore(), path_id)["outline"]) == 1

    restored = await env.api.post(
        f"/api/mastery-paths/topics/{path_id}/draft/versions/1/restore",
        json={"session_id": session["id"]},
    )
    assert restored.status_code == 200, restored.text
    payload = restored.json()
    assert [module["name"] for module in payload["outline"]] == v1_outline
    assert len(payload["outline"]) == 2
    assert payload["versions"][-1]["author"] == "user"
    assert payload["versions"][-1]["summary"] == "Restored from v1"
    assert payload["versions"][-1]["version"] == len(payload["versions"])
    assert source["source_id"] in {item["source_id"] for item in payload["attached"]}


@pytest.mark.asyncio
async def test_course_page_restore_keeps_learner_identity_behavior(env: CourseEnv) -> None:
    path_id = await create_course(env)
    await build(path_id, modules=two_modules())
    before = CourseDraft.build_draft(LearningStore(), path_id)
    point_id = before["outline"][0]["knowledge_points"][0]["id"]
    topic = (await env.api.get(f"/api/mastery-paths/topics/{path_id}")).json()

    edited = await env.api.put(
        f"/api/mastery-paths/topics/{path_id}/map",
        json=map_body(topic, rename={point_id: "Page renamed point"}),
    )
    assert edited.status_code == 200, edited.text

    restored = await env.api.post(f"/api/mastery-paths/topics/{path_id}/draft/versions/1/restore")

    assert restored.status_code == 200, restored.text
    restored_point = restored.json()["outline"][0]["knowledge_points"][0]
    assert restored_point["id"] == point_id
    assert restored_point["name"] == before["outline"][0]["knowledge_points"][0]["name"]


@pytest.mark.asyncio
async def test_course_page_restore_of_deleted_group_keeps_learner_identity_behavior(
    env: CourseEnv,
) -> None:
    path_id = await create_course(env)
    await build(path_id, modules=two_modules())
    before = CourseDraft.build_draft(LearningStore(), path_id)
    deleted_module = before["outline"][1]
    deleted_point = deleted_module["knowledge_points"][0]
    topic = (await env.api.get(f"/api/mastery-paths/topics/{path_id}")).json()
    edited = await env.api.put(
        f"/api/mastery-paths/topics/{path_id}/map", json=map_body(topic, keep=1)
    )
    assert edited.status_code == 200, edited.text

    restored = await env.api.post(f"/api/mastery-paths/topics/{path_id}/draft/versions/1/restore")

    assert restored.status_code == 200, restored.text
    restored_module = restored.json()["outline"][1]
    assert restored_module["name"] == deleted_module["name"]
    assert restored_module["id"] != deleted_module["id"]
    assert restored_module["knowledge_points"][0]["id"] != deleted_point["id"]


@pytest.mark.asyncio
async def test_course_page_restore_still_refuses_a_confirmed_course(env: CourseEnv) -> None:
    path_id = await create_course(env)
    await build(path_id, modules=two_modules())
    course = CourseDraft.build_draft(LearningStore(), path_id)["course"]
    confirmed = await env.api.post(f"/api/courses/{course['course_id']}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    before = CourseDraft.build_draft(LearningStore(), path_id)

    refused = await env.api.post(f"/api/mastery-paths/topics/{path_id}/draft/versions/1/restore")

    assert refused.status_code == 409, refused.text
    assert "confirmed course cannot be restored" in refused.json()["detail"]
    after = CourseDraft.build_draft(LearningStore(), path_id)
    assert after["outline"] == before["outline"]
    assert after["versions"] == before["versions"]


@pytest.mark.asyncio
async def test_course_page_edit_keeps_its_existing_mastered_point_behavior(env: CourseEnv) -> None:
    path_id = await create_course(env)
    await build(path_id, modules=two_modules())
    progress = LearningStore().load(path_id)
    point = progress.modules[0].knowledge_points[0]
    progress.learner_mastery_overrides[point.id] = LearnerMasteryOverride(
        knowledge_point_id=point.id
    )
    LearningStore().save(progress)
    topic = (await env.api.get(f"/api/mastery-paths/topics/{path_id}")).json()

    response = await env.api.put(
        f"/api/mastery-paths/topics/{path_id}/map",
        json=map_body(topic, rename={point.id: "Page changed mastered point"}),
    )

    assert response.status_code == 200, response.text
    updated = LearningStore().load(path_id)
    assert updated.modules[0].knowledge_points[0].name == point.name


@pytest.mark.asyncio
async def test_abandon_removes_the_draft_course_and_keeps_the_conversation(
    env: CourseEnv, chat_store
) -> None:
    path_id = await create_course(env)
    await build(path_id, modules=two_modules())
    session = await chat_store.create_session()
    await chat_store.add_message(session["id"], "user", "我想学线性代数")
    await chat_store.add_message(session["id"], "assistant", "先看看这份大纲。")
    before = await chat_store.get_messages(session["id"])
    assert [message["content"] for message in before] == ["我想学线性代数", "先看看这份大纲。"]

    response = await env.api.post(
        f"/api/mastery-paths/topics/{path_id}/draft/abandon",
        json={"session_id": session["id"]},
    )
    assert response.status_code == 200, response.text
    assert response.json()["abandoned"] is True

    assert (await env.api.get(f"/api/mastery-paths/topics/{path_id}/draft")).status_code == 404
    assert (await env.api.get(f"/api/mastery-paths/topics/{path_id}")).status_code == 404
    assert LearningStore().load(path_id) is None

    messages = await chat_store.get_messages(session["id"])
    assert messages[: len(before)] == before, "the conversation itself stays"
    [notice] = [
        message for message in messages if message["metadata"].get("notice") == "draft_abandoned"
    ]
    assert notice["content"] == ""
    assert notice["metadata"]["path_id"] == path_id


@pytest.mark.asyncio
async def test_a_confirmed_course_cannot_be_abandoned(env: CourseEnv, chat_store) -> None:
    path_id = await create_course(env)
    await build(path_id, modules=two_modules())
    course = CourseDraft.build_draft(LearningStore(), path_id)["course"]
    confirmed = await env.api.post(f"/api/courses/{course['course_id']}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    session = await chat_store.create_session()

    refused = await env.api.post(
        f"/api/mastery-paths/topics/{path_id}/draft/abandon",
        json={"session_id": session["id"]},
    )
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"]["code"] == "invalid_course_input"
    assert CourseDraft.build_draft(LearningStore(), path_id)["course"]["path_status"] == "final"
    assert not [
        message
        for message in await chat_store.get_messages(session["id"])
        if message["metadata"].get("notice") == "draft_abandoned"
    ]


@pytest.mark.asyncio
async def test_the_next_turn_is_told_the_outline_is_the_learner_s_own_edit(
    env: CourseEnv, chat_store
) -> None:
    """The AI's next revision must build on the saved draft, not on its own previous version."""
    path_id = await create_course(env)
    await build(path_id, modules=two_modules())
    topic = (await env.api.get(f"/api/mastery-paths/topics/{path_id}")).json()
    first = topic["map"]["modules"][0]
    session = await chat_store.create_session()

    body = map_body(topic, rename={first["id"]: "M1 改"})
    body["edit_summary"] = "你修改了草案：第 1 节标题"
    body["session_id"] = session["id"]
    saved = await env.api.put(f"/api/mastery-paths/topics/{path_id}/map", json=body)
    assert saved.status_code == 200, saved.text

    status = await status_of(path_id)
    assert status["learner_edit"] == {
        "version": CourseDraft.build_draft(LearningStore(), path_id)["version"],
        "summary": "你修改了草案：第 1 节标题",
    }
    assert "build your next revision on it" in status["learner_edit_note"]


@pytest.mark.asyncio
async def test_the_version_list_omits_snapshots_and_one_version_returns_its_own(
    env: CourseEnv,
) -> None:
    path_id = await create_course(env)
    await build(path_id, modules=two_modules())
    draft = CourseDraft.build_draft(LearningStore(), path_id)
    assert draft["versions"] and all("snapshot" not in v for v in draft["versions"])

    one = await env.api.get(f"/api/mastery-paths/topics/{path_id}/draft/versions/1")
    assert one.status_code == 200, one.text
    payload = one.json()
    assert payload["version"] == 1 and payload["current"] is True
    assert [m["name"] for m in payload["snapshot"]["outline"]] == ["M1", "M2"]

    missing = await env.api.get(f"/api/mastery-paths/topics/{path_id}/draft/versions/9")
    assert missing.status_code == 404


@pytest.mark.asyncio
async def test_an_unchanged_save_records_no_version_and_no_notice(
    env: CourseEnv, chat_store
) -> None:
    path_id = await create_course(env)
    await build(path_id, modules=two_modules())
    session = await chat_store.create_session()
    topic = (await env.api.get(f"/api/mastery-paths/topics/{path_id}")).json()
    before = len(CourseDraft.build_draft(LearningStore(), path_id)["versions"])

    body = map_body(topic)  # identical outline
    body["edit_summary"] = "你修改了草案：第 1 节标题"
    body["session_id"] = session["id"]
    response = await env.api.put(f"/api/mastery-paths/topics/{path_id}/map", json=body)
    assert response.status_code == 200, response.text
    assert len(CourseDraft.build_draft(LearningStore(), path_id)["versions"]) == before
    assert not [
        m
        for m in await chat_store.get_messages(session["id"])
        if m["metadata"].get("notice") == "draft_edit_summary"
    ]


@pytest.mark.asyncio
async def test_the_conversation_notice_is_sanitised_like_the_version_row(
    env: CourseEnv, chat_store
) -> None:
    path_id = await create_course(env)
    await build(path_id, modules=two_modules())
    session = await chat_store.create_session()
    topic = (await env.api.get(f"/api/mastery-paths/topics/{path_id}")).json()
    first = topic["map"]["modules"][0]

    body = map_body(topic, rename={first["id"]: "M1 改"})
    body["edit_summary"] = "第一行\n第二行\u202e尾巴"
    body["session_id"] = session["id"]
    assert (
        await env.api.put(f"/api/mastery-paths/topics/{path_id}/map", json=body)
    ).status_code == 200

    [notice] = [
        m
        for m in await chat_store.get_messages(session["id"])
        if m["metadata"].get("notice") == "draft_edit_summary"
    ]
    assert notice["content"] == "第一行第二行尾巴"
    latest = CourseDraft.build_draft(LearningStore(), path_id)["versions"][-1]
    assert latest["summary"] == "第一行第二行尾巴"


@pytest.mark.asyncio
async def test_restore_is_refused_once_the_course_is_final(env: CourseEnv) -> None:
    path_id = await create_course(env)
    await build(path_id, modules=two_modules())
    course = CourseDraft.build_draft(LearningStore(), path_id)["course"]
    assert (await env.api.post(f"/api/courses/{course['course_id']}/confirm")).status_code == 200

    refused = await env.api.post(
        f"/api/mastery-paths/topics/{path_id}/draft/versions/1/restore", json={}
    )
    assert refused.status_code == 409, refused.text
    assert len(CourseDraft.build_draft(LearningStore(), path_id)["outline"]) == 2


@pytest.mark.asyncio
async def test_restore_brings_back_the_name_and_notes_the_conversation(
    env: CourseEnv, chat_store
) -> None:

    path_id = await create_course(env)
    await build(path_id, modules=two_modules())
    store = LearningStore()
    course = CourseDraft.build_draft(store, path_id)["course"]
    CourseStore(store).update_course(
        course["course_id"], revision=course["revision"], canonical_name="线性代数（改）"
    )
    assert CourseDraft.build_draft(store, path_id)["course"]["canonical_name"] == "线性代数（改）"
    session = await chat_store.create_session()

    restored = await env.api.post(
        f"/api/mastery-paths/topics/{path_id}/draft/versions/1/restore",
        json={"session_id": session["id"]},
    )
    assert restored.status_code == 200, restored.text
    payload = restored.json()
    assert payload["course"]["canonical_name"] == "线性代数"
    assert payload["versions"][-1]["summary"] == "Restored from v1"
    [notice] = [
        m
        for m in await chat_store.get_messages(session["id"])
        if m["metadata"].get("notice") == "draft_restored"
    ]
    assert notice["metadata"]["restored_from"] == 1
    assert notice["metadata"]["version"] == payload["versions"][-1]["version"]
