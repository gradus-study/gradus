"""Synthetic SQLite acceptance tests for session-owned turn void delivery."""

import asyncio
from dataclasses import asdict, replace
import json
import threading

import pytest

from deeptutor.learning.models import InteractionStatus
from deeptutor.learning.service import LearningService
from deeptutor.services.session.events import TurnVoided
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from deeptutor.services.session.turn_change_lifecycle import compose_turn_changes
from tests.acceptance.course_identity.harness import build_env, rows
from tests.acceptance.learning_data.harness import bound_turn
from tests.services.session.test_tm_learning_turns import _open_card

pytestmark = pytest.mark.asyncio


@pytest.fixture
def env(monkeypatch, tmp_path):
    return build_env(monkeypatch, tmp_path)


async def first_question(env, session_id):
    return (await env.turns.store.get_messages(session_id))[0]["id"]


async def capture_delete(store, session_id):
    messages = await store.get_messages(session_id)
    target = next(m for m in reversed(messages) if m["role"] == "assistant")
    return store._capture_turn_deletion_sync(session_id, target["id"])


def pending(store):
    return store.turn_voids.pending(immediate=True)


def ingest_focus(store, bound, turn_id):
    """One synthetic ``turn_focus`` event; its first ingest projects the turn's record."""
    from deeptutor.learning.learning_data import LearningDataStore
    from deeptutor.learning.learning_ingest import IngestRequest

    sid, cid = bound["session_id"], bound["course_id"]
    return LearningDataStore().ingest(
        IngestRequest(
            session_id=sid,
            turn_id=turn_id,
            course_id=cid,
            user_id=store.deletions.scope.user_id,
            workspace_id="",
            fallback_path_id=bound["path_id"],
            learner_message="B",
            outcome="done",
            candidate_kp_ids=frozenset({"kp-eigen"}),
            events=[
                {
                    "schema": "tm.learning_event.v3",
                    "session_id": sid,
                    "turn_id": turn_id,
                    "course_id": cid,
                    "seq": 0,
                    "event_type": "turn_focus",
                    "kp_id": "kp-eigen",
                    "payload": {
                        "points": [
                            {
                                "kp_id": "kp-eigen",
                                "relation": "teach",
                                "coverage": "complete",
                                "learner_said": "B",
                                "taught": "Synthetic explanation",
                            }
                        ],
                        "navigation": "next",
                    },
                    "created_at": 1.0,
                }
            ],
        )
    )


@pytest.mark.parametrize("edit", [False, True])
async def test_transcript_and_notification_roll_back_together(env, monkeypatch, edit):
    bound = await bound_turn(env)
    store = env.turns.store
    captured = await capture_delete(store, bound["session_id"])
    if edit:
        from deeptutor.services.session.turn_changes import TranscriptMutation

        captured["_mutation"] = TranscriptMutation(
            "select_branch", None, (), None, "edited", "tm_mastery", "replacement"
        )
    before = await store.get_messages(bound["session_id"])
    record = store.turn_voids.record

    def fail(conn, event):
        record(conn, event)
        raise RuntimeError("forced failure after transcript and enqueue")

    monkeypatch.setattr(store.turn_voids, "record", fail)
    with pytest.raises(RuntimeError, match="forced failure"):
        store.apply_turn_void(captured["_change"], captured["_mutation"])
    assert await store.get_messages(bound["session_id"]) == before
    assert pending(store) == ()


@pytest.mark.parametrize("edit", [False, True])
async def test_commit_precedes_void_and_void_precedes_execution(env, monkeypatch, edit):
    bound = await bound_turn(env)
    store = env.turns.store
    hooks = compose_turn_changes(store).hooks
    original = hooks.void_turn
    seen = []

    def check(event):
        assert pending(store) == (event,)
        with store._connect() as conn:
            # A second connection can see the committed outbox.
            assert conn.execute(
                "SELECT 1 FROM session_turn_void_outbox WHERE event_id=?", (event.event_id,)
            ).fetchone()
            if not edit:
                assert not conn.execute(
                    "SELECT 1 FROM messages WHERE id=?", (event.message_ids[0],)
                ).fetchone()
            else:
                branch = conn.execute(
                    "SELECT * FROM messages WHERE session_id=? AND content='edited'",
                    (event.session_id,),
                ).fetchone()
                assert branch is not None
                assert branch["parent_message_id"] is None
        assert len(env.turns.contexts) == 1
        original(event)
        seen.append(event)

    monkeypatch.setattr(hooks, "void_turn", check)
    if edit:
        result = await env.turns.send(
            bound["session_id"], "edited", edited_message_id=await first_question(env, bound["session_id"]))
        assert result.turn_id in env.turns.contexts
    else:
        _, replacement = await env.turns.runtime.regenerate_last_turn(bound["session_id"])
        await env.turns.drain(replacement["id"])
    assert len(seen) == 1
    assert pending(store) == ()
    if edit:
        messages = await store.get_messages(bound["session_id"])
        assert sum(m["role"] == "user" and m["content"] == "edited" for m in messages) == 1


@pytest.mark.parametrize("edit", [False, True])
async def test_void_failure_fails_replacement_and_later_delivery_recovers(env, monkeypatch, edit):
    bound = await bound_turn(env)
    store = env.turns.store
    hooks = compose_turn_changes(store).hooks
    original = hooks.void_turn

    def unavailable(event):
        raise RuntimeError("academic unavailable")

    monkeypatch.setattr(hooks, "void_turn", unavailable)
    with pytest.raises(RuntimeError, match="academic unavailable"):
        if edit:
            await env.turns.send(
            bound["session_id"], "edited", edited_message_id=await first_question(env, bound["session_id"]))
        else:
            await env.turns.runtime.regenerate_last_turn(bound["session_id"])
    assert len(pending(store)) == 1
    assert len(env.turns.contexts) == 1
    with store._connect() as conn:
        replacement = dict(conn.execute(
            "SELECT * FROM turns WHERE session_id=? AND id!=?",
            (bound["session_id"], bound["turn_id"]),
        ).fetchone())
    assert replacement["status"] == "failed"
    assert replacement["failure_code"] == "rejected"
    assert replacement["id"] not in env.turns.runtime._executions
    monkeypatch.setattr(hooks, "void_turn", original)
    assert compose_turn_changes(store).deliver(bound["session_id"], immediate=True)
    assert pending(store) == ()
    assert env.turn_record(bound["turn_id"])["status"] == "superseded"


async def test_failed_edit_can_be_retried_after_void_delivery_recovers(env, monkeypatch):
    bound = await bound_turn(env)
    store = env.turns.store
    hooks = compose_turn_changes(store).hooks
    original = hooks.void_turn
    seen = await store.get_messages(bound["session_id"])
    payload = env.turns.payload(
        bound["session_id"],
        "edited",
        edited_message_id=seen[0]["id"],
        newest_seen_message_id=seen[-1]["id"],
    )
    await store.reserve_submission(
        payload["client_submission_id"], "synthetic-edit-retry", bound["session_id"]
    )

    def unavailable(event):
        raise RuntimeError("academic unavailable")

    monkeypatch.setattr(hooks, "void_turn", unavailable)
    with pytest.raises(RuntimeError, match="academic unavailable"):
        await env.turns.runtime.start_turn(payload)

    with store._connect() as conn:
        branch = conn.execute(
            "SELECT * FROM messages WHERE session_id=? AND content='edited'",
            (bound["session_id"],),
        ).fetchone()
        failed = conn.execute(
            "SELECT * FROM turns WHERE session_id=? AND id!=?",
            (bound["session_id"], bound["turn_id"]),
        ).fetchone()
    assert branch is not None
    assert json.loads(branch["metadata_json"])["client_submission_id"] == payload[
        "client_submission_id"
    ]
    assert failed["status"] == "failed"
    assert failed["retryable"] == 1
    orphaned = await store.list_orphaned_failed_turns(bound["session_id"])
    assert len(orphaned) == 1
    assert orphaned[0]["retryable"] is True
    assert orphaned[0]["failure_code"] == "rejected"
    assert pending(store)

    monkeypatch.setattr(hooks, "void_turn", original)
    _, retried = await env.turns.runtime.start_turn(payload)
    await env.turns.drain(retried["id"])
    assert pending(store) == ()
    assert env.turn_record(bound["turn_id"])["status"] == "superseded"
    messages = await store.get_messages(bound["session_id"])
    edited_users = [
        message for message in messages
        if message["role"] == "user" and message["content"] == "edited"
    ]
    assert len(edited_users) == 1
    answers = [
        message for message in messages
        if message["role"] == "assistant"
        and message["metadata"].get("turn_id") == retried["id"]
    ]
    assert len(answers) == 1
    assert answers[0]["parent_message_id"] == edited_users[0]["id"]


async def test_delete_delivery_failure_reports_success_and_next_send_runs_unbound(env, monkeypatch):
    bound = await bound_turn(env)
    store = env.turns.store
    captured = await capture_delete(store, bound["session_id"])
    hooks = compose_turn_changes(store).hooks

    def unavailable(event):
        raise RuntimeError("academic unavailable")

    monkeypatch.setattr(hooks, "void_turn", unavailable)
    result = await store.delete_turn_by_message(
        bound["session_id"], int(captured["_change"].message_ids[-1])
    )
    assert result["deleted"]
    assert pending(store)
    following = await env.turns.send(bound["session_id"], "ordinary follow-up")
    assert following.course["status"] == "none"
    assert following.context.metadata["mastery_path_id"] == ""
    assert pending(store)


async def test_crash_after_commit_is_delivered_on_startup_maintenance(env):
    bound = await bound_turn(env)
    store = env.turns.store
    captured = await capture_delete(store, bound["session_id"])
    store.apply_turn_void(captured["_change"], captured["_mutation"])
    assert env.turn_record(bound["turn_id"])["status"] == "active"
    restarted = SQLiteSessionStore(store.db_path, session_scope=store.deletions.scope)
    await asyncio.to_thread(compose_turn_changes(restarted).maintain)
    assert pending(restarted) == ()
    assert env.turn_record(bound["turn_id"])["status"] == "superseded"


async def test_repeat_void_writes_nothing_and_late_delivery_keeps_new_turn(env):
    bound = await bound_turn(env)
    store = env.turns.store
    captured = await capture_delete(store, bound["session_id"])
    event = captured["_change"]
    hooks = compose_turn_changes(store).hooks
    hooks.void_turn(event)
    later = await env.turns.send(bound["session_id"], "later turn")
    assert env.turn_record(later.turn_id) is None, "no learning event yet, no record"
    assert ingest_focus(store, bound, later.turn_id).status == "ok"
    # Count actual SQLite row writes, including attempted UPDATEs and triggers.
    changes = []
    original = hooks.application._database.store_connection
    from contextlib import contextmanager

    @contextmanager
    def traced(*args, **kwargs):
        with original(*args, **kwargs) as conn:
            before = conn.total_changes
            yield conn
            changes.append(conn.total_changes - before)

    hooks.application._database.store_connection = traced
    try:
        hooks.void_turn(event)
    finally:
        hooks.application._database.store_connection = original
    assert sum(changes) == 0
    assert env.turn_record(later.turn_id)["status"] == "active"


@pytest.mark.parametrize("role", ["user", "assistant"])
async def test_void_removes_records_abandons_unanswered_keeps_scores_and_children(env, role):
    from deeptutor.learning.learning_data import LearningDataStore
    from deeptutor.learning.learning_ingest import IngestRequest

    bound = await bound_turn(env)
    sid, pid, cid = bound["session_id"], bound["path_id"], bound["course_id"]
    qid = _open_card(pid, "graded")
    graded = await env.turns.send(
        sid, "B", mastery_answer={"question_id": qid, "text": "B"}
    )
    service = LearningService()
    store = env.turns.store
    assert LearningDataStore().ingest(IngestRequest(
        session_id=sid, turn_id=graded.turn_id, course_id=cid,
        user_id=store.deletions.scope.user_id, workspace_id="",
        learner_message="B", outcome="done", candidate_kp_ids=frozenset({"kp-eigen"}),
        events=[{
            "schema": "tm.learning_event.v3", "session_id": sid, "turn_id": graded.turn_id,
            "course_id": cid, "seq": 0, "event_type": "turn_focus", "kp_id": "kp-eigen",
            "payload": {"points": [{"kp_id": "kp-eigen", "relation": "teach",
                "coverage": "complete", "learner_said": "B",
                "taught": "Synthetic explanation"}], "navigation": "next"},
            "created_at": 1.0,
        }],
    )).status == "ok"
    assert "kp-eigen" in service.store.load(pid).taught_points
    child = await env.turns.send(sid, "surviving child")
    open_id = _open_card(pid, "unanswered")

    def provenance(tx):
        card = tx.get_interaction(open_id)
        card.session_id, card.turn_id = sid, graded.turn_id
        tx.put_interaction(card)

    service.store.mutate(pid, provenance)
    before = service.store.load(pid)
    assert before.mastery_theta
    evidence = service.store.list_learning_evidence(pid)
    messages = await store.get_messages(sid)
    target = next(m for m in messages if m["role"] == role
                  and m["metadata"].get("turn_id") == graded.turn_id)
    removed = store._capture_turn_deletion_sync(sid, target["id"])
    removed_ids = set(removed["deleted_message_ids"])
    await store.delete_turn_by_message(sid, target["id"])
    progress = service.store.load(pid)
    assert "kp-eigen" not in progress.taught_points
    assert progress.quiz_attempts == before.quiz_attempts
    assert progress.mastery_theta == before.mastery_theta
    assert progress.mastery_levels == before.mastery_levels
    assert progress.theta_seed == before.theta_seed
    assert service.store.list_learning_evidence(pid) == evidence
    assert service.store.get_interaction(pid, qid).status == InteractionStatus.GRADED
    assert service.store.get_interaction(pid, open_id).status == InteractionStatus.ABANDONED
    assert not rows(env.db_path,
                    "SELECT * FROM point_learning_records WHERE turn_id=?", (graded.turn_id,))
    assert env.turn_record(child.turn_id) is None, "a turn without learning events has no record"
    surviving = await store.get_messages(sid)
    assert any(m["metadata"].get("turn_id") == child.turn_id for m in surviving)
    child_user = next(m for m in surviving if m["role"] == "user"
                      and m["metadata"].get("turn_id") == child.turn_id)
    assert child_user["parent_message_id"] not in removed_ids


@pytest.mark.parametrize("operation", ["delete", "regenerate", "edit"])
async def test_disabled_academic_module_retains_voids_until_delivery(env, monkeypatch, operation):
    first = await env.turns.send(
        None, "plain chat", capability="chat", workspace_mode="", mastery_session_mode=""
    )

    def forbidden(*args, **kwargs):
        pytest.fail("Disabled academic module must not be constructed")

    store = env.turns.store
    with monkeypatch.context() as disabled:
        disabled.setattr("deeptutor.modules.catalog.module_enabled", lambda _: False)
        disabled.setattr("deeptutor.learning.service.academic_turn_hooks", forbidden)
        if operation == "regenerate":
            _, turn = await env.turns.runtime.regenerate_last_turn(first.session_id)
            await env.turns.drain(turn["id"])
        elif operation == "edit":
            await env.turns.send(first.session_id, "edit",
                                 edited_message_id=await first_question(env, first.session_id),
                                 capability="chat", workspace_mode="", mastery_session_mode="")
        else:
            captured = await capture_delete(store, first.session_id)
            await store.delete_turn_by_message(
                first.session_id, int(captured["_change"].message_ids[-1])
            )
        assert store.turn_voids.prune(before="9999") == 0
        with store._connect() as conn:
            assert conn.execute("SELECT COUNT(*) FROM session_turn_void_outbox").fetchone()[0] == 1
    hooks = compose_turn_changes(store).hooks
    original = hooks.void_turn
    delivered = []

    def record(event):
        original(event)
        delivered.append(event)

    monkeypatch.setattr(hooks, "void_turn", record)
    assert compose_turn_changes(store).deliver(first.session_id, immediate=True)
    assert len(delivered) == 1
    assert store.turn_voids.prune(before="9999") == 1


@pytest.mark.parametrize("state", ["prepared", "transcript_applied", "completed", "aborted"])
async def test_startup_converts_legacy_states_without_dropping_table(env, state):
    bound = await bound_turn(env)
    store = env.turns.store
    captured = await capture_delete(store, bound["session_id"])
    event = captured["_change"]
    if state == "transcript_applied":
        with store._connect() as conn:
            store._apply_turn_mutation(conn, event, captured["_mutation"])
    old = {**asdict(event), "event": "deleted", "replacement_turn_id": None,
           "superseded_turn_id": None, "abandoned_refs": None}
    with store._connect() as conn:
        conn.execute(
            "CREATE TABLE turn_change_intents (sequence INTEGER PRIMARY KEY, user_id TEXT, "
            "workspace_id TEXT,event_id TEXT,session_id TEXT,payload TEXT,state TEXT)"
        )
        conn.execute("INSERT INTO turn_change_intents VALUES (1,?,?,?,?,?,?)", (
            event.user_id, event.workspace_id, event.event_id, event.session_id,
            json.dumps({"change": old, "mutation": asdict(captured["_mutation"])}), state,
        ))
    restarted = SQLiteSessionStore(store.db_path, session_scope=store.deletions.scope)
    with restarted._connect() as conn:
        assert conn.execute("SELECT state FROM turn_change_intents").fetchone()[0] in (
            "completed", "aborted",
        )
    assert len(pending(restarted)) == (state in {"prepared", "transcript_applied"})
    await asyncio.to_thread(compose_turn_changes(restarted).maintain)
    assert pending(restarted) == ()


async def test_failed_legacy_conversion_rolls_back_and_retains_row(env, monkeypatch, caplog):
    bound = await bound_turn(env)
    store = env.turns.store
    captured = await capture_delete(store, bound["session_id"])
    event = captured["_change"]
    following = await env.turns.send(None, "independent session")
    next_captured = await capture_delete(store, following.session_id)
    next_event = next_captured["_change"]
    with store._connect() as conn:
        conn.execute(
            "CREATE TABLE turn_change_intents (sequence INTEGER PRIMARY KEY, user_id TEXT, "
            "workspace_id TEXT,event_id TEXT,session_id TEXT,payload TEXT,state TEXT)"
        )
        conn.execute("INSERT INTO turn_change_intents VALUES (1,?,?,?,?,?,'prepared')", (
            event.user_id, event.workspace_id, event.event_id, event.session_id,
            json.dumps({"change": asdict(event), "mutation": asdict(captured["_mutation"])}),
        ))
        conn.execute("INSERT INTO turn_change_intents VALUES (2,?,?,?,?,?,'prepared')", (
            next_event.user_id, next_event.workspace_id, next_event.event_id, next_event.session_id,
            json.dumps({"change": asdict(next_event), "mutation": asdict(next_captured["_mutation"])}),
        ))
    before = await store.get_messages(event.session_id)
    original = SQLiteSessionStore._apply_turn_mutation

    def fail(self, conn, event, mutation):
        original(self, conn, event, mutation)
        if event == captured["_change"]:
            raise RuntimeError("private legacy payload must not be logged")

    monkeypatch.setattr(SQLiteSessionStore, "_apply_turn_mutation", fail)
    restarted = SQLiteSessionStore(store.db_path, session_scope=store.deletions.scope)
    assert await store.get_messages(event.session_id) == before
    with store._connect() as conn:
        assert [r[0] for r in conn.execute(
            "SELECT state FROM turn_change_intents ORDER BY sequence"
        )] == ["prepared", "completed"]
    assert pending(restarted) == (next_event,)
    assert "reason_code=legacy_intent_transcript_failed" in caplog.text
    assert "private legacy payload" not in caplog.text
    assert all(record.exc_info is None for record in caplog.records
               if record.name == "deeptutor.services.session.sqlite_store")
    await asyncio.to_thread(compose_turn_changes(restarted).maintain)
    assert pending(restarted) == ()
    assert env.turn_record(following.turn_id)["status"] == "superseded"
    assert await restarted.get_session(event.session_id) is not None


async def test_legacy_drain_second_run_writes_nothing(env, monkeypatch):
    bound = await bound_turn(env)
    store = env.turns.store
    captured = await capture_delete(store, bound["session_id"])
    event = captured["_change"]
    with store._connect() as conn:
        conn.execute(
            "CREATE TABLE turn_change_intents (sequence INTEGER PRIMARY KEY, user_id TEXT, "
            "workspace_id TEXT,event_id TEXT,session_id TEXT,payload TEXT,state TEXT)"
        )
        conn.execute("INSERT INTO turn_change_intents VALUES (1,?,?,?,?,?,'prepared')", (
            event.user_id, event.workspace_id, event.event_id, event.session_id,
            json.dumps({"change": asdict(event), "mutation": asdict(captured["_mutation"])}),
        ))
    store._drain_legacy_turn_intents()
    assert pending(store) == (event,)
    transcript = await store.get_messages(event.session_id)
    from contextlib import contextmanager

    changes = []
    connect = store._connect

    @contextmanager
    def traced():
        with connect() as conn:
            before = conn.total_changes
            yield conn
            changes.append(conn.total_changes - before)

    monkeypatch.setattr(store, "_connect", traced)
    store._drain_legacy_turn_intents()
    assert changes and sum(changes) == 0
    assert pending(store) == (event,)
    assert await store.get_messages(event.session_id) == transcript


async def test_foreign_scope_rejected_before_any_write(env):
    bound = await bound_turn(env)
    store = env.turns.store
    captured = await capture_delete(store, bound["session_id"])
    event = replace(captured["_change"], workspace_id="foreign")
    before = await store.get_messages(bound["session_id"])
    with pytest.raises(ValueError, match="Foreign"):
        store.apply_turn_void(event, captured["_mutation"])
    hooks = compose_turn_changes(store).hooks
    with pytest.raises(ValueError, match="Foreign"):
        hooks.void_turn(event)
    assert await store.get_messages(bound["session_id"]) == before
    assert pending(store) == ()


async def test_regenerated_first_turn_withdraws_its_candidates_and_matches_again(env):
    """No origin migration or proposal reissue; the replacement is a first turn."""
    await env.create_course("Linear algebra", "math")
    await env.create_course("Probability", "math")
    env.jev.probs = {"Linear algebra": 0.6, "Probability": 0.5}
    first = await env.turns.send(None, "Linear algebra and Probability")
    proposals = env.proposal_rows(first.session_id)
    assert [p["kind"] for p in proposals] == ["candidates"]
    calls = len(env.jev.bodies)
    _, replacement = await env.turns.runtime.regenerate_last_turn(first.session_id)
    await env.turns.drain(replacement["id"])
    assert len(env.jev.bodies) > calls, "the replacement matches again"
    rows_after = {p["proposal_id"]: p for p in env.proposal_rows(first.session_id)}
    assert rows_after[proposals[0]["proposal_id"]]["status"] == "superseded"
    fresh = [p for p in rows_after.values() if p["proposal_id"] != proposals[0]["proposal_id"]]
    assert [json.loads(p["payload_json"])["turn_id"] for p in fresh] == [replacement["id"]]
    binding = await env.binding(first.session_id)
    assert binding["state"] == "pending" and binding["origin_turn_id"] == replacement["id"]


async def test_cancelled_void_keeps_exclusion_until_worker_finishes(env, monkeypatch):
    bound = await bound_turn(env)
    lifecycle = compose_turn_changes(env.turns.store)
    hooks = lifecycle.hooks
    original = hooks.void_turn
    entered, release = threading.Event(), threading.Event()
    acquired = asyncio.Event()
    attempting = asyncio.Event()

    def pause(event):
        entered.set()
        assert release.wait(5)
        original(event)

    monkeypatch.setattr(hooks, "void_turn", pause)
    task = asyncio.create_task(env.turns.runtime.regenerate_last_turn(bound["session_id"]))

    async def contender():
        attempting.set()
        async with lifecycle.exclusion(bound["session_id"]):
            acquired.set()

    waiting = None
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        task.cancel()
        waiting = asyncio.create_task(contender())
        await asyncio.wait_for(attempting.wait(), 5)
        assert not task.done(), (
            "Cancellation must wait for the write worker before releasing exclusion"
        )
        assert not acquired.is_set()
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        if waiting:
            await asyncio.wait_for(waiting, 5)
    assert acquired.is_set()
