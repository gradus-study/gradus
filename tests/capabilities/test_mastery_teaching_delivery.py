# Modified by the Gradus project, 2026.
"""Teaching records describe delivered explanations, not future model plans."""

from types import SimpleNamespace

import pytest

from deeptutor.agents.loop.agent_loop import AgentLoop, LLMCallResult
from deeptutor.agents.loop.pipeline import AgenticLoopPipeline
from deeptutor.capabilities.mastery import tools
from deeptutor.capabilities.mastery.loop import MasteryLoopCapability
from deeptutor.core.context import UnifiedContext
from deeptutor.core.stream import StreamEvent, StreamEventType
from deeptutor.learning.models import KnowledgePoint, LearningModule, LearningProgress
from deeptutor.learning.policy import learning_stage
from deeptutor.learning.service import LearningService
from deeptutor.learning.storage import LearningStore
from deeptutor.runtime.stream_bus import StreamBus

EXPLANATION = "A membrane is a boundary, separating the inside of the cell from its surroundings."


@pytest.fixture
def lesson(tmp_path, monkeypatch):
    service = LearningService(LearningStore(tmp_path))
    service.save(
        LearningProgress(
            book_id="p",
            modules=[
                LearningModule(
                    id="m",
                    name="Module",
                    order=0,
                    knowledge_points=[
                        KnowledgePoint(
                            id="kp", name="Boundary and transport", type="memory", module_id="m"
                        )
                    ],
                )
            ],
        )
    )
    from deeptutor.learning.course_store import BindingDraft

    app = service.store._application
    course, _, _ = app.create_course(
        canonical_name="Synthetic delivery", discipline="math", adopt_path_id="p"
    )
    app.commit_turn(session_id="s", turn_id="t", mode="study",
        draft=BindingDraft(state="bound", source="user_pick", course_id=course.course_id,
                           confirmed=True), proposal=None, jev=None)
    monkeypatch.setattr(tools, "_new_service", lambda: service)
    return service


def delivery(bus, **overrides):
    return lambda: {
        "path_id": "p",
        "session_id": "s",
        "turn_id": "t",
        "segments": bus.public_content_snapshot(source="mastery_path", stage="responding"),
        **overrides,
    }











@pytest.mark.asyncio
async def test_snapshot_is_immutable_and_does_not_gain_future_events():
    bus = StreamBus(assign_seq=True)
    await bus.content("first", source="mastery_path", stage="responding")
    snapshot = bus.public_content_snapshot(source="mastery_path", stage="responding")
    await bus.content("second", source="mastery_path", stage="responding")
    assert isinstance(snapshot, tuple) and isinstance(snapshot[0], tuple)
    assert len(snapshot) == 1 and snapshot[0][2] == "first"


def test_legacy_self_report_is_not_verified_delivery(lesson):
    progress = lesson.store.load("p")
    progress.explained_objectives["kp"] = {"summary": "A legacy self-report", "timestamp": 1}
    assert learning_stage(progress, "kp") == "not_yet_covered"


@pytest.mark.asyncio
@pytest.mark.parametrize("rebound", [False, True])
async def test_mastery_capability_binds_the_live_server_snapshot(monkeypatch, rebound):
    from deeptutor.core.tool_protocol import ToolResult

    context = UnifiedContext(
        session_id="s",
        metadata={
            "mastery_mode": True,
            "mastery_path_id": "p",
            "mastery_session_mode": "outline",
        },
    )
    calls = []

    async def status(_self, **kwargs):
        calls.append(kwargs)
        if rebound:
            context.metadata["mastery_path_id"] = "other"
        return ToolResult(content='{"path_id": "p", "status": "empty"}', success=True)

    monkeypatch.setattr(tools.MasteryStatusTool, "execute", status)
    block = await MasteryLoopCapability().pre_loop(context, StreamBus())
    assert calls[0]["_mastery_path_id"] == "p"
    assert calls[0]["_mastery_session_mode"] == "outline"
    assert calls[0]["_working_brief"] is False
    if rebound:
        assert block is None
        assert "status_snapshot" not in context.extension("mastery")
    else:
        assert '"path_id": "p"' in block.content
        assert context.extension("mastery")["status_snapshot"] == block.content










@pytest.mark.asyncio
async def test_legacy_visibility_marker_cannot_retract_public_content():
    bus = StreamBus(assign_seq=True)
    await bus.content(
        "discarded",
        source="mastery_path",
        stage="responding",
        metadata={"call_id": "bad", "answer_visible": True},
    )
    await bus.content(
        "accepted",
        source="mastery_path",
        stage="responding",
        metadata={"call_id": "good", "answer_visible": True},
    )
    await bus.content("callless", source="mastery_path", stage="responding")
    await bus.progress(
        "",
        source="mastery_path",
        stage="responding",
        metadata={"call_id": "bad", "answer_visible": False},
    )
    snapshot = bus.public_content_snapshot(source="mastery_path", stage="responding")
    assert [part[2] for part in snapshot] == ["discarded", "accepted", "callless"]
