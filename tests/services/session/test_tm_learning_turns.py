"""Learning events on real teaching turns (course identity harness, fake orchestrator, no network).

Covers what tests/acceptance/learning_data only sees through fixture rows: the DT-produced ``attempt_graded`` /
``tm_attempt_meta`` of a real card grade, ``card_skipped``, the per-conversation lease, and the
client accepting ``learning_event`` only after the declaration.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from tests.acceptance.course_identity.harness import CourseEnv, build_env, rows
from tests.acceptance.learning_data.harness import bound_turn

pytestmark = pytest.mark.asyncio


@pytest.fixture
def course_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> CourseEnv:
    return build_env(monkeypatch, tmp_path)


def _open_card(path_id: str, question_id: str) -> str:
    from deeptutor.learning.models import (
        KnowledgePoint,
        KnowledgeType,
        LearningModule,
        PendingQuestion,
    )
    from deeptutor.learning.service import LearningService

    service = LearningService()
    progress = service.store.load(path_id)
    assert progress is not None
    progress.modules = [
        LearningModule(
            id="m1",
            name="特征值",
            order=0,
            knowledge_points=[
                KnowledgePoint(id="kp-eigen", name="特征值", type=KnowledgeType.MEMORY, module_id="m1")
            ],
        )
    ]
    service.store.save(progress)
    _, interaction, _ = service.register_question(
        path_id,
        PendingQuestion(
            question_id=question_id,
            knowledge_point_id="kp-eigen",
            prompt="特征值满足哪个方程？",
            question_type="choice",
            options=["A: Ax = 0", "B: Ax = λx", "C: A = λ", "D: x = 0"],
            expected_answer="B",
            explanation="定义如此。",
        ),
    )
    return interaction.interaction_id


async def test_a_graded_card_writes_attempt_graded_and_attempt_meta(course_env: CourseEnv):
    env = course_env
    bound = await bound_turn(env)
    sid, pid, cid = bound["session_id"], bound["path_id"], bound["course_id"]
    interaction_id = _open_card(pid, "q-eigen")

    graded = await env.turns.send(sid, "B", mastery_answer={"question_id": interaction_id, "text": "B"})

    meta = rows(env.db_path, "SELECT * FROM tm_attempt_meta WHERE turn_id = ?", (graded.turn_id,))
    assert len(meta) == 1, meta
    assert (meta[0]["kp_id"], meta[0]["course_id"], meta[0]["path_id"]) == ("kp-eigen", cid, pid)
    assert meta[0]["attempt_index"] == 1 and meta[0]["independent"] == 1
    snapshot = json.loads(meta[0]["question_snapshot_json"])
    assert snapshot["prompt"] == "特征值满足哪个方程？"
    assert "expected_answer" not in snapshot and "explanation" not in snapshot
    events = rows(env.db_path, "SELECT * FROM tm_events WHERE turn_id = ?", (graded.turn_id,))
    assert [(e["event_type"], e["producer"], e["supersede_keep"]) for e in events] == [
        ("attempt_graded", "dt", 1)
    ]
    payload = json.loads(events[0]["payload_json"])
    assert payload["result"] in {"correct", "correct_full", "full"} or payload["result"]
    assert "B" not in json.dumps({k: v for k, v in payload.items() if k != "attempt_ref"})

    # Regenerating the answered turn keeps the graded row and the attempt.
    _session, regen = await env.turns.runtime.regenerate_last_turn(sid)
    await env.turns.drain(regen["id"])
    after = rows(env.db_path, "SELECT voided FROM tm_events WHERE turn_id = ?", (graded.turn_id,))
    assert after == [{"voided": 0}]
    assert len(rows(env.db_path, "SELECT attempt_ref FROM tm_attempt_meta")) == 1


async def test_a_skipped_card_writes_card_skipped(course_env: CourseEnv):
    env = course_env
    bound = await bound_turn(env)
    sid, pid = bound["session_id"], bound["path_id"]
    interaction_id = _open_card(pid, "q-skip")
    skipped = await env.turns.send(sid, "跳过", mastery_skip={"question_id": interaction_id})
    events = rows(env.db_path, "SELECT * FROM tm_events WHERE turn_id = ?", (skipped.turn_id,))
    assert [(e["event_type"], e["supersede_keep"]) for e in events] == [("card_skipped", 0)]


async def test_a_cancellation_while_posing_practice_ingests_nothing(
    course_env: CourseEnv, monkeypatch: pytest.MonkeyPatch
):
    from deeptutor.adapters.tm_service.practice import PracticeCardPoser
    from tests.acceptance.learning_data.harness import (
        content_line,
        done_line,
        learning_line,
        run_tm_turn,
        stream_line,
    )

    env = course_env
    bound = await bound_turn(env)
    sid, tid, cid = bound["session_id"], bound["turn_id"], bound["course_id"]

    async def cancelled_pose(self, request):  # noqa: ANN001
        raise asyncio.CancelledError()

    monkeypatch.setattr(PracticeCardPoser, "pose", cancelled_pose)
    practice = stream_line(
        "practice_request",
        {
            "knowledge_point": "特征值",
            "question_type": "choice",
            "requirements": "一道题",
            "source_policy": {"allow_exam_questions": False},
        },
    )
    script = [
        content_line("讲解。"),
        learning_line(sid, tid, cid, 0, "move_executed"),
        practice,
        done_line(sid, tid),
    ]
    with pytest.raises(asyncio.CancelledError):
        await run_tm_turn(monkeypatch, env, tid, script)
    assert rows(env.db_path, "SELECT id FROM tm_events WHERE turn_id = ? AND producer = 'tm'", (tid,)) == []
    record = rows(env.db_path, "SELECT * FROM tm_turn_records WHERE turn_id = ?", (tid,))[0]
    assert (record["ingest_status"], record["ingest_error"]) == ("none", "turn_cancelled")


async def test_a_practice_request_hands_the_turns_knowledge_bases_to_the_poser(
    course_env: CourseEnv, monkeypatch: pytest.MonkeyPatch
):
    from deeptutor.adapters.tm_service.practice import PracticeCardPoser
    from tests.acceptance.learning_data.harness import (
        content_line,
        done_line,
        learning_line,
        run_tm_turn,
        stream_line,
    )

    env = course_env
    bound = await bound_turn(env)
    sid, tid, cid = bound["session_id"], bound["turn_id"], bound["course_id"]
    env.turns.contexts[tid].knowledge_bases = ["synth-kb-a", "synth-kb-b"]
    seen: list[tuple[str, ...]] = []

    async def recording_pose(self, request):  # noqa: ANN001
        seen.append(self._knowledge_bases)
        return None

    monkeypatch.setattr(PracticeCardPoser, "pose", recording_pose)
    practice = stream_line(
        "practice_request",
        {
            "knowledge_point": "特征值",
            "question_type": "choice",
            "requirements": "一道题",
            "source_policy": {"allow_exam_questions": False},
        },
    )
    script = [content_line("讲解。"), learning_line(sid, tid, cid, 0, "move_executed"), practice, done_line(sid, tid)]
    await run_tm_turn(monkeypatch, env, tid, script)
    assert seen == [("synth-kb-a", "synth-kb-b")]


async def test_two_concurrent_sends_in_one_conversation_are_admitted_one_at_a_time(
    course_env: CourseEnv,
):
    """The session admits one turn per conversation; no academic lease is taken."""
    env = course_env
    bound = await bound_turn(env)
    env.turns.gate = asyncio.Event()
    try:
        outcomes = await asyncio.gather(
            env.turns.start(bound["session_id"], "问题 A"),
            env.turns.start(bound["session_id"], "问题 B"),
            return_exceptions=True,
        )
        admitted = [o for o in outcomes if not isinstance(o, BaseException)]
        assert len(admitted) == 1, outcomes
        assert rows(env.db_path, "SELECT * FROM mastery_path_leases") == []
    finally:
        env.turns.gate.set()
    await env.turns.drain(admitted[0][1])


async def test_client_accepts_learning_event_only_when_declared():
    from deeptutor.adapters.tm_service.client import TmServiceClient
    from deeptutor.adapters.tm_service.config import TmServiceSettings
    from deeptutor.adapters.tm_service.errors import TmServiceError

    line = json.dumps({"type": "learning_event", "data": {"seq": 0}}).encode("utf-8")
    settings = TmServiceSettings(url="http://127.0.0.1:1/", token="t" * 32)
    with pytest.raises(TmServiceError):
        TmServiceClient(settings)._parse_line(line, event_count=0, max_events=10, partial_response=False)
    declared = TmServiceClient(settings, extra_event_types=frozenset({"learning_event"}))
    assert declared._parse_line(line, event_count=0, max_events=10, partial_response=False)["type"] == "learning_event"
