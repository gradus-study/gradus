# Modified by the Gradus project, 2026.
"""Tests for the Mastery Path policy — the per-type gate and the gate-driven
"what's next" decision that replaced the old linear stage march.

These assert the two Alpha-style principles the old engine violated:

* a HARD gate — an objective is not mastered (and never advanced past) until
  its evidence clears the threshold;
* compression — an already-proven objective is skipped, never re-taught.
"""

from __future__ import annotations

import time

from deeptutor.learning import policy
from deeptutor.learning.models import (
    DeferredObjective,
    ErrorRecord,
    ErrorType,
    KnowledgePoint,
    KnowledgeType,
    LearnerMasteryOverride,
    LearningModule,
    LearningProgress,
    PendingQuestion,
    QuizAttempt,
    RepetitionState,
    ReviewTask,
)


def _progress(*kps: KnowledgePoint) -> LearningProgress:
    progress = LearningProgress(book_id="b1")
    progress.modules = [LearningModule(id="m1", name="M1", order=0, knowledge_points=list(kps))]
    progress.current_module_id = "m1"
    for kp in kps:
        progress.knowledge_types[kp.id] = kp.type
    return progress


def _kp(kp_id: str, kp_type: KnowledgeType, name: str = "") -> KnowledgePoint:
    return KnowledgePoint(id=kp_id, name=name or kp_id, type=kp_type, module_id="m1")


# ── per-type gate ──────────────────────────────────────────────────────────


def test_memory_gate_requires_high_quantitative_mastery():
    kp = _kp("kp1", KnowledgeType.MEMORY)
    progress = _progress(kp)
    progress.mastery_levels["kp1"] = 0.8
    assert policy.is_mastered(progress, kp) is False
    progress.mastery_levels["kp1"] = 0.9
    assert policy.is_mastered(progress, kp) is True


def test_procedure_gate_uses_same_quantitative_bar():
    kp = _kp("kp1", KnowledgeType.PROCEDURE)
    progress = _progress(kp)
    progress.mastery_levels["kp1"] = 0.89
    assert policy.is_mastered(progress, kp) is False


def test_concept_gate_is_theta_and_a_qualitative_pass_is_feedback_only():
    """A concept is gated by θ >= 1400 like every other type; a qualitative
    pass never grants mastery."""
    kp = _kp("kp1", KnowledgeType.CONCEPT)
    progress = _progress(kp)
    progress.qualitative_mastery["kp1"] = True
    assert policy.is_mastered(progress, kp) is False
    progress.mastery_theta["kp1"] = 1399.0
    assert policy.is_mastered(progress, kp) is False
    progress.mastery_theta["kp1"] = 1400.0
    assert policy.is_mastered(progress, kp) is True
    assert policy.gate_kind(kp) == "quantitative"


def test_qualitative_pass_then_one_correct_answer_does_not_master_or_loop_to_assess(tmp_path):
    from deeptutor.learning.service import LearningService
    from deeptutor.learning.storage import LearningStore

    service = LearningService(LearningStore(root=tmp_path))
    kp = _kp("kp1", KnowledgeType.CONCEPT)
    progress = _progress(kp)
    progress.qualitative_mastery["kp1"] = True
    assert policy.is_mastered(progress, kp) is False
    assert policy.next_objective(progress).action != "assess"
    service._apply_grade(
        progress,
        question_id="q1",
        knowledge_point_id="kp1",
        module_id="m1",
        user_answer="A",
        expected_answer="A",
        question_type="choice",
        difficulty_level=3,
    )
    assert progress.mastery_theta["kp1"] > 1000.0
    assert policy.is_mastered(progress, kp) is False
    assert policy.next_objective(progress).action == "practice"


def test_objective_status_new_learning_mastered():
    kp = _kp("kp1", KnowledgeType.MEMORY)
    progress = _progress(kp)
    assert policy.objective_status(progress, kp) == "new"
    from deeptutor.learning.models import QuizAttempt

    progress.quiz_attempts.append(
        QuizAttempt(question_id="q", knowledge_point_id="kp1", is_correct=False)
    )
    assert policy.objective_status(progress, kp) == "learning"
    progress.mastery_levels["kp1"] = 0.95
    assert policy.objective_status(progress, kp) == "mastered"


def test_learner_override_advances_without_faking_assessed_mastery():
    kp1, kp2 = _kp("kp1", KnowledgeType.MEMORY), _kp("kp2", KnowledgeType.MEMORY)
    progress = _progress(kp1, kp2)
    progress.mastery_levels["kp1"] = 0.2
    progress.learner_mastery_overrides["kp1"] = LearnerMasteryOverride(
        knowledge_point_id="kp1",
        note="Covered this in class",
    )

    assert policy.is_assessed_mastered(progress, kp1) is False
    assert policy.is_mastered(progress, kp1) is True
    assert policy.mastery_source(progress, kp1) == "learner"
    assert policy.next_objective(progress).knowledge_point_id == "kp2"

    summary = policy.map_summary(progress)
    first = summary["modules"][0]["knowledge_points"][0]
    assert first["status"] == "mastered"
    assert first["mastery_source"] == "learner"
    assert first["mastery"] == 0.2
    assert first["override_note"] == "Covered this in class"


# ── next_objective: gate is the cursor, mastered objectives are skipped ─────


def test_next_objective_skips_mastered_and_returns_first_open():
    kp1, kp2 = _kp("kp1", KnowledgeType.MEMORY), _kp("kp2", KnowledgeType.MEMORY)
    progress = _progress(kp1, kp2)
    progress.mastery_levels["kp1"] = 0.95  # already proven -> compression
    step = policy.next_objective(progress)
    assert step.knowledge_point_id == "kp2"
    assert step.action == "probe"


def test_next_objective_new_is_probe_then_practice_when_seen():
    kp = _kp("kp1", KnowledgeType.PROCEDURE)
    progress = _progress(kp)
    assert policy.next_objective(progress).action == "probe"
    from deeptutor.learning.models import QuizAttempt

    progress.quiz_attempts.append(
        QuizAttempt(question_id="q", knowledge_point_id="kp1", is_correct=False)
    )
    assert policy.next_objective(progress).action == "practice"


def test_next_objective_teaches_before_assessing_when_learner_requests_it():
    from deeptutor.learning.models import LearnerProfile, QuizAttempt

    progress = _progress(_kp("kp1", KnowledgeType.PROCEDURE))
    progress.learner_profile = LearnerProfile(teaching_strategy="teach_first")
    assert policy.next_objective(progress).action == "teach"
    progress.quiz_attempts.append(
        QuizAttempt(question_id="q", knowledge_point_id="kp1", is_correct=False)
    )
    assert policy.next_objective(progress).action == "practice"


def test_next_objective_qualitative_type_recommends_practice():
    kp = _kp("kp1", KnowledgeType.DESIGN)
    progress = _progress(kp)
    progress.qualitative_mastery["kp1"] = False  # seen but not passed
    assert policy.next_objective(progress).action == "practice"


def test_next_objective_pending_question_takes_precedence():
    kp = _kp("kp1", KnowledgeType.MEMORY)
    progress = _progress(kp)
    progress.pending_question = PendingQuestion(
        question_id="q1", knowledge_point_id="kp1", prompt="?", expected_answer="x"
    )
    step = policy.next_objective(progress)
    assert step.action == "answer_pending"
    assert step.pending_prompt == "?"


def test_pending_choice_context_is_stable_and_does_not_expose_answer():
    kp = _kp("kp1", KnowledgeType.MEMORY)
    progress = _progress(kp)
    progress.pending_question = PendingQuestion(
        question_id="question-stable-1",
        knowledge_point_id="kp1",
        prompt="Pick the blue option",
        question_type="choice",
        expected_answer="B",
        options=["A: red", "B: blue"],
    )

    payload = policy.next_objective(progress).to_dict()

    assert payload["pending_prompt"] == "Pick the blue option"  # legacy field
    assert payload["pending_question"] == {
        "question_id": "question-stable-1",
        "prompt": "Pick the blue option",
        "question_type": "choice",
        "options": [
            {"id": "A", "label": "A", "body": "red"},
            {"id": "B", "label": "B", "body": "blue"},
        ],
    }
    assert "expected_answer" not in payload["pending_question"]


def test_pending_non_choice_context_keeps_type_without_options_or_answer():
    kp = _kp("kp1", KnowledgeType.PROCEDURE)
    progress = _progress(kp)
    progress.pending_question = PendingQuestion(
        question_id="short-1",
        knowledge_point_id="kp1",
        prompt="Name the invariant",
        question_type="short",
        expected_answer="server secret",
    )

    pending = policy.next_objective(progress).to_dict()["pending_question"]

    assert pending == {
        "question_id": "short-1",
        "prompt": "Name the invariant",
        "question_type": "short",
        "options": [],
    }


def test_next_objective_due_review_beats_new_ground():
    kp1, kp2 = _kp("kp1", KnowledgeType.MEMORY), _kp("kp2", KnowledgeType.MEMORY)
    progress = _progress(kp1, kp2)
    progress.mastery_levels["kp1"] = 0.95  # mastered, but due for review
    progress.review_queue = [
        ReviewTask(
            id="r1",
            knowledge_point_id="kp1",
            knowledge_type=KnowledgeType.MEMORY,
            due_at=1_700_000_000.0 - 10,
            priority=1,
            state=RepetitionState(next_review_at=1_700_000_000.0 - 10),
        )
    ]
    step = policy.next_objective(progress)
    assert step.action == "review"
    assert step.knowledge_point_id == "kp1"
    assert step.forgetting_risk == 0.0


def test_due_reviews_order_by_forgetting_risk_before_priority():
    kp1, kp2 = _kp("kp_high", KnowledgeType.MEMORY), _kp("kp_low", KnowledgeType.MEMORY)
    progress = _progress(kp1, kp2)
    progress.mastery_levels.update(kp_high=0.95, kp_low=0.95)
    now = 1_700_000_000.0
    progress.review_queue = [
        ReviewTask(
            id="r_low",
            knowledge_point_id="kp_low",
            knowledge_type=KnowledgeType.MEMORY,
            due_at=now - 10,
            priority=1,
            state=RepetitionState(next_review_at=now - 10),
            forgetting_risk=0.2,
            reason="due now; retrievability 90%.",
        ),
        ReviewTask(
            id="r_high",
            knowledge_point_id="kp_high",
            knowledge_type=KnowledgeType.MEMORY,
            due_at=now - 10,
            priority=5,
            state=RepetitionState(next_review_at=now - 10),
            forgetting_risk=0.85,
            reason="due now; retrievability 40% below 90% target; 1 lapse.",
        ),
    ]
    due = policy.due_reviews(progress, now=now)
    assert [task.knowledge_point_id for task in due] == ["kp_high", "kp_low"]
    step = policy.next_objective(progress, now=now)
    assert step.knowledge_point_id == "kp_high"
    assert step.forgetting_risk == 0.85
    assert "retrievability" in step.reason


def test_unmastered_due_tasks_do_not_become_review_work():
    kp = _kp("kp1", KnowledgeType.MEMORY)
    progress = _progress(kp)
    progress.quiz_attempts.append(
        QuizAttempt(question_id="failed", knowledge_point_id="kp1", is_correct=False)
    )
    now = 1_700_000_000.0
    progress.review_queue = [
        ReviewTask(
            id="r1",
            knowledge_point_id="kp1",
            knowledge_type=KnowledgeType.MEMORY,
            due_at=now - 10,
            priority=1,
            state=RepetitionState(next_review_at=now - 10),
        )
    ]

    assert policy.due_reviews(progress, now=now) == []
    step = policy.next_objective(progress, now=now)
    assert step.action == "practice"
    assert step.knowledge_point_id == "kp1"


def test_next_objective_complete_when_all_mastered():
    kp = _kp("kp1", KnowledgeType.MEMORY)
    progress = _progress(kp)
    progress.mastery_levels["kp1"] = 0.95
    assert policy.next_objective(progress).action == "complete"


def test_next_objective_skips_deferred_without_treating_it_as_mastered():
    kp1, kp2 = _kp("kp1", KnowledgeType.MEMORY), _kp("kp2", KnowledgeType.MEMORY)
    progress = _progress(kp1, kp2)
    progress.deferred_objectives["kp1"] = DeferredObjective(knowledge_point_id="kp1", note="later")

    step = policy.next_objective(progress)
    assert step.knowledge_point_id == "kp2"
    assert policy.is_mastered(progress, kp1) is False
    assert policy.is_assessed_mastered(progress, kp1) is False
    assert policy.objective_status(progress, kp1) == "new"
    summary = policy.map_summary(progress)["modules"][0]["knowledge_points"][0]
    assert summary["deferred"] is True
    assert summary["status"] == "new"


def test_next_objective_returns_deferred_when_nothing_else_is_open():
    kp = _kp("kp1", KnowledgeType.MEMORY)
    progress = _progress(kp)
    progress.deferred_objectives["kp1"] = DeferredObjective(knowledge_point_id="kp1")
    step = policy.next_objective(progress)
    assert step.knowledge_point_id == "kp1"
    assert step.action == "probe"


# ── map_summary ─────────────────────────────────────────────────────────────


def test_map_summary_counts_and_completion():
    kp1, kp2 = _kp("kp1", KnowledgeType.MEMORY), _kp("kp2", KnowledgeType.CONCEPT)
    progress = _progress(kp1, kp2)
    progress.mastery_levels["kp1"] = 0.95
    summary = policy.map_summary(progress)
    assert summary["counts"] == {"mastered": 1, "learning": 0, "new": 1, "total": 2}
    assert summary["complete"] is False
    progress.qualitative_mastery["kp2"] = True
    assert policy.map_summary(progress)["complete"] is False
    progress.mastery_theta["kp2"] = 1400.0
    assert policy.map_summary(progress)["complete"] is True


# ── per-objective report (the review view) ─────────────────────────────────


def test_objective_report_gathers_the_whole_evidence_trail():
    kp = _kp("kp1", KnowledgeType.MEMORY)
    progress = _progress(kp)
    progress.mastery_levels["kp1"] = 0.5
    progress.quiz_attempts = [
        QuizAttempt(
            question_id="q1",
            knowledge_point_id="kp1",
            module_id="m1",
            is_correct=False,
            user_answer="7",
            error_type=ErrorType.APPLICATION_ERROR,
        ),
        QuizAttempt(
            question_id="q2",
            knowledge_point_id="kp1",
            module_id="m1",
            is_correct=True,
            user_answer="4",
        ),
        QuizAttempt(question_id="q3", knowledge_point_id="other", module_id="m1", is_correct=True),
    ]
    progress.error_records = [
        ErrorRecord(
            id="e1",
            question_id="q1",
            knowledge_point_id="kp1",
            module_id="m1",
            error_type=ErrorType.APPLICATION_ERROR,
        )
    ]
    progress.repetition_states["kp1"] = RepetitionState(
        interval_index=2, consecutive_correct=1, next_review_at=1000.0
    )
    progress.review_queue = [
        ReviewTask(
            id="r1",
            knowledge_point_id="kp1",
            knowledge_type=KnowledgeType.MEMORY,
            due_at=1000.0,
            priority=1,
            state=progress.repetition_states["kp1"],
        )
    ]

    report = policy.objective_report(progress, "kp1")

    assert report is not None
    assert report["module_name"] == "M1"
    assert report["gate"] == "quantitative"
    assert report["threshold"] == 0.9
    assert report["mastered"] is False
    # Only this objective's attempts, in order, with their grading outcome.
    assert [a["question_id"] for a in report["attempts"]] == ["q1", "q2"]
    assert report["correct_count"] == 1
    assert report["attempts"][0]["error_type"] == "application"
    assert report["review"]["due_at"] == 1000.0
    assert report["review"]["interval_index"] == 2
    assert "stability" in report["review"]
    assert "retrievability" in report["review"]
    assert "forgetting_risk" in report["review"]
    assert "reason" in report["review"]
    assert report["review"]["desired_retention"] == 0.9
    assert [e["id"] for e in report["errors"]] == ["e1"]


def test_objective_report_carries_qualitative_evidence():
    kp = _kp("kp1", KnowledgeType.CONCEPT)
    progress = _progress(kp)
    progress.qualitative_mastery["kp1"] = True
    progress.feynman_explanations["kp1"] = "It routes by intent."

    report = policy.objective_report(progress, "kp1")

    assert report is not None
    assert report["gate"] == "quantitative"
    assert report["mastered"] is False
    assert report["explanation"] == "It routes by intent."
    assert report["review"] is None


def test_objective_report_is_none_for_an_unknown_objective():
    assert policy.objective_report(_progress(_kp("kp1", KnowledgeType.MEMORY)), "nope") is None


# ── path_display_name ──────────────────────────────────────────────────────


def test_path_display_name_prefers_the_paths_own_name():
    progress = _progress(_kp("kp1", KnowledgeType.MEMORY))
    progress.name = "一元二次方程基础"
    assert policy.path_display_name(progress) == "一元二次方程基础"


def test_path_display_name_falls_back_to_the_first_module():
    """How every unnamed path was named before paths had names."""
    progress = _progress(_kp("kp1", KnowledgeType.MEMORY))
    assert policy.path_display_name(progress) == "M1"


def test_path_display_name_falls_back_to_the_id_with_no_modules():
    assert policy.path_display_name(LearningProgress(book_id="b1")) == "b1"


def test_path_display_name_ignores_a_blank_name():
    progress = _progress(_kp("kp1", KnowledgeType.MEMORY))
    progress.name = "   "
    assert policy.path_display_name(progress) == "M1"


def test_map_summary_carries_the_display_name():
    """So the dashboard and the composer strip read it instead of deriving it."""
    progress = _progress(_kp("kp1", KnowledgeType.MEMORY))
    progress.name = "Quadratics"
    assert policy.map_summary(progress)["name"] == "Quadratics"


# ── derived cursor and taught records (imported lesson plans) ────────────────


def _imported_path() -> LearningProgress:
    """Three modules; the cursor sits on m2's first point, m0/m1 were taught, nothing is assessed."""
    progress = LearningProgress(book_id="b1")
    progress.modules = [
        LearningModule(
            id=f"m{i}",
            name=f"M{i}",
            order=i,
            knowledge_points=[
                KnowledgePoint(
                    id=f"kp{i}{j}", name=f"kp{i}{j}", type=KnowledgeType.MEMORY, module_id=f"m{i}"
                )
                for j in range(2)
            ],
        )
        for i in range(3)
    ]
    progress._point_records = [
        {
            "entry_type": "navigation",
            "navigation": "jump",
            "kp_id": "kp20",
            "turn_id": "navigation",
            "session_id": "s",
            "occurred_at": 1,
        }
    ]
    return progress


def test_next_objective_follows_the_derived_cursor():
    progress = _imported_path()
    step = policy.next_objective(progress)
    assert (step.module_id, step.knowledge_point_id, step.status) == ("m2", "kp20", "new")
    progress._point_records[0]["kp_id"] = "kp21"
    assert policy.next_objective(progress).knowledge_point_id == "kp21"


def test_next_objective_from_the_cursor_skips_mastered_and_wraps_round():
    progress = _imported_path()
    progress.mastery_levels.update({"kp20": 0.95, "kp21": 0.95})
    assert policy.next_objective(progress).knowledge_point_id == "kp00"


def test_next_objective_without_a_cursor_is_the_first_unmastered():
    progress = _imported_path()
    progress._point_records = []
    progress.current_module_id = ""
    assert policy.next_objective(progress).knowledge_point_id == "kp00"
    progress.current_module_id = "ghost"
    assert policy.next_objective(progress).knowledge_point_id == "kp00"


def test_map_summary_marks_taught_points_without_changing_status_or_counts():
    summary = policy.map_summary(_imported_path())
    points = {kp["id"]: kp for module in summary["modules"] for kp in module["knowledge_points"]}
    assert [points[k]["taught"] for k in ("kp00", "kp11", "kp20")] == [False, False, False]
    assert {kp["status"] for kp in points.values()} == {"new"}
    assert {kp["mastery"] for kp in points.values()} == {0.0}
    assert summary["counts"] == {"mastered": 0, "learning": 0, "new": 6, "total": 6}
