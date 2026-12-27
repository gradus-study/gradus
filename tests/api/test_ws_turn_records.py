# MIT-licensed project file (not derived from DeepTutor sources).
"""What a page is shown of a turn, what is saved of it, and what the tutor is given."""

from __future__ import annotations

import pytest
import yaml

from deeptutor.services.config import loader
from deeptutor.services.session.model_history import SOURCE_MESSAGE_METADATA_KEY
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from deeptutor.services.setup.init import DEFAULT_AGENTS_SETTINGS
from tests._support.chat import OTHER_MODEL, RecordingTutor, model_catalog
from tests._support.model_server import prompt_text

pytestmark = pytest.mark.asyncio


async def test_an_answer_is_shown_and_saved(open_chat) -> None:
    chat = open_chat(tutor=RecordingTutor())
    turn = await chat.ask("Hello, I'm Frank", client_submission_id="browser-submission-123")

    assert [frame["type"] for frame in turn.frames] == ["session", "content", "done"]
    assert turn.frames[1]["content"] == "ok"
    question, answer = (await chat.saved(turn.session_id))["messages"]
    assert (question["role"], question["content"]) == ("user", "Hello, I'm Frank")
    assert (answer["role"], answer["content"]) == ("assistant", "ok")
    # The page gives its own messages these ids instead of loading the conversation again.
    assert (turn.question_id, turn.answer_id) == (question["id"], answer["id"])
    # By this a page that lost the connection finds the message it had sent.
    assert question["metadata"]["client_submission_id"] == "browser-submission-123"
    assert question["metadata"]["turn_id"] == turn.id
    saved = await chat.store.get_turn(turn.id)
    assert saved is not None
    assert saved["status"] == "completed"


@pytest.fixture
def agent_settings(tmp_path, monkeypatch) -> None:
    """The settings file that the server writes when it starts."""
    folder = loader.get_runtime_settings_dir(tmp_path)
    folder.mkdir(parents=True)
    (folder / "agents.yaml").write_text(yaml.safe_dump(DEFAULT_AGENTS_SETTINGS))
    # The installation's folder, fixed when the module was imported.
    monkeypatch.setattr(loader, "PROJECT_ROOT", tmp_path)


@pytest.mark.usefixtures("agent_settings")
async def test_a_page_is_not_shown_how_a_long_conversation_is_shortened(
    open_chat, casdoor_models
) -> None:
    chat = open_chat(tutor=RecordingTutor())
    catalog = model_catalog()
    catalog["services"]["llm"]["profiles"][1]["models"][0]["context_window"] = 1000
    casdoor_models(catalog)
    long_question = "word " * 300
    first = await chat.ask(long_question, llm_selection=OTHER_MODEL)
    await chat.ask(long_question, session_id=first.session_id)

    last = await chat.ask("And now?", session_id=first.session_id)

    assert (await chat.saved(first.session_id))["compressed_summary"] == chat.titles.answer
    assert [frame["type"] for frame in last.frames] == ["session", "content", "done"]


async def test_a_page_is_told_that_a_turn_failed_but_not_the_internal_reason(open_chat) -> None:
    async def tutor(_context, _stream) -> None:
        raise RuntimeError("cannot open /srv/private/chat.db")

    chat = open_chat(tutor=tutor)
    chat.page.send("start_turn", content="Why?", tools=[], language="en")
    done = await chat.page.until_type("done")

    [error] = [frame for frame in chat.page.frames if frame["type"] == "error"]
    assert error["content"].startswith("Something went wrong")
    assert done["metadata"]["status"] == "failed"
    turn = await chat.store.get_turn(done["turn_id"])
    assert turn is not None
    assert (turn["status"], turn["error"]) == ("failed", error["content"])
    assert "/srv/private" not in str(chat.page.frames)


async def test_the_choices_of_a_message_are_saved_with_the_conversation(chat) -> None:
    turn = await chat.ask(capability=None, persona="", mastery_path_id="path-1")

    preferences = (await chat.saved(turn.session_id))["preferences"]
    references = {
        "history_references": [],
        "book_references": [],
        "question_notebook_references": [],
    }
    # No learning mode: the tools read its absence as "enforce nothing".
    assert preferences == {
        "capability": "chat",
        "answer_by": "",
        "tools": [],
        "knowledge_bases": [],
        "language": "en",
        "persona": "",
        "mastery_path_id": "path-1",
        "workspace_id": "",
        **references,
        "workspace_dependencies": {**references, "knowledge_bases": []},
    }


async def test_the_request_is_saved_with_its_question(chat) -> None:
    card_answer = {"question_id": "question-1", "text": "B"}
    turn = await chat.ask(
        mastery_path_id="path-1",
        mastery_answer=card_answer,
        book_references=[{"book_id": "book-1", "page_ids": ["page-1"]}],
    )

    snapshot = await chat.snapshot(turn)
    assert snapshot["masteryPathId"] == "path-1"
    assert snapshot["masteryAnswer"] == card_answer
    # Generated books were retired; a page may still name one.
    assert snapshot["bookReferences"] == []
    retired = {"consultPartnerId", "partnerDiscussionGroupId", "partnerGroupReferences"}
    assert not snapshot.keys() & {*retired, "answerBy"}


async def test_the_tutor_is_given_the_question_without_retired_references(open_chat) -> None:
    tutor = RecordingTutor()
    await open_chat(tutor=tutor).ask(
        "Hello, I'm Frank",
        mastery_path_id="path-1",
        book_references=[{"book_id": "book-1", "page_ids": ["page-1"]}],
    )

    [context] = tutor.contexts
    assert context.user_message == "Hello, I'm Frank"
    assert context.metadata["mastery_path_id"] == "path-1"
    assert context.metadata["book_references"] == []
    assert context.metadata.get("source_index", {}) == {}
    assert context.source_manifest == ""
    assert context.config_overrides == {}


async def test_the_tutor_sees_the_tasks_of_the_workspace_and_of_the_conversation(chat) -> None:
    from deeptutor.services.task_board import CreateCard, UpdateCard, get_task_board_store

    board = get_task_board_store()
    shared = board.create(CreateCard(title="Shared workspace task")).cards[-1]
    board.update(shared.id, UpdateCard(workspace_id=""))
    linked = board.create(CreateCard(title="Conversation task")).cards[-1]

    turn = await chat.ask(config={"linked_task_ids": [linked.id]})

    task = '"title": "%s", "status": "todo", "note": "", "linked_to_conversation": %s'
    assert task % ("Shared workspace task", "false") in chat.model.prompt
    assert task % ("Conversation task", "true") in chat.model.prompt
    [link] = board.read().session_links
    assert (link.session_id, link.task_ids) == (turn.session_id, [linked.id])
    assert (await chat.snapshot(turn))["config"] == {}


async def test_a_conversation_is_named_after_its_first_answer_was_shown(chat) -> None:
    """The page would otherwise wait for the title before it can send the next message."""
    chat.titles.may_finish.clear()
    turn = await chat.ask("Why does fork() return twice?")
    assert (await chat.saved(turn.session_id))["title"] == "New conversation"

    chat.titles.may_finish.set()
    named = await chat.page.until_type("session_meta")

    assert named["metadata"]["title"] == "A short title"
    assert named["seq"] > turn.frames[-1]["seq"]
    assert (await chat.saved(turn.session_id))["title"] == "A short title"
    assert "Why does fork() return twice?" in chat.titles.prompt


async def test_the_end_of_a_turn_is_the_same_after_the_server_restarted(
    open_chat, tmp_path
) -> None:
    chat = open_chat()
    turn = await chat.ask()
    await chat.page.until_type("session_meta")
    await chat.close()
    chat.pages.clear()

    page = open_chat(store=SQLiteSessionStore(tmp_path / "chat.db")).open_page()
    page.send("subscribe_turn", turn_id=turn.id)
    done = await page.until_type("done")

    assert done["seq"] == turn.frames[-1]["seq"] > 0
    assert done["metadata"] == turn.ending


async def test_the_model_reads_its_own_reasoning_again_but_a_page_never_does(chat) -> None:
    chat.model.reasoning = "private reasoning"
    chat.model.answer = "A direct answer"
    turn = await chat.ask("Why twice?")

    kept = (await chat.store.get_messages_for_context(turn.session_id))[-1]["metadata"]
    assert kept["provider_response_state"] == {"reasoning_content": "private reasoning"}
    *_, question, answer = kept["model_turn"]["messages"]
    assert (question["role"], question["content"]) == ("user", "Why twice?")
    assert (answer["role"], answer["content"]) == ("assistant", "A direct answer")
    shown = (await chat.saved(turn.session_id))["messages"][-1]["metadata"]
    assert not {"provider_response_state", "model_turn"} & shown.keys()


async def test_the_context_of_a_quiz_question_opens_the_conversation_about_it(chat) -> None:
    quiz = {
        "parent_quiz_session_id": "quiz_session_1",
        "question_id": "q_2",
        "question_type": "choice",
        "question": "Which criterion best describes density?",
        "options": {"B": "Informative value", "C": "Relevant content without redundancy"},
        "user_answer": "B",
        "correct_answer": "C",
    }
    first = await chat.ask("Why is my answer wrong?", followup_question_context=quiz)
    second = await chat.ask("And B?", session_id=first.session_id, followup_question_context=quiz)
    # Every version of the first question follows the same context.
    await chat.ask(
        "Why is B wrong?",
        session_id=first.session_id,
        edited_message_id=first.question_id,
        newest_seen_message_id=second.answer_id,
        followup_question_context=quiz,
    )

    rows = (await chat.saved(first.session_id))["messages"]
    assert [row["role"] for row in rows] == ["system"] + ["user", "assistant"] * 3
    for text in [rows[0]["content"], *map(prompt_text, chat.model.requests)]:
        assert text.count("Question Follow-up Context") == 1
        assert text.count("Which criterion best describes density?") == 1
        assert "User answer: B" in text


async def test_the_tutor_knows_which_quiz_question_is_asked_about(open_chat) -> None:
    tutor = RecordingTutor()
    await open_chat(tutor=tutor).ask(
        followup_question_context={"question_id": "q_2", "question": "What is density?"}
    )

    [context] = tutor.contexts
    assert context.metadata["question_followup_context"]["question_id"] == "q_2"
    assert context.config_overrides == {}


async def test_research_without_its_settings_is_refused(chat) -> None:
    refusal = await chat.refusal("Research transformers", capability="deep_research")

    assert refusal["error_code"] == "start_turn_rejected"
    assert refusal["message"].startswith("Invalid deep research config")


async def test_a_conversation_stays_with_research_and_its_tools(open_chat) -> None:
    chat = open_chat(tutor=RecordingTutor(), capability="deep_research")
    turn = await chat.ask(
        "Research transformers",
        capability="deep_research",
        tools=["rag", "web_search"],
        config={"mode": "report", "depth": "standard"},
    )

    preferences = (await chat.saved(turn.session_id))["preferences"]
    assert preferences["capability"] == "deep_research"
    assert preferences["tools"] == ["rag", "web_search"]


SELECTION = {
    "selected_text": "fork() returns in two processes.",
    "source_message_text": "In Unix, fork() returns in two processes.",
    "source_message_role": "assistant",
}


@pytest.mark.parametrize("extra", [{}, {"selection_tutor_context": SELECTION}])
async def test_references_to_the_retired_memory_change_nothing(chat, extra) -> None:
    """Older pages still send them."""
    # Only the very first conversation of an installation is also about its setup.
    await chat.ask()
    turns = [
        await chat.ask("Go on", **extra),
        await chat.ask("Go on", memory_references=["preferences"], **extra),
    ]

    without, naming = [
        str(request).replace(turn.session_id, "session").replace(turn.id, "turn")
        for turn, request in zip(turns, chat.model.requests[1:], strict=True)
    ]
    assert naming == without
    assert "journal" not in naming.lower()


async def test_an_answer_in_a_side_chat_remembers_the_message_it_is_about(chat) -> None:
    chat.model.answer = "It returns twice."
    parent = await chat.ask("What does fork() do?")
    source = {
        "scope": "conversation",
        "parent_session_id": parent.session_id,
        "quoted_message_id": parent.answer_id,
    }

    side = await chat.ask("Why twice?", selection_tutor_context=source)

    assert side.session_id != parent.session_id
    answer = (await chat.store.get_messages(side.session_id))[-1]
    assert answer["metadata"][SOURCE_MESSAGE_METADATA_KEY] == {
        "message_id": parent.answer_id,
        "role": "assistant",
    }
