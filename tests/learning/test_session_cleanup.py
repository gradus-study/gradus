"""Event cleanup keeps the existing detach semantics and durable replay behavior."""

from dataclasses import replace

import pytest

from deeptutor.access.account import get_current_user
from deeptutor.learning.session_cleanup import AcademicSessionCleanup
from deeptutor.learning.storage import LearningStore
from deeptutor.services.session.deletion_outbox import deleted_event
from deeptutor.services.session.events import SessionScope
from deeptutor.services.workspace.context import current_workspace_id
from tests.learning.test_application_atomicity import snapshot


def test_event_cleanup_matches_detach_and_replay_is_a_noop(tmp_path):
    old = LearningStore(tmp_path / "old")
    new = LearningStore(tmp_path / "new")
    for store in (old, new):
        store.bind_session("shared", "deleted", owns_path=True)
        store.bind_session("shared", "survivor")
        store.bind_session("scratch", "deleted", owns_path=True)
        store.bind_session("explicit", "deleted")
    # Deterministic fixture payloads; only wall-clock fields differ between stores.
    old.detach_session(user_id=get_current_user().id, workspace_id=current_workspace_id(), session_id="deleted")
    scope = SessionScope("learner", "workspace")
    cleanup = AcademicSessionCleanup(scope, lambda: new)
    event = deleted_event(scope, "deleted")
    cleanup(event)
    for path in ("shared", "explicit"):
        assert new.exists(path) == old.exists(path)
        assert new.list_session_ids(path) == old.list_session_ids(path)
    assert not new.exists("scratch")
    before = snapshot(new)
    cleanup(event)
    cleanup(replace(event, event_id="different-event-for-same-session"))
    assert snapshot(new) == before
    with pytest.raises(ValueError, match="Conflicting"):
        cleanup(replace(event, session_id="survivor"))


def test_failed_cleanup_has_no_receipt_and_can_be_retried(tmp_path, monkeypatch):
    store = LearningStore(tmp_path)
    store.bind_session("scratch", "s", owns_path=True)
    event = deleted_event(SessionScope("u", "w"), "s")
    cleanup = AcademicSessionCleanup(SessionScope("u", "w"), lambda: store)
    original = store._application.abandon_for_deleted_session

    def fail(_sid):
        raise RuntimeError("academic store unavailable")

    from deeptutor.learning.application import LearningApplication

    with monkeypatch.context() as patch:
        patch.setattr(
            LearningApplication, "abandon_for_deleted_session", lambda _self, sid: fail(sid)
        )
        with pytest.raises(RuntimeError, match="academic store unavailable"):
            cleanup(event)
    cleanup(event)
    assert not store.exists("scratch")
    assert callable(original)


def test_two_workspaces_with_overlapping_ids_are_isolated(tmp_path):
    one, two = (LearningStore(tmp_path / name) for name in ("one", "two"))
    for store in (one, two):
        store.bind_session("scratch", "same", owns_path=True)
    scope = SessionScope("u", "one")
    cleanup = AcademicSessionCleanup(scope, lambda: one)
    cleanup(deleted_event(scope, "same"))
    assert not one.exists("scratch") and two.exists("scratch")
    with pytest.raises(ValueError, match="Foreign"):
        cleanup(deleted_event(SessionScope("u", "two"), "same"))
