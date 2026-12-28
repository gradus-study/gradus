"""A failed turn is shown and stored by kind, never with the exception's text."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import pytest

from deeptutor.services.llm.exceptions import LLMAPIError
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from deeptutor.services.session.turn_runtime import TurnRuntimeManager
from tests.services.session.runtime_test_helpers import _configure_runtime
from tests.services.session.runtime_test_helpers import turn_application_service

_PAYLOAD = {
    "type": "start_turn",
    "tools": [],
    "knowledge_bases": [],
    "attachments": [],
    "language": "zh",
    "capability": "chat",
    "content": "hello",
}


@pytest.fixture
def runtime(monkeypatch, tmp_path, casdoor_models) -> TurnRuntimeManager:
    _configure_runtime(monkeypatch, {}, tmp_path)
    monkeypatch.setattr(
        "deeptutor.services.settings.interface_settings.get_turn_response_language", lambda: "zh"
    )
    return TurnRuntimeManager(SQLiteSessionStore(tmp_path / "chat.db"))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "shown"),
    [
        (
            LLMAPIError("rate limit at http://10.0.0.7:8080", status_code=429),
            "模型服务正在限制请求频率，请稍后重试。",
        ),
        (OSError(13, "Permission denied", "/srv/data/x"), "服务器出错了，请重试。（编号："),
    ],
)
async def test_a_crashed_turn_shows_and_stores_the_kind(runtime, monkeypatch, error, shown) -> None:
    class Broken:
        async def handle(self, _context):
            raise error
            yield

    monkeypatch.setattr("deeptutor.runtime.orchestrator.ChatOrchestrator", Broken)
    _session, turn = await runtime.start_turn(dict(_PAYLOAD))
    service = turn_application_service(runtime)
    events = [event async for event in service.subscribe_turn(turn["id"], after_seq=0)]
    failure = next(event for event in events if event["type"] == "error")
    stored = await runtime.store.get_turn(turn["id"])
    assert failure["content"].startswith(shown)
    assert stored["error"] == failure["content"]
    assert failure["metadata"]["error_code"] == stored["failure_code"] == "internal_error"
    assert failure["metadata"]["retryable"] is True


@pytest.mark.asyncio
async def test_a_first_message_that_begins_then_fails_keeps_the_conversation_and_turn(
    runtime, monkeypatch
) -> None:
    from deeptutor.services.workspace import activity

    def broken(*args, **kwargs):
        raise OSError(13, "Permission denied", "/srv/data/x")

    session_ids: list[str] = []
    turn_ids: list[str] = []
    begin = runtime.store.begin_turn

    async def spy(session_id, *args, **kwargs):
        turn = await begin(session_id, *args, **kwargs)
        session_ids.append(session_id)
        turn_ids.append(turn["id"])
        monkeypatch.setattr(activity, "acquire_activity", broken)
        return turn

    monkeypatch.setattr(runtime.store, "begin_turn", spy)
    with pytest.raises(OSError):
        await runtime.start_turn(dict(_PAYLOAD))

    assert await runtime.store.get_session(session_ids[0]) is not None
    stored = await runtime.store.get_turn(turn_ids[0])
    assert stored is not None
    assert stored["error"].startswith("服务器出错了，请重试。（编号：")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "stored"),
    [
        (OSError(13, "Permission denied", "/srv/data/x"), "服务器出错了，请重试。（编号："),
        (RuntimeError("This conversation is busy."), "This conversation is busy."),
    ],
)
async def test_a_rejected_turn_does_not_store_the_exception_text(
    runtime, monkeypatch, error, stored
) -> None:
    from deeptutor.services.workspace import activity

    real = activity.acquire_activity

    def broken(*args, **kwargs):
        raise error

    turns: list[str] = []
    begin = runtime.store.begin_turn

    async def spy(*args, **kwargs):
        turn = await begin(*args, **kwargs)
        turns.append(turn["id"])
        monkeypatch.setattr(activity, "acquire_activity", broken)
        return turn

    monkeypatch.setattr(runtime.store, "begin_turn", spy)
    with pytest.raises(type(error)):
        await runtime.start_turn(dict(_PAYLOAD))
    monkeypatch.setattr(activity, "acquire_activity", real)
    turn = await runtime.store.get_turn(turns[0])
    assert turn["error"].startswith(stored)
    assert "/srv" not in turn["error"]
