# Modified by the Gradus project, 2026.
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import httpx
from openai import AsyncOpenAI
import pytest

from deeptutor.core.stream import StreamEvent, StreamEventType
from deeptutor.runtime.agentic import client as agentic_client
from deeptutor.runtime.coordination.memory import MemoryCoordinator
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from deeptutor.services.session.turn_runtime import TurnRuntimeManager
from tests.uploads import upload


async def _noop_async(*_args, **_kwargs):
    return None


def _mock_model_reply(monkeypatch: pytest.MonkeyPatch) -> None:
    chunks = [
        {
            "id": "chatcmpl-test",
            "object": "chat.completion.chunk",
            "choices": [{"index": 0, "delta": {"content": "ok"}, "finish_reason": None}],
        },
        {
            "id": "chatcmpl-test",
            "object": "chat.completion.chunk",
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
        },
    ]
    body = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n"
    transport = httpx.MockTransport(
        lambda _request: httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=body,
        )
    )

    def openai_client(**kwargs):
        kwargs["http_client"] = httpx.AsyncClient(transport=transport)
        return AsyncOpenAI(**kwargs)

    monkeypatch.setattr(agentic_client, "AsyncOpenAI", openai_client)


def _fake_skill_service() -> SimpleNamespace:
    return SimpleNamespace(
        summary_entries=lambda: [],
        load_always_for_context=lambda: "",
        load_for_context=lambda _skills: "",
        list_skills=lambda: [],
    )


@pytest.fixture(autouse=True)
def _isolate_runtime_services(monkeypatch, tmp_path, casdoor_models, request):
    from deeptutor.services.path_service import PathService
    from deeptutor.services.task_board import TaskBoardStore

    casdoor_models(_model_catalog())
    paths = PathService(workspace_root=tmp_path / "data")
    monkeypatch.setattr("deeptutor.services.workspace.service.get_path_service", lambda: paths)

    board = TaskBoardStore(tmp_path / "tasks.sqlite")
    monkeypatch.setattr(
        "deeptutor.services.task_board.get_task_board_store", lambda **_kwargs: board
    )
    if not request.node.name.startswith("test_ws_upload_stores_session_original"):
        # Runtime now resolves multiple skill libraries; other turn tests use
        # an empty catalog so they never inspect the developer's real folders.
        monkeypatch.setattr(
            "deeptutor.services.skill.runtime.skill_sources",
            lambda **kwargs: [(_fake_skill_service(), None, "account")],
        )
        # Fake turn providers must not start an unrelated title request.
        monkeypatch.setattr(TurnRuntimeManager, "_maybe_generate_session_title", _noop_async)


def _fake_persona_service() -> SimpleNamespace:
    # Non-empty render so the resolved persona is recorded in the snapshot.
    return SimpleNamespace(
        load_for_context=lambda name: (
            f"## Active Persona\n### Persona: {name}\n\nbody" if name else ""
        )
    )


def _model_catalog() -> dict:
    return {
        "version": 1,
        "services": {
            "llm": {
                "active_profile_id": "p-default",
                "active_model_id": "m-default",
                "profiles": [
                    {
                        "id": "p-default",
                        "name": "Default",
                        "binding": "openai",
                        "base_url": "https://api.openai.com/v1",
                        "api_key": "sk-test",
                        "models": [
                            {
                                "id": "m-default",
                                "name": "Default",
                                "model": "gpt-4o-mini",
                            }
                        ],
                    },
                    {
                        "id": "p-alt",
                        "name": "Alt",
                        "binding": "openrouter",
                        "base_url": "https://openrouter.ai/api/v1",
                        "api_key": "sk-alt",
                        "models": [
                            {
                                "id": "m-alt",
                                "name": "Alt Model",
                                "model": "anthropic/claude-sonnet-4",
                            }
                        ],
                    },
                ],
            }
        },
    }


@pytest.mark.parametrize(
    "consultation",
    [
        {},
        {"answer_by": "subagent:Codex"},
    ],
)
@pytest.mark.asyncio
async def test_turn_runtime_replays_events_and_materializes_messages(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
    consultation,
) -> None:
    store = SQLiteSessionStore(tmp_path / "chat_history.db")
    runtime = TurnRuntimeManager(store)
    from deeptutor.services.task_board import CreateCard, UpdateCard, get_task_board_store

    board = get_task_board_store()
    assigned = board.create(CreateCard(title="Shared workspace task")).cards[-1]
    board.update(assigned.id, UpdateCard(workspace_id=""))
    linked = board.create(CreateCard(title="Conversation task")).cards[-1]
    consultation = {
        **consultation,
        "config": {**consultation.get("config", {}), "linked_task_ids": [linked.id]},
    }
    captured: dict[str, object] = {}
    publish_order: list[str] = []
    original_publish = runtime._publish_live_event

    async def publish_with_status_capture(execution, event):
        publish_order.append(event.type.value)
        if event.type == StreamEventType.DONE:
            persisted_turn = await store.get_turn(execution.turn_id)
            captured["turn_status_when_done_published"] = (persisted_turn or {}).get("status")
        return await original_publish(execution, event)

    monkeypatch.setattr(runtime, "_publish_live_event", publish_with_status_capture)

    async def title_after_done(*_args, **_kwargs):
        captured["title_started_after_done"] = "done" in publish_order

    monkeypatch.setattr(runtime, "_maybe_generate_session_title", title_after_done)

    class FakeContextBuilder:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def build(self, **kwargs):
            on_event = kwargs.get("on_event")
            if on_event is not None:
                await on_event(
                    StreamEvent(
                        type=StreamEventType.PROGRESS,
                        source="context",
                        stage="summarizing",
                        content="summarize context",
                    )
                )
            return SimpleNamespace(
                conversation_history=[],
                conversation_summary="",
                context_text="",
                token_count=0,
                budget=0,
            )

    class FakeOrchestrator:
        async def handle(self, context):
            captured["answer_by"] = context.runtime.answer_by
            assert "consult_partner_id" not in context.config_overrides
            assert "partner_discussion_group_id" not in context.config_overrides
            assert "linked_task_ids" not in context.config_overrides
            captured["user_message"] = context.user_message
            captured["metadata"] = context.metadata
            captured["source_manifest"] = context.source_manifest
            yield StreamEvent(
                type=StreamEventType.CONTENT,
                source="chat",
                stage="responding",
                content="Hello Frank",
                metadata={"call_kind": "llm_final_response"},
            )
            yield StreamEvent(type=StreamEventType.DONE, source="chat")

    monkeypatch.setattr("deeptutor.services.llm.config.get_llm_config", lambda: SimpleNamespace())
    monkeypatch.setattr(
        "deeptutor.services.session.context_builder.ContextBuilder", FakeContextBuilder
    )
    monkeypatch.setattr("deeptutor.runtime.orchestrator.ChatOrchestrator", FakeOrchestrator)
    monkeypatch.setattr(
        "deeptutor.services.skill.get_skill_service",
        _fake_skill_service,
    )
    monkeypatch.setattr(
        "deeptutor.services.persona.get_persona_service",
        _fake_persona_service,
    )

    session, turn = await runtime.start_turn(
        {
            "type": "start_turn",
            "content": "hello, i'm frank",
            "client_submission_id": "browser-submission-123",
            "session_id": None,
            "capability": None,
            "tools": [],
            "knowledge_bases": [],
            "attachments": [],
            "language": "en",
            "persona": "socratic",
            "book_references": [{"book_id": "book-1", "page_ids": ["page-1"]}],
            "mastery_path_id": "path-1",
            "mastery_answer": {"question_id": "question-1", "text": "B"},
            "config": {},
            **consultation,
        }
    )

    events = []
    async for event in runtime.subscribe_turn(turn["id"], after_seq=0):
        events.append(event)

    # session_meta may arrive after `done` from the title generator —
    # filter it out so the timing race doesn't flake the assertion.
    assert [e["type"] for e in events if e["type"] != "session_meta"] == [
        "session",
        "content",
        "done",
    ]
    done_event = next(e for e in events if e["type"] == "done")
    assert done_event["metadata"]["status"] == "completed"
    assert captured["answer_by"] == consultation.get("answer_by")

    assert captured["turn_status_when_done_published"] == "completed"
    assert captured["title_started_after_done"] is True

    detail = await store.get_session_with_messages(session["id"])
    assert detail is not None
    assert [message["role"] for message in detail["messages"]] == ["user", "assistant"]
    # DONE carries the persisted row ids so the frontend can reconcile its
    # optimistic negative ids in place instead of refetching the session.
    user_row, assistant_row = detail["messages"]
    assert done_event["metadata"]["user_message_id"] == user_row["id"]
    assert done_event["metadata"]["assistant_message_id"] == assistant_row["id"]
    assert user_row["metadata"]["client_submission_id"] == "browser-submission-123"
    assert user_row["metadata"]["turn_id"] == turn["id"]
    assert detail["messages"][0]["metadata"]["request_snapshot"]["persona"] == "socratic"
    assert detail["messages"][0]["metadata"]["request_snapshot"]["bookReferences"] == []
    assert detail["messages"][0]["metadata"]["request_snapshot"]["masteryPathId"] == "path-1"
    assert detail["messages"][0]["metadata"]["request_snapshot"]["masteryAnswer"] == {
        "question_id": "question-1",
        "text": "B",
    }
    snapshot = detail["messages"][0]["metadata"]["request_snapshot"]
    assert "consultPartnerId" not in snapshot
    assert "partnerDiscussionGroupId" not in snapshot
    assert "partnerGroupReferences" not in snapshot
    assert snapshot.get("answerBy") == consultation.get("answer_by")

    # Retired generated-book references are ignored during execution and
    # cleared from the replay snapshot; task context still reaches the turn.
    assert str(captured["user_message"]) == "hello, i'm frank"
    manifest = str(captured.get("source_manifest") or "")
    assert "Shared workspace task" in manifest
    assert "Conversation task" in manifest
    assert board.read().session_links[0].task_ids == [linked.id]
    assert "[Attached Sources]" not in manifest
    assert "bk-book-1" not in manifest
    source_index = (captured.get("metadata") or {}).get("source_index") or {}
    assert source_index == {}
    assert captured["metadata"] and captured["metadata"]["book_references"] == []
    assert captured["metadata"]["mastery_path_id"] == "path-1"
    assert detail["messages"][1]["content"] == "Hello Frank"
    assert detail["preferences"] == {
        "capability": "chat",
        "answer_by": consultation.get("answer_by", ""),
        "tools": [],
        "knowledge_bases": [],
        "language": "en",
        # Explicit persona in the payload is persisted as a session-level
        # preference (survives reloads; later turns fall back to it).
        "persona": "socratic",
        "mastery_path_id": "path-1",
        "workspace_id": "",
        # No mode is persisted here: this turn never recorded one, and an
        # unrecorded mode has to stay unrecorded — the tools read its absence
        # as "enforce nothing", which is what keeps every conversation that
        # predates modes working exactly as it did.
    }

    persisted_turn = await store.get_turn(turn["id"])
    assert persisted_turn is not None
    assert persisted_turn["status"] == "completed"
    persisted_events = await store.get_turn_events(turn["id"])
    persisted_done = next(event for event in persisted_events if event["type"] == "done")
    assert persisted_done["seq"] > 0
    assert persisted_done["metadata"]["assistant_message_id"] == assistant_row["id"]

    if consultation.get("answer_by"):
        captured.pop("answer_by", None)
        _, retried = await runtime.regenerate_last_turn(session["id"])
        retry_events = [event async for event in runtime.subscribe_turn(retried["id"], after_seq=0)]
        assert not [event for event in retry_events if event["type"] == "error"]
        assert captured["answer_by"] == consultation.get("answer_by")

    # A fresh runtime (the reconnect/restart shape) replays the committed DONE
    # instead of synthesizing a metadata-poor terminal event.
    replay_runtime = TurnRuntimeManager(store)
    replayed = [event async for event in replay_runtime.subscribe_turn(turn["id"])]
    replayed_done = next(event for event in replayed if event["type"] == "done")
    assert replayed_done["seq"] == persisted_done["seq"]
    assert replayed_done["metadata"]["assistant_message_id"] == assistant_row["id"]


@pytest.mark.asyncio
async def test_turn_runtime_persists_private_provider_response_state(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    store = SQLiteSessionStore(tmp_path / "chat_history.db")
    runtime = TurnRuntimeManager(store)
    captured: dict[str, object] = {}
    state = {"reasoning_content": "private reasoning"}

    class FakeContextBuilder:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def build(self, **_kwargs):
            return SimpleNamespace(
                conversation_history=[],
                conversation_summary="",
                context_text="",
                token_count=0,
                budget=0,
            )

    class FakeOrchestrator:
        async def handle(self, context):
            captured["metadata"] = context.metadata
            context.runtime.provider_response_state = state
            context.runtime.model_turn = {
                "version": 1,
                "messages": [
                    {"role": "user", "content": "prepared input"},
                    {"role": "assistant", "content": "raw model answer"},
                ],
            }
            yield StreamEvent(
                type=StreamEventType.CONTENT,
                source="chat",
                stage="responding",
                content="A direct answer",
                metadata={"call_kind": "llm_final_response"},
            )
            yield StreamEvent(type=StreamEventType.DONE, source="chat")

    async def title_after_done(*_args, **_kwargs):
        return None

    monkeypatch.setattr("deeptutor.services.llm.config.get_llm_config", lambda: SimpleNamespace())
    monkeypatch.setattr(
        "deeptutor.services.session.context_builder.ContextBuilder", FakeContextBuilder
    )
    monkeypatch.setattr("deeptutor.runtime.orchestrator.ChatOrchestrator", FakeOrchestrator)
    monkeypatch.setattr(runtime, "_maybe_generate_session_title", title_after_done)
    monkeypatch.setattr(
        "deeptutor.services.skill.get_skill_service",
        _fake_skill_service,
    )
    monkeypatch.setattr(
        "deeptutor.services.persona.get_persona_service",
        _fake_persona_service,
    )

    session, turn = await runtime.start_turn(
        {
            "type": "start_turn",
            "content": "hello",
            "session_id": None,
            "capability": None,
            "tools": [],
            "knowledge_bases": [],
            "attachments": [],
            "language": "en",
            "config": {},
        }
    )
    async for _event in runtime.subscribe_turn(turn["id"], after_seq=0):
        pass

    context_messages = await store.get_messages_for_context(session["id"])
    assistant = context_messages[-1]
    assert assistant["metadata"]["provider_response_state"] == state
    assert assistant["metadata"]["model_turn"]["messages"][0]["content"] == "prepared input"
    detail = await store.get_session_with_messages(session["id"])
    assert detail is not None
    assert "provider_response_state" not in detail["messages"][-1]["metadata"]
    assert "model_turn" not in detail["messages"][-1]["metadata"]
    metadata = captured["metadata"]
    assert isinstance(metadata, dict)
    assert "_provider_response_state" not in metadata


@pytest.mark.asyncio
async def test_turn_runtime_persists_llm_selection_in_turn_snapshot(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    store = SQLiteSessionStore(tmp_path / "chat_history.db")
    runtime = TurnRuntimeManager(store)
    captured: dict[str, object] = {}

    class FakeContextBuilder:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def build(self, **kwargs):
            captured["builder_llm_config"] = kwargs["llm_config"]
            return SimpleNamespace(
                conversation_history=[],
                conversation_summary="",
                context_text="",
                token_count=0,
                budget=0,
            )

    class FakeOrchestrator:
        async def handle(self, context):
            captured["metadata"] = context.metadata
            yield StreamEvent(
                type=StreamEventType.CONTENT,
                source="chat",
                stage="responding",
                content="Alt reply",
                metadata={"call_kind": "llm_final_response"},
            )
            yield StreamEvent(type=StreamEventType.DONE, source="chat")

    def fake_activate(selection):
        captured["activated_selection"] = selection
        return SimpleNamespace(
            model="anthropic/claude-sonnet-4", provider_name="openrouter"
        ), object()

    monkeypatch.setattr(
        "deeptutor.services.config.get_model_catalog_service",
        lambda: SimpleNamespace(load=_model_catalog),
    )
    monkeypatch.setattr(
        "deeptutor.services.model_selection.runtime.activate_llm_selection",
        fake_activate,
    )
    monkeypatch.setattr(
        "deeptutor.services.model_selection.runtime.reset_llm_selection",
        lambda _token: captured.setdefault("reset_called", True),
    )
    monkeypatch.setattr(
        "deeptutor.services.session.context_builder.ContextBuilder", FakeContextBuilder
    )
    monkeypatch.setattr("deeptutor.runtime.orchestrator.ChatOrchestrator", FakeOrchestrator)
    monkeypatch.setattr("deeptutor.services.skill.get_skill_service", _fake_skill_service)
    monkeypatch.setattr("deeptutor.services.persona.get_persona_service", _fake_persona_service)

    selection = {"profile_id": "p-alt", "model_id": "m-alt"}
    session, turn = await runtime.start_turn(
        {
            "type": "start_turn",
            "content": "use the alt model",
            "session_id": None,
            "capability": None,
            "tools": [],
            "knowledge_bases": [],
            "attachments": [],
            "language": "en",
            "config": {},
            "llm_selection": selection,
        }
    )

    execution = runtime._executions[turn["id"]]
    assert execution.task is not None
    async for _event in runtime.subscribe_turn(turn["id"], after_seq=0):
        pass
    # A replay subscriber can observe DONE before the runner's finally block.
    # Model-scope reset is an execution cleanup assertion, not a stream one.
    await asyncio.wait_for(execution.task, timeout=5)

    detail = await store.get_session_with_messages(session["id"])
    assert detail is not None
    assert detail["preferences"]["llm_selection"] == selection
    assert detail["messages"][0]["metadata"]["request_snapshot"]["llmSelection"] == selection
    assert captured["activated_selection"] == selection
    assert captured["builder_llm_config"].model == "anthropic/claude-sonnet-4"
    assert captured["metadata"]["llm_selection"] == selection
    assert captured["metadata"]["llm_model"] == "anthropic/claude-sonnet-4"
    assert captured["metadata"]["llm_provider"] == "openrouter"
    assert captured["reset_called"] is True


@pytest.mark.asyncio
async def test_turn_runtime_session_persona_persists_falls_back_and_clears(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    """Persona is a session preference: explicit key persists (incl. ""),
    absent key falls back to the stored preference."""
    store = SQLiteSessionStore(tmp_path / "chat_history.db")
    runtime = TurnRuntimeManager(store)

    class FakeContextBuilder:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def build(self, **_kwargs):
            return SimpleNamespace(
                conversation_history=[],
                conversation_summary="",
                context_text="",
                token_count=0,
                budget=0,
            )

    class FakeOrchestrator:
        async def handle(self, context):
            yield StreamEvent(
                type=StreamEventType.CONTENT,
                source="chat",
                stage="responding",
                content="ok",
                metadata={"call_kind": "llm_final_response"},
            )
            yield StreamEvent(type=StreamEventType.DONE, source="chat")

    monkeypatch.setattr("deeptutor.services.llm.config.get_llm_config", lambda: SimpleNamespace())
    monkeypatch.setattr(
        "deeptutor.services.session.context_builder.ContextBuilder", FakeContextBuilder
    )
    monkeypatch.setattr("deeptutor.runtime.orchestrator.ChatOrchestrator", FakeOrchestrator)
    monkeypatch.setattr("deeptutor.services.skill.get_skill_service", _fake_skill_service)
    monkeypatch.setattr("deeptutor.services.persona.get_persona_service", _fake_persona_service)

    async def run_turn(session_id, extra):
        session, turn = await runtime.start_turn(
            {
                "type": "start_turn",
                "content": "hi",
                "session_id": session_id,
                "capability": None,
                "tools": [],
                "knowledge_bases": [],
                "attachments": [],
                "language": "en",
                "config": {},
                **extra,
            }
        )
        async for _event in runtime.subscribe_turn(turn["id"], after_seq=0):
            pass
        return session

    # Turn 1 — explicit persona: applied to the turn AND persisted.
    session = await run_turn(None, {"persona": "socratic"})
    detail = await store.get_session_with_messages(session["id"])
    assert detail["preferences"]["persona"] == "socratic"
    assert detail["messages"][0]["metadata"]["request_snapshot"]["persona"] == "socratic"

    # Turn 2 — persona key ABSENT: falls back to the stored preference, so
    # the persona keeps applying to follow-up questions in the session.
    await run_turn(session["id"], {})
    detail = await store.get_session_with_messages(session["id"])
    assert detail["preferences"]["persona"] == "socratic"
    assert detail["messages"][2]["metadata"]["request_snapshot"]["persona"] == "socratic"

    # Turn 3 — explicit "" (Default): clears the stored preference and the
    # turn runs without a persona.
    await run_turn(session["id"], {"persona": ""})
    detail = await store.get_session_with_messages(session["id"])
    assert detail["preferences"]["persona"] == ""
    cleared_snapshot = detail["messages"][4]["metadata"]["request_snapshot"]
    assert cleared_snapshot["persona"] == ""
    assert cleared_snapshot["config"] == {}
    assert cleared_snapshot["enabledTools"] == []
    assert cleared_snapshot["knowledgeBases"] == []


@pytest.mark.asyncio
async def test_turn_runtime_keeps_who_answers_on_the_session(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    """The answerer is restated every turn and the latest is stored, so a
    reloaded conversation stays with whoever it was handed to."""
    store = SQLiteSessionStore(tmp_path / "chat_history.db")
    runtime = TurnRuntimeManager(store)
    seen: list[str | None] = []

    class FakeContextBuilder:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def build(self, **_kwargs):
            return SimpleNamespace(
                conversation_history=[],
                conversation_summary="",
                context_text="",
                token_count=0,
                budget=0,
            )

    class FakeOrchestrator:
        async def handle(self, context):
            seen.append(context.runtime.answer_by)
            yield StreamEvent(
                type=StreamEventType.CONTENT,
                source="chat",
                stage="responding",
                content="ok",
                metadata={"call_kind": "llm_final_response"},
            )
            yield StreamEvent(type=StreamEventType.DONE, source="chat")

    monkeypatch.setattr("deeptutor.services.llm.config.get_llm_config", lambda: SimpleNamespace())
    monkeypatch.setattr(
        "deeptutor.services.session.context_builder.ContextBuilder", FakeContextBuilder
    )
    monkeypatch.setattr("deeptutor.runtime.orchestrator.ChatOrchestrator", FakeOrchestrator)
    monkeypatch.setattr("deeptutor.services.skill.get_skill_service", _fake_skill_service)
    monkeypatch.setattr("deeptutor.services.persona.get_persona_service", _fake_persona_service)

    async def run_turn(session_id, extra):
        session, turn = await runtime.start_turn(
            {
                "type": "start_turn",
                "content": "hi",
                "session_id": session_id,
                "capability": None,
                "tools": [],
                "knowledge_bases": [],
                "attachments": [],
                "language": "en",
                "config": {},
                **extra,
            }
        )
        async for _event in runtime.subscribe_turn(turn["id"], after_seq=0):
            pass
        return session

    session = await run_turn(None, {"answer_by": "subagent:paul"})
    detail = await store.get_session_with_messages(session["id"])
    assert detail["preferences"]["answer_by"] == "subagent:paul"
    assert detail["messages"][0]["metadata"]["request_snapshot"]["answerBy"] == "subagent:paul"

    # Handed back: a turn without an answerer is DeepTutor's, and says so.
    await run_turn(session["id"], {})
    detail = await store.get_session_with_messages(session["id"])
    assert detail["preferences"]["answer_by"] == ""
    assert seen == ["subagent:paul", None]


@pytest.mark.asyncio
async def test_turn_runtime_rejects_invalid_llm_selection(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    store = SQLiteSessionStore(tmp_path / "chat_history.db")
    runtime = TurnRuntimeManager(store)
    monkeypatch.setattr(
        "deeptutor.services.config.get_model_catalog_service",
        lambda: SimpleNamespace(load=_model_catalog),
    )

    with pytest.raises(RuntimeError, match="Model selection denied"):
        await runtime.start_turn(
            {
                "type": "start_turn",
                "content": "bad model",
                "session_id": None,
                "capability": None,
                "tools": [],
                "knowledge_bases": [],
                "attachments": [],
                "language": "en",
                "config": {},
                "llm_selection": {"profile_id": "p-alt", "model_id": "m-default"},
            }
        )


@pytest.mark.asyncio
async def test_turn_runtime_allows_model_switching_within_same_session(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    store = SQLiteSessionStore(tmp_path / "chat_history.db")
    runtime = TurnRuntimeManager(store)
    activated: list[dict] = []
    metadata_seen: list[dict] = []

    class FakeContextBuilder:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def build(self, **_kwargs):
            return SimpleNamespace(
                conversation_history=[],
                conversation_summary="",
                context_text="",
                token_count=0,
                budget=0,
            )

    class FakeOrchestrator:
        async def handle(self, context):
            metadata_seen.append(context.metadata)
            yield StreamEvent(
                type=StreamEventType.CONTENT,
                source="chat",
                stage="responding",
                content=f"Reply from {context.metadata['llm_model']}",
                metadata={"call_kind": "llm_final_response"},
            )
            yield StreamEvent(type=StreamEventType.DONE, source="chat")

    def fake_activate(selection):
        activated.append(dict(selection or {}))
        is_alt = (selection or {}).get("profile_id") == "p-alt"
        return (
            SimpleNamespace(
                model="anthropic/claude-sonnet-4" if is_alt else "gpt-4o-mini",
                provider_name="openrouter" if is_alt else "openai",
            ),
            object(),
        )

    monkeypatch.setattr(
        "deeptutor.services.config.get_model_catalog_service",
        lambda: SimpleNamespace(load=_model_catalog),
    )
    monkeypatch.setattr(
        "deeptutor.services.model_selection.runtime.activate_llm_selection",
        fake_activate,
    )
    monkeypatch.setattr(
        "deeptutor.services.model_selection.runtime.reset_llm_selection",
        lambda _token: None,
    )
    monkeypatch.setattr(
        "deeptutor.services.session.context_builder.ContextBuilder", FakeContextBuilder
    )
    monkeypatch.setattr("deeptutor.runtime.orchestrator.ChatOrchestrator", FakeOrchestrator)
    monkeypatch.setattr("deeptutor.services.skill.get_skill_service", _fake_skill_service)
    monkeypatch.setattr("deeptutor.services.persona.get_persona_service", _fake_persona_service)

    first_selection = {"profile_id": "p-default", "model_id": "m-default"}
    second_selection = {"profile_id": "p-alt", "model_id": "m-alt"}

    session, first_turn = await runtime.start_turn(
        {
            "type": "start_turn",
            "content": "first model",
            "session_id": None,
            "capability": None,
            "tools": [],
            "knowledge_bases": [],
            "attachments": [],
            "language": "en",
            "config": {},
            "llm_selection": first_selection,
        }
    )
    async for _event in runtime.subscribe_turn(first_turn["id"], after_seq=0):
        pass

    same_session, second_turn = await runtime.start_turn(
        {
            "type": "start_turn",
            "content": "second model",
            "session_id": session["id"],
            "capability": None,
            "tools": [],
            "knowledge_bases": [],
            "attachments": [],
            "language": "en",
            "config": {},
            "llm_selection": second_selection,
        }
    )
    async for _event in runtime.subscribe_turn(second_turn["id"], after_seq=0):
        pass

    detail = await store.get_session_with_messages(session["id"])
    assert same_session["id"] == session["id"]
    assert detail is not None
    assert detail["preferences"]["llm_selection"] == second_selection
    assert activated == [first_selection, second_selection]
    assert metadata_seen[0]["llm_model"] == "gpt-4o-mini"
    assert metadata_seen[1]["llm_model"] == "anthropic/claude-sonnet-4"
    user_messages = [message for message in detail["messages"] if message["role"] == "user"]
    assert user_messages[0]["metadata"]["request_snapshot"]["llmSelection"] == first_selection
    assert user_messages[1]["metadata"]["request_snapshot"]["llmSelection"] == second_selection


@pytest.mark.asyncio
async def test_regenerate_reuses_snapshot_or_override_llm_selection(
    tmp_path,
) -> None:
    store = SQLiteSessionStore(tmp_path / "chat_history.db")
    captured_payloads: list[dict] = []

    class CapturingRuntime(TurnRuntimeManager):
        async def _start_turn(
            self,
            payload: dict,
            *,
            replace_assistant_message_id: int | str | None = None,
            persist_llm_selection_only: bool = False,
            saved_attachments: list[dict] | None = None,
        ):
            captured_payloads.append(payload)
            return {"id": payload["session_id"]}, {"id": "turn-test"}

    runtime = CapturingRuntime(store)
    session = await store.create_session(session_id="session-with-snapshot")
    await store.update_session_preferences(
        session["id"],
        {"llm_selection": {"profile_id": "p-default", "model_id": "m-default"}},
    )
    await store.add_message(
        session_id=session["id"],
        role="user",
        content="again",
        capability="chat",
        metadata={
            "request_snapshot": {
                "content": "again",
                "llmSelection": {"profile_id": "p-alt", "model_id": "m-alt"},
                "masteryAnswer": {"question_id": "question-1", "text": "B"},
            }
        },
    )

    await runtime.regenerate_last_turn(session["id"])
    assert captured_payloads[-1]["llm_selection"] == {
        "profile_id": "p-alt",
        "model_id": "m-alt",
    }

    await runtime.regenerate_last_turn(session["id"], overrides={"replay_snapshot": True})
    assert captured_payloads[-1]["mastery_answer"] == {"question_id": "question-1", "text": "B"}

    await runtime.regenerate_last_turn(
        session["id"],
        overrides={"llm_selection": {"profile_id": "p-default", "model_id": "m-default"}},
    )
    assert captured_payloads[-1]["llm_selection"] == {
        "profile_id": "p-default",
        "model_id": "m-default",
    }


@pytest.mark.asyncio
async def test_turn_runtime_bootstraps_question_followup_context_once(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    store = SQLiteSessionStore(tmp_path / "chat_history.db")
    runtime = TurnRuntimeManager(store)
    captured: dict[str, object] = {}

    class FakeContextBuilder:
        def __init__(self, session_store, *_args, **_kwargs) -> None:
            self.store = session_store

        async def build(self, **kwargs):
            messages = await self.store.get_messages_for_context(kwargs["session_id"])
            captured["history_messages"] = messages
            return SimpleNamespace(
                conversation_history=[
                    {"role": item["role"], "content": item["content"]} for item in messages
                ],
                conversation_summary="",
                context_text="",
                token_count=0,
                budget=0,
            )

    class FakeOrchestrator:
        async def handle(self, context):
            captured["conversation_history"] = context.conversation_history
            captured["config_overrides"] = context.config_overrides
            captured["metadata"] = context.metadata
            yield StreamEvent(
                type=StreamEventType.CONTENT,
                source="chat",
                stage="responding",
                content="Let's discuss this question.",
                metadata={"call_kind": "llm_final_response"},
            )
            yield StreamEvent(type=StreamEventType.DONE, source="chat")

    monkeypatch.setattr("deeptutor.services.llm.config.get_llm_config", lambda: SimpleNamespace())
    monkeypatch.setattr(
        "deeptutor.services.session.context_builder.ContextBuilder", FakeContextBuilder
    )
    monkeypatch.setattr("deeptutor.runtime.orchestrator.ChatOrchestrator", FakeOrchestrator)
    monkeypatch.setattr("deeptutor.services.skill.get_skill_service", _fake_skill_service)
    monkeypatch.setattr("deeptutor.services.persona.get_persona_service", _fake_persona_service)

    session, turn = await runtime.start_turn(
        {
            "type": "start_turn",
            "content": "Why is my answer wrong?",
            "session_id": None,
            "capability": None,
            "tools": [],
            "knowledge_bases": [],
            "attachments": [],
            "language": "en",
            "config": {
                "followup_question_context": {
                    "parent_quiz_session_id": "quiz_session_1",
                    "question_id": "q_2",
                    "question_type": "choice",
                    "difficulty": "hard",
                    "concentration": "win-rate comparison",
                    "question": "Which criterion best describes density?",
                    "options": {
                        "A": "Coverage",
                        "B": "Informative value",
                        "C": "Relevant content without redundancy",
                        "D": "Credibility",
                    },
                    "user_answer": "B",
                    "correct_answer": "C",
                    "explanation": "Density focuses on including relevant content without redundancy.",
                    "knowledge_context": "Density measures whether content is relevant and non-redundant.",
                }
            },
        }
    )

    events = []
    async for event in runtime.subscribe_turn(turn["id"], after_seq=0):
        events.append(event)

    # session_meta may arrive after `done` from the title generator —
    # filter it out so the timing race doesn't flake the assertion.
    assert [e["type"] for e in events if e["type"] != "session_meta"] == [
        "session",
        "content",
        "done",
    ]
    detail = await store.get_session_with_messages(session["id"])
    assert detail is not None
    assert [message["role"] for message in detail["messages"]] == ["system", "user", "assistant"]
    assert "Question Follow-up Context" in detail["messages"][0]["content"]
    assert "Which criterion best describes density?" in detail["messages"][0]["content"]
    assert "User answer: B" in detail["messages"][0]["content"]
    assert captured["conversation_history"][0]["role"] == "system"
    assert "followup_question_context" not in captured["config_overrides"]
    assert captured["metadata"]["question_followup_context"]["question_id"] == "q_2"


@pytest.mark.asyncio
async def test_turn_runtime_rejects_deep_research_without_explicit_config(
    tmp_path,
) -> None:
    store = SQLiteSessionStore(tmp_path / "chat_history.db")
    runtime = TurnRuntimeManager(store)

    with pytest.raises(RuntimeError, match="Invalid deep research config"):
        await runtime.start_turn(
            {
                "type": "start_turn",
                "content": "research transformers",
                "session_id": None,
                "capability": "deep_research",
                "tools": ["rag"],
                "knowledge_bases": ["research-kb"],
                "attachments": [],
                "language": "en",
                "config": {},
            }
        )


@pytest.mark.asyncio
async def test_turn_runtime_persists_deep_research_session_preference(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    store = SQLiteSessionStore(tmp_path / "chat_history.db")
    runtime = TurnRuntimeManager(store)

    class FakeContextBuilder:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def build(self, **_kwargs):
            return SimpleNamespace(
                conversation_history=[],
                conversation_summary="",
                context_text="",
                token_count=0,
                budget=0,
            )

    class FakeOrchestrator:
        async def handle(self, _context):
            yield StreamEvent(
                type=StreamEventType.CONTENT,
                source="deep_research",
                stage="reporting",
                content="Research report ready.",
                metadata={"call_kind": "llm_final_response"},
            )
            yield StreamEvent(type=StreamEventType.DONE, source="deep_research")

    monkeypatch.setattr("deeptutor.services.llm.config.get_llm_config", lambda: SimpleNamespace())
    monkeypatch.setattr(
        "deeptutor.services.session.context_builder.ContextBuilder", FakeContextBuilder
    )
    monkeypatch.setattr("deeptutor.runtime.orchestrator.ChatOrchestrator", FakeOrchestrator)
    monkeypatch.setattr("deeptutor.services.skill.get_skill_service", _fake_skill_service)
    monkeypatch.setattr("deeptutor.services.persona.get_persona_service", _fake_persona_service)

    session, turn = await runtime.start_turn(
        {
            "type": "start_turn",
            "content": "research transformers",
            "session_id": None,
            "capability": "deep_research",
            "tools": ["rag", "web_search"],
            "knowledge_bases": ["research-kb"],
            "attachments": [],
            "language": "en",
            "config": {
                "mode": "report",
                "depth": "standard",
            },
        }
    )

    events = []
    async for event in runtime.subscribe_turn(turn["id"], after_seq=0):
        events.append(event)

    # session_meta may arrive after `done` from the title generator —
    # filter it out so the timing race doesn't flake the assertion.
    assert [e["type"] for e in events if e["type"] != "session_meta"] == [
        "session",
        "content",
        "done",
    ]
    detail = await store.get_session_with_messages(session["id"])
    assert detail is not None
    assert detail["preferences"]["capability"] == "deep_research"
    assert detail["preferences"]["tools"] == ["rag", "web_search"]


@pytest.mark.asyncio
async def test_turn_runtime_ignores_legacy_memory_references(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    store = SQLiteSessionStore(tmp_path / "chat_history.db")
    runtime = TurnRuntimeManager(store)
    captured: dict[str, object] = {}
    session = await store.create_session(title="Legacy memory references")

    class FakeContextBuilder:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def build(self, **_kwargs):
            return SimpleNamespace(
                conversation_history=[],
                conversation_summary="",
                context_text="Recent chat summary",
                token_count=0,
                budget=0,
            )

    class FakeOrchestrator:
        async def handle(self, context):
            captured["metadata"] = context.metadata
            assert not hasattr(context, "memory_context")
            assert "memory_context" not in context.metadata
            yield StreamEvent(
                type=StreamEventType.CONTENT,
                source="chat",
                stage="responding",
                content="Stored reply",
                metadata={"call_kind": "llm_final_response"},
            )
            yield StreamEvent(type=StreamEventType.DONE, source="chat")

    monkeypatch.setattr("deeptutor.services.llm.config.get_llm_config", lambda: SimpleNamespace())
    monkeypatch.setattr(
        "deeptutor.services.session.context_builder.ContextBuilder", FakeContextBuilder
    )
    monkeypatch.setattr("deeptutor.runtime.orchestrator.ChatOrchestrator", FakeOrchestrator)
    monkeypatch.setattr("deeptutor.services.skill.get_skill_service", _fake_skill_service)
    monkeypatch.setattr("deeptutor.services.persona.get_persona_service", _fake_persona_service)

    _session, turn = await runtime.start_turn(
        {
            "type": "start_turn",
            "content": "hello, i'm frank",
            "session_id": session["id"],
            "capability": None,
            "tools": [],
            "knowledge_bases": [],
            "attachments": [],
            "memory_references": ["preferences"],
            "language": "en",
            "config": {},
        }
    )

    async with asyncio.timeout(15):
        events = [event async for event in runtime.subscribe_turn(turn["id"], after_seq=0)]
    assert not [event for event in events if event["type"] == "error"]
    assert (await store.get_turn(turn["id"]))["status"] == "completed"

    assert "memory_references" not in captured["metadata"]


@pytest.mark.asyncio
async def test_a_null_mode_on_the_wire_keeps_the_conversation_in_the_mode_it_was_in(
    tmp_path, monkeypatch
):
    """The client writes ``mastery_session_mode`` on every turn and leaves it
    null whenever it does not happen to hold the mode in memory — a reload, or
    a session loaded from the server before its preference came back.

    Reading that null as "the client said none" threw the mode away, so the
    tutor was told it was studying while the learner watched the outline mode
    highlighted above the transcript — and never switched, because it believed
    it already had.
    """
    from deeptutor.capabilities.mastery.mode import enforced_mode

    # The resolution the preparer performs, isolated: payload first, stored
    # preference when the payload said nothing.
    def resolve(payload_value, stored):
        return enforced_mode(payload_value or stored)

    assert resolve("outline", None) == "outline"
    assert resolve(None, "outline") == "outline"
    assert resolve("", "outline") == "outline"
    # An explicit switch still wins over what was stored.
    assert resolve("review", "outline") == "review"
    # And a conversation that has never had one stays unrecorded.
    assert resolve(None, None) is None


@pytest.mark.asyncio
async def test_prior_image_attachments_are_reattached_on_the_next_turn(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    """An image attached in turn 1 must still reach a vision model on turn 2.

    Multimodal blocks exist only on the upload turn and the source manifest
    deliberately excludes images, so without re-attachment the model loses
    the image entirely and asks the learner to resend it (#1438). The
    executor re-attaches the conversation's earlier images (URL-only; the
    multimodal layer resolves the bytes from the attachment store), and the
    new message row must not duplicate them.
    """
    store = SQLiteSessionStore(tmp_path / "chat_history.db")
    runtime = TurnRuntimeManager(store)
    captured: list[list[SimpleNamespace]] = []

    class FakeContextBuilder:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def build(self, **kwargs):
            return SimpleNamespace(
                conversation_history=[],
                conversation_summary="",
                context_text="",
                token_count=0,
                budget=0,
            )

    class FakeOrchestrator:
        async def handle(self, context):
            captured.append(list(context.attachments or []))
            yield StreamEvent(
                type=StreamEventType.CONTENT,
                source="chat",
                stage="responding",
                content="ok",
                metadata={"call_kind": "llm_final_response"},
            )
            yield StreamEvent(type=StreamEventType.DONE, source="chat")

    monkeypatch.setattr("deeptutor.services.llm.config.get_llm_config", lambda: SimpleNamespace())
    monkeypatch.setattr(
        "deeptutor.services.session.context_builder.ContextBuilder", FakeContextBuilder
    )
    monkeypatch.setattr("deeptutor.runtime.orchestrator.ChatOrchestrator", FakeOrchestrator)
    monkeypatch.setattr(
        "deeptutor.services.skill.get_skill_service",
        _fake_skill_service,
    )
    monkeypatch.setattr(
        "deeptutor.services.persona.get_persona_service",
        _fake_persona_service,
    )

    image_attachment = upload("shot", "shot.png", "image/png", b"picture")

    session, turn1 = await runtime.start_turn(
        {
            "type": "start_turn",
            "content": "what is in this picture?",
            "session_id": None,
            "capability": None,
            "tools": [],
            "knowledge_bases": [],
            "attachments": [image_attachment],
            "language": "en",
            "config": {},
        }
    )
    async for _event in runtime.subscribe_turn(turn1["id"], after_seq=0):
        pass

    _session2, turn2 = await runtime.start_turn(
        {
            "type": "start_turn",
            "content": "and the top left corner?",
            "session_id": session["id"],
            "capability": None,
            "tools": [],
            "knowledge_bases": [],
            "attachments": [],
            "language": "en",
            "config": {},
        }
    )
    async for _event in runtime.subscribe_turn(turn2["id"], after_seq=0):
        pass

    [first] = captured[0]
    assert f"/{image_attachment['upload_id']}/shot.png" in first.url
    # Turn 2 carries no payload attachment, yet the conversation's earlier
    # image is re-attached for the model.
    assert len(captured[1]) == 1
    reattached = captured[1][0]
    assert reattached.base64 == ""
    assert reattached.url == first.url

    # The turn-2 message row must not duplicate the attachment: the image
    # belongs to turn 1's row and the re-attachment is per-turn context only.
    rows = await store.get_messages(session["id"])
    user_rows = [m for m in rows if m.get("role") == "user"]
    assert user_rows[-1].get("attachments") == []


@pytest.mark.asyncio
async def test_reattaching_the_same_image_does_not_duplicate_it(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    store = SQLiteSessionStore(tmp_path / "chat_history.db")
    runtime = TurnRuntimeManager(store)
    captured: list[list[SimpleNamespace]] = []

    class FakeContextBuilder:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def build(self, **kwargs):
            return SimpleNamespace(
                conversation_history=[],
                conversation_summary="",
                context_text="",
                token_count=0,
                budget=0,
            )

    class FakeOrchestrator:
        async def handle(self, context):
            captured.append(list(context.attachments or []))
            yield StreamEvent(type=StreamEventType.DONE, source="chat")

    monkeypatch.setattr("deeptutor.services.llm.config.get_llm_config", lambda: SimpleNamespace())
    monkeypatch.setattr(
        "deeptutor.services.session.context_builder.ContextBuilder", FakeContextBuilder
    )
    monkeypatch.setattr("deeptutor.runtime.orchestrator.ChatOrchestrator", FakeOrchestrator)
    monkeypatch.setattr(
        "deeptutor.services.skill.get_skill_service",
        _fake_skill_service,
    )
    monkeypatch.setattr(
        "deeptutor.services.persona.get_persona_service",
        _fake_persona_service,
    )

    image_attachment = upload("shot", "shot.png", "image/png", b"picture")
    session, turn1 = await runtime.start_turn(
        {
            "type": "start_turn",
            "content": "look",
            "session_id": None,
            "capability": None,
            "tools": [],
            "knowledge_bases": [],
            "attachments": [image_attachment],
            "language": "en",
            "config": {},
        }
    )
    async for _event in runtime.subscribe_turn(turn1["id"], after_seq=0):
        pass

    _session2, turn2 = await runtime.start_turn(
        {
            "type": "start_turn",
            "content": "look again",
            "session_id": session["id"],
            "capability": None,
            "tools": [],
            "knowledge_bases": [],
            "attachments": [{"type": "sent", "id": image_attachment["upload_id"]}],
            "language": "en",
            "config": {},
        }
    )
    async for _event in runtime.subscribe_turn(turn2["id"], after_seq=0):
        pass

    # The same file re-attached in turn 2 must not appear twice: the fresh
    # record and the re-attached prior entry share one URL, and the URL is
    # the dedupe key.
    assert [att.url for att in captured[1]] == [att.url for att in captured[0]]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "extra_payload",
    [
        pytest.param({}, id="plain-chat"),
        pytest.param(
            {
                "selection_tutor_context": {
                    "selected_text": "fork() returns in two processes.",
                    "source_message_text": "In Unix, fork() returns in two processes.",
                    "source_message_role": "assistant",
                }
            },
            id="selection-tutor",
        ),
    ],
)
async def test_chat_turns_carry_no_learning_journal(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
    extra_payload: dict[str, object],
) -> None:
    """A normal-mode turn carries no learning-journal snapshot.

    The upstream journal was injected into every chat turn at turn start; it
    was removed with its store, so the turn context has no channel for it.
    """
    store = SQLiteSessionStore(tmp_path / "chat_history.db")
    runtime = TurnRuntimeManager(store)
    captured: dict[str, object] = {}

    class FakeContextBuilder:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def build(self, **_kwargs):
            return SimpleNamespace(
                conversation_history=[],
                conversation_summary="",
                context_text="",
                token_count=0,
                budget=0,
            )

    class FakeOrchestrator:
        async def handle(self, context):
            captured["context"] = context
            yield StreamEvent(
                type=StreamEventType.CONTENT,
                source="chat",
                stage="responding",
                content="It forks the process.",
                metadata={"call_kind": "llm_final_response"},
            )
            yield StreamEvent(type=StreamEventType.DONE, source="chat")

    monkeypatch.setattr("deeptutor.services.llm.config.get_llm_config", lambda: SimpleNamespace())
    monkeypatch.setattr(
        "deeptutor.services.session.context_builder.ContextBuilder", FakeContextBuilder
    )
    monkeypatch.setattr("deeptutor.runtime.orchestrator.ChatOrchestrator", FakeOrchestrator)
    monkeypatch.setattr("deeptutor.services.skill.get_skill_service", _fake_skill_service)
    monkeypatch.setattr("deeptutor.services.persona.get_persona_service", _fake_persona_service)

    _session, turn = await runtime.start_turn(
        {
            "type": "start_turn",
            "content": "继续上次那个",
            "session_id": None,
            "capability": None,
            "tools": [],
            "knowledge_bases": [],
            "attachments": [],
            "memory_references": ["preferences"],
            "language": "en",
            "config": {},
            **extra_payload,
        }
    )

    async for _event in runtime.subscribe_turn(turn["id"], after_seq=0):
        pass

    context = captured["context"]
    assert not hasattr(context, "learning_journal_context")
    assert "learning_journal" not in repr(context)


def _patch_turn_services(monkeypatch, orchestrator) -> None:
    class FakeContextBuilder:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def build(self, **_kwargs):
            return SimpleNamespace(
                conversation_history=[],
                conversation_summary="",
                context_text="",
                token_count=0,
                budget=0,
            )

    monkeypatch.setattr("deeptutor.services.llm.config.get_llm_config", lambda: SimpleNamespace())
    monkeypatch.setattr(
        "deeptutor.services.session.context_builder.ContextBuilder", FakeContextBuilder
    )
    monkeypatch.setattr("deeptutor.runtime.orchestrator.ChatOrchestrator", orchestrator)
    monkeypatch.setattr("deeptutor.services.skill.get_skill_service", _fake_skill_service)
    monkeypatch.setattr("deeptutor.services.persona.get_persona_service", _fake_persona_service)


@pytest.mark.asyncio
async def test_a_quote_is_read_back_in_front_of_the_question(monkeypatch, tmp_path) -> None:
    """A selection added to the composer reaches the model as quoted text —
    not as a document to extract — and the stored attachment keeps its words."""
    store = SQLiteSessionStore(tmp_path / "chat_history.db")
    runtime = TurnRuntimeManager(store)
    captured: dict[str, object] = {}

    class FakeOrchestrator:
        async def handle(self, context):
            captured["message"] = context.user_message
            yield StreamEvent(
                type=StreamEventType.CONTENT,
                source="chat",
                stage="responding",
                content="Because the child gets 0.",
                metadata={"call_kind": "llm_final_response"},
            )
            yield StreamEvent(type=StreamEventType.DONE, source="chat")

    _patch_turn_services(monkeypatch, FakeOrchestrator)
    quote = "fork() returns twice:\nonce in each process."
    session, turn = await runtime.start_turn(
        {
            "type": "start_turn",
            "content": "Why twice?",
            "session_id": None,
            "capability": None,
            "tools": [],
            "knowledge_bases": [],
            "attachments": [
                {"type": "quote", "text": quote},
            ],
            "language": "en",
            "config": {},
        }
    )
    async for _event in runtime.subscribe_turn(turn["id"], after_seq=0):
        pass

    message = str(captured["message"])
    assert "> fork() returns twice:\n> once in each process." in message
    assert message.rstrip().endswith("Why twice?")
    assert "[Attached Documents]" not in message
    detail = await store.get_session_with_messages(session["id"])
    user = next(m for m in detail["messages"] if m["role"] == "user")
    assert user["content"] == "Why twice?"
    assert user["attachments"][0]["type"] == "quote"
    assert user["attachments"][0]["extracted_text"] == quote


@pytest.mark.asyncio
async def test_a_message_sent_mid_turn_waits_in_the_turn_inbox(monkeypatch, tmp_path) -> None:
    store = SQLiteSessionStore(tmp_path / "chat_history.db")
    runtime = TurnRuntimeManager(store)
    read: list[list[dict]] = []
    started = asyncio.Event()
    release = asyncio.Event()

    class FakeOrchestrator:
        async def handle(self, context):
            started.set()
            await release.wait()
            read.append(context.runtime.drain_user_inputs())
            yield StreamEvent(type=StreamEventType.DONE, source="chat")

    _patch_turn_services(monkeypatch, FakeOrchestrator)
    _session, turn = await runtime.start_turn(
        {
            "type": "start_turn",
            "content": "Explain FFT",
            "session_id": None,
            "capability": None,
            "tools": [],
            "knowledge_bases": [],
            "attachments": [],
            "language": "en",
            "config": {},
        }
    )
    consumer = asyncio.create_task(_drain(runtime.subscribe_turn(turn["id"], after_seq=0)))
    await asyncio.wait_for(started.wait(), 5)
    assert runtime.deliver_user_input(turn["id"], "in-1", "Use an example")
    assert runtime.deliver_user_input(turn["id"], "in-2", "Never mind this one")
    assert runtime.deliver_user_input(turn["id"], "w-1", "", withdraw="in-2")
    release.set()
    await asyncio.wait_for(consumer, 5)

    assert read == [[{"command_id": "in-1", "content": "Use an example"}]]
    # The inbox goes with the turn; a late message is the client's to resend.
    assert not runtime.deliver_user_input(turn["id"], "in-3", "too late")


async def _drain(stream) -> None:
    async for _event in stream:
        pass


@pytest.mark.asyncio
async def test_done_releases_session_before_immediate_next_turn(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    store = SQLiteSessionStore(tmp_path / "chat_history.db")
    coordinator = MemoryCoordinator()
    runtime = TurnRuntimeManager(store, coordinator=coordinator, owner_id="worker")

    class FakeOrchestrator:
        async def handle(self, _context):
            yield StreamEvent(type=StreamEventType.DONE, source="chat")

    _patch_turn_services(monkeypatch, FakeOrchestrator)
    payload = {
        "type": "start_turn",
        "content": "first",
        "session_id": None,
        "capability": None,
        "tools": [],
        "knowledge_bases": [],
        "attachments": [],
        "language": "en",
        "config": {},
    }
    try:
        session, first = await runtime.start_turn(payload)
        second: dict | None = None
        async for event in runtime.subscribe_turn(first["id"], after_seq=0):
            if event["type"] == "done":
                assert await coordinator.get_lease(first["id"]) is None
                _, second = await runtime.start_turn(
                    {**payload, "content": "second", "session_id": session["id"]}
                )
                break

        assert second is not None
        await _drain(runtime.subscribe_turn(second["id"], after_seq=0))
    finally:
        await runtime.close()
        await coordinator.close()


@pytest.mark.asyncio
async def test_running_turn_rejects_second_start(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    store = SQLiteSessionStore(tmp_path / "chat_history.db")
    coordinator = MemoryCoordinator()
    runtime = TurnRuntimeManager(store, coordinator=coordinator, owner_id="worker")
    started = asyncio.Event()
    release = asyncio.Event()

    class FakeOrchestrator:
        async def handle(self, _context):
            started.set()
            await release.wait()
            yield StreamEvent(type=StreamEventType.DONE, source="chat")

    _patch_turn_services(monkeypatch, FakeOrchestrator)
    payload = {
        "type": "start_turn",
        "content": "first",
        "session_id": None,
        "capability": None,
        "tools": [],
        "knowledge_bases": [],
        "attachments": [],
        "language": "en",
        "config": {},
    }
    try:
        session, first = await runtime.start_turn(payload)
        consumer = asyncio.create_task(_drain(runtime.subscribe_turn(first["id"], after_seq=0)))
        await asyncio.wait_for(started.wait(), timeout=5)

        with pytest.raises(RuntimeError, match="active or recovering turn"):
            await runtime.start_turn({**payload, "session_id": session["id"]})

        release.set()
        await asyncio.wait_for(consumer, timeout=5)
    finally:
        release.set()
        await runtime.close()
        await coordinator.close()


@pytest.mark.asyncio
async def test_side_chat_persists_its_structured_source_on_the_assistant_row(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    from deeptutor.services.session.model_history import SOURCE_MESSAGE_METADATA_KEY

    store = SQLiteSessionStore(tmp_path / "chat_history.db")
    runtime = TurnRuntimeManager(store)
    parent = await store.create_session("Parent")
    source = await store.add_message(parent["id"], "assistant", "It returns twice.")

    class FakeContextBuilder:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def build(self, **_kwargs):
            return SimpleNamespace(
                conversation_history=[],
                conversation_summary="",
                context_text="",
                token_count=0,
                budget=0,
            )

    class FakeOrchestrator:
        async def handle(self, context):
            yield StreamEvent(
                type=StreamEventType.CONTENT,
                source="chat",
                stage="responding",
                content="Because both processes continue.",
                metadata={"call_kind": "llm_final_response"},
            )
            yield StreamEvent(type=StreamEventType.DONE, source="chat")

    async def title_after_done(*_args, **_kwargs):
        return None

    monkeypatch.setattr("deeptutor.services.llm.config.get_llm_config", lambda: SimpleNamespace())
    monkeypatch.setattr(
        "deeptutor.services.session.context_builder.ContextBuilder", FakeContextBuilder
    )
    monkeypatch.setattr("deeptutor.runtime.orchestrator.ChatOrchestrator", FakeOrchestrator)
    monkeypatch.setattr(runtime, "_maybe_generate_session_title", title_after_done)
    monkeypatch.setattr("deeptutor.services.skill.get_skill_service", _fake_skill_service)
    monkeypatch.setattr("deeptutor.services.persona.get_persona_service", _fake_persona_service)

    session, turn = await runtime.start_turn(
        {
            "type": "start_turn",
            "content": "Why twice?",
            "session_id": None,
            "capability": None,
            "tools": [],
            "knowledge_bases": [],
            "attachments": [],
            "language": "en",
            "config": {
                "selection_tutor_context": {
                    "scope": "conversation",
                    "parent_session_id": parent["id"],
                    "quoted_message_id": source,
                }
            },
        }
    )
    async for _event in runtime.subscribe_turn(turn["id"], after_seq=0):
        pass

    messages = await store.get_messages(session["id"])
    assistant = messages[-1]
    assert assistant["metadata"][SOURCE_MESSAGE_METADATA_KEY] == {
        "message_id": source,
        "role": "assistant",
    }


async def _upload_through_authenticated_websocket(monkeypatch, tmp_path, image):
    import sqlite3

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from deeptutor.api.routers import unified_ws
    from deeptutor.services.path_service import PathService
    from deeptutor.services.storage import get_attachment_store
    from deeptutor.services.storage.attachment_store import reset_attachment_store
    from deeptutor.services.auth import issue_session
    from deeptutor.services.llm.config import clear_llm_config_cache

    paths = PathService(workspace_root=tmp_path / "data")
    monkeypatch.setattr("deeptutor.services.path_service.get_path_service", lambda: paths)
    monkeypatch.setattr("deeptutor.services.workspace.service.get_path_service", lambda: paths)
    reset_attachment_store()
    store = SQLiteSessionStore(tmp_path / "chat_history.db")
    runtime = TurnRuntimeManager(store)
    _mock_model_reply(monkeypatch)
    clear_llm_config_cache()

    app = FastAPI()
    app.state.application_container = SimpleNamespace(turns=runtime)
    app.include_router(unified_ws.router)
    payload = b"attachment body"
    token = issue_session("test-admin")
    with TestClient(app) as client:
        with client.websocket_connect(
            "/ws", headers={"Authorization": f"Bearer {token}"}
        ) as socket:
            socket.send_json(
                {
                    "type": "start_turn",
                    "protocol_version": "8.0",
                    "content": "read this",
                    "capability": "chat",
                    "tools": [],
                    "knowledge_bases": [],
                    "attachments": [
                        upload(
                            "notes", "notes.txt", "image/png" if image else "text/plain", payload
                        )
                    ],
                }
            )
            while True:
                frame = socket.receive_json()
                assert frame["type"] != "protocol_error", frame
                if frame["type"] == "done":
                    break

    messages = await store.get_messages((await store.list_sessions())[0]["id"])
    attachment = messages[0]["attachments"][0]
    session_id = messages[0]["session_id"]
    attachment_id = attachment["id"]
    original = get_attachment_store().resolve_path(
        session_id=session_id,
        attachment_id=attachment_id,
        filename="notes.txt",
    )
    parse_db = paths.get_parse_cache_root() / "chat_attachments.sqlite"
    reset_attachment_store()
    clear_llm_config_cache()
    return session_id, attachment_id, payload, attachment, original, parse_db


@pytest.mark.asyncio
@pytest.mark.parametrize("image", [False, True])
async def test_ws_upload_stores_session_original_and_requests_evidence_parse(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
    image: bool,
) -> None:
    """The public turn route stores originals and queues documents only."""
    import sqlite3

    (
        session_id,
        attachment_id,
        payload,
        attachment,
        original,
        parse_db,
    ) = await _upload_through_authenticated_websocket(monkeypatch, tmp_path, image)
    assert original is not None and original.read_bytes() == payload
    if image:
        assert "parse_state" not in attachment
        assert not parse_db.exists()
        return
    # Native text is durably parsed by evidence without submitting an OCR job.
    with sqlite3.connect(parse_db) as db:
        assert db.execute(
            "SELECT state FROM attachment_parses WHERE session_id=? AND attachment_id=?",
            (session_id, attachment_id),
        ).fetchone() == ("parsed",)
