# Modified by the Gradus project, 2026.
"""Numbered assessments use durable cards, including resuming partial groups."""

import json

import pytest

from deeptutor.capabilities.mastery.loop import MasteryLoopCapability
from deeptutor.core.context import UnifiedContext
from deeptutor.learning.models import (
    KnowledgePoint,
    KnowledgeType,
    LearningModule,
    LearningProgress,
    PendingQuestion,
)
from deeptutor.learning.service import LearningService, MasteryInteractionError
from deeptutor.learning.storage import LearningStore


@pytest.mark.parametrize(
    "text",
    [
        "### 1. Topic\nWhat is alpha?\n\n### 2. Other topic\nWhat is beta?\nAnswer these numbered questions.",
        "**1. First**\nWhat is alpha?\n\n**2. Second**\nWhat is beta?\nVálaszolj számozva.",
        "1. What is alpha?\n2. What is beta?\nAnswer these.",
    ],
)
def test_numbered_prose_is_not_a_reason_to_redirect(text):
    assert (
        MasteryLoopCapability().finish_instruction(
            UnifiedContext(metadata={"mastery_mode": True}), text
        )
        is None
    )


@pytest.mark.parametrize(
    "text",
    [
        "### 1. Why alpha?\nExplanation.\n### 2. Why beta?\nMore explanation.",
        "> ### 1. Topic\n> What is alpha?\n> ### 2. Topic\n> What is beta?\n> Answer these.",
        "```\n### 1. Topic\nWhat is alpha?\n### 2. Topic\nWhat is beta?\nAnswer these.\n```",
        "1. Alpha is useful.\n2. Beta is useful.\nAnswer these later if you want.",
        "### 1. What is alpha?\nVálaszolj számozva.",
    ],
)
def test_teaching_and_quoted_examples_are_not_assessments(text):
    assert (
        MasteryLoopCapability().finish_instruction(
            UnifiedContext(metadata={"mastery_mode": True}), text
        )
        is None
    )


@pytest.fixture
def service(tmp_path):
    svc = LearningService(LearningStore(tmp_path))
    svc.save(
        LearningProgress(
            book_id="path",
            modules=[
                LearningModule(
                    id="m",
                    name="Synthetic module",
                    order=0,
                    knowledge_points=[
                        KnowledgePoint(id=key, name=key, module_id="m", type=KnowledgeType.MEMORY)
                        for key in ["one", "two"]
                    ],
                )
            ],
        )
    )
    parent = PendingQuestion(
        question_id="parent",
        knowledge_point_id="one",
        question_type="group",
        questions=[
            PendingQuestion(
                question_id=key,
                knowledge_point_id=key,
                module_id="m",
                prompt=f"Question {key}?",
                expected_answer="answer",
            )
            for key in ["one", "two"]
        ],
    )
    svc.register_question("path", parent)
    svc.mark_question_awaiting("path", interaction_id="parent")
    return svc


def test_resume_preserves_partial_answers_results_and_credit(service):
    service.grade_interaction("path", answer="", question_id="parent", answers={"one": "answer"})
    before = service.store.load("path").model_dump()
    saved = service.store.get_active_interaction("path").model_dump()
    progress, interaction, created = service.register_question(
        "path",
        None,
        pending_action="resume",
        resume_question_id="parent",
    )
    assert not created
    assert interaction.model_dump() == saved
    assert progress.model_dump() == before


@pytest.mark.parametrize("question_id", ["", "unknown", "one"])
def test_resume_rejects_noncurrent_parent_without_mutation(service, question_id):
    before = service.store.load("path").model_dump()
    with pytest.raises(MasteryInteractionError):
        service.register_question(
            "path", None, pending_action="resume", resume_question_id=question_id
        )
    assert service.store.load("path").model_dump() == before


def test_resume_rejects_answered_group_until_grade_finishes(service):
    service.record_question_answer(
        "path", "", interaction_id="parent", answers={"one": "answer", "two": "answer"}
    )
    before = service.store.load("path").model_dump()
    with pytest.raises(MasteryInteractionError):
        service.register_question(
            "path", None, pending_action="resume", resume_question_id="parent"
        )
    assert service.store.load("path").model_dump() == before


def test_resume_rejects_committed_partial_answer_until_grade_finishes(service):
    service.record_question_answer("path", "", interaction_id="parent", answers={"one": "answer"})
    before = service.store.load("path").model_dump()
    with pytest.raises(MasteryInteractionError, match="Grade the committed"):
        service.register_question(
            "path", None, pending_action="resume", resume_question_id="parent"
        )
    assert service.store.load("path").model_dump() == before
