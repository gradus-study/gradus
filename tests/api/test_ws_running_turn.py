# MIT-licensed project file (not derived from DeepTutor sources).
"""What a page can do while an answer is being written, right after it, and to an older question."""

from __future__ import annotations

import pytest

from tests.services.session.runtime_test_helpers import HeldTutor

pytestmark = pytest.mark.asyncio


async def test_a_message_sent_during_the_answer_is_read_by_the_tutor(open_chat) -> None:
    read = []

    async def tutor(context, stream) -> None:
        await stream.content("Well,", source="chat")
        # Commands are handled in order: with the reply, everything before it has arrived.
        await context.runtime.wait_for_user_reply()
        read.append(context.runtime.drain_user_inputs())

    chat = open_chat(tutor=tutor)
    page = chat.page

    async def add(command_id: str, content: str = "", **fields) -> bool:
        page.send("user_input", turn_id=turn_id, command_id=command_id, content=content, **fields)
        ack = await page.until(lambda frame: frame.get("command_id") == command_id)
        return ack["accepted"]

    page.send("start_turn", content="Explain FFT", tools=[])
    turn_id = (await page.until_said("Well,"))["turn_id"]
    assert await add("in-1", "Use an example")
    assert await add("in-2", "Never mind this one")
    assert await add("w-1", withdraw="in-2")
    page.send("submit_user_reply", turn_id=turn_id, command_id="reply-1", text="Go on")
    await page.until_type("done")

    assert read == [[{"command_id": "in-1", "content": "Use an example"}]]
    # The page sends a message that came too late as an ordinary one.
    assert not await add("in-3", "Too late")


async def test_the_next_message_can_be_sent_as_soon_as_the_answer_ended(chat) -> None:
    """Even while the finished conversation is still waiting for its title."""
    chat.titles.may_finish.clear()
    first = await chat.ask("First")
    assert await chat.coordinator.get_lease(first.id) is None

    second = await chat.ask("Second", session_id=first.session_id)

    questions = (await chat.saved(second.session_id))["messages"][::2]
    assert [question["content"] for question in questions] == ["First", "Second"]


async def test_a_conversation_answers_one_message_at_a_time(open_chat) -> None:
    tutor = HeldTutor()
    chat = open_chat(tutor=tutor)
    chat.page.send("start_turn", content="First", tools=[])
    tutor.say("Well,")
    session_id = (await chat.page.until_said("Well,"))["session_id"]

    other = chat.open_page()
    other.send("start_turn", content="Second", session_id=session_id, tools=[])
    refusal = await other.until_type("protocol_error")

    assert refusal["error_code"] == "start_turn_rejected"
    assert refusal["message"].startswith("This conversation is still generating an answer.")
    tutor.finish()
    assert (await chat.page.until_type("done"))["metadata"]["status"] == "completed"
    rows = (await chat.saved(session_id))["messages"]
    assert [row["content"] for row in rows] == ["First", "Well,"]


async def _stop_after(chat, text: str) -> str:
    """Ask, stop once ``text`` was shown, and return the conversation's id."""
    page = chat.page
    page.send("start_turn", content="Explain FFT", tools=[])
    turn_id = (await page.until_said(text))["turn_id"]
    page.send("cancel_turn", turn_id=turn_id, command_id="stop-1")
    assert (await page.until_type("command_ack"))["accepted"] is True
    done = await page.until_type("done")
    assert done["metadata"]["status"] == "cancelled"
    turn = await chat.store.get_turn(turn_id)
    assert (turn["status"], turn["error"]) == ("cancelled", "Turn cancelled")
    return done["session_id"]


async def test_stopping_an_answer_keeps_what_was_shown_of_it(chat) -> None:
    chat.model.answer = "An FFT splits"
    chat.model.may_finish.clear()

    session_id = await _stop_after(chat, "An FFT splits")

    assert chat.model.hung_up
    rows = (await chat.saved(session_id))["messages"]
    assert [(row["role"], row["content"]) for row in rows] == [
        ("user", "Explain FFT"),
        ("assistant", "An FFT splits"),
    ]


async def test_the_model_later_knows_what_it_had_said_when_it_was_stopped(chat) -> None:
    """The page shows the unfinished answer, so the learner may ask about it."""
    chat.model.reasoning = "Start with the halves."
    chat.model.answer = "An FFT splits"
    chat.model.may_finish.clear()
    session_id = await _stop_after(chat, "An FFT splits")

    kept = (await chat.store.get_messages_for_context(session_id))[-1]["metadata"]["model_turn"]
    question, answer = kept["messages"][-2:]
    assert (question["role"], question["content"]) == ("user", "Explain FFT")
    assert (answer["role"], answer["content"]) == ("assistant", "An FFT splits")

    chat.model.may_finish.set()
    await chat.ask("Splits what?", session_id=session_id)
    said = [m["content"] for m in chat.model.requests[-1]["messages"] if m["role"] == "assistant"]
    assert said == ["An FFT splits"]


async def test_editing_an_older_question_keeps_what_was_said_after_it(chat) -> None:
    first = await chat.ask("First")
    second = await chat.ask("Second", session_id=first.session_id)

    edited = await chat.ask(
        "First, reworded",
        session_id=first.session_id,
        edited_message_id=first.question_id,
        newest_seen_message_id=second.answer_id,
    )

    rows = (await chat.saved(first.session_id))["messages"]
    assert [(row["id"], row["content"], row["parent_message_id"]) for row in rows] == [
        (first.question_id, "First", None),
        (first.answer_id, "ok", first.question_id),
        (second.question_id, "Second", first.answer_id),
        (second.answer_id, "ok", second.question_id),
        (edited.question_id, "First, reworded", None),
        (edited.answer_id, "ok", edited.question_id),
    ]
    # The new version starts over: the model is not told of the turns it replaced.
    assert "Second" not in chat.model.prompt


async def test_an_edit_is_refused_when_the_page_has_not_seen_what_came_after(chat) -> None:
    first = await chat.ask("First")
    second = await chat.ask("Second", session_id=first.session_id)
    before = (await chat.saved(first.session_id))["messages"]

    refusal = await chat.refusal(
        "First, reworded",
        session_id=first.session_id,
        edited_message_id=first.question_id,
        newest_seen_message_id=second.question_id,
    )

    assert refusal["error_code"] == "conversation_changed"
    assert (await chat.saved(first.session_id))["messages"] == before
    assert len(chat.model.requests) == 2
