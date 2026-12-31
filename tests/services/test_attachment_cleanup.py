"""Scheduling and account/workspace coverage for chat attachment cleanup."""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest


@pytest.mark.asyncio
async def test_cleanup_scheduler_runs_first_sweep_and_continues_after_error(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from deeptutor.services.rag import attachment_cleanup

    users = [SimpleNamespace(id="user-a"), SimpleNamespace(id="user-b")]
    bindings = {
        "user-a": [{"workspace_id": "workspace-a", "kind": "workspace"}],
        # Only a workspace can hold conversations.
        "user-b": [
            {"workspace_id": "workspace-b", "kind": "workspace"},
            {"workspace_id": "folder", "kind": "session"},
        ],
    }
    visited = []

    @contextmanager
    def account_context(user_id):
        yield user_id

    @contextmanager
    def workspace_context(workspace_id=""):
        yield workspace_id

    monkeypatch.setattr("deeptutor.access.account.registered_users", lambda: users)
    monkeypatch.setattr("deeptutor.access.account.account_context", account_context)
    monkeypatch.setattr(
        "deeptutor.services.session.workspace_runtime.get_content_workspace_service",
        lambda: SimpleNamespace(
            registered_workspace_rows=lambda: bindings["user-a" if len(visited) < 2 else "user-b"]
        ),
    )
    monkeypatch.setattr("deeptutor.multi_user.paths.workspace_context", workspace_context)

    async def cleanup():
        visited.append("cleanup")
        return 1

    monkeypatch.setattr(
        "deeptutor.services.rag.attachments.cleanup_inactive_attachment_products",
        cleanup,
    )
    assert await attachment_cleanup.cleanup_all_accounts() == 2
    assert len(visited) == 2

    calls = 0
    second_sweep = asyncio.Event()
    interval_started = asyncio.Event()
    continue_after_interval = asyncio.Event()

    async def runner():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("one sweep failed")
        second_sweep.set()
        return 0

    async def controlled_interval(_delay):
        interval_started.set()
        await continue_after_interval.wait()
        continue_after_interval.clear()

    monkeypatch.setattr(
        attachment_cleanup,
        "asyncio",
        SimpleNamespace(
            sleep=controlled_interval,
            create_task=asyncio.create_task,
            gather=asyncio.gather,
            CancelledError=asyncio.CancelledError,
        ),
    )
    service = attachment_cleanup.AttachmentCleanupService(runner=runner, interval_s=30)
    await service.start()
    try:
        await asyncio.wait_for(interval_started.wait(), timeout=1)
        continue_after_interval.set()
        await asyncio.wait_for(second_sweep.wait(), timeout=1)
    finally:
        continue_after_interval.set()
        await service.stop()
    assert calls >= 2


def test_attachment_activity_port_requires_installation_and_reads_activity(monkeypatch):
    from deeptutor.services.rag import attachment_activity

    monkeypatch.setattr(attachment_activity, "_lookup", None)
    with pytest.raises(RuntimeError, match="has not been installed"):
        attachment_activity.attachment_last_active_at("synthetic-session")

    attachment_activity.install_attachment_activity_lookup(
        lambda session_id: 123.5 if session_id == "synthetic-session" else None
    )
    assert attachment_activity.attachment_last_active_at("synthetic-session") == 123.5
    assert attachment_activity.attachment_last_active_at("missing-session") is None
