"""Socket-free tests of the v6 status boundary and browser event serialization."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import pytest

from deeptutor.adapters.tm_service.client import TmServiceClient
from deeptutor.adapters.tm_service.errors import TmServiceError
from deeptutor.api.contracts.turn_protocol import StreamEvent as BrowserStreamEvent
from deeptutor.core.stream import StreamEventType
from tests.adapters.test_tm_mastery_adapter import _context as _turn_context
from tests.adapters.test_tm_mastery_adapter import _run
from tests.contracts.helpers import CONTRACTS, load_schema

pytestmark = pytest.mark.usefixtures("no_turn_attachments")

STAGES = ("progress_review", "planning", "retrieval", "writing", "review", "output")


def _context():
    context = _turn_context()
    # Snapshot persistence is outside the status boundary and uses worker threads.
    context.metadata.pop("mastery_path_id")
    return context


def _stream(monkeypatch, status, *, partial=False):
    async def stream(self, payload):
        if partial:
            yield {"type": "content", "data": {"content": "First paragraph."}}
        yield {"type": "status", "data": status}
        yield {"type": "content", "data": {"content": ":cite[1]"}}
        yield {
            "type": "done",
            "data": {"session_id": payload["session_id"], "turn_id": payload["turn_id"]},
        }

    monkeypatch.setenv("TM_SERVICE_URL", "http://example.invalid")
    monkeypatch.setenv("TM_SERVICE_TOKEN", "synthetic-status-token")
    monkeypatch.setattr(TmServiceClient, "stream", stream)


def test_stage_vocabulary_matches_the_published_v6_schema():
    schema = load_schema(CONTRACTS / "tm.stream_event.v10.json")
    assert tuple(schema["$defs"]["StatusData"]["properties"]["stage"]["enum"]) == STAGES
    assert "stage" in schema["$defs"]["StatusData"]["required"]
    assert not (CONTRACTS / "tm.stream_event.v6.json").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize("done", [False, True])
async def test_stage_survives_adapter_and_browser_serialization(monkeypatch, stage, done):
    _stream(monkeypatch, {"stage": stage, "description": "Unrelated prose", "done": done})
    recorded = await _run(_context())
    status = recorded.events[0]
    assert status.type == StreamEventType.PROGRESS
    wire = BrowserStreamEvent.model_validate(status.to_dict()).model_dump(mode="json")
    assert wire["stage"] == stage
    assert wire["metadata"] == {"tm_event": "status", "tm_done": done}
    assert wire["content"] == "Unrelated prose"
    assert [event.content for event in recorded.events[1:]] == [":cite[1]"]


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", [None, "", "tm_service", "future", 1, [], {}])
@pytest.mark.parametrize("partial", [False, True])
async def test_missing_or_invalid_stage_is_a_protocol_error(monkeypatch, stage, partial):
    status = {"description": "正在撰写讲解内容", "done": False}
    if stage is not None:
        status["stage"] = stage
    _stream(monkeypatch, status, partial=partial)
    with pytest.raises(TmServiceError) as error:
        await _run(_context())
    assert error.value.error_code == "tm_service_protocol"
    assert error.value.partial_response is partial
