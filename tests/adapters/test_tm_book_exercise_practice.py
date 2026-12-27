"""Tm-service practice is posed from a book exercise and the answer never leaves the server.

Synthetic fixtures only: an in-memory exercise index, a fake JEV, a temporary learning store. No network, no real
data.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import json

import pytest

from deeptutor.adapters.tm_service.practice import PracticeCardPoser, PracticeRequest
from deeptutor.adapters.tm_service.snapshot import MasterySnapshotBuilder
from deeptutor.learning.book_exercise import (
    BookExercisePicker,
    BookExerciseUnavailable,
    QuestionBankExerciseIndex,
    QuestionBankExerciseSources,
)
from deeptutor.learning.models import (
    KnowledgeKind,
    KnowledgePoint,
    KnowledgeType,
    KnowledgeWeight,
    LearningModule,
    LearningProgress,
    TopicMetadata,
    TopicSource,
    TopicSourceKind,
)
from deeptutor.learning.question_card import QUESTION_CARD_KEY
from deeptutor.learning.service import LearningService
from deeptutor.learning.storage import LearningStore
from tests.learning.exercise_fakes import (
    ChoiceJev,
    FakeIndex,
    FakeSources,
    problem,
    single_exercise_picker,
)

EXERCISE = "SYNTH-EX-LEAK 求 f(x)=x^2 在 x=3 处的值。"
ANSWER = "SYNTH-ANSWER-9Z"


def _picker(jev: ChoiceJev | None = None) -> BookExercisePicker:
    return single_exercise_picker(EXERCISE, ANSWER, level=3, jev=jev)


class _Jobs:
    def __init__(self) -> None:
        self.scheduled: list[str] = []

    def schedule(self, source_id: str) -> bool:
        self.scheduled.append(source_id)
        return True


def _wire_production(monkeypatch, sources: FakeSources | None = None, index: FakeIndex | None = None):
    """Patch the production readers to synthetic ones: no question bank, no library, no rebuild job."""
    from deeptutor.learning import exercise_index

    sources = sources or FakeSources()
    index = index or FakeIndex().add(
        sources.sources[0], [("1", "第1章 SYNTH", "ok")], {"1": [problem("1", EXERCISE, answer=ANSWER)]}
    )
    jobs = _Jobs()
    monkeypatch.setattr(QuestionBankExerciseSources, "read", lambda self, kb_names: sources.read(kb_names))
    monkeypatch.setattr(QuestionBankExerciseIndex, "index", lambda self, ids: index.index(ids))
    monkeypatch.setattr(QuestionBankExerciseIndex, "problems", lambda self, sid, key: index.problems(sid, key))
    monkeypatch.setattr(exercise_index.FulltextIndexBookText, "fingerprint", lambda self, kb, doc: None)
    monkeypatch.setattr(exercise_index.ExerciseIndexJobs, "process", classmethod(lambda cls: jobs))
    return sources, index, jobs


class _Stream:
    def __init__(self) -> None:
        self.events = []

    async def emit(self, event) -> None:
        self.events.append(event)


def _progress() -> LearningProgress:
    progress = LearningProgress(book_id="path1", name="SYNTH 函数")
    progress.modules = [
        LearningModule(
            id="m1",
            name="SYNTH 模块",
            order=0,
            knowledge_points=[
                KnowledgePoint(
                    id="kp1",
                    name="二次函数的定义",
                    type=KnowledgeType.MEMORY,
                    module_id="m1",
                    kind=KnowledgeKind.CONCEPT,
                    weight=KnowledgeWeight.NORMAL,
                )
            ],
        )
    ]
    progress.knowledge_types["kp1"] = KnowledgeType.MEMORY
    return progress


def _service(tmp_path) -> LearningService:
    service = LearningService(LearningStore(root=tmp_path))
    service.save(_progress())
    return service


def _request(**overrides) -> PracticeRequest:
    payload = {
        "knowledge_point": "二次函数的定义",
        "knowledge_point_id": "kp1",
        "question_type": "short",
        "difficulty": "medium",
        "requirements": "SYNTH practice requirements",
        "source_refs": [{"document_key": "doc-book", "page": 31}],
        "source_policy": {"allow_exam_questions": False},
        "practice_only": False,
    }
    payload.update(overrides)
    return PracticeRequest.parse(payload, partial_response=False)


class _YesJev:
    """A synthetic JEV that accepts every rubric point (the essay and proof routes ask one noul per point)."""

    async def __call__(self, body: dict) -> dict:
        return {"answers": {key: {"noul": 0.95, "score": 4} for key in body.get("questions", {})}}


def _grade_card(service, answer, question_id, *, jev=None):
    """Grade a posed book-exercise card the way the mastery turn does: its own route, then the service commit."""
    from deeptutor.learning.grader import Grader
    from deeptutor.learning.lesson_evidence import objective_fingerprint
    from deeptutor.learning.semantic_assessment import fingerprint

    service.record_question_answer("path1", answer, interaction_id=question_id)
    interaction = service.store.get_interaction("path1", question_id)
    progress = service.store.load("path1")
    assessment_state = fingerprint(interaction.model_dump())
    objective_state = objective_fingerprint(progress, interaction.question.knowledge_point_id)
    outcome = asyncio.run(Grader(jev_client=jev).grade(interaction.question, answer)).to_dict()
    return service.grade_book_exercise_interaction(
        "path1",
        question_id=question_id,
        answer=answer,
        outcome=outcome,
        assessment_state=assessment_state,
        objective_state=objective_state,
    )


class FakePicker:
    def __init__(self, *, error: BookExerciseUnavailable | None = None) -> None:
        self.error = error

    async def pose(self, **_kwargs):
        if self.error is not None:
            raise self.error
        raise AssertionError("this fake only models the unavailable path")


class TestBookExercisePractice:
    def test_poses_a_registered_card_without_leaking_the_answer(self, tmp_path):
        service = _service(tmp_path)
        stream = _Stream()
        poser = PracticeCardPoser(
            stream=stream,
            metadata={"mastery_mode": True, "mastery_path_id": "path1", "language": "en"},
            session_id="s",
            turn_id="t",
            service=service,
            picker=_picker(),
            knowledge_bases=("kb-a",),
        )

        card = asyncio.run(poser.pose(_request()))

        assert card is not None
        assert EXERCISE in card["prompt"]
        assert card["objective"] == {"id": "kp1", "name": "二次函数的定义"}
        assert card["difficulty"] == "3"
        assert card["source"]["source_type"] == "book_exercise"
        assert card["question_type"] == "short"

        interaction = service.store.get_active_interaction("path1")
        assert interaction is not None
        assert interaction.question.expected_answer == ANSWER
        assert interaction.question.provenance["source_type"] == "book_exercise"
        assert interaction.question.provenance["difficulty_source"] == "jev"
        assert interaction.question.provenance["answer_ref"] == {
            "document_key": "doc-solutions",
            "page": 5,
        }

        emitted = json.dumps(
            {"card": card, "events": [event.to_dict() for event in stream.events]},
            ensure_ascii=False,
            default=str,
        )
        assert ANSWER not in emitted
        assert "expected_answer" not in emitted
        assert any(
            QUESTION_CARD_KEY in (event.metadata or {}).get("tool_metadata", {})
            for event in stream.events
        )

    def test_no_exercise_gets_the_unavailable_notice_and_no_card(self, tmp_path):
        service = _service(tmp_path)
        stream = _Stream()
        poser = PracticeCardPoser(
            stream=stream,
            metadata={"mastery_mode": True, "mastery_path_id": "path1", "language": "en"},
            session_id="s",
            turn_id="t",
            service=service,
            picker=FakePicker(error=BookExerciseUnavailable("no_candidates")),
            knowledge_bases=("kb-a",),
        )

        assert asyncio.run(poser.pose(_request())) is None
        assert service.store.get_active_interaction("path1") is None
        assert len(stream.events) == 1
        assert stream.events[0].type.value == "content"
        assert "No suitable book exercise" in stream.events[0].content
        assert stream.events[0].metadata["reason"] == "practice_unavailable"

    def test_choice_request_poses_a_choice_card(self, tmp_path):
        stream = _Stream()
        poser = _poser(
            tmp_path,
            stream,
            picker=_single_exercise_picker(CHOICE_EXERCISE, CHOICE_ANSWER, "SYNTH-EX-CHOICE"),
        )

        card = asyncio.run(poser.pose(_request(question_type="choice")))

        assert card is not None
        assert card["question_type"] == "choice"
        assert [option["label"] for option in card["options"]] == ["A", "B", "C"]
        assert "SYNTH-ANSWER-CHOICE" not in card["prompt"]

    def test_choice_request_without_a_choice_exercise_is_unavailable(self, tmp_path):
        service = _service(tmp_path)
        stream = _Stream()
        poser = PracticeCardPoser(
            stream=stream,
            metadata={"mastery_mode": True, "mastery_path_id": "path1", "language": "en"},
            session_id="s",
            turn_id="t",
            service=service,
            picker=_single_exercise_picker(EXERCISE, ANSWER, "SYNTH-EX-LEAK"),
            knowledge_bases=("kb-a",),
        )

        assert asyncio.run(poser.pose(_request(question_type="choice"))) is None
        assert service.store.get_active_interaction("path1") is None
        assert stream.events[0].metadata["reason"] == "practice_unavailable"

    def test_group_request_is_unavailable_for_a_single_exercise(self, tmp_path):
        service = _service(tmp_path)
        stream = _Stream()
        poser = PracticeCardPoser(
            stream=stream,
            metadata={"mastery_mode": True, "mastery_path_id": "path1", "language": "en"},
            session_id="s",
            turn_id="t",
            service=service,
            picker=_picker(),
            knowledge_bases=("kb-a",),
        )

        assert asyncio.run(poser.pose(_request(question_type="group"))) is None
        assert service.store.get_active_interaction("path1") is None
        assert stream.events[0].metadata["reason"] == "practice_unavailable"

    def test_unavailable_notice_is_localised(self, tmp_path):
        service = _service(tmp_path)
        stream = _Stream()
        poser = PracticeCardPoser(
            stream=stream,
            metadata={"mastery_mode": True, "mastery_path_id": "path1", "language": "zh"},
            session_id="s",
            turn_id="t",
            service=service,
            picker=FakePicker(error=BookExerciseUnavailable("no_exercise")),
            knowledge_bases=("kb-a",),
        )

        assert asyncio.run(poser.pose(_request())) is None
        assert "本节暂时找不到合适的课本习题" in stream.events[0].content

    def test_practice_only_card_is_registered_and_carries_no_answer_key(self, tmp_path):
        """No answer found: the exercise is still posed, marked practice-only, and not scored."""
        service = _service(tmp_path)
        stream = _Stream()
        picker = single_exercise_picker(EXERCISE, "", level=2)
        poser = PracticeCardPoser(
            stream=stream,
            metadata={"mastery_mode": True, "mastery_path_id": "path1", "language": "en"},
            session_id="s",
            turn_id="t",
            service=service,
            picker=picker,
            knowledge_bases=("kb-a",),
        )

        card = asyncio.run(poser.pose(_request()))

        assert card is not None
        interaction = service.store.get_active_interaction("path1")
        assert interaction.question.expected_answer == ""
        assert interaction.question.provenance["practice_only"] is True
        assert ANSWER not in json.dumps(
            [event.to_dict() for event in stream.events], ensure_ascii=False, default=str
        )

    def test_without_a_jev_client_practice_reports_unavailable(self, tmp_path, monkeypatch):
        """An unconfigured judge cannot choose a chapter, so nothing is read or posed."""
        from deeptutor.learning import fill_blank_jev

        monkeypatch.setattr(fill_blank_jev, "default_client", lambda: None)
        sources, index, _jobs = _wire_production(monkeypatch)
        service = _service(tmp_path)
        stream = _Stream()
        poser = PracticeCardPoser(
            stream=stream,
            metadata={"mastery_mode": True, "mastery_path_id": "path1", "language": "en"},
            session_id="s",
            turn_id="t",
            service=service,
            knowledge_bases=("kb-a",),
        )

        assert asyncio.run(poser.pose(_request())) is None
        assert sources.calls == [] and index.problem_reads == []
        assert stream.events[0].metadata["reason"] == "practice_unavailable"


def _pdf_topic(service: LearningService, *, lesson_evidence: dict | None = None) -> None:
    """A topic that selects a PDF page: the ordinary lesson-evidence gate applies to it."""
    progress = service.store.load("path1")
    progress.modules[0].knowledge_points[0].topic_source_ids = ["src-pdf"]
    if lesson_evidence is not None:
        progress.lesson_evidence["kp1"] = lesson_evidence
    service.save(progress)
    service.store.put_topic(
        TopicMetadata(path_id="path1", goal="SYNTH course goal"),
        [
            TopicSource(
                id="src-pdf",
                kind=TopicSourceKind.FILE,
                source_id="src-pdf",
                label="SYNTH book",
                metadata={"kb_name": "kb-a", "path": "doc-book.pdf"},
            )
        ],
    )


def _poser(tmp_path, stream, *, picker) -> PracticeCardPoser:
    service = _service(tmp_path)
    return PracticeCardPoser(
        stream=stream,
        metadata={"mastery_mode": True, "mastery_path_id": "path1", "language": "en"},
        session_id="s",
        turn_id="t",
        service=service,
        picker=picker,
        knowledge_bases=("kb-a",),
    )


class TestBookExerciseBinding:
    """A book exercise is its own source, so a PDF topic is not blocked by lesson evidence."""

    def test_poses_with_a_pdf_topic_and_no_lesson_evidence(self, tmp_path):
        stream = _Stream()
        poser = _poser(tmp_path, stream, picker=_picker())
        _pdf_topic(poser._service)

        card = asyncio.run(poser.pose(_request()))

        assert card is not None
        assert EXERCISE in card["prompt"]
        interaction = poser._service.store.get_active_interaction("path1")
        assert interaction is not None
        assert interaction.question.source_evidence == {}

    def test_poses_with_a_pdf_topic_and_stale_lesson_evidence(self, tmp_path):
        stream = _Stream()
        poser = _poser(tmp_path, stream, picker=_picker())
        _pdf_topic(poser._service, lesson_evidence={"status": "stale", "sources": []})

        card = asyncio.run(poser.pose(_request()))

        assert card is not None
        assert EXERCISE in card["prompt"]

    def test_poses_with_a_pdf_topic_and_ready_lesson_evidence_that_would_not_bind(
        self, tmp_path
    ):
        """Ready evidence from a lesson packet is still skipped: the exercise chunk is the source."""
        stream = _Stream()
        poser = _poser(tmp_path, stream, picker=_picker())
        _pdf_topic(
            poser._service,
            lesson_evidence={
                "status": "ready",
                "schema_version": 1,
                "objective_fingerprint": "SYNTH-nonexistent-fingerprint",
                "sources": [{"id": "src-pdf", "excerpt": "SYNTH lesson text without the exercise"}],
            },
        )

        card = asyncio.run(poser.pose(_request()))

        assert card is not None
        assert EXERCISE in card["prompt"]
        interaction = poser._service.store.get_active_interaction("path1")
        assert interaction is not None
        assert interaction.question.source_evidence == {}


CHOICE_EXERCISE = "习题 1 SYNTH-EX-CHOICE 选择正确的选项\nA. 甲\nB. 乙\nC. 丙"
CHOICE_ANSWER = "答案 B. SYNTH-ANSWER-CHOICE 因为乙成立"
NUMERIC_EXERCISE = "习题 2 SYNTH-EX-NUM 求 3+4 的值。"
NUMERIC_ANSWER = "答案 7"
ESSAY_EXERCISE = "习题 3 SYNTH-EX-ESSAY 讨论二次函数图像的性质。"
ESSAY_ANSWER = "答案 SYNTH-ANSWER-ESSAY 开口向上，对称轴为 x=1。"


def _single_exercise_picker(exercise: str, answer: str, marker: str) -> BookExercisePicker:
    return single_exercise_picker(exercise, answer, level=3)


def _card_prompt(poser: PracticeCardPoser, request: PracticeRequest) -> str:
    card = asyncio.run(poser.pose(request))
    assert card is not None
    return card["question_id"], card["prompt"]


class TestEndToEndGrading:
    """Pose -> answer -> the route's own grader, through the real service."""

    def test_choice_letter_key_grades_against_the_option_label(self, tmp_path):
        stream = _Stream()
        poser = _poser(
            tmp_path, stream,
            picker=_single_exercise_picker(CHOICE_EXERCISE, CHOICE_ANSWER, "SYNTH-EX-CHOICE"),
        )
        question_id, prompt = _card_prompt(poser, _request(question_type="choice"))

        assert "SYNTH-ANSWER-CHOICE" not in prompt
        progress, interaction, _replayed = _grade_card(poser._service, "B", question_id)
        assert interaction.result["is_correct"] is True
        assert interaction.question.expected_answer == "B"
        assert progress.quiz_attempts[-1].exercise_id == interaction.question.provenance[
            "exercise_id"
        ]

    def test_numeric_route_grades_deterministically(self, tmp_path, monkeypatch):
        from deeptutor.learning import fill_blank

        monkeypatch.setattr(
            fill_blank,
            "decide",
            lambda standards, answer, require_form=False: fill_blank.Decision(
                verdict="correct" if answer.strip() == standards[0] else "incorrect",
                reason=None,
                feedback="SYNTH numeric check",
            ),
        )
        stream = _Stream()
        poser = _poser(
            tmp_path, stream,
            picker=_single_exercise_picker(NUMERIC_EXERCISE, NUMERIC_ANSWER, "SYNTH-EX-NUM"),
        )
        question_id, prompt = _card_prompt(poser, _request())

        assert "7" not in prompt
        interaction_question = poser._service.store.get_active_interaction(
            "path1"
        ).question
        assert interaction_question.grading_profile["route"] == "numeric"
        _progress_obj, interaction, _replayed = _grade_card(poser._service, "7", question_id)
        assert interaction.result["is_correct"] is True

    def test_essay_route_uses_the_markdown_surface_and_the_semantic_judge(
        self, tmp_path, monkeypatch
    ):
        from deeptutor.learning import semantic_assessment

        async def judge(config, items):
            return {
                item["question_id"]: semantic_assessment.Verdict(
                    result="correct", confidence=0.95, feedback="SYNTH essay accepted"
                )
                for item in items
            }

        monkeypatch.setattr(semantic_assessment, "judge_answers", judge)
        stream = _Stream()
        poser = _poser(
            tmp_path, stream,
            picker=_single_exercise_picker(ESSAY_EXERCISE, ESSAY_ANSWER, "SYNTH-EX-ESSAY"),
        )
        question_id, prompt = _card_prompt(poser, _request())

        assert "SYNTH-ANSWER-ESSAY" not in prompt
        question = poser._service.store.get_active_interaction("path1").question
        assert question.grading_profile["route"] == "essay"
        assert question.grading_profile["answer_surface"] == "markdown"
        _progress_obj, interaction, _replayed = _grade_card(
            poser._service, "图像开口向上，对称轴是 x=1。", question_id, jev=_YesJev()
        )
        assert interaction.result["is_correct"] is True

    def test_practice_only_request_with_an_answer_never_changes_mastery(self, tmp_path):
        stream = _Stream()
        poser = _poser(
            tmp_path, stream,
            picker=_single_exercise_picker(CHOICE_EXERCISE, CHOICE_ANSWER, "SYNTH-EX-CHOICE"),
        )
        question_id, _prompt = _card_prompt(
            poser, _request(question_type="choice", practice_only=True)
        )

        question = poser._service.store.get_active_interaction("path1").question
        assert question.expected_answer == "B"
        assert question.provenance["practice_only"] is True

        progress, interaction, _replayed = _grade_card(poser._service, "B", question_id)
        assert interaction.result["is_correct"] is True
        assert progress.mastery_levels == {}
        assert progress.learning_evidence == []
        assert progress.quiz_attempts[-1].independent is False

    def test_missing_answer_is_graded_ungraded_not_incorrect(self, tmp_path):
        stream = _Stream()
        picker = single_exercise_picker(CHOICE_EXERCISE, "", level=3)
        poser = _poser(tmp_path, stream, picker=picker)
        question_id, _prompt = _card_prompt(poser, _request(question_type="choice"))

        question = poser._service.store.get_active_interaction("path1").question
        assert question.expected_answer == ""
        assert question.grading_profile["gradable"] is False

        progress, interaction, _replayed = _grade_card(poser._service, "A", question_id)
        assert interaction.result["result"] == "ungraded"
        assert interaction.result["is_correct"] is None
        assert progress.quiz_attempts == []

    def test_unresolved_choice_key_is_graded_ungraded_not_incorrect(self, tmp_path):
        stream = _Stream()
        picker = single_exercise_picker(CHOICE_EXERCISE, "因为乙成立，所以选第二个。", level=3)
        poser = _poser(tmp_path, stream, picker=picker)
        question_id, _prompt = _card_prompt(poser, _request(question_type="choice"))

        question = poser._service.store.get_active_interaction("path1").question
        assert question.expected_answer
        assert question.grading_profile["gradable"] is False

        progress, interaction, _replayed = _grade_card(poser._service, "A", question_id)
        assert interaction.result["result"] == "ungraded"
        assert interaction.result["is_correct"] is None
        assert progress.quiz_attempts == []


class TestExerciseIdentityOnAttempts:
    """The stable exercise id is the attempt's identity across re-poses."""

    def test_reposing_the_same_exercise_records_the_same_exercise_id(self, tmp_path):
        stream = _Stream()
        poser = _poser(
            tmp_path, stream,
            picker=_single_exercise_picker(CHOICE_EXERCISE, CHOICE_ANSWER, "SYNTH-EX-CHOICE"),
        )
        first_id, _prompt = _card_prompt(poser, _request(question_type="choice"))
        _grade_card(poser._service, "B", first_id)
        second_id, _prompt = _card_prompt(poser, _request(question_type="choice"))
        _grade_card(poser._service, "B", second_id)

        progress = poser._service.store.load("path1")
        attempts = progress.quiz_attempts
        assert len(attempts) == 2
        assert attempts[0].exercise_id
        assert attempts[0].exercise_id == attempts[1].exercise_id
        assert first_id != second_id


class TestAnsweredUnscoredCard:
    """An ungraded card is terminal: answering it must not block the next practice card."""

    def test_answered_practice_only_card_does_not_block_the_next_pose(self, tmp_path):
        stream = _Stream()
        picker = single_exercise_picker(CHOICE_EXERCISE, "", level=3)
        poser = _poser(tmp_path, stream, picker=picker)

        first = asyncio.run(poser.pose(_request(question_type="choice")))
        assert first is not None
        question = poser._service.store.get_active_interaction("path1").question
        assert question.grading_profile["gradable"] is False

        _progress_obj, interaction, _replayed = _grade_card(poser._service, "A", first["question_id"])
        assert interaction.result["result"] == "ungraded"
        assert interaction.result["final"] is False

        second = asyncio.run(poser.pose(_request(question_type="choice")))
        assert second is not None
        assert second["question_id"] != first["question_id"]
        old = poser._service.store.get_interaction("path1", first["question_id"])
        assert old is not None
        assert old.status.value == "abandoned"
        active = poser._service.store.get_active_interaction("path1")
        assert active is not None
        assert active.interaction_id == second["question_id"]


class TestSnapshotOpenQuestionContract:
    """The snapshot's bank item id stays null for a card that is not a bank item."""

    def test_book_exercise_id_is_not_reported_as_a_bank_item_id(self, tmp_path):
        stream = _Stream()
        poser = _poser(tmp_path, stream, picker=_picker())

        card = asyncio.run(poser.pose(_request()))
        assert card is not None
        progress = poser._service.store.load("path1")
        assert progress.pending_question.provenance["source_type"] == "book_exercise"
        assert progress.pending_question.provenance["exercise_id"].startswith("bx-")

        snapshot = MasterySnapshotBuilder().from_progress(progress)
        assert snapshot["open_question"]["exercise_id"] is None


class TestProductionWiring:
    """The poser resolves the course's book sources and the learner's target level itself."""

    def _poser(self, tmp_path, jev=None, **kwargs) -> PracticeCardPoser:
        service = _service(tmp_path)
        return PracticeCardPoser(
            stream=_Stream(),
            metadata={"mastery_mode": True, "mastery_path_id": "path1", "language": "en"},
            session_id="s",
            turn_id="t",
            service=service,
            jev=jev or ChoiceJev(),
            **kwargs,
        )

    def test_a_file_book_source_is_used_when_the_context_grants_no_knowledge_base(self, tmp_path, monkeypatch):
        sources, _index, _jobs = _wire_production(monkeypatch)
        poser = self._poser(tmp_path, knowledge_bases=())
        _pdf_topic(poser._service)

        card = asyncio.run(poser.pose(_request()))

        assert card is not None
        assert card["source"]["source_type"] == "book_exercise"
        assert sources.calls == [["kb-a"]]

    def test_a_course_without_book_sources_is_unavailable(self, tmp_path):
        poser = self._poser(tmp_path, knowledge_bases=())

        assert asyncio.run(poser.pose(_request())) is None
        assert poser._stream.events[0].metadata["reason"] == "practice_unavailable"

    def test_a_stale_index_is_rebuilt_in_the_background_and_not_posed(self, tmp_path, monkeypatch):
        sources = FakeSources()
        index = FakeIndex().add(
            sources.sources[0],
            [("1", "第1章 SYNTH", "ok")],
            {"1": [problem("1", EXERCISE, answer=ANSWER)]},
            config_hash="an-older-configuration",
        )
        _sources, _index, jobs = _wire_production(monkeypatch, sources, index)
        poser = self._poser(tmp_path, knowledge_bases=("kb-a",))

        assert asyncio.run(poser.pose(_request())) is None
        assert jobs.scheduled == ["src-kb-a"]
        assert poser._stream.events[0].metadata["reason"] == "practice_no_sources"

    def test_the_target_level_follows_the_learners_theta(self, tmp_path, monkeypatch):
        _wire_production(monkeypatch)
        poser = self._poser(tmp_path, knowledge_bases=("kb-a",))
        progress = poser._service.store.load("path1")
        progress.theta_seed["kp1"] = 1500.0  # target 1350 -> level 4 (b = 1400)
        poser._service.save(progress)

        asyncio.run(poser.pose(_request()))

        kp = progress.modules[0].knowledge_points[0]
        assert poser._picker._target_level(kp) == 4

    def test_an_unknown_theta_falls_back_to_the_default_level(self, tmp_path, monkeypatch):
        _wire_production(monkeypatch)
        poser = self._poser(tmp_path, knowledge_bases=("kb-a",))

        asyncio.run(poser.pose(_request()))

        kp = poser._service.store.load("path1").modules[0].knowledge_points[0]
        assert poser._picker._target_level(kp) == 3


PROOF_EXERCISE = "习题 4 SYNTH-EX-PROOF 证明：对任意正整数 n，n(n+1) 是偶数。"
PROOF_ANSWER = "答案 SYNTH-ANSWER-PROOF 分 n 为奇偶两种情形讨论即得。"


class TestOnlyDeterministicCardsReachElo:
    """Until the rubric-point grader lands, proof and written cards give feedback but never count."""

    @staticmethod
    def _grade(tmp_path, monkeypatch, exercise, answer, student_answer):
        from deeptutor.learning import fill_blank, semantic_assessment

        monkeypatch.setattr(
            fill_blank,
            "decide",
            lambda standards, given, require_form=False: fill_blank.Decision(
                verdict="correct" if given.strip() == standards[0] else "incorrect",
                reason=None,
                feedback="SYNTH check",
            ),
        )

        async def judge(config, items):
            return {
                item["question_id"]: semantic_assessment.Verdict(
                    result="correct", confidence=0.95, feedback="SYNTH accepted"
                )
                for item in items
            }

        monkeypatch.setattr(semantic_assessment, "judge_answers", judge)
        poser = _poser(
            tmp_path, _Stream(), picker=_single_exercise_picker(exercise, answer, "SYNTH")
        )
        question_id, _prompt = _card_prompt(poser, _request())
        progress, interaction, _replayed = _grade_card(poser._service, student_answer, question_id, jev=_YesJev())
        return poser._service, progress, interaction

    def test_a_proof_with_an_answer_does_not_count(self, tmp_path, monkeypatch):
        service, progress, interaction = self._grade(
            tmp_path, monkeypatch, PROOF_EXERCISE, PROOF_ANSWER, "分奇偶讨论，n(n+1) 总含因数 2。"
        )
        assert interaction.question.provenance["practice_only"] is True
        # The proof route is a pilot: it may leave the card ungraded; either way nothing counts.
        assert interaction.result["is_correct"] in (True, None)
        assert all(attempt.independent is False for attempt in progress.quiz_attempts)
        assert all(attempt.elo_delta in (None, 0.0) for attempt in progress.quiz_attempts)
        assert service.calculate_mastery(progress, "kp1") == service.calculate_mastery(_progress(), "kp1")

    def test_an_essay_with_an_answer_does_not_count(self, tmp_path, monkeypatch):
        service, progress, interaction = self._grade(
            tmp_path, monkeypatch, ESSAY_EXERCISE, ESSAY_ANSWER, "图像开口向上，对称轴是 x=1。"
        )
        assert interaction.question.provenance["practice_only"] is True
        assert progress.quiz_attempts[-1].independent is False
        assert progress.quiz_attempts[-1].elo_delta in (None, 0.0)
        assert service.calculate_mastery(progress, "kp1") == service.calculate_mastery(_progress(), "kp1")

    def test_a_multi_part_numeric_looking_stem_does_not_count(self, tmp_path, monkeypatch):
        exercise = "习题 5 SYNTH-EX-MULTI 已知 a=3，b=4。（1）求 a+b；（2）求 a*b。"
        _service_obj, progress, interaction = self._grade(
            tmp_path, monkeypatch, exercise, NUMERIC_ANSWER, "7"
        )
        assert interaction.question.provenance["practice_only"] is True
        assert progress.quiz_attempts[-1].independent is False

    def test_a_numeric_card_counts_toward_elo(self, tmp_path, monkeypatch):
        service, progress, interaction = self._grade(
            tmp_path, monkeypatch, NUMERIC_EXERCISE, NUMERIC_ANSWER, "7"
        )
        assert "practice_only" not in interaction.question.provenance
        attempt = progress.quiz_attempts[-1]
        assert attempt.independent is True
        assert attempt.elo_delta is not None and attempt.elo_delta > 0
        assert service.calculate_mastery(progress, "kp1") > service.calculate_mastery(
            _progress(), "kp1"
        )


class TestPublicCardLeakage:
    def test_the_card_and_events_carry_no_server_side_fields(self, tmp_path):
        stream = _Stream()
        poser = _poser(tmp_path, stream, picker=_picker())
        card = asyncio.run(poser.pose(_request()))
        emitted = json.dumps(
            {"card": card, "events": [event.to_dict() for event in stream.events]},
            ensure_ascii=False,
            default=str,
        )
        for forbidden in ("answer_ref", "expected_answer", "provenance", "doc-solutions", ANSWER):
            assert forbidden not in emitted


class TestKnowledgeBaseSource:
    def test_a_knowledge_base_topic_source_is_used(self, tmp_path, monkeypatch):
        sources, _index, _jobs = _wire_production(monkeypatch)
        service = _service(tmp_path)
        service.store.put_topic(
            TopicMetadata(path_id="path1", goal="SYNTH course goal"),
            [
                TopicSource(
                    id="src-kb",
                    kind=TopicSourceKind.KNOWLEDGE_BASE,
                    source_id="kb-whole",
                    label="SYNTH knowledge base",
                )
            ],
        )
        poser = PracticeCardPoser(
            stream=_Stream(),
            metadata={"mastery_mode": True, "mastery_path_id": "path1", "language": "en"},
            session_id="s",
            turn_id="t",
            service=service,
            jev=ChoiceJev(),
            knowledge_bases=("kb-granted",),
        )

        asyncio.run(poser.pose(_request()))
        assert set(sources.calls[0]) == {"kb-granted", "kb-whole"}


class TestThetaAccessor:
    def test_current_theta_is_none_until_seeded_and_never_seeds(self, tmp_path):
        service = _service(tmp_path)
        progress = service.store.load("path1")
        assert service.current_theta(progress, "kp1") is None
        assert progress.theta_seed == {}
        progress.theta_seed["kp1"] = 1234.0
        assert service.current_theta(progress, "kp1") == 1234.0


class TestNoConfiguredSource:
    @pytest.mark.parametrize(
        ("language", "text"),
        [("zh", "本节暂无配置好的练习题"), ("en", "No practice exercises have been set up")],
    )
    def test_a_course_without_a_registered_source_gets_the_no_sources_notice_and_no_card(
        self, tmp_path, language, text
    ):
        class NoSources:
            def read(self, kb_names):
                return []

        stream = _Stream()
        service = _service(tmp_path)
        picker = BookExercisePicker(
            jev=ChoiceJev(),
            knowledge_bases=("kb-a",),
            exercise_sources=NoSources(),
            index=FakeIndex(),
        )
        poser = PracticeCardPoser(
            stream=stream,
            metadata={"mastery_mode": True, "mastery_path_id": "path1", "language": language},
            session_id="s",
            turn_id="t",
            service=service,
            picker=picker,
            knowledge_bases=("kb-a",),
        )

        assert asyncio.run(poser.pose(_request())) is None
        assert service.store.get_active_interaction("path1") is None
        assert text in stream.events[0].content
        assert stream.events[0].metadata["reason"] == "practice_no_sources"


class TestChapterExhaustedNotice:
    @pytest.mark.parametrize(
        ("language", "text"),
        [
            ("zh", "本节的题都做过了"),
            ("en", "You have already done every exercise in this section."),
        ],
    )
    def test_the_picker_reason_is_mapped_and_localized(self, tmp_path, language, text):
        stream = _Stream()
        poser = PracticeCardPoser(
            stream=stream,
            metadata={"mastery_mode": True, "mastery_path_id": "path1", "language": language},
            session_id="s",
            turn_id="t",
            service=_service(tmp_path),
            picker=FakePicker(error=BookExerciseUnavailable(BookExercisePicker.CHAPTER_EXHAUSTED)),
            knowledge_bases=("kb-a",),
        )

        assert asyncio.run(poser.pose(_request())) is None
        assert stream.events[0].metadata["reason"] == "practice_chapter_exhausted"
        assert text in stream.events[0].content
