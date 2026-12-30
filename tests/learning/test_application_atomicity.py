"""Failures after the final write roll back each complete academic use case."""

import pytest

from deeptutor.access.account import get_current_user
from deeptutor.learning.application import LearningApplication
from deeptutor.learning.course_models import CourseProposal
from deeptutor.learning.course_repository import CourseRepository
from deeptutor.learning.course_store import BindingDraft, CourseStore
from deeptutor.learning.learning_data import LearningDataStore
from deeptutor.learning.learning_ingest import IngestRequest
from deeptutor.learning.models import KnowledgePoint, LearningModule
from deeptutor.learning.path_repository import PathRepository
from deeptutor.learning.storage import LearningStore
from deeptutor.learning.teaching_repository import TeachingRepository
from deeptutor.services.workspace.context import current_workspace_id


def snapshot(store):
    with store._connect() as conn:
        tables = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
            )
        ]
        return {
            table: [tuple(row) for row in conn.execute(f'SELECT * FROM "{table}" ORDER BY rowid')]
            for table in tables
        }


def fail_after(monkeypatch, owner, method):
    original = getattr(owner, method)
    calls = []

    def fail(*args, **kwargs):
        original(*args, **kwargs)
        calls.append(method)
        raise RuntimeError("injected final write")

    monkeypatch.setattr(owner, method, fail)
    return calls


def event(course, seq, event_type="move_executed", **payload):
    if event_type == "turn_focus":
        payload = {
            "points": [
                {
                    "kp_id": "point",
                    "relation": payload["relation"],
                    "coverage": "complete",
                    "learner_said": "An answer",
                    "taught": "A synthetic explanation",
                }
            ],
            "navigation": payload["navigation"],
        }
    return {
        "schema": "tm.learning_event.v5",
        "session_id": "session",
        "turn_id": "first",
        "course_id": course.course_id,
        "seq": seq,
        "event_type": event_type,
        "phase": "performance",
        "move": "explain_concept",
        "move_vocab_version": "d44.v1",
        "kp_id": "point",
        "payload": payload,
    }


def request(course, events):
    return IngestRequest(
        session_id="session",
        turn_id="first",
        course_id=course.course_id,
        learner_message="An answer",
        user_id=get_current_user().id,
        workspace_id="",
        events=events,
        candidate_kp_ids=frozenset({"point"}),
    )


@pytest.fixture
def world(tmp_path):
    store = LearningStore(tmp_path)
    courses = CourseStore(store)
    course, binding, _ = courses.create_course(
        canonical_name="Algebra", discipline="math", session_id="session"
    )
    progress = store.load(course.path_id)
    progress.modules = [
        LearningModule(
            id="module",
            name="Module",
            order=1,
            knowledge_points=[
                KnowledgePoint(id="point", module_id="module", name="Point", type="concept")
            ],
        )
    ]
    store.save(progress)
    courses.commit_turn(
        session_id="session", turn_id="first", mode="study", draft=None, proposal=None, jev=None
    )
    data = LearningDataStore(store)
    assert data.ingest(request(course, [event(course, 0)])).status == "ok"
    with store._connect() as conn:
        # Historical attempt rows remain part of the atomic rekey/delete cascade.
        conn.execute(
            "INSERT INTO tm_attempt_meta (attempt_ref,path_id,course_id,session_id,turn_id,kp_id) "
            "VALUES ('old-attempt', ?, ?, 'session', 'first', 'point')",
            (course.path_id, course.course_id),
        )
        anchor = str(conn.execute("SELECT id FROM tm_events WHERE seq=0").fetchone()[0])
        conn.execute(
            "INSERT INTO tm_notation "
            "(course_id,kind,symbol,norm_key,first_event_id,first_turn_id) "
            "VALUES (?, 'symbol', 'x', 'x', ?, 'first')",
            (course.course_id, anchor),
        )
        mid = conn.execute(
            "INSERT INTO tm_misconceptions (course_id,path_id,kp_id,error_code,status) "
            "VALUES (?, ?, 'point', 'understanding', 'active')",
            (course.course_id, course.path_id),
        ).lastrowid
        conn.execute(
            "INSERT INTO tm_misconception_evidence "
            "(misconception_id,event_id,role,source) VALUES (?, ?, 'support', 'inference')",
            (mid, anchor),
        )
    courses.finish_turn("first")
    return store, courses, course, binding


def test_rekey_rolls_back_events_attempts_notation_and_misconception_merge(world, monkeypatch):
    store, courses, old, _binding = world
    target, _, _ = courses.create_course(canonical_name="Geometry", discipline="math")
    with store._connect() as conn:
        conn.execute(
            "INSERT INTO tm_misconceptions (course_id,path_id,kp_id,error_code,status) "
            "VALUES (?, ?, 'point', 'understanding', 'active')",
            (target.course_id, target.path_id),
        )
    before = snapshot(store)
    fail_after(monkeypatch, CourseRepository, "course_correct_update_course_proposals")
    with pytest.raises(RuntimeError, match="injected final write"):
        courses.correct("session", target.course_id)
    assert snapshot(store) == before
    assert courses.open_binding("session").course_id == old.course_id


def test_detach_rolls_back_void_materialization_purge_marker_and_scratch_cascades(
    world, monkeypatch
):
    store, _courses, _course, _binding = world
    store.bind_session("scratch", "session", owns_path=True)
    with store._connect() as conn:
        conn.execute(
            "UPDATE tm_turn_records SET status='superseded', superseded_by_turn_id='replacement' "
            "WHERE turn_id='first'"
        )
    before = snapshot(store)
    fail_after(monkeypatch, PathRepository, "path_detach_session_delete_paths")
    with pytest.raises(RuntimeError, match="injected final write"):
        store.detach_session(
            user_id=get_current_user().id, workspace_id=current_workspace_id(), session_id="session"
        )
    assert snapshot(store) == before


def test_ingest_retries_whole_batch_and_only_commits_separate_failure_status(world, monkeypatch):
    store, _courses, course, _binding = world
    before = snapshot(store)
    original = TeachingRepository._mark_turn
    calls = []

    def fail_success(self, *args, **kwargs):
        original(self, *args, **kwargs)
        calls.append(kwargs["status"])
        if kwargs["status"] != "failed":
            raise RuntimeError("injected final write")

    monkeypatch.setattr(TeachingRepository, "_mark_turn", fail_success)
    batch = request(
        course,
        [
            event(course, 1, "turn_focus", relation="teach", navigation="next"),
            event(course, 2, "hint_given", kind="answer_shown", exercise_ids=["bank-item"]),
            event(
                course,
                3,
                "notation_introduced",
                notation_kind="symbol",
                symbol="y",
                meaning="Y",
                norm_key="sym:y",
            ),
        ],
    )
    app = LearningApplication(store._db, learning_store=store, scope=store.scope)
    with pytest.raises(RuntimeError, match="injected final write"):
        app._ingest_once(batch)
    assert snapshot(store) == before
    calls.clear()
    result = app.ingest(batch)
    assert result.status == "failed"
    assert calls == ["ok", "ok", "failed"]
    after = snapshot(store)
    assert after.pop("tm_turn_records") != before.pop("tm_turn_records")
    assert after == before


@pytest.mark.parametrize("new_binding", [False, True])
def test_first_turn_match_rolls_back_binding_record_and_proposal(world, monkeypatch, new_binding):
    store, courses, course, _binding = world
    assert (
        LearningDataStore(store)
        .ingest(
            request(course, [event(course, 1, "turn_focus", relation="teach", navigation="next")])
        )
        .status
        == "ok"
    )
    before = snapshot(store)
    fail_after(monkeypatch, CourseRepository, "_insert_proposal")
    session_id = "new-session" if new_binding else "session"
    proposal = CourseProposal(
        proposal_id="proposal", session_id=session_id, turn_id="second", kind="candidates"
    )
    with pytest.raises(RuntimeError, match="injected final write"):
        courses.commit_turn(
            session_id=session_id,
            turn_id="second",
            mode="study",
            draft=BindingDraft(state="pending", source="jev_auto") if new_binding else None,
            proposal=proposal,
            jev={},
        )
    assert snapshot(store) == before


@pytest.mark.parametrize("adopt", [False, True])
def test_create_and_adopt_roll_back_path_identity_membership_and_backfill(
    tmp_path, monkeypatch, adopt
):
    store = LearningStore(tmp_path)
    if adopt:
        store.bind_session("legacy", "session", owns_path=True)
    courses = CourseStore(store)
    courses.commit_turn(
        session_id="session",
        turn_id="unbound",
        mode="study",
        draft=BindingDraft(state="pending", source="jev_auto"),
        proposal=None,
        jev=None,
    )
    with store._connect() as conn:
        conn.execute(
            "INSERT INTO tm_attempt_meta (attempt_ref,path_id,session_id,turn_id,kp_id) "
            "VALUES ('legacy-attempt', ?, 'session', 'unbound', 'k')",
            ("legacy" if adopt else "",),
        )
    courses.finish_turn("unbound")
    before = snapshot(store)
    fail_after(monkeypatch, CourseRepository, "_settle_proposals")
    with pytest.raises(RuntimeError, match="injected final write"):
        courses.create_course(
            canonical_name="Algebra",
            discipline="math",
            aliases=["Linear algebra"],
            session_id="session",
            adopt_path_id="legacy" if adopt else "",
        )
    assert snapshot(store) == before
