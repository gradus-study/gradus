"""Candidate material matcher.

Observed through the draft-card REST response and the outline-mode mastery_status tool. Assumptions A1, A2,
A4, A12 (see helpers.py). The matcher is deterministic and offline (the harness refuses external sockets).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from deeptutor.capabilities.mastery.mode import TOOL_MODES
from tests.acceptance.course_draft.helpers import (
    GROUPS,
    LIBRARY,
    candidates_of,
    create_topic,
    draft_card,
    mode_kwargs,
    not_implemented,
    tool_named,
)

pytestmark = pytest.mark.asyncio


async def _draft_for_library(cc_env, library: Path) -> dict:
    created = await create_topic(cc_env, name="线性代数")
    return await draft_card(cc_env, created["path_id"])


def _by_kb(candidates: list[dict], kb: str) -> list[dict]:
    return [c for c in candidates if c["kb_name"] == kb]


async def test_all_five_groups_are_produced(cc_env, library):
    """Textbooks, exercises, lectures, standards and uploads each appear as a group."""
    candidates = candidates_of(await _draft_for_library(cc_env, library))
    assert candidates, "no candidates found in the draft card"
    groups = {c["group"] for c in candidates}
    missing = set(GROUPS) - groups
    assert not missing, f"groups missing from the draft: {sorted(missing)}"


async def test_two_or_three_textbooks_from_different_libraries(cc_env, library):
    """2-3 textbooks recommended, drawn from different libraries when available."""
    cc_env.jev.mode = "unconfigured"  # Rule fallback path
    candidates = candidates_of(await _draft_for_library(cc_env, library))
    textbooks = [c for c in candidates if c["group"] == "textbook" and c["recommended"]]
    assert 2 <= len(textbooks) <= 3, f"recommended textbooks: {len(textbooks)} (want 2 to 3)"
    assert len({c["kb_name"] for c in textbooks}) >= 2, "recommended textbooks all come from one library"


async def test_shared_recommended_items_are_checked_by_default(cc_env, library):
    """Recommended shared-library items default to checked."""
    cc_env.jev.mode = "unconfigured"  # Rule fallback path
    candidates = candidates_of(await _draft_for_library(cc_env, library))
    shared = [c for c in candidates if c["group"] != "upload" and c["recommended"]]
    assert shared, "no recommended shared-library candidates"
    unchecked = [c["id"] for c in shared if not c["checked"]]
    assert not unchecked, f"recommended shared items not checked by default: {unchecked}"


async def test_uploads_are_recommended_but_unchecked(cc_env, library):
    """Learner uploads are recommended but unchecked by default."""
    candidates = candidates_of(await _draft_for_library(cc_env, library))
    uploads = [c for c in candidates if c["group"] == "upload"]
    assert uploads, "the upload library produced no upload candidates"
    for candidate in uploads:
        assert candidate["recommended"] is True, candidate
        assert candidate["checked"] is False, candidate
    assert all(c["kb_name"] == "my_upload" for c in uploads), "upload group contains a shared library item"


async def test_grouping_follows_kb_purpose_and_doc_kind(cc_env, library):
    """KB purpose / book kind decide the group (A2 in helpers.py)."""
    candidates = candidates_of(await _draft_for_library(cc_env, library))
    expected = {
        "tb_a": "textbook",
        "tb_b": "textbook",
        "tb_c": "textbook",
        "ex_bank": "exercise",
        "std_manual": "standard",
        "lec_curr": "lecture",
        "my_upload": "upload",
    }
    for kb, group in expected.items():
        found = {c["group"] for c in _by_kb(candidates, kb)}
        assert found == {group}, f"{kb}: groups {sorted(found)} (want {group!r})"


async def test_matcher_is_deterministic(cc_env, library):
    """deterministic. Two draft reads of the same state are identical, in the same order."""
    created = await create_topic(cc_env, name="线性代数")
    first = await draft_card(cc_env, created["path_id"])
    second = await draft_card(cc_env, created["path_id"])
    assert json.dumps(first, sort_keys=True, ensure_ascii=False) == json.dumps(
        second, sort_keys=True, ensure_ascii=False
    )


async def test_candidates_stay_inside_registered_libraries(cc_env, library):
    """Candidates come only from registered libraries the learner can access."""
    candidates = candidates_of(await _draft_for_library(cc_env, library))
    registered = set(LIBRARY)
    stray = {c["kb_name"] for c in candidates} - registered
    assert not stray, f"candidates from unregistered directories: {sorted(stray)}"


async def test_outline_status_block_includes_candidates(cc_env, library):
    """``mastery_status`` in outline mode carries the candidate list."""
    created = await create_topic(cc_env, name="线性代数")
    path_id = created["path_id"]
    candidates = candidates_of(await draft_card(cc_env, path_id))
    assert candidates, "no candidates to check"
    status = tool_named("mastery_status")
    result = await status.execute(**mode_kwargs(path_id, mode="outline"))
    text = result.content or ""
    missing = [c["id"] for c in candidates if c["id"] not in text]
    assert not missing, f"outline mastery_status omits candidates {missing}"


async def test_study_status_block_has_no_candidates(cc_env, library):
    """The candidate block belongs to the outline mode. Study mode does not carry it."""
    created = await create_topic(cc_env, name="线性代数")
    path_id = created["path_id"]
    candidates = candidates_of(await draft_card(cc_env, path_id))
    assert candidates, "no candidates to check"
    status = tool_named("mastery_status")
    result = await status.execute(**mode_kwargs(path_id, mode="study"))
    text = result.content or ""
    leaked = [c["id"] for c in candidates if c["id"] in text]
    assert not leaked, f"study mastery_status carries candidates {leaked}"


def test_matcher_is_not_an_agent_tool(library):
    """The matcher is a deterministic step, never a tool the agent can call."""
    manifest = Path(__file__).resolve().parents[3] / "deeptutor" / "modules" / "manifests" / "mastery.json"
    entry = json.loads(manifest.read_text(encoding="utf-8"))["capabilities"]["mastery_path"]["manifest"]
    names = list(entry.get("tools_used", []))
    banned = [n for n in names if any(word in n for word in ("match", "candidate", "material"))]
    assert not banned, f"matcher exposed as agent tools: {banned}"
    assert "match" not in " ".join(TOOL_MODES), "a matcher tool is registered in TOOL_MODES"
    if "mastery_sources" not in names:
        not_implemented("mastery_sources listed in the mastery manifest tools_used")
