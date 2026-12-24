"""Scheduling and account/workspace coverage for chat attachment cleanup."""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest


@pytest.mark.asyncio
async def test_cleanup_scheduler_runs_first_sweep_and_continues_after_error(monkeypatch):
    import asyncio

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
    def workspace_context(workspace_id):
        yield workspace_id

    monkeypatch.setattr("deeptutor.access.account.registered_users", lambda: users)
    monkeypatch.setattr("deeptutor.access.account.account_context", account_context)
    monkeypatch.setattr(
        "deeptutor.services.workspace.get_content_workspace_service",
        lambda: SimpleNamespace(
            registered_workspace_rows=lambda: bindings["user-a" if len(visited) < 2 else "user-b"]
        ),
    )
    monkeypatch.setattr("deeptutor.services.workspace.context.workspace_context", workspace_context)

    async def cleanup():
        visited.append("cleanup")
        return 1

    monkeypatch.setattr(
        "deeptutor.services.rag.attachments.cleanup_inactive_attachment_products",
        cleanup,
    )
    assert await attachment_cleanup.cleanup_all_accounts() == 4
    assert len(visited) == 4

    calls = 0
    second_sweep = asyncio.Event()
    original_sleep = asyncio.sleep

    async def runner():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("one sweep failed")
        second_sweep.set()
        return 0

    async def fast_sleep(_delay):
        await original_sleep(0)

    monkeypatch.setattr(attachment_cleanup.asyncio, "sleep", fast_sleep)
    service = attachment_cleanup.AttachmentCleanupService(runner=runner, interval_s=30)
    await service.start()
    try:
        await asyncio.wait_for(second_sweep.wait(), timeout=1)
    finally:
        await service.stop()
    assert calls >= 2
