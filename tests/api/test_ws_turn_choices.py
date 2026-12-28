# MIT-licensed project file (not derived from DeepTutor sources).
"""What a page chooses for a conversation: the model, the persona, who answers and the mode."""

from __future__ import annotations

import json

import pytest

from deeptutor.access.knowledge import current_kb_manager
from deeptutor.services.persona import get_persona_service
from tests._support.chat import DEFAULT_MODEL, OTHER_MODEL, RecordingTutor

pytestmark = pytest.mark.asyncio

OPENAI = ("https://api.openai.com/v1/chat/completions", "gpt-4o-mini")
OPENROUTER = ("https://openrouter.ai/api/v1/chat/completions", "anthropic/claude-sonnet-4")


def _asked(model) -> list[tuple[str, str]]:
    """The address and the model of every request, oldest first."""
    return [
        (url, request["model"]) for url, request in zip(model.urls, model.requests, strict=True)
    ]


async def test_the_chosen_model_answers_and_names_the_conversation(chat) -> None:
    turn = await chat.ask(llm_selection=OTHER_MODEL)
    await chat.page.until_type("session_meta")

    assert _asked(chat.model) == [OPENROUTER]
    assert _asked(chat.titles) == [OPENROUTER]
    assert (await chat.saved(turn.session_id))["preferences"]["llm_selection"] == OTHER_MODEL
    assert (await chat.snapshot(turn))["llmSelection"] == OTHER_MODEL


async def test_the_tutor_is_told_which_model_was_chosen(open_chat) -> None:
    tutor = RecordingTutor()
    await open_chat(tutor=tutor).ask(llm_selection=OTHER_MODEL)

    told = tutor.contexts[0].metadata
    assert told["llm_selection"] == OTHER_MODEL
    assert (told["llm_provider"], told["llm_model"]) == ("openrouter", "anthropic/claude-sonnet-4")


async def test_a_model_chosen_in_one_conversation_is_not_used_in_another(chat) -> None:
    await chat.ask(llm_selection=OTHER_MODEL)
    await chat.ask()

    assert _asked(chat.model) == [OPENROUTER, OPENAI]


async def test_a_model_the_site_does_not_offer_is_refused(chat, monkeypatch) -> None:
    monkeypatch.setattr(
        "deeptutor.services.settings.interface_settings.get_turn_response_language",
        lambda: "zh",
    )
    refusal = await chat.refusal(
        llm_selection={"profile_id": "p-alt", "model_id": "m-default"},
    )

    assert refusal["error_code"] == "start_turn_rejected"
    assert refusal["message"] == "这个模型没有授权给你，请换一个模型，或联系管理员。"
    assert chat.model.requests == []


async def test_the_model_can_be_changed_within_a_conversation(chat) -> None:
    first = await chat.ask(llm_selection=DEFAULT_MODEL)
    second = await chat.ask(session_id=first.session_id, llm_selection=OTHER_MODEL)

    assert second.session_id == first.session_id
    assert _asked(chat.model) == [OPENAI, OPENROUTER]
    assert (await chat.saved(first.session_id))["preferences"]["llm_selection"] == OTHER_MODEL
    assert (await chat.snapshot(first))["llmSelection"] == DEFAULT_MODEL
    assert (await chat.snapshot(second))["llmSelection"] == OTHER_MODEL


@pytest.mark.parametrize(
    ("overrides", "used"), [({}, OPENROUTER), ({"llm_selection": DEFAULT_MODEL}, OPENAI)]
)
async def test_a_new_answer_uses_the_model_of_its_question_unless_another_is_named(
    chat, overrides, used
) -> None:
    turn = await chat.ask(llm_selection=OTHER_MODEL)
    await chat.store.update_session_preferences(turn.session_id, {"llm_selection": DEFAULT_MODEL})

    await chat.regenerate(turn, **overrides)

    assert _asked(chat.model) == [OPENROUTER, used]


async def test_a_persona_lasts_until_the_learner_returns_to_the_default(chat) -> None:
    get_persona_service().create("socratic", "Asks", "Answer every question with a question.")
    chosen = await chat.ask(persona="socratic")
    kept = await chat.ask(session_id=chosen.session_id)
    assert (await chat.saved(chosen.session_id))["preferences"]["persona"] == "socratic"
    cleared = await chat.ask(session_id=chosen.session_id, persona="")

    spoken = ["Answer every question with a question." in _system(r) for r in chat.model.requests]
    assert spoken == [True, True, False]
    assert (await chat.snapshot(chosen))["persona"] == "socratic"
    assert (await chat.snapshot(kept))["persona"] == "socratic"
    assert (await chat.saved(chosen.session_id))["preferences"]["persona"] == ""
    snapshot = await chat.snapshot(cleared)
    assert snapshot["persona"] == ""
    assert snapshot["config"] == {}
    assert snapshot["enabledTools"] == []
    assert snapshot["knowledgeBases"] == []


def _system(request) -> str:
    return json.dumps(request["messages"][0]["content"])


@pytest.fixture
def paul(tmp_path, monkeypatch) -> None:
    """An agent connected as "paul". Its command-line program is replaced by a script."""
    said = {"type": "item.completed", "item": {"type": "agent_message", "text": "Paul here"}}
    program = tmp_path / "bin" / "codex"
    program.parent.mkdir()
    program.write_text(f"#!/bin/sh\necho '{json.dumps(said)}'\n")
    program.chmod(0o755)
    monkeypatch.setenv("PATH", str(program.parent), prepend=":")
    current_kb_manager().register_subagent_connection("paul", "codex")


async def _answers(chat, session_id: str) -> list[str]:
    rows = (await chat.saved(session_id))["messages"]
    return [row["content"] for row in rows if row["role"] == "assistant"]


@pytest.mark.usefixtures("paul")
async def test_a_conversation_handed_to_an_agent_is_kept_until_it_is_handed_back(chat) -> None:
    """The page restates who answers with every message; a message without it is for the tutor."""
    handed = await chat.ask(answer_by="subagent:paul")
    assert (await chat.saved(handed.session_id))["preferences"]["answer_by"] == "subagent:paul"
    assert (await chat.snapshot(handed))["answerBy"] == "subagent:paul"
    assert chat.model.requests == []

    back = await chat.ask(session_id=handed.session_id)

    assert (await chat.saved(handed.session_id))["preferences"]["answer_by"] == ""
    assert "answerBy" not in await chat.snapshot(back)
    assert await _answers(chat, handed.session_id) == ["Paul here", "ok"]


@pytest.mark.usefixtures("paul")
async def test_a_new_answer_comes_from_whoever_gave_the_old_one(chat) -> None:
    turn = await chat.ask(answer_by="subagent:paul")

    await chat.regenerate(turn)

    assert await _answers(chat, turn.session_id) == ["Paul here"]
    assert chat.model.requests == []


@pytest.mark.parametrize(
    ("stored", "sent", "used"),
    [
        (None, "outline", "outline"),
        ("outline", None, "outline"),
        ("outline", "", "outline"),
        ("outline", "review", "review"),
        (None, None, None),
    ],
)
async def test_a_message_that_names_no_mode_keeps_the_mode_of_its_conversation(
    open_chat, stored, sent, used
) -> None:
    """The page sends the mode with every message, and null when it does not know it.

    That happens after a reload. Taking null as "none" taught the learner in one mode while the
    page showed another. A conversation without a mode must stay without one: the tools then
    enforce nothing.
    """
    tutor = RecordingTutor()
    chat = open_chat(tutor=tutor)
    opened = await chat.ask(mastery_path_id="path-1", mastery_session_mode=stored)

    turn = await chat.ask(
        session_id=opened.session_id, mastery_path_id="path-1", mastery_session_mode=sent
    )

    assert tutor.contexts[-1].metadata["mastery_session_mode"] == used
    assert (await chat.snapshot(turn))["masterySessionMode"] == used
    preferences = (await chat.saved(turn.session_id))["preferences"]
    assert preferences.get("mastery_session_mode") == used


@pytest.mark.parametrize("resend", [True, False])
async def test_only_resending_a_question_repeats_the_card_answer_it_carried(
    open_chat, resend
) -> None:
    tutor = RecordingTutor()
    chat = open_chat(tutor=tutor, capability="mastery_path")
    turn = await chat.ask(
        "B",
        capability="mastery_path",
        mastery_answer={"question_id": "question-1", "text": "B"},
    )

    await chat.regenerate(turn, **({"replay_snapshot": True} if resend else {}))

    answered = [context.metadata["mastery_card_answered"] for context in tutor.contexts]
    assert answered == [True, resend]
