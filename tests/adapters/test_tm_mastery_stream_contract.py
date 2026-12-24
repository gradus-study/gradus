"""Post-done draining and response media-type contract tests."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from deeptutor.access.account import reset_current_user, set_current_user
from deeptutor.adapters.tm_service.capability import TmMasteryCapability
from deeptutor.adapters.tm_service.errors import TmServiceError
from deeptutor.core.context import TurnRuntimeContext, UnifiedContext
from deeptutor.core.stream import StreamEvent, StreamEventType
from deeptutor.multi_user.models import CurrentUser, UserScope
from tests.adapters.tm_service_stub import SYNTHETIC_TOKEN, TmServiceStub

pytestmark = pytest.mark.usefixtures("no_turn_attachments")


class _RecordingStream:
    def __init__(self) -> None:
        self.events: list[StreamEvent] = []

    async def emit(self, event: StreamEvent) -> None:
        self.events.append(event)


def _user() -> CurrentUser:
    from tests.account_fixtures import persist_account

    return persist_account(
        CurrentUser(
            id="stream-contract-user",
            username="stream-contract-user",
            role="student",
            scope=UserScope(
                kind="user",
                user_id="stream-contract-user",
                root=Path("/tmp/deeptutor-tm-stream-contract"),
            ),
        )
    )


def _context(mode: str) -> UnifiedContext:
    return UnifiedContext(
        session_id="stream-contract-session",
        user_message="check the stream contract",
        conversation_history=[],
        active_capability="tm_mastery",
        knowledge_bases=[],
        config_overrides={"stub_mode": mode},
        language="en",
        runtime=TurnRuntimeContext(turn_id="stream-contract-turn"),
        metadata={"turn_id": "stream-contract-turn", "mastery_mode": True},
    )


def _configure(monkeypatch: pytest.MonkeyPatch, stub: TmServiceStub) -> None:
    monkeypatch.setenv("TM_SERVICE_URL", stub.url)
    monkeypatch.setenv("TM_SERVICE_TOKEN", SYNTHETIC_TOKEN)
    monkeypatch.setenv("TM_SERVICE_READ_TIMEOUT_SECONDS", "2")
    monkeypatch.setenv("TM_SERVICE_TURN_TIMEOUT_SECONDS", "10")


async def _run(
    mode: str,
    stream: _RecordingStream | None = None,
) -> _RecordingStream:
    stream = stream or _RecordingStream()
    token = set_current_user(_user())
    try:
        await TmMasteryCapability().run(_context(mode), stream)
    finally:
        reset_current_user(token)
    return stream


@pytest.mark.asyncio
async def test_events_after_done_are_drained_counted_and_logged_without_content(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING)
    with TmServiceStub() as stub:
        _configure(monkeypatch, stub)
        stream = await _run("events_after_done")

    assert [event.content for event in stream.events if event.type == StreamEventType.CONTENT] == [
        "visible"
    ]
    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.name == "deeptutor.adapters.tm_service.capability"
        and record.levelno == logging.WARNING
    ]
    assert len(warnings) == 1
    assert "2" in warnings[0]
    assert "hidden-after-done" not in caplog.text
    assert "hidden status" not in caplog.text


@pytest.mark.asyncio
async def test_wrong_content_type_fails_before_body_parsing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with TmServiceStub() as stub:
        _configure(monkeypatch, stub)
        stream = _RecordingStream()
        with pytest.raises(TmServiceError) as exc_info:
            await _run("bad_content_type", stream)

    assert exc_info.value.error_code == "tm_service_protocol"
    assert exc_info.value.partial_response is False
    assert [event for event in stream.events if event.type == StreamEventType.CONTENT] == []
    assert "text/plain" not in str(exc_info.value)


@pytest.mark.asyncio
async def test_ndjson_content_type_with_charset_is_accepted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with TmServiceStub() as stub:
        _configure(monkeypatch, stub)
        stream = await _run("ndjson_charset")

    assert [event.content for event in stream.events if event.type == StreamEventType.CONTENT] == [
        "charset accepted"
    ]
