"""Course identity at the real buffer-to-ingest boundary."""

import pytest

from deeptutor.adapters.tm_service.capability import build_turn_request
from deeptutor.adapters.tm_service.snapshot import MasterySnapshotBuilder
from deeptutor.learning.learning_ingest import LearningIngestBuffer
from deeptutor.learning.turn_operations import AcademicTurnService
from tests.acceptance.learning_data.harness import (
    bound_turn,
    content_line,
    done_line,
    learning_line,
    q,
    run_tm_turn,
)

pytestmark = pytest.mark.asyncio


async def test_bound_off_course_without_snapshot_keeps_real_course_id(course_env):
    env = course_env
    bound = await bound_turn(env)
    sid, tid, cid = bound["session_id"], bound["turn_id"], bound["course_id"]
    context = env.turns.contexts[tid]
    payload = build_turn_request(context, [])
    assert "mastery_snapshot" not in payload["metadata"]["deeptutor"]
    assert payload["metadata"]["deeptutor"]["course_id"] == cid
    buffer = LearningIngestBuffer.for_request(payload, context.metadata, "编的课外问题")
    buffer.accept(
        learning_line(
            sid,
            tid,
            cid,
            0,
            "turn_focus",
            kp_id=None,
            payload={"points": [], "navigation": "none"},
        )["data"]
    )
    await buffer.flush("done")
    records = q(env, "SELECT * FROM tm_events WHERE turn_id=?", (tid,))
    assert [(r["course_id"], r["path_id"], r["kp_id"]) for r in records] == [
        (cid, bound["path_id"], None)
    ]
    turn = q(env, "SELECT * FROM tm_turn_records WHERE turn_id=?", (tid,))[0]
    assert (turn["ingest_status"], turn["rejected_count"]) == ("ok", 0)


@pytest.mark.parametrize("course_state", ["pending", "lookup_failed"])
async def test_unbound_null_focus_uses_no_old_path_through_real_capability(
    course_env, monkeypatch, course_state
):
    env = course_env
    bound = await bound_turn(env)
    old_path = bound["path_id"]
    env.jev.probs = {}
    if course_state == "lookup_failed":

        async def unavailable(_self, _request):
            raise RuntimeError("synthetic course lookup failure")

        with monkeypatch.context() as patch:
            patch.setattr(AcademicTurnService, "course_context", unavailable)
            first = await env.turns.send(bound["session_id"], "编的另一个问题")
    else:
        first = await env.turns.send(None, "编的另一个问题")
    context = env.turns.contexts[first.turn_id]
    assert not context.metadata["course"]["course_id"]
    context.metadata["mastery_mode"] = True
    context.metadata["mastery_path_id"] = old_path
    assert MasterySnapshotBuilder.path_id_for(context.metadata) == ""
    before = q(env, "SELECT state_json FROM mastery_paths WHERE path_id=?", (old_path,))
    outcome = await run_tm_turn(
        monkeypatch,
        env,
        first.turn_id,
        [
            content_line("编的课外答复"),
            learning_line(
                first.session_id,
                first.turn_id,
                None,
                0,
                "turn_focus",
                kp_id=None,
                payload={"points": [], "navigation": "none"},
            ),
            done_line(first.session_id, first.turn_id),
        ],
    )
    assert outcome.error is None
    wire = outcome.request["metadata"]["deeptutor"]
    assert wire["course_id"] == wire["mastery_path_id"] == ""
    assert "mastery_snapshot" not in wire
    events = q(env, "SELECT * FROM tm_events WHERE turn_id=?", (first.turn_id,))
    assert [(r["course_id"], r["path_id"], r["kp_id"]) for r in events] == [("", "", None)]
    assert q(env, "SELECT state_json FROM mastery_paths WHERE path_id=?", (old_path,)) == before
    turn = q(env, "SELECT * FROM tm_turn_records WHERE turn_id=?", (first.turn_id,))[0]
    assert (turn["ingest_status"], turn["rejected_count"]) == ("ok", 0)


async def test_bound_off_course_with_snapshot_keeps_course_at_buffer_flush(course_env, monkeypatch):
    env = course_env
    bound = await bound_turn(env)
    sid, tid, cid = bound["session_id"], bound["turn_id"], bound["course_id"]
    outcome = await run_tm_turn(
        monkeypatch,
        env,
        tid,
        [
            content_line("编的课外答复"),
            learning_line(
                sid,
                tid,
                cid,
                0,
                "turn_focus",
                kp_id=None,
                payload={"points": [], "navigation": "none"},
            ),
            done_line(sid, tid),
        ],
    )
    assert outcome.error is None
    wire = outcome.request["metadata"]["deeptutor"]
    assert wire["course_id"] == cid
    assert "mastery_snapshot" in wire
    records = q(env, "SELECT course_id,kp_id FROM tm_events WHERE turn_id=?", (tid,))
    assert records == [{"course_id": cid, "kp_id": None}]
