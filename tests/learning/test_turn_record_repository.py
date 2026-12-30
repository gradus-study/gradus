"""Real SQLite checks for the per-turn issued-record whitelist."""

import sqlite3

from pydantic import ValidationError
import pytest

from deeptutor.learning.db import LearningDatabase
from deeptutor.learning.turn_record_repository import TurnRecordRef, TurnRecordRepository

OWNER = {"user_id": "student-a", "session_id": "current-chat", "turn_id": "current-turn"}
MASTERY = TurnRecordRef(
    ref="m1", kind="mastery", path_id="path", kp_id="point", conditions_version="version-a"
)
CONDITION = TurnRecordRef(
    ref="m2",
    kind="mastery",
    path_id="path",
    kp_id="point",
    conditions_version="version-b",
    condition_id="2",
)
TRAIT = TurnRecordRef(ref="t1", kind="trait", trait_id="trait-a")
CONVERSATION = TurnRecordRef(ref="c1", kind="conversation", source_session_id="earlier-chat")
ENTRIES = [MASTERY, CONDITION, TRAIT, CONVERSATION]


@pytest.fixture
def database(tmp_path):
    return LearningDatabase(tmp_path / "academic")


def register(database, entries=ENTRIES, *, owner=OWNER, expires_at=200.0):
    with database.transaction() as conn:
        TurnRecordRepository(conn).replace(
            **owner, entries=entries, now=100.0, expires_at=expires_at
        )


def lookup(database, ref="m1", *, owner=OWNER, now=101.0):
    with database.connect(read_only=True) as conn:
        return TurnRecordRepository(conn).lookup(**owner, ref=ref, now=now)


def test_registration_cleans_expired_pointers_in_its_existing_transaction(database):
    register(database)
    other = {**OWNER, "user_id": "student-b"}
    with database.transaction() as conn:
        TurnRecordRepository(conn).replace(
            **other, entries=[TRAIT], now=200.0, expires_at=300.0
        )
    assert lookup(database) is None
    assert lookup(database, "t1", owner=other, now=200.0) == TRAIT
    with database.connect(read_only=True) as conn:
        assert conn.execute("SELECT count(*) FROM turn_record_refs").fetchone()[0] == 1


def test_all_pointer_types_survive_reopening_without_workspace_or_source_text(database):
    register(database)
    reopened = LearningDatabase(database.db_path.parent)
    assert [lookup(reopened, row.ref) for row in ENTRIES] == ENTRIES
    with reopened.connect() as conn:
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(turn_record_refs)")}
        assert columns == {
            "user_id",
            "session_id",
            "turn_id",
            "ref",
            "kind",
            "path_id",
            "kp_id",
            "conditions_version",
            "condition_id",
            "trait_id",
            "source_session_id",
            "expires_at",
        }
        assert conn.execute("SELECT count(*) FROM turn_record_refs").fetchone()[0] == 4


@pytest.mark.parametrize(
    "owner,ref",
    [
        (OWNER, "m3"),
        (OWNER, "s1"),
        ({**OWNER, "user_id": "student-b"}, "m1"),
        ({**OWNER, "session_id": "other-chat"}, "m1"),
        ({**OWNER, "turn_id": "other-turn"}, "m1"),
    ],
)
def test_unissued_and_foreign_refs_have_the_same_missing_result(database, owner, ref):
    register(database)
    assert lookup(database) == MASTERY
    assert lookup(database, ref, owner=owner) is None


def test_same_ref_is_independent_for_every_turn_identity(database):
    owners = [
        OWNER,
        {**OWNER, "user_id": "student-b"},
        {**OWNER, "session_id": "another-chat"},
        {**OWNER, "turn_id": "another-turn"},
    ]
    for i, owner in enumerate(owners):
        register(database, [TRAIT.model_copy(update={"trait_id": f"trait-{i}"})], owner=owner)
    register(database, [], owner=OWNER)
    assert lookup(database, "t1") is None
    for i, owner in enumerate(owners[1:], start=1):
        assert lookup(database, "t1", owner=owner) == TRAIT.model_copy(
            update={"trait_id": f"trait-{i}"}
        )


def test_replace_registers_only_final_entries_and_empty_batch_revokes(database):
    register(database)
    changed = MASTERY.model_copy(update={"conditions_version": "version-new"})
    register(database, (row for row in [changed, TRAIT]))
    assert lookup(database) == changed
    assert lookup(database, "t1") == TRAIT
    assert lookup(database, "m2") is None
    assert lookup(database, "c1") is None
    register(database, [])
    assert all(lookup(database, row.ref) is None for row in ENTRIES)


def test_reader_sees_complete_old_then_complete_new_batch(database):
    register(database)
    with database.transaction() as conn:
        TurnRecordRepository(conn).replace(**OWNER, entries=[TRAIT], now=100.0, expires_at=300.0)
        assert [lookup(database, row.ref) for row in ENTRIES] == ENTRIES
    assert [lookup(database, row.ref) for row in ENTRIES] == [None, None, TRAIT, None]


def test_failed_insert_rolls_back_delete_and_partial_replacement(database):
    register(database, [MASTERY])
    with database.connect() as conn:
        conn.execute(
            """CREATE TRIGGER reject_trait BEFORE INSERT ON turn_record_refs
               WHEN NEW.kind='trait'
               BEGIN SELECT RAISE(ABORT, 'synthetic insert failure'); END"""
        )
    with pytest.raises(sqlite3.IntegrityError, match="synthetic insert failure"):
        with database.transaction() as conn:
            TurnRecordRepository(conn).replace(
                **OWNER, entries=[CONVERSATION, TRAIT], now=100.0, expires_at=200.0
            )
    assert lookup(database) == MASTERY
    assert lookup(database, "c1") is None
    assert lookup(database, "t1") is None


@pytest.mark.parametrize("now,readable", [(199.999, True), (200.0, False), (200.001, False)])
def test_expiry_is_exclusive_even_before_physical_cleanup(database, now, readable):
    register(database)
    assert lookup(database, now=now) == (MASTERY if readable else None)
    with database.connect() as conn:
        assert conn.execute("SELECT count(*) FROM turn_record_refs").fetchone()[0] == 4


def test_expired_cleanup_crosses_owners_but_preserves_live_rows(database):
    register(database)
    other = {**OWNER, "user_id": "student-b"}
    register(database, [TRAIT], owner=other, expires_at=201.0)
    with database.transaction() as conn:
        repo = TurnRecordRepository(conn)
        assert repo.purge_expired(now=199.999) == 0
        assert repo.purge_expired(now=200.0) == 4
        assert repo.purge_expired(now=200.0) == 0
    assert lookup(database, "t1", owner=other, now=200.0) == TRAIT
    with database.connect() as conn:
        assert conn.execute("SELECT ref FROM turn_record_refs").fetchall()[0]["ref"] == "t1"


def test_writes_refuse_autocommit_connections(database):
    with database.connect() as conn:
        repo = TurnRecordRepository(conn)
        with pytest.raises(RuntimeError, match="caller-owned transaction"):
            repo.replace(**OWNER, entries=ENTRIES, now=100.0, expires_at=200.0)
        with pytest.raises(RuntimeError, match="caller-owned transaction"):
            repo.purge_expired(now=200.0)
        assert conn.execute("SELECT count(*) FROM turn_record_refs").fetchone()[0] == 0


@pytest.mark.parametrize(
    "changes,error",
    [
        ({"expires_at": 100.0}, "expiry must be later"),
        ({"expires_at": 99.0}, "expiry must be later"),
        ({"expires_at": float("inf")}, "time must be finite"),
        ({"now": float("nan")}, "time must be finite"),
        ({"user_id": " "}, "turn identity must be nonempty"),
        ({"entries": [MASTERY, MASTERY]}, "record refs must be unique"),
    ],
)
def test_invalid_replacement_preserves_existing_batch(database, changes, error):
    register(database)
    kwargs = {**OWNER, "entries": ENTRIES, "now": 100.0, "expires_at": 200.0, **changes}
    with database.transaction() as conn:
        with pytest.raises(ValueError, match=error):
            TurnRecordRepository(conn).replace(**kwargs)
    assert [lookup(database, row.ref) for row in ENTRIES] == ENTRIES


@pytest.mark.parametrize("operation", ["lookup", "purge_expired"])
def test_nonfinite_read_or_cleanup_clock_is_rejected(database, operation):
    with database.transaction() as conn:
        kwargs = {**OWNER, "ref": "m1"} if operation == "lookup" else {}
        with pytest.raises(ValueError, match="time must be finite"):
            getattr(TurnRecordRepository(conn), operation)(**kwargs, now=float("inf"))


@pytest.mark.parametrize(
    "changes",
    [
        {"kind": "unknown"},
        {"path_id": None},
        {"conditions_version": ""},
        {"kp_id": " "},
        {"trait_id": "other-kind"},
        {"learner_quote": "synthetic text must not be stored"},
        {"workspace_id": "not-a-scope"},
        {"ref": "arbitrary"},
    ],
)
def test_pointer_validation_rejects_text_scope_and_incomplete_sources(changes):
    with pytest.raises(ValidationError):
        TurnRecordRef.model_validate({**MASTERY.model_dump(), **changes})


@pytest.mark.parametrize(
    "entry,changes",
    [
        (TRAIT, {"trait_id": None}),
        (TRAIT, {"condition_id": "1"}),
        (CONVERSATION, {"source_session_id": None}),
        (CONVERSATION, {"path_id": "other-kind"}),
    ],
)
def test_nonmastery_pointer_fields_must_match_kind(entry, changes):
    with pytest.raises(ValidationError, match="record pointer fields must match kind"):
        TurnRecordRef.model_validate({**entry.model_dump(), **changes})


@pytest.mark.parametrize("entry", [MASTERY, TRAIT, CONVERSATION])
@pytest.mark.parametrize("prefix", ["m", "t", "c"])
def test_ref_prefix_must_match_pointer_kind(entry, prefix):
    fields = {**entry.model_dump(), "ref": f"{prefix}9"}
    if prefix == {"mastery": "m", "trait": "t", "conversation": "c"}[entry.kind]:
        assert TurnRecordRef.model_validate(fields).ref == f"{prefix}9"
    else:
        with pytest.raises(ValidationError, match="record ref prefix must match kind"):
            TurnRecordRef.model_validate(fields)


@pytest.mark.parametrize("entry", [MASTERY, TRAIT, CONVERSATION])
def test_self_report_refs_are_display_only_and_cannot_be_registered(database, entry):
    register(database)
    with database.transaction() as conn:
        with pytest.raises(ValidationError, match="String should match pattern"):
            TurnRecordRepository(conn).replace(
                **OWNER,
                entries=[{**entry.model_dump(), "ref": "s1"}],
                now=100.0,
                expires_at=200.0,
            )
    assert [lookup(database, row.ref) for row in ENTRIES] == ENTRIES
    assert lookup(database, "s1") is None


@pytest.mark.parametrize("ref", ["s1", "t9", "c9", "m", "m0001", "m1x", "m１"])
def test_database_also_rejects_self_reports_mismatched_and_malformed_refs(database, ref):
    register(database, [MASTERY])
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        with database.transaction() as conn:
            conn.execute("UPDATE turn_record_refs SET ref=?", (ref,))
    assert lookup(database) == MASTERY
