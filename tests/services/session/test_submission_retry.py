"""Uncertain sends reconcile atomically without editing or resurrecting history."""

import asyncio
import sqlite3

import pytest

from deeptutor.services.session.sqlite_store import SQLiteSessionStore

pytestmark = pytest.mark.asyncio


async def saved_turn(store, submission="A", sid=None, status="completed", digest=None):
    sid = await store.reserve_submission(submission, digest or f"digest-{submission}", sid)
    turn = await store.begin_turn(sid, submission_id=submission)
    user = await store.add_message(
        sid,
        "user",
        submission,
        metadata={"client_submission_id": submission, "turn_id": turn["id"]},
    )
    await store.transition_turn(turn["id"], status, expected_status="running")
    return sid, turn, user


@pytest.mark.parametrize("state", ["running", "completed", "failed", "cancelled"])
async def test_saved_original_is_adopted_without_mutating_turn_or_transcript(tmp_path, state):
    store = SQLiteSessionStore(tmp_path / "retry.db")
    sid, turn, _ = await saved_turn(store, status=state)
    before = await store.get_messages(sid)
    receipt = await store.retry_submission("A", "C", "new", sid)
    assert receipt["submission_id"] == "A"
    assert receipt["turn"]["id"] == turn["id"]
    assert receipt["turn"]["status"] == state
    assert await store.get_messages(sid) == before
    assert await store.retry_submission("A", "C", "new", sid) == receipt
    with pytest.raises(RuntimeError, match="different request"):
        await store.retry_submission("A", "C", "changed", sid)


@pytest.mark.parametrize("state", ["failed", "cancelled"])
async def test_terminal_turn_without_user_gets_safe_successor_not_false_adoption(tmp_path, state):
    store = SQLiteSessionStore(tmp_path / "retry.db")
    sid = await store.reserve_submission("B", "old")
    turn = await store.begin_turn(sid, submission_id="B")
    await store.transition_turn(turn["id"], state, expected_status="running")
    receipt = await store.retry_submission("B", "C", "new", sid)
    assert receipt == {"status": "reserved", "session_id": sid, "submission_id": "C"}
    successor = await store.begin_turn(sid, submission_id="C")
    assert successor["id"] != turn["id"]
    with pytest.raises(RuntimeError, match="Wait.*save"):
        await store.retry_submission("B", "C", "new", sid)
    assert await store.get_messages(sid) == []


async def test_active_without_user_waits_and_preserves_original(tmp_path):
    store = SQLiteSessionStore(tmp_path / "retry.db")
    sid = await store.reserve_submission("B", "old")
    turn = await store.begin_turn(sid, submission_id="B")
    with pytest.raises(RuntimeError, match="Wait.*save"):
        await store.retry_submission("B", "C", "new", sid)
    assert (await store.get_turn(turn["id"]))["status"] == "running"
    assert await store.submission_turn("C") is None


@pytest.mark.parametrize("old_state", ["missing", "reserved", "completed", "active"])
async def test_never_sent_edit_claims_predecessor_and_blocks_delayed_wordings(tmp_path, old_state):
    store = SQLiteSessionStore(tmp_path / "retry.db")
    sid = None
    if old_state in {"completed", "active"}:
        sid, _, _ = await saved_turn(
            store,
            status="running" if old_state == "active" else "completed",
        )
    elif old_state == "reserved":
        sid = await store.reserve_submission("A", "old-A")
    before = await store.get_messages(sid) if sid else []
    if old_state == "active":
        with pytest.raises(RuntimeError, match="Wait.*original"):
            await store.retry_submission("B", "C", "new", sid, "A")
        assert await store.get_messages(sid) == before
        return
    receipt = await store.retry_submission("B", "C", "new", sid, "A")
    sid = receipt["session_id"]
    assert receipt["status"] == "reserved"
    assert await store.retry_submission("B", "C", "new", sid, "A") == receipt
    with pytest.raises(RuntimeError, match="different request or predecessor"):
        await store.retry_submission("B", "C", "new", sid, "D")
    with pytest.raises(RuntimeError, match="superseded"):
        await store.reserve_submission("B", "old-B", sid)
    if old_state != "completed":
        with pytest.raises(RuntimeError, match="superseded"):
            await store.reserve_submission("A", "old-A", sid)
    assert await store.get_messages(sid) == before


async def test_lost_receipt_of_admitted_edit_adopts_B_and_claims_chain(tmp_path):
    store = SQLiteSessionStore(tmp_path / "retry.db")
    sid, _, _ = await saved_turn(store)
    await store.replace_submission("A", "B", "old-B", sid)
    # Old replacement admission has a saved user even if its receipt was lost.
    sid, turn, _ = await saved_turn(store, "B", sid)
    before = await store.get_messages(sid)
    receipt = await store.retry_submission("B", "C", "new", sid, "A")
    assert receipt["status"] == "admitted"
    assert receipt["submission_id"] == "B"
    assert receipt["turn"]["id"] == turn["id"]
    assert await store.get_messages(sid) == before


async def test_two_edit_chains_for_completed_predecessor_have_one_winner(tmp_path):
    path = tmp_path / "retry.db"
    a, b = SQLiteSessionStore(path), SQLiteSessionStore(path)
    sid, _, _ = await saved_turn(a)
    results = await asyncio.gather(
        a.retry_submission("B", "C", "new", sid, "A"),
        b.retry_submission("D", "E", "other", sid, "A"),
        return_exceptions=True,
    )
    winners = [r for r in results if isinstance(r, dict)]
    failures = [r for r in results if isinstance(r, RuntimeError)]
    assert len(winners) == len(failures) == 1
    assert "already claimed" in str(failures[0])
    assert [r["content"] for r in await a.get_messages(sid)] == ["A"]


@pytest.mark.parametrize("deleted", ["A", "C"])
async def test_deletion_fences_original_and_recovered_turns(tmp_path, deleted):
    store = SQLiteSessionStore(tmp_path / "retry.db")
    if deleted == "A":
        sid, _, user = await saved_turn(store)
    else:
        receipt = await store.retry_submission("B", "C", "new")
        sid, _, user = await saved_turn(store, "C", receipt["session_id"], digest="new")
    await store.delete_turn_by_message(sid, user)
    assert await store.get_messages(sid) == []
    with pytest.raises(RuntimeError, match="deleted"):
        await store.retry_submission("B" if deleted == "C" else "A", "C", "new", sid)
    with pytest.raises(RuntimeError, match="deleted"):
        await store.reserve_submission(deleted, f"digest-{deleted}", sid)
    with pytest.raises(RuntimeError, match="deleted"):
        await store.begin_turn(sid, submission_id=deleted)


async def test_hard_delete_drops_recovery_links_but_retains_minimal_replay_fence(tmp_path):
    path = tmp_path / "retry.db"
    store = SQLiteSessionStore(path)
    receipt = await store.retry_submission("B", "C", "new", predecessor_id="A")
    assert await store.delete_session(receipt["session_id"])
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM submission_recoveries").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM turn_submissions").fetchone()[0] == 0
        assert {r[0] for r in conn.execute("SELECT * FROM retired_submission_ids")} == {
            "A",
            "B",
            "C",
        }
    with pytest.raises(RuntimeError, match="deleted"):
        await store.retry_submission("B", "C", "new", predecessor_id="A")
    with pytest.raises(RuntimeError, match="deleted"):
        await store.reserve_submission("C", "new")
    with pytest.raises(RuntimeError, match="deleted"):
        await store.replace_submission("A", "D", "new")


async def test_legacy_null_turn_is_unknown_not_permission_to_replay(tmp_path):
    path = tmp_path / "retry.db"
    store = SQLiteSessionStore(path)
    sid = await store.reserve_submission("A", "old")
    with sqlite3.connect(path) as conn:
        conn.execute("DROP TRIGGER fence_deleted_submissions")
        conn.execute("ALTER TABLE turn_submissions DROP COLUMN admission_state")
    store = SQLiteSessionStore(path)  # Exercise the actual old-schema upgrade.
    with pytest.raises(RuntimeError, match="unknown"):
        await store.retry_submission("A", "C", "new", sid)
    with pytest.raises(RuntimeError, match="unknown"):
        await store.reserve_submission("A", "old", sid)


async def test_retry_cannot_cross_conversations_or_workspaces(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from deeptutor.multi_user import paths as context

    scope = {"id": "one"}
    monkeypatch.setattr(
        context, "get_workspace_scope", lambda: SimpleNamespace(workspace_id=scope["id"])
    )
    store = SQLiteSessionStore(tmp_path / "retry.db")
    sid = await store.reserve_submission("A", "old")
    other = await store.reserve_submission("D", "other")
    with pytest.raises(RuntimeError, match="another conversation"):
        await store.retry_submission("B", "C", "new", sid, "D")
    scope["id"] = "two"
    with pytest.raises(RuntimeError, match="workspace"):
        await store.retry_submission("A", "C", "new", sid)
    assert sid != other


@pytest.mark.parametrize(
    "original, replacement, predecessor",
    [
        ("A", "A", None),
        ("B", "C", "B"),
        ("B", "C", "C"),
    ],
)
async def test_recovery_rejects_identity_cycles_without_creating_a_conversation(
    tmp_path,
    original,
    replacement,
    predecessor,
):
    store = SQLiteSessionStore(tmp_path / "retry.db")
    with pytest.raises(RuntimeError, match="distinct submission IDs"):
        await store.retry_submission(original, replacement, "new", predecessor_id=predecessor)
    assert await store.list_sessions() == []


@pytest.mark.parametrize("state", ["unknown", "deleted"])
@pytest.mark.parametrize("operation", ["reserve", "replace", "begin", "retry"])
async def test_uncertain_legacy_admission_cannot_be_replayed_or_edited(tmp_path, state, operation):
    store = SQLiteSessionStore(tmp_path / "retry.db")
    sid = await store.reserve_submission("A", "old")
    with sqlite3.connect(store.db_path) as conn:
        conn.execute("UPDATE turn_submissions SET admission_state=?", (state,))
    with pytest.raises(RuntimeError, match="deleted or its admission is unknown"):
        if operation == "reserve":
            await store.reserve_submission("A", "old", sid)
        elif operation == "replace":
            await store.replace_submission("A", "B", "new", sid)
        elif operation == "begin":
            await store.begin_turn(sid, submission_id="A")
        else:
            await store.retry_submission("A", "C", "new", sid)
    assert await store.get_messages(sid) == []
    assert await store.submission_turn("A") is None
    assert await store.submission_turn("B") is None
    assert await store.submission_turn("C") is None


@pytest.mark.parametrize("state", ["failed", "cancelled"])
async def test_failed_recovery_before_user_persistence_can_restart_bound_successor(tmp_path, state):
    store = SQLiteSessionStore(tmp_path / "retry.db")
    receipt = await store.retry_submission("B", "C", "new")
    sid = receipt["session_id"]
    first = await store.begin_turn(sid, submission_id="C")
    await store.transition_turn(first["id"], state, expected_status="running")
    assert await store.retry_submission("B", "C", "new", sid) == receipt
    second = await store.begin_turn(sid, submission_id="C")
    assert second["id"] != first["id"]
    user = await store.add_message(
        sid,
        "user",
        "Preserved words",
        metadata={"client_submission_id": "C", "turn_id": second["id"]},
    )
    await store.transition_turn(second["id"], "completed", expected_status="running")
    replay = await store.retry_submission("B", "C", "new", sid)
    assert replay["status"] == "admitted"
    assert replay["turn"]["id"] == second["id"]
    assert [row["id"] for row in await store.get_messages(sid)] == [user]


async def test_recovery_cannot_claim_an_unrelated_reserved_successor(tmp_path):
    store = SQLiteSessionStore(tmp_path / "retry.db")
    sid = await store.reserve_submission("C", "existing")
    with pytest.raises(RuntimeError, match="replacement ID is already in use"):
        await store.retry_submission("B", "C", "new", sid)
    assert await store.reserve_submission("C", "existing", sid) == sid
    # The failed recovery transaction must not claim B or its causal chain.
    receipt = await store.retry_submission("B", "D", "new", sid)
    assert receipt == {"status": "reserved", "session_id": sid, "submission_id": "D"}
    assert await store.get_messages(sid) == []


async def test_recovery_cannot_join_submissions_from_different_conversations(tmp_path):
    store = SQLiteSessionStore(tmp_path / "retry.db")
    first = await store.reserve_submission("B", "old")
    second = await store.reserve_submission("A", "other")
    with pytest.raises(RuntimeError, match="different conversations"):
        await store.retry_submission("B", "C", "new", predecessor_id="A")
    assert await store.reserve_submission("B", "old", first) == first
    assert await store.reserve_submission("A", "other", second) == second
    assert await store.get_messages(first) == await store.get_messages(second) == []


@pytest.mark.parametrize("superseded", ["B", "A"])
async def test_recovery_refuses_an_edit_that_already_lost_to_another_wording(tmp_path, superseded):
    store = SQLiteSessionStore(tmp_path / "retry.db")
    sid = await store.reserve_submission(superseded, "old")
    await store.replace_submission(superseded, "D", "different wording", sid)
    error = (
        "superseded by another request" if superseded == "B" else "superseded by another wording"
    )
    with pytest.raises(RuntimeError, match=error):
        await store.retry_submission(
            "B",
            "C",
            "new",
            sid,
            predecessor_id="A" if superseded == "A" else None,
        )
    assert await store.reserve_submission("D", "different wording", sid) == sid
    assert await store.get_messages(sid) == []
    with sqlite3.connect(store.db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM submission_recoveries").fetchone()[0] == 0


async def test_recovery_does_not_create_a_successor_in_a_missing_conversation(tmp_path):
    store = SQLiteSessionStore(tmp_path / "retry.db")
    with pytest.raises(RuntimeError, match="Restore the original conversation"):
        await store.retry_submission("B", "C", "new", "missing-conversation")
    assert await store.list_sessions() == []


async def test_never_sent_recovery_cannot_use_another_workspaces_conversation(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    from deeptutor.multi_user import paths as context

    scope = {"id": "one"}
    monkeypatch.setattr(
        context, "get_workspace_scope", lambda: SimpleNamespace(workspace_id=scope["id"])
    )
    store = SQLiteSessionStore(tmp_path / "retry.db")
    sid = await store.reserve_submission("A", "old")
    scope["id"] = "two"
    with pytest.raises(RuntimeError, match="conversation belongs to another workspace"):
        await store.retry_submission("B", "C", "new", sid)
    assert await store.get_messages(sid) == []
    scope["id"] = "one"
    assert await store.reserve_submission("A", "old", sid) == sid
