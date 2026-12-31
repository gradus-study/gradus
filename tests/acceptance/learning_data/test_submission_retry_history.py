"""Browser cache recovery cannot supersede saved learning history."""

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest

from deeptutor.api.routers import sessions
from tests.acceptance.learning_data.harness import (
    bound_turn,
    content_line,
    done_line,
    learning_line,
    q,
    run_tm_turn,
    status_line,
)
from tests.services.session.runtime_test_helpers import turn_application_service

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("edit", [False, True])
async def test_recovery_strips_history_invalidation_fields_and_preserves_learning_records(
    course_env, monkeypatch, edit,
):
    env = course_env
    bound = await bound_turn(env)
    sid, tid, cid = bound["session_id"], bound["turn_id"], bound["course_id"]
    result = await run_tm_turn(monkeypatch, env, tid, [
        status_line(), content_line("Synthetic explanation"),
        learning_line(sid, tid, cid, 0, "move_executed"), done_line(sid, tid),
    ])
    assert result.error is None
    before = q(env, "SELECT * FROM tm_events WHERE turn_id = ?", (tid,))
    record_before = q(env, "SELECT * FROM tm_turn_records WHERE turn_id = ?", (tid,))
    assert len(before) == len(record_before) == 1
    messages_before = await env.turns.store.get_messages(sid)
    original = next(row for row in messages_before if row["role"] == "user")
    predecessor = original["metadata"]["client_submission_id"]
    service = turn_application_service(env.turns.runtime)
    monkeypatch.setattr(sessions, "_turn_application_service", lambda: service)
    app = FastAPI()
    app.include_router(sessions.router, prefix="/api/sessions")
    wire = env.turns.payload(
        sid, "Recovered text", client_submission_id="migration-C",
        superseded_turn_id=tid, regenerated_from_message_id=original["id"],
        **({"edited_message_id": original["id"]} if edit else {}),
    )
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
        response = await client.post("/api/sessions/submission-retry", json={
            "original_submission_id": "migration-B",
            "request": wire,
            **({"predecessor_submission_id": predecessor} if edit else {}),
        })
    assert response.status_code == 200, response.text
    receipt = response.json()
    assert receipt["status"] == "started"
    recovered = receipt["turn"]["id"]
    await env.turns.drain(recovered)
    result = await run_tm_turn(monkeypatch, env, recovered, [
        status_line(), content_line("Recovered explanation"),
        learning_line(sid, recovered, cid, 0, "move_executed"), done_line(sid, recovered),
    ])
    assert result.error is None
    assert q(env, "SELECT * FROM tm_events WHERE turn_id = ?", (tid,)) == before
    assert q(env, "SELECT * FROM tm_turn_records WHERE turn_id = ?", (tid,)) == record_before
    after = await env.turns.store.get_messages(sid)
    assert after[:len(messages_before)] == messages_before
    assert [row["content"] for row in after if row["role"] == "user"] == [
        bound["text"], "Recovered text",
    ]
    context = env.turns.contexts[recovered]
    assert not (context.metadata or {}).get("superseded_turn_id")
    assert not (context.metadata or {}).get("regenerated_from_message_id")
