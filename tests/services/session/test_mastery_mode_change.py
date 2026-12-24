"""Outline mode changes reach the open client after the current turn."""

import json
from types import SimpleNamespace

import pytest

from deeptutor.agents.loop.pipeline import AgenticLoopPipeline
from deeptutor.capabilities.mastery.loop import MasteryLoopCapability
from deeptutor.capabilities.mastery.pipeline import MasteryLoopPipeline
from deeptutor.capabilities.mastery.tools import MasteryModeTool
from deeptutor.core.context import UnifiedContext
from deeptutor.core.stream import StreamEventType
from deeptutor.runtime.providers.view import ProviderToolView
from deeptutor.services.session.turn_runtime import TurnRuntimeManager
from deeptutor.services.session.turns.executor import _mastery_mode_after_turn


@pytest.mark.asyncio
async def test_outline_mode_switch_is_published_for_next_turn_only(monkeypatch):
    context = UnifiedContext(
        session_id="session",
        metadata={
            "mastery_mode": True,
            "mastery_path_id": "path",
            "mastery_session_mode": "outline",
            "turn_id": "turn",
        },
    )
    capability = MasteryLoopCapability()
    bound = capability.augment_kwargs("mastery_mode", {"mode": "study"}, context)
    assert bound["_outline_only_turn"] is True

    monkeypatch.setattr(
        "deeptutor.capabilities.mastery.tools._resolve_path_id", lambda _kwargs: "path"
    )
    monkeypatch.setattr(
        "deeptutor.capabilities.mastery.tools._resolve_session_id", lambda _kwargs: "session"
    )
    monkeypatch.setattr(
        "deeptutor.capabilities.mastery.tools._new_service", lambda: SimpleNamespace()
    )
    monkeypatch.setattr(
        "deeptutor.capabilities.mastery.tools._load_path",
        lambda *_args: SimpleNamespace(modules=[SimpleNamespace(knowledge_points=[object()])]),
    )

    async def remember(_session_id, _mode):
        return None

    monkeypatch.setattr(
        "deeptutor.capabilities.mastery.binding.remember_mode_on_session", remember
    )
    result = await MasteryModeTool().execute(**bound)
    assert json.loads(result.content)["status"] == "saved_for_next_turn"
    assert context.metadata["mastery_session_mode"] == "outline"
    assert context.metadata["pending_mastery_session_mode"] == "study"
    assert capability.is_active(context)

    async def no_deferred_tools(self, _context):
        self._tool_view = ProviderToolView.empty(self.registry)
        self._deferred_loader = None
        self._deferred_pool = []

    monkeypatch.setattr(AgenticLoopPipeline, "_prepare_deferred_tools", no_deferred_tools)
    monkeypatch.setattr("deeptutor.services.mcp.load_loaded_tools", lambda _session: set())
    pipeline = MasteryLoopPipeline(language="en")
    await pipeline._prepare_deferred_tools(context)
    tools = pipeline._compose_enabled_tools(context)
    assert "mastery_build" in tools
    assert "mastery_quiz" not in tools

    announced_mode = _mastery_mode_after_turn(context)
    assert announced_mode == "study"

    runtime = object.__new__(TurnRuntimeManager)
    published = []

    async def publish_live_event(_execution, event):
        published.append(event)
        return {}

    runtime._publish_live_event = publish_live_event
    await runtime._publish_mastery_mode_change(
        SimpleNamespace(),
        started_in="outline",
        ended_in=announced_mode,
    )
    assert len(published) == 1
    assert published[0].type == StreamEventType.SESSION_META
    assert published[0].metadata == {"mastery_session_mode": "study"}
