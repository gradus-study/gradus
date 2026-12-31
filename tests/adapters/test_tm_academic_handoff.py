"""A turn that teaching passes on is finished by academic affairs in the same stream."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest

from deeptutor.access.account import reset_current_user, set_current_user
from deeptutor.adapters.tm_service import drain as tm_drain
from deeptutor.adapters.tm_service.capability import TmMasteryCapability
from deeptutor.adapters.tm_service.client import TmServiceClient
from deeptutor.capabilities.academic.capability import AcademicAffairsCapability
from deeptutor.capabilities.academic.pipeline import AcademicLoopPipeline
from deeptutor.capabilities.academic.practice_material import FindPracticeMaterialTool
from deeptutor.capabilities.academic.sent_files import SentFiles
from deeptutor.core.stream import StreamEventType
from deeptutor.runtime.stream_bus import StreamBus
from deeptutor.services.llm.metrics import CallMeasurement
from tests.adapters.test_tm_mastery_adapter import _context as _turn_context
from tests.adapters.test_tm_mastery_adapter import (
    _orchestrator,
    _user,
)
from tests.agents.chat.test_agent_loop import _llm_chunk, _ScriptedChatClient
from tests.contracts.helpers import CONTRACTS, example, validator

pytestmark = pytest.mark.usefixtures("no_turn_attachments")

REQUEST = "Turn the last answer into notes."
STATUS = {"type": "status", "data": {"stage": "planning", "description": "Reading", "done": False}}
WRITING = {"type": "status", "data": {"stage": "writing", "description": "Writing", "done": False}}
HANDOFF = {"type": "handoff", "data": {"request": REQUEST}}
CONTENT = {"type": "content", "data": {"content": "An explanation."}}
DONE = {"type": "done", "data": {"session_id": "session-1", "turn_id": "turn-1"}}
ERROR = {"type": "error", "data": {"code": "pipeline_error", "message": "x"}}


@pytest.fixture(autouse=True)
def _setup(monkeypatch):
    config = SimpleNamespace(
        binding="custom",
        model="gpt-test",
        api_key="k",
        base_url="u",
        api_version=None,
        extra_headers={},
        reasoning_effort=None,
    )
    monkeypatch.setattr("deeptutor.agents.loop.pipeline.get_llm_config", lambda: config)
    monkeypatch.setenv("TM_SERVICE_URL", "http://example.invalid")
    monkeypatch.setenv("TM_SERVICE_TOKEN", "synthetic-handoff-token")
    monkeypatch.setenv("TM_SERVICE_ACCEPT_HANDOFF", "true")

    async def nothing_sent(_turn_id):
        return ()

    monkeypatch.setattr(
        "deeptutor.capabilities.academic.sent_files.session_reader",
        lambda: SimpleNamespace(list_turn_attachments=nothing_sent),
    )


def _teaching(
    monkeypatch, *lines: dict[str, Any], payloads: list[dict[str, Any]] | None = None
) -> None:
    async def stream(self, payload):
        if payloads is not None:
            payloads.append(payload)
        for index, line in enumerate(lines):
            raw = json.dumps(line).encode()
            yield self._parse_line(raw, event_count=index, max_events=50, partial_response=False)

    monkeypatch.setattr(TmServiceClient, "stream", stream)


def _academic(monkeypatch, *replies: str) -> _ScriptedChatClient:
    script = [[_llm_chunk(content=text, finish_reason="stop")] for text in replies]
    client = _ScriptedChatClient(script)
    monkeypatch.setattr(AcademicLoopPipeline, "_build_openai_client", lambda self: client)
    return client


def _context():
    context = _turn_context(user_message="save that for me")
    context.config_overrides = {}
    context.knowledge_bases = []
    context.metadata.pop("mastery_path_id")
    return context


async def _handle(context=None):
    context = context or _context()
    token = set_current_user(_user())
    try:
        events = [e async for e in _orchestrator(TmMasteryCapability()).handle(context)]
    finally:
        reset_current_user(token)
    assert [e.type for e in events].count(StreamEventType.DONE) == 1
    assert events[-1].type == StreamEventType.DONE
    return events


def _of(events, kind):
    return [event for event in events if event.type == kind]


@pytest.mark.asyncio
async def test_academic_affairs_answers_in_the_same_stream(monkeypatch):
    _teaching(monkeypatch, STATUS, HANDOFF, DONE)
    client = _academic(monkeypatch, "Here are your notes.")
    context = _context()
    recorded = []

    def build(self):
        # The provider layer, which the scripted client replaces, measures each call like this.
        CallMeasurement(model="gpt-test").finish()
        return client

    monkeypatch.setattr(AcademicLoopPipeline, "_build_openai_client", build)
    monkeypatch.setattr(
        "deeptutor.services.llm.usage_ledger.record_call",
        lambda _path, _record, **facts: recorded.append((facts["turn_id"], facts["source"])),
    )

    events = await _handle(context)

    assert _of(events, StreamEventType.ERROR) == []
    assert [e.metadata.get("tm_event") for e in events].index("status") < next(
        i for i, e in enumerate(events) if e.source == "academic"
    )
    text = "".join(e.content for e in _of(events, StreamEventType.CONTENT))
    assert "Here are your notes." in text and REQUEST not in text
    assert len(_of(events, StreamEventType.RESULT)) == 1
    assert client.call_count == 1
    done = events[-1].metadata
    assert done["status"] == "completed"
    assert done["usage_summary"]["total_calls"] == 1
    assert recorded == [("turn-1", "academic")]

    messages = client.calls[0]["messages"]
    assert messages[-1]["role"] == "user"
    # The student's words first, then how teaching read them; never as a system instruction.
    assert messages[-1]["content"].index("save that for me") < messages[-1]["content"].index(
        REQUEST
    )
    assert REQUEST not in messages[0]["content"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("setting", "expected"), [("unset", False), ("false", False), ("true", True)]
)
async def test_turn_request_declares_handoff_permission_from_backend_setting(
    monkeypatch, setting, expected
):
    if setting == "unset":
        monkeypatch.delenv("TM_SERVICE_ACCEPT_HANDOFF")
    else:
        monkeypatch.setenv("TM_SERVICE_ACCEPT_HANDOFF", setting)
    payloads: list[dict[str, Any]] = []
    _teaching(monkeypatch, STATUS, CONTENT, DONE, payloads=payloads)

    events = await _handle()

    (payload,) = payloads
    assert payload["handoff_allowed"] is expected
    assert validator(CONTRACTS / "tm.turn_request.v10.json", "request").is_valid(payload)
    assert not _of(events, StreamEventType.ERROR)


@pytest.mark.asyncio
async def test_the_contract_example_is_accepted(monkeypatch):
    lines = example("tm.stream_event.v11", "turn.handoff.json")
    _teaching(monkeypatch, *lines)
    client = _academic(monkeypatch, "Done.")
    context = _context()
    done = lines[-1]["data"]
    context.session_id = done["session_id"]
    context.runtime.turn_id = context.metadata["turn_id"] = done["turn_id"]
    assert (await _handle(context))[-1].metadata["status"] == "completed"
    assert client.call_count == 1


@pytest.mark.parametrize(
    "lines",
    [
        pytest.param([STATUS, HANDOFF], id="no done"),
        pytest.param([HANDOFF, HANDOFF, DONE], id="two handoffs"),
        pytest.param([HANDOFF, STATUS, DONE], id="a line between handoff and done"),
        pytest.param([HANDOFF, ERROR, DONE], id="error after handoff"),
        pytest.param([CONTENT, HANDOFF, DONE], id="content before handoff"),
        pytest.param([WRITING, HANDOFF, DONE], id="writing before handoff"),
        pytest.param([HANDOFF, DONE, STATUS], id="a line after done"),
        pytest.param([CONTENT, DONE, HANDOFF], id="handoff after done"),
        pytest.param([{"type": "handoff", "data": {}}, DONE], id="no request"),
        pytest.param([{"type": "handoff", "data": {"request": " \n"}}, DONE], id="blank"),
        pytest.param([{"type": "handoff", "data": {"request": "x" * 801}}, DONE], id="too long"),
        pytest.param([{"type": "handoff", "data": {"request": 1}}, DONE], id="not text"),
        pytest.param(
            [{"type": "handoff", "data": {"request": "x", "to": "y"}}, DONE], id="extra field"
        ),
    ],
)
@pytest.mark.asyncio
async def test_a_broken_handoff_starts_nothing_and_can_be_retried(monkeypatch, lines):
    _teaching(monkeypatch, *lines)
    client = _academic(monkeypatch, "must not be used")
    events = await _handle()
    (error,) = _of(events, StreamEventType.ERROR)
    assert error.metadata["error_code"] == "tm_service_protocol"
    assert error.metadata["retryable"] is True
    assert bool(error.metadata["partial_response"]) is (lines[0] is CONTENT)
    assert events[-1].metadata["status"] == "failed"
    assert client.call_count == 0


@pytest.mark.asyncio
async def test_an_error_of_teaching_is_reported_as_before(monkeypatch):
    _teaching(monkeypatch, STATUS, ERROR, DONE)
    client = _academic(monkeypatch, "must not be used")
    (error,) = _of(await _handle(), StreamEventType.ERROR)
    assert error.metadata["error_code"] == "pipeline_error"
    assert client.call_count == 0


@pytest.mark.parametrize("value", [None, "", "false", "0"])
@pytest.mark.asyncio
async def test_it_is_off_unless_switched_on(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("TM_SERVICE_ACCEPT_HANDOFF")
    else:
        monkeypatch.setenv("TM_SERVICE_ACCEPT_HANDOFF", value)
    _teaching(monkeypatch, STATUS, HANDOFF, DONE)
    client = _academic(monkeypatch, "must not be used")
    (error,) = _of(await _handle(), StreamEventType.ERROR)
    assert error.metadata["error_code"] == "tm_service_config"
    assert client.call_count == 0


@pytest.mark.asyncio
async def test_turns_without_a_handoff_keep_the_teaching_reply_when_handoff_is_off(monkeypatch):
    monkeypatch.delenv("TM_SERVICE_ACCEPT_HANDOFF")
    _teaching(monkeypatch, STATUS, CONTENT, DONE)

    events = await _handle()

    assert [event.content for event in _of(events, StreamEventType.CONTENT)] == ["An explanation."]
    assert _of(events, StreamEventType.ERROR) == []
    assert _of(events, StreamEventType.TOOL_RESULT) == []


@pytest.mark.asyncio
async def test_outline_tools_do_not_run_when_handoff_is_disabled(monkeypatch):
    monkeypatch.setenv("TM_SERVICE_ACCEPT_HANDOFF", "false")
    token = set_current_user(_user())
    try:
        from deeptutor.learning.course_draft import CourseDraft
        from deeptutor.learning.service import LearningService
        from deeptutor.learning.storage import LearningStore

        course, _, _ = LearningStore()._application.create_course(
            discipline="math", canonical_name="Synthetic outline", user_id=_user().id
        )
        before = LearningStore().load(course.path_id)
        _teaching(monkeypatch, STATUS, HANDOFF, DONE)
        client = _academic(monkeypatch, "must not be used")

        (error,) = _of(await _handle(), StreamEventType.ERROR)

        after = LearningStore().load(course.path_id)
        assert error.metadata["error_code"] == "tm_service_config"
        assert client.call_count == 0
        assert after.model_dump(mode="json") == before.model_dump(mode="json")
        assert CourseDraft.list_versions(LearningStore(), course.path_id) == []
        assert LearningService().read_course_record(course.course_id)[0].modules == []
    finally:
        reset_current_user(token)


@pytest.mark.asyncio
async def test_disabled_handoff_starts_neither_academic_agent_nor_practice_lookup(monkeypatch):
    monkeypatch.setenv("TM_SERVICE_ACCEPT_HANDOFF", "false")
    _teaching(
        monkeypatch,
        STATUS,
        {"type": "handoff", "data": {"request": "Give practice questions."}},
        DONE,
    )
    client = _academic(monkeypatch, "must not be used")

    async def forbidden(self, **kwargs):
        raise AssertionError("practice lookup ran with handoff disabled")

    monkeypatch.setattr(FindPracticeMaterialTool, "execute", forbidden)
    events = await _handle()
    (error,) = _of(events, StreamEventType.ERROR)
    assert error.metadata["error_code"] == "tm_service_config"
    assert client.call_count == 0
    assert not any(event.source == "academic" for event in events)


@pytest.mark.asyncio
async def test_a_failure_of_academic_affairs_can_be_retried(monkeypatch):
    _teaching(monkeypatch, HANDOFF, DONE)

    async def fail(self, context, stream):
        raise RuntimeError("broken")

    monkeypatch.setattr(AcademicAffairsCapability, "run", fail)
    events = await _handle()
    (error,) = _of(events, StreamEventType.ERROR)
    assert error.metadata["retryable"] is True
    assert "broken" not in error.content
    assert events[-1].metadata["status"] == "failed"


@pytest.mark.parametrize(
    "ending",
    [
        # Every call beyond the script fails.
        pytest.param([], id="the model fails"),
        pytest.param([[_llm_chunk(content="", finish_reason="stop")]] * 5, id="it says nothing"),
        pytest.param(
            [[_llm_chunk(content="Half of", finish_reason="length")]],
            id="it fails in the middle of its answer",
        ),
    ],
)
@pytest.mark.asyncio
async def test_a_turn_that_ends_without_an_answer_is_not_completed(monkeypatch, ending):
    """Ordinary chat answers with a notice here; for a task that would read as done."""
    _teaching(monkeypatch, STATUS, HANDOFF, DONE)
    call = {"id": "c", "name": "list_courses", "arguments": "{}"}
    client = _ScriptedChatClient(
        [[_llm_chunk(tool_calls=[call], finish_reason="tool_calls")], *ending]
    )
    monkeypatch.setattr(AcademicLoopPipeline, "_build_openai_client", lambda self: client)
    events = await _handle()
    assert _of(events, StreamEventType.TOOL_RESULT)
    (error,) = _of(events, StreamEventType.ERROR)
    assert error.metadata["retryable"] is True
    assert "exhausted" not in error.content
    assert events[-1].metadata["status"] == "failed"
    text = "".join(e.content for e in _of(events, StreamEventType.CONTENT))
    assert "useful response" not in text


@pytest.mark.asyncio
async def test_it_reports_itself_before_it_waits_for_files(monkeypatch):
    """The page shows the last stage of teaching until academic affairs says something."""
    _teaching(monkeypatch, STATUS, HANDOFF, DONE)
    _academic(monkeypatch, "Done.")
    order = []

    async def load(context, count):
        order.append("files")
        return SentFiles((), count)

    monkeypatch.setattr(SentFiles, "load", load)
    emit = StreamBus.emit

    async def record(self, event):
        if event.source == "academic":
            order.append("event")
        await emit(self, event)

    monkeypatch.setattr(StreamBus, "emit", record)
    await _handle()
    assert order[:2] == ["event", "files"]


@pytest.mark.parametrize("half", ["teaching", "academic"])
@pytest.mark.asyncio
async def test_stopping_ends_whichever_half_is_running(monkeypatch, half):
    monkeypatch.setattr(tm_drain, "POST_DONE_DRAIN_SECONDS", 0.05)
    running, stopped, started = asyncio.Event(), asyncio.Event(), []

    async def wait():
        running.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    async def stream(self, payload):
        yield HANDOFF
        if half == "teaching":
            await wait()
        yield DONE

    async def academic(self, context, stream):
        started.append(1)
        await wait()

    monkeypatch.setattr(TmServiceClient, "stream", stream)
    monkeypatch.setattr(AcademicAffairsCapability, "run", academic)

    token = set_current_user(_user())
    try:
        turn = asyncio.create_task(_consume(_orchestrator(TmMasteryCapability()), _context()))
        await asyncio.wait_for(running.wait(), 5)
        turn.cancel()
        with pytest.raises(asyncio.CancelledError):
            await turn
        await asyncio.wait_for(stopped.wait(), 5)
    finally:
        reset_current_user(token)
    assert len(started) == (half == "academic")


async def _consume(orchestrator, context) -> None:
    async for _ in orchestrator.handle(context):
        pass
