"""Section 4: DT ingestion into ``tm_notation`` (interfaces G2, G4-G7).

Every case drives the production ingest entry (``LearningDataStore.ingest``) against a turn record that
``CourseStore.commit_turn`` wrote, so "bound to a course" and "regenerated" are the production flows
themselves, not fixtures.

Rule L12 is locked here: idempotency is keyed by event identity — replaying the same event
changes nothing, while a new event with the same key only updates ``last_used_at``.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from types import SimpleNamespace

from deeptutor.learning import teaching_repository
from tests.acceptance.notation_first_use.harness import (
    Conversation,
    NotationEnv,
    commit_turn,
    commit_unbound_turn,
    ingest,
    ingest_notation,
    live_notation_rows,
    new_conversation,
    notation_event,
    notation_rows,
    q1,
    turn_record,
)

EIGEN_KEY = "term:eigenvalue"
EIGEN = {
    "notation_kind": "term",
    "term_zh": "特征值",
    "term_en": "Eigenvalue",
    "meaning": "方阵在某个方向上的伸缩倍数",
    "norm_key": EIGEN_KEY,
}


def _bound_turn(env: NotationEnv, name: str = "线性代数", turn_id: str = "t-1") -> Conversation:
    conversation = new_conversation(env, name)
    commit_turn(env, conversation, turn_id)
    return conversation


def test_the_first_write_inserts_the_row_with_its_provenance(notation_env: NotationEnv) -> None:
    env = notation_env
    conversation = _bound_turn(env)
    result = ingest_notation(env, conversation, "t-1", **EIGEN)
    assert result.status == "ok", f"one valid notation event is an ok batch: {result}"

    rows = notation_rows(env, conversation.course_id)
    assert len(rows) == 1, f"exactly one row expected, got {len(rows)}"
    row = rows[0]
    assert row["kind"] == "term"
    assert row["norm_key"] == EIGEN_KEY
    assert row["term_zh"] == "特征值"
    assert row["term_en"] == "Eigenvalue"
    assert row["meaning"] == EIGEN["meaning"]
    assert row["source_book"] == "", "an unknown source book is recorded as empty"
    assert row["first_turn_id"] == "t-1"
    assert row["voided"] == 0
    assert isinstance(row["last_used_at"], float), f"last_used_at must be a number: {row['last_used_at']!r}"

    event = q1(env, "SELECT id, event_id FROM tm_events WHERE turn_id = 't-1' AND seq = 0")
    assert event is not None, "the notation event itself is a tm_events row"
    assert row["first_event_id"] in {event["event_id"], str(event["id"])}, (
        "first_event_id must name the first event (its event id or its row id): "
        f"{row['first_event_id']!r} vs {event!r}"
    )


def test_replaying_the_same_event_is_idempotent(notation_env: NotationEnv, monkeypatch) -> None:
    """L12: the same event twice leaves one identical row — a replay does not move ``last_used_at``."""
    env = notation_env
    conversation = _bound_turn(env)
    clock = SimpleNamespace(now=1_800_000_000.0)
    monkeypatch.setattr(teaching_repository, "time", SimpleNamespace(time=lambda: clock.now))
    event = notation_event(
        session_id=conversation.session_id,
        turn_id="t-1",
        course_id=conversation.course_id,
        seq=0,
        **EIGEN,
    )
    batch = [event]
    ingest(
        env,
        session_id=conversation.session_id,
        turn_id="t-1",
        course_id=conversation.course_id,
        events=batch,
    )
    before = notation_rows(env, conversation.course_id)
    clock.now += 1.0
    ingest(
        env,
        session_id=conversation.session_id,
        turn_id="t-1",
        course_id=conversation.course_id,
        events=batch,
    )
    after = notation_rows(env, conversation.course_id)
    assert len(after) == 1, f"a replay must not insert a second row: {len(after)}"
    assert after == before, "a replay must leave the row unchanged (same event, same result)"


def test_a_second_event_of_the_same_key_updates_last_used_at_only(
    notation_env: NotationEnv, monkeypatch
) -> None:
    """L12: a *new* event with a live key updates ``last_used_at`` only; provenance stays put."""
    env = notation_env
    conversation = _bound_turn(env)
    clock = SimpleNamespace(now=1_800_000_000.0)
    monkeypatch.setattr(teaching_repository, "time", SimpleNamespace(time=lambda: clock.now))
    ingest_notation(env, conversation, "t-1", **EIGEN)
    written = notation_rows(env, conversation.course_id)
    assert len(written) == 1, f"not implemented yet: the first event wrote no row ({len(written)} rows)"
    first = written[0]

    commit_turn(env, conversation, "t-2")
    clock.now += 1.0
    ingest_notation(
        env,
        conversation,
        "t-2",
        notation_kind="term",
        term_zh="特征值（再次使用）",
        term_en="Eigenvalue",
        meaning="第二次出现时的解释",
        norm_key=EIGEN_KEY,
    )

    rows = notation_rows(env, conversation.course_id)
    assert len(rows) == 1, f"the live key must stay single: {len(rows)} rows"
    row = rows[0]
    assert row["first_turn_id"] == "t-1", "the first introduction is never rewritten"
    assert row["first_event_id"] == first["first_event_id"]
    assert row["term_zh"] == "特征值", "only last_used_at may change"
    assert row["meaning"] == EIGEN["meaning"], "only last_used_at may change"
    assert row["last_used_at"] > first["last_used_at"], (
        f"a later use must move last_used_at (before {first['last_used_at']}, after {row['last_used_at']})"
    )


def test_a_turn_not_bound_to_a_course_writes_nothing_and_is_counted(notation_env: NotationEnv) -> None:
    env = notation_env
    commit_unbound_turn(env, "s-unbound", "t-free")
    result = ingest(
        env,
        session_id="s-unbound",
        turn_id="t-free",
        course_id="",
        events=[
            notation_event(
                session_id="s-unbound", turn_id="t-free", course_id="", seq=0, **EIGEN
            )
        ],
    )
    assert result.rejected_count == 1, f"the dropped item is counted: {result}"
    assert notation_rows(env, "") == [], "an unbound turn writes no notation row"
    assert q1(env, "SELECT COUNT(*) AS n FROM tm_notation")["n"] == 0
    assert turn_record(env, "t-free")["rejected_count"] == result.rejected_count


def test_an_invalid_event_writes_nothing_and_is_counted(notation_env: NotationEnv) -> None:
    env = notation_env
    conversation = _bound_turn(env)
    result = ingest_notation(
        env, conversation, "t-1", notation_kind="symbol", meaning="没有符号", norm_key="sym:x"
    )
    assert result.rejected_count >= 1
    assert live_notation_rows(env, conversation.course_id) == []
    assert turn_record(env, "t-1")["rejected_count"] == result.rejected_count


def test_regeneration_voids_the_row_and_the_key_can_be_introduced_again(notation_env: NotationEnv) -> None:
    """Voiding: the superseded turn's notation is voided, and a later turn inserts a fresh row."""
    env = notation_env
    conversation = _bound_turn(env)
    ingest_notation(env, conversation, "t-1", **EIGEN)
    assert len(live_notation_rows(env, conversation.course_id)) == 1

    # Regenerate: the new turn supersedes t-1 in the same transaction (CourseStore.commit_turn).
    commit_turn(env, conversation, "t-2", superseded_turn_id="t-1")
    assert turn_record(env, "t-1")["status"] == "superseded"

    voided = notation_rows(env, conversation.course_id)
    assert len(voided) == 1, f"the voided row stays as history: {voided}"
    assert voided[0]["voided"] == 1, "a row first introduced by a voided turn is voided"
    assert voided[0]["void_reason"] == "superseded"
    assert live_notation_rows(env, conversation.course_id) == []
    assert q1(env, "SELECT voided FROM tm_events WHERE turn_id = 't-1'")["voided"] == 1

    ingest_notation(env, conversation, "t-2", **EIGEN)
    rows = notation_rows(env, conversation.course_id)
    live = live_notation_rows(env, conversation.course_id)
    assert len(rows) == 2, f"the key is reintroduced as a new row: {len(rows)} rows"
    assert len(live) == 1, f"exactly one live row after the reintroduction: {live}"
    assert live[0]["first_turn_id"] == "t-2"
    assert live[0]["voided"] == 0
    assert live[0]["id"] != voided[0]["id"]


def test_the_same_key_in_another_course_is_a_separate_row(notation_env: NotationEnv) -> None:
    """The key is (course_id, kind, norm_key): two courses keep their own first introduction."""
    env = notation_env
    linear = _bound_turn(env, "线性代数", "t-a")
    signals = new_conversation(env, "信号与系统", discipline="math")
    commit_turn(env, signals, "t-b")
    ingest_notation(env, linear, "t-a", **EIGEN)
    ingest_notation(env, signals, "t-b", **EIGEN)

    assert len(live_notation_rows(env, linear.course_id)) == 1
    assert len(live_notation_rows(env, signals.course_id)) == 1
    assert q1(env, "SELECT COUNT(*) AS n FROM tm_notation WHERE voided = 0")["n"] == 2
