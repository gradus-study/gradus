"""No way out of the session store returns a raw failure of an older version."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sqlite3

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from deeptutor.api.routers import dashboard, sessions
from deeptutor.core.capability_protocol import CapabilityPrerequisiteError
from deeptutor.runtime.coordination import MemoryCoordinator
from deeptutor.services.session.ports import adapt_session_store
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from deeptutor.services.session.turn_runtime import TurnRuntimeManager
from tests.services.session.runtime_test_helpers import turn_application_service
from deeptutor.services.session.workspace_io import prune_snapshot
from tests.app.test_turn_application_service import _service
from tests.services.session.runtime_test_helpers import _configure_runtime

_RAW = "Connection refused: http://10.0.0.7:8080/v1"
_TURN = "这次回答没有完成，请重试。"
_STEP = "这一步没有完成。"
_EVENTS = [
    {"type": "content", "content": f"The page says {_RAW}", "metadata": {}},
    {"type": "error", "content": _RAW, "metadata": {"trace_kind": "error"}},
    {
        "type": "error",
        "content": _RAW,
        "metadata": {"turn_terminal": True, "error_code": "internal_error"},
    },
    {"type": "done", "content": "", "metadata": {"status": "failed", "error": _RAW}},
]


@pytest.fixture(autouse=True)
def _chinese(monkeypatch) -> None:
    monkeypatch.setattr("deeptutor.services.i18n.current_language", lambda default="en": "zh")


@pytest.fixture
def seeded(tmp_path) -> tuple[SQLiteSessionStore, str, str, int]:
    store = SQLiteSessionStore(tmp_path / "chat.db")

    async def seed() -> tuple[str, str, int]:
        session = await store.ensure_session(None)
        turn = await store.begin_turn(session["id"], capability="chat")
        await store.append_events(turn["id"], [dict(event) for event in _EVENTS])
        message = await store.add_message(session["id"], "assistant", "partial", events=_EVENTS)
        await store.link_turn_message(turn["id"], message)
        await store.transition_turn(turn["id"], "failed", error=_RAW, failure_code="internal_error")
        return session["id"], turn["id"], message

    return (store, *asyncio.run(seed()))


def _check(events: list[dict]) -> None:
    assert [(event["type"], event["content"]) for event in events] == [
        ("content", f"The page says {_RAW}"),
        ("error", _STEP),
        ("error", _TURN),
        ("done", ""),
    ]
    assert events[-1]["metadata"]["error"] == _TURN


@pytest.fixture
def client(seeded, monkeypatch) -> TestClient:
    monkeypatch.setattr(sessions, "get_session_store", lambda: seeded[0])
    reader = adapt_session_store(seeded[0]).reader
    monkeypatch.setattr(dashboard, "session_reader", lambda: reader)
    app = FastAPI()
    app.include_router(sessions.router, prefix="/sessions")
    app.include_router(dashboard.router, prefix="/dashboard")
    return TestClient(app)


def test_the_trace_of_a_message_is_replaced_in_place(client, seeded) -> None:
    _store, session_id, _turn, message = seeded
    trace = client.get(f"/sessions/{session_id}/messages/{message}/events").json()
    _check(trace["events"])
    assert [event["seq"] for event in trace["events"]] == [1, 2, 3, 4]
    assert trace["total"] == 4 and trace["complete"] is True


def test_an_opened_conversation_is_replaced(client, seeded) -> None:
    for url, read in (
        (f"/sessions/{seeded[1]}", lambda body: body["messages"]),
        (f"/dashboard/{seeded[1]}", lambda body: body["content"]["messages"]),
    ):
        messages = read(client.get(url).json())
        shown = [e for e in messages[0]["events"] if e["type"] in {"error", "done"}]
        assert shown and all(_RAW not in json.dumps(event) for event in shown)


@pytest.mark.parametrize("shared_stream", [False, True])
def test_a_reconnected_client_gets_the_replaced_events(seeded, shared_stream) -> None:
    store, _session, turn_id, _message = seeded

    async def replay() -> list[dict]:
        if shared_stream:
            service, _registry = _service(store, MemoryCoordinator(lease_ttl_seconds=30), "w")
        else:
            service = turn_application_service(TurnRuntimeManager(store))
        return [event async for event in service.subscribe_turn(turn_id)]

    events = asyncio.run(replay())
    _check(events)
    assert [event["seq"] for event in events] == [1, 2, 3, 4]


def test_an_exported_workspace_is_replaced(seeded, tmp_path) -> None:
    store, session_id, turn_id, _message = seeded
    copy = tmp_path / "copy.db"
    with sqlite3.connect(tmp_path / "chat.db") as source, sqlite3.connect(copy) as target:
        source.backup(target)
    prune_snapshot(copy, {session_id})
    exported = SQLiteSessionStore(copy)
    _check(asyncio.run(exported.get_events(turn_id)))
    with sqlite3.connect(copy) as conn:
        assert conn.execute("SELECT error FROM turns").fetchall() == [(_TURN,)]
        _check(json.loads(conn.execute("SELECT events_json FROM messages").fetchone()[0]))
    assert asyncio.run(store.get_turn(turn_id))["error"] == _RAW


@pytest.mark.asyncio
async def test_a_notice_written_today_reads_the_same_later(
    monkeypatch, tmp_path, casdoor_models
) -> None:
    class Refusing:
        async def handle(self, _context):
            raise CapabilityPrerequisiteError("Choose a course first.")
            yield

    _configure_runtime(monkeypatch, {}, tmp_path)
    monkeypatch.setattr("deeptutor.runtime.orchestrator.ChatOrchestrator", Refusing)
    runtime = TurnRuntimeManager(SQLiteSessionStore(tmp_path / "chat.db"))
    _session, turn = await runtime.start_turn(
        {
            "type": "start_turn",
            "tools": [],
            "knowledge_bases": [],
            "attachments": [],
            "language": "zh",
            "capability": "chat",
            "content": "hello",
        }
    )
    for _ in range(2):  # live, then from the store
        service = turn_application_service(runtime)
        events = [event async for event in service.subscribe_turn(turn["id"])]
        assert [e["content"] for e in events if e["type"] == "error"] == ["Choose a course first."]


_OLD = "/srv/app/data http://10.0.0.7:8900/exec"


def _result(tool: str, text: str, **details) -> dict:
    metadata = {"tool": tool, "tool_name": tool, "tool_metadata": details}
    return {"type": "tool_result", "content": text, "metadata": metadata}


@pytest.mark.parametrize(
    "event",
    [
        _result("exec", f"Error: runner unavailable: {_OLD}", sandbox_error=f"runner: {_OLD}"),
        _result("exec", f"Error: FileNotFoundError: {_OLD}", sandbox_error=f"FileNotFound: {_OLD}"),
        _result("read_file", f"Error: [Errno 13] Permission denied: '{_OLD}'"),
        _result("read_file", f"Error reading file: [Errno 13] Permission denied: '{_OLD}'"),
        _result("mcp_maps_route", f"(MCP tool call failed: HTTPStatusError: {_OLD})"),
        _result("mcp_maps_route", f"(MCP server 'maps' connection failed during the call: {_OLD})"),
        _result("obsidian_search", f"obsidian_search failed: OSError: {_OLD}"),
        _result("question_bank", f"Question bank error: {_OLD}"),
        _result("rag", f"Search failed: {_OLD}", error_type="retrieval_error", error=_OLD),
        _result("rag", f"Version at {_OLD}", needs_reindex=True, answer=_OLD),
        {
            "type": "progress",
            "content": f"Search failed: {_OLD}",
            "metadata": {
                "kb_name": "kb",
                "call_state": "error",
                "error_type": "retrieval_error",
                "needs_reindex": False,
            },
        },
    ],
)
def test_a_tool_result_of_an_older_version_is_replaced(event: dict, tmp_path) -> None:
    from deeptutor.services.session.stored_failures import replace_in_export, with_shown_failure

    shown = with_shown_failure(event)
    assert "/srv/" not in json.dumps(shown) and "10.0.0.7" not in json.dumps(shown)
    assert with_shown_failure(shown) == shown

    store = SQLiteSessionStore(tmp_path / "chat.db")

    async def seed() -> str:
        session = await store.ensure_session(None)
        turn = await store.begin_turn(session["id"], capability="chat")
        await store.append_events(turn["id"], [dict(event)])
        await store.add_message(session["id"], "assistant", "a", events=[event])
        return turn["id"]

    turn_id = asyncio.run(seed())
    with sqlite3.connect(tmp_path / "chat.db") as conn:
        replace_in_export(conn)
        texts = [
            *conn.execute("SELECT events_json FROM messages").fetchone(),
            *conn.execute("SELECT content || metadata_json FROM turn_events").fetchone(),
        ]
    assert all("/srv/" not in text for text in texts)
    assert "/srv/" not in json.dumps(asyncio.run(store.get_events(turn_id)))


@pytest.mark.parametrize(
    "event",
    [
        _result("read_file", "1| Error reading file: /srv/x"),
        _result("exec", "Traceback\nValueError: bad value\n\nExit code: 1"),
        # What a program of the learner prints when it handles its own errors.
        _result("exec", "Error: ValueError: bad input\n\nresult = 42"),
        _result("exec", "Error: ValueError: bad input\n\nresult = 42", sandbox_error=""),
        _result("exec", "Error: [Errno 2] No such file: 'data.txt'\nmean = 3.2"),
        _result("exec", "Error reading file: missing.csv"),
        _result("exec", "Question bank error: x"),
        _result("exec", "exec failed: boom\n\nExit code: 1"),
        _result("exec", "exec failed: boom", sandbox_error=""),
        _result("web_fetch", "Error reading file: how to fix it"),
        _result("edit_file", "Error: old_text not found. Verify the file content."),
        _result("preprint", "Research evidence unavailable (ResearchError): Unknown action."),
        _result("rag", "A passage. Search failed: is a phrase in it.", provider="library_search"),
        {"type": "tool_result", "content": "Error reading file: x", "metadata": {}},
    ],
)
def test_other_tool_results_stay(event: dict) -> None:
    from deeptutor.services.session.stored_failures import with_shown_failure

    assert with_shown_failure(event) == event


@pytest.mark.asyncio
async def test_a_tool_result_written_today_is_never_replaced(
    monkeypatch, tmp_path, casdoor_models
) -> None:
    from deeptutor.core.stream import StreamEvent, StreamEventType

    text = "Question bank error: the words of a new version"

    class Answering:
        async def handle(self, _context):
            yield StreamEvent(
                type=StreamEventType.TOOL_RESULT,
                source="chat",
                content=text,
                metadata={"tool_name": "question_bank"},
            )

    _configure_runtime(monkeypatch, {}, tmp_path)
    monkeypatch.setattr("deeptutor.runtime.orchestrator.ChatOrchestrator", Answering)
    runtime = TurnRuntimeManager(SQLiteSessionStore(tmp_path / "chat.db"))
    _session, turn = await runtime.start_turn(
        {
            "type": "start_turn",
            "tools": [],
            "knowledge_bases": [],
            "attachments": [],
            "language": "zh",
            "capability": "chat",
            "content": "hello",
        }
    )
    for _ in range(2):  # live, then from the store
        service = turn_application_service(runtime)
        events = [event async for event in service.subscribe_turn(turn["id"])]
        assert [e["content"] for e in events if e["type"] == "tool_result"] == [text]


#: What the dispatcher of gradus-v0.2.2 published for tools that raised, as it saved it.
_RAISED = json.loads(
    (Path(__file__).parent / "raised_tool_failures_v022.json").read_text(encoding="utf-8")
)


def test_a_raised_failure_saved_by_an_older_version_is_replaced(tmp_path) -> None:
    from deeptutor.services.session.stored_failures import replace_in_export, with_shown_failures

    assert {event["type"] for event in _RAISED} == {"progress", "error", "tool_result"}
    assert {event["metadata"]["tool_name"] for event in _RAISED} >= {"exec", "rag", "read_file"}
    shown = with_shown_failures(_RAISED)
    assert {event["content"] for event in shown} == {_STEP}
    assert "/srv/" not in json.dumps(shown) and "10.0.0.7" not in json.dumps(shown)
    assert "/proc/" not in json.dumps(shown)
    assert with_shown_failures(shown) == shown

    store = SQLiteSessionStore(tmp_path / "chat.db")

    async def seed() -> None:
        session = await store.ensure_session(None)
        turn = await store.begin_turn(session["id"], capability="chat")
        await store.append_events(turn["id"], [dict(event) for event in _RAISED])
        await store.add_message(session["id"], "assistant", "a", events=_RAISED)

    asyncio.run(seed())
    with sqlite3.connect(tmp_path / "chat.db") as conn:
        replace_in_export(conn)
        texts = [
            *conn.execute("SELECT events_json FROM messages"),
            *conn.execute("SELECT content || metadata_json FROM turn_events"),
        ]
    assert len(texts) == 1 + len(_RAISED)
    assert [
        text for (text,) in texts if any(raw in text for raw in ("/srv/", "10.0.0.7", "/proc/"))
    ] == []


def test_a_raised_failure_saved_since_keeps_its_sentence() -> None:
    from deeptutor.services.session.stored_failures import with_shown_failures

    notice = "read_file 运行失败（编号：ab12cd34）"
    metadata = {"tool_name": "read_file", "call_state": "error", "error": notice}
    events = [
        {"type": "progress", "content": notice, "metadata": metadata},
        _result("read_file", notice, error=notice),
        # Another tool's own words about a failure it lists.
        _result("read_file", "1| read_file failed: x", error="x"),
    ]
    assert with_shown_failures(events) == events
