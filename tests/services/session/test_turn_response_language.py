"""Turn reply languages follow explicit choices and interface settings."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from deeptutor.adapters.tm_service.capability import build_turn_request
from deeptutor.agents.chat.agentic_pipeline import AgenticChatPipeline
from deeptutor.app.service import TurnApplicationService
from deeptutor.capabilities.mastery.pipeline import MasteryLoopPipeline
from deeptutor.core.context import UnifiedContext
from deeptutor.runtime.coordination import MemoryCoordinator
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from deeptutor.services.session.turn_runtime import TurnRuntimeManager
from deeptutor.services.settings import interface_settings


@pytest.mark.parametrize(
    ("saved", "expected"),
    [
        ({"response_language": "zh"}, "zh"),
        ({"response_language": "fr"}, "fr"),
        ({"language": "zh"}, "zh"),
        ({"language": "zh", "response_language": ""}, "zh"),
        ({"language": "zh", "response_language": None}, "zh"),
        ({"language": "zh", "response_language": "auto"}, "zh"),
        ({"language": "en", "response_language": "zh"}, "zh"),
        ({}, "en"),
    ],
)
def test_turn_language_uses_resolved_interface_settings(saved, expected):
    interface_settings.update_ui_settings(saved)
    assert interface_settings.get_turn_response_language() == expected


def test_unset_turn_language_defaults_to_english_without_settings():
    assert not interface_settings._interface_settings_file().exists()
    assert interface_settings.get_turn_response_language() == "en"


def test_turn_language_preserves_saved_answer_language():
    interface_settings.update_ui_settings({"response_language": "fr"})
    assert interface_settings.get_turn_response_language() == "fr"


def test_unset_response_language_inherits_browser_default():
    token = interface_settings.set_request_accept_language("ja-JP")
    try:
        assert interface_settings.get_turn_response_language() == "ja"
    finally:
        interface_settings.reset_request_accept_language(token)


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["submit", "regenerate", "resend"])
@pytest.mark.parametrize(("header", "expected"), [("zh-CN", "zh"), (None, "en")])
async def test_fresh_account_turn_inherits_admission_locale(
    monkeypatch, tmp_path, action, header, expected
):
    assert not interface_settings._interface_settings_file().exists()
    store = SQLiteSessionStore(tmp_path / "admission-locale.db")
    session = await store.ensure_session(None)
    await store.update_session_preferences(session["id"], {"language": "ja"})
    runtime = TurnRuntimeManager(store)

    async def capture_turn(execution):
        assert execution.payload["language"] == expected
        await store.transition_turn(execution.turn_id, "completed")

    monkeypatch.setattr(runtime, "_run_turn", capture_turn)
    token = interface_settings.set_request_accept_language(header)
    try:
        if action == "submit":
            _, turn = await runtime.start_turn(
                {
                    "session_id": session["id"],
                    "content": "Make a study plan",
                    "language": "ja",
                    "auto_route": False,
                }
            )
        else:
            await store.add_message(
                session["id"],
                role="user",
                content="Make a study plan",
                metadata={"request_snapshot": {"language": "ja"}},
            )
            _, turn = await runtime.regenerate_last_turn(
                session["id"],
                overrides={"language": "ja", "replay_snapshot": action == "resend"},
            )
    finally:
        interface_settings.reset_request_accept_language(token)
    await runtime._executions[turn["id"]].task
    assert not interface_settings._interface_settings_file().exists()


@pytest.mark.parametrize("action", ["new", "continue", "regenerate", "resend"])
@pytest.mark.asyncio
async def test_retired_language_preference_is_not_used_and_unknown_snapshots_fail(
    monkeypatch, tmp_path, action
):
    interface_settings.update_ui_settings({"response_language": "zh"})
    store = SQLiteSessionStore(tmp_path / "retired-preference.db")
    session = await store.ensure_session(None)
    # Retain the old on-disk key to exercise reads without a migration.
    retired_key = "_".join(("reply", "language", "override"))
    await store.update_session_preferences(session["id"], {"language": "en", retired_key: "en"})
    runtime = TurnRuntimeManager(store)

    async def capture_turn(execution):
        assert execution.payload["language"] == "zh"
        assert retired_key not in execution.payload
        context = UnifiedContext(
            session_id=execution.payload["session_id"],
            user_message=execution.payload["content"],
            language=execution.payload["language"],
            metadata={"turn_id": execution.turn_id},
        )
        assert build_turn_request(context, [])["metadata"]["deeptutor"]["language"] == "zh"
        await store.transition_turn(execution.turn_id, "completed")

    monkeypatch.setattr(runtime, "_run_turn", capture_turn)
    if action != "new":
        await store.add_message(
            session["id"],
            role="user",
            content="Explain gravity",
            metadata={"request_snapshot": {"language": "en", retired_key: "en"}},
        )
        await store.add_message(session["id"], role="assistant", content="Previous answer")
    if action in {"new", "continue"}:
        _, turn = await runtime.start_turn(
            {
                "session_id": session["id"],
                "content": "Explain gravity",
                "language": "en",
                "auto_route": False,
            }
        )
    else:
        before = await store.get_messages(session["id"])
        with pytest.raises(RuntimeError, match=retired_key):
            await runtime.regenerate_last_turn(
                session["id"], overrides={"language": "en", "replay_snapshot": action == "resend"}
            )
        assert await store.get_messages(session["id"]) == before
        assert runtime._executions == {}
        assert (await store.get_session(session["id"]))["preferences"][retired_key] == "en"
        return
    await runtime._executions[turn["id"]].task
    assert (await store.get_session(session["id"]))["preferences"][retired_key] == "en"


@pytest.mark.asyncio
@pytest.mark.parametrize("capability", ["chat", "mastery_path", "tm_mastery"])
@pytest.mark.parametrize(
    ("saved", "language", "message", "expected"),
    [
        ({"response_language": "zh"}, None, "请帮我制定学习计划", "zh"),
        ({"response_language": "zh"}, None, "Make a study plan", "zh"),
        ({"response_language": "en"}, None, "请帮我制定学习计划", "en"),
        ({"language": "zh"}, None, "Make a study plan", "zh"),
        ({"response_language": "en"}, "zh", "Make a study plan", "en"),
        ({"response_language": "zh"}, "en", "请帮我制定学习计划", "zh"),
        ({"response_language": "zh"}, "", "Make a study plan", "zh"),
        ({}, None, "请帮我制定学习计划", "en"),
    ],
)
async def test_turn_language_reaches_chat_plan_prompts_and_explanation_request(
    monkeypatch, tmp_path, capability, saved, language, message, expected
):
    interface_settings.update_ui_settings(saved)
    store = SQLiteSessionStore(tmp_path / "language.db")
    runtime = TurnRuntimeManager(store)
    application = TurnApplicationService(
        SimpleNamespace(get=lambda: store),
        SimpleNamespace(get=lambda _store: runtime),
        MemoryCoordinator(),
    )

    async def capture_turn(execution):
        payload = execution.payload
        assert payload["language"] == expected
        context = UnifiedContext(
            session_id=payload["session_id"],
            user_message=payload["content"],
            language=payload["language"],
            active_capability=capability,
            metadata={"turn_id": execution.turn_id},
        )
        if capability == "tm_mastery":
            request = build_turn_request(context, [])
            assert request["metadata"]["deeptutor"]["language"] == expected
        else:
            pipeline_type = (
                MasteryLoopPipeline if capability == "mastery_path" else AgenticChatPipeline
            )
            prompt = pipeline_type(language=context.language)._build_system_prompt([], context)
            assert ("请严格使用中文" if expected == "zh" else "in English.") in prompt
        await store.transition_turn(execution.turn_id, "completed")

    monkeypatch.setattr(runtime, "_run_turn", capture_turn)
    session, turn = await application.start_turn(
        {
            "content": message,
            "language": language,
            "capability": capability,
            "auto_route": False,
        }
    )
    await runtime._executions[turn["id"]].task
    assert (await store.get_session(session["id"]))["preferences"]["language"] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["submit", "regenerate", "resend"])
async def test_turn_language_follows_current_saved_setting(monkeypatch, tmp_path, action):
    store = SQLiteSessionStore(tmp_path / "saved-setting.db")
    runtime = TurnRuntimeManager(store)
    languages = []

    async def capture_turn(execution):
        languages.append(execution.payload["language"])
        await store.transition_turn(execution.turn_id, "completed")

    monkeypatch.setattr(runtime, "_run_turn", capture_turn)
    session = await store.ensure_session(None)
    session_id = session["id"]
    await store.add_message(session_id, role="user", content="请帮我制定学习计划")
    for language in ["zh", "fr", "en"]:
        interface_settings.update_ui_settings({"response_language": language})
        if action == "submit":
            session, turn = await runtime.start_turn(
                {
                    "session_id": session_id,
                    "content": "请帮我制定学习计划",
                    "language": "en",
                    "auto_route": False,
                }
            )
        else:
            session, turn = await runtime.regenerate_last_turn(
                session_id, overrides={"replay_snapshot": action == "resend"}
            )
        session_id = session["id"]
        await runtime._executions[turn["id"]].task
    assert languages == ["zh", "fr", "en"]


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["submit", "regenerate", "resend"])
@pytest.mark.parametrize(
    ("saved", "language", "expected"),
    [
        ({"response_language": "zh"}, None, "zh"),
        ({"response_language": "zh"}, "en", "zh"),
        ({"response_language": "zh"}, "", "zh"),
        ({"language": "zh"}, None, "zh"),
        ({"response_language": "fr"}, "ja", "fr"),
        (None, "zh", "en"),
    ],
)
async def test_client_and_session_language_do_not_override_saved_settings(
    monkeypatch, tmp_path, action, saved, language, expected
):
    if saved is None:
        assert not interface_settings._interface_settings_file().exists()
    else:
        interface_settings.update_ui_settings(saved)
    store = SQLiteSessionStore(tmp_path / "regenerate-language.db")
    session = await store.ensure_session(None)
    await store.update_session_preferences(session["id"], {"language": "en"})
    runtime = TurnRuntimeManager(store)

    async def capture_turn(execution):
        assert execution.payload["language"] == expected
        await store.transition_turn(execution.turn_id, "completed")

    monkeypatch.setattr(runtime, "_run_turn", capture_turn)
    if action == "submit":
        _, turn = await runtime.start_turn(
            {
                "session_id": session["id"],
                "content": "请帮我制定学习计划",
                "language": language,
                "auto_route": False,
            }
        )
    else:
        await store.add_message(
            session["id"],
            role="user",
            content="请帮我制定学习计划",
            metadata={"request_snapshot": {"language": "en"}},
        )
        _, turn = await runtime.regenerate_last_turn(
            session["id"],
            overrides={"language": language, "replay_snapshot": action == "resend"},
        )
    await runtime._executions[turn["id"]].task
