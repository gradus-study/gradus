# Modified by the Gradus project, 2026.
"""The SDK facade runs turns in the signed-in account's default content scope."""

import pytest


@pytest.mark.asyncio
async def test_facade_turn_lifecycle_uses_the_default_content_scope(monkeypatch, make_user) -> None:
    class Turns:
        async def start_turn(self, payload):
            assert payload["workspace_id"] == ""
            return {}, {"id": "turn-1"}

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
    assert await app.cancel_turn("turn-1") is True
    assert await app.submit_user_reply("turn-1", text="answer") is True
