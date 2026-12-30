# Modified by the Gradus project, 2026.
"""One durable parent, independently graded leaves, no answer-key projection."""

import asyncio
import json

from pydantic import ValidationError
import pytest

from deeptutor.learning.models import (
    InteractionStatus,
    KnowledgePoint,
    KnowledgeType,
    LearningModule,
    LearningProgress,
    PendingQuestion,
)
from deeptutor.learning.pending import public_pending_question
from deeptutor.learning.question_card import build_question_card
from deeptutor.learning.service import LearningService, MasteryInteractionError
from deeptutor.learning.storage import LearningStore


class _StubJudge:
    """Semantic-judge stand-in: a fixed verdict per (stored key, learner answer)."""

    def __init__(self, verdicts):
        self.verdicts = verdicts
        self.calls = 0

    async def __call__(self, _config, items):
        from deeptutor.learning.semantic_assessment import Verdict

        self.calls += 1
        return {
            item["question_id"]: Verdict(
                result=self.verdicts[(item["expected_answer"], item["answer"])],
                confidence=1.0,
                feedback="stub judge",
            )
            for item in items
        }


_VERDICTS = {
    ("alpha", "alpha"): "correct",
    ("beta", "beta"): "correct",
    ("alpha", "wrong"): "incorrect",
    ("beta", "wrong"): "incorrect",
    ("wrong", "wrong"): "correct",
}


@pytest.fixture
def judge(monkeypatch):
    """Short answers are graded only through the semantic judge."""
    from deeptutor.learning import semantic_assessment

    stub = _StubJudge(_VERDICTS)
    monkeypatch.setattr(semantic_assessment, "judge_answers", stub)
    return stub


def _semantic(svc, *args, **kwargs):
    return asyncio.run(svc.grade_interaction_semantic(*args, **kwargs))


def leaf(question_id="q1", kp_id="kp1", expected="alpha"):
    return PendingQuestion(
        question_id=question_id,
        knowledge_point_id=kp_id,
        module_id="m",
        prompt="Name this.",
        expected_answer=expected,
        explanation="PRIVATE explanation",
    )


def group():
    return PendingQuestion(
        question_id="g",
        knowledge_point_id="kp1",
        module_id="m",
        prompt="Two questions",
        question_type="group",
        questions=[leaf(), leaf("q2", "kp2", "beta")],
    )


@pytest.fixture
def service(tmp_path):
    svc = LearningService(LearningStore(tmp_path))
    svc.save(
        LearningProgress(
            book_id="p",
            modules=[
                LearningModule(
                    id="m",
                    name="Module",
                    order=0,
                    knowledge_points=[
                        KnowledgePoint(id=kp, name=kp, type=KnowledgeType.MEMORY, module_id="m")
                        for kp in ["kp1", "kp2"]
                    ],
                )
            ],
        )
    )
    return svc






















@pytest.mark.parametrize(
    "questions", [[leaf()], [leaf(), leaf()], [leaf(str(i)) for i in range(5)]]
)
def test_invalid_group_shape_rejected(questions):
    with pytest.raises(ValidationError):
        PendingQuestion(
            question_id="g", knowledge_point_id="kp1", question_type="group", questions=questions
        )




def test_group_rejects_duplicated_question_for_same_objective():
    with pytest.raises(ValidationError, match="distinct questions"):
        PendingQuestion(
            question_id="g",
            knowledge_point_id="kp1",
            question_type="group",
            questions=[leaf(), leaf("different-id")],
        )
