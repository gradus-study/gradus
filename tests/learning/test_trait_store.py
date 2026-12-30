"""Synthetic learning traits exercised through real SQLite persistence."""

from itertools import count
import sqlite3
from uuid import UUID

from pydantic import ValidationError
import pytest

from deeptutor.learning.db import LearningDatabase
from deeptutor.learning.trait_store import TraitInput, TraitStore
from deeptutor.services.session.events import SessionScope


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


def seed_removal(database, *, user="student-a", workspace="workspace-a", kind="worked_cases"):
    # No removal write entry exists yet; persist its future output as blacklist setup.
    with database.transaction() as conn:
        removal_id = conn.execute(
            """INSERT INTO learning_trait_removals
               (user_id,workspace_id,trait_id,kind,statement,situation,reason,removed_at)
               VALUES (?,?,'trait-old',?,'Synthetic old claim','Synthetic old cue',
                       'counterexamples',5)""",
            (user, workspace, kind),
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
    [{"kind": "why_kind"}, {"user": "student-b"}, {"workspace": "workspace-b"}],
)
def test_blacklist_does_not_cross_kind_user_or_workspace(store, database, changes):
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


@pytest.mark.parametrize(
    "scope", [SessionScope("student-b", "workspace-a"), SessionScope("student-a", "workspace-b")]
)
def test_reads_hide_foreign_traits_evidence_and_removals(store, database, scope):
    own = store.create(draft(observation()), now=40)
    seed_removal(database)
    foreign = TraitStore(database, scope=scope)
    theirs = foreign.create(draft(observation("foreign-session")), now=50)
    assert foreign.read(own["id"]) is None
    assert store.read(theirs["id"]) is None
    assert store.read("trait-missing") is None
    assert foreign.list_traits() == [theirs]
    assert store.list_traits() == [own]
    assert foreign.list_removals() == []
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
               (trait_id,user_id,workspace_id,role,source,session_id,hint_level,
                paths_offered,same_problem,occurred_at,note,excluded)
               VALUES (?,'student-a','workspace-a','counterexample','conversation',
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
        foreign = TraitStore(database, scope=SessionScope("student-a", "workspace-b"))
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
