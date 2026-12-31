"""Persisted learning payloads reject unknown keys at their storage readers."""

import asyncio
import json
import sqlite3

from pydantic import ValidationError
import pytest

from deeptutor.learning.assessment import (
    AssessmentRecord,
    reconcile_linked_assessments,
    record_assessment,
)
from deeptutor.learning.models import (
    LearningProgress,
    MasteryInteraction,
    PendingQuestion,
    ReviewStrategyTemplate,
    TopicMetadata,
    TopicSource,
)
from deeptutor.learning.storage import LearningStore
from deeptutor.services.session.sqlite_store import SQLiteSessionStore


def _state():
    return {
        "book_id": "strict-path",
        "modules": [
            {
                "id": "module",
                "name": "Module",
                "order": 0,
                "knowledge_points": [
                    {
                        "id": "point",
                        "name": "Point",
                        "module_id": "module",
                        "type": "concept",
                        "kind": "concept",
                        "weight": "normal",
                    }
                ],
            }
        ],
        "diagnostic": {"total_questions": 1},
        "quiz_attempts": [
            {
                "question_id": "question",
                "knowledge_point_id": "point",
                "is_correct": True,
            }
        ],
        "error_records": [
            {
                "id": "error",
                "question_id": "question",
                "knowledge_point_id": "point",
                "module_id": "module",
                "error_type": "application",
                "retry_history": [{"timestamp": 1, "is_correct": True, "attempt_number": 1}],
            }
        ],
        "learning_evidence": [{"knowledge_point_id": "point", "timestamp": 1}],
        "repetition_states": {"point": {"next_review_at": 2}},
        "review_queue": [
            {
                "id": "review",
                "knowledge_point_id": "point",
                "knowledge_type": "concept",
                "due_at": 2,
                "priority": 1,
                "state": {"next_review_at": 2},
            }
        ],
        "review_strategy": {
            "template_id": "custom",
            "name": "Custom",
            "intervals": {kind: [1, 3] for kind in ("memory", "concept", "procedure", "design")},
        },
        "pending_question": {
            "question_id": "question",
            "knowledge_point_id": "point",
            "prompt": "Choose",
            "options": [{"label": "A", "body": "An answer"}],
        },
        "learner_mastery_overrides": {"point": {"knowledge_point_id": "point"}},
        "deferred_objectives": {"point": {"knowledge_point_id": "point"}},
        "learner_profile": {"prior_knowledge": "Synthetic knowledge"},
    }


# Each location is a separately persisted typed object, including nested records.
@pytest.mark.parametrize(
    "location",
    [
        (),
        ("modules", 0),
        ("modules", 0, "knowledge_points", 0),
        ("diagnostic",),
        ("quiz_attempts", 0),
        ("error_records", 0),
        ("error_records", 0, "retry_history", 0),
        ("learning_evidence", 0),
        ("repetition_states", "point"),
        ("review_queue", 0),
        ("review_queue", 0, "state"),
        ("review_strategy",),
        ("pending_question",),
        ("pending_question", "options", 0),
        ("learner_mastery_overrides", "point"),
        ("deferred_objectives", "point"),
        ("learner_profile",),
    ],
)
def test_path_reader_rejects_unknown_persisted_key(tmp_path, location):
    store = LearningStore(tmp_path)
    store.save(LearningProgress.model_validate(_state()))
    # Prove the same reader accepts all supported fields before corrupting one record.
    loaded = store.load("strict-path")
    assert loaded.modules[0].knowledge_points[0].name == "Point"
    with sqlite3.connect(store.db_path) as db:
        state = json.loads(
            db.execute(
                "SELECT state_json FROM mastery_paths WHERE path_id='strict-path'"
            ).fetchone()[0]
        )
        target = state
        for key in location:
            target = target[key]
        target["unknown_field"] = "unexpected"
        db.execute(
            "UPDATE mastery_paths SET state_json=? WHERE path_id='strict-path'",
            (json.dumps(state),),
        )
    with pytest.raises(ValidationError) as raised:
        store.load("strict-path")
    assert any(
        error["type"] == "extra_forbidden" and error["loc"] == (*location, "unknown_field")
        for error in raised.value.errors()
    )


def test_strategy_reader_rejects_unknown_persisted_key(tmp_path):
    store = LearningStore(tmp_path)
    store.save_review_strategy(ReviewStrategyTemplate(**_state()["review_strategy"]))
    assert store.get_review_strategy("custom").name == "Custom"
    with sqlite3.connect(store.db_path) as db:
        db.execute(
            "UPDATE mastery_review_strategies "
            "SET strategy_json=json_set(strategy_json, '$.unknown_field', 1)"
        )
    with pytest.raises(ValidationError, match="unknown_field"):
        store.get_review_strategy("custom")


def test_column_backed_records_round_trip_through_readers(tmp_path):
    store = LearningStore(tmp_path)
    store.save(LearningProgress.model_validate(_state()))
    store.put_topic(
        TopicMetadata(path_id="strict-path", goal="A synthetic goal"),
        [TopicSource(id="source", kind="goal", label="Goal")],
    )
    with store.transaction("strict-path") as tx:
        tx.put_interaction(
            MasteryInteraction(
                interaction_id="interaction",
                path_id="strict-path",
                question=PendingQuestion(**_state()["pending_question"]),
            )
        )
        tx.emit("question.registered", {"question_id": "question"})
    topic = store.get_topic("strict-path")
    assert topic.metadata.goal == "A synthetic goal"
    assert [(source.id, source.kind.value) for source in topic.sources] == [("source", "goal")]
    interaction = store.get_interaction("strict-path", "interaction")
    assert [(o.label, o.body) for o in interaction.question.options] == [("A", "An answer")]
    assert store.list_events("strict-path")[-1].event_type == "question.registered"
    # These envelopes use explicit SQL columns; only their typed question is JSON.
    with sqlite3.connect(store.db_path) as db:
        db.execute(
            "UPDATE mastery_interactions SET question_json="
            "json_set(question_json, '$.options[0].unknown_field', 1)"
        )
    with pytest.raises(ValidationError, match="unknown_field"):
        store.get_interaction("strict-path", "interaction")


@pytest.fixture
def assessment_store(tmp_path, monkeypatch):
    store = SQLiteSessionStore(tmp_path / "sessions.db")
    monkeypatch.setattr("deeptutor.services.session.get_sqlite_session_store", lambda: store)
    asyncio.run(store.create_session(title="Synthetic", session_id="session"))
    return store


def _record(**changes):
    return AssessmentRecord(
        session_id="session",
        question_id="question",
        question="A synthetic question",
        result="correct",
        mastery_path_id="strict-path",
        knowledge_point_id="point",
        created_at=100.0,
        **changes,
    )


@pytest.mark.parametrize(
    "corruption",
    [
        {"source": "unrecognized_source"},
        {"unknown_field": "unexpected"},
    ],
)
def test_assessment_replay_rejects_corrupt_persisted_record(
    tmp_path, monkeypatch, assessment_store, corruption
):
    learning = LearningStore(tmp_path / "learning")
    learning.save(LearningProgress.model_validate(_state()))
    monkeypatch.setattr("deeptutor.learning.assessment._get_learning_store", lambda: learning)
    record = _record()
    outcome = asyncio.run(record_assessment(record))
    assert outcome.attempt_recorded is True
    assert "linked_retention_updated" in outcome.diagnostics
    with sqlite3.connect(assessment_store.db_path) as db:
        persisted = json.loads(
            db.execute(
                "SELECT assessment_json FROM assessment_attempts WHERE attempt_id=?",
                (outcome.attempt_id,),
            ).fetchone()[0]
        )
        persisted.update(corruption)
        db.execute(
            "UPDATE assessment_attempts SET assessment_json=?, linked_applied=0",
            (json.dumps(persisted),),
        )
    raw = asyncio.run(assessment_store.get_assessment_attempt(outcome.attempt_id))
    with pytest.raises(ValidationError, match=next(iter(corruption))):
        AssessmentRecord.model_validate(raw)
    # Recovery reports rejected records instead of applying their retention side effect.
    assert asyncio.run(reconcile_linked_assessments()) == (0, 1)
    assert len(learning.load("strict-path").learning_evidence) == 2


@pytest.mark.parametrize("occurred_at", [None, 12.5])
def test_assessment_event_time_survives_persistence_and_retention_replay(
    tmp_path, monkeypatch, assessment_store, occurred_at
):
    learning = LearningStore(tmp_path / "learning")
    learning.save(LearningProgress.model_validate(_state()))
    monkeypatch.setattr("deeptutor.learning.assessment._get_learning_store", lambda: learning)
    record = _record(**({} if occurred_at is None else {"occurred_at": occurred_at}))
    expected_time = 100.0 if occurred_at is None else 12.5
    outcome = asyncio.run(record_assessment(record))
    persisted = asyncio.run(assessment_store.get_assessment_attempt(outcome.attempt_id))
    restored = AssessmentRecord.model_validate(persisted)
    assert restored.created_at == 100.0
    assert restored.occurred_at == expected_time
    assert persisted["occurred_at"] == expected_time
    evidence = learning.load("strict-path").learning_evidence[-1]
    assert evidence.evidence_id == outcome.attempt_id
    assert evidence.timestamp == expected_time
    # JSON written before event time was explicit uses the original creation time.
    persisted.pop("occurred_at")
    assert AssessmentRecord.model_validate(persisted).occurred_at == 100.0
