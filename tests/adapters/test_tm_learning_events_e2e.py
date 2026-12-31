"""The tutor-generated learning_event example replayed through the real capability and ingest path."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.acceptance.course_identity.harness import CourseEnv, build_env, rows
from tests.acceptance.learning_data.harness import bound_turn
from tests.contracts.helpers import example

pytestmark = pytest.mark.asyncio


@pytest.fixture
def course_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> CourseEnv:
    return build_env(monkeypatch, tmp_path)


@pytest.mark.parametrize("version", ["d44.v2", "d44.v1"])
async def test_tutor_example_stream_is_ingested_as_one_ok_event(
    course_env: CourseEnv, monkeypatch: pytest.MonkeyPatch, version: str
):
    """A v3 move event lands through the real stream with either supported move vocabulary."""
    from tests.acceptance.learning_data.harness import (
        content_line,
        done_line,
        run_tm_turn,
    )

    env = course_env
    bound = await bound_turn(env)
    sid, tid, cid = bound["session_id"], bound["turn_id"], bound["course_id"]
    wire = example("tm.stream_event.v11", "event.learning_event.json")
    event = wire["data"]
    event.update(session_id=sid, turn_id=tid, course_id=cid, move_vocab_version=version)

    outcome = await run_tm_turn(monkeypatch, env, tid, [content_line("讲解。"), wire, done_line(sid, tid)])
    assert outcome.error is None, outcome.error
    events = rows(env.db_path, "SELECT * FROM tm_events WHERE turn_id = ? AND producer = 'tm'", (tid,))
    assert len(events) == 1, events
    row = events[0]
    assert row["event_id"] == f"tm:{tid}:{event['seq']}"
    assert (row["event_type"], row["move"], row["phase"], row["move_vocab_version"]) == (
        "move_executed", event["move"], event["phase"], version
    )
    assert json.loads(row["payload_json"]) == event["payload"]
    record = rows(env.db_path, "SELECT * FROM tm_turn_records WHERE turn_id = ?", (tid,))[0]
    assert (record["ingest_status"], record["ingest_error"], record["rejected_count"]) == ("ok", "", 0), record
