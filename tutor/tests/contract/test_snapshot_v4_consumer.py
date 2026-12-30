"""Read v4 facts without losing objective conditions, mastery states or resume context."""

from copy import deepcopy

from contracts_helpers import CONTRACTS, errors
import pytest
import snapshot_v4 as V4

from service.tm_service import snapshot as service_snapshot
from tm.services.contract import ContractBuilder
from tm.services.snapshot_validation import SnapshotChecker
from tm.services.snapshot_view import MasterySnapshotView

SCHEMA = CONTRACTS / "deeptutor.mastery_snapshot.v4.json"


@pytest.mark.parametrize("status", ["unassessed", "not_mastered", "partial", "mastered"])
def test_current_conditions_and_all_point_states_survive_the_real_readers(status):
    current = V4.current("current", "Synthetic current", status=status)
    conditions = [{
        "condition_id": f"condition-{number}", "text": f"Synthetic condition {number}",
        "attainment": attainment, "evidence_count": number,
        "last_date": "2026-12-20" if number else None,
    } for number, attainment in enumerate(
        ("no_evidence", "not_met", "met_with_help", "met_independently")
    )]
    current["conditions"] = deepcopy(conditions)
    previous = V4.previous("previous", "Synthetic previous", last_turn=V4.turn(1))
    previous["mastery"] = {"status": status}
    snapshot = V4.snapshot(
        current, [V4.prerequisite("prerequisite", "Synthetic prerequisite", status=status)],
        previous,
    )
    original = deepcopy(snapshot)
    assert errors(SCHEMA, "snapshot", snapshot) == []
    assert SnapshotChecker.snapshot_errors(snapshot) == []
    assert service_snapshot.SnapshotChecker.snapshot_errors(snapshot) == []
    assert service_snapshot.SNAPSHOT_SCHEMA == V4.SCHEMA
    view = MasterySnapshotView.from_metadata(V4.metadata(snapshot))
    assert view.current()["conditions"] == conditions
    assert [(row["role"], row["mastery"]) for row in view.points()] == [
        ("prerequisite", {"status": status}), ("previous", {"status": status}),
        ("current", {"status": status}),
    ]
    assert snapshot == original


@pytest.mark.parametrize("version", ["v1", "v2", "v3"])
def test_old_snapshot_versions_are_refused_by_both_readers(version):
    snapshot = {**V4.snapshot(V4.current("current", "Synthetic")), "schema":
                f"deeptutor.mastery_snapshot.{version}"}
    assert errors(SCHEMA, "snapshot", snapshot)
    assert SnapshotChecker.snapshot_errors(snapshot)
    assert service_snapshot.SnapshotChecker.snapshot_errors(snapshot)
    assert not MasterySnapshotView(snapshot).active


@pytest.mark.parametrize("field", ["level", "open_question"])
@pytest.mark.parametrize("location", ["snapshot", "current", "mastery"])
def test_retired_score_and_question_fields_are_not_read(field, location):
    snapshot = V4.snapshot(V4.current("current", "Synthetic"))
    target = {"snapshot": snapshot, "current": snapshot["current"],
              "mastery": snapshot["current"]["mastery"]}[location]
    target[field] = 0.5 if field == "level" else "Synthetic retired question"
    assert errors(SCHEMA, "snapshot", snapshot)
    assert SnapshotChecker.snapshot_errors(snapshot)
    assert not MasterySnapshotView(snapshot).active


def test_resume_preserves_cursor_revision_notation_and_recent_turns():
    snapshot = V4.example("mid_course")
    contract = {"course": "Synthetic Probability", "topic": None, "step_anchor": None,
                "user_text": "继续"}
    original = deepcopy(snapshot)
    assert ContractBuilder.attach_node_mode(contract, V4.metadata(snapshot)) is None
    assert contract["topic"] == "Conditional probability"
    assert contract["topic_source"] == "snapshot_current"
    view = MasterySnapshotView(snapshot)
    assert view.current()["recent_turns"] == snapshot["current"]["recent_turns"]
    parsed = service_snapshot.SnapshotChecker.parse(snapshot)
    assert parsed.path_revision == snapshot["path_revision"]
    assert parsed.notation == snapshot["notation"]
    assert snapshot == original
