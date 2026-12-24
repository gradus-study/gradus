"""A failed turn is still detected from its content when debug=false suppresses the fatal status line."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from typing import Any, AsyncIterator


class FatalDetectionWithoutDebugStatusTests(unittest.IsolatedAsyncioTestCase):
    async def test_fatal_content_yields_pipeline_error_and_no_learning_event(self) -> None:
        from service.tm_service.app import _iter_pipe_events

        class FatalPipe:
            async def pipe(self, *args: Any, __event_emitter__: Any = None, **kwargs: Any) -> AsyncIterator[str]:
                await __event_emitter__({"type": "learning_event", "data": {
                    "event_type": "move_executed", "phase": "performance", "move": "think_aloud_demo"}})
                yield "[管道异常] 内容没写出来。\n"

        turn = SimpleNamespace(
            session_id="s", turn_id="t",
            metadata={"deeptutor": {"learning_ingest": {"schema": "tm.learning_event.v3"}}},
        )
        events = [
            event
            async for event in _iter_pipe_events(
                FatalPipe(), {"messages": []}, user={"id": "u1"}, metadata={}, request=None,
                config=SimpleNamespace(secret_values=lambda: ()), turn=turn,
            )
        ]
        self.assertEqual([e.type for e in events], ["error", "done"])
        self.assertEqual(events[0].data["code"], "pipeline_error")
