# Modified by the Gradus project, 2026.
"""One durable parent, independently graded leaves, no answer-key projection."""


from pydantic import ValidationError
import pytest

from deeptutor.learning.models import (
    PendingQuestion,
)




_VERDICTS = {
    ("alpha", "alpha"): "correct",
    ("beta", "beta"): "correct",
    ("alpha", "wrong"): "incorrect",
    ("beta", "wrong"): "incorrect",
    ("wrong", "wrong"): "correct",
}






def leaf(question_id="q1", kp_id="kp1", expected="alpha"):
    return PendingQuestion(
        question_id=question_id,
        knowledge_point_id=kp_id,
        module_id="m",
        prompt="Name this.",
        expected_answer=expected,
        explanation="PRIVATE explanation",
    )


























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
