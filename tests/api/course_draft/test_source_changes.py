# MIT-licensed project file (not derived from DeepTutor sources).
"""Changes of the materials that the tutor previews and commits."""

from __future__ import annotations

import json
import sqlite3

import pytest

from deeptutor.capabilities.mastery.tools import MasteryBuildTool, MasterySourcesTool
from deeptutor.learning.course_draft import (
    METADATA_VALUE_MAX_CHARS,
    SOURCE_ID_MAX_CHARS,
    SOURCE_LABEL_MAX_CHARS,
    CourseDraft,
    DraftError,
    SourceRules,
)
from deeptutor.learning.storage import LearningStore
from tests.api.course_draft.conftest import (
    STUDENT,
    CourseEnv,
    build,
    call_sources,
    candidates_of,
    create_course,
    refusing,
    status_of,
    tool_kwargs,
)


@pytest.mark.asyncio
async def test_removing_a_source_clears_knowledge_point_references(env: CourseEnv) -> None:
    path_id = await create_course(env)
    tool = MasterySourcesTool()
    preview = await tool.execute(
        **tool_kwargs(
            path_id,
            action="preview",
            add=[
                {"kind": "file", "source_id": env.shelf["math_tb"].document_id("la"), "label": "LA"}
            ],
        )
    )
    assert preview.success, preview.content
    pid = json.loads(preview.content)["preview_id"]
    assert (await tool.execute(**tool_kwargs(path_id, action="commit", preview_id=pid))).success
    replay = await tool.execute(**tool_kwargs(path_id, action="commit", preview_id=pid))
    assert replay.success and json.loads(replay.content)["replayed"] is True
    source = next(
        s
        for s in LearningStore().get_topic(path_id).sources
        if s.source_id == env.shelf["math_tb"].document_id("la")
    )
    assert source.metadata.get("kb_name") == "admin:kb:math_tb"
    built = await MasteryBuildTool().execute(
        **tool_kwargs(
            path_id,
            modules=[
                {
                    "name": "M",
                    "objective": "o",
                    "knowledge_points": [
                        {
                            "name": "特征值",
                            "type": "concept",
                            "kind": "concept",
                            "weight": "normal",
                            "learning_objective": "Explain this idea in your own words.",
                            "topic_source_refs": [source.id],
                        }
                    ],
                }
            ],
        )
    )
    assert built.success, built.content
    removal = await tool.execute(**tool_kwargs(path_id, action="preview", remove=[source.id]))
    rid = json.loads(removal.content)["preview_id"]
    assert LearningStore().load(path_id).modules[0].knowledge_points[0].topic_source_ids == [
        source.id
    ]
    assert (await tool.execute(**tool_kwargs(path_id, action="commit", preview_id=rid))).success
    progress = LearningStore().load(path_id)
    assert all(
        source.id not in kp.topic_source_ids for m in progress.modules for kp in m.knowledge_points
    )


@pytest.mark.asyncio
async def test_any_accessible_library_or_document_can_be_added(admin_env: CourseEnv) -> None:
    """Additions are not limited to the matched candidates."""
    path_id = await create_course(admin_env)
    tool = MasterySourcesTool()
    preview = await tool.execute(
        **tool_kwargs(
            path_id, action="preview", add=[{"kind": "knowledge_base", "source_id": "math_tb"}]
        )
    )
    assert preview.success, preview.content
    pid = json.loads(preview.content)["preview_id"]
    assert (await tool.execute(**tool_kwargs(path_id, action="commit", preview_id=pid))).success
    kinds = {(s.kind.value, s.source_id) for s in LearningStore().get_topic(path_id).sources}
    assert ("knowledge_base", "math_tb") in kinds
    assert CourseDraft.build_draft(LearningStore(), path_id)["course"]["books"] == []

    # A document in a registered library without a bib record is still the learner's to add.
    admin_env.shelf["untagged"].add({"extra.pdf": b"%PDF"})
    file_preview = await tool.execute(
        **tool_kwargs(
            path_id,
            action="preview",
            add=[
                {
                    "kind": "file",
                    "source_id": admin_env.shelf["untagged"].document_id("extra.pdf"),
                    "metadata": {"kb_name": "untagged"},
                }
            ],
        )
    )
    assert file_preview.success, file_preview.content

    # An unregistered directory is refused, even with files in it.
    orphan = admin_env.shelf["untagged"].base / "orphan" / "raw"
    orphan.mkdir(parents=True)
    (orphan / "x.pdf").write_bytes(b"%PDF")
    for item in (
        {"kind": "knowledge_base", "source_id": "orphan"},
        {"kind": "file", "source_id": "x.pdf", "metadata": {"kb_name": "orphan"}},
        {"kind": "file", "source_id": "../mine/u1", "metadata": {"kb_name": "untagged"}},
    ):
        refused = await tool.execute(**tool_kwargs(path_id, action="preview", add=[item]))
        assert refused.success is False, item


@pytest.mark.asyncio
async def test_a_document_no_accessible_library_holds_is_refused(env: CourseEnv) -> None:
    path_id = await create_course(env)
    result = await MasterySourcesTool().execute(
        **tool_kwargs(
            path_id,
            action="preview",
            add=[{"kind": "file", "source_id": "elsewhere", "label": "X"}],
        )
    )
    assert result.success is False


@pytest.mark.asyncio
async def test_a_preview_from_another_session_cannot_be_committed(env: CourseEnv) -> None:
    path_id = await create_course(env)
    tool = MasterySourcesTool()
    preview = await tool.execute(
        **tool_kwargs(
            path_id,
            action="preview",
            add=[
                {"kind": "file", "source_id": env.shelf["math_tb"].document_id("la"), "label": "LA"}
            ],
        )
    )
    pid = json.loads(preview.content)["preview_id"]
    other = await tool.execute(
        **{**tool_kwargs(path_id, action="commit", preview_id=pid), "_session_id": "s2"}
    )
    assert other.success is False


@pytest.mark.asyncio
async def test_commit_after_the_learner_changed_the_item_is_refused(env: CourseEnv) -> None:
    path_id = await create_course(env)
    tool = MasterySourcesTool()
    upload = candidates_of(path_id)[env.shelf["mine"].document_id("u1")]
    preview = await tool.execute(
        **tool_kwargs(
            path_id,
            action="preview",
            add=[
                {
                    "kind": "file",
                    "source_id": env.shelf["mine"].document_id("u1"),
                    "metadata": {"kb_name": "user:kb:mine"},
                }
            ],
        )
    )
    assert preview.success, preview.content
    pid = json.loads(preview.content)["preview_id"]
    off = await env.api.put(
        f"/api/mastery-paths/topics/{path_id}/draft/candidates/{upload['id']}",
        json={"checked": False},
    )
    assert off.status_code == 200, off.text
    commit = await tool.execute(**tool_kwargs(path_id, action="commit", preview_id=pid))
    assert commit.success is False and "fresh preview" in commit.content
    assert not any(
        s.source_id == env.shelf["mine"].document_id("u1")
        for s in LearningStore().get_topic(path_id).sources
    )


@pytest.mark.asyncio
async def test_commit_after_the_path_moved_is_refused(env: CourseEnv) -> None:
    path_id = await create_course(env)
    tool = MasterySourcesTool()
    preview = await tool.execute(
        **tool_kwargs(
            path_id,
            action="preview",
            add=[{"kind": "knowledge_base", "source_id": "admin:kb:untagged"}],
        )
    )
    pid = json.loads(preview.content)["preview_id"]
    await build(path_id)
    commit = await tool.execute(**tool_kwargs(path_id, action="commit", preview_id=pid))
    assert commit.success is False


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["candidate", "document", "library"])
async def test_a_preview_cannot_be_committed_once_its_library_is_revoked(
    env: CourseEnv, by: str
) -> None:
    path_id = await create_course(env)
    add = {
        "candidate": {
            "candidate_id": candidates_of(path_id)[env.shelf["phys_tb"].document_id("cm")]["id"]
        },
        "document": {"kind": "file", "source_id": env.shelf["phys_tb"].document_id("cm")},
        "library": {"kind": "knowledge_base", "source_id": "admin:kb:phys_tb"},
    }[by]
    preview, plan = await call_sources(path_id, action="preview", add=[add])
    assert preview.success, preview.content

    env.libraries.revoke(STUDENT, env.shelf["phys_tb"].ref)
    commit, _ = await call_sources(path_id, action="commit", preview_id=plan["preview_id"])

    assert commit.success is False and "no longer accessible" in commit.content
    assert [s.kind.value for s in LearningStore().get_topic(path_id).sources] == ["goal"]


@pytest.mark.asyncio
async def test_metadata_is_whitelisted_and_candidate_wins(admin_env: CourseEnv) -> None:
    path_id = await create_course(admin_env)
    tool = MasterySourcesTool()
    preview = await tool.execute(
        **tool_kwargs(
            path_id,
            action="preview",
            add=[
                {
                    "kind": "file",
                    "source_id": admin_env.shelf["math_tb"].document_id("la"),
                    "metadata": {"kb_name": "math_tb", "path": "../../etc/passwd", "evil": "x"},
                }
            ],
        )
    )
    planned = json.loads(preview.content)["add"][0]["metadata"]
    assert planned["path"] == "la" and "evil" not in planned


@pytest.mark.asyncio
async def test_status_points_at_an_uncommitted_preview(env: CourseEnv) -> None:
    path_id = await create_course(env)
    tool = MasterySourcesTool()
    preview = await tool.execute(
        **tool_kwargs(
            path_id,
            action="preview",
            add=[{"kind": "knowledge_base", "source_id": "admin:kb:untagged"}],
        )
    )
    pid = json.loads(preview.content)["preview_id"]
    pending = (await status_of(path_id))["pending_material_change"]
    assert pending["preview_id"] == pid and "commit" in pending["next_step"]
    assert "pending_material_change" not in await status_of(path_id, session_id="other-session")
    assert (await tool.execute(**tool_kwargs(path_id, action="commit", preview_id=pid))).success
    assert "pending_material_change" not in await status_of(path_id)


@pytest.mark.asyncio
async def test_pre_build_remove_by_candidate_id(env: CourseEnv) -> None:
    path_id = await create_course(env)
    la = candidates_of(path_id)[env.shelf["math_tb"].document_id("la")]
    assert la["checked"] and not la["attached"]
    preview, plan = await call_sources(path_id, action="preview", remove=[la["id"]])
    assert preview.success, preview.content
    assert plan["candidates"] == [
        {"candidate_id": la["id"], "checked": False, "title": la["title"]}
    ]
    assert candidates_of(path_id)[env.shelf["math_tb"].document_id("la")]["checked"], (
        "a preview changes nothing"
    )
    commit, _ = await call_sources(path_id, action="commit", preview_id=plan["preview_id"])
    assert commit.success, commit.content
    assert candidates_of(path_id)[env.shelf["math_tb"].document_id("la")]["checked"] is False, (
        "the card shows the recommendation unticked"
    )
    assert "pending_material_change" not in await status_of(path_id)
    await build(path_id)
    attached = {s.source_id for s in LearningStore().get_topic(path_id).sources}
    assert (
        env.shelf["math_tb"].document_id("la") not in attached
        and env.shelf["math_tb2"].document_id("la2") in attached
    )


@pytest.mark.asyncio
async def test_add_by_candidate_id_attaches_like_the_card(env: CourseEnv) -> None:
    path_id = await create_course(env)
    upload = candidates_of(path_id)[env.shelf["mine"].document_id("u1")]
    _p, plan = await call_sources(path_id, action="preview", add=[{"candidate_id": upload["id"]}])
    commit, _ = await call_sources(path_id, action="commit", preview_id=plan["preview_id"])
    assert commit.success, commit.content
    assert candidates_of(path_id)[env.shelf["mine"].document_id("u1")]["attached"] is True
    unknown, _ = await call_sources(path_id, action="preview", remove=["cand_nope"])
    assert unknown.success is False


@pytest.mark.asyncio
async def test_pending_preview_drops_after_a_newer_learner_choice(env: CourseEnv) -> None:
    path_id = await create_course(env)
    la = candidates_of(path_id)[env.shelf["math_tb"].document_id("la")]
    _p, plan = await call_sources(path_id, action="preview", remove=[la["id"]])
    assert (await status_of(path_id))["pending_material_change"]["preview_id"] == plan["preview_id"]
    toggled = await env.api.put(
        f"/api/mastery-paths/topics/{path_id}/draft/candidates/{la['id']}", json={"checked": True}
    )
    assert toggled.status_code == 200, toggled.text
    assert "pending_material_change" not in await status_of(path_id)


@pytest.mark.asyncio
async def test_build_reports_a_preview_it_made_stale(env: CourseEnv) -> None:
    path_id = await create_course(env)
    _p, plan = await call_sources(
        path_id,
        action="preview",
        add=[{"kind": "knowledge_base", "source_id": "admin:kb:untagged"}],
    )
    built = await build(path_id)
    stale = json.loads(built.content)["stale_material_preview"]
    assert (
        stale["preview_id"] == plan["preview_id"]
        and "preview the same change again" in stale["note"]
    )


@pytest.mark.asyncio
async def test_preview_next_step_is_conditional_on_consent(env: CourseEnv) -> None:
    path_id = await create_course(env)
    preview, plan = await call_sources(
        path_id,
        action="preview",
        add=[{"kind": "knowledge_base", "source_id": "admin:kb:untagged"}],
    )
    assert preview.success
    assert plan["next_step"].startswith("If the learner already agreed to this change, commit")
    assert "commit only after they agree" in plan["next_step"]
    description = MasterySourcesTool().get_definition().description
    assert (
        "in the next tool call" not in description
        and "If the learner already agreed" in description
    )


@pytest.mark.asyncio
async def test_commit_is_atomic_and_rejects_add_plus_remove(env: CourseEnv) -> None:
    path_id = await create_course(env)
    la = candidates_of(path_id)[env.shelf["math_tb"].document_id("la")]
    both, _ = await call_sources(
        path_id, action="preview", add=[{"candidate_id": la["id"]}], remove=[la["id"]]
    )
    assert both.success is False and "both added and removed" in both.content
    _p, plan = await call_sources(path_id, action="preview", remove=[la["id"]])

    # The choice is written before the event.
    refused = pytest.raises(sqlite3.IntegrityError, match="disk is full")
    with refusing("mastery_events"), refused:
        CourseDraft.commit_source_changes(
            LearningStore(), path_id, plan["preview_id"], session_id="s1"
        )
    assert la["id"] not in CourseDraft.load_choices(LearningStore(), path_id), "choice rolled back"


@pytest.mark.asyncio
async def test_mastery_sources_preview_commit_truncates_long_model_title(env: CourseEnv) -> None:

    path_id = await create_course(env)
    la = candidates_of(path_id)[env.shelf["math_tb"].document_id("la")]
    long_title = "Model Generated Book Title " * 15
    assert len(long_title) > SOURCE_LABEL_MAX_CHARS

    preview_result, preview = await call_sources(
        path_id,
        action="preview",
        add=[
            {
                "kind": la["source_kind"],
                "source_id": la["source_id"],
                "label": long_title,
                "metadata": {"kb_name": la["kb_id"]},
            }
        ],
    )
    assert preview_result.success is True, preview_result.content
    assert len(preview["add"][0]["label"]) == SOURCE_LABEL_MAX_CHARS

    commit_result, commit = await call_sources(
        path_id,
        action="commit",
        preview_id=preview["preview_id"],
    )
    assert commit_result.success is True, commit_result.content
    assert commit["added"]

    _, topic, _, _ = CourseDraft.draft_candidates(LearningStore(), path_id)
    attached = [s for s in topic.sources if s.source_id == la["source_id"]]
    assert len(attached) == 1
    assert len(attached[0].label) == SOURCE_LABEL_MAX_CHARS


def test_normalize_add_rejects_overlong_identity_and_truncates_display_text() -> None:

    with pytest.raises(DraftError) as key_exc:
        SourceRules.normalize_add({"kind": "file", "source_id": "a" * (SOURCE_ID_MAX_CHARS + 1)})
    assert key_exc.value.status_code == 422

    truncated = SourceRules.normalize_add(
        {
            "kind": "file",
            "source_id": "qm.pdf",
            "label": "t" * (SOURCE_LABEL_MAX_CHARS + 50),
        }
    )
    assert truncated["label"] == "t" * SOURCE_LABEL_MAX_CHARS

    fallback_source_id = "s" * (SOURCE_LABEL_MAX_CHARS + 50)
    fallback = SourceRules.normalize_add(
        {
            "kind": "file",
            "source_id": fallback_source_id,
            "label": "",
        }
    )
    assert fallback["source_id"] == fallback_source_id
    assert fallback["label"] == fallback_source_id[:SOURCE_LABEL_MAX_CHARS]

    with pytest.raises(DraftError) as meta_exc:
        SourceRules.normalize_add(
            {
                "kind": "file",
                "source_id": "qm.pdf",
                "metadata": {"path": "p" * (METADATA_VALUE_MAX_CHARS + 1)},
            }
        )
    assert meta_exc.value.status_code == 422


def test_candidate_topic_source_caps_long_title_and_avoids_422_on_long_source_id() -> None:

    long_id = "x" * (SOURCE_LABEL_MAX_CHARS + 50)
    untitled_payload = CourseDraft.candidate_topic_source(
        {
            "id": "cand_long_id",
            "source_kind": "file",
            "source_id": long_id,
            "kb_ref": "admin:kb:phys_tb",
            "title": "",
        }
    )
    normalized_untitled = SourceRules.normalize_add(untitled_payload)
    assert normalized_untitled["source_id"] == long_id
    assert normalized_untitled["label"] == long_id[:SOURCE_LABEL_MAX_CHARS]

    long_title_payload = CourseDraft.candidate_topic_source(
        {
            "id": "cand_long_title",
            "source_kind": "file",
            "source_id": "book.pdf",
            "kb_ref": "admin:kb:phys_tb",
            "title": "T" * (SOURCE_LABEL_MAX_CHARS + 40),
        }
    )
    normalized_titled = SourceRules.normalize_add(long_title_payload)
    assert len(normalized_titled["label"]) == SOURCE_LABEL_MAX_CHARS
