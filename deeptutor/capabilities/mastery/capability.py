# Modified by the Gradus project, 2026.
"""Mastery Path capability — mastery-based tutoring on its own agent loop.

There is no bespoke state machine here. An agent loop IS the tutor: this
capability marks the turn as mastery mode, resolves the *initial* active path
id, owns the path lease, and runs
:class:`~deeptutor.capabilities.mastery.pipeline.MasteryLoopPipeline` — the
same loop engine chat runs, assembled from the tutor's own prompt pack instead
of chat's (see that module for why the two are separated).

The loop mounts the mastery tools — the gate tools (``mastery_status`` /
``mastery_quiz`` / ``mastery_grade`` / ``mastery_skip_question`` /
``mastery_assess`` / ``mastery_build``) and the binding tools
(``mastery_paths`` / ``mastery_switch`` / ``mastery_leave``), through which the
tutor can move the conversation between paths mid-turn — on top of the surface
a chat turn would get. The pure engine in :mod:`deeptutor.learning` owns the
hard, per-type mastery gate and the spaced-repetition arithmetic.

Design axiom (shared with chat): the intelligence lives at the loop's exit —
the model decides what to teach and how to question — while the gate that
decides *whether the learner may advance* is a deterministic engine call.
"""

from __future__ import annotations

import asyncio
from typing import cast
import uuid

from deeptutor.capabilities.mastery.pipeline import MasteryLoopPipeline
from deeptutor.core.capability_protocol import (
    StreamBusProtocol,
    TurnCapability,
)
from deeptutor.core.context import UnifiedContext
from deeptutor.learning.identity import resolve_mastery_path_binding
from deeptutor.runtime.bootstrap.builtin_capabilities import builtin_capability_manifest
from deeptutor.runtime.stream_bus import StreamBus


def resolve_mastery_path_id(context: UnifiedContext) -> str:
    """Resolve which learner-path the turn operates on.

    Prefers an explicit ``mastery_path_id`` set by the frontend (so the tutor
    and the build wizard / dashboard agree on one storage key), then the
    session id for an ad-hoc path built inside a chat. A book reference no
    longer selects a path.
    """
    binding = resolve_mastery_path_binding(
        configured_path_id=str(context.metadata.get("mastery_path_id") or ""),
        book_references=(context.metadata or {}).get("book_references", []),
        session_id=str(context.session_id or ""),
    )
    return binding.path_id


class MasteryPathCapability(TurnCapability):
    manifest = builtin_capability_manifest("mastery_path")

    async def run(self, context: UnifiedContext, stream: StreamBusProtocol) -> None:
        from deeptutor.capabilities.mastery.mode import OUTLINE, normalize_mode

        if normalize_mode(context.metadata.get("mastery_session_mode")) != OUTLINE:
            from deeptutor.core.stream import StreamEvent, StreamEventType

            await stream.emit(
                StreamEvent(
                    type=StreamEventType.ERROR,
                    source="mastery_path",
                    content=(
                        "mastery_path only designs course outlines. "
                        "Continue studying or reviewing through tm_mastery."
                    ),
                )
            )
            return
        # The outline conversation runs on the mastery_outline
        # model role, which inherits the main model unless an override pins another one.
        from deeptutor.services.model_selection.tasks import TaskKind, task_llm_scope

        with task_llm_scope(TaskKind.ACADEMIC_AFFAIRS):
            await self._run(context, stream)

    async def _run(self, context: UnifiedContext, stream: StreamBusProtocol) -> None:
        binding = resolve_mastery_path_binding(
            configured_path_id=str(context.metadata.get("mastery_path_id") or ""),
            book_references=(context.metadata or {}).get("book_references", []),
            session_id=str(context.session_id or ""),
        )
        context.metadata["mastery_mode"] = True
        context.metadata["mastery_path_id"] = binding.path_id
        pipeline = MasteryLoopPipeline(language=context.language)
        concrete_stream = cast(StreamBus, stream)
        from deeptutor.learning.storage import LearningStore

        store = LearningStore()
        turn_id = str(context.metadata.get("turn_id") or f"direct-{uuid.uuid4().hex}")
        context.metadata["turn_id"] = turn_id
        session_id = str(context.session_id or "direct")
        if await asyncio.to_thread(store.path_id_for_session, session_id) != binding.path_id:
            await asyncio.to_thread(
                store.bind_session,
                binding.path_id,
                session_id,
                owns_path=binding.owned_by_session,
            )
        await pipeline.run(context, concrete_stream)


__all__ = ["MasteryPathCapability", "resolve_mastery_path_id"]
