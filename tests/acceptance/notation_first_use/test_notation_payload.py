"""Section 2, consumer side: DeepTutor parses the ``notation_introduced`` payload.

The tutor emits the event; DT reads it. These gates therefore freeze what DT accepts, keeps and drops
(interfaces G3, G4), including rules L4 and L9:

  * a payload that satisfies section 2 is stored verbatim and written to ``tm_notation``;
  * a payload that violates a required field, or the 200/210 character caps, writes no live row and is
    counted as dropped;
  * DT recomputes ``norm_key`` from the fields with the section 1 normaliser; a wire value that
    disagrees with the recomputed one is invalid: dropped and counted (L9);
  * the notation fields on any other event type are stripped from ``payload_json`` and never create a
    ``tm_notation`` row (L4). Whether the ``tm_events`` row survives a failed event follows the
    existing drop logic and is not asserted (L10).
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json

from tests.acceptance.notation_first_use.harness import (
    MAX_NORM_KEY_CHARS,
    MAX_SYMBOL_CHARS,
    NOTATION_PAYLOAD_FIELDS,
    Conversation,
    NotationEnv,
    commit_turn,
    ingest,
    ingest_notation,
    live_notation_rows,
    new_conversation,
    notation_event,
    q,
    q1,
    turn_record,
)


def _turn(env: NotationEnv, name: str = "线性代数") -> tuple[Conversation, str]:
    conversation = new_conversation(env, name)
    turn_id = f"t-{conversation.course_id[-4:]}"
    commit_turn(env, conversation, turn_id)
    return conversation, turn_id


def _stored_payload(env: NotationEnv, turn_id: str, seq: int = 0) -> dict:
    row = q1(env, "SELECT payload_json FROM tm_events WHERE turn_id = ? AND seq = ?", (turn_id, seq))
    assert row is not None, f"no tm_events row for turn {turn_id} seq {seq}"
    return json.loads(row["payload_json"])


def test_a_symbol_payload_is_stored_verbatim(notation_env: NotationEnv) -> None:
    """Kind, symbol, meaning and norm_key survive field by field (no trimming, no rewriting)."""
    env = notation_env
    conversation, turn_id = _turn(env)
    payload = {
        "notation_kind": "symbol",
        "symbol": "A^{\\mathrm H}",
        "meaning": "矩阵 A 的共轭转置",
        "norm_key": "sym:A^{\\mathrmH}",
    }
    result = ingest_notation(env, conversation, turn_id, **payload)
    assert result.rejected_count == 0, f"a valid payload must not be dropped: {result}"
    assert _stored_payload(env, turn_id) == payload, "the payload must be kept as received"


def test_a_term_payload_keeps_both_languages(notation_env: NotationEnv) -> None:
    env = notation_env
    conversation, turn_id = _turn(env)
    payload = {
        "notation_kind": "term",
        "term_zh": "特征值",
        "term_en": "Eigenvalue",
        "meaning": "方阵在某个方向上的伸缩倍数",
        "norm_key": "term:eigenvalue",
    }
    result = ingest_notation(env, conversation, turn_id, **payload)
    assert result.rejected_count == 0, f"a valid payload must not be dropped: {result}"
    assert _stored_payload(env, turn_id) == payload


def test_a_chinese_norm_key_and_a_latex_symbol_pass_validation(notation_env: NotationEnv) -> None:
    """``norm_key`` is free text, not a code: ``term:特征值`` and ``sym:A^{\\mathrmH}`` must pass."""
    env = notation_env
    conversation, turn_id = _turn(env)
    events = [
        notation_event(
            session_id=conversation.session_id,
            turn_id=turn_id,
            course_id=conversation.course_id,
            seq=0,
            notation_kind="symbol",
            symbol="A^{\\mathrm H}",
            meaning="矩阵 A 的共轭转置",
            norm_key="sym:A^{\\mathrmH}",
        ),
        notation_event(
            session_id=conversation.session_id,
            turn_id=turn_id,
            course_id=conversation.course_id,
            seq=1,
            notation_kind="term",
            term_zh="特征值",
            norm_key="term:特征值",
        ),
    ]
    result = ingest(
        env,
        session_id=conversation.session_id,
        turn_id=turn_id,
        course_id=conversation.course_id,
        events=events,
    )
    assert result.rejected_count == 0, f"both payloads are within section 2: {result}"
    assert _stored_payload(env, turn_id, 0)["norm_key"] == "sym:A^{\\mathrmH}"
    assert _stored_payload(env, turn_id, 1)["norm_key"] == "term:特征值"


def test_a_symbol_at_the_character_cap_is_accepted(notation_env: NotationEnv) -> None:
    env = notation_env
    conversation, turn_id = _turn(env)
    symbol = "x" * MAX_SYMBOL_CHARS
    result = ingest_notation(
        env,
        conversation,
        turn_id,
        notation_kind="symbol",
        symbol=symbol,
        norm_key=f"sym:{symbol}",
    )
    assert result.rejected_count == 0, f"exactly 200 characters is allowed: {result}"
    assert _stored_payload(env, turn_id)["symbol"] == symbol


def test_a_symbol_over_the_cap_is_dropped(notation_env: NotationEnv) -> None:
    """201 characters fails section 2: no live row, and the item is counted as dropped."""
    env = notation_env
    conversation, turn_id = _turn(env)
    symbol = "x" * (MAX_SYMBOL_CHARS + 1)
    result = ingest_notation(
        env,
        conversation,
        turn_id,
        notation_kind="symbol",
        symbol=symbol,
        norm_key=f"sym:{symbol}",
    )
    assert result.rejected_count >= 1, f"the over-long item must be counted as dropped: {result}"
    assert live_notation_rows(env, conversation.course_id) == [], "no row may be written"
    assert turn_record(env, turn_id)["rejected_count"] >= 1


def test_a_norm_key_over_the_cap_is_dropped(notation_env: NotationEnv) -> None:
    env = notation_env
    conversation, turn_id = _turn(env)
    result = ingest_notation(
        env,
        conversation,
        turn_id,
        notation_kind="term",
        term_zh="特征值",
        norm_key="term:" + "x" * MAX_NORM_KEY_CHARS,  # 5 + 210 > 210
    )
    assert result.rejected_count >= 1, f"a norm_key over 210 characters must be dropped: {result}"
    assert live_notation_rows(env, conversation.course_id) == []


def test_symbol_kind_without_a_symbol_is_dropped(notation_env: NotationEnv) -> None:
    env = notation_env
    conversation, turn_id = _turn(env)
    result = ingest_notation(
        env, conversation, turn_id, notation_kind="symbol", meaning="没有符号", norm_key="sym:x"
    )
    assert result.rejected_count >= 1, f"``notation_kind=symbol`` requires a symbol: {result}"
    assert live_notation_rows(env, conversation.course_id) == []


def test_term_kind_without_any_term_is_dropped(notation_env: NotationEnv) -> None:
    env = notation_env
    conversation, turn_id = _turn(env)
    result = ingest_notation(
        env, conversation, turn_id, notation_kind="term", meaning="没有术语", norm_key="term:x"
    )
    assert result.rejected_count >= 1, f"``notation_kind=term`` requires term_zh or term_en: {result}"
    assert live_notation_rows(env, conversation.course_id) == []


def test_an_unknown_notation_kind_is_dropped(notation_env: NotationEnv) -> None:
    env = notation_env
    conversation, turn_id = _turn(env)
    result = ingest_notation(
        env,
        conversation,
        turn_id,
        notation_kind="concept",
        symbol="x",
        term_zh="特征值",
        norm_key="sym:x",
    )
    assert result.rejected_count >= 1, f"only symbol and term are legal kinds: {result}"
    assert live_notation_rows(env, conversation.course_id) == []


def test_notation_fields_on_another_event_type_are_stripped(notation_env: NotationEnv) -> None:
    """L4: on any other event type DT strips the notation fields from ``payload_json`` and writes no row."""
    env = notation_env
    conversation, turn_id = _turn(env)
    event = notation_event(
        session_id=conversation.session_id,
        turn_id=turn_id,
        course_id=conversation.course_id,
        event_type="move_executed",
        notation_kind="term",
        symbol="A",
        meaning="不该出现在这里的释义",
        term_zh="特征值",
        term_en="Eigenvalue",
        norm_key="term:eigenvalue",
        source="jev",
    )
    event["move"] = "explain_concept"
    event["move_vocab_version"] = "d44.v1"
    result = ingest(
        env,
        session_id=conversation.session_id,
        turn_id=turn_id,
        course_id=conversation.course_id,
        events=[event],
    )
    assert result.error == "", f"the event itself is a legal move_executed: {result}"
    stored = _stored_payload(env, turn_id)
    leaked = [field for field in NOTATION_PAYLOAD_FIELDS if field in stored]
    assert leaked == [], f"L4: the notation fields must be stripped from payload_json, found {leaked}"
    assert stored.get("source") == "jev", "the event's own payload fields must survive the strip"
    assert live_notation_rows(env, conversation.course_id) == [], (
        "notation fields on another event type must not create a notation row"
    )
    assert q(env, "SELECT 1 FROM tm_notation") == []


def test_a_norm_key_that_disagrees_with_the_fields_is_dropped(notation_env: NotationEnv) -> None:
    """L9: DT recomputes norm_key from the fields; a mismatching wire value is invalid and counted."""
    env = notation_env
    conversation, turn_id = _turn(env)
    result = ingest_notation(
        env,
        conversation,
        turn_id,
        notation_kind="term",
        term_zh="特征值",
        term_en="Eigenvalue",
        norm_key="term:not-the-recomputed-key",
    )
    assert result.rejected_count >= 1, (
        f"L9: the wire norm_key differs from term:eigenvalue, so the event must be counted as dropped: {result}"
    )
    assert live_notation_rows(env, conversation.course_id) == [], "an invalid event writes no row"
    assert turn_record(env, turn_id)["rejected_count"] >= 1


def test_a_norm_key_that_matches_the_fields_is_written(notation_env: NotationEnv) -> None:
    """L9: a wire norm_key equal to the recomputed one passes and writes the row."""
    env = notation_env
    conversation, turn_id = _turn(env)
    result = ingest_notation(
        env,
        conversation,
        turn_id,
        notation_kind="term",
        term_zh="特征值",
        term_en="Eigenvalue",
        norm_key="term:eigenvalue",
    )
    assert result.rejected_count == 0, f"the wire key matches the recomputed one: {result}"
    rows = live_notation_rows(env, conversation.course_id)
    assert len(rows) == 1, f"not implemented yet: the matching event wrote no row ({len(rows)} rows)"
    assert rows[0]["kind"] == "term"
    assert rows[0]["norm_key"] == "term:eigenvalue"
