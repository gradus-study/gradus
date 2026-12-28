# MIT-licensed project file (not derived from DeepTutor sources).
from __future__ import annotations

from types import SimpleNamespace

import pytest

from deeptutor.agents.notebook.analysis_agent import NotebookAnalysisAgent
from deeptutor.core.stream import StreamEventType


@pytest.fixture
def agent(monkeypatch) -> NotebookAnalysisAgent:
    monkeypatch.setattr(
        "deeptutor.agents.notebook.analysis_agent.get_llm_config",
        lambda: SimpleNamespace(model="gpt-test", binding="openai"),
    )
    return NotebookAnalysisAgent(language="en")


@pytest.mark.asyncio
async def test_analysis_caps_deduplicates_and_reports_selected_records(monkeypatch, agent) -> None:
    responses = iter(["plan", '{"selected_record_ids": ["b", "b", "missing", "a"]}', "observation"])

    async def fake_stream(**_kwargs):
        yield next(responses)

    monkeypatch.setattr(
        "deeptutor.agents.notebook.analysis_agent.llm_stream",
        fake_stream,
    )
    events = []

    async def emit(event):
        events.append(event)

    records = [
        {"id": "a", "title": "A", "output": "alpha"},
        {"id": "b", "title": "B", "output": "beta"},
    ]

    result = await agent.analyze(
        user_question="What changed?",
        records=records,
        emit=emit,
    )

    assert result == "observation"
    result_events = [event for event in events if event.type is StreamEventType.RESULT]
    assert len(result_events) == 1
    assert result_events[0].metadata["selected_record_ids"] == ["b", "a"]
    assert [event.type for event in events].count(StreamEventType.STAGE_START) == 3
    assert [event.type for event in events].count(StreamEventType.STAGE_END) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("selection", ['{"selected_record_ids": "bad"}', "not JSON at all"])
async def test_invalid_selection_falls_back_to_the_first_records(
    monkeypatch, agent, selection
) -> None:
    responses = iter(["plan", selection, "observation"])

    async def fake_stream(**_kwargs):
        yield next(responses)

    monkeypatch.setattr(
        "deeptutor.agents.notebook.analysis_agent.llm_stream",
        fake_stream,
    )
    events = []

    async def emit(event):
        events.append(event)

    records = [
        {"id": str(index), "title": f"record {index}", "output": "text"} for index in range(6)
    ]

    await agent.analyze(user_question="Question", records=records, emit=emit)

    result = next(event for event in events if event.type is StreamEventType.RESULT)
    assert result.metadata["selected_record_ids"] == ["0", "1", "2", "3", "4"]


@pytest.mark.asyncio
async def test_empty_records_report_no_lookup_results(monkeypatch, agent) -> None:
    responses = iter(["plan", '{"selected_record_ids": ["missing"]}', "No saved context."])

    async def fake_stream(**_kwargs):
        yield next(responses)

    monkeypatch.setattr("deeptutor.agents.notebook.analysis_agent.llm_stream", fake_stream)
    events = []

    async def emit(event):
        events.append(event)

    assert (
        await agent.analyze(user_question="Question", records=[], emit=emit) == "No saved context."
    )
    lookup = next(event for event in events if event.type is StreamEventType.TOOL_RESULT)
    assert lookup.content == "(none)"
    result = next(event for event in events if event.type is StreamEventType.RESULT)
    assert result.metadata == {"observation": "No saved context.", "selected_record_ids": []}


@pytest.mark.asyncio
async def test_selection_never_exposes_more_than_five_record_details(monkeypatch, agent) -> None:
    responses = iter(
        [
            "plan",
            '{"selected_record_ids": ["0", "1", "2", "3", "4", "5"]}',
            "Context.",
        ]
    )
    prompts = []

    async def fake_stream(**kwargs):
        prompts.append(kwargs["prompt"])
        yield ""
        yield next(responses)

    monkeypatch.setattr("deeptutor.agents.notebook.analysis_agent.llm_stream", fake_stream)
    records = [{"id": str(index), "output": f"detail-{index}"} for index in range(6)]
    assert await agent.analyze(user_question="Question", records=records) == "Context."
    assert "detail-4" in prompts[2]
    assert "detail-5" not in prompts[2]


@pytest.mark.asyncio
async def test_each_step_gets_the_question_and_the_plan_but_no_private_reasoning(
    monkeypatch, agent
) -> None:
    responses = iter(
        [
            "<think>private plan</think>Look at the limits.",
            '{"selected_record_ids": ["a"]}',
            "<think>private check</think>The limits differ.",
        ]
    )
    prompts = []

    async def fake_stream(**kwargs):
        prompts.append(kwargs["prompt"])
        yield next(responses)

    monkeypatch.setattr("deeptutor.agents.notebook.analysis_agent.llm_stream", fake_stream)
    records = [{"id": "a", "output": "start " + "x" * 5000 + " end"}]

    answer = await agent.analyze(user_question="Why do the limits differ?", records=records)

    assert answer == "The limits differ."
    assert all("Why do the limits differ?" in prompt for prompt in prompts)
    assert all("Look at the limits." in prompt for prompt in prompts[1:])
    assert not any("private" in prompt for prompt in prompts)
    # A long record is cut, so one note cannot crowd out the rest of the request.
    assert "start x" in prompts[2]
    assert "x end" not in prompts[2]


@pytest.mark.asyncio
@pytest.mark.parametrize("failed_stage", [0, 1, 2], ids=["thinking", "acting", "observing"])
async def test_model_failure_propagates_without_publishing_success(
    monkeypatch, agent, failed_stage
):
    responses = iter(["plan", '{"selected_record_ids": ["a"]}', "Context."])
    calls = 0

    async def fake_stream(**_kwargs):
        nonlocal calls
        current = calls
        calls += 1
        if current == failed_stage:
            raise TimeoutError("synthetic model timeout")
        yield next(responses)

    monkeypatch.setattr("deeptutor.agents.notebook.analysis_agent.llm_stream", fake_stream)
    events = []

    async def emit(event):
        events.append(event)

    with pytest.raises(TimeoutError, match="synthetic model timeout"):
        await agent.analyze(user_question="Question", records=[{"id": "a"}], emit=emit)
    assert calls == failed_stage + 1
    assert not any(event.type is StreamEventType.RESULT for event in events)


@pytest.mark.asyncio
@pytest.mark.parametrize("failed_stage", [0, 1, 2], ids=["thinking", "acting", "observing"])
async def test_history_analysis_failure_is_shown_as_retryable_failed_turn(
    monkeypatch,
    agent,
    tmp_path,
    failed_stage,
):
    from deeptutor.services.session.sqlite_store import SQLiteSessionStore
    from deeptutor.services.session.turn_runtime import TurnRuntimeManager
    from tests.services.session.runtime_test_helpers import turn_application_service
    from deeptutor.services.settings.interface_settings import replace_ui_settings

    replace_ui_settings({"response_language": "en"})
    responses = iter(["plan", '{"selected_record_ids": []}', "Context."])
    calls = 0

    async def fake_stream(**_kwargs):
        nonlocal calls
        current = calls
        calls += 1
        if current == failed_stage:
            raise TimeoutError("private model endpoint /synthetic/provider")
        yield next(responses)

    monkeypatch.setattr("deeptutor.agents.notebook.analysis_agent.llm_stream", fake_stream)
    store = SQLiteSessionStore(tmp_path / "history.db")
    source = await store.create_session()
    await store.add_message(source["id"], "user", "A synthetic earlier question")
    await store.add_message(source["id"], "assistant", "A synthetic earlier answer")
    runtime = TurnRuntimeManager(store)
    try:
        _session, turn = await runtime.start_turn(
            {
                "content": "Compare the earlier answer.",
                "capability": "deep_research",
                "config": {"mode": "report", "depth": "quick"},
                "history_references": [source["id"]],
                "tools": [],
                "knowledge_bases": [],
                "attachments": [],
            }
        )
        service = turn_application_service(runtime)
        events = [event async for event in service.subscribe_turn(turn["id"])]
        failure = next(event for event in events if event["type"] == "error")
        assert calls == failed_stage + 1
        assert failure["content"] == "The response timed out. Please try again later."
        saved = await store.get_turn(turn["id"])
        assert saved["status"] == "failed"
        assert saved["error"] == failure["content"]
        assert failure["metadata"]["retryable"] is True
        assert "private model endpoint" not in str(events)
    finally:
        await runtime.close()
