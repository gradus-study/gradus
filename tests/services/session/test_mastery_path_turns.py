# Modified by the Gradus project, 2026.
"""Turns of a learning path: its question cards, its binding and its one-turn-at-a-time rule."""

from __future__ import annotations

import asyncio

import pytest

from deeptutor.learning.models import InteractionStatus
from deeptutor.learning.service import LearningService
from deeptutor.learning.storage import LearningStore
from deeptutor.runtime.turn_composition import explanation_history
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from tests.services.session.runtime_test_helpers import (
    HeldTutor,
    new_store,
    read_turn,
    scripted_runtime,
)

pytestmark = pytest.mark.usefixtures("turns_offline")


def _mastery_payload(session_id: str, path_id: str) -> dict:
    return {
        "type": "start_turn",
        "session_id": session_id,
        "capability": "mastery_path",
        "mastery_path_id": path_id,
        "content": "continue",
        "tools": [],
        "knowledge_bases": [],
        "attachments": [],
        "language": "en",
        "config": {},
    }


def _mastery_chat_payload(session_id: str, path_id: str) -> dict:
    return {
        **_mastery_payload(session_id, path_id),
        "capability": "chat",
        "workspace_mode": "mastery_path",
    }


def _open_mastery_question(path_id: str, *, question_id: str = "q-1"):
    """A built path with one open choice question, answer key ``C``."""
    from deeptutor.learning.models import (
        KnowledgePoint,
        KnowledgeType,
        LearningModule,
        LearningProgress,
        PendingQuestion,
    )
    from deeptutor.learning.service import LearningService

    progress = LearningProgress(
        book_id=path_id,
        modules=[
            LearningModule(
                id="module-1",
                name="Routing",
                order=0,
                knowledge_points=[
                    KnowledgePoint(
                        id="kp-1",
                        name="Adaptive routing",
                        type=KnowledgeType.MEMORY,
                        module_id="module-1",
                    )
                ],
            )
        ],
    )
    service = LearningService()
    service.store.save(progress)
    _, interaction, _ = service.register_question(
        path_id,
        PendingQuestion(
            question_id=question_id,
            knowledge_point_id="kp-1",
            prompt="What does the router do on a miss?",
            question_type="choice",
            options=[
                "A: give up and report no results",
                "B: lower the similarity threshold until something matches",
                "C: rewrite the query and retry",
                "D: jump back to the router with goto",
            ],
            expected_answer="C",
            explanation="A miss is feedback: rewrite the query and retry.",
        ),
    )
    return interaction


def _verdicts(events: list[dict], kind: str) -> list[dict]:
    """The verdicts of ``kind`` that reached the card."""
    return [
        event["metadata"]["tool_metadata"][kind]
        for event in events
        if event["type"] == "tool_result" and kind in (event["metadata"].get("tool_metadata") or {})
    ]


@pytest.mark.asyncio
async def test_card_answer_is_committed_before_the_turn_runs(tmp_path) -> None:
    """An answer from a question card is engine state before the tutor reads it.

    The card outlives the turn that posed it, so the answer arrives as the next
    turn's message. Committing it at turn start is what lets the tutor's first
    ``mastery_status`` report ``answered`` with the learner's own words instead
    of having to pair a bare "C" with a question from scrollback.
    """
    interaction = _open_mastery_question("shared")
    released = asyncio.Event()

    def held_history(store):
        """The first step of the running turn, before the answer is graded."""
        history = explanation_history(store)

        class Held:
            async def build(self, **kwargs):
                await released.wait()
                return await history.build(**kwargs)

        return Held()

    store = new_store(tmp_path / "chat_history.db")
    tutor = HeldTutor()
    runtime = scripted_runtime(
        store, tutor, capability="mastery_path", explanation_history_factory=held_history
    )
    session = await store.ensure_session("session-1")
    _, turn = await runtime.start_turn(
        {
            **_mastery_payload(session["id"], "shared"),
            "content": "C",
            "mastery_answer": {"question_id": interaction.interaction_id, "text": "C"},
        }
    )

    committed = LearningService().store.get_active_interaction("shared")
    assert committed is not None
    assert committed.status is InteractionStatus.ANSWERED
    assert committed.user_answer == "C"
    assert not tutor.started.is_set()

    await runtime.cancel_turn(turn["id"])


@pytest.mark.asyncio
async def test_card_answer_is_ruled_on_before_the_tutor_speaks(tmp_path) -> None:
    """The verdict reaches the card in milliseconds, not after an LLM round.

    Everything it needs was registered when the question was posed, so making
    the learner watch their own pick until the tutor got around to calling
    ``mastery_grade`` was a wait for nothing. The ruling is published as the
    same ``mastery_grade`` tool result the card already reads, so it renders
    unchanged and survives a reload with the turn.
    """
    interaction = _open_mastery_question("shared")
    grades = []

    async def tutor(context, stream) -> None:
        grades.append(context.metadata["mastery_card_grade"])
        await stream.content("Right.", source="mastery")

    store = new_store(tmp_path / "chat_history.db")
    runtime = scripted_runtime(store, tutor, capability="mastery_path")
    session = await store.ensure_session("session-1")
    _, turn = await runtime.start_turn(
        {
            **_mastery_payload(session["id"], "shared"),
            "content": "C",
            "mastery_answer": {"question_id": interaction.interaction_id, "text": "C"},
        }
    )
    events = await read_turn(runtime, turn["id"])

    assert grades[0]["is_correct"] is True
    assert grades[0]["result"]["correct_label"] == "C"
    assert grades[0]["result"]["explanation"].startswith("A miss is feedback")
    # The answer key travels to the card only now that the gate has ruled.
    published = _verdicts(events, "mastery_grade")
    assert len(published) == 1
    assert published[0]["result"]["question_id"] == interaction.interaction_id
    assert published[0]["result"]["is_correct"] is True
    types = [event["type"] for event in events]
    assert types.index("tool_result") < types.index("content")
    saved = (await store.get_messages(session["id"]))[-1]
    assert _verdicts(saved["events"], "mastery_grade") == published


@pytest.mark.asyncio
async def test_declining_a_card_drops_the_question_before_the_tutor_speaks(tmp_path) -> None:
    """A question the learner declined is gone by the time the tutor reads.

    The engine holds one open question per path, so a question left open is the
    one the tutor's next ``mastery_quiz`` re-presents: without this the learner
    could never get past a question they did not want to answer.
    """
    interaction = _open_mastery_question("shared")
    seen = []

    async def tutor(context, stream) -> None:
        still_open = LearningService().store.get_active_interaction("shared")
        seen.append((still_open is not None, context.metadata["mastery_card_skip"]))
        await stream.content("Moving on.", source="mastery")

    store = new_store(tmp_path / "chat_history.db")
    runtime = scripted_runtime(store, tutor, capability="mastery_path")
    session = await store.ensure_session("session-1")

    async def decline(question_id: str) -> list[dict]:
        _, turn = await runtime.start_turn(
            {
                **_mastery_payload(session["id"], "shared"),
                "mastery_skip": {"question_id": question_id},
            }
        )
        return await read_turn(runtime, turn["id"])

    # A card that is no longer the open question drops nothing: by then it is
    # one the learner cannot have been declining.
    assert _verdicts(await decline("some-other-question"), "mastery_skip_question") == []
    assert seen == [(True, {})]

    # The card reads the same channel a grade arrives on, so it can show that
    # this question was set aside rather than staying answerable forever.
    published = _verdicts(await decline(interaction.interaction_id), "mastery_skip_question")
    assert len(published) == 1
    assert published[0]["skipped"] is True
    assert published[0]["question_id"] == interaction.interaction_id
    assert seen[1] == (False, published[0])


@pytest.mark.asyncio
async def test_a_conversation_admits_one_turn_at_a_time_without_a_path_lease(tmp_path) -> None:
    """The session's active-turn guard admits one turn; paths take no lease."""
    store = new_store(tmp_path / "chat_history.db")
    runtime = scripted_runtime(store, HeldTutor(), capability="mastery_path")
    first_session = await store.ensure_session("session-1")
    second_session = await store.ensure_session("session-2")

    _, first_turn = await runtime.start_turn(_mastery_payload(first_session["id"], "shared"))
    with pytest.raises(RuntimeError, match="active turn"):
        await runtime.start_turn(_mastery_payload(first_session["id"], "shared"))
    assert (await store.get_active_turn(first_session["id"]))["id"] == first_turn["id"]
    # Another conversation on the same path is guarded by academic transactions only.
    _, second_turn = await runtime.start_turn(_mastery_payload(second_session["id"], "shared"))
    assert (await store.get_turn(second_turn["id"]))["status"] == "running"

    await runtime.cancel_turn(first_turn["id"])
    await runtime.cancel_turn(second_turn["id"])


@pytest.mark.asyncio
async def test_chat_action_inside_mastery_keeps_path_binding(tmp_path) -> None:
    store = new_store(tmp_path / "chat_history.db")
    runtime = scripted_runtime(store, HeldTutor())
    session = await store.ensure_session("session-1")
    _, turn = await runtime.start_turn(_mastery_chat_payload(session["id"], "shared"))

    detail = await store.get_session(session["id"])
    assert detail is not None
    assert detail["preferences"]["workspace_mode"] == "mastery_path"
    assert detail["preferences"]["capability"] == "chat"

    await runtime.cancel_turn(turn["id"])


@pytest.mark.asyncio
async def test_mastery_turn_rejects_session_from_an_unrelated_topic(tmp_path) -> None:
    store = new_store(tmp_path / "chat_history.db")
    tutor = HeldTutor()
    runtime = scripted_runtime(store, tutor, capability="mastery_path")
    session = await store.ensure_session("session-1")
    await store.update_session_preferences(session["id"], {"mastery_path_id": "topic-a"})
    LearningStore().bind_session("topic-a", session["id"])

    with pytest.raises(RuntimeError, match="mastery_session_topic_mismatch"):
        await runtime.start_turn(_mastery_payload(session["id"], "topic-b"))

    detail = await store.get_session(session["id"])
    assert detail is not None
    assert detail["preferences"]["mastery_path_id"] == "topic-a"
    assert await store.get_active_turn(session["id"]) is None
    assert LearningStore().path_id_for_session(session["id"]) == "topic-a"
    assert not tutor.started.is_set()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("capability", "started_on", "ended_on", "pushed"),
    [
        # Otherwise the composer keeps naming the path the turn started on.
        pytest.param("mastery_path", "calculus", "algebra", ["algebra"], id="path switched"),
        pytest.param("mastery_path", "calculus", "calculus", [], id="path kept"),
        pytest.param("chat", "", "algebra", [], id="plain chat"),
    ],
)
async def test_a_mid_turn_path_switch_is_pushed_to_the_client(
    tmp_path, capability: str, started_on: str, ended_on: str, pushed: list[str]
) -> None:
    async def tutor(context, stream) -> None:
        assert context.metadata["mastery_path_id"] == started_on
        context.metadata["mastery_path_id"] = ended_on
        await stream.content("Next.", source="mastery")

    store = new_store(tmp_path / "chat_history.db")
    runtime = scripted_runtime(store, tutor, capability=capability)
    session = await store.ensure_session("session-1")
    _, turn = await runtime.start_turn(
        {**_mastery_payload(session["id"], started_on), "capability": capability}
    )
    events = await read_turn(runtime, turn["id"])

    assert [event["metadata"]["status"] for event in events if event["type"] == "done"] == [
        "completed"
    ]
    assert [
        event["metadata"]["mastery_path_id"]
        for event in events
        if event["type"] == "session_meta" and "mastery_path_id" in event["metadata"]
    ] == pushed
