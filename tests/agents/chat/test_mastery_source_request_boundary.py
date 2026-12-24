# Modified by the Gradus project, 2026.
"""Lesson packets left in stored history never reach the model."""

import json

import pytest

from deeptutor.agents.chat.agentic_pipeline import AgenticChatPipeline
from deeptutor.core.context import UnifiedContext
from deeptutor.services.session.model_history import normalize_model_turn
from tests.agents.chat.test_agent_loop import _isolated_runtime as _isolated_runtime
from tests.agents.chat.test_agent_loop import _llm_chunk, _Registry, _run, _ScriptedChatClient


@pytest.mark.asyncio
async def test_stored_lesson_packet_is_not_sent_to_the_model(monkeypatch):
    client = _ScriptedChatClient([[_llm_chunk(content="An outline.")]])
    pipeline = AgenticChatPipeline(language="en")
    pipeline.registry = _Registry()
    monkeypatch.setattr(pipeline, "_compose_enabled_tools", lambda _: [])
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    def project(messages):
        # Stand-in for a turn loaded from history written before preparation was retired.
        return [
            *messages,
            {"role": "user", "content": "old source packet", "_lesson_packet": True},
        ]

    monkeypatch.setattr(pipeline, "project_model_request", project, raising=False)
    await _run(pipeline, UnifiedContext(session_id="synthetic", user_message="Plan a course"))
    assert client.call_count == 1
    sent = json.dumps(client.calls[0]["messages"])
    assert "old source packet" not in sent
    assert "Plan a course" in sent


def test_durable_packet_marker_survives_normalization():
    record = normalize_model_turn(
        {
            "version": 1,
            "messages": [
                {"role": "user", "content": "Teach"},
                {"role": "user", "content": "old source packet", "_lesson_packet": True},
                {"role": "assistant", "content": "Explanation"},
            ],
        }
    )
    assert record["messages"][1]["_lesson_packet"] is True
