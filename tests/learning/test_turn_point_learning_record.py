"""知识点学习记录 read for the tutor (dt.learning_record.v1): ordering, entry shapes and scope.

Synthetic data only, through the real academic database and ingest path.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import pytest

from deeptutor.adapters.tm_service.learning_draft_contract import LearningRecordResponse
from deeptutor.learning.models import InteractionStatus, MasteryInteraction, PendingQuestion
from deeptutor.learning.point_learning import PointLearningUnavailable
from deeptutor.learning.teaching_repository import TeachingRepository
from tests.contracts.helpers import CONTRACTS, errors
from tests.learning.test_point_learning_record import point, request

pytest_plugins = ["tests.learning.test_point_learning_record"]


def _answer(world, *, turn: str, result: dict, question: str = "q-1") -> None:
    """Record one graded answer on ``kp-0`` in an admitted turn, the way grading stores it."""
    app, course, _ = world
    request(world, [], turn=turn)  # admits the turn into the course
    interaction = MasteryInteraction(
        interaction_id=f"i-{turn}",
        path_id=course.path_id,
        question=PendingQuestion(
            question_id=question,
            knowledge_point_id="kp-0",
            prompt="Synthetic stem.",
            question_type="short",
            expected_answer="x",
            created_at=0.0,
        ),
        status=InteractionStatus.GRADED,
        session_id="s1",
        turn_id=turn,
        result=result,
    )
    with app.transaction(course.path_id) as tx:
        tx.put_interaction(interaction)


def _response(kp_id: str, entries: list[dict]) -> dict:
    payload = {"schema_version": "dt.learning_record.v1", "kp_id": kp_id, "entries": entries}
    assert errors(CONTRACTS / "dt.learning_record.v1.json", "response", payload) == []
    LearningRecordResponse.model_validate(payload)
    return payload


def test_entries_are_newest_first_and_conform(world):
    app, _course, service = world
    app.ingest(request(world, [point(taught="First")], turn="t1"))
    app.ingest(request(world, [point(relation="qa", taught="Second")], turn="t2", session="s2"))
    _answer(world, turn="t3", result={"result": "partial", "independent": True})
    entries = service.turn_point_learning_record("s1", "t1", "kp-0")
    _response("kp-0", entries)
    assert [entry["kind"] for entry in entries] == [
        "attempt",
        "explanation_turn",
        "explanation_turn",
    ]
    assert [entry["turn_id"] for entry in entries] == ["t3", "t2", "t1"]
    assert entries[0] == {
        "kind": "attempt",
        "turn_id": "t3",
        "session_id": "s1",
        "at": entries[0]["at"],
        "question_id": "q-1",
        "result": "partial",
        "scored": True,
    }
    assert entries[1]["relation"] == "qa" and entries[1]["taught"] == "Second"
    assert [
        entry["kind"] for entry in service.turn_point_learning_record("s1", "t1", "kp-0", limit=1)
    ] == ["attempt"]


def test_filtered_sql_pages_match_the_previous_projection(world):
    """The point filter and bounded query keep the old per-point result, including voided answers."""
    app, _course, service = world
    app.ingest(request(world, [point(taught="Old")], turn="t1"))
    app.ingest(request(world, [point(kp="kp-1", taught="Other point")], turn="t2"))
    app.ingest(request(world, [point(relation="qa", taught="New")], turn="t3"))
    _answer(
        world,
        turn="t4",
        result={"result": "correct", "independent": True, "final": True, "voided": True},
    )
    _answer(world, turn="t5", result={"result": "ungraded", "is_correct": None})

    progress, old_records = app.read_point_records(
        _course.course_id,
        ["kp-0"],
        user_id=service._point_scope[0],
        workspace_id=service._point_scope[1],
    )
    expected = []
    for record in reversed([row for row in old_records if row["kp_id"] == "kp-0"]):
        entry = service._record_entry(progress.book_id, record)
        if entry is not None:
            expected.append(entry)
    assert service.turn_point_learning_record("s1", "t1", "kp-0", limit=2) == expected[:2]
    assert service.turn_point_learning_record("s1", "t1", "kp-0", limit=1) == expected[:1]


def test_paged_record_read_keeps_one_snapshot_during_revocation(world, monkeypatch):
    app, _course, service = world
    app.ingest(request(world, [point(taught="B")], turn="t1"))
    _answer(world, turn="t2", result={"result": "ungraded", "is_correct": None})
    app.ingest(request(world, [point(taught="A")], turn="t3"))
    with app._write() as conn:
        for turn_id, occurred_at in (("t1", 10.0), ("t2", 20.0), ("t3", 30.0)):
            conn.execute(
                "UPDATE point_learning_records SET occurred_at=? WHERE turn_id=?",
                (occurred_at, turn_id),
            )

    original_record_entry = service._record_entry
    original_page = TeachingRepository.point_record_page
    revoked = False
    pages = []
    connections = []

    def capture_page(repository, *args, **kwargs):
        assert repository._connection.in_transaction
        connections.append(repository._connection)
        records = original_page(repository, *args, **kwargs)
        pages.append([record["turn_id"] for record in records])
        return records

    def revoke_while_skipping_ungraded(path_id, record):
        nonlocal revoked
        entry = original_record_entry(path_id, record)
        if record["turn_id"] == "t2" and not revoked:
            revoked = True
            app.delete_turns(session_id="s1", turn_ids=["t1", "t2", "t3"])
        return entry

    monkeypatch.setattr(service, "_record_entry", revoke_while_skipping_ungraded)
    monkeypatch.setattr(TeachingRepository, "point_record_page", capture_page)
    entries = service.turn_point_learning_record("s1", "t1", "kp-0", limit=2)
    assert revoked
    assert [entry["taught"] for entry in entries] == ["A", "B"]
    assert pages == [["t3", "t2"], ["t1"]]
    assert connections[0] is connections[1]
    assert service.turn_point_learning_record("s1", "t1", "kp-0", limit=2) == []


@pytest.mark.parametrize(
    "result,scored",
    [
        ({"result": "correct", "independent": False}, False),
        ({"result": "incorrect", "independent": True, "counted": False}, False),
        ({"is_correct": True, "independent": True}, True),
        # Voiding keeps the old flags but adds "voided"; it must never count.
        ({"result": "correct", "independent": True, "final": True, "voided": True}, False),
    ],
)
def test_attempt_scoring_follows_the_grading_receipt(world, result, scored):
    _app, _course, service = world
    _answer(world, turn="t9", result=result)
    entries = service.turn_point_learning_record("s1", "t9", "kp-0")
    assert [(entry["kind"], entry["scored"]) for entry in entries] == [("attempt", scored)]


def test_an_answer_without_a_stateable_result_is_not_listed(world):
    _app, _course, service = world
    _answer(world, turn="t9", result={"result": "ungraded", "is_correct": None})
    assert service.turn_point_learning_record("s1", "t9", "kp-0") == []


def test_unknown_point_and_unknown_turn_are_unavailable(world):
    app, _course, service = world
    app.ingest(request(world, [point()], turn="t1"))
    with pytest.raises(PointLearningUnavailable):
        service.turn_point_learning_record("s1", "t1", "kp-ghost")
    with pytest.raises(PointLearningUnavailable):
        service.turn_point_learning_record("s1", "t-unknown", "kp-0")


def test_record_query_writes_nothing(world):
    app, course, service = world
    app.ingest(request(world, [point()], turn="t1"))
    before = app.load(course.path_id).version
    service.turn_point_learning_record("s1", "t1", "kp-0")
    assert app.load(course.path_id).version == before


def test_limit_is_bounded_by_the_contract(world):
    app, _course, service = world
    app.ingest(request(world, [point()], turn="t1"))
    with pytest.raises(ValueError):
        service.turn_point_learning_record("s1", "t1", "kp-0", limit=51)
