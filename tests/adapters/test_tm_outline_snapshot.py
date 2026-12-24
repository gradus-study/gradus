"""Mastery snapshot v3 producer: outline graph check, replan_required, the slim view and the turn notice.

Synthetic data only. No network, no model.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import sqlite3
from typing import Any

import pytest

from deeptutor.adapters.tm_service.capability import TmMasteryCapability
from deeptutor.adapters.tm_service.learning_draft_contract import MasterySnapshotV3
from deeptutor.adapters.tm_service.snapshot import MasterySnapshotBuilder
from deeptutor.learning.models import (
    KnowledgeKind,
    KnowledgePoint,
    KnowledgeType,
    KnowledgeWeight,
    LearningModule,
    LearningProgress,
    QuizAttempt,
)
from deeptutor.learning.outline_graph import OutlineFields, OutlineGraph
from deeptutor.learning.storage import LearningStore
from tests.contracts.helpers import CONTRACTS, errors


def _kp(
    point_id: str, *requires: str, complete: bool = True, name: str | None = None
) -> KnowledgePoint:
    extra: dict[str, Any] = (
        {
            "kind": KnowledgeKind.CONCEPT,
            "weight": KnowledgeWeight.NORMAL,
        }
        if complete
        else {}
    )
    return KnowledgePoint(
        id=point_id,
        name=name or f"Point {point_id}",
        type=KnowledgeType.CONCEPT,
        module_id="m1",
        prerequisite_ids=list(requires),
        **extra,
    )


def _progress(*points: KnowledgePoint, path_id: str = "p1") -> LearningProgress:
    progress = LearningProgress(book_id=path_id, name="Synthetic")
    progress.modules = [
        LearningModule(id="m1", name="Module", order=0, knowledge_points=list(points))
    ]
    return progress


class TestOutlineGraph:
    def test_valid_outline_has_no_problems(self) -> None:
        progress = _progress(_kp("a"), _kp("b", "a"), _kp("c", "a", "b"))
        assert OutlineGraph.problems(progress.modules) == []

    @pytest.mark.parametrize(
        ("points", "code"),
        [
            ([_kp("a", "a")], "requires_self:a"),
            ([_kp("a", "ghost")], "requires_dangling:a"),
            ([_kp("a", "b"), _kp("b", "a")], "requires_cycle"),
            ([_kp("a"), _kp("a")], "duplicate_id"),
            ([_kp("a", complete=False)], "fields_missing:a"),
        ],
    )
    def test_each_failure_has_a_code(self, points: list[KnowledgePoint], code: str) -> None:
        assert code in OutlineGraph.problems(_progress(*points).modules)

    def test_next_needs_come_from_successors_and_stay_inside_the_path(self) -> None:
        points = [_kp("a", name="Alpha"), _kp("b", "a"), _kp("c", "a", "b")]
        needs = OutlineGraph.next_needs(points)
        assert needs["c"] == []
        assert needs["b"] == [{"kp_id": "c", "conclusion": "Point b"}]
        assert [n["kp_id"] for n in needs["a"]] == ["b", "c"]
        assert all(n["conclusion"] == "Alpha" for n in needs["a"])

    def test_conclusion_is_cut_to_the_contract_length(self) -> None:
        points = [_kp("a", name="x" * 200), _kp("b", "a")]
        assert len(OutlineGraph.next_needs(points)["a"][0]["conclusion"]) == 120

    def test_requires_drops_repeats(self) -> None:
        assert OutlineGraph.requires(_kp("b", "a", "a")) == ["a"]


class TestOutlineFields:
    def test_parse_reports_missing_and_invalid_without_repair(self) -> None:
        parsed = OutlineFields.parse({"weight": "huge"})
        assert parsed.missing == ["kind"]
        assert parsed.invalid == ["weight"]
        assert not parsed.complete
        assert "weight" in parsed.error() and "kind" in parsed.error()

    def test_parse_accepts_a_complete_node(self) -> None:
        parsed = OutlineFields.parse({"kind": "ebm", "weight": "light"})
        assert parsed.complete
        assert parsed.values["kind"] is KnowledgeKind.EBM

    def test_a_bare_string_node_is_incomplete(self) -> None:
        assert OutlineFields.parse("Just a name").missing == ["kind", "weight"]


class TestReplanMark:
    def test_mark_is_written_and_read_back(self, tmp_path) -> None:
        store = LearningStore(root=tmp_path)
        store.save(_progress(_kp("a", complete=False)))
        loaded = store.load("p1")
        assert loaded is not None
        assert loaded.replan_required is True
        assert OutlineGraph.problems(loaded.modules) == ["fields_missing:a"]

    def test_repairing_the_outline_clears_the_mark(self, tmp_path) -> None:
        store = LearningStore(root=tmp_path)
        store.save(_progress(_kp("a", complete=False)))
        fixed = store.load("p1")
        assert fixed is not None
        fixed.modules[0].knowledge_points = [_kp("a")]
        store.save(fixed)
        loaded = store.load("p1")
        assert loaded is not None
        assert loaded.replan_required is False

    def test_a_path_without_an_outline_is_not_marked(self, tmp_path) -> None:
        store = LearningStore(root=tmp_path)
        store.save(LearningProgress(book_id="p1"))
        loaded = store.load("p1")
        assert loaded is not None and loaded.replan_required is False


def _turn(
    kp_id: str, n: int, *, relation: str = "teach", coverage: str = "partial"
) -> dict[str, Any]:
    """One projected teaching-turn record, as ``TeachingRepository.point_records`` returns it."""
    return {
        "id": n,
        "entry_type": "teaching_turn",
        "kp_id": kp_id,
        "session_id": f"s{n % 2}",
        "turn_id": f"t{n}",
        "occurred_at": 1000.0 + n,
        "turn_created_at": 1000.0 + n,
        "turn_order": n,
        "relation": relation,
        "coverage": coverage,
        "learner_said": f"The learner asked question {n}.",
        "taught": f"Explained part {n}.",
        "answer_ref": None,
        "delivered_at": None,
        "delivery_ref_json": "{}",
    }


def _attempt(kp_id: str, *, voided: bool = False) -> QuizAttempt:
    return QuizAttempt(
        question_id=f"q-{kp_id}", knowledge_point_id=kp_id, is_correct=True, voided=voided
    )


def _conforms(snapshot: dict[str, Any]) -> None:
    """The produced view passes both the published v3 schema and its pydantic model."""
    assert errors(CONTRACTS / "deeptutor.mastery_snapshot.v3.json", "snapshot", snapshot) == []
    MasterySnapshotV3.model_validate(snapshot)


class TestSnapshotV3:
    def test_an_old_outline_without_objectives_gives_a_valid_view(self, tmp_path) -> None:
        """Outlines are not regenerated: no objective means null, no record means not_started."""
        store = LearningStore(root=tmp_path)
        store.save(_progress(_kp("a"), _kp("b", "a")))
        snapshot = MasterySnapshotBuilder(store).build("p1")
        _conforms(snapshot)
        assert snapshot["schema"] == "deeptutor.mastery_snapshot.v3"
        assert snapshot["status"] == "ready"
        assert snapshot["current"] == {
            "kp_id": "a",
            "name": "Point a",
            "learning_objective": None,
            "explanation_state": "not_started",
            "mastery": {"level": None, "status": "untested"},
            "recent_turns": [],
        }
        assert snapshot["prerequisites"] == [] and snapshot["previous"] is None
        assert (snapshot["module_id"], snapshot["module_title"]) == ("m1", "Module")
        for retired in ("knowledge_points", "mastery_levels", "qualitative_mastery", "truncated"):
            assert retired not in snapshot

    def test_turn_snapshot_loads_its_path_once(self, tmp_path, monkeypatch) -> None:
        store = LearningStore(root=tmp_path)
        store.save(_progress(_kp("a")))
        original_load = store.load
        calls = []

        def count_load(path_id):
            calls.append(path_id)
            return original_load(path_id)

        monkeypatch.setattr(store, "load", count_load)
        builder = MasterySnapshotBuilder(store)
        needed, snapshot = builder.build_for_turn("p1")
        assert needed is False
        assert snapshot is not None and snapshot["status"] == "ready"
        assert calls == ["p1"]

    def test_view_is_derived_from_the_learning_record(self) -> None:
        a = _kp("a").model_copy(
            update={"learning_objective": "List the outcomes of an experiment."}
        )
        b = _kp("b").model_copy(update={"learning_objective": None})
        c = _kp("c", "a", "b").model_copy(
            update={"learning_objective": "Calculate a conditional probability."}
        )
        progress = _progress(a, b, c)
        progress._point_records = [
            _turn("a", 1, coverage="complete"),
            _turn("b", 2, relation="qa"),
            {
                "id": 99,
                "entry_type": "navigation",
                "navigation": "jump",
                "kp_id": "c",
                "session_id": "s0",
                "turn_id": "t-nav",
                "occurred_at": 1002.5,
            },
            *[_turn("c", n) for n in range(3, 10)],
        ]
        progress.mastery_theta["a"] = 1500.0
        progress.quiz_attempts.append(_attempt("a"))
        snapshot = MasterySnapshotBuilder().from_progress(progress)
        _conforms(snapshot)
        current = snapshot["current"]
        assert current["kp_id"] == "c" and current["explanation_state"] == "in_progress"
        assert current["learning_objective"] == "Calculate a conditional probability."
        assert [t["turn_id"] for t in current["recent_turns"]] == ["t5", "t6", "t7", "t8", "t9"]
        assert {p["kp_id"]: p["explanation_state"] for p in snapshot["prerequisites"]} == {
            "a": "explained",
            "b": "explained_qa_only",
        }
        assert snapshot["prerequisites"][0]["mastery"]["status"] == "mastered"
        assert snapshot["prerequisites"][1]["mastery"] == {"level": None, "status": "untested"}
        assert snapshot["previous"]["kp_id"] == "b"
        assert snapshot["previous"]["last_turn"]["turn_id"] == "t2"

    def test_previous_is_the_point_taught_before_not_the_outline_neighbour(self) -> None:
        progress = _progress(_kp("a"), _kp("b"), _kp("c"))
        progress._point_records = [
            _turn("b", 1, coverage="complete"),
            _turn("a", 2, relation="qa"),
            {
                "id": 3,
                "entry_type": "navigation",
                "navigation": "jump",
                "kp_id": "c",
                "session_id": "s",
                "turn_id": "t3",
                "occurred_at": 1003.0,
            },
        ]
        snapshot = MasterySnapshotBuilder().from_progress(progress)
        _conforms(snapshot)
        assert snapshot["current"]["kp_id"] == "c"
        assert snapshot["previous"]["kp_id"] == "a"

    def test_prerequisites_are_capped_at_eight(self) -> None:
        points = [_kp(f"p{i}") for i in range(10)]
        target = _kp("z", *[p.id for p in points])
        progress = _progress(target, *points)
        snapshot = MasterySnapshotBuilder().from_progress(progress)
        _conforms(snapshot)
        assert [p["kp_id"] for p in snapshot["prerequisites"]] == [f"p{i}" for i in range(8)]

    def test_scored_mastery_below_the_bar_is_learning(self) -> None:
        progress = _progress(_kp("a"))
        progress.mastery_theta["a"] = 1100.0
        progress.quiz_attempts.append(_attempt("a"))
        fact = MasterySnapshotBuilder.mastery_fact(
            progress, progress.modules[0].knowledge_points[0]
        )
        assert fact["status"] == "learning" and 0 <= fact["level"] <= 1

    def test_a_voided_only_attempt_leaves_the_point_untested(self) -> None:
        progress = _progress(_kp("a"))
        progress.mastery_theta["a"] = 1000.0
        progress.quiz_attempts.append(_attempt("a", voided=True))
        fact = MasterySnapshotBuilder.mastery_fact(
            progress, progress.modules[0].knowledge_points[0]
        )
        assert fact == {"level": None, "status": "untested"}

    def test_an_uncounted_retry_of_a_voided_question_is_untested(self) -> None:
        """The first attempt claims the question even when voided; a retry of it
        is not counted for θ, so it is not a measurement here either."""
        progress = _progress(_kp("a"))
        progress.quiz_attempts.extend([_attempt("a", voided=True), _attempt("a")])
        fact = MasterySnapshotBuilder.mastery_fact(
            progress, progress.modules[0].knowledge_points[0]
        )
        assert fact == {"level": None, "status": "untested"}

    def test_unmigrated_point_records_give_no_ready_view(self, tmp_path, monkeypatch) -> None:
        """Legacy history not yet migrated is never shown as "not started"."""
        store = LearningStore(root=tmp_path)
        store.save(_progress(_kp("a"), _kp("b", "a")))
        original = store.load

        def pending(path_id: str):
            progress = original(path_id)
            progress._point_migration_pending = True
            return progress

        monkeypatch.setattr(store, "load", pending)
        snapshot = MasterySnapshotBuilder(store).build_strict("p1")
        assert snapshot == MasterySnapshotBuilder().unavailable("p1")
        _conforms(snapshot)
        with pytest.raises(ValueError):
            MasterySnapshotBuilder().from_progress(pending("p1"))

    def test_a_learner_claim_is_not_measured_mastery(self) -> None:
        from deeptutor.learning.models import LearnerMasteryOverride

        progress = _progress(_kp("a"))
        progress.learner_mastery_overrides["a"] = LearnerMasteryOverride(
            knowledge_point_id="a", note="I know this"
        )
        fact = MasterySnapshotBuilder.mastery_fact(
            progress, progress.modules[0].knowledge_points[0]
        )
        assert fact == {"level": None, "status": "untested"}

    @pytest.mark.parametrize(
        "points",
        [
            [_kp("a", complete=False)],
            [_kp("a", "a")],
            [_kp("a", "ghost")],
            [_kp("a", "b"), _kp("b", "a")],
        ],
    )
    def test_replan_required_path_sends_no_snapshot(
        self, tmp_path, points: list[KnowledgePoint]
    ) -> None:
        store = LearningStore(root=tmp_path)
        store.save(_progress(*points))
        snapshot = MasterySnapshotBuilder(store).build("p1")
        assert snapshot == {
            "schema": MasterySnapshotBuilder.SCHEMA,
            "path_id": "p1",
            "status": "unavailable",
        }
        _conforms(snapshot)
        assert MasterySnapshotBuilder(store).needs_replan("p1") is True

    def test_a_path_without_nodes_is_unavailable_not_an_empty_ready(self, tmp_path) -> None:
        store = LearningStore(root=tmp_path)
        store.save(LearningProgress(book_id="p1"))
        assert MasterySnapshotBuilder(store).build("p1")["status"] == "unavailable"

    def test_a_failing_notation_query_still_builds_the_snapshot(
        self, tmp_path, monkeypatch
    ) -> None:
        """Notation is best-effort. A broken query costs the field, never the snapshot."""
        store = LearningStore(root=tmp_path)
        store.save(_progress(_kp("a"), _kp("b", "a")))
        builder = MasterySnapshotBuilder(store)

        def boom(*, course_id: str = "", session_id: str = "") -> list[dict[str, Any]]:
            raise sqlite3.OperationalError("no such table: tm_notation")

        monkeypatch.setattr(builder, "notation_items", boom)
        snapshot = builder.build_strict("p1", course_id="c1", session_id="s1")
        assert snapshot["status"] == "ready"
        assert "notation" not in snapshot
        _conforms(snapshot)

    def test_notation_is_trimmed_to_the_byte_budget(self, monkeypatch) -> None:
        monkeypatch.setattr(MasterySnapshotBuilder, "MAX_BYTES", 2_000)
        builder = MasterySnapshotBuilder()
        snapshot = builder.from_progress(_progress(_kp("a")))
        snapshot["notation"] = [
            {"kind": "term", "norm_key": f"k{i}", "meaning": "x" * 100} for i in range(40)
        ]
        bounded = builder.bounded(snapshot)
        assert 0 < len(bounded["notation"]) < 40
        _conforms(bounded)

    def test_legacy_cursor_fields_are_ignored_and_empty_outline_has_no_current(self) -> None:
        builder = MasterySnapshotBuilder()
        progress = _progress(_kp("a"))
        progress.current_module_id, progress.current_kp_index = "m1", 5
        snapshot = builder.from_progress(progress)
        assert snapshot["current"]["kp_id"] == "a"
        _conforms(snapshot)
        progress.modules = []
        empty = builder.from_progress(progress)
        assert empty["current"] is None and empty["module_id"] is None
        _conforms(empty)

    def test_point_names_cover_every_listed_point(self) -> None:
        progress = _progress(_kp("a"), _kp("b", "a"))
        progress._point_records = [_turn("a", 1, coverage="complete")]
        snapshot = MasterySnapshotBuilder().from_progress(progress)
        assert MasterySnapshotBuilder.point_names(snapshot) == {
            "a": "Point a",
            "b": "Point b",
        }


class _Stream:
    def __init__(self) -> None:
        self.events: list[Any] = []

    async def emit(self, event: Any) -> None:
        self.events.append(event)


class _Context:
    def __init__(self, language: str) -> None:
        self.language = language


class TestSnapshotGate:
    def _run(
        self, monkeypatch, tmp_path, points: list[KnowledgePoint], language: str = "en"
    ) -> tuple[bool, _Stream, dict]:
        store = LearningStore(root=tmp_path)
        store.save(_progress(*points))
        monkeypatch.setattr(MasterySnapshotBuilder, "_learning_store", lambda self: store)
        return self._gate(language)

    @staticmethod
    def _gate(language: str) -> tuple[bool, _Stream, dict]:
        stream = _Stream()
        payload: dict = {"metadata": {"deeptutor": {}}}
        metadata = {"mastery_mode": True, "mastery_path_id": "p1"}
        handled = asyncio.run(
            TmMasteryCapability._gate_snapshot(stream, _Context(language), payload, metadata)
        )
        return handled, stream, payload

    def test_replan_path_answers_with_an_actionable_notice(self, monkeypatch, tmp_path) -> None:
        handled, stream, payload = self._run(
            monkeypatch, tmp_path, [_kp("a", complete=False)], "zh-CN"
        )
        assert handled is True
        assert "编辑模块" in stream.events[0].content and "大纲" in stream.events[0].content
        assert stream.events[0].metadata == {"replan_required": True}
        assert "mastery_snapshot" not in payload["metadata"]["deeptutor"]

    def test_notice_has_an_english_form(self, monkeypatch, tmp_path) -> None:
        handled, stream, _ = self._run(monkeypatch, tmp_path, [_kp("a", complete=False)])
        assert handled is True and "Edit modules" in stream.events[0].content

    def test_a_valid_path_gets_its_snapshot(self, monkeypatch, tmp_path) -> None:
        handled, stream, payload = self._run(monkeypatch, tmp_path, [_kp("a")])
        assert handled is False and stream.events == []
        assert payload["metadata"]["deeptutor"]["mastery_snapshot"]["status"] == "ready"

    def test_an_unreadable_path_answers_with_the_notice(self, monkeypatch) -> None:
        def boom(self):
            raise RuntimeError("db down")

        monkeypatch.setattr(MasterySnapshotBuilder, "_learning_store", boom)
        handled, stream, _ = self._gate("en")
        assert handled is True and stream.events

    def test_a_snapshot_that_fails_validation_answers_with_the_notice(
        self, monkeypatch, tmp_path
    ) -> None:
        store = LearningStore(root=tmp_path)
        store.save(_progress(_kp("a")))
        monkeypatch.setattr(MasterySnapshotBuilder, "_learning_store", lambda self: store)
        monkeypatch.setattr(
            MasterySnapshotBuilder, "from_progress", lambda self, progress: {"schema": "x"}
        )
        handled, stream, _ = self._gate("en")
        assert handled is True and stream.events

    def test_a_path_without_nodes_is_not_intercepted(self, monkeypatch, tmp_path) -> None:
        """Not intercepted, and the tutor is told plainly that there are no facts (v3 envelope)."""
        store = LearningStore(root=tmp_path)
        store.save(LearningProgress(book_id="p1"))
        monkeypatch.setattr(MasterySnapshotBuilder, "_learning_store", lambda self: store)
        handled, stream, payload = self._gate("en")
        assert handled is False and stream.events == []
        snapshot = payload["metadata"]["deeptutor"]["mastery_snapshot"]
        assert snapshot == MasterySnapshotBuilder().unavailable("p1")
        _conforms(snapshot)

    def test_unmigrated_records_reach_the_tutor_as_unavailable(self, monkeypatch, tmp_path) -> None:
        """The unavailable envelope is attached, so the tutor does not teach as if
        the learner's history were known."""
        store = LearningStore(root=tmp_path)
        store.save(_progress(_kp("a")))
        original = store.load

        def pending(path_id: str):
            progress = original(path_id)
            progress._point_migration_pending = True
            return progress

        monkeypatch.setattr(store, "load", pending)
        monkeypatch.setattr(MasterySnapshotBuilder, "_learning_store", lambda self: store)
        handled, stream, payload = self._gate("en")
        assert handled is False and stream.events == []
        assert payload["metadata"]["deeptutor"]["mastery_snapshot"] == {
            "schema": "deeptutor.mastery_snapshot.v3",
            "path_id": "p1",
            "status": "unavailable",
        }

    def test_a_failing_notation_query_does_not_intercept_the_answer(
        self, monkeypatch, tmp_path
    ) -> None:
        """The notation failure must not reach the gate's re-plan branch."""
        store = LearningStore(root=tmp_path)
        store.save(_progress(_kp("a")))
        monkeypatch.setattr(MasterySnapshotBuilder, "_learning_store", lambda self: store)

        def boom(self, *, course_id: str = "", session_id: str = "") -> list[dict[str, Any]]:
            raise sqlite3.OperationalError("no such table: tm_notation")

        monkeypatch.setattr(MasterySnapshotBuilder, "notation_items", boom)
        stream = _Stream()
        payload: dict = {"metadata": {"deeptutor": {}}}
        metadata = {
            "mastery_mode": True,
            "course": {"status": "bound", "path_id": "p1", "course_id": "c1"},
        }
        handled = asyncio.run(
            TmMasteryCapability._gate_snapshot(stream, _Context("en"), payload, metadata)
        )
        assert handled is False and stream.events == []
        snapshot = payload["metadata"]["deeptutor"]["mastery_snapshot"]
        assert snapshot["status"] == "ready" and "notation" not in snapshot

    def test_the_gate_passes_the_normalized_session_id(self, monkeypatch, tmp_path) -> None:
        """``introduced_in_session`` must compare against the id the write path stores, not the raw one."""
        store = LearningStore(root=tmp_path)
        store.save(_progress(_kp("a")))
        monkeypatch.setattr(MasterySnapshotBuilder, "_learning_store", lambda self: store)
        seen: dict[str, str] = {}

        def record(self, *, course_id: str = "", session_id: str = "") -> list[dict[str, Any]]:
            seen["course_id"], seen["session_id"] = course_id, session_id
            return []

        monkeypatch.setattr(MasterySnapshotBuilder, "notation_items", record)
        context = _Context("en")
        context.session_id = "  s1  "
        stream = _Stream()
        payload: dict = {"metadata": {"deeptutor": {}}}
        metadata = {
            "mastery_mode": True,
            "course": {"status": "bound", "path_id": "p1", "course_id": "c1"},
        }
        handled = asyncio.run(
            TmMasteryCapability._gate_snapshot(stream, context, payload, metadata)
        )
        assert handled is False
        assert seen == {"course_id": "c1", "session_id": "s1"}
