"""Stored exercises preserve grading, identity and answer isolation."""

import json
from types import SimpleNamespace

import pytest

from deeptutor.learning.models import PendingQuestion
from deeptutor.learning.question_card import build_question_card
from deeptutor.learning.scheduler import SpacedRepetitionScheduler
from deeptutor.learning.service import LearningService
from deeptutor.learning.storage import LearningStore
from tests._support.learning_progress import learning_progress
from tests.learning.exercise_fakes import single_exercise_picker
from tests.learning.grading_support import ScriptedJev, essay_response, question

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










def test_current_theta_is_none_until_seeded_and_never_seeds(service):
    progress = service.store.load("path")
    assert service.current_theta(progress, "kp1") is None
    assert progress.theta_seed == {}
    progress.theta_seed["kp1"] = 1234.0
    service.save(progress)
    assert service.current_theta(service.store.load("path"), "kp1") == 1234.0
