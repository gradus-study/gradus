# MIT-licensed project file (not derived from DeepTutor sources).
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from deeptutor.agents.chat.agentic_pipeline import AgenticChatPipeline
from deeptutor.agents.loop.agent_loop import AgentLoop
from deeptutor.core.context import UnifiedContext
from deeptutor.core.stream import StreamEventType
from deeptutor.runtime.stream_bus import StreamBus


class ScriptedModel:
    def __init__(self, rounds):
        self.rounds = iter(rounds)
        self.requests = []
        self.chat = SimpleNamespace(completions=self)

    async def create(self, **kwargs):
        self.requests.append(list(kwargs["messages"]))
        response = next(self.rounds)
        if isinstance(response, Exception):
            raise response

        async def chunks():
            yield SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        delta=SimpleNamespace(content=response, tool_calls=None),
                        finish_reason="stop",
                    )
                ],
                usage=None,
            )

        return chunks()


@pytest.fixture(autouse=True)
def model_configuration(monkeypatch):
    monkeypatch.setenv("DEEPTUTOR_CHAT_ENGINE", "python")
    monkeypatch.setattr(
        "deeptutor.agents.loop.pipeline.get_llm_config",
        lambda: SimpleNamespace(binding="openai", model="gpt-test", api_key="synthetic"),
    )


async def run_answer(context, model):
    bus = StreamBus()
    events = []

    async def collect():
        async for event in bus.subscribe():
            events.append(event)

    consumer = asyncio.create_task(collect())
    await asyncio.sleep(0)
    try:
        result = await AgentLoop(
            pipeline=AgenticChatPipeline(language="en"),
            context=context,
            stream=bus,
            client=model,
            enabled_tools=[],
            tool_schemas=None,
        ).run()
    finally:
        await bus.close()
        await consumer
    visible = "".join(event.content for event in events if event.type is StreamEventType.CONTENT)
    return result, visible, events


@pytest.mark.asyncio
async def test_unsaved_profile_retries_once_and_keeps_each_visible_answer_once():
    context = UnifiedContext(
        user_message="Use short explanations.", metadata={"mastery_mode": True}
    )
    context.extension("mastery")["profile_write_pending"] = True

    model = ScriptedModel(["First explanation.", "More detail."])
    result, visible, _events = await run_answer(context, model)

    first, more, notice = (
        visible.find("First explanation."),
        visible.find("More detail."),
        visible.find("the requested learner-profile update was not saved"),
    )
    assert 0 <= first < more < notice
    assert visible.count("First explanation.") == visible.count("More detail.") == 1
    assert result["response"] == visible
    assert result["rounds"] == 2
    assert result["completed"] is True
    assert result["scheduler"] == "python"
    assert context.extension("mastery")["profile_receipt"] == {"status": "not_saved"}
    # Asked to go on, the model sees what it has already told the student.
    first_request, second_request = model.requests
    said = [message["content"] for message in second_request if message["role"] == "assistant"]
    assert said == ["First explanation."]
    assert not any(message["role"] == "assistant" for message in first_request)


@pytest.mark.asyncio
async def test_failed_outline_adds_storage_notice_without_repeating_the_explanation():
    context = UnifiedContext(
        user_message="Explain the first step.", metadata={"mastery_mode": True}
    )
    context.extension("mastery")["last_build_success"] = False

    result, visible, _events = await run_answer(context, ScriptedModel(["Start with the definition."]))

    expected = (
        "Start with the definition.\n\n"
        "The outline was not created: saving it failed. You can ask me to try again."
    )
    assert visible == expected
    assert result["response"] == expected
    assert result["rounds"] == 1


@pytest.mark.asyncio
async def test_error_after_visible_answer_finishes_without_quoting_provider_details():
    context = UnifiedContext(user_message="Explain.", metadata={"mastery_mode": True})
    context.extension("mastery")["profile_write_pending"] = True

    result, visible, events = await run_answer(
        context,
        ScriptedModel(
            [
                "Partial explanation.",
                RuntimeError("private provider payload"),
                "Useful conclusion.",
            ]
        ),
    )

    assert visible.count("Partial explanation.") == 1
    assert visible.count("Useful conclusion.") == 1
    assert result["response"] == visible
    assert result["completed"] is True
    assert "private provider payload" not in str([event.to_dict() for event in events])
