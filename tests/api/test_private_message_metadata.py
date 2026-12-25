"""What only models may read never leaves through an HTTP route that reads conversations."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from collections.abc import Iterator
import re
from typing import Any

from fastapi.testclient import TestClient
import pytest

from deeptutor.api.main import app
from deeptutor.api.routers import auth
from deeptutor.services.auth import TokenPayload
from deeptutor.services.session import get_session_store
from deeptutor.services.session.ports import TURN_POINTS_METADATA_KEY

ANSWER = "the visible answer"
#: One mark for each private part of a stored answer.
PRIVATE = {
    TURN_POINTS_METADATA_KEY: {
        "schema": "tm.turn_points.v2",
        "points": [{"gist": "PRIVATE-points"}],
    },
    "tm_turn_focus": {"kp_id": "kp", "relation": "teach", "summary": "PRIVATE-focus"},
    "model_turn": {"version": 1, "messages": [{"role": "user", "content": "PRIVATE-model-turn"}]},
    "provider_response_state": {"reasoning_content": "PRIVATE-reasoning"},
}


def read_routes() -> Iterator[tuple[str, list[dict[str, Any]]]]:
    """Every documented GET path of the whole app, with its parameters."""
    for path, methods in app.openapi()["paths"].items():
        if "get" in methods:
            yield path, methods["get"].get("parameters", [])


@pytest.fixture
def conversation() -> dict[str, str]:
    """A stored exchange whose answer carries every private part."""

    async def store() -> dict[str, str]:
        sessions = get_session_store()
        session = await sessions.create_session("Lesson")
        turn = await sessions.create_turn(session["id"], capability="tm_mastery")
        question = await sessions.add_message(session["id"], "user", "a question")
        answer = await sessions.add_message(
            session["id"],
            "assistant",
            ANSWER,
            capability="tm_mastery",
            metadata={"turn_id": turn["id"], **PRIVATE},
            parent_message_id=question,
        )
        await sessions.link_turn_message(turn["id"], answer)
        return {"session": session["id"], "turn": turn["id"], "message": str(answer)}

    return asyncio.run(store())


def test_no_read_route_returns_private_message_metadata(
    conversation: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        auth,
        "decode_token",
        lambda _token: TokenPayload(username="test-admin", role="admin", user_id="test-admin"),
    )
    monkeypatch.setattr("deeptutor.access.streams.bind_session", lambda *_args: None)
    client = TestClient(app, raise_server_exceptions=False, headers={"Authorization": "Bearer t"})

    def value(name: str) -> str:
        # Routes name a conversation in several ways (session_id, entry_id, …), so it is the default.
        return next(
            (conversation[k] for k in ("message", "turn") if k in name), conversation["session"]
        )

    showed_the_answer = set()
    for path, parameters in read_routes():
        url = re.sub(r"{(\w+)}", lambda found: value(found[1]), path)
        query = {
            p["name"]: value(p["name"])
            for p in parameters
            if p["in"] == "query" and p.get("required")
        }
        body = client.get(url, params=query).text
        assert "PRIVATE-" not in body, path
        if ANSWER in body:
            showed_the_answer.add(path)
    # Without these the walk would prove nothing.
    assert {"/api/sessions/{session_id}", "/api/dashboard/{entry_id}"} <= showed_the_answer
