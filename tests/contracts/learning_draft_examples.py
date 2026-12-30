"""Endpoint-independent synthetic facts for the learning draft contract."""

from __future__ import annotations

from copy import deepcopy
from typing import Any


def build_learning_draft_examples() -> dict[str, Any]:
    turns = [
        {
            "turn_id": "SYNTH-turn-3",
            "session_id": "SYNTH-session-a",
            "at": 2_000_000_000,
            "relation": "teach",
            "coverage": "partial",
            "learner_said": "The learner asked how a condition changes the sample space.",
            "taught": "The condition restricts the outcomes used in the probability calculation.",
        },
        {
            "turn_id": "SYNTH-turn-4",
            "session_id": "SYNTH-session-b",
            "at": 2_000_000_100,
            "relation": "teach",
            "coverage": "partial",
            "learner_said": "The learner counted the outcomes satisfying the condition.",
            "taught": "The numerator counts outcomes satisfying both the event and the condition.",
        },
        {
            "turn_id": "SYNTH-turn-5",
            "session_id": "SYNTH-session-b",
            "at": 2_000_000_200,
            "relation": "qa",
            "coverage": "partial",
            "learner_said": "The learner asked which outcomes belong in the denominator.",
            "taught": "The denominator counts all outcomes satisfying the condition.",
        },
    ]
    prerequisites = [
        {
            "kp_id": "SYNTH-kp-1",
            "name": "Sample space",
            "learning_objective": "List the outcomes of a finite random experiment.",
            "explanation_state": "explained",
            "mastery": {"status": "mastered"},
        },
        {
            "kp_id": "SYNTH-kp-2",
            "name": "Event intersection",
            "learning_objective": None,
            "explanation_state": "explained_qa_only",
            "mastery": {"status": "unassessed"},
        },
    ]
    snapshot = {
        "schema": "deeptutor.mastery_snapshot.v4",
        "path_id": "SYNTH-path",
        "path_revision": 7,
        "status": "ready",
        "module_id": "SYNTH-module-1",
        "module_title": "Finite probability",
        "current": {
            "kp_id": "SYNTH-kp-3",
            "name": "Conditional probability",
            "learning_objective": "Calculate a conditional probability by restricting the sample space.",
            "explanation_state": "in_progress",
            "mastery": {"status": "partial"},
            "conditions": [
                {
                    "condition_id": "cond-1",
                    "text": "Count outcomes meeting both events.",
                    "attainment": "met_with_help",
                    "evidence_count": 2,
                    "last_date": "2026-12-20",
                }
            ],
            "recent_turns": turns,
        },
        "prerequisites": prerequisites,
        "previous": {
            "kp_id": "SYNTH-kp-1",
            "name": "Sample space",
            "learning_objective": prerequisites[0]["learning_objective"],
            "mastery": {"status": "mastered"},
            "last_turn": {
                **turns[0],
                "turn_id": "SYNTH-turn-2",
                "at": 1_999_999_900,
                "coverage": "complete",
                "learner_said": "The learner listed all possible outcomes of a coin toss.",
                "taught": "The sample space contains all possible outcomes of the experiment.",
            },
        },
        "notation": [],
        "last_attempt": None,
        "review_due": [],
    }
    first = deepcopy(snapshot)
    first.update(
        current={
            **deepcopy(prerequisites[0]),
            "explanation_state": "not_started",
            "mastery": {"status": "unassessed"},
            "conditions": [],
            "recent_turns": [],
        },
        prerequisites=[],
        previous=None,
    )
    off_cursor = deepcopy(snapshot)
    off_cursor.update(
        current=None, prerequisites=[], previous=None, module_id=None, module_title=None
    )
    return {
        "deeptutor.mastery_snapshot.v4/snapshot.mid_course.json": snapshot,
        "deeptutor.mastery_snapshot.v4/snapshot.first_point.json": first,
        "deeptutor.mastery_snapshot.v4/snapshot.off_cursor.json": off_cursor,
        "deeptutor.mastery_snapshot.v4/snapshot.unavailable.json": {
            "schema": "deeptutor.mastery_snapshot.v4",
            "path_id": "SYNTH-path",
            "status": "unavailable",
        },
    }
