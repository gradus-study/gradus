"""Synthetic learning traits exercised through real SQLite persistence."""

import asyncio
from datetime import datetime, timezone
from itertools import count
import sqlite3
from types import SimpleNamespace
from uuid import UUID

from pydantic import ValidationError
import pytest

from deeptutor.learning.application import LearningApplication
from deeptutor.learning.db import LearningDatabase
from deeptutor.learning.session_cleanup import AcademicSessionCleanup
from deeptutor.learning.storage import LearningStore
from deeptutor.learning.trait_store import CounterexampleInput, TraitInput, TraitStore
from deeptutor.learning.turn_operations import AcademicTurnService
from deeptutor.multi_user.paths import user_context
from deeptutor.services.session.events import SessionEvent, SessionScope
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from deeptutor.services.session.turn_changes import TurnChangeLifecycle
from deeptutor.services.workspace.context import WorkspaceScope, workspace_context


@pytest.fixture
def database(tmp_path, monkeypatch):
    identifiers = count(1)
    monkeypatch.setattr("deeptutor.learning.trait_store.uuid4", lambda: UUID(int=next(identifiers)))
    return LearningDatabase(tmp_path / "learning")


@pytest.fixture
def store(database):
    return TraitStore(database, scope=SessionScope("student-a", "workspace-a"))


def observation(session="session-a", role="support_stuck", **changes):
    fields = {
        "role": role,
        "source": "conversation",
        "session_id": session,
        "turn_ids": ["turn-a", "turn-b"],
        "hint_level": "partial",
        "paths_offered": 2,
        "same_problem": False,
        "occurred_at": 10.0,
        "learner_quote": "I compared the two token collections.",
        "quote_turn_id": "turn-a",
        "note": "The student independently counted a synthetic collection.",
    }
    return fields | changes


def counterexample(session="counter-a", **changes):
    return CounterexampleInput.model_validate(
        observation(session, "counterexample", **changes)
    )


def draft(*evidence, **changes):
    return TraitInput.model_validate(
        {
            "kind": "worked_cases",
            "statement": "Small token collections help connect counting expressions.",
            "situation": "The student compares two counting expressions.",
            "failure_boundary": "No support outside token-counting tasks.",
            "approach": "Offer two small collections before the general expression.",
            "tutor_use": "Choose a small counting case as the entry point.",
            "alternatives": ["The notation may have been unfamiliar."],
            "next_check": "Try a different counting expression with familiar notation.",
            "counterexample_searched": True,
            "evidence": list(evidence),
        }
        | changes
    )


@pytest.mark.parametrize(
    "second_session,searched,expected",
    [
        ("session-b", True, "confirmed"),
        ("session-a", True, "weak"),
        ("session-b", False, "weak"),
    ],
)
def test_confirmation_needs_two_sessions_and_a_counterexample_search(
    store, database, second_session, searched, expected
):
    content = draft(
        observation(occurred_at=30),
        observation(second_session, "support_worked", occurred_at=20, source="prefill"),
        counterexample_searched=searched,
    )
    saved = store.create(content, now=40)
    reopened = TraitStore(database, scope=SessionScope("student-a", "workspace-a"))
    assert saved["id"] == "trait-00000000000000000000000000000001"
    assert saved["confidence"] == expected
    assert saved["last_supported_at"] == 30
    assert saved["created_at"] == saved["updated_at"] == 40
    assert reopened.read(saved["id"]) == saved
    assert reopened.list_traits() == [saved]
    for field in (
        "kind",
        "statement",
        "situation",
        "failure_boundary",
        "approach",
        "tutor_use",
        "alternatives",
        "next_check",
        "counterexample_searched",
    ):
        assert saved[field] == getattr(content, field)
    for actual, expected_evidence in zip(saved["evidence"], content.evidence, strict=True):
        assert actual.items() >= expected_evidence.model_dump().items()
        assert actual["excluded"] is False


def test_support_roles_must_come_from_different_sessions(store):
    same = store.create(
        draft(
            observation("session-a", "support_stuck"),
            observation("session-a", "support_worked"),
        ),
        now=40,
    )
    assert same["confidence"] == "weak"
    paired_across = store.create(
        draft(
            observation("session-a", "support_stuck"),
            observation("session-a", "support_worked"),
            observation("session-b", "support_stuck"),
        ),
        now=40,
    )
    assert paired_across["confidence"] == "confirmed"
    split = store.create(
        draft(
            observation("session-a", "support_stuck"),
            observation("session-b", "support_worked"),
        ),
        now=40,
    )
    assert split["confidence"] == "confirmed"


@pytest.mark.parametrize("role", ["support_stuck", "support_worked"])
def test_one_support_role_never_confirms_even_across_sessions(store, role):
    saved = store.create(draft(observation(role=role), observation("session-b", role)), now=40)
    assert saved["confidence"] == "weak"


@pytest.mark.parametrize("hint", ["route_given", "full_derivation"])
def test_single_supplied_route_is_discarded_and_cannot_supply_a_new_session(store, hint):
    saved = store.create(
        draft(
            observation(),
            observation("session-b", "support_worked", paths_offered=1, hint_level=hint),
        ),
        now=40,
    )
    assert saved["confidence"] == "weak"
    assert [item["session_id"] for item in saved["evidence"]] == ["session-a"]
    assert store.read(saved["id"]) == saved


@pytest.mark.parametrize("hint", ["route_given", "full_derivation"])
def test_no_support_after_single_route_filter_rejects_without_writing(store, database, hint):
    with pytest.raises(ValueError, match="No support evidence remains"):
        store.create(
            draft(observation(role="support_worked", paths_offered=1, hint_level=hint)), now=40
        )
    assert store.list_traits() == []
    with database.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM learning_trait_evidence").fetchone()[0] == 0


@pytest.mark.parametrize(
    "role,paths,hint",
    [
        ("support_stuck", 1, "full_derivation"),
        ("support_worked", 2, "full_derivation"),
        ("support_worked", 1, "partial"),
        ("support_worked", 0, "missing"),
        ("support_worked", 1, "none"),
    ],
)
def test_other_support_is_not_discarded(store, role, paths, hint):
    saved = store.create(
        draft(observation(role=role, paths_offered=paths, hint_level=hint)), now=40
    )
    assert len(saved["evidence"]) == 1
    assert saved["evidence"][0]["hint_level"] == hint


def seed_removal(database, *, user="student-a", kind="worked_cases"):
    # No removal write entry exists yet; persist its future output as blacklist setup.
    with database.transaction() as conn:
        removal_id = conn.execute(
            """INSERT INTO learning_trait_removals
               (user_id,trait_id,kind,statement,situation,reason,removed_at)
               VALUES (?,'trait-old',?,'Synthetic old claim','Synthetic old cue',
                       'counterexamples',5)""",
            (user, kind),
        ).lastrowid
        conn.executemany(
            """INSERT INTO learning_trait_removal_sessions(removal_id,session_id,role)
               VALUES (?,?,?)""",
            [
                (removal_id, "session-a", "support"),
                (removal_id, "session-b", "support"),
                (removal_id, "session-counter", "counterexample"),
            ],
        )
    return removal_id


@pytest.mark.parametrize("sessions", [("session-a",), ("session-a", "session-b")])
def test_blacklisted_kind_cannot_return_from_any_subset_of_old_support(store, database, sessions):
    seed_removal(database)
    with pytest.raises(ValueError, match="requires support from a new conversation"):
        store.create(draft(*(observation(session) for session in sessions)), now=40)
    assert store.list_traits() == []


@pytest.mark.parametrize("new_session", ["session-new", "session-counter"])
def test_blacklist_allows_a_new_support_session_even_if_previously_a_counterexample(
    store, database, new_session
):
    seed_removal(database)
    saved = store.create(draft(observation(), observation(new_session)), now=40)
    assert [item["session_id"] for item in saved["evidence"]] == ["session-a", new_session]


def test_counterexample_with_distinguishing_clue_narrows_without_removing(store):
    saved = store.create(
        draft(observation("support-a"), observation("support-b", "support_worked")), now=40
    )
    assert store.submit_counterexample(
        saved["id"],
        [counterexample()],
        clue="The prompt used unfamiliar symbols.",
        narrowed_situation="The student compares expressions with familiar symbols.",
        now=50,
    ) == "narrowed"
    updated = store.read(saved["id"])
    assert updated["situation"] == "The student compares expressions with familiar symbols."
    assert updated["confidence"] == "confirmed"
    assert updated["updated_at"] == 50
    assert updated["evidence"][-1]["excluded"] is True
    assert store.list_removals() == []


@pytest.mark.parametrize("initial_confidence,expected", [("confirmed", "weak"), ("weak", "weak")])
def test_one_unseparated_counterexample_downgrades_or_keeps_without_removal(
    store, initial_confidence, expected
):
    support = (
        [observation("support-a"), observation("support-b", "support_worked")]
        if initial_confidence == "confirmed"
        else [observation()]
    )
    saved = store.create(draft(*support), now=40)
    assert store.submit_counterexample(saved["id"], [counterexample()], now=50) == (
        "downgraded_or_kept"
    )
    updated = store.read(saved["id"])
    assert updated["confidence"] == expected
    assert updated["updated_at"] == 50
    assert len(store.list_traits()) == 1
    assert store.list_removals() == []


def test_two_unseparated_counterexample_sessions_overturn_across_submissions(store):
    saved = store.create(
        draft(observation("support-a"), observation("support-b", "support_worked")), now=40
    )
    assert store.submit_counterexample(saved["id"], [counterexample("counter-a")], now=50) == (
        "downgraded_or_kept"
    )
    assert store.read(saved["id"])["confidence"] == "weak"
    assert store.submit_counterexample(saved["id"], [counterexample("counter-b")], now=60) == (
        "overturned"
    )
    assert store.read(saved["id"]) is None
    removal = store.list_removals()[0]
    assert removal["reason"] == "counterexamples"
    assert removal["statement"] == saved["statement"]
    assert removal["situation"] == saved["situation"]
    assert removal["removed_at"] == 60
    assert removal["sessions"] == [
        {"session_id": "counter-a", "role": "counterexample"},
        {"session_id": "counter-b", "role": "counterexample"},
        {"session_id": "support-a", "role": "support"},
        {"session_id": "support-b", "role": "support"},
    ]


def test_overturn_blacklists_same_support_but_allows_new_support(store):
    saved = store.create(
        draft(observation("support-a"), observation("support-b", "support_worked")), now=40
    )
    store.submit_counterexample(
        saved["id"], [counterexample("counter-a"), counterexample("counter-b")], now=50
    )
    with pytest.raises(ValueError, match="new conversation"):
        store.create(draft(observation("support-a"), observation("support-b", "support_worked")), now=60)
    recreated = store.create(
        draft(observation("support-a"), observation("support-new", "support_worked")), now=60
    )
    assert store.read(recreated["id"]) == recreated


@pytest.mark.parametrize("delete_method,reason", [
    ("delete_by_student", "student_deleted"),
    ("confirm_alternative", "alternative_confirmed"),
])
def test_removal_entries_blacklist_existing_support_sessions(store, delete_method, reason):
    saved = store.create(
        draft(observation("support-a"), observation("support-b", "support_worked")), now=40
    )
    if delete_method == "delete_by_student":
        store.delete_by_student(saved["id"], now=50)
    else:
        store.confirm_alternative(saved["id"], 0, now=50)
    removal = store.list_removals()[0]
    assert removal["reason"] == reason
    assert removal["sessions"] == [
        {"session_id": "support-a", "role": "support"},
        {"session_id": "support-b", "role": "support"},
    ]
    assert store.read(saved["id"]) is None
    with pytest.raises(ValueError, match="new conversation"):
        store.create(draft(observation("support-a"), observation("support-b", "support_worked")), now=60)
    assert store.create(
        draft(observation("support-a"), observation("support-new", "support_worked")), now=60
    )


def test_invalid_revision_inputs_and_foreign_ids_do_not_write(store):
    saved = store.create(draft(observation()), now=40)
    with pytest.raises(ValueError, match="provided together"):
        store.submit_counterexample(saved["id"], [counterexample()], clue="cue", now=50)
    with pytest.raises(ValueError, match="nonempty"):
        store.submit_counterexample(
            saved["id"], [counterexample()], clue=" ", narrowed_situation="narrowed", now=50
        )
    with pytest.raises(ValueError, match="nonempty"):
        store.submit_counterexample(
            saved["id"], [counterexample()], clue="cue", narrowed_situation=" ", now=50
        )
    with pytest.raises(ValueError, match="found"):
        store.submit_counterexample("foreign-id", [counterexample()], now=50)
    with pytest.raises(ValueError, match="found"):
        store.delete_by_student("foreign-id", now=50)
    with pytest.raises(ValueError, match="found"):
        store.confirm_alternative("foreign-id", 0, now=50)
    with pytest.raises(ValueError, match="out of range"):
        store.confirm_alternative(saved["id"], 1, now=50)
    assert store.read(saved["id"]) == saved


def test_discarded_single_route_does_not_bypass_blacklist(store, database):
    seed_removal(database)
    with pytest.raises(ValueError, match="requires support from a new conversation"):
        store.create(
            draft(
                observation(),
                observation(
                    "session-new", "support_worked", paths_offered=1, hint_level="route_given"
                ),
            ),
            now=40,
        )
    assert store.list_traits() == []


@pytest.mark.parametrize(
    "changes",
    [{"kind": "why_kind"}, {"user": "student-b"}],
)
def test_blacklist_does_not_cross_kind_or_user(store, database, changes):
    seed_removal(database, **changes)
    saved = store.create(draft(observation()), now=40)
    assert store.read(saved["id"]) == saved


@pytest.mark.parametrize(
    "changes,field",
    [
        ({"kind": "learning_style"}, "kind"),
        ({"tutor_use": ""}, "tutor_use"),
        ({"tutor_use": " \n"}, "tutor_use"),
        ({"situation": ""}, "situation"),
        ({"approach": ""}, "approach"),
        ({"statement": ""}, "statement"),
        ({"failure_boundary": ""}, "failure_boundary"),
        ({"next_check": ""}, "next_check"),
        ({"evidence": []}, "evidence"),
        ({"confidence": "confirmed"}, "confidence"),
        ({"alternatives": [3]}, "alternatives"),
    ],
)
def test_invalid_trait_input_reports_field_and_leaves_no_trait(store, changes, field):
    with pytest.raises(ValidationError, match=field):
        store.create(draft(observation(), **changes), now=40)
    assert store.list_traits() == []


@pytest.mark.parametrize(
    "changes,reason",
    [
        ({"quote_turn_id": None}, "requires quote_turn_id"),
        ({"quote_turn_id": "turn-other"}, "must belong to turn_ids"),
        ({"learner_quote": None, "quote_turn_id": "turn-other"}, "must belong to turn_ids"),
        ({"learner_quote": "two\nlines"}, "must not contain newlines"),
        ({"learner_quote": "two\rlines"}, "must not contain newlines"),
        ({"learner_quote": "x" * 201}, "learner_quote"),
        ({"turn_ids": []}, "turn_ids"),
        ({"role": "counterexample"}, "role"),
        ({"source": "external"}, "source"),
        ({"paths_offered": -1}, "paths_offered"),
        ({"hint_level": "unknown"}, "hint_level"),
        ({"extra_note": "not accepted"}, "extra_note"),
    ],
)
def test_invalid_evidence_reports_reason_and_leaves_no_trait(store, changes, reason):
    with pytest.raises(ValidationError, match=reason):
        store.create(draft(observation(**changes)), now=40)
    assert store.list_traits() == []


def test_optional_quote_empty_alternatives_and_duplicate_turns_roundtrip(store):
    saved = store.create(
        draft(
            observation(learner_quote=None, quote_turn_id=None, turn_ids=["turn-a", "turn-a"]),
            alternatives=[],
        ),
        now=40,
    )
    assert saved["alternatives"] == []
    assert saved["evidence"][0]["turn_ids"] == ["turn-a"]
    assert saved["evidence"][0]["learner_quote"] is None


@pytest.mark.parametrize(
    "kind",
    [
        "anchor_contrast",
        "worked_cases",
        "entry_concreteness",
        "why_kind",
        "explicitness",
        "knowledge_structure",
        "help_after_attempt",
        "justification",
    ],
)
def test_all_eight_kinds_are_storable(store, kind):
    saved = store.create(draft(observation(), kind=kind), now=40)
    assert store.read(saved["id"])["kind"] == kind


def test_reads_hide_foreign_traits_and_workspace_does_not_change_user_scope(store, database):
    own = store.create(draft(observation()), now=40)
    seed_removal(database)
    foreign = TraitStore(database, scope=SessionScope("student-b", "workspace-a"))
    other_workspace = TraitStore(database, scope=SessionScope("student-a", "workspace-b"))
    theirs = foreign.create(draft(observation("foreign-session")), now=50)
    assert foreign.read(own["id"]) is None
    assert store.read(theirs["id"]) is None
    assert store.read("trait-missing") is None
    assert foreign.list_traits() == [theirs]
    assert store.list_traits() == [own]
    assert foreign.list_removals() == []
    assert other_workspace.read(own["id"]) == own
    assert other_workspace.list_removals() == store.list_removals()
    removal = store.list_removals()[0]
    assert removal["reason"] == "counterexamples"
    assert removal["statement"] == "Synthetic old claim"
    assert removal["situation"] == "Synthetic old cue"
    assert removal["sessions"] == [
        {"session_id": "session-a", "role": "support"},
        {"session_id": "session-b", "role": "support"},
        {"session_id": "session-counter", "role": "counterexample"},
    ]


@pytest.mark.parametrize("excluded,expected", [(0, "weak"), (1, "confirmed")])
def test_confidence_ignores_only_excluded_counterexamples(store, database, excluded, expected):
    saved = store.create(draft(observation(), observation("session-b", "support_worked")), now=40)
    # Revisions have no writer yet; set up their persisted counterexample for recalculation.
    with database.transaction() as conn:
        evidence_id = conn.execute(
            """INSERT INTO learning_trait_evidence
               (trait_id,user_id,role,source,session_id,hint_level,
                paths_offered,same_problem,occurred_at,note,excluded)
               VALUES (?,'student-a','counterexample','conversation',
                       'counter-session','none',0,0,90,'Synthetic contrary outcome',?)""",
            (saved["id"], excluded),
        ).lastrowid
        conn.execute(
            """INSERT INTO learning_trait_evidence_turns(evidence_id,turn_id)
               VALUES (?,'counter-turn')""",
            (evidence_id,),
        )
        assert store.confidence_in(conn, saved["id"]) == expected
        assert store.confidence_in(conn, "missing-trait") == "weak"
        foreign = TraitStore(database, scope=SessionScope("student-b", "workspace-b"))
        assert foreign.confidence_in(conn, saved["id"]) == "weak"
    reread = store.read(saved["id"])
    assert reread["last_supported_at"] == 10
    assert reread["evidence"][-1]["turn_ids"] == ["counter-turn"]


@pytest.mark.parametrize(
    "table,column,value",
    [
        ("learning_traits", "kind", "unknown"),
        ("learning_traits", "confidence", "strong"),
        ("learning_traits", "tutor_use", ""),
        ("learning_traits", "counterexample_searched", 2),
        ("learning_traits", "alternatives_json", "{}"),
        ("learning_trait_evidence", "role", "unsupported"),
        ("learning_trait_evidence", "source", "external"),
        ("learning_trait_evidence", "hint_level", "unknown"),
        ("learning_trait_evidence", "paths_offered", -1),
        ("learning_trait_evidence", "same_problem", 2),
        ("learning_trait_evidence", "excluded", 2),
        ("learning_trait_evidence", "learner_quote", "x" * 201),
        ("learning_trait_evidence", "learner_quote", "two\nlines"),
        ("learning_trait_evidence", "quote_turn_id", None),
        ("learning_trait_evidence_turns", "turn_id", ""),
        ("learning_trait_removals", "reason", "unknown"),
        ("learning_trait_removal_sessions", "role", "unknown"),
    ],
)
def test_database_constraints_reject_invalid_persisted_values(
    store, database, table, column, value
):
    saved = store.create(draft(observation()), now=40)
    seed_removal(database)
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        with database.transaction() as conn:
            conn.execute(f"UPDATE {table} SET {column}=?", (value,))
    assert store.read(saved["id"]) == saved


def test_foreign_keys_cascade_evidence_turns_and_removal_sessions(store, database):
    saved = store.create(draft(observation()), now=40)
    seed_removal(database)
    with database.transaction() as conn:
        conn.execute("DELETE FROM learning_traits WHERE id=?", (saved["id"],))
        conn.execute("DELETE FROM learning_trait_removals")
    with database.connect() as conn:
        for table in (
            "learning_trait_evidence",
            "learning_trait_evidence_turns",
            "learning_trait_removal_sessions",
        ):
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


def test_deleting_a_trait_supported_twice_by_one_conversation_records_it_once(store):
    saved = store.create(
        draft(observation("support-a"), observation("support-a", "support_worked")), now=40
    )
    store.delete_by_student(saved["id"], now=50)
    assert store.list_removals()[0]["sessions"] == [
        {"session_id": "support-a", "role": "support"}
    ]


@pytest.fixture
def deletion_entries(tmp_path, database, monkeypatch, make_user):
    # Deletion must still forget evidence when collection is switched off.
    monkeypatch.setenv("DEEPTUTOR_STUDENT_MODEL_ENABLED", "false")
    monkeypatch.setattr(
        "deeptutor.learning.application.time", SimpleNamespace(time=lambda: 100.0)
    )
    scope = SessionScope("student-a", "workspace-a")
    learning = LearningStore(tmp_path / "learning", scope=scope)
    cleanup = AcademicSessionCleanup(scope, lambda: learning)
    application = LearningApplication(database, scope=scope)
    identifiers = count(100)
    fixed_clock = SimpleNamespace(
        now=lambda _tz: datetime(2026, 1, 1, tzinfo=timezone.utc)
    )
    for module in ("deletion_outbox", "turn_changes"):
        monkeypatch.setattr(f"deeptutor.services.session.{module}.datetime", fixed_clock)
        monkeypatch.setattr(
            f"deeptutor.services.session.{module}.uuid",
            SimpleNamespace(uuid4=lambda: UUID(int=next(identifiers))),
        )
    monkeypatch.setattr(
        "deeptutor.services.session.sqlite_store.time", SimpleNamespace(time=lambda: 100.0)
    )
    sessions = SQLiteSessionStore(tmp_path / "sessions.sqlite3", session_scope=scope)
    sessions.deletions._clock = lambda: 100.0
    sessions.turn_voids._clock = lambda: 100.0
    sessions.deletions.registry.subscribe(
        SessionEvent.deleted, cleanup, subscriber_id="academic"
    )
    sessions.deletions.set_consumer_enabled(subscriber_id="academic", enabled=True)
    hooks = AcademicTurnService(scope, sessions.deletions.registry, lambda: application)
    sessions.turn_change_lifecycle = TurnChangeLifecycle(sessions, lambda: hooks, scope)
    user = make_user(scope.user_id)
    workspace = WorkspaceScope(scope.workspace_id, user.scope.root, tmp_path / "content")
    messages = {}
    with user_context(user), workspace_context(workspace):
        for session_id in ("session-a", "session-b", "counter-a", "counter-b"):
            sessions._create_session_sync(session_id=session_id)
        for turn_id in ("turn-a", "turn-b"):
            sessions._begin_turn_sync("session-a", turn_id=turn_id)
            messages[turn_id] = sessions._add_message_sync(
                "session-a", "user", "Synthetic token comparison.",
                metadata={"turn_id": turn_id},
            )
            sessions._transition_turn_sync(turn_id, "completed")

    def delete_session(session_id):
        with user_context(user), workspace_context(workspace):
            asyncio.run(sessions.delete_session(session_id))
        assert sessions._get_session_sync(session_id) is None

    def delete_turns(session_id, *turn_ids):
        with user_context(user), workspace_context(workspace):
            for turn_id in turn_ids:
                asyncio.run(sessions.delete_turn_by_message(session_id, messages[turn_id]))
                assert sessions._get_turn_sync(turn_id) is None

    return SimpleNamespace(session=delete_session, turns=delete_turns)


def test_session_deletion_forgets_evidence_and_downgrades_remaining_support(
    store, deletion_entries
):
    saved = store.create(
        draft(observation(), observation("session-b", "support_worked")), now=40
    )
    assert saved["confidence"] == "confirmed"
    deletion_entries.session("session-a")
    updated = store.read(saved["id"])
    assert updated["confidence"] == "weak"
    assert [item["session_id"] for item in updated["evidence"]] == ["session-b"]
    assert updated["evidence"][0] == saved["evidence"][1]
    assert store.list_removals() == []
    deletion_entries.session("session-a")
    assert store.read(saved["id"]) == updated


@pytest.mark.parametrize("operation", ["session", "turns"])
def test_source_deletion_removes_trait_without_support_instead_of_blacklisting(
    store, database, deletion_entries, operation
):
    saved = store.create(draft(observation()), now=40)
    store.submit_counterexample(saved["id"], [counterexample()], now=50)
    if operation == "session":
        deletion_entries.session("session-a")
    else:
        deletion_entries.turns("session-a", "turn-a", "turn-b")
    assert store.read(saved["id"]) is None
    assert store.list_removals() == []
    with database.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM learning_trait_evidence").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM learning_trait_evidence_turns").fetchone()[0] == 0


def test_turn_deletion_clears_quote_but_keeps_other_turns_and_other_sessions(
    store, deletion_entries
):
    saved = store.create(
        draft(observation(), observation("session-b", "support_worked")), now=40
    )
    deletion_entries.turns("session-a", "turn-a")
    updated = store.read(saved["id"])
    assert updated["confidence"] == "confirmed"
    remaining = updated["evidence"][0]
    assert remaining["turn_ids"] == ["turn-b"]
    assert remaining["learner_quote"] is None
    assert remaining["quote_turn_id"] is None
    assert updated["evidence"][1] == saved["evidence"][1]
    deletion_entries.turns("session-a", "turn-b")
    updated = store.read(saved["id"])
    assert updated["evidence"] == [saved["evidence"][1]]
    assert updated["confidence"] == "weak"
    deletion_entries.turns("session-a", "turn-b")
    assert store.read(saved["id"]) == updated


def test_deleting_nonquote_turn_preserves_quote_and_blacklist(store, deletion_entries):
    removed = store.create(draft(observation()), now=40)
    store.delete_by_student(removed["id"], now=50)
    blacklist = store.list_removals()
    saved = store.create(draft(observation(), observation("session-new")), now=60)
    deletion_entries.turns("session-a", "turn-b")
    updated = store.read(saved["id"])
    assert updated["evidence"][0]["turn_ids"] == ["turn-a"]
    assert updated["evidence"][0]["learner_quote"] == saved["evidence"][0]["learner_quote"]
    assert updated["evidence"][0]["quote_turn_id"] == "turn-a"
    assert store.list_removals() == blacklist
    deletion_entries.turns("session-a")
    assert store.read(saved["id"]) == updated


def test_session_deletion_prunes_blacklist_references_and_removes_supportless_shells(
    store, deletion_entries
):
    sole = store.create(draft(observation()), now=40)
    store.submit_counterexample(
        sole["id"], [counterexample("counter-a"), counterexample("counter-b")], now=50
    )
    paired = store.create(
        draft(observation(), observation("session-b", "support_worked")), now=60
    )
    store.delete_by_student(paired["id"], now=70)
    before = store.list_removals()
    deletion_entries.session("counter-a")
    updated = store.list_removals()
    assert updated[0]["sessions"] == [
        {"session_id": "counter-b", "role": "counterexample"},
        {"session_id": "session-a", "role": "support"},
    ]
    assert updated[1] == before[1]
    deletion_entries.session("session-a")
    remaining = store.list_removals()
    assert [item["trait_id"] for item in remaining] == [paired["id"]]
    assert remaining[0]["sessions"] == [{"session_id": "session-b", "role": "support"}]
    deletion_entries.session("session-b")
    assert store.list_removals() == []


@pytest.mark.parametrize("operation", ["session", "turns"])
def test_source_deletion_is_user_scoped_not_workspace_scoped(
    store, database, deletion_entries, operation
):
    foreign = TraitStore(database, scope=SessionScope("student-b", "workspace-a"))
    other_workspace = TraitStore(database, scope=SessionScope("student-a", "workspace-b"))
    foreign_trait = foreign.create(draft(observation()), now=40)
    foreign_removed = foreign.create(draft(observation()), now=40)
    foreign.delete_by_student(foreign_removed["id"], now=50)
    foreign_blacklist = foreign.list_removals()
    own = other_workspace.create(draft(observation()), now=40)
    own_removed = store.create(draft(observation()), now=40)
    store.delete_by_student(own_removed["id"], now=50)
    own_blacklist = store.list_removals()
    if operation == "session":
        deletion_entries.session("session-a")
        assert store.list_removals() == []
    else:
        deletion_entries.turns("session-a", "turn-a", "turn-b")
        assert store.list_removals() == own_blacklist
    assert other_workspace.read(own["id"]) is None
    assert foreign.read(foreign_trait["id"]) == foreign_trait
    assert foreign.list_removals() == foreign_blacklist
