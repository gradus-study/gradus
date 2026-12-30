# Modified by the Gradus project, 2026.
"""The public SDK returns JSON-compatible capability availability contracts."""

import importlib.util
import json

import pytest

from deeptutor.app import DeepTutorApp


def test_single_capability_contract_serializes_availability() -> None:
    contract = DeepTutorApp().get_capability_contract("chat")

    assert contract["name"] == "chat"
    assert contract["availability"] == {
        "name": "chat",
        "available": True,
        "install_hint": "",
    }
    assert json.loads(json.dumps(contract))["availability"] == contract["availability"]


@pytest.mark.asyncio
async def test_facade_turn_lifecycle_uses_the_default_content_scope(monkeypatch, make_user) -> None:
    class Turns:
        async def start_turn(self, payload):
            assert payload["workspace_id"] == ""
            return {}, {"id": "turn-1"}

        async def subscribe_turn(self, turn_id, after_seq=0):
            assert (turn_id, after_seq) == ("turn-1", 3)
            yield {"type": "content"}

        async def cancel_turn(self, turn_id):
            return turn_id == "turn-1"

        async def submit_user_reply(self, turn_id, *, text, answers):
            return (turn_id, text, answers) == ("turn-1", "answer", None)

    class Capabilities:
        def get_manifests(self):
            return [{"name": "chat", "cli_aliases": []}]

    class Container:
        turns = Turns()
        capability_registry = Capabilities()

        async def start(self):
            return None

    monkeypatch.setattr("deeptutor.app.facade.get_application_container", lambda: Container())
    user = make_user("facade-user")
    from deeptutor.app import DeepTutorApp

    with pytest.raises(ValueError, match="Explicit content workspaces"):
        DeepTutorApp(workspace_id="retired")
    app = DeepTutorApp(account_id=user.id)
    _, turn = await app.start_turn({"content": "hello"})
    assert turn["id"] == "turn-1"
    assert [item async for item in app.stream_turn("turn-1", after_seq=3)] == [
        {"type": "content"}
    ]
    assert await app.cancel_turn("turn-1") is True
    assert await app.submit_user_reply("turn-1", text="answer") is True
