"""Stateful redaction tests for streamed tm-service content."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from deeptutor.access.account import reset_current_user, set_current_user
from deeptutor.adapters.tm_service.capability import TmMasteryCapability
from deeptutor.core.context import TurnRuntimeContext, UnifiedContext
from deeptutor.core.stream import StreamEvent, StreamEventType
from deeptutor.multi_user.models import CurrentUser, UserScope
from tests.adapters.tm_service_stub import SYNTHETIC_TOKEN, TmServiceStub

pytestmark = pytest.mark.usefixtures("no_turn_attachments")

if TYPE_CHECKING:
    from deeptutor.adapters.tm_service.redaction import StreamingTokenRedactor


class _RecordingStream:
    def __init__(self) -> None:
        self.events: list[StreamEvent] = []

    async def emit(self, event: StreamEvent) -> None:
        self.events.append(event)


def _chunks(text: str, count: int) -> list[str]:
    if count == 1:
        return list(text)
    size, remainder = divmod(len(text), count)
    chunks: list[str] = []
    offset = 0
    for index in range(count):
        width = size + (1 if index < remainder else 0)
        chunks.append(text[offset : offset + width])
        offset += width
    return [chunk for chunk in chunks if chunk]


def _redact(chunks: Iterable[str], token: str) -> tuple[list[str], StreamingTokenRedactor]:
    from deeptutor.adapters.tm_service.redaction import StreamingTokenRedactor

    redactor = StreamingTokenRedactor(token)
    emitted = [redacted for chunk in chunks if (redacted := redactor.feed(chunk))]
    flushed = redactor.flush()
    if flushed:
        emitted.append(flushed)
    return emitted, redactor


def _assert_no_token_across_boundaries(chunks: list[str], token: str) -> None:
    window = max(1, len(token) - 1)
    for left, right in zip(chunks, chunks[1:]):
        assert token not in left[-window:] + right[:window]


@pytest.mark.parametrize("part_count", [2, 3, 1])
def test_token_split_across_two_three_or_one_character_chunks(part_count: int) -> None:
    text = f"before:{SYNTHETIC_TOKEN}:after"
    emitted, _ = _redact(_chunks(text, part_count), SYNTHETIC_TOKEN)

    assert "".join(emitted) == text.replace(SYNTHETIC_TOKEN, "[redacted]")
    assert SYNTHETIC_TOKEN not in "".join(emitted)
    _assert_no_token_across_boundaries(emitted, SYNTHETIC_TOKEN)


def test_non_ascii_token_is_redacted_at_every_character_boundary() -> None:
    token = "秘密🔑令牌"
    text = f"甲{token}乙"
    emitted, _ = _redact(list(text), token)

    assert "".join(emitted) == "甲[redacted]乙"
    assert token not in "".join(emitted)
    _assert_no_token_across_boundaries(emitted, token)


def test_consecutive_tokens_and_tight_boundaries_are_redacted() -> None:
    token = "abc123"
    text = f"x{token}{token}y"
    emitted, _ = _redact(["xab", "c123a", "bc123", "y"], token)

    assert "".join(emitted) == "x[redacted][redacted]y"
    assert token not in "".join(emitted)
    _assert_no_token_across_boundaries(emitted, token)


def test_token_prefix_that_becomes_ordinary_text_is_emitted_without_loss() -> None:
    emitted, _ = _redact(["test-tok", "xyz"], "test-token")
    assert emitted == ["test-tokxyz"]


def test_ordinary_text_is_immediate_and_flush_is_empty() -> None:
    from deeptutor.adapters.tm_service.redaction import StreamingTokenRedactor

    redactor = StreamingTokenRedactor("test-token")
    assert redactor.feed("plain") == "plain"
    assert redactor.feed(" words") == " words"
    assert redactor.flush() == ""


def test_empty_token_is_passthrough() -> None:
    from deeptutor.adapters.tm_service.redaction import StreamingTokenRedactor

    redactor = StreamingTokenRedactor("")
    assert redactor.feed("a") == "a"
    assert redactor.feed("b") == "b"
    assert redactor.flush() == ""


def _user() -> CurrentUser:
    from tests.account_fixtures import persist_account

    return persist_account(
        CurrentUser(
            id="redaction-user",
            username="redaction-user",
            role="student",
            scope=UserScope(
                kind="user",
                user_id="redaction-user",
                root=Path("/tmp/deeptutor-tm-redaction"),
            ),
        )
    )


def _context(mode: str) -> UnifiedContext:
    return UnifiedContext(
        session_id="redaction-session",
        user_message="redact this",
        conversation_history=[],
        active_capability="tm_mastery",
        knowledge_bases=[],
        config_overrides={"stub_mode": mode},
        language="en",
        runtime=TurnRuntimeContext(turn_id="redaction-turn"),
        metadata={"turn_id": "redaction-turn", "mastery_mode": True},
    )


@pytest.mark.asyncio
async def test_capability_redacts_token_split_across_real_events(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with TmServiceStub() as stub:
        monkeypatch.setenv("TM_SERVICE_URL", stub.url)
        monkeypatch.setenv("TM_SERVICE_TOKEN", SYNTHETIC_TOKEN)
        monkeypatch.setenv("TM_SERVICE_READ_TIMEOUT_SECONDS", "2")
        monkeypatch.setenv("TM_SERVICE_TURN_TIMEOUT_SECONDS", "10")
        token = set_current_user(_user())
        stream = _RecordingStream()
        try:
            await TmMasteryCapability().run(_context("content_token_split"), stream)
        finally:
            reset_current_user(token)

    contents = [event.content for event in stream.events if event.type == StreamEventType.CONTENT]
    assert all(contents)
    assert "".join(contents) == (
        f"before:{SYNTHETIC_TOKEN}{SYNTHETIC_TOKEN}:after".replace(
            SYNTHETIC_TOKEN,
            "[redacted]",
        )
    )
    assert SYNTHETIC_TOKEN not in "".join(contents)
    _assert_no_token_across_boundaries(contents, SYNTHETIC_TOKEN)
