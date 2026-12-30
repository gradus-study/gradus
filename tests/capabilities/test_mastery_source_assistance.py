# Modified by the Gradus project, 2026.
"""Public source exposure assists its assessment attempt, not future learning."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from deeptutor.learning import lesson_evidence
from deeptutor.learning.book_exercise import BookExercisePicker
from deeptutor.learning.models import (
    KnowledgePoint,
    KnowledgeType,
    LearningModule,
    LearningProgress,
    PendingQuestion,
)
from deeptutor.learning.pending import public_pending_question
from deeptutor.learning.scheduler import SpacedRepetitionScheduler
from deeptutor.learning.service import LearningService, MasteryInteractionError
from deeptutor.learning.storage import LearningStore
from deeptutor.services.rag import source_pages
from tests.learning.exercise_fakes import (
    ChoiceJev,
    FakeIndex,
    FakeSources,
    problem,
)
from tests.learning.exercise_fakes import source as exercise_source


def source(page=0, *, document="material.pdf", digest="a" * 64, kb="synthetic-kb"):
    return {
        "source_ref": {
            "kb_ref": kb,
            "document_key": document,
            "source_digest": digest,
            "page_index": page,
        }
    }


def question(key="one", page=0):
    return PendingQuestion(
        question_id=key,
        knowledge_point_id=key,
        module_id="m",
        prompt=f"Question {key}?",
        question_type="choice",
        expected_answer="A",
        options=[{"label": "A", "body": "alpha"}, {"label": "B", "body": "beta"}],
        source_evidence={"sources": [{"ref": source(page)["source_ref"]}]},
    )


def book_question(
    *,
    document="material.pdf",
    answer_page=4,
    practice_only=False,
):
    """A real book-exercise card produced by the picker, never a hand-built one."""
    src = exercise_source(
        document_key=document,
        solution_kb_name="",
        solution_document_key="",
        include_answers=True,
        answer_pages=((answer_page, answer_page),),
    )
    index = FakeIndex().add(
        src,
        [("1", "第1章 SYNTH", "ok")],
        {
            "1": [
                problem(
                    "6", "6. SYNTH-BOOK-ANSWER 求 3+4 的值。", answer="7", answer_page=answer_page
                )
            ]
        },
    )
    picker = BookExercisePicker(
        jev=ChoiceJev(),
        knowledge_bases=("kb-a",),
        exercise_sources=FakeSources([src]),
        index=index,
    )
    return asyncio.run(
        picker.pose(
            request=SimpleNamespace(
                question_type="",
                practice_only=practice_only,
                source_refs=[],
                source_policy=None,
                requirements="SYNTH",
            ),
            knowledge_point=SimpleNamespace(id="one", name="one"),
            module_id="m",
            goal="SYNTH",
            chapter="第1章",
        )
    )


@pytest.fixture
def service(tmp_path, monkeypatch):
    svc = LearningService(LearningStore(tmp_path))
    svc.save(
        LearningProgress(
            book_id="p",
            modules=[
                LearningModule(
                    id="m",
                    name="Synthetic module",
                    order=0,
                    knowledge_points=[
                        KnowledgePoint(id=key, name=key, module_id="m", type=KnowledgeType.MEMORY)
                        for key in ("one", "two")
                    ],
                )
            ],
            knowledge_types={"one": KnowledgeType.MEMORY, "two": KnowledgeType.MEMORY},
        )
    )
    monkeypatch.setattr(
        lesson_evidence,
        "question_snapshot",
        lambda _s, _p, key: {"sources": [{"ref": source(0 if key == "one" else 1)["source_ref"]}]},
    )
    monkeypatch.setattr(lesson_evidence, "validate_evidence", lambda *_a, **_kw: None)
    monkeypatch.setattr(source_pages, "resolve_source", lambda _ref: tmp_path / "material.pdf")
    return svc










def test_duplicate_publication_keeps_one_durable_receipt(service):
    for _ in range(2):
        service.present_sources("p", [source()], "teaching", session_id="s", turn_id="t")
    assert len(service.store.load("p").source_exposures) == 1




@pytest.mark.parametrize(
    "sources",
    [[{}], [{"source_ref": None}], [{"source_ref": {"kb_ref": "kb"}}]],
    ids=["missing", "null", "partial"],
)
def test_malformed_page_reference_is_refused_before_resolution(service, monkeypatch, sources):
    def unexpected(_ref):
        raise AssertionError("a malformed reference must not be resolved")

    monkeypatch.setattr(source_pages, "resolve_source", unexpected)
    before = service.store.load("p").model_dump()
    with pytest.raises(
        MasteryInteractionError, match="^Presentation requires an exact verified source page$"
    ):
        service.present_sources("p", sources, "teaching")
    assert service.store.load("p").model_dump() == before


def test_source_access_failure_does_not_record_publication(service, monkeypatch):
    def revoked(_ref):
        raise source_pages.SourcePageError("Synthetic revoked source")

    monkeypatch.setattr(source_pages, "resolve_source", revoked)
    before = service.store.load("p").model_dump()
    with pytest.raises(ValueError):
        service.present_sources("p", [source()], "teaching")
    assert service.store.load("p").model_dump() == before
