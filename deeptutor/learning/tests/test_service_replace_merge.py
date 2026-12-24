# Modified by the Gradus project, 2026.
"""Tests for the unified LearningService pipeline.

Covers module replacement (replace_modules / init_modules both have replace
semantics and purge stale per-KP state), the per-objective Elo mastery policy,
and the fail-closed grade_and_record pipeline that
records an attempt, recomputes mastery, advances the spaced-repetition state,
rebuilds the review queue, and persists.
"""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from deeptutor.learning.models import (
    ErrorRecord,
    ErrorType,
    KnowledgePoint,
    KnowledgeType,
    LearningModule,
    LearningProgress,
    MasteryInteraction,
    PendingQuestion,
    RepetitionState,
    ReviewTask,
)
from deeptutor.learning.scheduler import SpacedRepetitionScheduler
from deeptutor.learning.service import LearningService
from deeptutor.learning.storage import LearningStore


class _StubJudge:
    """Semantic-judge stand-in: a fixed verdict per learner answer."""

    def __init__(self, verdicts: dict[str, str]) -> None:
        self.verdicts = verdicts

    def __call__(self, answer: str) -> dict:
        from deeptutor.learning.semantic_assessment import Verdict

        return Verdict(
            result=self.verdicts[answer], confidence=1.0, feedback="stub judge"
        ).receipt()


# Short answers are credited only through a semantic verdict.
_JUDGE = _StubJudge({'paris': 'correct', 'london': 'incorrect'})



def _make_kp(kp_id: str, module_id: str = "m1") -> KnowledgePoint:
    return KnowledgePoint(
        id=kp_id, name=f"KP {kp_id}", type=KnowledgeType.CONCEPT, module_id=module_id
    )


def _make_module(mod_id: str, kp_ids: list[str]) -> LearningModule:
    return LearningModule(
        id=mod_id,
        name=f"Module {mod_id}",
        order=0,
        knowledge_points=[_make_kp(kid, mod_id) for kid in kp_ids],
    )


def _make_named_module(mod_id: str, points: list[tuple[str, str]]) -> LearningModule:
    return LearningModule(
        id=mod_id,
        name=f"Module {mod_id}",
        order=0,
        knowledge_points=[
            KnowledgePoint(id=kp_id, name=name, type=KnowledgeType.MEMORY, module_id=mod_id)
            for kp_id, name in points
        ],
    )


# ── replace_modules / init_modules (replace semantics) ────────────────────


class TestReplaceModules:
    @staticmethod
    def _pending(question_id: str = "q1", kp_id: str = "kp2") -> PendingQuestion:
        return PendingQuestion(
            question_id=question_id,
            knowledge_point_id=kp_id,
            module_id="m1",
            prompt="Explain it",
            expected_answer="Clearly",
        )

    def test_route_reorder_keeps_current_objective_and_pending_interaction(self, tmp_path: Path):
        store = LearningStore(root=tmp_path)
        service = LearningService(store)
        service.replace_modules_for_path(
            "test", [_make_module("m1", ["kp1", "kp2"])], event_type="seed"
        )

        def prepare(tx):
            tx.progress.current_module_id = "m1"
            tx.progress.current_kp_index = 1
            tx.progress.pending_question = self._pending()
            tx.put_interaction(
                MasteryInteraction(
                    interaction_id="q1",
                    path_id="test",
                    question=self._pending(),
                    session_id="session-1",
                )
            )
            tx.touch()

        store.mutate("test", prepare)

        progress = service.replace_modules_for_path(
            "test", [_make_module("m1", ["kp2", "kp1"])], event_type="topic.map_edited"
        )

        assert progress.current_module_id == "m1"
        assert progress.current_kp_index == 0
        assert progress.pending_question is not None
        assert progress.pending_question.knowledge_point_id == "kp2"
        assert store.get_active_interaction("test") is not None

    def test_route_deletion_abandons_only_removed_pending_objective(self, tmp_path: Path):
        store = LearningStore(root=tmp_path)
        service = LearningService(store)
        service.replace_modules_for_path("test", [_make_module("m1", ["kp1", "kp2"])])

        def prepare(tx):
            tx.progress.current_module_id = "m1"
            tx.progress.current_kp_index = 1
            tx.progress.pending_question = self._pending()
            tx.put_interaction(
                MasteryInteraction(
                    interaction_id="q1",
                    path_id="test",
                    question=self._pending(),
                    session_id="session-1",
                )
            )
            tx.touch()

        store.mutate("test", prepare)

        progress = service.replace_modules_for_path(
            "test", [_make_module("m1", ["kp1"])], event_type="topic.map_edited"
        )

        assert progress.current_kp_index == 0
        assert progress.pending_question is None
        assert store.get_active_interaction("test") is None

    def test_append_to_empty_path_selects_first_module(self, tmp_path: Path):
        store = LearningStore(root=tmp_path)
        progress = LearningService(store).replace_modules_for_path(
            "test",
            [_make_module("incoming", ["incoming-kp"])],
            append=True,
        )

        assert progress.current_module_id == "test_m0"
        assert progress.current_kp_index == 0

    def test_atomic_appends_rebase_ids_without_losing_modules(self, tmp_path: Path):
        store = LearningStore(root=tmp_path)
        service = LearningService(store)
        service.replace_modules_for_path("test", [_make_module("seed", ["seed-kp"])])

        def append(index: int) -> None:
            LearningService(store).replace_modules_for_path(
                "test",
                [_make_module(f"incoming-{index}", [f"incoming-kp-{index}"])],
                append=True,
            )

        with ThreadPoolExecutor(max_workers=2) as executor:
            list(executor.map(append, [1, 2]))

        progress = store.load("test")
        assert progress is not None
        assert len(progress.modules) == 3
        assert [module.id for module in progress.modules] == [
            "seed",
            "test_m1",
            "test_m2",
        ]
        assert {kp.id for module in progress.modules[1:] for kp in module.knowledge_points} == {
            "test_m1_kp0",
            "test_m2_kp0",
        }

    def test_init_modules_replaces_existing_modules(self, tmp_path: Path):
        store = LearningStore(root=tmp_path)
        service = LearningService(store)
        progress = LearningProgress(book_id="test")

        service.init_modules(progress, [_make_module("m1", ["kp1"])])
        assert len(progress.modules) == 1
        service.init_modules(progress, [_make_module("m2", ["kp2"])])
        assert [m.id for m in progress.modules] == ["m2"]
        assert "kp1" not in progress.knowledge_types
        assert "kp2" in progress.knowledge_types

    def test_init_modules_matches_replace_semantics(self, tmp_path: Path):
        """init_modules is a thin alias for replace_modules."""
        store = LearningStore(root=tmp_path)
        service = LearningService(store)
        progress = LearningProgress(book_id="test")

        service.init_modules(progress, [_make_module("m1", ["kp1"]), _make_module("m2", ["kp2"])])
        progress.mastery_levels["kp1"] = 0.8

        service.init_modules(progress, [_make_module("m3", ["kp3"])])
        assert [m.id for m in progress.modules] == ["m3"]
        assert "kp1" not in progress.mastery_levels
        assert "kp3" in progress.knowledge_types

    def test_replace_removes_old_modules(self, tmp_path: Path):
        store = LearningStore(root=tmp_path)
        service = LearningService(store)
        progress = LearningProgress(book_id="test")

        service.replace_modules(
            progress, [_make_module("m1", ["kp1"]), _make_module("m2", ["kp2"])]
        )
        assert len(progress.modules) == 2

        service.replace_modules(progress, [_make_module("m3", ["kp3"])])
        assert len(progress.modules) == 1
        assert progress.modules[0].id == "m3"

    def test_replace_cleans_stale_mastery(self, tmp_path: Path):
        store = LearningStore(root=tmp_path)
        service = LearningService(store)
        progress = LearningProgress(book_id="test")

        service.replace_modules(progress, [_make_module("m1", ["kp1"])])
        progress.mastery_levels["kp1"] = 0.8

        service.replace_modules(progress, [_make_module("m2", ["kp2"])])
        assert "kp1" not in progress.mastery_levels

    def test_replace_cleans_stale_knowledge_types(self, tmp_path: Path):
        store = LearningStore(root=tmp_path)
        service = LearningService(store)
        progress = LearningProgress(book_id="test")

        service.replace_modules(progress, [_make_module("m1", ["kp1"])])
        assert "kp1" in progress.knowledge_types

        service.replace_modules(progress, [_make_module("m2", ["kp2"])])
        assert "kp1" not in progress.knowledge_types
        assert "kp2" in progress.knowledge_types

    def test_replace_cleans_stale_repetition_states(self, tmp_path: Path):
        store = LearningStore(root=tmp_path)
        service = LearningService(store)
        progress = LearningProgress(book_id="test")

        service.replace_modules(progress, [_make_module("m1", ["kp1"])])
        progress.repetition_states["kp1"] = RepetitionState(
            interval_index=0, consecutive_correct=0, consecutive_wrong=0, next_review_at=0
        )

        service.replace_modules(progress, [_make_module("m2", ["kp2"])])
        assert "kp1" not in progress.repetition_states

    def test_replace_cleans_stale_learning_evidence(self, tmp_path: Path):
        from deeptutor.learning.models import LearningEvidence

        store = LearningStore(root=tmp_path)
        service = LearningService(store)
        progress = LearningProgress(book_id="test")

        service.replace_modules(progress, [_make_module("m1", ["kp1"])])
        progress.learning_evidence.append(
            LearningEvidence(knowledge_point_id="kp1", result="correct")
        )

        service.replace_modules(progress, [_make_module("m2", ["kp2"])])
        assert progress.learning_evidence == []

    def test_replace_cleans_stale_error_records(self, tmp_path: Path):
        store = LearningStore(root=tmp_path)
        service = LearningService(store)
        progress = LearningProgress(book_id="test")

        service.replace_modules(progress, [_make_module("m1", ["kp1"])])
        progress.error_records.append(
            ErrorRecord(
                id="er1",
                question_id="q1",
                knowledge_point_id="kp1",
                module_id="m1",
                error_type=ErrorType.APPLICATION_ERROR,
            )
        )

        service.replace_modules(progress, [_make_module("m2", ["kp2"])])
        assert len(progress.error_records) == 0

    def test_replace_cleans_stale_feynman_retries(self, tmp_path: Path):
        store = LearningStore(root=tmp_path)
        service = LearningService(store)
        progress = LearningProgress(book_id="test")

        service.replace_modules(progress, [_make_module("m1", ["kp1"])])
        progress.feynman_retries["kp1"] = 2

        service.replace_modules(progress, [_make_module("m2", ["kp2"])])
        assert "kp1" not in progress.feynman_retries

    def test_replace_cleans_stale_feynman_explanations(self, tmp_path: Path):
        store = LearningStore(root=tmp_path)
        service = LearningService(store)
        progress = LearningProgress(book_id="test")

        service.replace_modules(progress, [_make_module("m1", ["kp1"])])
        progress.feynman_explanations["kp1"] = "user explanation text"

        service.replace_modules(progress, [_make_module("m2", ["kp2"])])
        assert "kp1" not in progress.feynman_explanations

    def test_replace_cleans_stale_review_queue(self, tmp_path: Path):
        store = LearningStore(root=tmp_path)
        service = LearningService(store)
        progress = LearningProgress(book_id="test")

        service.replace_modules(progress, [_make_module("m1", ["kp1"])])
        progress.review_queue.append(
            ReviewTask(
                id="rt1",
                knowledge_point_id="kp1",
                knowledge_type=KnowledgeType.CONCEPT,
                due_at=0,
                priority=1,
                state=RepetitionState(
                    interval_index=0, consecutive_correct=0, consecutive_wrong=0, next_review_at=0
                ),
            )
        )

        service.replace_modules(progress, [_make_module("m2", ["kp2"])])
        assert len(progress.review_queue) == 0

    def test_replace_clears_stage_failure_records(self, tmp_path: Path):
        store = LearningStore(root=tmp_path)
        service = LearningService(store)
        progress = LearningProgress(book_id="test")

        service.replace_modules(progress, [_make_module("m1", ["kp1"])])
        progress.stage_failure_counts["explain"] = 4
        progress.stage_failure_notes["explain"] = "timeout"

        service.replace_modules(progress, [_make_module("m2", ["kp2"])])
        assert progress.stage_failure_counts == {}
        assert progress.stage_failure_notes == {}

    def test_replace_preserves_new_module_kps(self, tmp_path: Path):
        store = LearningStore(root=tmp_path)
        service = LearningService(store)
        progress = LearningProgress(book_id="test")

        service.replace_modules(progress, [_make_module("m1", ["kp1"])])
        assert "kp1" in progress.knowledge_types
        assert progress.modules[0].knowledge_points[0].id == "kp1"

    def test_replace_keeps_state_for_surviving_kps(self, tmp_path: Path):
        """A KP that exists in both the old and new module set keeps its state."""
        store = LearningStore(root=tmp_path)
        service = LearningService(store)
        progress = LearningProgress(book_id="test")

        service.replace_modules(progress, [_make_module("m1", ["kp1", "kp2"])])
        progress.mastery_levels["kp1"] = 0.8
        progress.mastery_levels["kp2"] = 0.3

        # kp1 survives into the new module set, kp2 is dropped.
        service.replace_modules(progress, [_make_module("m2", ["kp1"])])
        assert progress.mastery_levels["kp1"] == 0.8
        assert "kp2" not in progress.mastery_levels

    def test_semantic_replace_does_not_reuse_positional_id_for_new_content(self, tmp_path: Path):
        store = LearningStore(root=tmp_path)
        service = LearningService(store)
        service.replace_modules_for_path(
            "test",
            [_make_named_module("test_m0", [("test_m0_kp0", "Truth tables")])],
            identity_mode="semantic",
        )

        def seed(tx):
            tx.progress.mastery_levels["test_m0_kp0"] = 1.0
            tx.touch()

        store.mutate("test", seed)
        progress = service.replace_modules_for_path(
            "test",
            [_make_named_module("test_m0", [("test_m0_kp0", "Karnaugh maps")])],
            identity_mode="semantic",
        )
        new_id = progress.modules[0].knowledge_points[0].id
        assert new_id != "test_m0_kp0"
        assert "test_m0_kp0" not in progress.mastery_levels
        assert new_id not in progress.mastery_levels

    def test_semantic_replace_reorder_preserves_evidence_by_fingerprint(self, tmp_path: Path):
        store = LearningStore(root=tmp_path)
        service = LearningService(store)
        service.replace_modules_for_path(
            "test",
            [
                _make_named_module(
                    "test_m0",
                    [("test_m0_kp0", "Truth tables"), ("test_m0_kp1", "De Morgan")],
                )
            ],
            identity_mode="semantic",
        )

        def seed(tx):
            tx.progress.mastery_levels["test_m0_kp0"] = 0.8
            tx.progress.mastery_levels["test_m0_kp1"] = 0.4
            tx.touch()

        store.mutate("test", seed)
        progress = service.replace_modules_for_path(
            "test",
            [
                _make_named_module(
                    "test_m0",
                    [("test_m0_kp0", "De Morgan"), ("test_m0_kp1", "Truth tables")],
                )
            ],
            identity_mode="semantic",
        )
        names = [kp.name for kp in progress.modules[0].knowledge_points]
        ids = [kp.id for kp in progress.modules[0].knowledge_points]
        assert names == ["De Morgan", "Truth tables"]
        assert ids == ["test_m0_kp1", "test_m0_kp0"]
        assert progress.mastery_levels["test_m0_kp0"] == 0.8
        assert progress.mastery_levels["test_m0_kp1"] == 0.4


# ── mastery policy (Elo per knowledge point) ──────────────────────────────


class TestMasteryPolicy:
    def _service_with_attempts(self, tmp_path: Path, kp_id: str, outcomes: list[bool]):
        store = LearningStore(root=tmp_path)
        service = LearningService(store)
        progress = LearningProgress(book_id=f"test-{kp_id}")
        service.replace_modules(progress, [_make_module("m1", [kp_id])])
        for index, correct in enumerate(outcomes):
            service.grade_and_record(
                progress,
                question_id=f"q{index}",
                knowledge_point_id=kp_id,
                module_id="m1",
                user_answer="A" if correct else "B",
                expected_answer="A",
                question_type="choice",
            )
        return service, progress

    def test_no_attempts_is_the_seed_baseline(self, tmp_path: Path):
        service, progress = self._service_with_attempts(tmp_path, "kp1", [])
        assert service.calculate_mastery(progress, "kp1") == pytest.approx(
            0.26666666666666666
        )
        assert progress.mastery_theta["kp1"] == pytest.approx(1000.0)

    def test_single_correct_attempt_moves_theta_by_the_elo_delta(self, tmp_path: Path):
        """One correct level-3 answer is evidence, not instant mastery."""
        service, progress = self._service_with_attempts(tmp_path, "kp1", [True])
        assert service.calculate_mastery(progress, "kp1") == pytest.approx(
            0.3639142732776054
        )
        assert progress.mastery_theta["kp1"] == pytest.approx(1072.93570495820396)

    def test_single_wrong_attempt_lowers_theta(self, tmp_path: Path):
        service, progress = self._service_with_attempts(tmp_path, "kp1", [False])
        assert service.calculate_mastery(progress, "kp1") == pytest.approx(
            0.23591427327760522
        )
        assert progress.mastery_theta["kp1"] == pytest.approx(976.9357049582039)

    def test_two_correct_attempts_accumulate(self, tmp_path: Path):
        service, progress = self._service_with_attempts(tmp_path, "kp1", [True, True])
        assert service.calculate_mastery(progress, "kp1") == pytest.approx(
            0.4503298104160889
        )

    def test_three_correct_attempts_accumulate(self, tmp_path: Path):
        service, progress = self._service_with_attempts(tmp_path, "kp1", [True, True, True])
        assert service.calculate_mastery(progress, "kp1") == pytest.approx(
            0.5256760083390907
        )

    def test_more_correct_attempts_score_higher(self, tmp_path: Path):
        """A mostly-correct mixed history rates strictly above a mostly-wrong one."""

        def expected_theta(outcomes: list[bool]) -> float:
            theta = 1000.0
            for correct in outcomes:
                p = 1 / (1 + 10 ** ((1200.0 - theta) / 400))
                theta += 96 * ((1.0 if correct else 0.0) - p)
            return theta

        mostly_right, p_right = self._service_with_attempts(
            tmp_path, "kp1", [True, True, False]
        )
        mostly_wrong, p_wrong = self._service_with_attempts(
            tmp_path, "kp2", [False, False, True]
        )

        right_score = mostly_right.calculate_mastery(p_right, "kp1")
        wrong_score = mostly_wrong.calculate_mastery(p_wrong, "kp2")

        assert p_right.mastery_theta["kp1"] == pytest.approx(expected_theta([True, True, False]))
        assert p_wrong.mastery_theta["kp2"] == pytest.approx(expected_theta([False, False, True]))
        assert right_score > wrong_score


# ── grade_and_record (unified fail-closed pipeline) ───────────────────────


class TestGradeAndRecord:
    def _progress(self, tmp_path: Path):
        store = LearningStore(root=tmp_path)
        service = LearningService(store)
        progress = LearningProgress(book_id="book1")
        service.replace_modules(progress, [_make_module("m1", ["kp1"])])
        return store, service, progress

    def test_correct_answer_records_and_updates_mastery(self, tmp_path: Path):
        store, service, progress = self._progress(tmp_path)

        result = service.grade_and_record(
            progress,
            question_id="q1",
            knowledge_point_id="kp1",
            module_id="m1",
            user_answer="paris",
            expected_answer="paris",
            verdict=_JUDGE("paris"),
        )

        assert result is True
        assert len(progress.quiz_attempts) == 1
        assert progress.quiz_attempts[0].is_correct is True
        # One correct level-3 answer moves θ from 1000 to 1036.47.
        assert progress.mastery_levels["kp1"] == pytest.approx(0.3639142732776054)
        assert progress.mastery_theta["kp1"] == pytest.approx(1072.93570495820396)
        # Pipeline persists.
        loaded = store.load("book1")
        assert loaded is not None
        assert len(loaded.quiz_attempts) == 1

    def test_wrong_answer_records_error_with_application_type(self, tmp_path: Path):
        store, service, progress = self._progress(tmp_path)

        result = service.grade_and_record(
            progress,
            question_id="q1",
            knowledge_point_id="kp1",
            module_id="m1",
            user_answer="london",
            expected_answer="paris",
            verdict=_JUDGE("london"),
        )

        assert result is False
        assert len(progress.error_records) == 1
        assert progress.error_records[0].error_type == ErrorType.APPLICATION_ERROR
        assert progress.error_records[0].status == "active"

    def test_blank_wrong_answer_is_metacognitive(self, tmp_path: Path):
        store, service, progress = self._progress(tmp_path)

        result = service.grade_and_record(
            progress,
            question_id="q1",
            knowledge_point_id="kp1",
            module_id="m1",
            user_answer="   ",
            expected_answer="paris",
        )

        assert result is False
        assert progress.error_records[0].error_type == ErrorType.METACOGNITIVE

    def test_fail_closed_when_no_expected_answer(self, tmp_path: Path):
        """With no stored expected answer, grading must record wrong, never right."""
        store, service, progress = self._progress(tmp_path)

        result = service.grade_and_record(
            progress,
            question_id="q1",
            knowledge_point_id="kp1",
            module_id="m1",
            user_answer="anything",
            expected_answer="",
        )

        assert result is False
        assert progress.quiz_attempts[0].is_correct is False

    def test_correct_answer_graduates_active_error_record(self, tmp_path: Path):
        store, service, progress = self._progress(tmp_path)

        # First answer is wrong -> opens an active error record.
        service.grade_and_record(
            progress,
            question_id="q1",
            knowledge_point_id="kp1",
            module_id="m1",
            user_answer="london",
            expected_answer="paris",
            verdict=_JUDGE("london"),
        )
        assert progress.error_records[0].status == "active"

        # Second answer is correct -> graduates the record.
        service.grade_and_record(
            progress,
            question_id="q1",
            knowledge_point_id="kp1",
            module_id="m1",
            user_answer="paris",
            expected_answer="paris",
            verdict=_JUDGE("paris"),
        )
        assert progress.error_records[0].status == "graduated"

    def test_scheduler_advances_state_and_rebuilds_review_queue(self, tmp_path: Path):
        store, service, progress = self._progress(tmp_path)
        scheduler = SpacedRepetitionScheduler()

        service.grade_and_record(
            progress,
            question_id="q1",
            knowledge_point_id="kp1",
            module_id="m1",
            user_answer="paris",
            expected_answer="paris",
            verdict=_JUDGE("paris"),
            scheduler=scheduler,
        )

        # A repetition state was created and the review queue rebuilt for it.
        assert "kp1" in progress.repetition_states
        assert progress.repetition_states["kp1"].consecutive_correct == 1
        assert [t.knowledge_point_id for t in progress.review_queue] == ["kp1"]

    def test_no_scheduler_leaves_review_state_untouched(self, tmp_path: Path):
        store, service, progress = self._progress(tmp_path)

        service.grade_and_record(
            progress,
            question_id="q1",
            knowledge_point_id="kp1",
            module_id="m1",
            user_answer="paris",
            expected_answer="paris",
            verdict=_JUDGE("paris"),
        )

        assert progress.repetition_states == {}
        assert progress.review_queue == []
