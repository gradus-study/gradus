"""Elo wiring: counting, seeding, re-grade, policy and snapshot. Synthetic fixtures only."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json

import pytest

from deeptutor.adapters.tm_service.learning_draft_contract import MasterySnapshotV3
from deeptutor.adapters.tm_service.snapshot import MasterySnapshotBuilder
from deeptutor.learning.elo import EloMastery
from deeptutor.learning.models import (
    KnowledgeKind,
    KnowledgePoint,
    KnowledgeType,
    KnowledgeWeight,
    LearningModule,
    LearningProgress,
    QuizAttempt,
)
from deeptutor.learning.policy import display_mastery, is_assessed_mastered, is_mastered
from deeptutor.learning.service import LearningService
from deeptutor.learning.storage import LearningStore
from tests.contracts.helpers import CONTRACTS, errors


def _progress(mastery_theta: dict[str, float] | None = None) -> LearningProgress:
    progress = LearningProgress(book_id="path1", name="SYNTH path")
    progress.modules = [
        LearningModule(
            id="m1",
            name="SYNTH module",
            order=0,
            knowledge_points=[
                KnowledgePoint(
                    id="kp1",
                    name="SYNTH objective",
                    type=KnowledgeType.MEMORY,
                    module_id="m1",
                    kind=KnowledgeKind.CONCEPT,
                    weight=KnowledgeWeight.NORMAL,
                )
            ],
        )
    ]
    progress.knowledge_types["kp1"] = KnowledgeType.MEMORY
    if mastery_theta:
        progress.mastery_theta.update(mastery_theta)
    return progress


def _service(tmp_path) -> LearningService:
    return LearningService(LearningStore(root=tmp_path))


def _record(
    service: LearningService,
    progress: LearningProgress,
    *,
    question_id: str,
    correct: bool = True,
    question_type: str = "choice",
    difficulty_level: int | None = 3,
    practice_only: bool = False,
    assistance_used: bool = False,
    exercise_id: str = "",
):
    return service._apply_grade(
        progress,
        question_id=question_id,
        knowledge_point_id="kp1",
        module_id="m1",
        user_answer="A" if correct else "B",
        expected_answer="A",
        question_type=question_type,
        difficulty_level=difficulty_level,
        practice_only=practice_only,
        assistance_used=assistance_used,
        exercise_id=exercise_id,
    )


class TestRecording:
    def test_first_attempt_seeds_theta_and_stores_delta(self, tmp_path):
        service = _service(tmp_path)
        progress = _progress()
        _record(service, progress, question_id="q1")
        attempt = progress.quiz_attempts[0]
        expected_delta = 96 * (1 - 1 / (1 + 10 ** 0.5))
        assert progress.theta_seed["kp1"] == 1000.0
        assert attempt.theta_before == 1000.0
        assert attempt.difficulty_level == 3
        assert attempt.score_fraction == 1.0
        assert attempt.ai_graded is False
        assert attempt.elo_delta == pytest.approx(expected_delta)
        assert progress.mastery_theta["kp1"] == pytest.approx(1000.0 + expected_delta)
        assert progress.mastery_levels["kp1"] == pytest.approx(
            EloMastery().theta_to_level01(1000.0 + expected_delta)
        )

    def test_retry_on_the_same_question_never_counts(self, tmp_path):
        service = _service(tmp_path)
        progress = _progress()
        _record(service, progress, question_id="q1")
        theta_after_first = progress.mastery_theta["kp1"]
        _record(service, progress, question_id="q1")
        retry = progress.quiz_attempts[-1]
        assert retry.elo_delta is None
        assert progress.mastery_theta["kp1"] == pytest.approx(theta_after_first)

    def test_voided_attempt_is_excluded(self, tmp_path):
        service = _service(tmp_path)
        progress = _progress()
        _record(service, progress, question_id="q1")
        assert progress.mastery_theta["kp1"] > 1000.0
        progress.quiz_attempts[0].voided = True
        level = service.calculate_mastery(progress, "kp1")
        assert progress.mastery_theta["kp1"] == pytest.approx(1000.0)
        assert level == pytest.approx(EloMastery().theta_to_level01(1000.0))

    def test_non_independent_attempt_never_counts(self, tmp_path):
        service = _service(tmp_path)
        progress = _progress()
        _record(service, progress, question_id="q1", assistance_used=True)
        attempt = progress.quiz_attempts[0]
        assert attempt.independent is False
        assert attempt.elo_delta is None
        assert progress.mastery_theta["kp1"] == pytest.approx(1000.0)

    def test_practice_only_attempt_never_counts(self, tmp_path):
        service = _service(tmp_path)
        progress = _progress()
        _record(service, progress, question_id="q1", practice_only=True)
        assert progress.quiz_attempts[0].independent is False
        assert progress.quiz_attempts[0].elo_delta is None
        assert "kp1" not in progress.mastery_theta

    def test_ai_grade_below_confidence_floor_never_counts(self, tmp_path):
        service = _service(tmp_path)
        progress = _progress()
        progress.quiz_attempts.extend(
            [
                QuizAttempt(
                    question_id="q-low",
                    knowledge_point_id="kp1",
                    is_correct=True,
                    difficulty_level=3,
                    ai_graded=True,
                    grade_confidence=0.79,
                    elo_delta=20.0,
                ),
                QuizAttempt(
                    question_id="q-floor",
                    knowledge_point_id="kp1",
                    is_correct=True,
                    difficulty_level=3,
                    ai_graded=True,
                    grade_confidence=0.8,
                    elo_delta=5.0,
                ),
            ]
        )
        service.calculate_mastery(progress, "kp1")
        assert progress.mastery_theta["kp1"] == pytest.approx(1005.0)

    def test_k_switches_after_five_counted_attempts_in_order(self, tmp_path):
        service = _service(tmp_path)
        progress = _progress()
        for index in range(6):
            _record(service, progress, question_id=f"q{index}")
        theta = 1000.0
        for index in range(5):
            p = 1 / (1 + 10 ** ((1200 - theta) / 400))
            delta = 96 * (1 - p)
            assert progress.quiz_attempts[index].elo_delta == pytest.approx(delta)
            theta += delta
        p = 1 / (1 + 10 ** ((1200 - theta) / 400))
        assert progress.quiz_attempts[5].elo_delta == pytest.approx(48 * (1 - p))

    def test_grade_and_record_passes_level_and_applies_the_ai_noise_band(self, tmp_path):
        service = _service(tmp_path)
        progress = _progress()
        progress.theta_seed["kp1"] = 800.0
        service.grade_and_record(
            progress,
            question_id="q1",
            knowledge_point_id="kp1",
            module_id="m1",
            user_answer="SYNTH answer",
            expected_answer="SYNTH key",
            question_type="short",
            verdict={
                "result": "partial",
                "final": True,
                "confidence": 0.9,
                "feedback": "SYNTH feedback",
                "judge": {"engine": "jev", "s": 0.55},
            },
            difficulty_level=1,
        )
        attempt = progress.quiz_attempts[-1]
        assert attempt.difficulty_level == 1
        assert attempt.ai_graded is True
        assert attempt.score_fraction == pytest.approx(0.55)
        assert attempt.elo_delta == 0.0

        deterministic = _progress()
        deterministic.theta_seed["kp1"] = 800.0
        service._apply_grade(
            deterministic,
            question_id="q1",
            knowledge_point_id="kp1",
            module_id="m1",
            user_answer="SYNTH answer",
            expected_answer="SYNTH key",
            question_type="short",
            difficulty_level=1,
            ai_graded=False,
            score_fraction=0.55,
        )
        assert deterministic.quiz_attempts[-1].elo_delta == pytest.approx(4.8)


class TestLegacySeed:
    def test_seed_comes_from_legacy_mastery_once(self, tmp_path):
        service = _service(tmp_path)
        progress = _progress()
        progress.mastery_levels["kp1"] = 0.5
        progress.quiz_attempts.append(
            QuizAttempt(question_id="old", knowledge_point_id="kp1", is_correct=True)
        )
        level = service.calculate_mastery(progress, "kp1")
        assert progress.theta_seed["kp1"] == 1200.0
        assert progress.mastery_theta["kp1"] == pytest.approx(1200.0)
        assert level == pytest.approx(EloMastery().theta_to_level01(1200.0))

    def test_untouched_objective_starts_at_theta_zero_attempts(self, tmp_path):
        service = _service(tmp_path)
        progress = _progress()
        level = service.calculate_mastery(progress, "kp1")
        assert progress.theta_seed["kp1"] == 1000.0
        assert progress.mastery_theta["kp1"] == pytest.approx(1000.0)
        assert level == pytest.approx(EloMastery().theta_to_level01(1000.0))


class TestRegrade:
    def test_regrade_changes_only_that_attempts_delta(self, tmp_path):
        service = _service(tmp_path)
        progress = _progress()
        for index in range(3):
            _record(service, progress, question_id=f"q{index}", correct=False)
        before = [attempt.elo_delta for attempt in progress.quiz_attempts]
        before_thetas = [attempt.theta_before for attempt in progress.quiz_attempts]
        theta = service.regrade_attempt(
            progress,
            "kp1",
            1,
            score_fraction=1.0,
            ai_graded=False,
            rationale="SYNTH regrade",
        )
        after = [attempt.elo_delta for attempt in progress.quiz_attempts]
        assert after[0] == before[0]
        assert after[2] == before[2]
        assert after[1] != before[1]
        assert [attempt.theta_before for attempt in progress.quiz_attempts] == before_thetas
        assert progress.quiz_attempts[1].grade_rationale == "SYNTH regrade"
        assert theta == pytest.approx(
            progress.theta_seed["kp1"] + sum(delta for delta in after if delta is not None)
        )
        assert progress.mastery_theta["kp1"] == pytest.approx(theta)


class TestReviewRegressions:
    def test_regrade_reuses_the_k_used_at_record_time(self, tmp_path):
        service = _service(tmp_path)
        progress = _progress()
        for index in range(7):
            _record(service, progress, question_id=f"q{index}", difficulty_level=5)
        sixth = progress.quiz_attempts[5]
        recorded = sixth.elo_delta
        assert sixth.elo_k == 48.0
        progress.quiz_attempts[0].voided = True
        service.regrade_attempt(progress, "kp1", 5, score_fraction=1.0, ai_graded=False)
        assert sixth.elo_delta == pytest.approx(recorded)
        assert sixth.elo_delta == pytest.approx(34.74, abs=0.01)

    def test_legacy_attempt_without_elo_k_falls_back_to_current_index(self, tmp_path):
        service = _service(tmp_path)
        progress = _progress()
        _record(service, progress, question_id="q0", correct=False)
        attempt = progress.quiz_attempts[0]
        attempt.elo_k = None
        service.regrade_attempt(progress, "kp1", 0, score_fraction=1.0, ai_graded=False)
        assert attempt.elo_k == 96.0

    def test_assisted_first_attempt_claims_the_question(self, tmp_path):
        service = _service(tmp_path)
        progress = _progress()
        _record(service, progress, question_id="q1", correct=False, assistance_used=True)
        _record(service, progress, question_id="q1", correct=True)
        assert progress.quiz_attempts[1].elo_delta is None
        assert service.counted_attempts(progress.quiz_attempts, "kp1") == []

    def test_same_exercise_under_a_new_question_id_is_a_retry(self, tmp_path):
        service = _service(tmp_path)
        progress = _progress()
        _record(service, progress, question_id="q1", exercise_id="ex9")
        _record(service, progress, question_id="q2", exercise_id="ex9")
        assert progress.quiz_attempts[0].exercise_id == "ex9"
        assert progress.quiz_attempts[1].elo_delta is None
        _record(service, progress, question_id="q3", exercise_id="ex10")
        assert progress.quiz_attempts[2].elo_delta is not None

    def test_displayed_threshold_matches_the_theta_gate(self):
        from deeptutor.learning.policy import gate_threshold

        progress = _progress({"kp1": 1400.0})
        kp = progress.modules[0].knowledge_points[0]
        assert gate_threshold(kp.type, progress.mastery_theta.get(kp.id)) == pytest.approx(
            EloMastery().theta_to_level01(1400.0)
        )
        assert gate_threshold(kp.type) == 0.9


class TestSecondReviewRegressions:
    def test_legacy_qualitative_pass_does_not_seed_theta(self, tmp_path):
        from deeptutor.learning.policy import is_assessed_mastered

        service = _service(tmp_path)
        progress = _progress()
        kp = progress.modules[0].knowledge_points[0]
        kp.type = KnowledgeType.CONCEPT
        progress.knowledge_types["kp1"] = KnowledgeType.CONCEPT
        progress.quiz_attempts.append(
            QuizAttempt(
                question_id="old", knowledge_point_id="kp1", module_id="m1", is_correct=False
            )
        )
        progress.qualitative_mastery["kp1"] = True
        progress.mastery_levels["kp1"] = 1.0
        _record(service, progress, question_id="qnew", difficulty_level=1)
        assert progress.theta_seed["kp1"] == 900.0  # accuracy 0 of one attempt
        assert progress.mastery_theta["kp1"] < 1400.0
        assert is_assessed_mastered(progress, kp) is False

    def test_legacy_qualitative_pass_without_attempts_seeds_theta0(self, tmp_path):
        service = _service(tmp_path)
        progress = _progress()
        progress.knowledge_types["kp1"] = KnowledgeType.DESIGN
        progress.qualitative_mastery["kp1"] = True
        progress.mastery_levels["kp1"] = 1.0
        assert service._theta_for(progress, "kp1") == 1000.0

    def test_mixed_rows_dedupe_on_either_question_or_exercise_id(self, tmp_path):
        service = _service(tmp_path)
        progress = _progress()
        _record(service, progress, question_id="q1")
        _record(service, progress, question_id="q1", exercise_id="ex1")
        assert progress.quiz_attempts[1].elo_delta is None
        _record(service, progress, question_id="q9", exercise_id="ex1")
        assert progress.quiz_attempts[2].elo_delta is None
        assert len(service.counted_attempts(progress.quiz_attempts, "kp1")) == 1

    def test_grade_and_record_threads_exercise_id(self, tmp_path):
        service = _service(tmp_path)
        progress = _progress()
        service.grade_and_record(
            progress,
            question_id="q1",
            knowledge_point_id="kp1",
            module_id="m1",
            user_answer="A",
            expected_answer="A",
            question_type="choice",
            exercise_id="ex7",
        )
        assert progress.quiz_attempts[0].exercise_id == "ex7"

    def test_retry_after_the_claiming_attempt_was_voided_stays_uncounted(self, tmp_path):
        service = _service(tmp_path)
        progress = _progress()
        _record(service, progress, question_id="q1", correct=False)
        progress.quiz_attempts[0].voided = True
        _record(service, progress, question_id="q1", correct=True)
        assert progress.quiz_attempts[1].elo_delta is None
        assert service.counted_attempts(progress.quiz_attempts, "kp1") == []

    def test_legacy_projection_is_not_displayed_for_a_theta_less_concept(self):
        from deeptutor.learning.policy import display_mastery, gate_threshold

        progress = _progress()
        kp = progress.modules[0].knowledge_points[0]
        kp.type = KnowledgeType.CONCEPT
        progress.mastery_levels["kp1"] = 1.0
        assert display_mastery(progress, kp) == 0.0
        assert gate_threshold(kp.type) == pytest.approx(0.8)


class TestPolicy:
    def test_theta_at_1400_is_mastered(self):
        progress = _progress(mastery_theta={"kp1": 1400.0})
        progress.mastery_levels["kp1"] = 0.8
        kp = progress.modules[0].knowledge_points[0]
        assert is_assessed_mastered(progress, kp) is True
        assert is_mastered(progress, kp) is True
        assert display_mastery(progress, kp) == 0.8

    def test_theta_below_1400_is_not_mastered_even_with_high_level(self):
        progress = _progress(mastery_theta={"kp1": 1399.9})
        progress.mastery_levels["kp1"] = 0.95
        kp = progress.modules[0].knowledge_points[0]
        assert is_assessed_mastered(progress, kp) is False

    def test_objective_without_theta_keeps_the_old_gate(self):
        progress = _progress()
        progress.mastery_levels["kp1"] = 0.95
        kp = progress.modules[0].knowledge_points[0]
        assert is_assessed_mastered(progress, kp) is True
        progress.mastery_levels["kp1"] = 0.89
        assert is_assessed_mastered(progress, kp) is False

    def test_theta_takes_precedence_over_the_qualitative_gate(self):
        progress = _progress(mastery_theta={"kp1": 1399.0})
        progress.modules[0].knowledge_points[0].type = KnowledgeType.CONCEPT
        progress.qualitative_mastery["kp1"] = True
        kp = progress.modules[0].knowledge_points[0]
        assert is_assessed_mastered(progress, kp) is False
        progress.mastery_theta["kp1"] = 1400.0
        assert is_assessed_mastered(progress, kp) is True


class TestSnapshot:
    def test_theta_is_a_measured_fact_without_tiers(self):
        """v3 sends mastery as a fact (level + status), never Elo tiers or thresholds."""
        progress = _progress(mastery_theta={"kp1": 1450.0})
        progress.mastery_levels["kp1"] = 0.9
        progress.quiz_attempts.append(
            QuizAttempt(question_id="q1", knowledge_point_id="kp1", is_correct=True)
        )
        snapshot = MasterySnapshotBuilder().from_progress(progress)
        mastery = snapshot["current"]["mastery"]
        assert mastery == {"level": pytest.approx(0.9), "status": "mastered"}
        assert "tier" not in json.dumps(snapshot) and "threshold" not in json.dumps(snapshot)
        MasterySnapshotV3.model_validate(snapshot)
        assert (
            errors(
                CONTRACTS / "deeptutor.mastery_snapshot.v3.json",
                "snapshot",
                snapshot,
            )
            == []
        )

    def test_a_rating_left_by_a_voided_only_attempt_is_untested(self):
        """θ stays at the seed after the only attempt is voided; that is not a test."""
        progress = _progress(mastery_theta={"kp1": 1000.0})
        progress.mastery_levels["kp1"] = 0.4
        progress.quiz_attempts.append(
            QuizAttempt(question_id="q1", knowledge_point_id="kp1", is_correct=False, voided=True)
        )
        snapshot = MasterySnapshotBuilder().from_progress(progress)
        assert snapshot["current"]["mastery"] == {"level": None, "status": "untested"}

    def test_objective_without_theta_is_untested(self):
        snapshot = MasterySnapshotBuilder().from_progress(_progress())
        assert snapshot["current"]["mastery"] == {"level": None, "status": "untested"}
        MasterySnapshotV3.model_validate(snapshot)


class TestBackwardCompatibleJson:
    def test_old_json_without_new_fields_loads(self):
        old = {
            "book_id": "path1",
            "mastery_levels": {"kp1": 0.5},
            "quiz_attempts": [
                {
                    "question_id": "q1",
                    "knowledge_point_id": "kp1",
                    "is_correct": True,
                }
            ],
        }
        progress = LearningProgress.model_validate(old)
        assert progress.theta_seed == {}
        assert progress.mastery_theta == {}
        attempt = progress.quiz_attempts[0]
        assert attempt.difficulty_level is None
        assert attempt.score_fraction is None
        assert attempt.ai_graded is None
        assert attempt.grade_confidence is None
        assert attempt.theta_before is None
        assert attempt.elo_delta is None
        assert attempt.grade_rationale is None
