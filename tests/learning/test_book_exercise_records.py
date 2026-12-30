# MIT-licensed project file (not derived from DeepTutor sources).
"""What a graded exercise leaves in the learning records."""

import pytest

from deeptutor.learning.models import (
    InteractionStatus,
    LearningEvidence,
    LearningProgress,
    QuizAttempt,
)
from deeptutor.learning.service import (
    LearningService,
    MasteryInteractionError,
    _update_quiz_evidence_for_attempts,
)
from deeptutor.learning.storage import LearningStore
from tests.learning.grading_support import (
    add_pdf_material,
    learning_service,
    question,
)


def test_apply_grade_uses_the_routed_partial_score_fraction(tmp_path):
    service = LearningService(LearningStore(tmp_path))
    progress = LearningProgress(book_id="path")
    service._apply_grade(
        progress,
        question_id="q",
        knowledge_point_id="kp1",
        module_id="m",
        user_answer="a",
        expected_answer="",
        question_type="open",
        verdict={"result": "partial", "s": 0.25, "confidence": 0.9, "feedback": ""},
    )
    attempt = progress.quiz_attempts[-1]
    assert attempt.score_fraction == pytest.approx(0.25)
    assert attempt.mastery_estimate == pytest.approx(0.25)


def test_quiz_evidence_repair_keeps_the_partial_score_fraction():
    """The public LearningService path does not expose evidence-repair inputs."""

    progress = LearningProgress(book_id="path")
    progress.learning_evidence.append(
        LearningEvidence(
            question_id="q",
            knowledge_point_id="kp1",
            assessment_type="quiz",
            result="partial",
            quality=0.5,
        )
    )
    _update_quiz_evidence_for_attempts(
        progress,
        [
            QuizAttempt(
                question_id="q",
                knowledge_point_id="kp1",
                is_correct=False,
                result="partial",
                mastery_estimate=0.25,
            )
        ],
    )
    assert progress.learning_evidence[0].quality == pytest.approx(0.25)


@pytest.mark.asyncio
async def test_exercise_without_a_grader_receipt_needs_the_prepared_lesson():
    service = learning_service()
    pending = question(route="numeric", expected="5 km", qid="q-num", source_type="textbook")
    service.register_question("path", pending)
    add_pdf_material(service)

    with pytest.raises(MasteryInteractionError, match="Prepare a verified source lesson"):
        service.grade_interaction("path", answer="5000 m", question_id=pending.question_id)
    stored = service.store.get_interaction("path", pending.question_id)
    assert stored.status == InteractionStatus.REGISTERED
    assert service.store.load("path").quiz_attempts == []


@pytest.mark.asyncio
async def test_book_exercise_without_a_grader_receipt_still_validates():
    service = learning_service()
    pending = question(route="numeric", expected="5 km", qid="q-num-2")
    service.register_question("path", pending)

    def _lose_the_exercise(tx):
        stored = tx.get_interaction(pending.question_id)
        del stored.question.provenance["exercise_id"]
        tx.put_interaction(stored)

    service.store.mutate("path", _lose_the_exercise)
    with pytest.raises(MasteryInteractionError, match="missing its stable exercise identity"):
        service.grade_interaction(
            "path",
            answer="5000 m",
            question_id=pending.question_id,
        )
    assert service.store.load("path").quiz_attempts == []


def test_receipt_ai_graded_flag_wins_over_the_question_type():
    pending = question(route="numeric", expected="5", qid="q-ai")
    receipt = {"result": "correct", "final": True, "confidence": 1.0, "ai_graded": False}
    assert LearningService._is_ai_graded(pending, receipt) is False
    assert LearningService._is_ai_graded(pending, {**receipt, "ai_graded": True}) is True


def test_routed_partial_fraction_moves_theta_above_the_protection_level(tmp_path):
    service = LearningService(LearningStore(tmp_path))
    progress = LearningProgress(book_id="path")
    progress.theta_seed["kp1"] = 1500.0
    service._apply_grade(
        progress,
        question_id="q",
        knowledge_point_id="kp1",
        module_id="m",
        user_answer="a",
        expected_answer="",
        question_type="short",
        difficulty_level=3,
        verdict={
            "result": "partial",
            "s": 0.25,
            "confidence": 0.9,
            "feedback": "",
            "ai_graded": False,
        },
    )
    attempt = progress.quiz_attempts[-1]
    level = service._elo.difficulty_level(3)
    expected_p = service._elo.expected(1500.0, level)
    assert attempt.elo_k is not None
    assert attempt.elo_delta == pytest.approx(attempt.elo_k * (0.25 - expected_p))
    assert attempt.elo_delta < 0
