# Modified by the Gradus project, 2026.
"""Shared lower-level execution engine used by every application adapter."""

from __future__ import annotations

from collections.abc import AsyncIterator

from deeptutor.core.context import UnifiedContext
from deeptutor.core.stream import StreamEvent


class TurnEngine:
    """Execute an assembled context through the canonical orchestrator."""

    def __init__(self, capability_registry=None) -> None:  # noqa: ANN001
        from deeptutor.runtime.turn_composition import turn_composition_providers

        self.capability_registry = capability_registry
        self.composition_providers = turn_composition_providers()

    async def execute(self, context: UnifiedContext) -> AsyncIterator[StreamEvent]:
        # Lazy loading avoids provider/plugin import side effects at process
        # boot and leaves one stable patch point for tests and embedders.
        from deeptutor.runtime.memory_reclaim import interactive_memory_scope
        from deeptutor.runtime.orchestrator import ChatOrchestrator

        with interactive_memory_scope():
            orchestrator = (
                ChatOrchestrator()
                if self.capability_registry is None
                else ChatOrchestrator(capability_registry=self.capability_registry)
            )
            async for event in orchestrator.handle(context):
                yield event


_default_engine: TurnEngine | None = None


def get_turn_engine() -> TurnEngine:
    global _default_engine
    if _default_engine is None:
        _default_engine = TurnEngine()
    return _default_engine


__all__ = ["TurnEngine", "get_turn_engine"]
