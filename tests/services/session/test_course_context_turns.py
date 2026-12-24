"""Course context, first-turn matching and voiding on live turns.

Synthetic courses and messages only; the offline turn runtime comes from the course identity harness.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sqlite3
from typing import Any

import pytest

from deeptutor.learning.turn_operations import AcademicTurnService
from deeptutor.services.session.turn_change_lifecycle import compose_turn_changes
from tests.acceptance.course_identity.harness import CourseEnv, build_env, proposals_of
from tests.services.session.test_tm_learning_turns import _open_card

pytestmark = pytest.mark.asyncio


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> CourseEnv:
    return build_env(monkeypatch, tmp_path)


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """Count the two academic course operations a send makes."""
    seen = {"match_course": 0, "course_context": 0}
    for name in seen:
        original = getattr(AcademicTurnService, name)

        async def counted(self, request, _name=name, _original=original):
            seen[_name] += 1
            return await _original(self, request)

        monkeypatch.setattr(AcademicTurnService, name, counted)
    return seen


def row_counts(db_path: Path) -> dict[str, int]:
    with sqlite3.connect(db_path) as conn:
        tables = [
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            if not row[0].startswith("sqlite_")
        ]
        return {
            name: conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0] for name in tables
        }


def course_meta(events: list[Any]) -> list[dict[str, Any]]:
    return [
        event.metadata["tm_course"]
        for event in events
        if isinstance(getattr(event, "metadata", None), dict) and "tm_course" in event.metadata
    ]


async def delete_last_answer(env: CourseEnv, session_id: str) -> None:
    store = env.turns.store
    messages = await store.get_messages(session_id)
    target = next(m for m in reversed(messages) if m["role"] == "assistant")
    await store.delete_turn_by_message(session_id, target["id"])


async def bind(env: CourseEnv, name: str, message: str, other: str) -> Any:
    env.jev.probs = {name: 0.95, other: 0.0}
    turn = await env.turns.send(None, message)
    assert (await env.binding(turn.session_id))["state"] == "bound"
    return turn


def outline(path_id: str, prefix: str) -> None:
    from deeptutor.learning.models import KnowledgePoint, KnowledgeType, LearningModule
    from deeptutor.learning.service import LearningService

    service = LearningService()
    progress = service.store.load(path_id)
    progress.modules = [
        LearningModule(
            id=f"{prefix}-m1",
            name=f"{prefix} module",
            order=0,
            knowledge_points=[
                KnowledgePoint(
                    id=f"{prefix}-kp{i}",
                    name=f"{prefix} point {i}",
                    type=KnowledgeType.CONCEPT,
                    module_id=f"{prefix}-m1",
                )
                for i in (1, 2)
            ],
        )
    ]
    service.store.save(progress)


async def test_course_context_writes_nothing(env: CourseEnv) -> None:
    await env.create_course("Synthetic algebra", "math")
    first = await bind(env, "Synthetic algebra", "Synthetic algebra eigenvalues", "none")
    hooks = compose_turn_changes(env.turns.store).hooks
    from deeptutor.learning.turn_hooks import CourseContextRequest

    before = row_counts(env.db_path)
    context = await hooks.course_context(
        CourseContextRequest(session_id=first.session_id, mode="study", content="go on")
    )
    assert context.course_block["status"] == "bound" and not context.first_turn
    assert row_counts(env.db_path) == before


async def test_first_turn_binds_on_a_confident_match(env: CourseEnv, calls) -> None:
    course = await env.create_course("Synthetic algebra", "math")
    first = await bind(env, "Synthetic algebra", "Synthetic algebra eigenvalues", "none")
    assert calls == {"match_course": 1, "course_context": 0}
    assert first.course["course_id"] == course["course_id"]
    assert env.turn_record(first.turn_id)["course_id"] == course["course_id"]


async def test_first_turn_attaches_candidates_and_a_repeat_writes_nothing(env: CourseEnv) -> None:
    await env.create_course("Synthetic algebra", "math")
    await env.create_course("Synthetic probability", "math")
    env.jev.probs = {"Synthetic algebra": 0.6, "Synthetic probability": 0.5}
    first = await env.turns.send(None, "Synthetic algebra and probability")
    [proposal] = proposals_of(first.events)
    assert proposal["kind"] == "candidates" and proposal["turn_id"] == first.turn_id
    assert (await env.binding(first.session_id))["state"] == "pending"
    hooks = compose_turn_changes(env.turns.store).hooks
    from deeptutor.learning.turn_hooks import CourseMatchRequest

    jev_calls, before = len(env.jev.bodies), row_counts(env.db_path)
    repeat = await hooks.match_course(
        CourseMatchRequest(
            session_id=first.session_id,
            turn_id=first.turn_id,
            content="Synthetic algebra and probability",
        )
    )
    assert repeat.course_block["status"] == "pending"
    assert row_counts(env.db_path) == before and len(env.jev.bodies) == jev_calls


async def test_a_later_turn_never_matches(env: CourseEnv, calls) -> None:
    await env.create_course("Synthetic algebra", "math")
    probability = await env.create_course("Synthetic probability", "math")
    first = await bind(env, "Synthetic algebra", "Synthetic algebra eigenvalues", "none")
    env.jev.probs = {"Synthetic probability": 0.99}
    rows_before = env.binding_rows(first.session_id)
    await env.turns.send(first.session_id, "Synthetic probability now?")
    assert calls == {"match_course": 1, "course_context": 1}
    assert env.binding_rows(first.session_id) == rows_before
    response = await env.api.put(
        f"/api/courses/sessions/{first.session_id}",
        json={"course_id": probability["course_id"], "mode": "switch"},
    )
    assert response.status_code == 200, response.text
    later = await env.turns.send(first.session_id, "continue")
    assert later.course["course_id"] == probability["course_id"]
    assert calls["match_course"] == 1


async def test_voiding_a_bound_first_turn_keeps_the_binding(env: CourseEnv, calls) -> None:
    course = await env.create_course("Synthetic algebra", "math")
    first = await bind(env, "Synthetic algebra", "Synthetic algebra eigenvalues", "none")
    rows_before = env.binding_rows(first.session_id)
    await delete_last_answer(env, first.session_id)
    assert env.binding_rows(first.session_id) == rows_before
    jev_calls = len(env.jev.bodies)
    nxt = await env.turns.send(first.session_id, "again")
    assert calls["match_course"] == 2, "the next turn is a first turn again"
    assert len(env.jev.bodies) == jev_calls, "a bound session is not matched again"
    assert env.binding_rows(first.session_id) == rows_before
    assert nxt.course["course_id"] == course["course_id"]


async def test_voiding_a_pending_first_turn_withdraws_candidates_and_matches_again(
    env: CourseEnv,
) -> None:
    await env.create_course("Synthetic algebra", "math")
    await env.create_course("Synthetic probability", "math")
    env.jev.probs = {"Synthetic algebra": 0.6, "Synthetic probability": 0.5}
    first = await env.turns.send(None, "Synthetic algebra and probability")
    [old] = env.proposal_rows(first.session_id)
    await delete_last_answer(env, first.session_id)
    assert [p["status"] for p in env.proposal_rows(first.session_id)] == ["superseded"]
    assert await env.binding(first.session_id) is None
    jev_calls = len(env.jev.bodies)
    nxt = await env.turns.send(first.session_id, "Synthetic algebra and probability")
    assert len(env.jev.bodies) > jev_calls
    fresh = [
        p for p in env.proposal_rows(first.session_id) if p["proposal_id"] != old["proposal_id"]
    ]
    assert [p["turn_id"] for p in fresh] == [nxt.turn_id]


@pytest.mark.parametrize("operation", ["match_course", "course_context"])
async def test_academic_failure_runs_the_turn_unbound(
    env: CourseEnv, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    await env.create_course("Synthetic algebra", "math")
    session_id = None
    if operation == "course_context":
        session_id = (await bind(env, "Synthetic algebra", "Synthetic algebra", "none")).session_id

    async def fail(self, request):
        raise RuntimeError("academic side down")

    monkeypatch.setattr(AcademicTurnService, operation, fail)
    turn = await env.turns.send(session_id, "Synthetic algebra eigenvalues")
    assert turn.context is not None, "the turn still runs"
    assert turn.course["status"] == "none"
    assert [meta["status"] for meta in course_meta(turn.events)] == ["none"]


async def test_a_card_answer_is_recorded_before_the_explanation_and_not_rescored(
    env: CourseEnv,
) -> None:
    from deeptutor.learning.models import InteractionStatus
    from deeptutor.learning.service import LearningService

    course = await env.create_course("Synthetic algebra", "math")
    first = await bind(env, "Synthetic algebra", "Synthetic algebra eigenvalues", "none")
    path_id = course["path_id"]
    interaction_id = _open_card(path_id, "q-synthetic")
    env.turns.gate = asyncio.Event()
    answer = {"question_id": interaction_id, "text": "B"}
    _sid, turn_id = await env.turns.start(first.session_id, "B", mastery_answer=answer)
    while env.turns.entered < 2:
        await asyncio.sleep(0.01)
    store = LearningService().store
    assert store.get_interaction(path_id, interaction_id).status in {
        InteractionStatus.ANSWERED,
        InteractionStatus.GRADED,
    }, "answered before the tutor speaks"
    env.turns.gate.set()
    await env.turns.drain(turn_id)
    progress = store.load(path_id)
    attempts, levels = len(progress.quiz_attempts), dict(progress.mastery_levels)
    await env.turns.send(first.session_id, "B", mastery_answer=answer)
    again = store.load(path_id)
    assert len(again.quiz_attempts) == attempts and dict(again.mastery_levels) == levels


async def test_cross_course_case_1_context_names_only_the_bound_course(env: CourseEnv) -> None:
    """Production audit: a short "let's start" in course A carries nothing of course B."""
    algebra = await env.create_course("Synthetic algebra", "math")
    biology = await env.create_course("Synthetic biology", "other")
    a = await bind(env, "Synthetic algebra", "Synthetic algebra eigenvalues", "Synthetic biology")
    await bind(env, "Synthetic biology", "Synthetic biology cells", "Synthetic algebra")
    start = await env.turns.send(a.session_id, "let's start")
    assert start.course["course_id"] == algebra["course_id"]
    assert start.course["path_id"] == algebra["path_id"]
    assert [m["course_id"] for m in course_meta(start.events)] == [algebra["course_id"]]
    forwarded = json.dumps(start.context.metadata, default=str, ensure_ascii=False)
    for foreign in (biology["course_id"], biology["path_id"], "Synthetic biology"):
        assert foreign not in forwarded


async def test_cross_course_case_2_ending_a_point_moves_only_its_course(env: CourseEnv) -> None:
    """Production audit: ending the current point in course A leaves course B untouched."""
    from deeptutor.learning.learning_data import LearningDataStore
    from deeptutor.learning.learning_ingest import IngestRequest
    from deeptutor.learning.storage import LearningStore

    algebra = await env.create_course("Synthetic algebra", "math")
    biology = await env.create_course("Synthetic biology", "other")
    a = await bind(env, "Synthetic algebra", "Synthetic algebra eigenvalues", "Synthetic biology")
    await bind(env, "Synthetic biology", "Synthetic biology cells", "Synthetic algebra")
    outline(algebra["path_id"], "a")
    outline(biology["path_id"], "b")
    store = LearningStore()
    biology_before = store.load(biology["path_id"]).model_dump()
    biology_rows = row_counts(env.db_path)
    end = await env.turns.send(a.session_id, "I understood this point, let's end it")
    result = LearningDataStore().ingest(
        IngestRequest(
            session_id=a.session_id,
            turn_id=end.turn_id,
            course_id=end.course["course_id"],
            fallback_binding_id=end.course["binding_id"],
            fallback_path_id=end.course["path_id"],
            user_id=env.turns.store.deletions.scope.user_id,
            workspace_id="",
            learner_message="I understood this point, let's end it",
            outcome="done",
            candidate_kp_ids=frozenset({"a-kp1"}),
            events=[
                {
                    "schema": "tm.learning_event.v3",
                    "session_id": a.session_id,
                    "turn_id": end.turn_id,
                    "course_id": algebra["course_id"],
                    "seq": 0,
                    "event_type": "turn_focus",
                    "kp_id": "a-kp1",
                    "payload": {
                        "points": [
                            {
                                "kp_id": "a-kp1",
                                "relation": "teach",
                                "coverage": "complete",
                                "learner_said": "ok",
                                "taught": "Synthetic explanation",
                            }
                        ],
                        "navigation": "next",
                    },
                    "created_at": 1.0,
                }
            ],
        )
    )
    assert result.status == "ok"
    algebra_after = store.load(algebra["path_id"])
    assert "a-kp1" in algebra_after.taught_points and algebra_after.current_kp_index == 1
    assert store.load(biology["path_id"]).model_dump() == biology_before
    record = env.turn_record(end.turn_id)
    assert (record["course_id"], record["path_id"]) == (algebra["course_id"], algebra["path_id"])
    with sqlite3.connect(env.db_path) as conn:
        foreign = conn.execute(
            "SELECT COUNT(*) FROM tm_events WHERE course_id = ?", (biology["course_id"],)
        ).fetchone()[0]
    assert (
        foreign == 0
        and biology_rows["tm_turn_records"] + 1 == row_counts(env.db_path)["tm_turn_records"]
    )
