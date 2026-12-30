"""Section 3: the ``notation`` field of the ``deeptutor.mastery_snapshot.v4`` snapshot.

Interfaces G8-G10. Rows are fixture state of ``tm_notation`` (the section 3 *input*); the snapshot is
produced by the real builder, and the field is validated by the real wire contract.

Rule L11 is locked here: the tie-break "first introduction time" is
``tm_turn_records.created_at`` of the turn ``first_turn_id`` points to (the tie-break fixture makes
``tm_events.created_at`` and insertion order disagree with it), and a null ``last_used_at`` sorts last.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from pydantic import ValidationError
import pytest

from tests.acceptance.notation_first_use.harness import (
    MAX_SNAPSHOT_ITEMS,
    NOTATION_ITEM_FIELDS,
    Conversation,
    NotationEnv,
    bind_existing,
    build_snapshot,
    commit_turn,
    gate_snapshot,
    insert_event_row,
    insert_notation_row,
    new_conversation,
    ready_snapshot_from_progress,
    require,
    seed_path,
    set_turn_created_at,
    snapshot_notation,
)


def _course(env: NotationEnv, name: str = "线性代数") -> Conversation:
    conversation = new_conversation(env, name)
    seed_path(env, conversation.path_id)
    return conversation


def _item(**overrides: object) -> dict:
    item = {
        "kind": "term",
        "norm_key": "term:eigenvalue",
        "symbol": "",
        "meaning": "",
        "term_zh": "特征值",
        "term_en": "Eigenvalue",
        "introduced_in_session": False,
        "last_used_at": 1.0,
    }
    item.update(overrides)
    return item


def test_the_field_carries_eight_fields_and_the_session_flag(notation_env: NotationEnv) -> None:
    """Two sessions of one course: only the row first introduced here is ``introduced_in_session``."""
    env = notation_env
    conversation = _course(env)
    commit_turn(env, conversation, "t-a1")
    other = bind_existing(env, "s-other", conversation)
    commit_turn(env, other, "t-b1")

    insert_notation_row(
        env,
        course_id=conversation.course_id,
        kind="symbol",
        symbol="A",
        meaning="矩阵 A",
        norm_key="sym:A",
        first_event_id="1",
        first_turn_id="t-a1",
        last_used_at=10.0,
    )
    insert_notation_row(
        env,
        course_id=conversation.course_id,
        kind="term",
        term_zh="特征值",
        term_en="Eigenvalue",
        norm_key="term:eigenvalue",
        first_event_id="2",
        first_turn_id="t-b1",
        last_used_at=20.0,
    )

    snapshot = build_snapshot(
        env,
        conversation.path_id,
        course_id=conversation.course_id,
        session_id=conversation.session_id,
    )
    assert snapshot["status"] == "ready", f"the seeded path must snapshot as ready: {snapshot}"
    items = snapshot_notation(snapshot)
    assert len(items) == 2, f"two live rows of this course expected: {items}"
    for item in items:
        assert set(item) == set(NOTATION_ITEM_FIELDS), (
            f"item fields must be exactly section 3's: {item}"
        )
        assert isinstance(item["introduced_in_session"], bool)
        assert isinstance(item["norm_key"], str)
        for key in ("symbol", "meaning", "term_zh", "term_en"):
            assert isinstance(item[key], str), f"{key} must be a string, even when empty"
        assert item["last_used_at"] is None or isinstance(item["last_used_at"], (int, float))

    by_key = {item["norm_key"]: item for item in items}
    assert by_key["sym:A"]["introduced_in_session"] is True, "this session introduced sym:A"
    assert by_key["term:eigenvalue"]["introduced_in_session"] is False, (
        "term:eigenvalue was first introduced in another session of the course"
    )
    assert [item["norm_key"] for item in items] == ["term:eigenvalue", "sym:A"], (
        "sorted by last_used_at descending"
    )


def test_rows_sort_by_last_used_then_by_first_introduction(notation_env: NotationEnv) -> None:
    """L11: the tie-break reads ``tm_turn_records.created_at`` of ``first_turn_id``'s turn.

    The fixture makes the other candidate sources disagree: the older turn's event has the *later*
    ``tm_events.created_at`` (99 vs 1), and the older turn's row is inserted *first*. Only the right
    source produces the expected order.
    """
    env = notation_env
    conversation = _course(env)
    for turn_id, created_at in (("t-old", 5.0), ("t-new", 6.0), ("t-stale", 7.0)):
        commit_turn(env, conversation, turn_id)
        set_turn_created_at(env, turn_id, created_at)
    insert_event_row(
        env,
        event_id="102",
        event_row_id=102,
        session_id=conversation.session_id,
        turn_id="t-old",
        course_id=conversation.course_id,
        seq=0,
        created_at=99.0,
    )
    insert_event_row(
        env,
        event_id="101",
        event_row_id=101,
        session_id=conversation.session_id,
        turn_id="t-new",
        course_id=conversation.course_id,
        seq=0,
        created_at=1.0,
    )

    insert_notation_row(
        env,
        course_id=conversation.course_id,
        norm_key="term:old",
        term_zh="旧术语",
        first_event_id="102",
        first_turn_id="t-old",
        last_used_at=20.0,
    )
    insert_notation_row(
        env,
        course_id=conversation.course_id,
        norm_key="term:new",
        term_zh="新术语",
        first_event_id="101",
        first_turn_id="t-new",
        last_used_at=20.0,
    )
    insert_notation_row(
        env,
        course_id=conversation.course_id,
        norm_key="term:stale",
        term_zh="久未使用",
        first_turn_id="t-stale",
        last_used_at=10.0,
    )

    snapshot = build_snapshot(
        env,
        conversation.path_id,
        course_id=conversation.course_id,
        session_id=conversation.session_id,
    )
    assert [item["norm_key"] for item in snapshot_notation(snapshot)] == [
        "term:new",
        "term:old",
        "term:stale",
    ], "L11: equal last_used_at must break the tie by the first turn's tm_turn_records.created_at"


def test_null_last_used_at_sorts_last(notation_env: NotationEnv) -> None:
    """L11: rows with a null ``last_used_at`` come after every row that has one."""
    env = notation_env
    conversation = _course(env)
    for index in range(4):
        commit_turn(env, conversation, f"t-n{index}")
    insert_notation_row(
        env,
        course_id=conversation.course_id,
        norm_key="term:null-c",
        term_zh="无时间丙",
        first_turn_id="t-n0",
        last_used_at=None,
    )
    insert_notation_row(
        env,
        course_id=conversation.course_id,
        norm_key="term:used-b",
        term_zh="用过乙",
        first_turn_id="t-n1",
        last_used_at=20.0,
    )
    insert_notation_row(
        env,
        course_id=conversation.course_id,
        norm_key="term:null-d",
        term_zh="无时间丁",
        first_turn_id="t-n2",
        last_used_at=None,
    )
    insert_notation_row(
        env,
        course_id=conversation.course_id,
        norm_key="term:used-a",
        term_zh="用过甲",
        first_turn_id="t-n3",
        last_used_at=30.0,
    )

    snapshot = build_snapshot(
        env,
        conversation.path_id,
        course_id=conversation.course_id,
        session_id=conversation.session_id,
    )
    keys = [item["norm_key"] for item in snapshot_notation(snapshot)]
    assert len(keys) == 4, f"all four live rows must be sent: {keys}"
    assert keys[:2] == ["term:used-a", "term:used-b"], (
        f"rows with a last_used_at come first, descending: {keys}"
    )
    assert set(keys[2:]) == {"term:null-c", "term:null-d"}, (
        f"L11: null last_used_at sorts last (the null-null order is not specified): {keys}"
    )


def test_the_field_is_capped_at_sixty_items(notation_env: NotationEnv) -> None:
    env = notation_env
    conversation = _course(env)
    commit_turn(env, conversation, "t-1")
    for index in range(MAX_SNAPSHOT_ITEMS + 1):
        insert_notation_row(
            env,
            course_id=conversation.course_id,
            norm_key=f"term:item-{index:02d}",
            term_zh=f"术语 {index}",
            first_turn_id="t-1",
            last_used_at=float(index + 1),
        )

    snapshot = build_snapshot(
        env,
        conversation.path_id,
        course_id=conversation.course_id,
        session_id=conversation.session_id,
    )
    items = snapshot_notation(snapshot)
    assert len(items) == MAX_SNAPSHOT_ITEMS, f"at most 60 items, got {len(items)}"
    keys = {item["norm_key"] for item in items}
    assert "term:item-00" not in keys, "the least recently used row is the one dropped"
    assert "term:item-60" in keys


def test_rows_of_another_course_are_not_sent(notation_env: NotationEnv) -> None:
    env = notation_env
    linear = _course(env, "线性代数")
    commit_turn(env, linear, "t-a")
    signals = _course(env, "信号与系统")
    commit_turn(env, signals, "t-b")
    insert_notation_row(
        env,
        course_id=linear.course_id,
        norm_key="term:eigenvalue",
        term_zh="特征值",
        first_turn_id="t-a",
        last_used_at=1.0,
    )
    insert_notation_row(
        env,
        course_id=signals.course_id,
        norm_key="term:convolution",
        term_zh="卷积",
        first_turn_id="t-b",
        last_used_at=2.0,
    )

    snapshot = build_snapshot(
        env, linear.path_id, course_id=linear.course_id, session_id=linear.session_id
    )
    assert [item["norm_key"] for item in snapshot_notation(snapshot)] == ["term:eigenvalue"]


def test_voided_rows_are_not_sent(notation_env: NotationEnv) -> None:
    env = notation_env
    conversation = _course(env)
    commit_turn(env, conversation, "t-1")
    insert_notation_row(
        env,
        course_id=conversation.course_id,
        norm_key="term:live",
        term_zh="仍在用",
        first_turn_id="t-1",
        last_used_at=2.0,
    )
    insert_notation_row(
        env,
        course_id=conversation.course_id,
        norm_key="term:voided",
        term_zh="已作废",
        first_turn_id="t-1",
        last_used_at=3.0,
        voided=1,
        void_reason="superseded",
    )

    snapshot = build_snapshot(
        env,
        conversation.path_id,
        course_id=conversation.course_id,
        session_id=conversation.session_id,
    )
    assert [item["norm_key"] for item in snapshot_notation(snapshot)] == ["term:live"]


def test_a_turn_without_a_course_omits_the_field(notation_env: NotationEnv) -> None:
    """Section 3 scope: if the turn is not bound to a course, the field is omitted (or ``[]``)."""
    env = notation_env
    conversation = _course(env)
    commit_turn(env, conversation, "t-1")
    insert_notation_row(
        env,
        course_id=conversation.course_id,
        norm_key="term:eigenvalue",
        term_zh="特征值",
        first_turn_id="t-1",
        last_used_at=1.0,
    )

    snapshot = build_snapshot(env, conversation.path_id)
    assert snapshot.get("notation") in (None, []), (
        f"an unbound snapshot must carry no notation items: {snapshot.get('notation')!r}"
    )
    assert snapshot_notation(snapshot) == []


def test_a_course_without_notation_sends_an_empty_field(notation_env: NotationEnv) -> None:
    """Section 3: with no data the field is omitted or ``[]`` — never a fabricated item."""
    env = notation_env
    conversation = _course(env)
    commit_turn(env, conversation, "t-1")
    snapshot = build_snapshot(
        env,
        conversation.path_id,
        course_id=conversation.course_id,
        session_id=conversation.session_id,
    )
    assert snapshot["status"] == "ready"
    assert snapshot.get("notation") in (None, []), (
        f"no rows: the field must be absent or empty, got {snapshot.get('notation')!r}"
    )


def test_the_wire_contract_accepts_the_field_and_bounds_it(notation_env: NotationEnv) -> None:
    """The contract side of section 3, independent of the builder's scope keywords."""
    env = notation_env
    conversation = _course(env)
    snapshot = ready_snapshot_from_progress(env, conversation.path_id)
    assert snapshot["status"] == "ready"
    contract = require("deeptutor.adapters.tm_service.learning_draft_contract", "MasterySnapshotV4")
    assert "notation" in contract.model_fields, (
        "not implemented yet: MasterySnapshotV4 must declare the optional ``notation`` field (section 3)"
    )

    snapshot["notation"] = [
        _item(norm_key=f"term:item-{index:02d}") for index in range(MAX_SNAPSHOT_ITEMS)
    ]
    contract.model_validate(snapshot)  # 60 items validate

    snapshot["notation"] = [
        _item(norm_key=f"term:item-{index:02d}") for index in range(MAX_SNAPSHOT_ITEMS + 1)
    ]
    with pytest.raises(ValidationError, match="notation") as raised:
        contract.model_validate(snapshot)
    assert "notation" in str(raised.value), f"the contract must reject 61 items: {raised.value}"


def test_the_capability_passes_the_course_and_the_session(
    notation_env: NotationEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Section 3 scope reaches the builder through the tm_mastery capability (interface G10)."""
    env = notation_env
    conversation = _course(env)
    handled, payload, recorded = gate_snapshot(
        monkeypatch,
        session_id=conversation.session_id,
        course_id=conversation.course_id,
        path_id=conversation.path_id,
    )
    assert handled is False
    assert recorded == [
        {
            "path_id": conversation.path_id,
            "course_id": conversation.course_id,
            "session_id": conversation.session_id,
        }
    ], f"the builder must receive the bound course and the current session: {recorded}"
    assert payload["metadata"]["deeptutor"]["mastery_snapshot"]["status"] == "ready"


def test_an_unbound_turn_builds_no_snapshot(
    notation_env: NotationEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = notation_env
    conversation = _course(env)
    handled, payload, recorded = gate_snapshot(
        monkeypatch,
        session_id=conversation.session_id,
        course_id=conversation.course_id,
        path_id=conversation.path_id,
        status="pending",
    )
    assert handled is False
    assert recorded == [], "an unbound turn must not build a scoped snapshot"
    assert "mastery_snapshot" not in payload["metadata"]["deeptutor"]
