"""The mastery_sources tool.

Outline-only, preview then commit, adds and removes topic sources. The mode table is the one mode.py
keeps for mastery_build and mastery_revise.
"""

from __future__ import annotations

import pytest

from deeptutor.learning.session_mode import OUTLINE, REVIEW, STUDY, TOOL_MODES, SessionMode
from tests.acceptance.course_draft.helpers import (
    candidate_source,
    candidates_of,
    create_topic,
    draft_card,
    mode_kwargs,
    preview_id_of,
    sources_of,
    tool_named,
)

pytestmark = pytest.mark.asyncio


async def _textbook_source(cc_env, path_id: str) -> dict:
    candidates = candidates_of(await draft_card(cc_env, path_id))
    book = next((c for c in candidates if c["kb_name"] == "tb_b"), None)
    assert book is not None, "fixture textbook tb_b missing from the draft"
    return candidate_source(book)


def _keys(sources: list[dict]) -> set[tuple]:
    return {(s.get("kind"), s.get("source_id")) for s in sources}


async def test_tool_is_defined_with_the_revise_style_parameters(cc_env, library):
    """mastery_sources exists and takes action, preview_id, add and remove."""
    tool = tool_named("mastery_sources")
    names = {p.name for p in tool.get_definition().parameters}
    missing = {"action", "preview_id", "add", "remove"} - names
    assert not missing, f"mastery_sources lacks parameters {sorted(missing)}"


async def test_study_mode_refuses_the_tool(cc_env, library):
    """mastery_sources is refused in study mode, and sources do not change."""
    created = await create_topic(cc_env, name="线性代数")
    path_id = created["path_id"]
    source = await _textbook_source(cc_env, path_id)
    before = _keys(await sources_of(cc_env, path_id))
    result = await tool_named("mastery_sources").execute(
        **mode_kwargs(path_id, mode="study", action="preview", add=[source])
    )
    assert result.success is False, "study mode accepted mastery_sources"
    assert _keys(await sources_of(cc_env, path_id)) == before


async def test_review_mode_refuses_the_tool(cc_env, library):
    """mastery_sources is refused in review mode as well."""
    created = await create_topic(cc_env, name="线性代数")
    path_id = created["path_id"]
    source = await _textbook_source(cc_env, path_id)
    before = _keys(await sources_of(cc_env, path_id))
    result = await tool_named("mastery_sources").execute(
        **mode_kwargs(path_id, mode="review", action="preview", add=[source])
    )
    assert result.success is False, "review mode accepted mastery_sources"
    assert _keys(await sources_of(cc_env, path_id)) == before


async def test_preview_does_not_change_sources(cc_env, library):
    """A preview returns a preview_id and leaves the topic sources as they were."""
    created = await create_topic(cc_env, name="线性代数")
    path_id = created["path_id"]
    source = await _textbook_source(cc_env, path_id)
    before = _keys(await sources_of(cc_env, path_id))
    result = await tool_named("mastery_sources").execute(
        **mode_kwargs(path_id, mode="outline", action="preview", add=[source])
    )
    assert result.success is True, result.content
    assert preview_id_of(result), "preview returned no preview_id"
    assert _keys(await sources_of(cc_env, path_id)) == before, "an uncommitted preview changed the sources"


async def test_commit_adds_the_previewed_source(cc_env, library):
    """Commit with the preview_id applies the add."""
    created = await create_topic(cc_env, name="线性代数")
    path_id = created["path_id"]
    source = await _textbook_source(cc_env, path_id)
    tool = tool_named("mastery_sources")
    preview = await tool.execute(**mode_kwargs(path_id, mode="outline", action="preview", add=[source]))
    preview_id = preview_id_of(preview)
    assert preview_id, "preview returned no preview_id"
    committed = await tool.execute(**mode_kwargs(path_id, mode="outline", action="commit", preview_id=preview_id))
    assert committed.success is True, committed.content
    assert (source["kind"], source["source_id"]) in _keys(await sources_of(cc_env, path_id))


async def test_commit_removes_a_source(cc_env, library):
    """The learner can drop a source; commit with remove takes it out of the topic."""
    created = await create_topic(cc_env, name="线性代数")
    path_id = created["path_id"]
    source = await _textbook_source(cc_env, path_id)
    tool = tool_named("mastery_sources")
    added = await tool.execute(**mode_kwargs(path_id, mode="outline", action="preview", add=[source]))
    assert (await tool.execute(**mode_kwargs(path_id, mode="outline", action="commit", preview_id=preview_id_of(added)))).success
    entry = next(s for s in await sources_of(cc_env, path_id) if s.get("source_id") == source["source_id"])
    removal = await tool.execute(**mode_kwargs(path_id, mode="outline", action="preview", remove=[entry["id"]]))
    assert removal.success is True, removal.content
    gone = await tool.execute(
        **mode_kwargs(path_id, mode="outline", action="commit", preview_id=preview_id_of(removal))
    )
    assert gone.success is True, gone.content
    assert (source["kind"], source["source_id"]) not in _keys(await sources_of(cc_env, path_id))


async def test_unknown_preview_id_is_refused(cc_env, library):
    """A commit with a preview_id that was never issued changes nothing."""
    created = await create_topic(cc_env, name="线性代数")
    path_id = created["path_id"]
    before = _keys(await sources_of(cc_env, path_id))
    result = await tool_named("mastery_sources").execute(
        **mode_kwargs(path_id, mode="outline", action="commit", preview_id=999999)
    )
    assert result.success is False, "commit of an unknown preview succeeded"
    assert _keys(await sources_of(cc_env, path_id)) == before


def test_mode_table_limits_the_tool_to_outline(library):
    """The mode table lists mastery_sources with the same outline gate as mastery_build."""
    assert TOOL_MODES.get("mastery_sources") == frozenset({OUTLINE}), TOOL_MODES.get("mastery_sources")
    assert SessionMode.tool_is_allowed("mastery_sources", OUTLINE) is True
    assert SessionMode.tool_is_allowed("mastery_sources", STUDY) is False
    assert SessionMode.tool_is_allowed("mastery_sources", REVIEW) is False
