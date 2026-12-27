"""Wire-level tests for the tm_mastery capability.

Every capability assertion here drives the real ``TmMasteryCapability.run``
through the real ``TmServiceClient`` against the localhost NDJSON stub. No test
replaces the capability or the client with a mock.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from dataclasses import FrozenInstanceError
from importlib import import_module
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from deeptutor.access.account import reset_current_user, set_current_user
from deeptutor.adapters.tm_service.capability import TmMasteryCapability, build_turn_request
from deeptutor.adapters.tm_service.config import TmServiceSettings
from deeptutor.adapters.tm_service.errors import TmServiceError, sanitize_text
from deeptutor.core.context import TurnRuntimeContext, UnifiedContext
from deeptutor.core.stream import StreamEvent, StreamEventType
from deeptutor.multi_user.models import CurrentUser, UserScope
from deeptutor.runtime.orchestrator import ChatOrchestrator
from deeptutor.runtime.stream_bus import StreamBus
from tests.adapters.tm_service_stub import SYNTHETIC_TOKEN, StubRequest, TmServiceStub

pytestmark = pytest.mark.usefixtures("no_turn_attachments")

_ENV_KEYS = (
    "TM_SERVICE_URL",
    "TM_SERVICE_TOKEN",
    "TM_SERVICE_CONNECT_TIMEOUT_SECONDS",
    "TM_SERVICE_READ_TIMEOUT_SECONDS",
    "TM_SERVICE_TURN_TIMEOUT_SECONDS",
    "TM_SERVICE_MAX_EVENT_BYTES",
    "TM_SERVICE_MAX_EVENTS",
    "TM_SERVICE_MAX_ERROR_BYTES",
    "TM_SERVICE_ACCEPT_HANDOFF",
)


class RecordingStream:
    """Minimal StreamBusProtocol boundary used to observe emitted events."""

    def __init__(self) -> None:
        self.events: list[StreamEvent] = []
        self.emitted = asyncio.Event()

    async def emit(self, event: StreamEvent) -> None:
        self.events.append(event)
        self.emitted.set()

    def stage(self, name: str, *, source: str = ""):  # pragma: no cover - unused
        raise AssertionError("tm_mastery must only use stream.emit")


@pytest.fixture
def stub() -> TmServiceStub:
    with TmServiceStub() as server:
        yield server


@pytest.fixture(autouse=True)
def _patch_event_bus():
    mock_bus = MagicMock()
    mock_bus.publish = AsyncMock()
    with patch("deeptutor.runtime.orchestrator.get_event_bus", return_value=mock_bus):
        yield


def _configure_env(monkeypatch: pytest.MonkeyPatch, stub: TmServiceStub, **extra: str) -> None:
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("TM_SERVICE_URL", stub.url + "/")
    monkeypatch.setenv("TM_SERVICE_TOKEN", SYNTHETIC_TOKEN)
    monkeypatch.setenv("TM_SERVICE_READ_TIMEOUT_SECONDS", "2")
    monkeypatch.setenv("TM_SERVICE_TURN_TIMEOUT_SECONDS", "10")
    for key, value in extra.items():
        monkeypatch.setenv(key, value)


def _user(user_id: str = "user-a", role: str = "student") -> CurrentUser:
    from tests.account_fixtures import persist_account

    return persist_account(
        CurrentUser(
            id=user_id,
            username=user_id,
            role=role,  # type: ignore[arg-type]
            scope=UserScope(kind="user", user_id=user_id, root=Path("/tmp/deeptutor-tm-tests")),
        )
    )


def _context(
    *,
    mode: str = "ok",
    session_id: str = "session-1",
    turn_id: str = "turn-1",
    user_message: str = "current question",
    history: list[dict[str, Any]] | None = None,
    config_overrides: dict[str, Any] | None = None,
    knowledge_bases: list[str] | None = None,
    mastery: bool = True,
) -> UnifiedContext:
    overrides = {"stub_mode": mode}
    if config_overrides:
        overrides.update(config_overrides)
    metadata: dict[str, Any] = {
        "turn_id": turn_id,
        "mastery_mode": mastery,
        "mastery_path_id": "path-1",
        "mastery_session_mode": "study",
        "mastery_card_grade": {"card-1": "correct"},
        "mastery_card_skip": {"card-2": True},
        "mastery_card_answered": False,
    }
    return UnifiedContext(
        session_id=session_id,
        user_message=user_message,
        conversation_history=history
        if history is not None
        else [
            {"role": "system", "content": "system summary"},
            {"role": "user", "content": "previous question"},
            {
                "role": "assistant",
                "content": "previous answer",
                "_provider_response_state": {"x": 1},
            },
        ],
        active_capability="tm_mastery",
        knowledge_bases=knowledge_bases if knowledge_bases is not None else ["kb-a"],
        config_overrides=overrides,
        language="zh",
        runtime=TurnRuntimeContext(turn_id=turn_id),
        metadata=metadata,
    )


async def _run(
    context: UnifiedContext,
    *,
    user: CurrentUser | None = None,
) -> RecordingStream:
    token = set_current_user(user or _user())
    stream = RecordingStream()
    try:
        await TmMasteryCapability().run(context, stream)
    finally:
        reset_current_user(token)
    return stream


async def _wait_for(predicate, *, timeout: float = 2.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError("condition was not met in time")
        await asyncio.sleep(0.01)


def _first_request(stub: TmServiceStub) -> StubRequest:
    snapshot = stub.snapshot()
    assert snapshot, "stub received no request"
    return snapshot[0]


# ---------------------------------------------------------------------------
# Request mapping and authentication
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ok_turn_assembles_full_history_and_maps_events(monkeypatch, stub):
    _configure_env(monkeypatch, stub)
    context = _context(
        config_overrides={"temperature": 0.2},
        knowledge_bases=["kb-a", "kb-b"],
    )
    stream = await _run(context, user=_user("student-42", "student"))

    record = _first_request(stub)
    assert record.method == "POST"
    assert record.path == "/v1/turns"
    assert record.body_received is True
    assert record.headers["authorization"] == f"Bearer {SYNTHETIC_TOKEN}"
    assert record.headers["accept"] == "application/x-ndjson"
    assert record.headers["content-type"] == "application/json"
    assert SYNTHETIC_TOKEN.encode() not in record.raw_body

    body = record.body
    assert body["session_id"] == "session-1"
    assert body["turn_id"] == "turn-1"
    assert body["user"] == {"id": "student-42", "role": "student", "email": ""}
    assert body["messages"] == [
        {"role": "system", "content": "system summary"},
        {"role": "user", "content": "previous question"},
        {"role": "assistant", "content": "previous answer"},
        {"role": "user", "content": "current question"},
    ]
    assert (
        sum(1 for message in body["messages"] if message.get("content") == "current question") == 1
    )
    assert all(set(message) == {"role", "content"} for message in body["messages"])
    assert body["knowledge_bases"] == []
    assert body["metadata"]["tm_params"] == {
        "stub_mode": "ok",
        "temperature": 0.2,
    }
    assert body["metadata"]["deeptutor"] == {
        "capability": "tm_mastery",
        "workspace_mode": "mastery_path",
        "mastery_path_id": "path-1",
        "mastery_session_mode": "study",
        "mastery_card_grade": {"card-1": "correct"},
        "mastery_card_skip": {"card-2": True},
        "mastery_card_answered": False,
        "language": "zh",
        "turn_id": "turn-1",
        # A context without a course block sends status "none".
        "course": {
            "schema": "deeptutor.course.v1",
            "status": "none",
            "course_id": "",
            "canonical_name": "",
            "discipline": "",
            "discipline_sub": "",
            "aliases": [],
            "path_id": "",
            "path_status": "",
            "kind": "",
            "books": [],
            "binding_id": "",
            "binding_source": "",
            "confirmed": False,
        },
        "course_id": "",
        "workspace_id": "",
        "superseded_turn_id": "",
        # The in-stream learning_event declaration.
        "learning_ingest": {"schema": "tm.learning_event.v3"},
        "citation_sources": True,
        # The path has no outline here, so the v3 unavailable envelope is sent, not omitted.
        "mastery_snapshot": {
            "schema": "deeptutor.mastery_snapshot.v3",
            "path_id": "path-1",
            "status": "unavailable",
        },
    }

    types = [event.type for event in stream.events]
    assert types == [
        StreamEventType.PROGRESS,
        StreamEventType.CONTENT,
        StreamEventType.CONTENT,
    ]
    assert stream.events[0].source == "tm_mastery"
    assert stream.events[0].stage == "planning"
    assert stream.events[0].metadata == {"tm_event": "status", "tm_done": False}
    assert [event.content for event in stream.events[1:]] == ["alpha", " beta"]
    assert all(event.source == "tm_mastery" for event in stream.events)
    assert all(event.stage == "responding" for event in stream.events[1:])
    assert all(
        event.type not in {StreamEventType.ERROR, StreamEventType.DONE} for event in stream.events
    )


@pytest.mark.asyncio
async def test_non_mastery_workspace_mode_is_empty_string(monkeypatch, stub):
    _configure_env(monkeypatch, stub)
    await _run(_context(mastery=False))
    body = _first_request(stub).body
    assert body["metadata"]["deeptutor"]["workspace_mode"] == ""


def test_missing_session_and_turn_are_input_errors():
    with pytest.raises(TmServiceError) as exc_info:
        build_turn_request(_context(session_id=""), [])
    assert exc_info.value.error_code == "tm_service_input"

    context = _context()
    context.runtime.turn_id = ""
    context.metadata = {}
    with pytest.raises(TmServiceError) as exc_info:
        build_turn_request(context, [])
    assert exc_info.value.error_code == "tm_service_input"


def test_non_serializable_tm_params_are_input_error():
    context = _context()
    context.config_overrides = {"stub_mode": "ok", "bad": object()}
    with pytest.raises(TmServiceError) as exc_info:
        build_turn_request(context, [])
    assert exc_info.value.error_code == "tm_service_input"
    assert "serializable" in str(exc_info.value)


@pytest.mark.asyncio
async def test_non_mapping_config_overrides_fail_before_http(monkeypatch, stub):
    _configure_env(monkeypatch, stub)
    context = _context()
    context.config_overrides = ["not", "a", "mapping"]  # type: ignore[assignment]
    with pytest.raises(TmServiceError) as exc_info:
        await _run(context)
    assert exc_info.value.error_code == "tm_service_input"
    assert "JSON object" in str(exc_info.value)
    assert stub.request_count == 0


def test_config_is_immutable_and_token_is_hidden(monkeypatch):
    settings = TmServiceSettings.from_env(
        {
            "TM_SERVICE_URL": "http://127.0.0.1:8000/",
            "TM_SERVICE_TOKEN": SYNTHETIC_TOKEN,
        }
    )
    assert settings.url == "http://127.0.0.1:8000"
    assert settings.turns_url == "http://127.0.0.1:8000/v1/turns"
    assert SYNTHETIC_TOKEN not in repr(settings)
    with pytest.raises(FrozenInstanceError, match="token"):
        settings.token = "other"  # type: ignore[misc]


@pytest.mark.parametrize(
    "environ",
    [
        {},
        {"TM_SERVICE_URL": "http://127.0.0.1:1"},
        {"TM_SERVICE_TOKEN": SYNTHETIC_TOKEN},
        {"TM_SERVICE_URL": "ftp://127.0.0.1:1", "TM_SERVICE_TOKEN": SYNTHETIC_TOKEN},
        {"TM_SERVICE_URL": "http://user:pw@127.0.0.1:1", "TM_SERVICE_TOKEN": SYNTHETIC_TOKEN},
        {"TM_SERVICE_URL": "http://127.0.0.1:1/?a=1", "TM_SERVICE_TOKEN": SYNTHETIC_TOKEN},
        {"TM_SERVICE_URL": "http://127.0.0.1:1/?", "TM_SERVICE_TOKEN": SYNTHETIC_TOKEN},
        {"TM_SERVICE_URL": "http://127.0.0.1:1/#", "TM_SERVICE_TOKEN": SYNTHETIC_TOKEN},
        {"TM_SERVICE_URL": "http://127.0.0.1:1/path?", "TM_SERVICE_TOKEN": SYNTHETIC_TOKEN},
        {"TM_SERVICE_URL": "http://127.0.0.1:1/path#", "TM_SERVICE_TOKEN": SYNTHETIC_TOKEN},
        {
            "TM_SERVICE_URL": "http://127.0.0.1:1",
            "TM_SERVICE_TOKEN": SYNTHETIC_TOKEN,
            "TM_SERVICE_READ_TIMEOUT_SECONDS": "0",
        },
        {
            "TM_SERVICE_URL": "http://127.0.0.1:1",
            "TM_SERVICE_TOKEN": SYNTHETIC_TOKEN,
            "TM_SERVICE_MAX_EVENTS": "-1",
        },
    ],
)
def test_invalid_config_is_visible_config_error(environ):
    with pytest.raises(TmServiceError) as exc_info:
        TmServiceSettings.from_env(environ)
    assert exc_info.value.error_code == "tm_service_config"
    assert exc_info.value.retryable is False
    assert SYNTHETIC_TOKEN not in str(exc_info.value)


@pytest.mark.asyncio
async def test_missing_environment_fails_without_network(monkeypatch, stub):
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(TmServiceError) as exc_info:
        await _run(_context())
    assert exc_info.value.error_code == "tm_service_config"
    assert stub.request_count == 0


# ---------------------------------------------------------------------------
# Event/error semantics
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_status_done_is_only_progress_metadata(monkeypatch, stub):
    _configure_env(monkeypatch, stub)
    stream = await _run(_context(mode="status_token"))
    assert stream.events[0].type == StreamEventType.PROGRESS
    assert stream.events[0].metadata["tm_done"] is True
    assert stream.events[-1].type == StreamEventType.CONTENT
    assert SYNTHETIC_TOKEN not in "".join(event.content for event in stream.events)


@pytest.mark.parametrize(
    ("mode", "error_code", "retryable", "partial"),
    [
        ("malformed", "tm_service_protocol", False, False),
        ("truncated", "tm_service_protocol", False, True),
        ("unknown_type", "tm_service_protocol", False, False),
        ("id_mismatch", "tm_service_protocol", False, True),
        ("error_then_extra", "tm_service_protocol", False, True),
        ("empty", "tm_service_empty_response", True, False),
        ("auth", "tm_service_auth", False, False),
        ("http403", "tm_service_auth", False, False),
        ("http500", "tm_service_unavailable", True, False),
        ("http400", "tm_service_rejected", False, False),
        ("redirect", "tm_service_rejected", False, False),
    ],
)
@pytest.mark.asyncio
async def test_error_mapping(monkeypatch, stub, mode, error_code, retryable, partial):
    _configure_env(monkeypatch, stub)
    with pytest.raises(TmServiceError) as exc_info:
        await _run(_context(mode=mode))
    exc = exc_info.value
    assert exc.error_code == error_code
    assert exc.retryable is retryable
    assert exc.partial_response is partial
    assert exc.error_code in str(exc)
    # A reply body may quote anything; texts either service wrote stay readable.
    assert bool(exc.public_text) is not mode.startswith(("auth", "http", "redirect"))
    assert SYNTHETIC_TOKEN not in str(exc)
    assert SYNTHETIC_TOKEN not in repr(exc.args)
    assert _first_request(stub).body_received is True


@pytest.mark.asyncio
async def test_upstream_error_code_and_message_are_preserved_and_redacted(monkeypatch, stub):
    _configure_env(monkeypatch, stub)
    with pytest.raises(TmServiceError) as exc_info:
        await _run(_context(mode="error_token_echo"))
    exc = exc_info.value
    assert exc.error_code == "pipeline_error"
    assert exc.retryable is False
    assert exc.public_text == ""
    assert exc.partial_response is True
    assert "synthetic" not in str(exc)
    assert SYNTHETIC_TOKEN not in str(exc)


@pytest.mark.asyncio
async def test_the_services_own_failure_notice_reaches_the_learner(monkeypatch, stub):
    _configure_env(monkeypatch, stub)
    with pytest.raises(TmServiceError) as exc_info:
        await _run(_context(mode="error_own_notice"))
    assert exc_info.value.error_code == "pipeline_error"
    assert exc_info.value.public_text == "这一轮没能规划好讲解，请稍后再问一次。"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("code", "retryable"),
    [
        ("planning_failed", True),
        ("turn_failed", True),
        ("empty_body", True),
        ("writer_unavailable:timeout", True),
        ("writer_unavailable:quota", True),
        ("writer_unavailable:upstream", True),
        ("empty_message", False),  # the learner has to change the message
    ],
)
async def test_a_lesson_failure_shows_the_services_sentence(monkeypatch, stub, code, retryable):
    _configure_env(monkeypatch, stub)
    with pytest.raises(TmServiceError) as exc_info:
        await _run(_context(mode=f"error_code={code}|请稍后再问一次。"))
    exc = exc_info.value
    assert (exc.error_code, exc.public_text, exc.retryable) == (code, "请稍后再问一次。", retryable)


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["pipeline_error", "new_failure", "writer_unavailable:other"])
async def test_a_failure_with_another_code_stays_hidden(monkeypatch, stub, code):
    _configure_env(monkeypatch, stub)
    with pytest.raises(TmServiceError) as exc_info:
        await _run(_context(mode=f"error_code={code}|KeyError: /srv/tm"))
    assert exc_info.value.public_text == ""
    assert exc_info.value.retryable is False


@pytest.mark.asyncio
async def test_invalid_upstream_error_code_falls_back(monkeypatch, stub):
    _configure_env(monkeypatch, stub)
    with pytest.raises(TmServiceError) as exc_info:
        await _run(_context(mode="error_bad_code"))
    assert exc_info.value.error_code == "tm_service_upstream"
    assert exc_info.value.partial_response is True


@pytest.mark.asyncio
async def test_unknown_event_type_never_echoes_server_text_or_token(monkeypatch, stub):
    _configure_env(monkeypatch, stub)
    with pytest.raises(TmServiceError) as exc_info:
        await _run(_context(mode="unknown_token_type"))
    exc = exc_info.value
    assert exc.error_code == "tm_service_protocol"
    assert SYNTHETIC_TOKEN not in str(exc)
    assert SYNTHETIC_TOKEN not in repr(exc.args)


@pytest.mark.asyncio
async def test_token_shaped_error_code_falls_back_and_never_leaks(monkeypatch, stub):
    _configure_env(monkeypatch, stub)
    monkeypatch.setenv("TM_SERVICE_TOKEN", "tokensecret")
    with pytest.raises(TmServiceError) as exc_info:
        await _run(_context(mode="error_code_token"))
    exc = exc_info.value
    assert exc.error_code == "tm_service_upstream"
    assert exc.partial_response is True
    assert "tokensecret" not in exc.error_code
    assert "tokensecret" not in str(exc)
    assert "tokensecret" not in repr(exc.args)


@pytest.mark.asyncio
async def test_content_events_redact_only_the_token_and_keep_whitespace(monkeypatch, stub):
    _configure_env(monkeypatch, stub)
    stream = await _run(_context(mode="content_token"))
    contents = [event.content for event in stream.events[1:]]
    assert SYNTHETIC_TOKEN not in "".join(contents)
    assert contents == ["before [redacted] after", " beta"]


def test_sanitize_text_flattens_all_control_characters_and_redacts():
    unsafe = "a\x00b\x1fc\x7fd\x85e\tf secret"
    cleaned = sanitize_text(unsafe, secrets=("secret",))
    assert cleaned == "a b c d e\tf [redacted]"
    assert all(ch == "\t" or ch.isprintable() for ch in cleaned)


@pytest.mark.asyncio
async def test_403_auth_and_max_error_bytes_are_bounded(monkeypatch, stub):
    _configure_env(monkeypatch, stub)
    with pytest.raises(TmServiceError) as exc_info:
        await _run(_context(mode="http403"))
    assert exc_info.value.error_code == "tm_service_auth"
    assert SYNTHETIC_TOKEN not in str(exc_info.value)

    _configure_env(monkeypatch, stub, TM_SERVICE_MAX_ERROR_BYTES="1024")
    with pytest.raises(TmServiceError) as exc_info:
        await _run(_context(mode="http500_large"))
    assert exc_info.value.error_code == "tm_service_unavailable"
    assert len(str(exc_info.value)) < 500
    assert SYNTHETIC_TOKEN not in str(exc_info.value)


@pytest.mark.asyncio
async def test_connection_refused_maps_to_transport(monkeypatch, stub):
    _configure_env(
        monkeypatch,
        stub,
        TM_SERVICE_URL="http://127.0.0.1:1",
        TM_SERVICE_CONNECT_TIMEOUT_SECONDS="0.2",
    )
    with pytest.raises(TmServiceError) as exc_info:
        await _run(_context())
    assert exc_info.value.error_code == "tm_service_transport"
    assert exc_info.value.retryable is True
    assert exc_info.value.partial_response is False
    assert SYNTHETIC_TOKEN not in str(exc_info.value)


@pytest.mark.asyncio
async def test_max_events_and_event_bytes_are_protocol_errors(monkeypatch, stub):
    _configure_env(monkeypatch, stub, TM_SERVICE_MAX_EVENTS="2")
    with pytest.raises(TmServiceError) as exc_info:
        await _run(_context())
    assert exc_info.value.error_code == "tm_service_protocol"
    assert exc_info.value.partial_response is True

    _configure_env(monkeypatch, stub, TM_SERVICE_MAX_EVENT_BYTES="512")
    with pytest.raises(TmServiceError) as exc_info:
        await _run(_context(mode="oversize"))
    assert exc_info.value.error_code == "tm_service_protocol"


@pytest.mark.asyncio
async def test_read_idle_timeout_maps_to_timeout_and_closes(monkeypatch, stub):
    _configure_env(
        monkeypatch,
        stub,
        TM_SERVICE_READ_TIMEOUT_SECONDS="0.15",
        TM_SERVICE_TURN_TIMEOUT_SECONDS="5",
    )
    with pytest.raises(TmServiceError) as exc_info:
        await _run(_context(mode="slow"))
    assert exc_info.value.error_code == "tm_service_timeout"
    assert exc_info.value.retryable is True
    assert exc_info.value.partial_response is True
    await _wait_for(lambda: _first_request(stub).client_disconnected, timeout=2)


@pytest.mark.asyncio
async def test_total_turn_timeout_maps_to_timeout(monkeypatch, stub):
    _configure_env(
        monkeypatch,
        stub,
        TM_SERVICE_READ_TIMEOUT_SECONDS="0.5",
        TM_SERVICE_TURN_TIMEOUT_SECONDS="0.25",
    )
    with pytest.raises(TmServiceError) as exc_info:
        await _run(_context(mode="slow_drip", config_overrides={"chunk_delay": 0.02}))
    assert exc_info.value.error_code == "tm_service_timeout"
    assert exc_info.value.retryable is True
    assert exc_info.value.partial_response is True


# ---------------------------------------------------------------------------
# Cancellation and concurrency
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cancellation_propagates_and_disconnects(monkeypatch, stub):
    _configure_env(
        monkeypatch,
        stub,
        TM_SERVICE_READ_TIMEOUT_SECONDS="5",
        TM_SERVICE_TURN_TIMEOUT_SECONDS="10",
    )
    stream = RecordingStream()
    task = asyncio.create_task(TmMasteryCapability().run(_context(mode="slow"), stream))
    await _wait_for(lambda: stub.request_count == 1 and _first_request(stub).sent_event_types)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await _wait_for(lambda: _first_request(stub).client_disconnected, timeout=2)
    assert all(
        event.type not in {StreamEventType.ERROR, StreamEventType.DONE} for event in stream.events
    )


@pytest.mark.asyncio
async def test_concurrent_sessions_do_not_cross_requests_or_events(monkeypatch, stub):
    _configure_env(monkeypatch, stub)
    first = _context(
        mode="session_content",
        session_id="session-a",
        turn_id="turn-a",
        user_message="question A",
        history=[{"role": "user", "content": "history A"}],
        config_overrides={"chunk_delay": 0.03},
    )
    second = _context(
        mode="session_content",
        session_id="session-b",
        turn_id="turn-b",
        user_message="question B",
        history=[{"role": "user", "content": "history B"}],
        config_overrides={"chunk_delay": 0.05},
    )

    async def run_as(user: CurrentUser, context: UnifiedContext) -> RecordingStream:
        token = set_current_user(user)
        stream = RecordingStream()
        try:
            await TmMasteryCapability().run(context, stream)
        finally:
            reset_current_user(token)
        return stream

    stream_a, stream_b = await asyncio.gather(
        run_as(_user("user-a"), first),
        run_as(_user("user-b"), second),
    )
    snapshot = stub.snapshot()
    assert len(snapshot) == 2
    by_session = {row.body["session_id"]: row for row in snapshot}
    assert by_session["session-a"].body["user"]["id"] == "user-a"
    assert by_session["session-a"].body["messages"][-1] == {
        "role": "user",
        "content": "question A",
    }
    assert by_session["session-a"].body["messages"][0] == {
        "role": "user",
        "content": "history A",
    }
    assert by_session["session-b"].body["user"]["id"] == "user-b"
    assert by_session["session-b"].body["messages"][-1] == {
        "role": "user",
        "content": "question B",
    }
    assert [event.content for event in stream_a.events[1:]] == [
        "chunk-session-a-1",
        "chunk-session-a-2",
    ]
    assert [event.content for event in stream_b.events[1:]] == [
        "chunk-session-b-1",
        "chunk-session-b-2",
    ]


# ---------------------------------------------------------------------------
# Real orchestrator lifecycle
# ---------------------------------------------------------------------------


def _orchestrator(capability: TmMasteryCapability) -> ChatOrchestrator:
    registry = MagicMock()
    registry.get = lambda name: capability if name == "tm_mastery" else None
    registry.list_capabilities = lambda: ["tm_mastery"]
    tool_registry = MagicMock()
    tool_registry.list_tools = MagicMock(return_value=[])
    tool_registry.build_openai_schemas = MagicMock(return_value=[])
    orchestrator = ChatOrchestrator.__new__(ChatOrchestrator)
    orchestrator._cap_registry = registry
    orchestrator._tool_registry = tool_registry
    return orchestrator


@pytest.mark.asyncio
async def test_orchestrator_owns_single_done_on_success(monkeypatch, stub):
    _configure_env(monkeypatch, stub)
    context = _context()
    context.knowledge_bases = []
    events = [event async for event in _orchestrator(TmMasteryCapability()).handle(context)]
    done = [event for event in events if event.type == StreamEventType.DONE]
    errors = [event for event in events if event.type == StreamEventType.ERROR]
    assert len(done) == 1
    assert done[0].metadata["status"] == "completed"
    assert errors == []
    assert len([event for event in events if event.type == StreamEventType.CONTENT]) == 2
    assert len([event for event in events if event.type == StreamEventType.PROGRESS]) == 1


@pytest.mark.asyncio
async def test_orchestrator_owns_single_error_and_failed_done(monkeypatch, stub):
    _configure_env(monkeypatch, stub)
    context = _context(mode="upstream_error")
    context.knowledge_bases = []
    events = [event async for event in _orchestrator(TmMasteryCapability()).handle(context)]
    errors = [event for event in events if event.type == StreamEventType.ERROR]
    done = [event for event in events if event.type == StreamEventType.DONE]
    assert len(errors) == 1
    assert len(done) == 1
    assert errors[0].metadata["error_code"] == "pipeline_error"
    assert errors[0].metadata["retryable"] is False
    assert errors[0].metadata["partial_response"] is True
    assert done[0].metadata["status"] == "failed"
    assert done[0].metadata["error_code"] == "pipeline_error"
    assert done[0].metadata["partial_response"] is True


def test_package_module_import_does_not_require_env(monkeypatch):
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    module = import_module("deeptutor.adapters.tm_service.capability")
    assert module.TmMasteryCapability.manifest.name == "tm_mastery"
