# Modified by the Gradus project, 2026.
"""Session details keep bounded answer previews and redact provider-only metadata."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from deeptutor.api.routers import sessions as sessions_router
from deeptutor.services.session.event_preview import MAX_LEGACY_EVENT_PAYLOAD_CHARS
from deeptutor.services.session.sqlite_store import SQLiteSessionStore

Load = Callable[..., list[dict[str, Any]]]


@pytest.fixture
def load(tmp_path, monkeypatch: pytest.MonkeyPatch) -> Load:
    """Store the given messages, open the conversation, and return the messages it shows."""
    store = SQLiteSessionStore(tmp_path / "chat.db")
    monkeypatch.setattr(sessions_router, "get_session_store", lambda: store)
    app = FastAPI()
    app.include_router(sessions_router.router, prefix="/api/sessions")

    async def save(messages: tuple[dict[str, Any], ...]) -> str:
        session = await store.ensure_session(None)
        for message in messages:
            await store.add_message(session["id"], content="text", **message)
        return session["id"]

    def open_conversation(*messages: dict[str, Any]) -> list[dict[str, Any]]:
        session_id = asyncio.run(save(messages))
        with TestClient(app) as client:
            response = client.get(f"/api/sessions/{session_id}")
        assert response.status_code == 200
        return response.json()["messages"]

    return open_conversation


def test_truncates_oversized_tool_result_content(load: Load) -> None:
    limit = MAX_LEGACY_EVENT_PAYLOAD_CHARS
    text = "x" * limit + "y" * 100

    [message] = load({"role": "assistant", "events": [{"type": "tool_result", "content": text}]})

    [event] = message["events"]
    assert event["content"] == "x" * limit + "...[truncated]"


def test_keeps_a_tool_result_of_exactly_the_limit(load: Load) -> None:
    limit = MAX_LEGACY_EVENT_PAYLOAD_CHARS
    [message] = load(
        {"role": "assistant", "events": [{"type": "tool_result", "content": "x" * limit}]}
    )

    assert message["events"] == [{"type": "tool_result", "content": "x" * limit}]


def test_truncates_nested_tool_metadata_fields(load: Load) -> None:
    limit = MAX_LEGACY_EVENT_PAYLOAD_CHARS
    big = "x" * (limit + 1)

    [message] = load(
        {
            "role": "assistant",
            "events": [
                {
                    "type": "tool_result",
                    "content": "short",
                    "metadata": {"tool_metadata": {"content": big, "answer": big}},
                }
            ],
        }
    )

    [event] = message["events"]
    assert event["metadata"]["tool_metadata"] == {
        "content": "x" * limit + "...[truncated]",
        "answer": "x" * limit + "...[truncated]",
    }
    # Untouched short top-level content stays intact.
    assert event["content"] == "short"


def test_an_answer_shows_its_tool_rows_and_not_its_thinking(load: Load) -> None:
    [message] = load(
        {
            "role": "assistant",
            "events": [
                {"type": "tool_result", "content": "tiny"},
                {"type": "thinking", "content": "x" * (MAX_LEGACY_EVENT_PAYLOAD_CHARS + 5)},
                {"type": "observation", "content": "seen"},
            ],
        }
    )

    assert message["events"] == [{"type": "tool_result", "content": "tiny"}]
    assert message["trace"]["truncated"] is True


def test_redacts_private_provider_response_state(load: Load) -> None:
    [message] = load(
        {
            "role": "assistant",
            "metadata": {
                "provider_response_state": {"reasoning_content": "private"},
                "request_snapshot": {"content": "question"},
            },
        }
    )

    assert message["metadata"] == {"request_snapshot": {"content": "question"}}


@pytest.mark.parametrize("role", ["user", "assistant"])
@pytest.mark.parametrize(
    ("stored", "shown"),
    [
        pytest.param({}, [], id="no events"),
        pytest.param({"events": None}, [], id="none"),
        pytest.param({"events": "not-a-list"}, "not-a-list", id="not a list"),
        pytest.param({"events": 7}, 7, id="a number"),
        pytest.param(
            {"events": [{"type": "tool_result"}]}, [{"type": "tool_result"}], id="no content"
        ),
    ],
)
def test_malformed_events_do_not_stop_the_conversation_from_opening(
    load: Load, role: str, stored: dict[str, Any], shown: Any
) -> None:
    [damaged, intact] = load({"role": role, **stored}, {"role": "user"})

    assert damaged["events"] == shown
    assert intact["content"] == "text"


@pytest.mark.parametrize(
    ("role", "shown"),
    [
        pytest.param("user", [{"type": "tool_result"}], id="other message"),
        pytest.param(
            "assistant",
            [{"type": "tool_result"}],
            id="answer",
        ),
    ],
)
def test_an_event_that_is_no_object_does_not_stop_the_conversation_from_opening(
    load: Load, role: str, shown: list[Any]
) -> None:
    [damaged, intact] = load(
        {"role": role, "events": ["not-a-dict", {"type": "tool_result"}]}, {"role": "user"}
    )

    assert damaged["events"] == shown
    assert intact["content"] == "text"
