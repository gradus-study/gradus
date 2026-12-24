# Modified by the Gradus project, 2026.
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import HTTPException
import pytest

from deeptutor.api.routers import mastery_path as router


@pytest.mark.asyncio
async def test_path_mutation_answers_409_when_a_turn_cannot_be_stopped(monkeypatch):
    learning_store = SimpleNamespace(list_session_ids=lambda _book_id: ["session"])

    async def list_active_turns(session_id):
        if session_id == "session":
            return [{"id": "turn", "capability": "mastery_path"}]
        return []

    turns = SimpleNamespace(cancel_turn_and_wait=AsyncMock(return_value=False))
    monkeypatch.setattr(router, "LearningStore", lambda: learning_store)
    monkeypatch.setattr(
        "deeptutor.services.session.ports.session_reader",
        lambda: SimpleNamespace(list_active_turns=list_active_turns),
    )
    monkeypatch.setattr(router, "_turn_application_service", lambda: turns)

    with pytest.raises(HTTPException) as exc:
        await router._cancel_active_learning_turn("path")

    assert exc.value.status_code == 409
    turns.cancel_turn_and_wait.assert_awaited_once_with("turn")


@pytest.mark.asyncio
async def test_legacy_mastery_session_lookup_uses_application_cancellation(monkeypatch):
    learning_store = SimpleNamespace(list_session_ids=lambda _book_id: ["session"])

    async def list_active_turns(session_id):
        if session_id == "session":
            return [{"id": "turn", "capability": "mastery_path"}]
        return []

    session_store = SimpleNamespace(list_active_turns=list_active_turns)
    turns = SimpleNamespace(cancel_turn_and_wait=AsyncMock(return_value=True))
    monkeypatch.setattr(router, "LearningStore", lambda: learning_store)
    monkeypatch.setattr("deeptutor.services.session.ports.session_reader", lambda: session_store)
    monkeypatch.setattr(router, "_turn_application_service", lambda: turns)

    await router._cancel_active_learning_turn("path")

    turns.cancel_turn_and_wait.assert_awaited_once_with("turn")
