"""The practice_request protocol, card generation and the mastery snapshot."""

from __future__ import annotations

import asyncio
import json

import pytest

from deeptutor.adapters.tm_service.drain import PostDoneDrain
from deeptutor.adapters.tm_service.errors import TmServiceError
from deeptutor.adapters.tm_service.practice import (
    PracticeCardPoser,
    PracticeRequest,
    PracticeUnavailable,
)
from deeptutor.adapters.tm_service.snapshot import MasterySnapshotBuilder
from deeptutor.learning.models import (
    KnowledgeKind,
    KnowledgePoint,
    KnowledgeType,
    KnowledgeWeight,
    LearningModule,
    LearningProgress,
    PendingOption,
    PendingQuestion,
)
from deeptutor.learning.question_card import build_question_card
from deeptutor.learning.semantic_assessment import exact_verdict
from deeptutor.learning.service import LearningService
from deeptutor.learning.storage import LearningStore


def _payload(**extra):
    data = {
        "knowledge_point": "二次函数的定义",
        "question_type": "choice",
        "difficulty": "medium",
        "requirements": "请出一道关于二次函数定义的题",
        "source_refs": [{"document_key": "doc-1", "page": 3, "chunk": "c-7"}],
        "source_policy": {"allow_exam_questions": False},
        "practice_only": False,
    }
    data.update(extra)
    return data


def _progress() -> LearningProgress:
    progress = LearningProgress(book_id="path1", name="函数")
    progress.modules = [
        LearningModule(
            id="m1",
            name="二次函数基础",
            order=0,
            knowledge_points=[
                KnowledgePoint(
                    id="kp1", name="二次函数的定义", type=KnowledgeType.MEMORY, module_id="m1",
                    kind=KnowledgeKind.CONCEPT, weight=KnowledgeWeight.NORMAL,
                )
            ],
        )
    ]
    progress.knowledge_types["kp1"] = KnowledgeType.MEMORY
    return progress


class TestPracticeRequestProtocol:
    def test_valid_payload_parses(self):
        request = PracticeRequest.parse(_payload(), partial_response=True)
        assert request.question_type == "choice"
        assert request.source_refs[0].document_key == "doc-1"
        assert request.source_policy.allow_exam_questions is False

    @pytest.mark.parametrize(
        "extra",
        [
            {"expected_answer": "A"},
            {"Answer": "A"},
            {"correct_label": "A"},
            {"CORRECT_BODY": "x"},
            {"explanation": "x"},
            {"source_refs": [{"document_key": "d", "answer": "A"}]},
        ],
    )
    def test_answer_bearing_keys_are_protocol_errors(self, extra):
        with pytest.raises(TmServiceError) as exc_info:
            PracticeRequest.parse(_payload(**extra), partial_response=True)
        assert exc_info.value.error_code == "tm_service_protocol"
        assert exc_info.value.partial_response is True

    @pytest.mark.parametrize(
        "extra",
        [
            {"requirements": None},
            {"requirements": "   "},
            {"question_type": "fill"},
            {"source_policy": "yes"},
            {"source_policy": {"allow_exam_questions": "yes"}},
            {"practice_only": "true"},
            {"unexpected": 1},
        ],
    )
    def test_malformed_payloads_are_protocol_errors(self, extra):
        with pytest.raises(TmServiceError) as exc_info:
            PracticeRequest.parse(_payload(**extra), partial_response=False)
        assert exc_info.value.error_code == "tm_service_protocol"

    def test_errors_do_not_echo_field_names(self):
        with pytest.raises(TmServiceError) as exc_info:
            PracticeRequest.parse(_payload(question_type="fill"), partial_response=False)
        assert "question_type" not in str(exc_info.value)
        assert "1 invalid field" in str(exc_info.value)

    @pytest.mark.parametrize(
        "extra",
        [
            {"difficulty": "brutal"},
            {"source_refs": [{"document_key": "d", "page": "p" * 65}]},
            {"source_refs": [{"document_key": "d" * 301}]},
        ],
    )
    def test_bounded_fields(self, extra):
        with pytest.raises(TmServiceError):
            PracticeRequest.parse(_payload(**extra), partial_response=False)

    def test_deep_nesting_is_a_protocol_error_not_a_crash(self):
        deep: dict = {}
        node = deep
        for _ in range(5000):
            node["x"] = {}
            node = node["x"]
        with pytest.raises(TmServiceError) as exc_info:
            PracticeRequest.parse(_payload(source_refs=[deep]), partial_response=False)
        assert exc_info.value.error_code == "tm_service_protocol"

    def test_non_object_is_protocol_error(self):
        with pytest.raises(TmServiceError):
            PracticeRequest.parse(["not", "an", "object"], partial_response=False)


class TestPostDoneDrain:
    def test_counts_rejected_types_separately(self):
        async def events():
            yield {"type": "content", "data": {"content": "late"}}
            yield {"type": "practice_request", "data": {}}

        drain = PostDoneDrain(rejected_types=frozenset({"practice_request"}))
        count = asyncio.run(drain.drain(events()))
        assert count == 2
        assert drain.rejected == 1

    def test_default_rejects_nothing(self):
        async def events():
            yield {"type": "practice_request", "data": {}}

        drain = PostDoneDrain()
        assert asyncio.run(drain.drain(events())) == 1
        assert drain.rejected == 0


class TestPointResolution:
    def test_unknown_point_is_unavailable(self):
        request = PracticeRequest.parse(_payload(knowledge_point="不存在"), partial_response=False)
        with pytest.raises(PracticeUnavailable):
            PracticeCardPoser._resolve_point(_progress(), request)
        by_name = PracticeRequest.parse(_payload(), partial_response=False)
        kp, module_id, module_name = PracticeCardPoser._resolve_point(_progress(), by_name)
        assert (kp.id, module_id, module_name) == ("kp1", "m1", "二次函数基础")


class _Stream:
    def __init__(self):
        self.events = []

    async def emit(self, event):
        self.events.append(event)


class TestPosingSafety:
    def _service_with_open_question(self, tmp_path, *, answered: bool):
        store = LearningStore(root=tmp_path)
        service = LearningService(store)
        service.save(_progress())
        service.register_question(
            "path1",
            PendingQuestion(
                question_id="open",
                knowledge_point_id="kp1",
                module_id="m1",
                prompt="p",
                question_type="short",
                expected_answer="k",
            ),
        )
        if answered:
            service.record_question_answer("path1", "learner text", interaction_id="open")
        return service

    def _poser(self, service, stream):
        return PracticeCardPoser(
            stream=stream,
            metadata={"mastery_mode": True, "mastery_path_id": "path1"},
            session_id="s",
            turn_id="t",
            service=service,
        )

    def test_answered_open_question_is_never_replaced(self, tmp_path):
        service = self._service_with_open_question(tmp_path, answered=True)
        new = PendingQuestion(question_id="new", knowledge_point_id="kp1", module_id="m1",
                              prompt="q", question_type="short", expected_answer="k2")
        with pytest.raises(PracticeUnavailable) as exc_info:
            self._poser(service, _Stream())._register(service, "path1", new)
        assert exc_info.value.reason == "practice_open_answer_pending"
        assert service.store.get_active_interaction("path1").interaction_id == "open"

    def test_unanswered_open_question_is_replaced(self, tmp_path):
        service = self._service_with_open_question(tmp_path, answered=False)
        new = PendingQuestion(question_id="new", knowledge_point_id="kp1", module_id="m1",
                              prompt="q", question_type="short", expected_answer="k2")
        _progress_after, interaction = self._poser(service, _Stream())._register(
            service, "path1", new
        )
        assert interaction.interaction_id == "new"

    def test_mark_awaiting_failure_leaves_no_orphan_question(self, tmp_path, monkeypatch):
        """The card path kept for the question bank never leaves an unseen registered question."""
        store = LearningStore(root=tmp_path)
        service = LearningService(store)
        progress = _progress()
        service.save(progress)
        poser = self._poser(service, _Stream())
        pending = PendingQuestion(question_id="new", knowledge_point_id="kp1", module_id="m1",
                                  prompt="说明定义", question_type="short", expected_answer="k")

        def fail(*_args, **_kwargs):
            raise RuntimeError("storage hiccup")

        async def bound(*_args, **_kwargs):
            return None

        from deeptutor.learning import semantic_assessment

        monkeypatch.setattr(semantic_assessment, "bind_questions", bound)
        monkeypatch.setattr(service, "mark_question_awaiting", fail)
        kp = progress.modules[0].knowledge_points[0]
        with pytest.raises(RuntimeError):
            asyncio.run(poser._present(service, progress, "path1", kp, pending))
        assert service.store.get_active_interaction("path1") is None

    @pytest.mark.parametrize("language,message", [
        ("zh", "本节暂时找不到合适的课本习题"),
        ("en", "No suitable book exercise is available for this section yet."),
        ("", "No suitable book exercise is available for this section yet."),
    ])
    def test_request_without_a_picker_gets_the_unavailable_notice(self, tmp_path, language, message):
        service = LearningService(LearningStore(root=tmp_path))
        service.save(_progress())
        stream = _Stream()
        poser = PracticeCardPoser(
            stream=stream,
            metadata={"mastery_mode": True, "mastery_path_id": "path1", "language": language},
            session_id="s",
            turn_id="t",
            service=service,
        )
        request = PracticeRequest.parse(_payload(), partial_response=False)
        assert asyncio.run(poser.pose(request)) is None
        assert [e.content for e in stream.events] == ["\n\n" + message]
        assert stream.events[0].type.value == "content"
        assert stream.events[0].metadata["reason"] == "practice_unavailable"
        assert service.store.get_active_interaction("path1") is None


    def test_present_registers_publishes_and_returns_the_card(self, tmp_path, monkeypatch):
        """``_present`` is the card route the question bank will reuse."""
        from deeptutor.learning import semantic_assessment
        from deeptutor.learning.question_card import QUESTION_CARD_KEY

        service = LearningService(LearningStore(root=tmp_path))
        progress = _progress()
        service.save(progress)
        stream = _Stream()
        poser = self._poser(service, stream)
        pending = PendingQuestion(question_id="bank-1", knowledge_point_id="kp1", module_id="m1",
                                  prompt="说明定义", question_type="short", expected_answer="k")

        async def bound(*_args, **_kwargs):
            return None

        monkeypatch.setattr(semantic_assessment, "bind_questions", bound)
        kp = progress.modules[0].knowledge_points[0]
        card = asyncio.run(poser._present(service, progress, "path1", kp, pending))
        assert card["question_id"] == "bank-1"
        assert service.store.get_active_interaction("path1").interaction_id == "bank-1"
        assert any(QUESTION_CARD_KEY in (e.metadata or {}).get("tool_metadata", {}) for e in stream.events)
        assert "k" not in json.dumps(card.get("questions") or card.get("options") or [])

    @pytest.mark.parametrize("metadata,reason", [
        ({}, "practice_needs_mastery_path"),
        ({"mastery_mode": True, "mastery_path_id": "missing"}, "practice_path_missing"),
    ])
    def test_unresolvable_target_gets_same_notice_with_its_own_reason(self, tmp_path, metadata, reason):
        service = LearningService(LearningStore(root=tmp_path))
        service.save(_progress())
        stream = _Stream()
        poser = PracticeCardPoser(
            stream=stream, metadata={**metadata, "language": "zh"},
            session_id="s", turn_id="t", service=service,
        )
        request = PracticeRequest.parse(_payload(), partial_response=False)
        assert asyncio.run(poser.pose(request)) is None
        assert stream.events[0].type.value == "content"
        assert "本节暂无题库题目" in stream.events[0].content
        assert stream.events[0].metadata["reason"] == reason

    def test_unknown_knowledge_point_gets_same_notice(self, tmp_path):
        service = LearningService(LearningStore(root=tmp_path))
        service.save(_progress())
        stream = _Stream()
        poser = self._poser(service, stream)
        request = PracticeRequest.parse(_payload(knowledge_point="不存在"), partial_response=False)
        assert asyncio.run(poser.pose(request)) is None
        assert stream.events[0].type.value == "content"
        assert stream.events[0].metadata["reason"] == "practice_unknown_knowledge_point"


class TestCardProjection:
    def test_card_carries_source_but_no_answer(self):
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
        assert "ANS-UNIT" not in text and "EXPL-UNIT" not in text and "doc-1" not in text


class TestSnapshot:
    def test_snapshot_lists_points_levels_and_hides_open_question(self):
        progress = _progress()
        progress.mastery_levels["kp1"] = 0.5
        progress.pending_question = PendingQuestion(
            question_id="q1",
            knowledge_point_id="kp1",
            prompt="SECRET-PROMPT",
            question_type="short",
            expected_answer="ANS-SNAP",
            explanation="EXPL-SNAP",
        )
        snapshot = MasterySnapshotBuilder().from_progress(progress)
        assert snapshot["status"] == "ready"
        assert snapshot["current"]["kp_id"] == "kp1"
        assert "mastery_levels" not in snapshot and "knowledge_points" not in snapshot
        assert snapshot["open_question"] == {
            "question_id": "q1",
            "knowledge_point_id": "kp1",
            "question_type": "short",
            "exercise_id": None,
            "practice_only": False,
        }
        text = json.dumps(snapshot, ensure_ascii=False)
        for secret in ("ANS-SNAP", "EXPL-SNAP", "SECRET-PROMPT"):
            assert secret not in text

    def test_path_id_only_for_mastery_turns(self):
        assert MasterySnapshotBuilder.path_id_for({"mastery_mode": True, "mastery_path_id": " p "}) == "p"
        assert MasterySnapshotBuilder.path_id_for({"mastery_mode": False, "mastery_path_id": "p"}) == ""

    def test_snapshot_is_bounded_in_size_and_name_length(self):
        progress = _progress()
        module = progress.modules[0]
        module.knowledge_points = [
            KnowledgePoint(
                id=f"kp{i}",
                name="名" * 500,
                type=KnowledgeType.MEMORY,
                module_id="m1",
                prerequisite_ids=[f"kp{j}" for j in range(i + 1, 64)] if i == 0 else [],
            )
            for i in range(64)
        ]
        builder = MasterySnapshotBuilder()
        snapshot = builder.bounded(builder.from_progress(progress))
        assert len(json.dumps(snapshot, ensure_ascii=False).encode("utf-8")) <= builder.MAX_BYTES
        points = [snapshot["current"], *snapshot["prerequisites"]]
        assert len(snapshot["prerequisites"]) == builder.MAX_PREREQUISITES
        assert all(len(p["name"]) <= builder.MAX_NAME for p in points)

    def test_snapshot_failure_reports_unavailable(self, monkeypatch):
        class _Store:
            def load(self, _path_id):
                return _progress()

        builder = MasterySnapshotBuilder(_Store())

        def boom(_progress):
            raise RuntimeError("broken")

        monkeypatch.setattr(builder, "from_progress", boom)
        assert builder.build("path1")["status"] == "unavailable"

    def test_unreadable_path_reports_unavailable(self, tmp_path):
        snapshot = MasterySnapshotBuilder(LearningStore(root=tmp_path)).build("missing")
        assert snapshot["status"] == "unavailable"


class TestPracticeOnlyAndD143:
    def test_practice_only_attempt_never_changes_mastery(self, tmp_path):
        service = LearningService(LearningStore(root=tmp_path))
        progress = _progress()
        is_correct = service._apply_grade(
            progress,
            question_id="q1",
            knowledge_point_id="kp1",
            module_id="m1",
            user_answer="A",
            expected_answer="A",
            question_type="choice",
            practice_only=True,
        )
        assert is_correct is True
        assert progress.quiz_attempts[0].independent is False
        assert "kp1" not in progress.mastery_levels

    def test_short_answer_without_verdict_is_never_credited(self, tmp_path):
        service = LearningService(LearningStore(root=tmp_path))
        progress = _progress()
        is_correct = service._apply_grade(
            progress,
            question_id="q1",
            knowledge_point_id="kp1",
            module_id="m1",
            user_answer="paris",
            expected_answer="paris",
            question_type="short",
        )
        assert is_correct is False
        # m8: the public legacy entry point leaves an unjudged answer ungraded.
        fresh = _progress()
        assert (
            service.grade_and_record(
                fresh,
                question_id="q1",
                knowledge_point_id="kp1",
                module_id="m1",
                user_answer="paris",
                expected_answer="paris",
            )
            is None
        )
        assert fresh.quiz_attempts == [] and fresh.error_records == []
        assert fresh.learning_evidence == []

    def test_practice_only_keeps_history_but_no_evidence_schedule_or_errors(self, tmp_path):
        from deeptutor.learning.scheduler import SpacedRepetitionScheduler

        service = LearningService(LearningStore(root=tmp_path))
        progress = _progress()
        for answer in ("B", "A"):
            service._apply_grade(
                progress,
                question_id="q1",
                knowledge_point_id="kp1",
                module_id="m1",
                user_answer=answer,
                expected_answer="A",
                question_type="choice",
                scheduler=SpacedRepetitionScheduler(),
                practice_only=True,
            )
        assert [a.is_correct for a in progress.quiz_attempts] == [False, True]
        assert progress.learning_evidence == []
        assert progress.error_records == []
        assert progress.repetition_states == {} and progress.review_queue == []
        assert progress.mastery_levels == {} and progress.qualitative_mastery == {}

    def test_retry_weakening_only_for_judged_short_answers(self, tmp_path):
        from deeptutor.learning.semantic_assessment import Verdict

        service = LearningService(LearningStore(root=tmp_path))
        judged = Verdict(result="correct", confidence=1.0, feedback="stub").receipt()
        wrong = Verdict(result="incorrect", confidence=1.0, feedback="stub").receipt()
        qualities = {}
        for kind in ("choice", "short"):
            progress = _progress()
            for verdict in (wrong, judged):
                service._apply_grade(
                    progress,
                    question_id="q1",
                    knowledge_point_id="kp1",
                    module_id="m1",
                    user_answer="x",
                    expected_answer="A",
                    question_type=kind,
                    verdict=verdict,
                )
            qualities[kind] = progress.learning_evidence[-1].quality
        assert qualities == {"choice": 1.0, "short": 0.6}

    def test_orphan_record_regrade_only_for_bare_labels(self, tmp_path):
        from deeptutor.learning.service import MasteryInteractionError

        store = LearningStore(root=tmp_path)
        service = LearningService(store)
        progress = _progress()
        service.save(progress)
        service.grade_and_record(
            store.load("path1"),
            question_id="q9",
            knowledge_point_id="kp1",
            module_id="m1",
            user_answer="the first letter",
            expected_answer="beta",
            question_type="choice",
        )
        with pytest.raises(MasteryInteractionError, match="void"):
            service.repair_question(
                "path1", "q9", action="correct", expected_answer="the first letter", reason="r"
            )

    def test_judge_payload_carries_retrieval_refs_without_touching_source_evidence(self):
        question = PendingQuestion(
            question_id="q1",
            knowledge_point_id="kp1",
            question_type="short",
            expected_answer="k",
            provenance={"source_refs": [{"document_key": "doc-1", "page": 3, "chunk": "c"}]},
        )
        evidence = LearningService._judge_evidence(question)
        assert evidence["retrieval_refs"][0]["document_key"] == "doc-1"
        assert question.source_evidence == {}
        assert LearningService._judge_evidence(
            PendingQuestion(question_id="q2", knowledge_point_id="kp1")
        ) == {}

    def test_exact_verdict_keeps_only_choice_and_blank(self):
        short = PendingQuestion(
            question_id="q1", knowledge_point_id="kp1", question_type="short", expected_answer="paris"
        )
        assert exact_verdict(short, "paris") is None
        assert exact_verdict(short, "  ").result == "ungraded"
        choice = PendingQuestion(
            question_id="q2",
            knowledge_point_id="kp1",
            question_type="choice",
            expected_answer="A",
            options=[PendingOption(label="A", body="甲"), PendingOption(label="B", body="乙")],
        )
        assert exact_verdict(choice, "A").result == "correct"
        assert exact_verdict(choice, "B").result == "incorrect"
