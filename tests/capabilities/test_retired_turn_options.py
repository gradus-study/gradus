"""Retired requests fail validation before runtime admission."""

from unittest.mock import Mock

import pytest

from deeptutor.app.service import TurnApplicationService
from deeptutor.core.context import TurnRuntimeContext, UnifiedContext
from deeptutor.core.stream import StreamEventType
from deeptutor.core.turn_request import TurnRequest
from deeptutor.runtime.orchestrator import ChatOrchestrator
from deeptutor.runtime.unsupported_options import validate_supported_options

RETIRED_OPTIONS = [
    {"consult_partner_id": "p1"},
    {"partner_discussion_group_id": "g1"},
    {"partner_group_references": [{"group_id": "g1", "session_key": "s1"}]},
    {"answer_by": "partner:p1"},
    {"history_references": ["partner:p1:web:s1"]},
]


@pytest.mark.asyncio
@pytest.mark.parametrize("option", RETIRED_OPTIONS)
@pytest.mark.parametrize("operation", ["start", "replace", "regenerate"])
async def test_retired_request_rejected_before_store_resolution(option, operation):
    service = object.__new__(TurnApplicationService)
    service._resolve = Mock(side_effect=AssertionError("must reject before admission"))
    with pytest.raises((ValueError, RuntimeError)):
        if operation == "start":
            await service.start_turn({"content": "Hello", **option})
        elif operation == "replace":
            await service.replace_submission("old-submission", {"content": "Hello", **option})
        else:
            await service.regenerate_last_turn("session", overrides=option)
    service._resolve.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "field", ["consult_partner_id", "partner_discussion_group_id", "answer_by"]
)
async def test_direct_engine_request_uses_terminal_error_frames(field):
    value = "partner:p1" if field == "answer_by" else "retired-id"
    context = UnifiedContext(
        user_message="Hello",
        runtime=TurnRuntimeContext(answer_by=value)
        if field == "answer_by"
        else TurnRuntimeContext(),
        metadata={} if field == "answer_by" else {field: value},
    )
    orchestrator = object.__new__(ChatOrchestrator)
    events = [event async for event in orchestrator.handle(context)]
    assert [event.type for event in events] == [StreamEventType.ERROR, StreamEventType.DONE]
    assert "Unsupported option" in events[0].content
    assert events[0].metadata["turn_terminal"] is True
    assert events[-1].metadata["status"] == "failed"


def test_ordinary_agent_answers_remain_supported():
    validate_supported_options(
        {
            "answer_by": "subagent:Codex",
            "history_references": ["chat-session"],
        }
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "option",
    [
        {"partner_group_references": [{"group_id": "g1", "session_key": "s1"}]},
        {"history_references": ["partner:p1:web:s1"]},
    ],
)
async def test_saved_retired_references_use_terminal_error_frames(option):
    context = UnifiedContext(user_message="Hello", metadata=option)
    orchestrator = object.__new__(ChatOrchestrator)
    events = [event async for event in orchestrator.handle(context)]
    assert [event.type for event in events] == [StreamEventType.ERROR, StreamEventType.DONE]
    assert "Unsupported option" in events[0].content
    assert events[-1].metadata["status"] == "failed"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "overrides",
    [
        "bad",
        [],
        False,
        {"config": "bad"},
        {"config": []},
        {"config": False},
        {"history_references": "partner:p1:s1"},
        {"history_references": b"partner:p1:s1"},
        {"config": {"history_references": b"partner:p1:s1"}},
        {"answer_by": "  partner:p1  "},
        {"config": {"answer_by": "  partner:p1  "}},
    ],
)
async def test_malformed_regenerate_options_rejected_before_store_resolution(overrides):
    service = object.__new__(TurnApplicationService)
    service._resolve = Mock(side_effect=AssertionError("must reject before admission"))
    with pytest.raises(RuntimeError, match="Unsupported option:"):
        await service.regenerate_last_turn("session", overrides=overrides)
    service._resolve.assert_not_called()
