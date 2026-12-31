"""Ingest of the tutor's move validation: validator columns, vocabulary rejection, schema-file fallback, replay.

Offline checks (no model calls) of what ingest stores and rejects for tutor move events. The move vocabulary is
read from the published ``tm.learning_event.v6`` schema (``x-move-vocab``); DeepTutor never keeps a copy of the list.

Interface assumptions:
  V1  ``deeptutor.learning.move_vocab.MoveVocabulary`` owns the published-schema lookup. ``SCHEMA_PATH`` is the path it
      reads; tests use an isolated subclass when exercising alternate schema paths.
  V2  A rejected event or a dropped field bumps ``tm_turn_records.rejected_count`` and so makes the turn ``partial``.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from tests.acceptance.course_identity.harness import CourseEnv
from tests.acceptance.learning_data.harness import (
    bound_turn,
    content_line,
    done_line,
    learning_line,
    published_learning_line,
    q,
    run_tm_turn,
    status_line,
)

pytestmark = pytest.mark.asyncio

# Deliberately the previous version: these tests also lock compatibility with it now that d44.v2 is current.
VOCAB = "d44.v1"


def _isolated_move_vocabulary(monkeypatch: pytest.MonkeyPatch):
    from deeptutor.learning import learning_ingest
    from deeptutor.learning.move_vocab import MoveVocabulary

    class IsolatedMoveVocabulary(MoveVocabulary):
        _loaded = False
        _vocab = None

    monkeypatch.setattr(learning_ingest, "MoveVocabulary", IsolatedMoveVocabulary)
    return IsolatedMoveVocabulary


def _script(sid: str, tid: str, *lines: dict) -> list[dict]:
    return [status_line(), content_line("好的，我们来看特征值。"), *lines, done_line(sid, tid)]


def _events(env: CourseEnv, tid: str) -> list[dict]:
    return q(env, "SELECT * FROM tm_events WHERE turn_id = ? ORDER BY seq", (tid,))


def _record(env: CourseEnv, tid: str) -> dict:
    row = env.turn_record(tid)
    assert row is not None, "turn record missing"
    return row


async def _ingest(env: CourseEnv, monkeypatch: pytest.MonkeyPatch, build) -> tuple[str, list[dict]]:
    bound = await bound_turn(env)
    sid, tid, cid = bound["session_id"], bound["turn_id"], bound["course_id"]
    await run_tm_turn(monkeypatch, env, tid, _script(sid, tid, *build(sid, tid, cid)))
    return tid, _events(env, tid)


# ---- Validator columns --------------------------------------------------------------------------------


async def test_validator_result_row_fills_the_two_validator_columns(course_env: CourseEnv, monkeypatch):
    def build(sid, tid, cid):
        return [
            learning_line(
                sid, tid, cid, 0, "validator_result", move="", move_vocab_version=VOCAB,
                payload={"validator": "d45.v1", "outcome": "template_fallback", "passed": False,
                         "failure_codes": ["v1_not_in_candidates", "v3_demo_cap"]},
            ),
            learning_line(
                sid, tid, cid, 1, "validator_result", move="", move_vocab_version=VOCAB,
                payload={"validator": "d45.v1", "outcome": "pass", "passed": True, "failure_codes": []},
            ),
            learning_line(sid, tid, cid, 2, "move_executed", move_vocab_version=VOCAB),
        ]

    tid, rows = await _ingest(course_env, monkeypatch, build)
    fallback, passed, executed = rows
    assert json.loads(fallback["validator_failures_json"]) == ["v1_not_in_candidates", "v3_demo_cap"]
    assert fallback["template_fallback"] == 1
    assert json.loads(passed["validator_failures_json"]) == []
    assert passed["template_fallback"] == 0
    assert executed["validator_failures_json"] is None and executed["template_fallback"] is None
    assert _record(course_env, tid)["ingest_status"] == "ok"


# ---- Vocabulary rejection -----------------------------------------------------------------------------


async def test_move_outside_the_published_vocabulary_is_rejected_and_turn_is_partial(course_env: CourseEnv, monkeypatch):
    def build(sid, tid, cid):
        return [
            learning_line(sid, tid, cid, 0, "move_executed", move="explain_concept", move_vocab_version=VOCAB),
            learning_line(sid, tid, cid, 1, "move_executed", move="ask_prediction", move_vocab_version=VOCAB),
        ]

    tid, rows = await _ingest(course_env, monkeypatch, build)
    assert [r["seq"] for r in rows] == [0]
    record = _record(course_env, tid)
    assert (record["ingest_status"], record["rejected_count"]) == ("partial", 1)


async def test_legal_moves_of_the_published_vocabulary_are_ok(course_env: CourseEnv, monkeypatch):
    def build(sid, tid, cid):
        return [
            learning_line(sid, tid, cid, 0, "move_executed", move="explain_concept", move_vocab_version=VOCAB),
            learning_line(sid, tid, cid, 1, "move_executed", move="think_aloud_demo", move_vocab_version=VOCAB),
        ]

    tid, rows = await _ingest(course_env, monkeypatch, build)
    assert [r["seq"] for r in rows] == [0, 1]
    record = _record(course_env, tid)
    assert (record["ingest_status"], record["rejected_count"]) == ("ok", 0)


async def test_production_moves_are_stored_with_the_performance_phase(course_env: CourseEnv, monkeypatch):
    """``complete_step`` and ``near_transfer`` are d44.v2 production moves; their phase is performance."""

    def build(sid, tid, cid):
        return [
            learning_line(
                sid, tid, cid, 0, "move_executed", move="complete_step", move_vocab_version="d44.v2"
            ),
            learning_line(
                sid, tid, cid, 1, "move_executed", move="near_transfer", move_vocab_version="d44.v2"
            ),
        ]

    tid, rows = await _ingest(course_env, monkeypatch, build)
    assert [(r["move"], r["phase"], r["move_vocab_version"]) for r in rows] == [
        ("complete_step", "performance", "d44.v2"),
        ("near_transfer", "performance", "d44.v2"),
    ]
    record = _record(course_env, tid)
    assert (record["ingest_status"], record["rejected_count"]) == ("ok", 0)


async def test_v1_move_event_still_ingests_unchanged(course_env: CourseEnv, monkeypatch):
    """A d44.v1 move_executed event keeps ingesting after the vocabulary bump."""

    def build(sid, tid, cid):
        return [
            learning_line(sid, tid, cid, 0, "move_executed", move="think_aloud_demo", move_vocab_version=VOCAB)
        ]

    tid, rows = await _ingest(course_env, monkeypatch, build)
    assert [(r["move"], r["phase"], r["move_vocab_version"]) for r in rows] == [
        ("think_aloud_demo", "performance", VOCAB)
    ]
    record = _record(course_env, tid)
    assert (record["ingest_status"], record["rejected_count"]) == ("ok", 0)


async def test_unknown_vocabulary_version_is_rejected(course_env: CourseEnv, monkeypatch):
    def build(sid, tid, cid):
        return [
            learning_line(sid, tid, cid, 0, "move_executed", move="explain_concept", move_vocab_version="d99.v9"),
            learning_line(sid, tid, cid, 1, "move_executed", move="explain_concept", move_vocab_version=VOCAB),
        ]

    tid, rows = await _ingest(course_env, monkeypatch, build)
    assert [r["seq"] for r in rows] == [1]
    assert _record(course_env, tid)["ingest_status"] == "partial"


# ---- Subtype -------------------------------------------------------------------------------------------


async def test_subtype_of_another_move_is_dropped_and_the_event_is_kept(course_env: CourseEnv, monkeypatch):
    def build(sid, tid, cid):
        return [
            learning_line(sid, tid, cid, 0, "move_executed", move="explain_concept",
                          move_subtype="mechanism", move_vocab_version=VOCAB),
            learning_line(sid, tid, cid, 1, "move_executed", move="explain_concept",
                          move_subtype="steps", move_vocab_version=VOCAB),
            learning_line(sid, tid, cid, 2, "move_executed", move="give_hint",
                          move_subtype="mechanism", move_vocab_version=VOCAB),
        ]

    tid, rows = await _ingest(course_env, monkeypatch, build)
    assert [(r["seq"], r["move_subtype"]) for r in rows] == [(0, "mechanism"), (1, ""), (2, "")]
    assert _record(course_env, tid)["rejected_count"] == 2


# ---- Schema file missing -------------------------------------------------------------------------------


async def test_missing_schema_file_accepts_events_and_logs_one_error(course_env: CourseEnv, monkeypatch, tmp_path, caplog):
    vocabulary = _isolated_move_vocabulary(monkeypatch)
    monkeypatch.setattr(
        vocabulary, "SCHEMA_PATH", tmp_path / "absent" / "tm.learning_event.v6.json"
    )
    env = course_env

    def build(sid, tid, cid):
        return [
            learning_line(sid, tid, cid, 0, "move_executed", move="not_in_any_vocab", move_vocab_version="d99.v9"),
            learning_line(sid, tid, cid, 1, "move_executed", move="explain_concept", move_vocab_version=VOCAB),
        ]

    with caplog.at_level(logging.ERROR):
        tid, rows = await _ingest(env, monkeypatch, build)
        second = await bound_turn(env, course="高等数学")  # a second turn must not log the problem again
        await run_tm_turn(
            monkeypatch, env, second["turn_id"],
            _script(second["session_id"], second["turn_id"], *build(second["session_id"], second["turn_id"], second["course_id"])),
        )
    assert [r["seq"] for r in rows] == [0, 1], "without the schema file nothing is rejected on vocabulary"
    assert _record(env, tid)["ingest_status"] == "ok"
    other = second["turn_id"]
    assert [r["seq"] for r in _events(env, other)] == [0, 1]
    assert _record(env, other)["ingest_status"] == "ok"
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR and "move_vocab" in r.getMessage()]
    assert len(errors) == 1, [r.getMessage() for r in errors]


# ---- Stub replay of a turn ----------------------------------------------------------------------------


async def test_replayed_turn_yields_validator_then_move_rows(course_env: CourseEnv, monkeypatch):
    env = course_env
    bound = await bound_turn(env)
    sid, tid, cid = bound["session_id"], bound["turn_id"], bound["course_id"]
    lines = [
        published_learning_line(sid, tid, cid, 0, "event.validator_result.json"),
        published_learning_line(sid, tid, cid, 1, "event.move_executed.json"),
    ]
    outcome = await run_tm_turn(monkeypatch, env, tid, _script(sid, tid, *lines))
    assert outcome.error is None, outcome.error
    rows = _events(env, tid)
    assert [(r["event_id"], r["event_type"]) for r in rows] == [
        (f"tm:{tid}:0", "validator_result"),
        (f"tm:{tid}:1", "move_executed"),
    ]
    record = _record(env, tid)
    assert (record["ingest_status"], record["rejected_count"]) == ("ok", 0)


# ---- payload whitelist ------------------------------------------------------------------------------------


async def test_candidate_moves_and_signal_source_are_whitelisted_payload_keys(course_env: CourseEnv, monkeypatch):
    payload = {
        "validator": "d45.v1", "outcome": "pass", "passed": True, "failure_codes": [],
        "candidate_moves": ["explain_concept", "give_hint"], "signal_source": "jev",
    }

    def build(sid, tid, cid):
        return [learning_line(sid, tid, cid, 0, "validator_result", move="", move_vocab_version=VOCAB, payload=payload)]

    tid, rows = await _ingest(course_env, monkeypatch, build)
    kept = json.loads(rows[0]["payload_json"])
    assert kept["candidate_moves"] == ["explain_concept", "give_hint"] and kept["signal_source"] == "jev"
    record = _record(course_env, tid)
    assert (record["ingest_status"], record["rejected_count"]) == ("ok", 0)


async def test_dropped_failure_codes_leave_the_column_null(course_env: CourseEnv, monkeypatch):
    def build(sid, tid, cid):
        return [
            learning_line(
                sid, tid, cid, 0, "validator_result", move="", move_vocab_version=VOCAB,
                payload={"validator": "d45.v1", "outcome": "pass", "passed": True, "failure_codes": "v1_not_in_candidates"},
            )
        ]

    tid, rows = await _ingest(course_env, monkeypatch, build)
    assert rows[0]["validator_failures_json"] is None, "a dropped list must not look like a pass ([])"
    assert _record(course_env, tid)["ingest_status"] == "partial"


# ---- malformed schema ------------------------------------------------------------------------------

_BAD_VOCABS = {
    "subtype_value_is_an_int": {"moves": {"explain_concept": "performance"}, "move_subtypes": {"explain_concept": 5}},
    "subtype_value_is_a_string": {
        "moves": {"explain_concept": "performance"},
        "move_subtypes": {"explain_concept": "mechanism"},
    },
    "subtype_item_is_not_a_string": {
        "moves": {"explain_concept": "performance"},
        "move_subtypes": {"explain_concept": ["mechanism", 3]},
    },
    "subtypes_is_a_list": {"moves": {"explain_concept": "performance"}, "move_subtypes": ["mechanism"]},
    "moves_is_a_list": {"moves": ["explain_concept"], "move_subtypes": {}},
    "version_entry_is_a_string": "oops",
}


@pytest.mark.parametrize("shape", sorted(_BAD_VOCABS))
async def test_malformed_vocabulary_degrades_to_no_check_and_logs_once(shape, monkeypatch, tmp_path, caplog):
    vocabulary = _isolated_move_vocabulary(monkeypatch)
    schema = {"$defs": {"LearningEvent": {"x-move-vocab": {VOCAB: _BAD_VOCABS[shape]}}}}
    path = tmp_path / "tm.learning_event.v6.json"
    path.write_text(json.dumps(schema), encoding="utf-8")
    monkeypatch.setattr(vocabulary, "SCHEMA_PATH", path)
    with caplog.at_level(logging.ERROR):
        assert vocabulary.move_is_legal("d99.v9", "anything") is True
        assert vocabulary.subtype_is_legal(VOCAB, "explain_concept", "steps") is True
        assert vocabulary.self_check() is False
    assert len([r for r in caplog.records if r.levelno >= logging.ERROR]) == 1
