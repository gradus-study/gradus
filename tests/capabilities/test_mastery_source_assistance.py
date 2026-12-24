# Modified by the Gradus project, 2026.
"""Public source exposure assists its assessment attempt, not future learning."""

import asyncio
import json
import logging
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


def test_public_source_before_question_remains_assisted_after_reload(service):
    service.present_sources("p", [source()], "teaching", session_id="s", turn_id="t")
    service = LearningService(LearningStore(service.store._root))
    _, pending, _ = service.register_question("p", question(), session_id="s", turn_id="t")
    progress, graded, _ = service.grade_interaction(
        "p", question_id="one", answer="A", scheduler=SpacedRepetitionScheduler()
    )
    assert progress.quiz_attempts[0].independent is False
    assert graded.result["independent"] is False
    # Assisted attempts do not count, so θ stays at its 1000 seed.
    assert progress.mastery_theta["one"] == pytest.approx(1000.0)
    assert progress.mastery_levels["one"] == pytest.approx(0.26666666666666666)
    assert progress.learning_evidence[0].hints_used >= 1
    assert progress.learning_evidence[0].quality <= 0.6
    assert "assistance_used" not in json.dumps(public_pending_question(pending.question).to_dict())
    assert "source_evidence" not in json.dumps(graded.result)


def test_unexposed_source_still_earns_independent_credit(service):
    service.present_sources("p", [source(4)], "teaching", session_id="s", turn_id="t")
    service.register_question("p", question(), session_id="s", turn_id="t")
    progress, graded, _ = service.grade_interaction("p", question_id="one", answer="A")
    assert progress.quiz_attempts[0].independent is True
    assert graded.result["independent"] is True
    assert progress.learning_evidence[0].quality == 1


def test_group_assistance_is_per_leaf_and_survives_correction_replay(service):
    service.present_sources("p", [source()], "teaching", session_id="s", turn_id="t")
    service.register_question(
        "p",
        PendingQuestion(
            question_id="group",
            knowledge_point_id="one",
            question_type="group",
            questions=[question(), question("two", 1)],
        ),
        session_id="s",
        turn_id="t",
    )
    progress, graded, _ = service.grade_interaction(
        "p", question_id="group", answer="", answers={"one": "B", "two": "A"}
    )
    assert [a.independent for a in progress.quiz_attempts] == [False, True]
    service.repair_question(
        "p", "one", action="correct", expected_answer="B", reason="Synthetic correction"
    )
    progress, replay, replayed = service.grade_interaction("p", question_id="group", answer="")
    assert replayed
    assert [a.independent for a in progress.quiz_attempts] == [False, True]
    assert [row["independent"] for row in replay.result["results"]] == [False, True]
    assert progress.learning_evidence[0].quality <= 0.6
    assert progress.mastery_theta["one"] == pytest.approx(1000.0)
    assert progress.mastery_levels["one"] == pytest.approx(0.26666666666666666)
    assert len(progress.quiz_attempts) == 2


def test_unrelated_teaching_image_allowed_while_question_pending(service):
    service.register_question("p", question())
    assert service.present_sources("p", [source(5)], "teaching")
    progress, _, _ = service.grade_interaction("p", question_id="one", answer="A")
    assert progress.quiz_attempts[0].independent


def test_partial_group_can_reveal_page_and_preserves_independent_sibling(service):
    service.register_question(
        "p",
        PendingQuestion(
            question_id="group",
            knowledge_point_id="one",
            question_type="group",
            questions=[question(), question("two", 1)],
        ),
        session_id="s",
        turn_id="question",
    )
    service.grade_interaction("p", question_id="group", answer="", answers={"one": "A"})
    assert service.present_sources("p", [source()], "reveal", session_id="s", turn_id="reveal")
    service.grade_interaction("p", question_id="group", answer="", answers={"two": "A"})
    progress = service.store.load("p")
    assert len(progress.source_exposures) == 1
    assert len(progress.quiz_attempts) == 2
    assert all(a.independent for a in progress.quiz_attempts)


def test_duplicate_publication_keeps_one_durable_receipt(service):
    for _ in range(2):
        service.present_sources("p", [source()], "teaching", session_id="s", turn_id="t")
    assert len(service.store.load("p").source_exposures) == 1


@pytest.mark.parametrize("document", ["./material.pdf", r".\material.pdf"])
def test_alias_source_paths_are_deduplicated_after_normalization(service, document):
    service.present_sources(
        "p",
        [source(document=document)],
        "teaching",
        session_id="s",
        turn_id="t",
    )
    service.register_question("p", question(), session_id="s", turn_id="t")
    progress, _, _ = service.grade_interaction("p", question_id="one", answer="A")
    assert progress.quiz_attempts[0].independent is False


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


@pytest.mark.parametrize("session_id,turn_id", [("s", "later"), ("new-session", "t")])
def test_previous_teaching_does_not_contaminate_new_assessment(service, session_id, turn_id):
    service.present_sources("p", [source()], "teaching", session_id="s", turn_id="t")
    service.register_question("p", question(), session_id=session_id, turn_id=turn_id)
    progress, graded, _ = service.grade_interaction("p", question_id="one", answer="A")
    assert progress.quiz_attempts[0].independent is True
    assert graded.result["independent"] is True
    assert progress.learning_evidence[0].hints_used == 0
    assert progress.learning_evidence[0].quality == 1


def test_repeated_page_presentation_has_a_receipt_for_each_native_turn(service):
    service.present_sources("p", [source()], "teaching", session_id="s", turn_id="old")
    service.present_sources("p", [source()], "teaching", session_id="s", turn_id="now")
    assert len(service.store.load("p").source_exposures) == 2
    service.register_question("p", question(), session_id="s", turn_id="now")
    progress, _, _ = service.grade_interaction("p", question_id="one", answer="A")
    assert progress.quiz_attempts[0].independent is False


@pytest.mark.parametrize("receipt_session,independent", [("s", False), ("other", True)])
def test_later_public_receipt_applies_only_to_same_pending_attempt_session(
    service, receipt_session, independent
):
    _, interaction, _ = service.register_question(
        "p", question(), session_id="s", turn_id="question"
    )

    # Model an already delivered server receipt, not a caller assistance flag.
    def record_exposure(tx):
        tx.progress.source_exposures.append(
            {
                **source(),
                "purpose": "teaching",
                "session_id": receipt_session,
                "turn_id": "later",
                "created_at": interaction.question.created_at + 1,
            }
        )
        tx.touch()

    service.store.mutate("p", record_exposure)
    service = LearningService(LearningStore(service.store._root))
    progress, graded, _ = service.grade_interaction("p", question_id="one", answer="A")
    assert progress.quiz_attempts[0].independent is independent
    assert graded.result["independent"] is independent
