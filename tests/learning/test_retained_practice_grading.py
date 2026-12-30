"""Stored exercises preserve grading, identity and answer isolation."""

import json
from types import SimpleNamespace

import pytest

from deeptutor.learning.models import PendingQuestion
from deeptutor.learning.question_card import build_question_card
from deeptutor.learning.scheduler import SpacedRepetitionScheduler
from deeptutor.learning.semantic_assessment import Verdict
from deeptutor.learning.service import LearningService, MasteryInteractionError
from deeptutor.learning.storage import LearningStore
from tests._support.learning_progress import learning_progress
from tests.learning.exercise_fakes import single_exercise_picker
from tests.learning.grading_support import ScriptedJev, essay_response, first_grade, question

CHOICE_STEM = "SYNTH 选择一个选项。\nA. 甲\nB. 乙\nC. 丙"


async def _pose_question(service, stem, reference, *, practice_only=False):
    progress = service.store.load("path")
    return await single_exercise_picker(stem, reference).pose(
        request=SimpleNamespace(
            question_type="",
            practice_only=practice_only,
            source_refs=[],
            source_policy=SimpleNamespace(allow_exam_questions=False),
        ),
        knowledge_point=progress.modules[0].knowledge_points[0],
        module_id="m1",
    )


@pytest.fixture
def service(tmp_path):
    service = LearningService(LearningStore(root=tmp_path))
    progress = learning_progress()
    progress.book_id = "path"
    service.save(progress)
    return service


def test_card_carries_source_but_no_answer():
    pending = PendingQuestion(
        question_id="q1",
        knowledge_point_id="kp1",
        prompt="说明二次函数的定义",
        question_type="short",
        expected_answer="ANS-UNIT",
        explanation="EXPL-UNIT",
        provenance={
            "source_type": "generated",
            "book": "函数",
            "chapter": "二次函数基础",
            "source_refs": [{"document_key": "doc-1"}],
            "practice_only": True,
        },
    )
    card = build_question_card(pending)
    assert card["source"] == {"source_type": "generated", "book": "函数", "chapter": "二次函数基础"}
    text = json.dumps(card, ensure_ascii=False)
    assert all(secret not in text for secret in ("ANS-UNIT", "EXPL-UNIT", "doc-1"))


def test_short_answer_without_verdict_is_never_credited(service):
    progress = service.store.load("path")
    assert (
        service.grade_and_record(
            progress,
            question_id="q1",
            knowledge_point_id="kp1",
            module_id="m1",
            user_answer="paris",
            expected_answer="paris",
        )
        is None
    )
    stored = service.store.load("path")
    assert stored.quiz_attempts == [] and stored.error_records == []
    assert stored.learning_evidence == []


def test_practice_only_keeps_history_but_no_evidence_schedule_or_errors(service):
    for index, answer in enumerate(("B", "A")):
        pending = question(
            route="exact",
            expected="A",
            question_type="choice",
            qid=f"q{index}",
            practice_only=True,
        )
        service.register_question("path", pending)
        service.grade_interaction(
            "path",
            answer=answer,
            question_id=pending.question_id,
            scheduler=SpacedRepetitionScheduler(),
        )
    progress = service.store.load("path")
    assert [attempt.is_correct for attempt in progress.quiz_attempts] == [False, True]
    assert all(attempt.independent is False for attempt in progress.quiz_attempts)
    assert progress.learning_evidence == [] and progress.error_records == []
    assert progress.repetition_states == {} and progress.review_queue == []
    assert progress.mastery_levels == {} and progress.qualitative_mastery == {}


def test_retry_weakening_only_for_judged_short_answers(service):
    qualities = {}
    for kind in ("choice", "short"):
        progress = learning_progress()
        progress.book_id = kind
        service.save(progress)
        for result in ("incorrect", "correct"):
            service.grade_and_record(
                service.store.load(kind),
                question_id="q1",
                knowledge_point_id="kp1",
                module_id="m1",
                user_answer="x",
                expected_answer="A",
                question_type=kind,
                verdict=Verdict(
                    result=result, confidence=1.0, feedback="Synthetic verdict"
                ).receipt(),
            )
        qualities[kind] = service.store.load(kind).learning_evidence[-1].quality
    assert qualities == {"choice": 1.0, "short": 0.6}


def test_orphan_record_regrade_only_for_bare_labels(service):
    service.grade_and_record(
        service.store.load("path"),
        question_id="q9",
        knowledge_point_id="kp1",
        module_id="m1",
        user_answer="the first letter",
        expected_answer="beta",
        question_type="choice",
    )
    with pytest.raises(MasteryInteractionError, match="void"):
        service.repair_question(
            "path",
            "q9",
            action="correct",
            expected_answer="the first letter",
            reason="Synthetic repair",
        )


def test_judge_payload_carries_retrieval_refs_without_touching_source_evidence():
    pending = PendingQuestion(
        question_id="q1",
        knowledge_point_id="kp1",
        question_type="short",
        expected_answer="k",
        provenance={"source_refs": [{"document_key": "doc-1", "page": 3, "chunk": "c"}]},
    )
    assert LearningService._judge_evidence(pending)["retrieval_refs"] == [
        {"document_key": "doc-1", "page": 3, "chunk": "c"}
    ]
    assert pending.source_evidence == {}
    assert (
        LearningService._judge_evidence(PendingQuestion(question_id="q2", knowledge_point_id="kp1"))
        == {}
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stem", "reference", "route", "expected", "practice_only", "counted"),
    [
        (CHOICE_STEM, "答案 B. SYNTH key", "exact", "B", False, True),
        ("SYNTH 求 3+4 的值。", "7", "numeric", "7", False, True),
        (
            "SYNTH 讨论二次函数图像的性质。",
            "开口向上，对称轴为 x=1。",
            "essay",
            "开口向上，对称轴为 x=1。",
            False,
            False,
        ),
        (
            "SYNTH Prove the statement.",
            "1. Split by parity.",
            "proof",
            "1. Split by parity.",
            False,
            False,
        ),
        ("SYNTH （1）求 a+b；（2）求 a*b。", "7", "essay", "7", False, False),
        ("SYNTH 求 3+4 的值。", "7", "numeric", "7", True, False),
        (CHOICE_STEM, "答案 B. SYNTH key", "exact", "B", True, False),
    ],
)
async def test_existing_exercise_routes_keep_their_scoring_policy(
    service,
    stem,
    reference,
    route,
    expected,
    practice_only,
    counted,
):
    pending = await _pose_question(service, stem, reference, practice_only=practice_only)
    assert pending.grading_profile["route"] == route
    assert pending.provenance.get("practice_only", False) is (not counted)
    if route in {"essay", "proof"}:
        assert pending.grading_profile["answer_surface"] == "markdown"
    card = json.dumps(build_question_card(pending), ensure_ascii=False)
    for forbidden in ("answer_ref", "expected_answer", "provenance", "doc-solutions"):
        assert forbidden not in card
    graded = await first_grade(service, pending, expected, jev=ScriptedJev(essay_response(0.95)))
    progress = service.store.load("path")
    assert graded.question.expected_answer == expected
    if counted:
        assert graded.result["is_correct"] is True
        assert progress.quiz_attempts[-1].exercise_id == pending.provenance["exercise_id"]
        assert progress.quiz_attempts[-1].independent is True
        assert progress.quiz_attempts[-1].elo_delta > 0
    else:
        if route == "proof":
            assert graded.result["result"] == "ungraded"
            assert graded.result["is_correct"] is None
            assert progress.quiz_attempts == []
        else:
            assert graded.result["is_correct"] is True
            assert [attempt.independent for attempt in progress.quiz_attempts] == [False]
            assert progress.quiz_attempts[0].elo_delta is None
        assert progress.mastery_levels == {} and progress.learning_evidence == []


@pytest.mark.asyncio
@pytest.mark.parametrize("expected", ["", "The second option is correct."])
async def test_missing_or_unresolved_choice_key_is_ungraded(service, expected):
    pending = await _pose_question(service, CHOICE_STEM, expected)
    assert pending.grading_profile["gradable"] is False
    graded = await first_grade(service, pending, "A")
    assert graded.result["result"] == "ungraded"
    assert graded.result["is_correct"] is None
    assert service.store.load("path").quiz_attempts == []


@pytest.mark.asyncio
async def test_repeated_exercise_keeps_its_identity_on_attempts(service):
    question_ids = []
    for _ in range(2):
        pending = await _pose_question(service, CHOICE_STEM, "答案 B")
        question_ids.append(pending.question_id)
        await first_grade(service, pending, "B")
    attempts = service.store.load("path").quiz_attempts
    assert len(attempts) == 2
    assert attempts[0].exercise_id.startswith("bx-")
    assert attempts[0].exercise_id == attempts[1].exercise_id
    assert [attempt.question_id for attempt in attempts] == question_ids
    assert question_ids[0] != question_ids[1]


@pytest.mark.asyncio
async def test_ungraded_answer_can_be_replaced_by_another_question(service):
    pending = await _pose_question(service, CHOICE_STEM, "")
    graded = await first_grade(service, pending, "A")
    assert graded.result["result"] == "ungraded" and graded.result["final"] is False
    replacement = await _pose_question(service, CHOICE_STEM, "答案 B")
    service.register_question(
        "path",
        replacement,
        pending_action="replace",
        replace_question_id=pending.question_id,
    )
    assert service.store.get_interaction("path", pending.question_id).status.value == "abandoned"
    assert service.store.get_active_interaction("path").interaction_id == replacement.question_id


def test_current_theta_is_none_until_seeded_and_never_seeds(service):
    progress = service.store.load("path")
    assert service.current_theta(progress, "kp1") is None
    assert progress.theta_seed == {}
    progress.theta_seed["kp1"] = 1234.0
    service.save(progress)
    assert service.current_theta(service.store.load("path"), "kp1") == 1234.0
