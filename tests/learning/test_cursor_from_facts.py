"""Cursor ordering, navigation persistence, and voiding with synthetic course turns."""

from dataclasses import replace
import json

import pytest

from deeptutor.adapters.tm_service.learning_draft_contract import MasterySnapshotV3
from deeptutor.adapters.tm_service.snapshot import MasterySnapshotBuilder
from deeptutor.learning.models import KnowledgePoint, LearningModule, LearningProgress
from deeptutor.learning.turn_focus import TurnFocusProjection
from deeptutor.services.session.events import TurnVoided
from tests.learning.test_point_learning_record import point, request

pytest_plugins = ["tests.learning.test_point_learning_record"]


def fact(kp="p0", *, turn="t1", time=1, kind="teaching_turn", **values):
    return {
        "entry_type": kind,
        "kp_id": kp,
        "session_id": "s",
        "turn_id": turn,
        "occurred_at": time,
        "turn_created_at": time,
        "turn_order": 0,
        "relation": "teach",
        "coverage": "complete",
        **values,
    }


@pytest.mark.parametrize(
    "facts,expected",
    [
        ([], "p0"),
        ([fact()], "p1"),
        ([fact(relation="qa")], "p0"),
        ([fact(coverage="partial")], "p0"),
        ([fact("p1", kind="navigation", navigation="next")], "p2"),
        ([fact("p1", kind="navigation", navigation="jump")], "p1"),
        ([fact("p2")], "p2"),
        ([fact("missing")], "p0"),
        (
            [
                fact("p1", time=0, occurred_at=99),
                fact("p0", turn="t2", time=1, kind="navigation", navigation="jump"),
            ],
            "p0",
        ),
        ([fact("p1"), fact("p0", kind="navigation", navigation="jump")], "p0"),
        ([fact("p1"), fact("p0")], "p2"),
        ([fact("p1"), fact("p0", turn="t2", time=2, kind="navigation", navigation="jump")], "p0"),
        (
            [
                fact("p0", turn="t2", time=2, kind="navigation", navigation="jump"),
                fact("p1"),
                fact("p0", turn="t3", time=3),
            ],
            "p1",
        ),
        (
            [
                fact("p1", occurred_at=99),
                fact("p0", turn="t2", time=2, kind="navigation", navigation="jump"),
            ],
            "p0",
        ),
        (
            [
                fact("p1", turn_order=1),
                fact("p0", turn="t2", turn_order=2, kind="navigation", navigation="jump"),
            ],
            "p0",
        ),
    ],
)
def test_derivation(facts, expected):
    progress = LearningProgress(
        book_id="p",
        modules=[
            LearningModule(
                id="m",
                name="M",
                order=0,
                knowledge_points=[
                    KnowledgePoint(id=f"p{i}", name=f"P{i}", type="concept", module_id="m")
                    for i in range(3)
                ],
            )
        ],
        current_module_id="ignored",
        current_kp_index=99,
    )
    progress._point_records = facts
    assert TurnFocusProjection.derive_cursor(progress) == expected
    progress.modules = []
    assert TurnFocusProjection.derive_cursor(progress) == ""


def test_delivery_order_backward_jump_and_void(world):
    app, course, service = world
    earlier = request(world, [point("kp-2", coverage="complete")], turn="earlier")
    later = request(world, [point("kp-0", coverage="partial")], turn="later", navigation="return")
    assert app.ingest(later).status == "ok"
    assert app.ingest(replace(earlier, occurred_at=9999999999)).status == "ok"
    assert TurnFocusProjection.derive_cursor(app.load(course.path_id)) == "kp-0"
    app.void_turn(
        TurnVoided(
            event_id="void-later",
            user_id=app.scope.user_id,
            workspace_id=app.scope.workspace_id,
            session_id="s1",
            occurred_at=50,
            turn_ids=("later",),
            message_ids=(),
        )
    )
    assert TurnFocusProjection.derive_cursor(app.load(course.path_id)) == "kp-3"
    with app._database.connect(initialize=False) as conn:
        assert (
            conn.execute("SELECT COUNT(*) FROM point_learning_navigation_facts").fetchone()[0] == 0
        )
    progress = app.load(course.path_id)
    progress.modules[0].knowledge_points = [
        KnowledgePoint.model_validate(
            {
                **kp.model_dump(),
                "kind": "concept",
                "weight": "normal",
            }
        )
        for kp in progress.modules[0].knowledge_points
    ]
    snapshot = MasterySnapshotBuilder().from_progress(progress)
    assert (snapshot["module_id"], snapshot["module_title"]) == ("m", "Module")
    assert (snapshot["current"]["kp_id"], snapshot["current"]["name"]) == ("kp-3", "Point 3")
    MasterySnapshotV3.model_validate(snapshot)


def test_next_fact_is_idempotent_and_void_removes_deferral(world):
    app, course, service = world
    req = request(world, [point()], navigation="next")
    assert app.ingest(req).status == app.ingest(req).status == "ok"
    progress = app.load(course.path_id)
    assert progress.current_kp_index == 1
    assert "kp-0" in progress.deferred_objectives
    with app._database.connect(initialize=False) as conn:
        rows = conn.execute("SELECT * FROM point_learning_navigation_facts").fetchall()
        assert len(rows) == 1 and rows[0]["turn_id"] == "t1"
        stored = json.loads(conn.execute("SELECT state_json FROM mastery_paths").fetchone()[0])
        assert "current_kp_index" not in stored and "current_module_id" not in stored
        assert not stored["deferred_objectives"]
    app.delete_turns(session_id="s1", turn_ids=["t1"])
    progress = app.load(course.path_id)
    assert progress.current_kp_index == 0 and not progress.deferred_objectives


def test_native_navigation_only_turn_and_legacy_keys_preserved(world):
    app, course, service = world
    request(world, turn="navigation-only")
    with app._database.connect(initialize=False) as conn:
        conn.execute(
            "UPDATE mastery_paths SET state_json=json_set(state_json,"
            "'$.current_module_id','legacy','$.current_kp_index',42)"
        )
        conn.commit()
    progress = service.navigate_objective(
        course.path_id, "kp-3", session_id="s1", turn_id="navigation-only"
    )
    assert progress.current_kp_index == 3
    app.save(progress)
    with app._database.connect(initialize=False) as conn:
        stored = json.loads(conn.execute("SELECT state_json FROM mastery_paths").fetchone()[0])
        assert stored["current_module_id"] == "legacy" and stored["current_kp_index"] == 42
    app.delete_turns(session_id="s1", turn_ids=["navigation-only"])
    assert app.load(course.path_id).current_kp_index == 0
    with pytest.raises(ValueError, match="active course turn"):
        service.navigate_objective(
            course.path_id, "kp-2", session_id="s1", turn_id="navigation-only"
        )


def test_native_defer_is_turn_fact_and_voidable(world):
    app, course, service = world
    request(world, turn="t1")
    progress = service.navigate_objective(
        course.path_id,
        "kp-1",
        navigation="next",
        session_id="s1",
        turn_id="t1",
    )
    assert progress.current_kp_index == 2
    assert "kp-1" in progress.deferred_objectives
    app.delete_turns(session_id="s1", turn_ids=["t1"])
    assert not app.load(course.path_id).deferred_objectives


def test_internal_order_fields_and_navigation_do_not_change_record_api(world):
    app, course, service = world
    app.ingest(request(world, navigation="next"))
    entries = service.read_point_learning_record(course.course_id, "kp-0").entries
    assert len(entries) == 1 and entries[0]["entry_type"] == "teaching_turn"
    assert "turn_created_at" not in entries[0] and "turn_order" not in entries[0]
