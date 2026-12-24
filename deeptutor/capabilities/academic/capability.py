# MIT-licensed project file (not derived from DeepTutor sources).
"""One turn of the academic affairs agent.

It is in no module manifest, so no request can name it. The turn orchestration
starts it when teaching passes a turn on, which TM_SERVICE_ACCEPT_HANDOFF must allow.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, cast

from deeptutor.capabilities.academic.pipeline import AcademicLoopPipeline
from deeptutor.capabilities.academic.tools import ACADEMIC_TOOLS
from deeptutor.core.capability_protocol import (
    CapabilityManifest,
    StreamBusProtocol,
    TurnCapability,
)
from deeptutor.core.context import UnifiedContext
from deeptutor.runtime.stream_bus import StreamBus
from deeptutor.services.i18n import t
from deeptutor.services.model_selection.tasks import TaskKind, task_llm_scope

#: Working time of one turn. Waiting for the student does not count.
MAX_SECONDS = 300.0


class AcademicTimeLimit(Exception):
    """The turn used up its working time; what was already shown stays."""

    error_code = "academic_time_limit"
    retryable = True

    def __init__(self, language: str) -> None:
        self.public_text = t("turn.academic_time_limit", language=language)
        super().__init__(self.public_text)


@asynccontextmanager
async def working_time(context: UnifiedContext, seconds: float) -> AsyncIterator[None]:
    """Stop the body after ``seconds`` of work, not counting waits for the student's reply."""
    waiter = context.runtime.wait_for_user_reply
    clock = asyncio.get_running_loop().time
    limit = asyncio.timeout(seconds)

    async def wait_off_the_clock() -> dict[str, Any] | None:
        assert waiter is not None
        deadline = limit.when()
        assert deadline is not None  # The loop waits for one reply at a time.
        left = deadline - clock()
        limit.reschedule(None)
        try:
            return await waiter()
        finally:
            limit.reschedule(clock() + left)

    if waiter is not None:
        context.runtime.wait_for_user_reply = wait_off_the_clock
    try:
        async with limit:
            yield
    except TimeoutError as exc:
        if limit.expired():
            raise AcademicTimeLimit(context.language) from exc
        raise  # A model or tool call timed out.
    finally:
        context.runtime.wait_for_user_reply = waiter


class AcademicAffairsCapability(TurnCapability):
    manifest = CapabilityManifest(
        name="academic_affairs",
        description="Study tasks that are not an explanation, done and handed over.",
        stages=["responding"],
        tools_used=sorted(ACADEMIC_TOOLS),
    )

    async def run(self, context: UnifiedContext, stream: StreamBusProtocol) -> None:
        with task_llm_scope(TaskKind.ACADEMIC_AFFAIRS):
            pipeline = AcademicLoopPipeline(language=context.language)
            async with working_time(context, MAX_SECONDS):
                await pipeline.run(context, cast(StreamBus, stream))


__all__ = ["MAX_SECONDS", "AcademicAffairsCapability", "AcademicTimeLimit", "working_time"]
