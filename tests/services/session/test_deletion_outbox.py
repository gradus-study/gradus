"""Deletion durability, independent acknowledgements, retention and scoped recovery."""

from __future__ import annotations

from dataclasses import replace
import sqlite3

import pytest

from deeptutor.services.session.deletion_outbox import deleted_event
from deeptutor.services.session.events import SessionEvent, SessionScope
from deeptutor.services.session.sqlite_store import SQLiteSessionStore


def _store(tmp_path, *, workspace="one"):
    return SQLiteSessionStore(
        tmp_path / f"{workspace}.db", session_scope=SessionScope("learner", workspace)
    )


def _subscribe(
    store, handler, *, subscriber="academic", references=None, enabled=True, operations=()
):
    box = store.deletions
    box.registry.subscribe(
        SessionEvent.deleted,
        handler,
        subscriber_id=subscriber,
        references=references,
        operations=operations,
    )
    box.set_consumer_enabled(subscriber_id=subscriber, enabled=enabled)


@pytest.mark.parametrize("purge", [False, True])
def test_failure_after_delete_rolls_back_transcript_and_outbox(tmp_path, purge):
    store = _store(tmp_path)
    store._create_session_sync(session_id="s")
    if purge:
        store._soft_delete_session_sync("s")
    with store._connect() as conn:
        conn.executescript("""
            CREATE TRIGGER forced_failure AFTER DELETE ON sessions BEGIN
                SELECT CASE WHEN (SELECT count(*) FROM session_deletion_outbox)=0
                    THEN RAISE(ABORT,'outbox was not enqueued first') END;
                SELECT RAISE(ABORT,'forced failure after delete');
            END;
        """)
    with pytest.raises(sqlite3.IntegrityError, match="forced failure after delete"):
        store.deletions.delete_session("s", recycled_only=purge)
    assert store._get_session_sync("s") is not None
    assert store.deletions.deleted_sessions().items == ()
    with store._connect() as conn:
        assert conn.execute("SELECT count(*) FROM session_deleted_ids").fetchone()[0] == 0


def test_delivery_retries_until_each_consumer_acknowledges(tmp_path):
    store = _store(tmp_path)
    clock = [100.0]
    store.deletions._clock = lambda: clock[0]
    effects = []
    attempts = []

    def failing(event):
        attempts.append(event)
        if len(attempts) < 3:
            raise RuntimeError("temporarily unavailable")
        effects.append(("second", event.session_id))

    _subscribe(store, lambda e: effects.append(("first", e.session_id)), subscriber="first")
    _subscribe(store, failing, subscriber="second")
    store._create_session_sync(session_id="s")
    assert store._delete_session_sync("s")
    assert effects == [("first", "s")]
    assert store.deletions.deliver_pending() == 0
    assert len(attempts) == 1  # persisted backoff prevents an immediate busy loop
    assert store.deletions.prune(before="9999", limit=10) == 0
    for _ in range(2):
        clock[0] += 300
        store.deletions.deliver_pending()
    assert attempts[0] == attempts[1] == attempts[2]
    assert effects == [("first", "s"), ("second", "s")]
    assert store.deletions.deliver_pending() == 0
    assert store.deletions.prune(before="9999", limit=10) == 1


def test_prune_skips_blocked_rows_and_limits_deletions_not_candidates(tmp_path, monkeypatch):
    store = _store(tmp_path)
    _subscribe(store, lambda _event: None, operations=("purge",))
    # More blocked rows than the prune limit precede both acknowledged and
    # inapplicable rows. They must survive without starving later candidates.
    store.deletions.before_delivery = lambda: None
    for sid in ("blocked-1", "blocked-2", "acked-1", "ordinary", "acked-2"):
        store._create_session_sync(session_id=sid)
        if sid == "ordinary":
            store._delete_session_sync(sid)
        else:
            store._soft_delete_session_sync(sid)
            store._hard_delete_session_sync(sid)
    for event in store.deletions.deleted_sessions().items:
        if event.session_id.startswith("acked"):
            store.deletions.acknowledge(event_id=event.event_id, subscriber_id="academic")

    def unexpected(*_args, **_kwargs):
        pytest.fail("Pruning must reuse its transaction for operation routing")

    monkeypatch.setattr(store.deletions, "_matches_operation", unexpected)
    assert store.deletions.prune(before="9999", limit=2) == 2
    assert [e.session_id for e in store.deletions.deleted_sessions().items] == [
        "blocked-1",
        "blocked-2",
        "acked-2",
    ]
    assert store.deletions.prune(before="9999", limit=2) == 1
    assert store.deletions.prune(before="9999", limit=2) == 0


def test_restart_delivers_pending_with_original_identity(tmp_path):
    first = _store(tmp_path)
    first._create_session_sync(session_id="s")
    first._delete_session_sync("s")
    event = first.deletions.deleted_sessions().items[0]
    restarted = _store(tmp_path)
    effects = []
    _subscribe(restarted, effects.append)
    assert restarted.deletions.deliver_pending() == 1
    assert effects == [event]
    assert not restarted._delete_session_sync("s")
    assert restarted.deletions.deliver_pending() == 0


def test_disabled_consumer_does_not_block_pruning_and_reenable_reconciles(tmp_path):
    store = _store(tmp_path)
    references = {"s", "recycled", "live"}
    effects = []

    def cleanup(event):
        effects.append(event.session_id)
        references.discard(event.session_id)

    _subscribe(
        store,
        cleanup,
        enabled=False,
        references=lambda after, limit: tuple(sorted(s for s in references if s > after)[:limit]),
    )
    for sid in references:
        store._create_session_sync(session_id=sid)
    store._soft_delete_session_sync("recycled")
    store._delete_session_sync("s")
    assert effects == []
    assert store.deletions.prune(before="9999") == 1
    assert store.deletions.deleted_sessions().items == ()
    store.deletions.set_consumer_enabled(subscriber_id="academic", enabled=True)
    assert effects == ["s"]
    assert references == {"live", "recycled"}


def test_failed_reenable_refuses_delivery_and_keeps_consumer_disabled(tmp_path):
    store = _store(tmp_path)

    def fail(_event):
        raise RuntimeError("reconciliation failed")

    _subscribe(store, fail, enabled=False, references=lambda after, _limit: () if after else ("s",))
    with pytest.raises(RuntimeError, match="reconciliation failed"):
        store.deletions.set_consumer_enabled(subscriber_id="academic", enabled=True)
    with store._connect() as conn:
        assert conn.execute("SELECT enabled FROM session_deletion_consumers").fetchone()[0] == 0


def test_reconciliation_obeys_retry_backoff_and_enabled_failure_blocks_pruning(tmp_path):
    store = _store(tmp_path)
    clock = [100.0]
    store.deletions._clock = lambda: clock[0]
    store._create_session_sync(session_id="s")
    store._delete_session_sync("s")
    attempts = []

    def cleanup(event):
        attempts.append(event)
        if len(attempts) == 1:
            raise RuntimeError("unavailable")

    _subscribe(store, cleanup, references=lambda after, _limit: () if after else ("s",))
    with pytest.raises(RuntimeError, match="unavailable"):
        store.deletions.reconcile(subscriber_id="academic")
    with pytest.raises(RuntimeError, match="not due"):
        store.deletions.reconcile(subscriber_id="academic")
    assert store.deletions.deliver_pending() == 0
    assert len(attempts) == 1
    assert store.deletions.prune(before="9999") == 0
    clock[0] += 300
    store.deletions.reconcile(subscriber_id="academic")
    assert len(attempts) == 2
    assert store.deletions.deliver_pending() == 0
    assert store.deletions.prune(before="9999") == 1


def test_scope_isolation_and_foreign_payload_rejected(tmp_path):
    one, two = _store(tmp_path), _store(tmp_path, workspace="two")
    calls = [[], []]
    for store, effects in zip((one, two), calls, strict=True):
        _subscribe(store, effects.append)
        store._create_session_sync(session_id="same-id")
    one._delete_session_sync("same-id")
    assert len(calls[0]) == 1 and calls[1] == []
    assert two._get_session_sync("same-id") is not None
    assert two.deletions.deleted_sessions().items == ()
    with pytest.raises(ValueError, match="Foreign"):
        two.deletions.registry.dispatch(SessionEvent.deleted, calls[0][0], subscriber_id="academic")
    with one._connect() as conn, pytest.raises(ValueError, match="Foreign"):
        one.deletions.record(conn, replace(calls[0][0], workspace_id="two"))


def test_purge_only_routing_survives_retention_and_reenable(tmp_path):
    store = _store(tmp_path)
    remaining = {"ordinary", "purged"}
    _subscribe(
        store,
        lambda e: remaining.discard(e.session_id),
        subscriber="task-board",
        enabled=False,
        operations=("purge",),
        references=lambda after, limit: tuple(sorted(s for s in remaining if s > after)[:limit]),
    )
    for sid in remaining:
        store._create_session_sync(session_id=sid)
    store._delete_session_sync("ordinary")
    assert not store._hard_delete_session_sync("purged")
    store._soft_delete_session_sync("purged")
    assert store._hard_delete_session_sync("purged")
    assert store.deletions.prune(before="9999") == 2
    store.deletions.set_consumer_enabled(subscriber_id="task-board", enabled=True)
    assert remaining == {"ordinary"}


def test_paging_and_bounds_and_permanent_id_reservation(tmp_path):
    store = _store(tmp_path)
    for sid in ("a", "b", "c"):
        store._create_session_sync(session_id=sid)
        store._delete_session_sync(sid)
    first = store.deletions.deleted_sessions(limit=2)
    second = store.deletions.deleted_sessions(cursor=first.next_cursor, limit=2)
    assert [e.session_id for e in (*first.items, *second.items)] == ["a", "b", "c"]
    assert second.next_cursor is None
    for limit in (0, 1001):
        with pytest.raises(ValueError):
            store.deletions.deleted_sessions(limit=limit)
    store.deletions.prune(before="9999")
    with pytest.raises(ValueError, match="cannot be reused"):
        store._create_session_sync(session_id="a")


def test_same_event_identity_replay_and_conflict(tmp_path):
    store = _store(tmp_path)
    event = deleted_event(store.deletions.scope, "s")
    with store._connect() as conn:
        store.deletions.record(conn, event)
        store.deletions.record(conn, event)
    assert store.deletions.deleted_sessions().items == (event,)
    with store._connect() as conn, pytest.raises(ValueError, match="Conflicting"):
        store.deletions.record(conn, replace(event, occurred_at="different"))


def test_deletion_context_binds_owner_mutation_and_notifies_only_after_commit(tmp_path):
    store = _store(tmp_path)
    store._create_session_sync(session_id="s")
    effects = []
    _subscribe(store, effects.append)
    event = deleted_event(store.deletions.scope, "s")
    with pytest.raises(ValueError, match="did not remove"):
        with store.deletions.deletion(event):
            pass
    assert store.deletions.deleted_sessions().items == ()
    with pytest.raises(RuntimeError, match="forced after delete"):
        with store.deletions.deletion(event):
            assert store._delete_session_sync("s")
            assert not effects
            raise RuntimeError("forced after delete")
    assert store._get_session_sync("s") is not None
    assert not store.deletions.deleted_sessions().items
    with store.deletions.deletion(event):
        assert store._delete_session_sync("s")
        assert not effects
    assert effects == [event]
