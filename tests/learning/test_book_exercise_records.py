# MIT-licensed project file (not derived from DeepTutor sources).
"""What a graded exercise leaves in the learning records."""

import pytest

from deeptutor.learning.grader import GradeOutcome, Grader
from deeptutor.learning.lesson_evidence import objective_fingerprint
from deeptutor.learning.models import (
    InteractionStatus,
    LearningEvidence,
    LearningProgress,
    QuizAttempt,
)
from deeptutor.learning.review_strategy import scheduler_for_path
from deeptutor.learning.semantic_assessment import fingerprint
from deeptutor.learning.service import (
    LearningService,
    MasteryInteractionError,
    _update_quiz_evidence_for_attempts,
)
from deeptutor.learning.storage import LearningStore
from tests.learning.grading_support import (
    add_pdf_material,
    group_of,
    learning_service,
    plain_question,
    question,
)


@pytest.mark.asyncio
async def test_book_exercise_outcome_is_committed_to_the_interaction_result():
    service = learning_service()
    pending = question(route="numeric", expected="5 km", prompt="Distance?")
    _, interaction, _ = service.register_question("path", pending)
    service.record_question_answer("path", "5000 m", interaction_id=interaction.interaction_id)
    outcome = await Grader().grade(pending, "5000 m")

    progress, graded, replayed = service.grade_book_exercise_interaction(
        "path",
        question_id=interaction.interaction_id,
        answer="5000 m",
        outcome=outcome.to_dict(),
    )

    assert replayed is False
    assert graded.result["result"] == "correct"
    assert graded.result["s"] == 1.0
    assert graded.result["ai_graded"] is False
    assert graded.result["confidence"] == 1.0
    assert graded.result["counted"] is True
    assert graded.result["rationale"] == [{"step": 1, "ref_part": 0, "met": True}]
    attempt = progress.quiz_attempts[-1]
    assert attempt.result == "correct"
    assert attempt.mastery_estimate == 1.0
    assert not hasattr(attempt, "s")


@pytest.mark.asyncio
async def test_blank_book_exercise_answer_is_ungraded_without_an_attempt():
    service = learning_service()
    pending = question(route="numeric", expected="5 km", qid="q-blank")
    _, interaction, _ = service.register_question("path", pending)
    outcome = await Grader().grade(pending, "   ")

    progress, graded, _ = service.grade_book_exercise_interaction(
        "path",
        question_id=interaction.interaction_id,
        answer="   ",
        outcome=outcome.to_dict(),
    )
    assert graded.result["result"] == "ungraded"
    assert graded.result["is_correct"] is None
    assert graded.result["counted"] is False
    assert progress.quiz_attempts == []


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
async def test_grader_receipt_skips_lesson_validation():
    service = learning_service()
    pending = question(route="numeric", expected="5 km", qid="q-num", source_type="textbook")
    service.register_question("path", pending)
    outcome = await Grader().grade(pending, "5000 m")
    add_pdf_material(service)

    _, graded, _ = service.grade_book_exercise_interaction(
        "path",
        question_id=pending.question_id,
        answer="5000 m",
        outcome=outcome.to_dict(),
    )
    assert graded.result["result"] == "correct"
    assert graded.result["s"] == 1.0


@pytest.mark.asyncio
async def test_partial_ai_outcome_stores_s_and_keeps_is_correct():
    service = learning_service()
    pending = question(route="essay", expected="1. A。2. B。", qid="q-partial")
    service.register_question("path", pending)
    outcome = GradeOutcome(
        s=0.5,
        result="partial",
        confidence=0.9,
        ai_graded=True,
        rationale=[
            {"step": 1, "ref_part": 0, "met": True},
            {"step": 2, "ref_part": 1, "met": False},
        ],
        counted=True,
    )
    _, graded, _ = service.grade_book_exercise_interaction(
        "path",
        question_id=pending.question_id,
        answer="A only",
        outcome=outcome.to_dict(),
    )
    assert graded.result["s"] == 0.5
    assert graded.result["is_correct"] is False
    assert graded.result["ai_graded"] is True
    assert graded.result["rationale"] == outcome.rationale
    progress = service.store.load("path")
    assert progress.quiz_attempts[-1].mastery_estimate == 0.5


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


@pytest.mark.parametrize("scheduled", [True, False])
def test_book_exercise_interaction_passes_the_scheduler(scheduled):
    service = learning_service()
    pending = question(route="numeric", expected="5 km", qid="q-sched")
    service.register_question("path", pending)
    service.grade_book_exercise_interaction(
        "path",
        question_id=pending.question_id,
        answer="5000 m",
        outcome={"result": "correct", "s": 1.0, "counted": True, "confidence": 1.0},
        scheduler=scheduler_for_path(service.store, "path") if scheduled else None,
    )
    progress = service.store.load("path")
    assert progress.quiz_attempts[-1].result == "correct"
    due = ["kp1"] if scheduled else []
    assert list(progress.repetition_states) == due
    assert [task.knowledge_point_id for task in progress.review_queue] == due


@pytest.mark.asyncio
async def test_book_exercise_fence_rejects_a_repair_after_grading_started():
    service = learning_service()
    pending = question(route="essay", expected="1. A。2. B。", qid="q-fence")
    _, interaction, _ = service.register_question("path", pending)
    progress = service.store.load("path")
    sampled_state = fingerprint(interaction.model_dump())
    sampled_objective = objective_fingerprint(progress, "kp1")

    def _repair(tx):
        stored = tx.get_interaction(interaction.interaction_id)
        stored.question.expected_answer = "1. Changed。2. B。"
        tx.put_interaction(stored)

    service.store.mutate("path", _repair)

    with pytest.raises(MasteryInteractionError, match="changed during assessment"):
        service.grade_book_exercise_interaction(
            "path",
            question_id=interaction.interaction_id,
            answer="A and B",
            outcome={
                "result": "correct",
                "s": 1.0,
                "confidence": 0.95,
                "counted": True,
                "ai_graded": True,
                "rationale": [],
                "_assessment_state": sampled_state,
                "_assessment_objective": sampled_objective,
            },
        )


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


@pytest.mark.asyncio
async def test_semantic_entry_refuses_a_routed_book_exercise(judge):
    service = learning_service()
    pending = question(route="numeric", expected="5 km", qid="q-guard")
    _, interaction, _ = service.register_question("path", pending)
    with pytest.raises(MasteryInteractionError, match="graded by its own route"):
        await service.grade_interaction_semantic(
            "path", answer="5 km", question_id=interaction.interaction_id
        )
    assert judge.requests == []


@pytest.mark.asyncio
async def test_semantic_entry_refuses_a_group_holding_a_routed_leaf(judge):
    service = learning_service()
    routed = question(route="numeric", expected="5 km", qid="leaf-routed")
    group = group_of("group-1", plain_question("leaf-plain", "Plain", "x"), routed)
    _, interaction, _ = service.register_question("path", group)
    with pytest.raises(MasteryInteractionError, match="graded by its own route"):
        await service.grade_interaction_semantic(
            "path",
            answers={"leaf-routed": "5 km"},
            question_id=interaction.interaction_id,
        )
    assert judge.requests == []
