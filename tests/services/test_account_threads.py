"""Stored identity survives the production synchronous/async worker bridges."""

import pytest

from deeptutor.access.account import account_context, current_principal, get_current_user_or_none

pytestmark = pytest.mark.no_account


@pytest.mark.asyncio
async def test_ocr_worker_bridge_keeps_account(make_user, monkeypatch):
    user = make_user("worker-owner")

    with account_context(user.id):
        from deeptutor.services.ocr_incremental import service

        monkeypatch.setattr(service, "_inflight", None)
        result = await service._in_executor(lambda: current_principal().user_id)
        assert result == user.id
    assert get_current_user_or_none() is None
