# Modified by the Gradus project, 2026.
"""Resending a failed question: the choices saved with it are used, whatever was chosen since."""

from __future__ import annotations

import pytest
import pytest_asyncio

from deeptutor.services.persona import get_persona_service
from deeptutor.services.settings import interface_settings
from deeptutor.services.workspace.resources import current_resources
from tests._support.chat import DEFAULT_MODEL, OTHER_MODEL, RecordingTutor, Turn

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def lesson_request_schema(monkeypatch):
    """The scripted lesson tutor accepts one option, unlike ordinary chat."""
    from deeptutor.runtime import request_contracts

    schemas = dict(request_contracts.CAPABILITY_REQUEST_SCHEMAS)
    schemas["lesson"] = {"properties": {"steps": {"type": "integer"}}}
    monkeypatch.setattr(request_contracts, "CAPABILITY_REQUEST_SCHEMAS", schemas)


class Tutor(RecordingTutor):
    """Also keeps which skills and MCP servers each turn could reach."""

    def __init__(self) -> None:
        super().__init__()
        self.reach: list[tuple[list[str] | None, list[str] | None]] = []

    async def __call__(self, context, stream) -> None:
        resources = current_resources()
        self.reach.append((resources.skills, resources.mcp))
        await super().__call__(context, stream)


async def _saved_turn(chat, snapshot, capability="chat") -> Turn:
    """An answered question as an earlier version of the server left it."""
    session = await chat.store.create_session()
    question = await chat.store.add_message(
        session["id"],
        "user",
        "what is 2+2?",
        capability=capability,
        metadata={"request_snapshot": snapshot},
    )
    answer = await chat.store.add_message(session["id"], "assistant", "4", capability=capability)
    ending = {"user_message_id": question, "assistant_message_id": answer}
    return Turn("", session["id"], [{"metadata": ending}])


@pytest.fixture
def libraries(add_library) -> None:
    for name in ("old-kb", "new-kb"):
        add_library(name)


@pytest_asyncio.fixture
async def changed_since(open_chat, libraries):
    """A question sent with choices that the conversation no longer has."""
    get_persona_service().create("examiner", "Asks", "Ask one question at a time.")
    tutor = Tutor()
    # Ordinary chat has no options of its own, so another capability takes them here.
    chat = open_chat(tutor=tutor, capability="lesson")
    earlier = await chat.ask("earlier question", capability="lesson")
    turn = await chat.ask(
        capability="lesson",
        tools=["web_search"],
        knowledge_bases=["old-kb"],
        config={"steps": 3},
        history_references=[earlier.session_id],
        question_notebook_references=[42],
        skills=[],
        mcp=["server-1"],
        persona="",
        llm_selection=OTHER_MODEL,
        mastery_session_mode="study",
    )
    since = {
        "tools": ["brainstorm"],
        "knowledge_bases": ["new-kb"],
        "skills": ["current-skill"],
        "mcp": [],
        "history_references": [],
        "persona": "examiner",
        "llm_selection": DEFAULT_MODEL,
        "mastery_path_id": "path-of-now",
        "mastery_session_mode": "review",
    }
    await chat.store.update_session_preferences(turn.session_id, since)
    return chat, tutor, turn, since, earlier.session_id


async def test_a_resend_uses_the_choices_saved_with_the_question(changed_since) -> None:
    chat, tutor, turn, since, earlier = changed_since
    saved = await chat.snapshot(turn)

    await chat.regenerate(turn, replay_snapshot=True)

    used, told = tutor.contexts[-1], tutor.contexts[-1].metadata
    assert used.active_capability == "lesson"
    assert used.enabled_tools == ["web_search"]
    assert used.knowledge_bases == ["old-kb"]
    assert used.language == "en"
    assert used.config_overrides == {"steps": 3}
    assert told["history_references"] == [earlier]
    assert told["question_notebook_references"] == [42]
    assert tutor.reach[-1] == (None, ["server-1"])
    assert told["active_persona"] == ""
    assert told["llm_selection"] == OTHER_MODEL
    assert told["mastery_mode"] is False
    assert told["mastery_path_id"] == ""
    assert told["mastery_session_mode"] == "study"
    # The choices made since are those of the next question.
    preferences = (await chat.saved(turn.session_id))["preferences"]
    kept = {name: value for name, value in since.items() if name != "llm_selection"}
    assert {name: preferences[name] for name in kept} == kept
    assert await chat.snapshot(turn) == saved


@pytest.mark.parametrize("replay_snapshot", [False, True])
async def test_branch_selection_api_state_survives_resend_and_regeneration(
    open_chat, monkeypatch, replay_snapshot
) -> None:
    from deeptutor.api.routers import sessions as sessions_router

    tutor = RecordingTutor()
    chat = open_chat(tutor=tutor)
    turn = await chat.ask("question")
    messages = (await chat.saved(turn.session_id))["messages"]
    selected = {str(turn.question_id): turn.answer_id}
    monkeypatch.setattr(sessions_router, "get_sqlite_session_store", lambda: chat.store)

    response = await sessions_router.update_branch_selection(
        turn.session_id,
        sessions_router.BranchSelectionRequest(selected_branches=selected),
    )
    await chat.regenerate(turn, replay_snapshot=replay_snapshot)

    assert response == {"selected_branches": selected}
    saved = await chat.saved(turn.session_id)
    assert saved["preferences"]["selected_branches"] == selected
    assert saved["messages"][0]["id"] == messages[0]["id"]
    assert tutor.contexts[-1].user_message == "question"


async def test_imported_legacy_session_can_be_replayed(open_chat) -> None:
    tutor = RecordingTutor()
    chat = open_chat(tutor=tutor)
    session_id = "legacy-replay-session"
    await chat.store.import_legacy_session(
        session_id=session_id,
        title="Imported",
        created_at=1,
        updated_at=2,
        preferences={
            "capability": "chat",
            "tools": [],
            "knowledge_bases": [],
            "legacy_chat_settings": {"enable_web_search": False},
            "legacy_migrated": True,
        },
        messages=[
            {"role": "user", "content": "legacy question", "created_at": 1},
            {"role": "assistant", "content": "old answer", "created_at": 2},
        ],
    )

    detail = await chat.saved(session_id)
    answer_id = detail["messages"][-1]["id"]
    await chat._turn(
        "regenerate",
        session_id=session_id,
        message_id=answer_id,
        newest_seen_message_id=answer_id,
        overrides={},
    )

    [context] = tutor.contexts
    assert context.user_message == "legacy question"
    detail = await chat.store.get_session(session_id)
    assert detail["preferences"]["legacy_migrated"] is True


async def test_a_plain_new_answer_uses_the_choices_of_the_conversation(changed_since) -> None:
    chat, tutor, turn, _since, _earlier = changed_since

    await chat.regenerate(turn)

    used, told = tutor.contexts[-1], tutor.contexts[-1].metadata
    assert used.active_capability == "lesson"
    assert used.enabled_tools == ["brainstorm"]
    assert used.knowledge_bases == ["new-kb"]
    assert used.language == "en"
    assert used.config_overrides == {}
    assert told["history_references"] == []
    assert told["question_notebook_references"] == []
    assert tutor.reach[-1] == (["current-skill"], None)
    assert told["active_persona"] == "examiner"
    assert told["mastery_session_mode"] == "review"


@pytest.mark.usefixtures("libraries")
async def test_what_is_cleared_for_a_resend_is_not_taken_from_the_saved_question(
    open_chat,
) -> None:
    get_persona_service().create("socratic", "Asks", "Answer every question with a question.")
    interface_settings.update_ui_settings({"response_language": "fr"})
    tutor = RecordingTutor()
    chat = open_chat(tutor=tutor, capability="lesson")
    turn = await chat.ask(
        capability="lesson",
        tools=["web_search"],
        knowledge_bases=["old-kb"],
        config={"steps": 3},
        persona="socratic",
        llm_selection=OTHER_MODEL,
    )
    assert tutor.contexts[0].metadata["active_persona"] == "socratic"

    await chat.regenerate(
        turn,
        replay_snapshot=True,
        tools=[],
        knowledge_bases=[],
        language="fr",
        config={},
        persona="",
        llm_selection=DEFAULT_MODEL,
    )

    used = tutor.contexts[1]
    assert used.enabled_tools == []
    assert used.knowledge_bases == []
    assert used.language == "fr"
    assert used.config_overrides == {}
    assert used.metadata["active_persona"] == ""
    assert used.metadata["llm_selection"] == DEFAULT_MODEL


@pytest.mark.parametrize("replay", [False, True])
@pytest.mark.parametrize(
    "saved_config",
    [{"partner_group_references": []}, {"future_unknown": None}],
)
async def test_unknown_saved_config_is_refused_even_when_empty(open_chat, replay, saved_config):
    tutor = RecordingTutor()
    chat = open_chat(tutor=tutor)
    snapshot = {"capability": "chat", "config": saved_config}
    turn = await _saved_turn(chat, snapshot)

    refusal = await chat.regenerate_refusal(turn, replay_snapshot=replay)

    assert refusal["error_code"] == "regenerate_rejected"
    assert next(iter(saved_config)) in refusal["message"]
    assert tutor.contexts == []
    question, answer = (await chat.saved(turn.session_id))["messages"]
    assert answer["content"] == "4"
    assert question["metadata"]["request_snapshot"] == snapshot


@pytest.mark.parametrize("overrides", [{}, {"replay_snapshot": True}])
@pytest.mark.parametrize("retired_answer_by", ["partner:retired", "subagent:Codex"])
async def test_a_question_saved_with_retired_options_is_refused_without_discarding_it(
    open_chat, overrides, retired_answer_by
) -> None:
    """Retired partner options in a saved question fail before replacing its answer."""
    tutor = RecordingTutor()
    chat = open_chat(tutor=tutor)
    snapshot = {
        "capability": "chat",
        "language": "zh",
        "config": {
            "consult_partner_id": "old-partner",
            "partner_discussion_group_id": "old-group",
            "partner_group_references": [{"group_id": "old-group", "session_key": "s1"}],
            "answer_by": retired_answer_by,
            "subagent_consult_budget": 3,
        },
        "consultPartnerId": "old-partner",
        "partnerDiscussionGroupId": "old-group",
        "answerBy": retired_answer_by,
        "notebookReferences": [{"notebook_id": "notebook-1", "record_ids": ["r1"]}],
        "partnerGroupReferences": [{"group_id": "group-1", "session_key": "s1"}],
        "courseId": "",
    }
    turn = await _saved_turn(chat, snapshot)

    refusal = await chat.regenerate_refusal(turn, **overrides)
    assert refusal["error_code"] == "regenerate_rejected"
    assert "partnerGroupReferences" in refusal["message"]

    assert tutor.contexts == []
    question, answer = (await chat.saved(turn.session_id))["messages"]
    assert (question["id"], answer["content"]) == (turn.question_id, "4")
    assert question["metadata"]["request_snapshot"] == snapshot


@pytest.mark.parametrize("replay", [False, True])
@pytest.mark.parametrize(
    ("location", "saved_options", "error"),
    [
        ("preferences", {"partner_group_references": []}, "partner_group_references"),
        ("preferences", {"history_references": ["partner:p1:web:s1"]}, "partner history"),
        ("snapshot", {"historyReferences": ["partner:p1:web:s1"]}, "partner history"),
        ("preferences", {"unknown_option": []}, "unknown_option"),
        ("snapshot", {"unknownOption": []}, "unknownOption"),
    ],
)
async def test_retired_saved_references_are_refused_before_replacing_the_answer(
    open_chat, replay, location, saved_options, error
):
    tutor = RecordingTutor()
    chat = open_chat(tutor=tutor)
    snapshot = {"capability": "chat", **(saved_options if location == "snapshot" else {})}
    turn = await _saved_turn(chat, snapshot)
    if location == "preferences":
        await chat.store.update_session_preferences(turn.session_id, saved_options)
    original = (await chat.saved(turn.session_id))["messages"]

    refusal = await chat.regenerate_refusal(turn, replay_snapshot=replay)

    assert refusal["error_code"] == "regenerate_rejected"
    assert error in refusal["message"]
    assert tutor.contexts == []
    assert (await chat.saved(turn.session_id))["messages"] == original


@pytest.mark.parametrize("replay", [False, True])
async def test_session_organization_and_provenance_do_not_become_turn_options(open_chat, replay):
    tutor = RecordingTutor()
    chat = open_chat(tutor=tutor)
    turn = await _saved_turn(chat, {"capability": "chat", "historyReferences": []})
    preferences = {
        "pinned": True,
        "archived": False,
        "session_kind": "chat",
        "import": {"source": "synthetic"},
        "workspace_dependencies": {"knowledge_bases": ["old-kb"]},
    }
    await chat.store.update_session_preferences(turn.session_id, preferences)

    await chat.regenerate(turn, replay_snapshot=replay)

    [context] = tutor.contexts
    assert context.config_overrides == {}
    assert context.metadata["history_references"] == []
    assert context.knowledge_bases == []
    saved = await chat.saved(turn.session_id)
    assert saved["messages"][-1]["content"] == "ok"
    for key, value in preferences.items():
        assert saved["preferences"][key] == value


async def test_a_new_answer_stays_in_the_course_of_its_question(open_chat) -> None:
    """The conversation itself does not remember the course."""
    tutor = RecordingTutor()
    chat = open_chat(tutor=tutor)
    turn = await _saved_turn(chat, {"masteryPathId": "path-1"})

    await chat.regenerate(turn)

    assert tutor.contexts[0].metadata["mastery_path_id"] == "path-1"


async def test_a_resend_leaves_only_its_model_with_the_conversation(chat) -> None:
    """The model that worked stays after a reload; other choices made since are left alone."""
    turn = await chat.ask("what is 2+2?", llm_selection=DEFAULT_MODEL)
    since = {"language": "zh", "tools": ["rag"]}
    await chat.store.update_session_preferences(turn.session_id, since)
    chat.model.answer = "resent answer"

    await chat.regenerate(turn, replay_snapshot=True, llm_selection=OTHER_MODEL)

    assert chat.model.requests[-1]["model"] == "anthropic/claude-sonnet-4"
    saved = await chat.saved(turn.session_id)
    assert saved["messages"][-1]["content"] == "resent answer"
    assert saved["preferences"]["llm_selection"] == OTHER_MODEL
    assert {name: saved["preferences"][name] for name in since} == since
