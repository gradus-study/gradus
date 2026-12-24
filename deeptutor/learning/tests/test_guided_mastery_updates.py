# Modified by the Gradus project, 2026.
"""Tests for Mastery Path mastery updates from graded answers.

The unified post-answer pipeline is ``LearningService.grade_and_record``: it
grades one answer, recomputes the per-objective Elo rating, advances the
spaced-repetition state, rebuilds the review queue, and
persists. The mastery tools (``mastery_grade``) fold every answer through
exactly this pipeline, so mastery is updated deterministically with the
expected answer held server-side. These tests assert that contract end to end.
"""

import pytest

from deeptutor.learning.mastery import compute_mastery
from deeptutor.learning.models import (
    KnowledgePoint,
    KnowledgeType,
    LearningModule,
    LearningProgress,
)
from deeptutor.learning.scheduler import SpacedRepetitionScheduler
from deeptutor.learning.semantic_assessment import Verdict
from deeptutor.learning.service import LearningService
from deeptutor.learning.storage import LearningStore


class _StubJudge:
    """Semantic-judge stand-in: a fixed verdict per learner answer."""

    def __init__(self, verdicts: dict[str, str]) -> None:
        self.verdicts = verdicts

    def __call__(self, answer: str) -> dict:
        return Verdict(
            result=self.verdicts[answer], confidence=1.0, feedback="stub judge"
        ).receipt()


# Short answers are credited only through a semantic verdict.
_JUDGE = _StubJudge({"paris": "correct", "london": "incorrect"})

# ── Helpers ──────────────────────────────────────────────────────────────


def _make_progress(book_id="book1") -> LearningProgress:
    progress = LearningProgress(book_id=book_id)
    progress.modules = [
        LearningModule(
            id="m1",
            name="Module 1",
            order=0,
            knowledge_points=[
                KnowledgePoint(id="kp1", name="KP1", type=KnowledgeType.CONCEPT, module_id="m1")
            ],
        )
    ]
    progress.current_module_id = "m1"
    progress.knowledge_types["kp1"] = KnowledgeType.CONCEPT
    return progress


# ── compute_mastery policy: low-confidence cap ─────────────────────────────


def test_compute_mastery_single_correct_is_capped_at_half():
    """A single lucky answer cannot 'master' a point: 1 attempt caps at 0.5."""
    assert compute_mastery([True]) == 0.5


def test_compute_mastery_cap_progression():
    """Cap relaxes as evidence accumulates: 1->0.5, 2->0.8, 3+->up to 1.0."""
    assert compute_mastery([True]) == 0.5
    assert compute_mastery([True, True]) == 0.8
    assert compute_mastery([True, True, True]) == pytest.approx(1.0)


def test_compute_mastery_empty_is_zero():
    assert compute_mastery([]) == 0.0


def test_compute_mastery_partial_correctness_scales():
    """More correct answers within the recency window yield a higher score
    (below the cap, where attempt count no longer clamps the result)."""
    one_of_five = compute_mastery([True, False, False, False, False])
    two_of_five = compute_mastery([True, True, False, False, False])
    three_of_five = compute_mastery([True, True, True, False, False])
    assert one_of_five < two_of_five < three_of_five


def test_compute_mastery_weighs_recent_attempts_more_heavily():
    """Regression test for #618: recency weighting must actually distinguish
    a recovering history from a declining one, even with the same correct
    count. A miss-then-two-hits history should score higher than a
    two-hits-then-miss history."""
    recovering = compute_mastery([False, True, True])
    declining = compute_mastery([True, True, False])
    assert recovering > declining
    assert recovering == pytest.approx(0.696, abs=1e-3)
    assert declining == pytest.approx(0.643, abs=1e-3)


# ── grade_and_record: the unified post-answer pipeline ─────────────────────


def test_grade_and_record_correct_updates_elo_mastery_and_persists(tmp_path):
    store = LearningStore(root=tmp_path)
    service = LearningService(store)
    progress = _make_progress()
    service.save(progress)

    result = service.grade_and_record(
        progress,
        question_id="q1",
        knowledge_point_id="kp1",
        module_id="m1",
        user_answer="paris",
        expected_answer="paris",
        verdict=_JUDGE("paris"),
    )

    assert result is True
    # One correct level-3 answer moves θ from 1000 to 1036.47.
    assert progress.mastery_levels["kp1"] == pytest.approx(0.3639142732776054)
    assert progress.mastery_theta["kp1"] == pytest.approx(1072.93570495820396)
    assert len(progress.quiz_attempts) == 1
    assert progress.quiz_attempts[0].is_correct is True

    loaded = store.load("book1")
    assert loaded is not None
    assert len(loaded.quiz_attempts) == 1
    assert loaded.mastery_levels["kp1"] == pytest.approx(0.3639142732776054)


def test_grade_and_record_fail_closed_without_expected_answer(tmp_path):
    """Fail-closed: with no stored expected answer the attempt is recorded
    wrong, never right — even when the user answer matches an empty string."""
    store = LearningStore(root=tmp_path)
    service = LearningService(store)
    progress = _make_progress()

    result = service.grade_and_record(
        progress,
        question_id="q1",
        knowledge_point_id="kp1",
        module_id="m1",
        user_answer="",
        expected_answer="",
    )

    assert result is False
    assert progress.quiz_attempts[0].is_correct is False
    # Wrong answer creates an active error record.
    assert len(progress.error_records) == 1
    assert progress.error_records[0].status == "active"


def test_grade_and_record_advances_sr_state_and_builds_queue(tmp_path):
    """When a scheduler is supplied, a graded answer advances the spaced-
    repetition state and rebuilds the review queue."""
    store = LearningStore(root=tmp_path)
    service = LearningService(store)
    scheduler = SpacedRepetitionScheduler()
    progress = _make_progress()

    service.grade_and_record(
        progress,
        question_id="q1",
        knowledge_point_id="kp1",
        module_id="m1",
        user_answer="paris",
        expected_answer="paris",
        verdict=_JUDGE("paris"),
        scheduler=scheduler,
    )

    assert "kp1" in progress.repetition_states
    # A correct answer advanced the interval index past the initial 0.
    assert progress.repetition_states["kp1"].interval_index >= 1
    assert progress.repetition_states["kp1"].stability > 0
    assert progress.repetition_states["kp1"].review_count == 1
    assert len(progress.review_queue) == 1
    assert progress.review_queue[0].knowledge_point_id == "kp1"
    assert len(progress.learning_evidence) == 1
    assert progress.learning_evidence[0].result == "correct"
    assert progress.learning_evidence[0].quality == 1.0


def test_grade_and_record_no_scheduler_skips_sr_state(tmp_path):
    """Without a scheduler, mastery still updates but no SR state/queue is built."""
    store = LearningStore(root=tmp_path)
    service = LearningService(store)
    progress = _make_progress()

    service.grade_and_record(
        progress,
        question_id="q1",
        knowledge_point_id="kp1",
        module_id="m1",
        user_answer="paris",
        expected_answer="paris",
        verdict=_JUDGE("paris"),
    )

    assert progress.mastery_levels["kp1"] == pytest.approx(0.3639142732776054)
    assert progress.repetition_states == {}
    assert progress.review_queue == []
    assert len(progress.learning_evidence) == 1
    assert progress.learning_evidence[0].assessment_type == "quiz"


def test_grade_and_record_blank_wrong_is_metacognitive(tmp_path):
    """A blank wrong answer is classified metacognitive at record time."""
    from deeptutor.learning.models import ErrorType

    store = LearningStore(root=tmp_path)
    service = LearningService(store)
    progress = _make_progress()

    service.grade_and_record(
        progress,
        question_id="q1",
        knowledge_point_id="kp1",
        module_id="m1",
        user_answer="   ",
        expected_answer="paris",
    )

    assert progress.quiz_attempts[0].is_correct is False
    assert progress.quiz_attempts[0].error_type == ErrorType.METACOGNITIVE


# ── Error-record graduation across attempts ────────────────────────────────


def test_error_record_graduates_on_later_correct_answer(tmp_path):
    """A wrong answer opens an active error record; a later correct answer for
    the same question + KP graduates it, and mastery climbs out of the cap."""
    store = LearningStore(root=tmp_path)
    service = LearningService(store)
    progress = _make_progress()

    # First attempt wrong.
    service.grade_and_record(
        progress,
        question_id="q1",
        knowledge_point_id="kp1",
        module_id="m1",
        user_answer="london",
        expected_answer="paris",
        verdict=_JUDGE("london"),
    )
    assert len(progress.error_records) == 1
    assert progress.error_records[0].status == "active"

    # The retry on q1 graduates the error record but never counts. A correct
    # answer on a new question is the next counted attempt.
    service.grade_and_record(
        progress,
        question_id="q1",
        knowledge_point_id="kp1",
        module_id="m1",
        user_answer="paris",
        expected_answer="paris",
        verdict=_JUDGE("paris"),
    )
    service.grade_and_record(
        progress,
        question_id="q2",
        knowledge_point_id="kp1",
        module_id="m1",
        user_answer="paris",
        expected_answer="paris",
        verdict=_JUDGE("paris"),
    )

    # The error record graduated on the first correct answer.
    assert progress.error_records[0].status == "graduated"
    # 3 attempts total: the q1 retry does not move θ, the q2 answer does.
    assert len(progress.quiz_attempts) == 3
    assert progress.quiz_attempts[1].elo_delta is None
    assert progress.quiz_attempts[2].elo_delta is not None
    assert progress.mastery_levels["kp1"] == pytest.approx(0.3361562325351397)


# ── Pending-question lifecycle + qualitative recording (loop-driven path) ──


def test_pending_question_set_and_clear_round_trip(tmp_path):
    from deeptutor.learning.models import PendingQuestion

    store = LearningStore(root=tmp_path)
    service = LearningService(store)
    progress = _make_progress()

    service.set_pending_question(
        progress,
        PendingQuestion(
            question_id="q1",
            knowledge_point_id="kp1",
            module_id="m1",
            prompt="Capital of France?",
            expected_answer="paris",
        ),
    )
    assert store.load("book1").pending_question.expected_answer == "paris"

    service.clear_pending_question(progress)
    assert progress.pending_question is None
    assert store.load("book1").pending_question is None


def test_grade_and_record_retry_correct_uses_weaker_quality(tmp_path):
    store = LearningStore(root=tmp_path)
    service = LearningService(store)
    progress = _make_progress()

    service.grade_and_record(
        progress,
        question_id="q1",
        knowledge_point_id="kp1",
        module_id="m1",
        user_answer="london",
        expected_answer="paris",
        verdict=_JUDGE("london"),
    )
    service.grade_and_record(
        progress,
        question_id="q1",
        knowledge_point_id="kp1",
        module_id="m1",
        user_answer="paris",
        expected_answer="paris",
        verdict=_JUDGE("paris"),
    )

    assert [event.quality for event in progress.learning_evidence] == [0.0, 0.6]
    assert progress.learning_evidence[1].attempt_count == 2


def test_grade_interaction_persists_evidence_and_emits_event(tmp_path):
    with pytest.MonkeyPatch.context() as monkeypatch:
        import asyncio

        from deeptutor.learning import semantic_assessment as semantic
        from deeptutor.learning.models import PendingQuestion

        async def judge(_config, items):
            # The short answer reaches the judge; the stub's verdict decides it.
            return {
                item["question_id"]: Verdict(
                    result="correct", confidence=1.0, feedback="stub judge"
                )
                for item in items
            }

        monkeypatch.setattr(semantic, "judge_answers", judge)

        store = LearningStore(root=tmp_path)
        service = LearningService(store)
        service.save(_make_progress())
        service.register_question(
            "book1",
            PendingQuestion(
                question_id="q1",
                knowledge_point_id="kp1",
                module_id="m1",
                prompt="Capital of France?",
                expected_answer="paris",
            ),
            session_id="sess-1",
            turn_id="turn-1",
        )
        progress, _interaction, replayed = asyncio.run(
            service.grade_interaction_semantic(
                "book1",
                answer="paris",
                question_id="q1",
                scheduler=SpacedRepetitionScheduler(),
                session_id="sess-1",
                turn_id="turn-1",
            )
        )

        assert replayed is False
        assert progress.learning_evidence[-1].session_id == "sess-1"
        assert progress.learning_evidence[-1].turn_id == "turn-1"
        assert progress.learning_evidence[-1].quality == 1.0
        assert any(event.event_type == "evidence.recorded" for event in store.list_events("book1"))


@pytest.mark.parametrize("review_question", ["q1", "q2"])
def test_graduated_retry_does_not_weaken_later_independent_review(tmp_path, review_question):
    service = LearningService(LearningStore(root=tmp_path))
    progress = _make_progress()
    for question_id, answer in [("q1", "london"), ("q1", "paris"), (review_question, "paris")]:
        service.grade_and_record(
            progress,
            question_id=question_id,
            knowledge_point_id="kp1",
            module_id="m1",
            user_answer=answer,
            expected_answer="paris",
            verdict=_JUDGE(answer),
        )
    assert progress.error_records[0].status == "graduated"
    assert [event.quality for event in progress.learning_evidence] == [0.0, 0.6, 1.0]
    restored = service.store.load(progress.book_id)
    assert restored.learning_evidence[-1].quality == 1.0


def test_active_error_on_another_question_does_not_weaken_correct_answer(tmp_path):
    service = LearningService(LearningStore(root=tmp_path))
    progress = _make_progress()
    for question_id, answer in [("q1", "london"), ("q1", "london"), ("q2", "paris")]:
        service.grade_and_record(
            progress,
            question_id=question_id,
            knowledge_point_id="kp1",
            module_id="m1",
            user_answer=answer,
            expected_answer="paris",
            verdict=_JUDGE(answer),
        )
    assert progress.error_records[0].status == "retrying"
    assert [event.quality for event in progress.learning_evidence] == [0.0, 0.0, 1.0]
