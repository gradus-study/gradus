# Modified by the Gradus project, 2026.
"""A new answer to a question already asked: what it replaces, what the model reads, what is kept."""

from __future__ import annotations

from contextlib import closing
import json
import sqlite3

import pytest

from deeptutor.access.account import account_context
from deeptutor.services.session import get_session_store
from deeptutor.services.settings import interface_settings
from deeptutor.services.workspace import get_content_workspace_service
from tests._support.chat import DEFAULT_MODEL, OTHER_MODEL, RecordingTutor, Turn
from tests.casdoor_fake import load_grant, save_grant
from tests.services.session.runtime_test_helpers import turn_application_service
from tests.uploads import upload

pytestmark = pytest.mark.asyncio

RESEND = {"replay_snapshot": True}


async def _rows(chat, session_id: str) -> list[tuple[int, str, str]]:
    messages = (await chat.saved(session_id))["messages"]
    return [(row["id"], row["role"], row["content"]) for row in messages]


def _opening(turn: Turn) -> dict[str, object]:
    """What the page is told when a turn starts. The last turn's title can arrive before it."""
    return next(frame["metadata"] for frame in turn.frames if frame["type"] == "session")


@pytest.mark.parametrize("overrides", [{}, RESEND])
async def test_a_new_answer_replaces_the_old_one_and_the_question_stays(chat, overrides) -> None:
    chat.model.answer = "original answer"
    first = await chat.ask("what is 2+2?")
    await chat.page.until_type("session_meta")
    chat.model.answer = "new answer"

    again = await chat.regenerate(first, **overrides)

    assert again.frames[0]["type"] == "session"
    assert _opening(again)["regenerate"] is True
    assert _opening(again)["regenerated_from_message_id"] == first.question_id
    assert _opening(again)["superseded_turn_id"] == first.id
    assert await _rows(chat, first.session_id) == [
        (first.question_id, "user", "what is 2+2?"),
        (again.answer_id, "assistant", "new answer"),
    ]
    assert again.answer_id != first.answer_id
    # The conversation has its name already.
    assert len(chat.titles.requests) == 1


async def test_the_model_reads_the_question_once_and_not_the_replaced_answer(chat) -> None:
    chat.model.answer = "earlier answer"
    earlier = await chat.ask("earlier question")
    chat.model.answer = "replaced answer"
    turn = await chat.ask("what is 2+2?", session_id=earlier.session_id)

    await chat.regenerate(await chat.regenerate(turn), **RESEND)

    _, asked, again, resent = [
        [
            (row["role"], row["content"])
            for row in request["messages"]
            if row["role"] != "system" and "[Runtime context" not in row["content"]
        ]
        for request in chat.model.requests
    ]
    assert asked[:2] == [("user", "earlier question"), ("assistant", "earlier answer")]
    assert asked[2][0] == "user"
    assert asked[2][1].count("what is 2+2?") == 1
    assert len(asked) == 3
    assert again == resent == asked


async def test_a_question_whose_answer_was_never_saved_is_answered(chat) -> None:
    session = await chat.store.create_session()
    question = await chat.store.add_message(session["id"], "user", "what is 2+2?")
    lost = Turn("", session["id"], [{"metadata": {"user_message_id": question}}])

    again = await chat.regenerate(lost)

    assert _opening(again)["regenerated_from_message_id"] == question
    assert await _rows(chat, session["id"]) == [
        (question, "user", "what is 2+2?"),
        (again.answer_id, "assistant", "ok"),
    ]


@pytest.mark.parametrize("answered", [True, False])
async def test_a_caller_that_names_no_message_gets_an_answer_to_the_newest_question(
    chat, answered
) -> None:
    """The Python interface can leave the message out; a page always names it."""
    earlier = await chat.ask("earlier question")
    if answered:
        turn = await chat.ask("what is 2+2?", session_id=earlier.session_id)
        question_id = turn.question_id
    else:
        question_id = await chat.store.add_message(
            earlier.session_id, "user", "what is 2+2?"
        )
    chat.model.answer = "new answer"

    _session, again = await chat.runtime.regenerate_last_turn(earlier.session_id)
    service = turn_application_service(chat.runtime)
    async for _event in service.subscribe_turn(again["id"], after_seq=0):
        pass

    assert [row[1:] for row in await _rows(chat, earlier.session_id)] == [
        ("user", "earlier question"),
        ("assistant", "ok"),
        ("user", "what is 2+2?"),
        ("assistant", "new answer"),
    ]
    question, answer = (await chat.saved(earlier.session_id))["messages"][-2:]
    assert question["id"] == answer["parent_message_id"] == question_id
    assert chat.model.prompt.count("what is 2+2?") == 1


async def test_a_new_answer_has_the_tools_libraries_and_files_of_the_conversation(
    open_chat, add_library
) -> None:
    add_library("kb1")
    tutor = RecordingTutor()
    chat = open_chat(tutor=tutor)
    file = upload("a", "a.txt", "text/plain", b"body text")
    turn = await chat.ask("Why?", tools=["rag"], knowledge_bases=["kb1"], attachments=[file])

    await chat.regenerate(turn)

    again = tutor.contexts[1]
    assert (again.session_id, again.user_message) == (
        turn.session_id,
        tutor.contexts[0].user_message,
    )
    assert "Why?" in again.user_message
    assert again.active_capability == "chat"
    assert again.enabled_tools == ["rag"]
    assert again.knowledge_bases == ["kb1"]
    assert again.language == "en"
    assert [(a.type, a.filename) for a in again.attachments] == [("file", "a.txt")]


@pytest.mark.parametrize("overrides", [{}, RESEND])
async def test_a_new_answer_reads_the_files_of_the_question_again(open_chat, overrides) -> None:
    """The saved question also holds what an earlier turn read from the file.

    Sending those fields back once made the request invalid: the page waited forever.
    """
    tutor = RecordingTutor()
    chat = open_chat(tutor=tutor)
    file = upload("notes", "notes.txt", "text/plain", b"body text")
    turn = await chat.ask("Summarise", attachments=[file])
    [saved] = (await chat.saved(turn.session_id))["messages"][0]["attachments"]
    assert (saved["extracted_text"], saved["base64"]) == ("body text", "")
    assert saved["extracted_chars"] == len("body text")
    outdated = json.dumps([{**saved, "extracted_text": "read by an older parser"}])
    with closing(sqlite3.connect(chat.store.db_path)) as database, database:
        database.execute(
            "UPDATE messages SET attachments_json = ? WHERE id = ?", (outdated, turn.question_id)
        )

    await chat.regenerate(turn, **overrides)

    [given] = tutor.contexts[1].attachments
    assert (given.type, given.id, given.url) == ("file", file["upload_id"], saved["url"])
    assert (given.filename, given.mime_type) == ("notes.txt", "text/plain")
    assert given.extracted_text == "body text"


async def test_what_is_chosen_for_the_new_answer_wins_over_the_conversation(
    open_chat, add_library
) -> None:
    add_library("kb1")
    interface_settings.update_ui_settings({"response_language": "zh"})
    tutor = RecordingTutor()
    # Ordinary chat has no options of its own, so another capability takes them here.
    chat = open_chat(tutor=tutor, capability="lesson")
    turn = await chat.ask(capability="lesson", tools=["rag"], knowledge_bases=["kb1"])

    again = await chat.regenerate(
        turn,
        tools=["web_search"],
        knowledge_bases=[],
        language="zh",
        config={"temperature": 0.2},
    )

    used = tutor.contexts[1]
    assert used.enabled_tools == ["web_search"]
    assert used.knowledge_bases == []
    assert used.language == "zh"
    assert used.config_overrides == {"temperature": 0.2}
    # It is still a new answer to the same question.
    assert _opening(again)["regenerate"] is True
    assert [row[0] for row in await _rows(chat, turn.session_id)] == [
        turn.question_id,
        again.answer_id,
    ]


@pytest.fixture
def student(make_user):
    """An account that may use both models of the site."""
    user = make_user("student")
    models = [
        {"profile_id": model["profile_id"], "model_ids": [model["model_id"]]}
        for model in (DEFAULT_MODEL, OTHER_MODEL)
    ]
    save_grant(user.id, {"models": {"llm": models}})
    return user.id


@pytest.fixture
def chat_of_student(open_chat, student):
    with account_context(student):
        store = get_session_store()
    return open_chat(account=student, store=store)


@pytest.mark.parametrize("overrides", [{}, RESEND])
async def test_the_old_answer_stays_when_the_model_is_no_longer_allowed(
    chat_of_student, student, overrides
) -> None:
    chat = chat_of_student
    chat.model.answer = "4"
    turn = await chat.ask("what is 2+2?", llm_selection=OTHER_MODEL)
    before = await _rows(chat, turn.session_id)
    grant = load_grant(student)
    grant["models"]["llm"] = [
        item for item in grant["models"]["llm"] if item["profile_id"] != OTHER_MODEL["profile_id"]
    ]
    save_grant(student, grant)

    refusal = await chat.regenerate_refusal(turn, **overrides, llm_selection=OTHER_MODEL)

    assert refusal["error_code"] == "regenerate_rejected"
    assert (
        refusal["message"]
        == "This model is not available to your account. Please choose another model or contact an administrator."
    )
    assert await _rows(chat, turn.session_id) == before
    assert before[-1] == (turn.answer_id, "assistant", "4")
    assert await chat.store.get_active_turn(turn.session_id) is None
    assert len(chat.model.requests) == 1
    # The learner can try again with a model that is allowed.
    chat.model.answer = "four"
    await chat.regenerate(turn, **overrides, llm_selection=DEFAULT_MODEL)
    assert (await _rows(chat, turn.session_id))[-1][2] == "four"


@pytest.mark.parametrize("overrides", [{}, RESEND])
async def test_the_old_answer_stays_when_the_conversation_is_in_another_workspace(
    chat, overrides
) -> None:
    """The page was opened before the conversation was moved."""
    chat.model.answer = "4"
    turn = await chat.ask("what is 2+2?")
    before = await _rows(chat, turn.session_id)
    workspace = get_content_workspace_service().create_workspace("Moved to")["workspace_id"]
    await chat.store.update_session_preferences(turn.session_id, {"workspace_id": workspace})

    refusal = await chat.regenerate_refusal(turn, **overrides)

    assert refusal["error_code"] == "regenerate_rejected"
    assert refusal["message"] == "Conversations in explicit content workspaces are unsupported."
    assert await _rows(chat, turn.session_id) == before
    assert before[-1] == (turn.answer_id, "assistant", "4")
    assert await chat.store.get_active_turn(turn.session_id) is None
    assert len(chat.model.requests) == 1
