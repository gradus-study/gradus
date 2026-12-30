# Modified by the Gradus project, 2026.
"""Tests for semantic interaction persistence."""

import pytest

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


