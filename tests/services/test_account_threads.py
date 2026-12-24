"""Stored identity survives the production synchronous/async worker bridges."""

import pytest

from deeptutor.access.account import account_context, current_principal, get_current_user_or_none

pytestmark = pytest.mark.no_account


@pytest.mark.asyncio
@pytest.mark.parametrize("bridge", ["embedding", "ocr", "course"])
async def test_worker_bridges_keep_account(bridge, make_user, monkeypatch):
    user = make_user("worker-owner")

    async def principal(*_args):
        return current_principal().user_id

    with account_context(user.id):
        if bridge == "embedding":
            from deeptutor.services.embedding.client import EmbeddingClient

            client = object.__new__(EmbeddingClient)
            monkeypatch.setattr(client, "embed", principal)
            result = client.embed_sync(["input"])
        elif bridge == "ocr":
            from deeptutor.services.ocr_incremental import service

            monkeypatch.setattr(service, "_inflight", None)
            result = await service._in_executor(lambda: current_principal().user_id)
        else:
            from scripts.course_upgrade import CourseUpgradeCli

            result = CourseUpgradeCli.run_coroutine(principal())
        assert result == user.id
    assert get_current_user_or_none() is None
