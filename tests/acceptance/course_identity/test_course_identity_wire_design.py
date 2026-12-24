"""Wire payload and event shapes.

Interface assumptions beyond harness.py A1-A12:
  W1  Case 17 (a) maps a hand-built context through build_turn_request (pure). The executor's metadata["course"]
      block (schema deeptutor.course.v1) is passed through the adapter into
      metadata.deeptutor.course, with exactly its 14 keys. The adapter adds deeptutor.course_id,
      deeptutor.workspace_id and deeptutor.superseded_turn_id. The course block stays at or below 4 KB with the
      maxima (8 aliases, 16 books).
  W2  Case 17 (b) an unbound conversation: course.status "none" or "pending" with blank strings and empty lists,
      deeptutor.course_id "", mastery_path_id "".
  W3  Case 17 (c) on a live bound turn the published events are fixed: a progress event with
      source "tm_course", stage "course_binding", empty content, and metadata.tm_course_proposal (schema
      deeptutor.course_proposal.v1). A session_meta event carries metadata.tm_course (schema
      deeptutor.session_course.v1).
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.acceptance.course_identity.harness import CourseEnv, build_tm_request, first_index, is_content, proposals_of

pytestmark = pytest.mark.asyncio


COURSE_KEYS = {
    "schema",
    "status",
    "course_id",
    "canonical_name",
    "discipline",
    "discipline_sub",
    "aliases",
    "path_id",
    "path_status",
    "kind",
    "books",
    "binding_id",
    "binding_source",
    "confirmed",
}


def _context(course: dict, *, superseded: str = "", mastery_path_id: str = ""):
    from deeptutor.core.context import TurnRuntimeContext, UnifiedContext

    return UnifiedContext(
        session_id="sess-wire",
        user_message="线性代数的特征值",
        conversation_history=[{"role": "user", "content": "之前的问题"}],
        active_capability="tm_mastery",
        knowledge_bases=["kb-a"],
        config_overrides={},
        language="zh",
        runtime=TurnRuntimeContext(turn_id="turn-wire"),
        metadata={
            "turn_id": "turn-wire",
            "workspace_mode": "mastery_path",
            "mastery_mode": True,
            "mastery_path_id": mastery_path_id,
            "mastery_session_mode": "study",
            "course": course,
            "superseded_turn_id": superseded,
        },
    )


def _bound_block(**overrides) -> dict:
    block = {
        "schema": "deeptutor.course.v1",
        "status": "bound",
        "course_id": "crs_linalg",
        "canonical_name": "线性代数",
        "discipline": "math",
        "discipline_sub": "",
        "aliases": ["线代"],
        "path_id": "path-linalg",
        "path_status": "draft",
        "kind": "multi_book",
        "books": ["book-1"],
        "binding_id": "bind-1",
        "binding_source": "jev_auto",
        "confirmed": False,
    }
    block.update(overrides)
    return block


def test_bound_course_block_is_passed_through_the_adapter():
    context = _context(_bound_block(), mastery_path_id="path-linalg")
    payload = build_tm_request(context)
    deep = payload["metadata"]["deeptutor"]

    assert set(deep["course"]) == COURSE_KEYS, sorted(set(deep["course"]) ^ COURSE_KEYS)
    assert deep["course"] == _bound_block(), "the course block must reach the wire unchanged"
    assert deep["course_id"] == "crs_linalg"
    assert "workspace_id" in deep
    assert deep["superseded_turn_id"] == ""
    assert deep["mastery_path_id"] == "path-linalg"


def test_superseded_turn_id_is_on_the_wire():
    payload = build_tm_request(_context(_bound_block(), superseded="turn-old", mastery_path_id="path-linalg"))
    assert payload["metadata"]["deeptutor"]["superseded_turn_id"] == "turn-old"


def test_course_block_respects_size_and_count_limits():
    aliases = [f"别名{i:02d}" * 4 for i in range(8)]
    books = [f"book-{i:02d}-" + "x" * 40 for i in range(16)]
    block = _bound_block(aliases=aliases, books=books)
    payload = build_tm_request(_context(block, mastery_path_id="path-linalg"))
    course = payload["metadata"]["deeptutor"]["course"]
    assert len(course["aliases"]) <= 8
    assert len(course["books"]) <= 16
    assert len(json.dumps(course, ensure_ascii=False).encode("utf-8")) <= 4096


@pytest.mark.parametrize("status", ["pending", "none", "declined"])
def test_unbound_conversation_sends_blank_course(status: str):
    block = {
        "schema": "deeptutor.course.v1",
        "status": status,
        "course_id": "",
        "canonical_name": "",
        "discipline": "",
        "discipline_sub": "",
        "aliases": [],
        "path_id": "",
        "path_status": "",
        "kind": "",
        "books": [],
        "binding_id": "",
        "binding_source": "",
        "confirmed": False,
    }
    payload = build_tm_request(_context(block))
    deep = payload["metadata"]["deeptutor"]
    assert deep["course"]["status"] == status
    assert deep["course_id"] == ""
    assert deep["mastery_path_id"] == ""
    assert deep["course"]["path_id"] == ""
    assert "mastery_snapshot" not in deep


async def test_live_bound_turn_publishes_the_sheet_11_events(course_env: CourseEnv):
    env = course_env
    await env.create_course("线性代数", "math")
    env.jev.probs = {"线性代数": 0.95}
    turn = await env.turns.send(None, "线性代数的特征值")

    proposal_events = [e for e in turn.events if "tm_course_proposal" in (getattr(e, "metadata", None) or {})]
    assert proposal_events, "an attach notice must be published on a bound first turn"
    event = proposal_events[0]
    assert getattr(event.type, "value", event.type) == "progress"
    assert event.source == "tm_course"
    assert event.stage == "course_binding"
    assert event.content == ""
    body = event.metadata["tm_course_proposal"]
    assert body["schema"] == "deeptutor.course_proposal.v1"
    for key in ("proposal_id", "session_id", "turn_id", "binding_id", "kind", "status", "current",
                "candidates", "suggested_name", "suggested_discipline", "legacy_path_id", "fallback"):
        assert key in body, key
    assert body["kind"] == "attach_notice" and body["status"] == "open"
    assert body["turn_id"] == turn.turn_id
    assert proposals_of(turn.events)[0] == body

    meta_events = [e for e in turn.events if "tm_course" in (getattr(e, "metadata", None) or {})]
    assert meta_events, "SESSION_META must carry tm_course when the binding changes"
    meta = meta_events[0]
    assert getattr(meta.type, "value", meta.type) == "session_meta"
    tm_course = meta.metadata["tm_course"]
    assert tm_course["schema"] == "deeptutor.session_course.v1"
    assert tm_course["status"] == "bound"
    for key in ("course_id", "canonical_name", "discipline", "binding_id", "confirmed"):
        assert key in tm_course, key

    assert first_index(turn.events, is_content) > first_index(turn.events, lambda e: e is event)
