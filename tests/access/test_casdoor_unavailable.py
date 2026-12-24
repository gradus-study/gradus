"""The public facade denies every entry point when Casdoor cannot be reached."""

import asyncio

import httpx
import pytest

from deeptutor.access import entry
from deeptutor.access.account import Principal
from deeptutor.access.casdoor_backend import CasdoorBackend
from deeptutor.access.casdoor_client import CasdoorClient, Config


def test_casdoor_unreachable_denies_sync_and_async(monkeypatch):
    def unreachable(request):
        raise httpx.ConnectError("Casdoor unreachable", request=request)

    transport = httpx.MockTransport(unreachable)
    client = CasdoorClient(
        Config("http://casdoor.test", "gradus", "app", "id", "secret", "gradus/model-gradus"),
        transport=transport, async_transport=transport,
    )
    monkeypatch.setattr(
        entry, "_CASDOOR_BACKEND",
        CasdoorBackend(client, account_reader=lambda _: "operator"),
    )
    principal = Principal("operator-id", "operator")
    resource = entry.Resource(entry.ResourceType.system, "*")
    assert not entry.check(principal, entry.Action.manage, resource).allowed
    assert entry.list_visible(principal, entry.ResourceType.tool) == frozenset()
    with pytest.raises(entry.Forbidden):
        entry.require(principal, entry.Action.manage, resource)

    async def verify():
        assert not (await entry.acheck(principal, entry.Action.manage, resource)).allowed
        assert await entry.alist_visible(principal, entry.ResourceType.tool) == frozenset()
        with pytest.raises(entry.Forbidden):
            await entry.arequire(principal, entry.Action.manage, resource)
        await client.aclose()

    asyncio.run(verify())
    client.close()
