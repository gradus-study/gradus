"""An ordinary mastery turn that pastes working is not a card submission.

The learner may show their own solution and ask whether it is right without
answering an open card. The mastery capability routes such a message to the
real mastery loop, where a text-only reply has no grading surface: it must
leave the learning store's attempts and mastery untouched.
"""

from __future__ import annotations

import asyncio

import pytest

from deeptutor.capabilities.mastery.capability import MasteryPathCapability
from deeptutor.capabilities.mastery.pipeline import MasteryLoopPipeline
from deeptutor.core.context import UnifiedContext
from deeptutor.learning.models import (
    KnowledgePoint,
    KnowledgeType,
    LearningModule,
    LearningProgress,
    PendingOption,
    PendingQuestion,
)
from deeptutor.learning.service import LearningService
from deeptutor.learning.storage import LearningStore
from deeptutor.runtime.stream_bus import StreamBus
from tests.agents.chat.test_agent_loop import (
    _isolated_runtime,  # noqa: F401 — fixture
    _llm_chunk,
    _ScriptedChatClient,
)


def _path_with_open_card() -> LearningProgress:
    return LearningProgress(
        book_id="path",
        modules=[
            LearningModule(
                id="m",
                name="Synthetic module",
                order=0,
                knowledge_points=[
                    KnowledgePoint(
                        id="kp",
                        name="Synthetic objective",
                        module_id="m",
                        type=KnowledgeType.MEMORY,
                    )
                ],
            )
        ],
        knowledge_types={"kp": KnowledgeType.MEMORY},
        mastery_theta={"kp": 1050.0},
        mastery_levels={"kp": 0.4},
        pending_question=PendingQuestion(
            question_id="open-card",
            knowledge_point_id="kp",
            module_id="m",
            prompt="Solve the synthetic exercise.",
            question_type="choice",
            expected_answer="A",
            options=[
                PendingOption(label="A", body="alpha"),
                PendingOption(label="B", body="beta"),
            ],
        ),
    )


@pytest.mark.asyncio
@pytest.mark.usefixtures("_isolated_runtime")
async def test_pasted_solution_through_mastery_capability_records_no_attempt(
    monkeypatch,
) -> None:
    store = LearningStore()
    store.save(_path_with_open_card())
    before = store.load("path").model_dump()
    graded: list[tuple[object, ...]] = []

    def forbidden_grade(*args, **kwargs):
        graded.append((args, kwargs))
        raise AssertionError("an ordinary mastery turn must not grade a card")

    monkeypatch.setattr(LearningService, "grade_interaction", forbidden_grade)
    monkeypatch.setattr(LearningService, "record_quiz_attempt", forbidden_grade)

    client = _ScriptedChatClient(
        [
            [
                _llm_chunk(
                    content="We can adjust the course outline; the card itself is still open.",
                    finish_reason="stop",
                )
            ]
        ]
    )
    monkeypatch.setattr(MasteryLoopPipeline, "_build_openai_client", lambda _self: client)
    bus = StreamBus()
    events = []

    async def consume():
        async for event in bus.subscribe():
            events.append(event.to_dict())

    consumer = asyncio.create_task(consume())
    await asyncio.sleep(0)
    await MasteryPathCapability().run(
        UnifiedContext(
            session_id="chat-1",
            user_message="Here is my working: x = 2. Is this right?",
            metadata={
                "mastery_path_id": "path",
                "turn_id": "turn-1",
                "mastery_session_mode": "outline",
            },
        ),
        bus,
    )
    await bus.close()
    await consumer

    assert any("adjust the course outline" in str(event.get("content", "")) for event in events)
    after = LearningStore().load("path").model_dump()
    assert after == before
    assert after["quiz_attempts"] == []
    assert after["mastery_theta"] == {"kp": pytest.approx(1050.0)}
    assert after["mastery_levels"] == {"kp": pytest.approx(0.4)}
    assert after["pending_question"]["question_id"] == "open-card"
    assert graded == []
    assert client.call_count == 1
    tool_names = {schema["function"]["name"] for schema in client.calls[0].get("tools") or []}
    assert "mastery_grade" not in tool_names
    assert "mastery_build" in tool_names
    assert "mastery_quiz" not in tool_names
